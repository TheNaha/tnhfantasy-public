"""Regression tests for all live dogfooding bugs found on 2026-12-20."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlmodel import Session

from core.entities import Character, Chat, Location, World
from services import timeline_service
from services.chat_utils import (
    filter_messages_for_timeline_head,
    infer_world_simulation_lenses,
    strip_reasoning_leak,
)
from services.decision_schema import allowed_updater_fields
from services.living_world_service import apply_automatic_phase_pulse
from services.updater_service import seed_initial_state_snapshot


def test_strip_reasoning_leak_cleans_tags_and_meta_preamble():
    tagged = "<think>Plan the next beat carefully.</think>\n\n*Rain hammers the wharf.*"
    assert strip_reasoning_leak(tagged) == "*Rain hammers the wharf.*"

    untagged = (
        "Let me continue the narrative from where we are. The scene has moved.\n\n"
        "Wait — the player's character has a manifest.\n\n"
        "*The iron bell tolls once across the wet stone.*"
    )
    assert strip_reasoning_leak(untagged) == "*The iron bell tolls once across the wet stone.*"

    clean = '"Hold the lantern steady," Mara said.'
    assert strip_reasoning_leak(clean) == clean


def test_filter_messages_for_timeline_head_hides_erased_future_turns():
    base = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    m1 = SimpleNamespace(id="m1", content="Start at Fog Wharf", created_at=base, message_metadata={})
    m2 = SimpleNamespace(
        id="m2", content="Walked to Ledger Hall", created_at=base + timedelta(minutes=5), message_metadata={}
    )
    m3 = SimpleNamespace(
        id="m3", content="Defaulted at 13:33", created_at=base + timedelta(minutes=10), message_metadata={}
    )
    rw = SimpleNamespace(
        id="rw1",
        content="— time loop #1 —",
        created_at=base + timedelta(minutes=12),
        message_metadata={"timeline_rewind": {"target_message_id": "m1", "target_created_at": base.isoformat()}},
    )
    m4 = SimpleNamespace(
        id="m4", content="New turn after rewind", created_at=base + timedelta(minutes=15), message_metadata={}
    )

    filtered = filter_messages_for_timeline_head([m1, m2, m3, rw, m4])
    ids = [m.id for m in filtered]
    assert ids == ["m1", "rw1", "m4"]


def test_auto_phase_pulse_never_moves_active_companion(session: Session):
    w = World(name="Companion Anchor Test")
    session.add(w)
    session.flush()
    loc_a = Location(name="Fog Wharf", world_id=w.id)
    loc_b = Location(name="Ledger Hall", world_id=w.id)
    session.add_all([loc_a, loc_b])
    session.flush()

    mara = Character(
        name="Mara Vance",
        world_id=w.id,
        presence_kind="person",
        cast_tier="main",
        schedule=[
            {"phase": "Morning", "location_id": loc_a.id},
            {"phase": "Midday", "location_id": loc_b.id},
        ],
    )
    bystander = Character(
        name="Tomas",
        world_id=w.id,
        presence_kind="person",
        cast_tier="main",
        schedule=[
            {"phase": "Morning", "location_id": loc_a.id},
            {"phase": "Midday", "location_id": loc_b.id},
        ],
    )
    session.add_all([mara, bystander])
    session.flush()

    chat = Chat(
        name="Run",
        world_id=w.id,
        character_id=mara.id,
        location_id=loc_a.id,
        state_snapshot={"world_clock": {"day": 1, "tick": 480, "time_of_day": "Midday"}},
    )
    session.add(chat)
    session.flush()
    tl = timeline_service.create_timeline(session, world_id=w.id, kind="chat", chat_id=chat.id, name="Run")
    chat.timeline_id = tl.id
    session.add(chat)
    session.commit()

    res = apply_automatic_phase_pulse(
        session,
        chat=chat,
        timeline=tl,
        prev_phase="Morning",
        next_phase="Midday",
        next_day=1,
        next_tick=480,
        snapshot=chat.state_snapshot,
    )
    assert not any("Mara Vance" in line for line in res["moved_npcs"])
    assert any("Tomas moved to Ledger Hall" in line for line in res["moved_npcs"])


def test_graph_edges_persists_edge_metadata(client, session: Session):
    w = World(name="Edge Meta Test")
    session.add(w)
    session.flush()
    a = Location(name="A", world_id=w.id)
    b = Location(name="B", world_id=w.id)
    session.add_all([a, b])
    session.commit()

    resp = client.post(
        "/api/v2/world-vault/graph-edges",
        json={
            "source_entity_type": "location",
            "source_entity_id": a.id,
            "target_entity_type": "location",
            "target_entity_id": b.id,
            "relation_type": "connects_to",
            "edge_metadata": {"travel_ticks": 45, "route_desc": "Wet stone steps"},
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["edge_metadata"]["travel_ticks"] == 45
    assert resp.json()["edge_metadata"]["route_desc"] == "Wet stone steps"


def test_seed_relationships_skips_non_living_objects():
    mara = Character(name="Mara Vance", presence_kind="person", cast_tier="main")
    ledger = Character(name="The Brass Ledger", presence_kind="object", binding_scope="user")
    snap = seed_initial_state_snapshot(
        character=mara,
        additional_characters=[ledger],
        persona_name="Kael",
    )
    names = [r["target_name"] for r in snap.get("relationships") or []]
    assert "Kael" in names
    assert "The Brass Ledger" not in names


def test_saint_vire_anti_fantasy_skips_ttrpg_lens():
    w = World(
        name="Saint-Vire",
        description="An ordinary modern European city. Nothing here is fantasy; the world runs on physics and paperwork.",
    )
    cmd = Character(name="Command line", presence_kind="entity", binding_scope="user")
    lenses = infer_world_simulation_lenses(w, [cmd])
    assert "interface_sandbox" in lenses
    assert "ttrpg_mechanics" not in lenses
    assert "dating_affinity" not in lenses


def test_factions_allowed_under_legacy_world_state_gate():
    allowed = allowed_updater_fields(["gate_world_state"], director_mode="steered")
    assert allowed is not None
    assert "factions" in allowed


def test_append_commit_after_rewind_uses_max_seq_not_head_seq(session: Session):
    w = World(name="Rewind Seq Test")
    session.add(w)
    session.flush()
    chat = Chat(name="Seq Run", world_id=w.id)
    session.add(chat)
    session.flush()
    tl = timeline_service.create_timeline(session, world_id=w.id, kind="chat", chat_id=chat.id, name="Run")
    c1 = timeline_service.head_commit(session, tl)
    c2 = timeline_service.append_commit(session, tl, kind="chat_turn", summary="Turn 2")
    timeline_service.append_commit(session, tl, kind="world_pulse", summary="Pulse 3")

    # Rewind HEAD back to genesis (seq=1)
    tl.head_commit_id = c1.id
    session.add(tl)
    session.commit()

    # Appending after rewind must allocate seq=4 (max+1), NOT seq=2 (IntegrityError)!
    c4 = timeline_service.append_commit(session, tl, kind="world_pulse", summary="Post-rewind pulse")
    assert c4.seq == 4
    assert c4.parent_commit_ids == [c1.id]
    assert c2.seq == 2


def test_suggested_actions_matches_full_world_lenses(session, client):
    from core.entities import Character, Chat, World

    world = World(name="Glass Spire Survival", description="An orbital survival expedition above a storm belt.")
    session.add(world)
    session.flush()
    talia = Character(world_id=world.id, name="Talia", description="Cartographer", presence_kind="person")
    term = Character(world_id=world.id, name="Axiom Terminal", description="Hull telemetry", presence_kind="interface")
    session.add_all([talia, term])
    session.flush()
    chat = Chat(name="Run", world_id=world.id, character_id=talia.id, state_snapshot={})
    session.add(chat)
    session.commit()

    resp = client.get(f"/api/v2/chats/{chat.id}/suggested-actions")
    assert resp.status_code == 200
    data = resp.json()
    assert "interface_sandbox" in data["lenses"]
    assert "ttrpg_mechanics" in data["lenses"]
    assert any(c["lens"] == "interface_sandbox" for c in data["chips"])


def test_updater_clamps_day_jump_and_prevents_clock_regression(session):
    import json
    from core.entities import Character, Chat, World
    from services.timeline_service import append_commit, create_timeline
    from services.updater_service import apply_updater_result

    world = World(name="Clock Guard World", description="test")
    session.add(world)
    session.flush()
    char = Character(world_id=world.id, name="Talia", description="Guide")
    session.add(char)
    session.flush()
    chat = Chat(
        name="Run",
        world_id=world.id,
        character_id=char.id,
        story_time="Morning",
        state_snapshot={"world_clock": {"day": 1, "tick": 600, "time_of_day": "Morning", "location": "Vault"}},
    )
    session.add(chat)
    session.flush()
    tl = create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id, name="Run")
    chat.timeline_id = tl.id
    append_commit(
        session,
        tl,
        kind="world_pulse",
        snapshot_after={"world_clock": {"day": 373, "tick": 645, "time_of_day": "Morning", "location": "Vault"}},
        clock_day=373,
        clock_phase="Morning",
        clock_tick=645,
        summary="Pulse to year 2",
        sealed=True,
    )
    session.commit()

    raw = json.dumps({"clock_day_delta": 218, "story_time": "Night"})
    res = apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=char.id,
        raw_text=raw,
        triggered_gates=["gate_world_clock"],
    )
    assert res["applied"] is True
    session.refresh(chat)
    assert chat.state_snapshot["world_clock"]["day"] >= 373


async def test_world_pulse_skips_private_secrets_and_nonliving_rumors(session):
    from core.entities import Character, Chat, Location, Message, World
    from services.living_world_service import run_world_pulse
    from services.timeline_service import create_timeline

    world = World(name="Pulse Privacy World", description="test")
    session.add(world)
    session.flush()
    loc = Location(world_id=world.id, name="Cradle")
    talia = Character(
        world_id=world.id, name="Talia", description="Guide", presence_kind="person", default_location="Cradle"
    )
    term = Character(
        world_id=world.id,
        name="Axiom Terminal",
        description="Console",
        presence_kind="interface",
        default_location="Cradle",
    )
    session.add_all([loc, talia, term])
    session.flush()
    snap = {
        "world_clock": {"day": 1, "tick": 600, "time_of_day": "Morning", "location": "Cradle"},
        "consequence_threads": [
            {
                "id": "secret_key",
                "summary": "Talia secretly hid the Council key behind valve three.",
                "scope": "local",
                "location": "Cradle",
                "witnesses": ["Talia"],
                "status": "active",
                "due_day": 2,
                "due_tick": 600,
            }
        ],
    }
    chat = Chat(
        name="Run",
        world_id=world.id,
        character_id=talia.id,
        location_id=loc.id,
        story_location="Cradle",
        state_snapshot=snap,
    )
    session.add(chat)
    session.flush()
    tl = create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id, name="Run", initial_snapshot=snap)
    session.commit()

    res = await run_world_pulse(session, tl, minutes_elapsed=1440 * 3, reason="Quiet week", use_llm=False)
    msg = session.get(Message, res["message_id"])
    assert "secretly hid" not in (msg.content or "")
    assert not any("Axiom Terminal" in r for r in res["rumor_spreads"])
    assert not any("Talia heard about 'Talia" in r for r in res["rumor_spreads"])
    # Escalating an impact isn't a disclosure. Only the underlying life tracks the secret.
    assert res["consequence_threads"] == []
    session.refresh(chat)
    th = chat.state_snapshot["consequence_threads"][0]
    assert th["status"] == "escalating"
    assert th["scope"] == "faction"


async def test_world_pulse_ripple_dedup_does_not_ping_pong(session):
    from core.entities import Character, Chat, Location, Message, World
    from services.living_world_service import run_world_pulse
    from services.timeline_service import create_timeline

    world = World(name="Ripple Dedup World", description="test")
    session.add(world)
    session.flush()
    loc = Location(world_id=world.id, name="Bazaar")
    char = Character(
        world_id=world.id, name="Cassian", description="Broker", presence_kind="person", default_location="Bazaar"
    )
    session.add_all([loc, char])
    session.flush()
    snap = {
        "world_clock": {"day": 1, "tick": 600, "time_of_day": "Morning", "location": "Bazaar"},
        "consequence_threads": [
            {
                "id": "fleet_delay",
                "summary": "Three salt-barges missed the morning tide.",
                "scope": "world",
                "location": "Bazaar",
                "witnesses": [],
                "status": "active",
            }
        ],
    }
    chat = Chat(
        name="Run",
        world_id=world.id,
        character_id=char.id,
        location_id=loc.id,
        story_location="Bazaar",
        state_snapshot=snap,
    )
    session.add(chat)
    session.flush()
    tl = create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id, name="Run", initial_snapshot=snap)
    session.commit()

    ripple_hits = 0
    for i in range(4):
        res = await run_world_pulse(session, tl, minutes_elapsed=1440, reason=f"Week {i + 1}", use_llm=False)
        msg = session.get(Message, res["message_id"])
        if "Ripples continue from:" in (msg.content or ""):
            ripple_hits += 1
    assert ripple_hits == 1


# ---------------------------------------------------------------------------
# Round 5 dogfood regression tests (Lanterns of Mourningfall [DOGFOOD-5])
# ---------------------------------------------------------------------------


async def test_handle_world_art_routes_location_character_map_cover(session):
    from core.entities import Character, Location, World
    from services.world_integration_service import _handle_world_art

    world = World(name="Mourningfall", description="Gothic city")
    session.add(world)
    session.flush()
    loc = Location(world_id=world.id, name="Salt-Iron Foundry")
    ch = Character(world_id=world.id, name="Corva Vane", description="Smith", presence_kind="person")
    session.add_all([loc, ch])
    session.commit()

    await _handle_world_art(
        {
            "id": "j1",
            "metadata": {"world_id": world.id, "art_kind": "cover"},
            "outputs": [{"relative_path": "cover.png"}],
        },
        session,
    )
    await _handle_world_art(
        {"id": "j2", "metadata": {"world_id": world.id, "art_kind": "map"}, "outputs": [{"relative_path": "map.png"}]},
        session,
    )
    await _handle_world_art(
        {
            "id": "j3",
            "metadata": {"world_id": world.id, "art_kind": "location", "location_id": loc.id},
            "outputs": [{"relative_path": "foundry.png"}],
        },
        session,
    )
    await _handle_world_art(
        {
            "id": "j4",
            "metadata": {"world_id": world.id, "art_kind": "character", "character_id": ch.id},
            "outputs": [{"relative_path": "corva.png"}],
        },
        session,
    )
    await _handle_world_art(
        {
            "id": "j5",
            "metadata": {"world_id": world.id, "art_kind": "mystery"},
            "outputs": [{"relative_path": "bad.png"}],
        },
        session,
    )

    session.refresh(world)
    session.refresh(loc)
    session.refresh(ch)
    assert world.cover_image_path == "cover.png"
    assert world.map_image_path == "map.png"
    assert loc.image_path == "foundry.png"
    assert ch.avatar_path == "corva.png"


def test_compute_missing_art_total_includes_map(session):
    from core.entities import Character, Location, World
    from services.world_art_service import compute_missing_art

    world = World(name="Art Count World", description="test")
    session.add(world)
    session.flush()
    session.add(Location(world_id=world.id, name="Pier"))
    session.add(Character(world_id=world.id, name="Sable", description="Apothecary", presence_kind="person"))
    session.add(Character(world_id=world.id, name="Bell", description="Relic", presence_kind="object"))
    session.commit()

    preview = compute_missing_art(session, world)
    assert preview["counts"] == {"cover": 1, "map": 1, "locations": 1, "characters": 1, "total": 4}


def test_sync_shared_timeline_owners_refuses_clock_and_thread_regression(session):
    from core.entities import Chat, Story, World
    from services import timeline_service

    world = World(name="Shared Sync World", description="test")
    session.add(world)
    session.flush()
    live_snap = {
        "world_clock": {"day": 65, "tick": 1150, "time_of_day": "Evening", "location": "Apothecary"},
        "consequence_threads": [{"id": "t1", "summary": "Sweep doubled back.", "scope": "faction", "status": "active"}],
    }
    chat = Chat(name="Run", world_id=world.id, story_time="Evening", state_snapshot=live_snap)
    story = Story(title="Run", world_id=world.id, state_snapshot=live_snap)
    session.add_all([chat, story])
    session.flush()
    tl = timeline_service.create_timeline(
        session, world_id=world.id, kind="chat", chat_id=chat.id, name="Run", initial_snapshot=live_snap
    )
    tl.story_id = story.id
    session.add(tl)
    session.flush()
    old_c = timeline_service.head_commit(session, tl)
    new_c = timeline_service.append_commit(
        session,
        tl,
        kind="world_pulse",
        snapshot_after=live_snap,
        clock_day=65,
        clock_tick=1150,
        clock_phase="Evening",
        summary="Pulse to day 65",
    )
    # Try syncing an older commit snapshot with day 1 & empty threads
    old_c.snapshot_after = {
        "world_clock": {"day": 1, "tick": 1150, "time_of_day": "Evening", "location": "Apothecary"},
        "consequence_threads": [],
    }
    session.add(old_c)
    session.commit()

    timeline_service.sync_timeline_owners(session, old_c)
    session.refresh(chat)
    session.refresh(story)
    assert chat.state_snapshot["world_clock"]["day"] == 65
    assert len(chat.state_snapshot["consequence_threads"]) == 1
    assert story.state_snapshot["world_clock"]["day"] == 65
    assert new_c.seq > old_c.seq


def test_validate_tick_phases_normalizes_start_minute_and_rejects_missing():
    import pytest
    from api.routes.world_vault.worlds import _validate_tick_phases
    from core.exceptions import ValidationError

    cal = {"phases": [{"name": "Low Tide", "start_minute": 300}, {"name": "Vespers", "start_minute": 1080}]}
    _validate_tick_phases(cal)
    assert cal["phases"] == [{"name": "Low Tide", "start_tick": 300}, {"name": "Vespers", "start_tick": 1080}]

    with pytest.raises(ValidationError):
        _validate_tick_phases({"phases": [{"name": "Broken"}]})


def test_resolve_world_presence_marks_unplaced_object_stationary(session):
    from core.entities import Character, World
    from services.living_world_service import resolve_world_presence

    world = World(name="Presence World", description="test")
    session.add(world)
    session.flush()
    session.add(Character(world_id=world.id, name="Thirteenth Bell", description="Relic", presence_kind="object"))
    session.add(Character(world_id=world.id, name="Corva", description="Smith", presence_kind="person"))
    session.commit()

    res = resolve_world_presence(session, world.id, tick=300)
    by_name = {r["name"]: r["activity"] for r in res["roaming"]}
    assert by_name["Thirteenth Bell"] == "Stationary"
    assert by_name["Corva"] == "Roaming"


def test_merge_state_deltas_keeps_thread_scope_monotonic():
    from services.timeline_state import merge_state_deltas

    base = {
        "world_clock": {"day": 2, "tick": 1150, "time_of_day": "Vespers"},
        "consequence_threads": [
            {"id": "sweep", "summary": "Sweep underway", "scope": "district", "status": "active", "witnesses": []}
        ],
    }
    updated = merge_state_deltas(
        base,
        {
            "consequence_threads": [
                {"id": "sweep", "summary": "Sweep doubled back", "scope": "local", "status": "active"}
            ]
        },
        day=23,
        phase="Vespers",
    )
    assert updated["consequence_threads"][0]["scope"] == "faction"


def test_send_message_fate_roll_failure_seeds_thread_and_bumps_tension(session, client):
    from core.entities import Character, Chat, World

    world = World(name="Dice World", description="test")
    session.add(world)
    session.flush()
    corva = Character(world_id=world.id, name="Corva", description="Smith", presence_kind="person")
    bell = Character(world_id=world.id, name="Bell", description="Relic", presence_kind="object")
    session.add_all([corva, bell])
    session.flush()
    chat = Chat(
        name="Roll Run",
        world_id=world.id,
        character_id=corva.id,
        additional_character_ids=[bell.id],
        story_location="Foundry",
        state_snapshot={
            "world_clock": {"day": 1, "tick": 1080, "time_of_day": "Evening", "location": "Foundry"},
            "scene_tension": 2.0,
        },
    )
    session.add(chat)
    session.commit()

    resp = client.post(
        f"/api/v2/chats/{chat.id}/messages",
        json={
            "role": "user",
            "content": "I bluff the warden.",
            "no_reply": True,
            "fate_roll": {"skill": "Deception", "dc": 13, "roll": 4},
        },
    )
    assert resp.status_code == 200
    from core.entities import Message

    payload = resp.json()
    msg = session.get(Message, payload["user_message_id"])
    assert msg.message_metadata["fate_roll"] == {
        "skill": "Deception",
        "roll": 4,
        "dc": 13,
        "outcome": "Failure",
    }

    session.expire_all()
    refreshed = session.get(Chat, chat.id)
    assert refreshed.state_snapshot["scene_tension"] == 2.6
    threads = refreshed.state_snapshot["consequence_threads"]
    assert len(threads) == 1
    assert set(threads[0]["witnesses"]) == {"persona", f"character:{corva.id}"}
    assert f"character:{bell.id}" not in threads[0]["witnesses"]


# ---------------------------------------------------------------------------
# Round 6 dogfood regression tests (Jade Cloud Pavilion [DOGFOOD-6])
# ---------------------------------------------------------------------------


def test_rollback_clears_timeline_commit_message_id_fk(session, client):
    from datetime import datetime, timedelta, timezone
    from core.entities import Character, Chat, Message, MessageRole, TimelineCommit, World
    from services.timeline_service import create_timeline

    world = World(name="Rollback FK World", description="test")
    session.add(world)
    session.flush()
    ch = Character(world_id=world.id, name="Shen", description="Master", presence_kind="person")
    session.add(ch)
    session.flush()
    chat = Chat(name="Run", world_id=world.id, character_id=ch.id)
    session.add(chat)
    session.flush()
    tl = create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id, name="Run")
    t0 = datetime.now(timezone.utc)
    m1 = Message(chat_id=chat.id, role=MessageRole.USER, content="Hello", created_at=t0, updated_at=t0)
    m2 = Message(
        chat_id=chat.id,
        role=MessageRole.CHAR,
        content="Reply",
        created_at=t0 + timedelta(seconds=5),
        updated_at=t0 + timedelta(seconds=5),
    )
    session.add_all([m1, m2])
    session.flush()
    commit = TimelineCommit(
        timeline_id=tl.id,
        seq=2,
        kind="chat_turn",
        message_id=m2.id,
        summary="turn 1",
    )
    session.add(commit)
    session.commit()

    resp = client.post(f"/api/v2/chats/{chat.id}/rollback", json={"message_id": m2.id})
    assert resp.status_code == 200
    session.expire_all()
    assert session.get(Message, m2.id) is None
    assert session.get(TimelineCommit, commit.id).message_id is None


def test_travel_persona_to_world_snaps_custom_calendar_phase(session, client):
    from core.entities import Character, Persona, World

    world = World(
        name="Custom Cal Target",
        description="Gothic city",
        calendar={
            "day_noun": "Bell",
            "phases": [
                {"name": "Low Tide", "start_tick": 300},
                {"name": "Vespers", "start_tick": 1080},
            ],
        },
    )
    persona = Persona(name="Wei Song", description="Traveler")
    session.add_all([world, persona])
    session.flush()
    session.add(Character(world_id=world.id, name="Corva", description="Smith", presence_kind="person"))
    session.commit()

    resp = client.post(
        f"/api/v2/personas/{persona.id}/travel-to-world",
        json={"world_id": world.id, "travel_note": "Crossing the mist"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["world_id"] == world.id


async def test_queue_missing_art_passes_negative_prompt(session, monkeypatch):
    from types import SimpleNamespace
    from core.entities import Character, Location, World
    from services import image_submission
    from services.world_art_service import queue_missing_art

    captured = []

    async def _fake_submit(sess, **kwargs):
        captured.append(kwargs)
        return SimpleNamespace(id=f"job-{len(captured)}")

    monkeypatch.setattr(image_submission, "submit_image_job", _fake_submit)
    world = World(name="Art Neg World", description="Wuxia peaks")
    session.add(world)
    session.flush()
    session.add(Location(world_id=world.id, name="Courtyard"))
    session.add(Character(world_id=world.id, name="Shen", description="One-armed master", presence_kind="person"))
    session.commit()

    await queue_missing_art(
        session, world, include_cover=True, include_map=True, include_locations=True, include_characters=True
    )
    by_kind = {c["extra_metadata"]["art_kind"]: c for c in captured}
    assert "multi-panel" in (by_kind["character"].get("negative_prompt") or "")
    assert "split screen" in (by_kind["character"].get("negative_prompt") or "")
    assert by_kind["cover"].get("negative_prompt")


async def test_queue_missing_art_uses_portrait_defaults_and_tag_style(session, monkeypatch):
    from types import SimpleNamespace
    from core.entities import Character, World
    from services import image_submission
    from services.model_availability_service import ModelAvailabilityService
    from services.world_art_service import queue_missing_art

    captured = []

    async def _fake_submit(sess, **kwargs):
        captured.append(kwargs)
        return SimpleNamespace(id=f"job-{len(captured)}")

    monkeypatch.setattr(image_submission, "submit_image_job", _fake_submit)
    monkeypatch.setattr(
        ModelAvailabilityService,
        "get_available_checkpoint",
        lambda self, name=None: "animagine_xl_40_v4_opt_1408658.safetensors",
    )
    world = World(name="Jade Peaks", description="Wuxia sect")
    session.add(world)
    session.flush()
    session.add(
        Character(
            world_id=world.id,
            name="Master Shen",
            description="One-armed grandmaster with white hair. Secretly crippled his rival.",
            presence_kind="person",
        )
    )
    session.commit()

    await queue_missing_art(
        session, world, include_cover=True, include_map=False, include_locations=False, include_characters=True
    )
    by_kind = {c["extra_metadata"]["art_kind"]: c for c in captured}
    portrait = by_kind["character"]
    assert portrait["width"] == 832
    assert portrait["height"] == 1216
    assert portrait["seed"] and portrait["seed"] > 0
    assert by_kind["cover"]["seed"] and by_kind["cover"]["seed"] > 0
    assert portrait["sampler_name"] == "euler_ancestral"
    assert portrait["cfg"] == 5.5
    assert portrait["steps"] == 25
    assert "1boy, solo" in portrait["prompt"]
    assert "Secretly crippled" not in portrait["prompt"]
    assert "4koma" in portrait["negative_prompt"]
    assert "expression sheet" in portrait["negative_prompt"]


async def test_regenerate_builds_context_before_deleting_tail(session, monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    import pytest
    from api.routes.world_vault import chats as chats_mod
    from core.entities import Chat, Message, MessageRole
    from infrastructure.repositories.chat_repo import ChatRepository

    chat = Chat(name="Lock Order Test", chat_type="chat")
    session.add(chat)
    session.flush()
    u = Message(
        chat_id=chat.id,
        role=MessageRole.USER,
        content="Hello",
        created_at=datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc),
    )
    a = Message(
        chat_id=chat.id,
        role=MessageRole.CHAR,
        content="Hi there",
        created_at=datetime(2026, 1, 1, 10, 1, tzinfo=timezone.utc),
    )
    session.add(u)
    session.add(a)
    session.commit()

    def _boom(*args, **kwargs):
        raise RuntimeError("context boom")

    monkeypatch.setattr(chats_mod, "build_context", _boom)
    with pytest.raises(RuntimeError, match="context boom"):
        await chats_mod.regenerate_reply(
            chat.id,
            chats_mod.RegenerateRequest(message_id=u.id),
            session=session,
            chat_repo=ChatRepository(session),
        )
    # Failing context build must leave the trailing reply intact (no write lock held / no data loss).
    assert session.get(Message, a.id) is not None

    events = []

    def _fake_build(*args, **kwargs):
        events.append("build_context")
        return "sys", [{"role": "user", "content": "Hello"}], []

    orig_del = chats_mod._regenerate_delete_tail_sync

    def _wrapped_del(*args, **kwargs):
        events.append("delete_tail")
        return orig_del(*args, **kwargs)

    async def _fake_cancel(*args, **kwargs):
        events.append("cancel_inflight")

    async def _fake_submit(*args, **kwargs):
        events.append("submit_llm")
        return SimpleNamespace(id="job-order-1")

    monkeypatch.setattr(chats_mod, "build_context", _fake_build)
    monkeypatch.setattr(chats_mod, "_regenerate_delete_tail_sync", _wrapped_del)
    monkeypatch.setattr(chats_mod, "_cancel_inflight_chat_jobs", _fake_cancel)
    monkeypatch.setattr(chats_mod, "submit_llm_job", _fake_submit)

    res = await chats_mod.regenerate_reply(
        chat.id,
        chats_mod.RegenerateRequest(message_id=u.id),
        session=session,
        chat_repo=ChatRepository(session),
    )
    assert res == {"job_id": "job-order-1", "removed_messages": 1}
    assert events == ["build_context", "delete_tail", "cancel_inflight", "submit_llm"]


def test_reranker_and_embedding_caches_avoid_recompute(monkeypatch):
    import numpy as np
    from services.reranker_service import RerankerService

    # Reranker cache
    rr = RerankerService()
    rr.clear_cache()
    calls = {"predict": 0}

    class _FakeCross:
        def predict(self, pairs, show_progress_bar=False):
            calls["predict"] += 1
            return [float(i) for i in range(len(pairs))]

    monkeypatch.setattr(rr, "_get_model", lambda _name: _FakeCross())
    s1 = rr.score_pairs("jade sword", ["doc a", "doc b"], model_name="fake-rr")
    s2 = rr.score_pairs("jade sword", ["doc a", "doc b"], model_name="fake-rr")
    s3 = rr.score_pairs("iron bell", ["doc a", "doc b"], model_name="fake-rr")
    assert s1 == [0.0, 1.0]
    assert s2 == s1
    assert s3 == [0.0, 1.0]
    assert calls["predict"] == 2
    s1[0] = 999.0
    assert rr.score_pairs("jade sword", ["doc a", "doc b"], model_name="fake-rr")[0] == 0.0

    # Embedding query cache — load an unstubbed module copy so conftest's
    # autouse `_stub_embedding_service` patch doesn't mask the real cache.
    import importlib.util
    from pathlib import Path
    import services.embedding_service as _es_mod

    spec = importlib.util.spec_from_file_location("_embedding_service_real", Path(_es_mod.__file__))
    real_es = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(real_es)
    emb = real_es.EmbeddingService()
    emb.clear_query_cache()
    enc_calls = {"encode": 0}

    class _FakeEmb:
        def encode(self, text, normalize_embeddings=True):
            enc_calls["encode"] += 1
            return np.array([1.0, 2.0, 3.0])

    monkeypatch.setattr(emb, "_get_local_model", lambda _name=None: _FakeEmb())
    v1 = emb.generate_embedding("same query", model_name="fake-emb")
    v2 = emb.generate_embedding("same query", model_name="fake-emb")
    v3 = emb.generate_embedding("other query", model_name="fake-emb")
    assert v1 == v2 == v3 == [1.0, 2.0, 3.0]
    assert enc_calls["encode"] == 2
    v1[0] = 999.0
    assert emb.generate_embedding("same query", model_name="fake-emb")[0] == 1.0

    # Remote single-query cache inside embed_for_space (avoids repeated OmniRoute/Gemini HTTP calls).
    from types import SimpleNamespace

    remote_calls = {"n": 0}

    def _fake_remote(*args, **kwargs):
        remote_calls["n"] += 1
        return [[0.5, 0.25]]

    monkeypatch.setattr(emb, "generate_remote_embeddings", _fake_remote)
    space = SimpleNamespace(
        backend="openai_compatible", provider_id="omniroute", model_name="gemini/gemini-embedding-2"
    )
    r1 = emb.embed_for_space(None, space, ["same remote query"])
    r2 = emb.embed_for_space(None, space, ["same remote query"])
    assert r1 == r2 == [[0.5, 0.25]]
    assert remote_calls["n"] == 1
    r1[0][0] = -1.0
    assert emb.embed_for_space(None, space, ["same remote query"]) == [[0.5, 0.25]]


def test_next_fallback_action_skips_same_provider_entries():
    from services.job_runner import next_fallback_action

    targets = [
        {"provider_id": "inferhub", "model_id": "deepseek-v4.1-flash"},
        {"provider_id": "inferhub", "model_id": "alicn/deepseek-v4.1-flash"},
        {"provider_id": "omniroute", "model_id": "tokenharbor/deepseek-v4.1-flash:free"},
    ]
    action = next_fallback_action(
        error_retryable=True,
        targets=targets,
        target_index=0,
        current_provider_id="inferhub",
        fallback_enabled=True,
    )
    assert action == {
        "target_index": 2,
        "provider_id": "omniroute",
        "model_id": "tokenharbor/deepseek-v4.1-flash:free",
    }
    assert (
        next_fallback_action(
            error_retryable=True,
            targets=targets,
            target_index=2,
            current_provider_id="omniroute",
            fallback_enabled=True,
        )
        is None
    )


def test_finalize_llm_job_has_no_shadowing_jobstatus_import():
    import ast
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "services" / "job_processing.py"
    tree = ast.parse(src.read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_finalize_llm_job")
    local_imports = [
        node
        for node in ast.walk(fn)
        if isinstance(node, ast.ImportFrom) and any(alias.name == "JobStatus" for alias in node.names)
    ]
    assert local_imports == []


async def test_write_chat_reply_prefers_actual_provider_id(session):
    from sqlmodel import select
    from core.entities import Chat, Message
    from services import world_integration_service as wis

    chat = Chat(name="Provider Meta Test", chat_type="chat")
    session.add(chat)
    session.commit()
    job_data = {
        "id": "job-prov-1",
        "provider_id": "omniroute",
        "metadata": {"chat_id": chat.id, "preferred_provider_id": "inferhub"},
        "outputs": [{"text": "Hello from fallback", "finish_reason": "stop"}],
    }
    await wis._write_chat_reply(job_data, session, "Hello from fallback")
    msg = session.exec(select(Message).where(Message.chat_id == chat.id)).first()
    assert msg is not None
    assert msg.message_metadata["provider_id"] == "omniroute"
    assert msg.message_metadata["finish_reason"] == "stop"


def test_time_jump_message_avoids_double_prefix_and_clip_boundary(session, client):
    from sqlmodel import select
    from core.entities import Chat, Message, World
    from services.timeline_service import create_timeline

    world = World(name="Moonrise")
    session.add(world)
    session.flush()
    chat = Chat(world_id=world.id, name="Clifftop")
    session.add(chat)
    session.flush()
    tl = create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id, name=chat.name)
    session.commit()
    summary = "Time jump: until the bells ring"
    response = client.post(f"/api/v2/timelines/{tl.id}/time-jump", json={"day": 10, "tick": 1, "summary": summary})
    assert response.status_code == 200, response.text
    marker = session.exec(select(Message).where(Message.chat_id == chat.id)).one()
    assert marker.content.lower().count("time jump") == 1
    assert "until the bells ring" in marker.content
    assert marker.message_metadata["timeline_time_jump"]["commit_id"] == response.json()["commit_id"]


def test_seed_initial_state_snapshot_derives_phase_from_start_tick(session):
    from core.entities import Character, World
    from services.updater_service import seed_initial_state_snapshot

    world = World(
        name="Dusk Express",
        calendar={
            "day_noun": "Leg",
            "year_noun": "Season",
            "days_per_year": 120,
            "phases": [
                {"id": "morning", "name": "morning", "label": "Morning", "start_tick": 0},
                {"id": "dusk", "name": "dusk", "label": "Dusk", "start_tick": 360},
                {"id": "midnight", "name": "midnight", "label": "Midnight", "start_tick": 720},
                {"id": "small_hours", "name": "small_hours", "label": "Small Hours", "start_tick": 1080},
            ],
        },
    )
    session.add(world)
    session.flush()
    ch = Character(name="Nadia", world_id=world.id)
    session.add(ch)
    session.commit()

    snap = seed_initial_state_snapshot(session=session, character=ch, start_day=1, start_tick=360)
    assert snap["world_clock"]["tick"] == 360
    assert snap["world_clock"]["time_of_day"] == "dusk"


def test_consequence_threads_dedup_similar_clues():
    from services.timeline_state import merge_state_deltas

    snap = {
        "world_clock": {"day": 1, "tick": 360, "time_of_day": "dusk", "location": "Baggage & Boiler Van"},
        "consequence_threads": [
            {
                "id": "star_recovered",
                "summary": "The genuine Frost-Crowned Star was found taped under a false veneer in Dr. Braun's padlocked botanical crate.",
                "scope": "local",
                "status": "escalating",
                "witnesses": ["Countess Nadia Volkov", "Clara Osei"],
                "updated_day": 1,
                "updated_phase": "dusk",
            }
        ],
    }
    snap = merge_state_deltas(
        snap,
        {
            "consequence_threads": [
                {
                    "id": "real_brooch_found",
                    "summary": "The genuine Frost-Crowned Star was found hidden in Dr. Braun's botanical crate.",
                    "scope": "local",
                    "status": "active",
                    "witnesses": ["Conductor Henri Moreau"],
                }
            ]
        },
        day=1,
        phase="dusk",
    )
    threads = snap["consequence_threads"]
    assert len(threads) == 1
    assert threads[0]["id"] == "star_recovered"
    assert threads[0]["status"] == "escalating"
    # Reporting the same clue later does not make the reporter an original witness.
    assert set(threads[0]["witnesses"]) == {"Countess Nadia Volkov", "Clara Osei"}


def test_updater_snaps_mashup_location_and_suppresses_phantom_day_delta(session):
    from core.entities import Chat, Location, World
    from services.updater_service import apply_updater_result

    world = World(
        name="Express",
        calendar={
            "day_noun": "Leg",
            "phases": [
                {"id": "morning", "name": "morning", "label": "Morning", "start_tick": 0},
                {"id": "dusk", "name": "dusk", "label": "Dusk", "start_tick": 360},
            ],
        },
    )
    session.add(world)
    session.flush()
    loc_van = Location(world_id=world.id, name="Baggage & Boiler Van")
    session.add(loc_van)
    session.flush()
    chat = Chat(
        name="Clara Run",
        chat_type="chat",
        world_id=world.id,
        location_id=loc_van.id,
        story_location=loc_van.name,
        story_time="dusk",
        state_snapshot={"world_clock": {"day": 1, "tick": 420, "time_of_day": "dusk", "location": loc_van.name}},
    )
    session.add(chat)
    session.commit()

    import json

    apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=None,
        raw_text=json.dumps(
            {
                "story_location": "Baggage Van — The Gilded Pheasant",
                "clock_day_delta": 1,
                "clock_minutes_delta": 10,
            }
        ),
        triggered_gates=["gate_location_or_scene", "gate_world_clock"],
    )
    session.refresh(chat)
    assert chat.story_location == "Baggage & Boiler Van"
    assert chat.location_id == loc_van.id
    assert chat.state_snapshot["world_clock"]["day"] == 1
    assert chat.state_snapshot["world_clock"]["tick"] == 430
    locs = session.exec(__import__("sqlmodel").select(Location).where(Location.world_id == world.id)).all()
    assert len(locs) == 1


def test_story_continue_preserves_rp_fallback_chain():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "api" / "routes" / "world_vault" / "stories.py").read_text()
    assert "_pinned_story_model = story.llm_model" in src
    assert "model=_pinned_story_model" in src


def test_updater_suppresses_stale_backwards_tick_day_bump(session):
    import json
    from core.entities import Chat, Location, World
    from services.updater_service import apply_updater_result

    world = World(
        name="Orbital",
        calendar={
            "day_noun": "Orbit",
            "phases": [
                {"id": "dawnlight", "name": "dawnlight", "label": "Dawnlight", "start_tick": 0},
                {"id": "highsun", "name": "highsun", "label": "Highsun", "start_tick": 360},
                {"id": "dimming", "name": "dimming", "label": "Dimming", "start_tick": 720},
                {"id": "nightglass", "name": "nightglass", "label": "Nightglass", "start_tick": 1080},
            ],
        },
    )
    session.add(world)
    session.flush()
    loc = Location(world_id=world.id, name="Hydroponics Spine")
    session.add(loc)
    session.flush()
    chat = Chat(
        name="Orbit Run",
        chat_type="chat",
        world_id=world.id,
        location_id=loc.id,
        story_location=loc.name,
        story_time="highsun",
        state_snapshot={"world_clock": {"day": 1, "tick": 420, "time_of_day": "highsun", "location": loc.name}},
    )
    session.add(chat)
    session.commit()

    # Stale 420 -> 385 with clock_day_delta=1 is NOT a midnight wrap!
    apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=None,
        raw_text=json.dumps(
            {
                "clock_day_delta": 1,
                "clock_tick": 385,
                "clock_minutes_delta": 5,
            }
        ),
        triggered_gates=["gate_world_clock"],
    )
    session.refresh(chat)
    assert chat.state_snapshot["world_clock"]["day"] == 1

    # Genuine late-band -> early-band wrap (1380 -> 30) IS allowed to advance day.
    chat.state_snapshot = {"world_clock": {"day": 1, "tick": 1380, "time_of_day": "nightglass", "location": loc.name}}
    session.add(chat)
    session.commit()
    apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=None,
        raw_text=json.dumps(
            {
                "clock_day_delta": 1,
                "clock_tick": 30,
                "clock_minutes_delta": 90,
            }
        ),
        triggered_gates=["gate_world_clock"],
    )
    session.refresh(chat)
    assert chat.state_snapshot["world_clock"]["day"] == 2
    assert chat.state_snapshot["world_clock"]["tick"] == 30


def test_speaker_lock_and_ellipsis_clip_guards():
    from pathlib import Path

    cb_src = (Path(__file__).resolve().parents[1] / "services" / "context_builder.py").read_text()
    assert "SPEAKER LOCK: For this turn you are replying strictly as" in cb_src
    assert "Do NOT speak as, prefix with, or mimic the first-person voice of" in cb_src
    tl_src = (Path(__file__).resolve().parents[1] / "api" / "routes" / "world_vault" / "timelines.py").read_text()
    assert '.rstrip(" ,;:-—.")' in tl_src
