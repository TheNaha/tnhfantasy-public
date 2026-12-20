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
    m2 = SimpleNamespace(id="m2", content="Walked to Ledger Hall", created_at=base + timedelta(minutes=5), message_metadata={})
    m3 = SimpleNamespace(id="m3", content="Defaulted at 13:33", created_at=base + timedelta(minutes=10), message_metadata={})
    rw = SimpleNamespace(
        id="rw1",
        content="— time loop #1 —",
        created_at=base + timedelta(minutes=12),
        message_metadata={"timeline_rewind": {"target_message_id": "m1", "target_created_at": base.isoformat()}},
    )
    m4 = SimpleNamespace(id="m4", content="New turn after rewind", created_at=base + timedelta(minutes=15), message_metadata={})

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
