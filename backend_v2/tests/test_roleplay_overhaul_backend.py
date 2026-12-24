"""Tests for the Living World Roleplay System Overhaul backend contracts:
- Phase 1: Lorebook always_on vs strict triggered gating & passive framing
- Phase 2: Rich Scenario bundles (opening & transfer), 1-click /launch,
           /transfer-scenario checkpoints, and Time Loop rewind + context injection
"""

from __future__ import annotations

from core.entities import (
    Character,
    Chat,
    Location,
    Lorebook,
    LorebookEntry,
    Persona,
    Scenario,
    Story,
    Timeline,
    World,
)
from services import timeline_service
from services.context_builder import build_system_prompt_sections


def _seed_world(session, name="Test World"):
    world = World(name=name, description="A living world.")
    session.add(world)
    session.flush()
    loc = Location(name="Market Square", description="Bustling plaza.", world_id=world.id)
    char = Character(
        name="Eleanora",
        description="A sharp-tongued rival.",
        personality="Stubborn yet secretly kind.",
        first_mes="You're late, {{user}}.",
        world_id=world.id,
        default_location="Market Square",
    )
    persona = Persona(name="Kael", description="A reluctant transfer student.", world_id=world.id)
    lb = Lorebook(name="World Codex", world_id=world.id)
    session.add_all([loc, char, persona, lb])
    session.commit()
    session.refresh(world)
    session.refresh(loc)
    session.refresh(char)
    session.refresh(persona)
    session.refresh(lb)
    return world, loc, char, persona, lb


def test_scenario_opening_bundle_launch_chat_and_story(client, session):
    world, loc, char, persona, lb = _seed_world(session)

    create_resp = client.post(
        "/api/v2/scenarios",
        json={
            "name": "First Encounter at Dawn",
            "description": "Meeting Eleanora in Market Square.",
            "prompt_template": "The morning mist hangs low over the plaza.",
            "world_id": world.id,
            "scenario_kind": "opening",
            "character_ids": [char.id],
            "location_id": loc.id,
            "start_day": 2,
            "start_phase": "Dawn",
            "lorebook_ids": [lb.id],
            "suggested_persona_id": persona.id,
            "opening_message": "Hey {{user}}, thought you'd never show.",
        },
    )
    assert create_resp.status_code == 200, create_resp.text
    scen_id = create_resp.json()["id"]

    # Launch as Chat
    chat_launch = client.post(f"/api/v2/scenarios/{scen_id}/launch", json={"mode": "chat"})
    assert chat_launch.status_code == 200, chat_launch.text
    chat_data = chat_launch.json()
    assert chat_data["mode"] == "chat"
    assert chat_data["chat_id"]
    assert chat_data["timeline_id"]

    chat = session.get(Chat, chat_data["chat_id"])
    assert chat is not None
    assert chat.character_id == char.id
    assert chat.location_id == loc.id
    assert chat.persona_id == persona.id
    assert chat.persona_name == "Kael"
    assert chat.active_lorebook_ids == [lb.id]
    assert chat.state_snapshot["world_clock"]["day"] == 2

    # Launch as Story
    story_launch = client.post(f"/api/v2/scenarios/{scen_id}/launch", json={"mode": "story"})
    assert story_launch.status_code == 200, story_launch.text
    story_data = story_launch.json()
    assert story_data["mode"] == "story"
    assert story_data["story_id"]
    story = session.get(Story, story_data["story_id"])
    assert story is not None
    assert story.character_ids == [char.id]
    assert story.location_ids == [loc.id]
    assert story.statekeeper_enabled is True


def test_transfer_scenario_bridges_chat_to_story_and_back(client, session):
    world, loc, char, persona, lb = _seed_world(session)

    scen = Scenario(
        name="Opening",
        prompt_template="Start.",
        world_id=world.id,
        scenario_kind="opening",
        character_ids=[char.id],
        location_id=loc.id,
        start_day=1,
        start_phase="Morning",
        suggested_persona_id=persona.id,
    )
    session.add(scen)
    session.commit()

    launched = client.post(f"/api/v2/scenarios/{scen.id}/launch", json={"mode": "chat"}).json()
    tl_id = launched["timeline_id"]
    chat = session.get(Chat, launched["chat_id"])
    chat.state_snapshot = {
        **chat.state_snapshot,
        "inventory": ["Silver Key"],
        "world_clock": {"day": 3, "tick": 1140, "time_of_day": "Evening", "location": loc.name},
    }
    session.add(chat)
    tl = session.get(Timeline, tl_id)
    timeline_service.append_commit(
        session,
        tl,
        kind="chat_turn",
        snapshot_after=chat.state_snapshot,
        clock_day=3,
        clock_tick=1140,
        clock_phase="Evening",
        clock_location_id=loc.id,
        clock_location_label=loc.name,
        summary="Found the Silver Key in the plaza.",
        sealed=True,
    )
    session.commit()

    # Mint a Transfer Scenario and immediately launch into Story mode
    xfer = client.post(
        f"/api/v2/timelines/{tl_id}/transfer-scenario",
        json={"launch_mode": "story", "handoff_summary": "Kael acquired the Silver Key."},
    )
    assert xfer.status_code == 200, xfer.text
    body = xfer.json()
    assert body["scenario"]["scenario_kind"] == "transfer"
    assert body["scenario"]["source_timeline_id"] == tl_id
    assert body["launched"]["mode"] == "story"

    story = session.get(Story, body["launched"]["story_id"])
    assert story is not None
    assert "Silver Key" in (story.state_snapshot.get("inventory") or [])
    story_tl = session.get(Timeline, body["launched"]["timeline_id"])
    assert story_tl.forked_from_timeline_id == tl_id


def test_time_loop_rewind_preserves_persona_skills_and_injects_context(client, session):
    world, loc, char, persona, _ = _seed_world(session)

    chat = Chat(
        name="Loop Chat",
        character_id=char.id,
        world_id=world.id,
        persona_id=persona.id,
        persona_name=persona.name,
        location_id=loc.id,
        story_location=loc.name,
        state_snapshot={
            "world_clock": {"day": 1, "tick": 480, "time_of_day": "Morning", "location": loc.name},
            "inventory": ["Apple"],
            "user_skills": ["Observation"],
        },
    )
    session.add(chat)
    session.flush()
    tl = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        name="Loop Chat",
        start_day=1,
        start_phase="Morning",
        start_tick=480,
        start_location_id=loc.id,
        start_location_label=loc.name,
        initial_snapshot=chat.state_snapshot,
    )
    genesis_id = tl.head_commit_id
    chat.timeline_id = tl.id

    # Advance to Day 5 with new skill + sword
    future_snap = {
        "world_clock": {
            "day": 5,
            "tick": 1200,
            "time_of_day": "Night",
            "location": loc.name,
            "chronology_log": [{"day": 5, "event": "The tower collapsed."}],
        },
        "inventory": ["Apple", "Runeblade"],
        "user_skills": ["Observation", "Swordsmanship"],
    }
    chat.state_snapshot = future_snap
    session.add(chat)
    timeline_service.append_commit(
        session,
        tl,
        kind="chat_turn",
        snapshot_after=future_snap,
        clock_day=5,
        clock_tick=1200,
        clock_phase="Night",
        summary="Tower fell.",
        sealed=True,
    )
    session.commit()

    # Trigger Time Loop Rewind back to genesis, retaining inventory
    resp = client.post(
        f"/api/v2/timelines/{tl.id}/rewind",
        json={
            "commit_id": genesis_id,
            "mode": "time_loop",
            "retain_inventory": True,
            "loop_note": "Woke up before the collapse.",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["mode"] == "time_loop"
    assert data["loop_count"] == 1

    session.refresh(chat)
    assert chat.state_snapshot["world_clock"]["day"] == 1
    assert "Swordsmanship" in chat.state_snapshot["user_skills"]
    assert "Runeblade" in chat.state_snapshot["inventory"]
    assert chat.state_snapshot["time_loop"]["loop_count"] == 1

    # Time-loop awareness is persona-only, not a secret block still sent to the actor.
    actor_sections = build_system_prompt_sections(
        character=char,
        state_snapshot={**chat.state_snapshot, "scene_character_ids": [char.id]},
        viewer=f"character:{char.id}",
        session=session,
    )
    assert "The tower collapsed." not in str(actor_sections)
    sections = build_system_prompt_sections(
        character=char,
        state_snapshot=chat.state_snapshot,
        viewer="persona",
        session=session,
    )
    loop_sections = [s for s in sections if s["key"] == "time_loop"]
    assert len(loop_sections) == 1
    assert "ONLY User remembers" in loop_sections[0]["content"]
    assert "The tower collapsed." in loop_sections[0]["content"]


def test_lorebook_passive_framing_and_strict_gating_in_context_builder(session):
    world, loc, char, _, lb = _seed_world(session)
    e_hobby = LorebookEntry(
        lorebook_id=lb.id,
        keys=["chess"],
        content="Eleanora loves playing chess.",
        always_on=False,
    )
    e_rule = LorebookEntry(
        lorebook_id=lb.id,
        keys=["physics"],
        content="Sunlight weakens shadow magic.",
        always_on=True,
    )
    session.add_all([e_hobby, e_rule])
    session.commit()

    sections = build_system_prompt_sections(
        session=session,
        character=char,
        lorebook_ids=[lb.id],
        _lorebook_query="I shift gears and drive down the wet highway.",
    )
    lore_sec = next(s for s in sections if s["key"] == "lorebook")
    assert "Passive Background Reference" in lore_sec["content"]
    assert "Sunlight weakens shadow magic." in lore_sec["content"]
    assert "chess" not in lore_sec["content"]


def test_world_re_enrich_and_visual_cover_fallback(client, session):
    world = World(name="Bare World", description="Needs enrichment.")
    session.add(world)
    session.flush()
    loc = Location(name="Old Pier", description="Misty pier.", image_path="/images/pier.png", world_id=world.id)
    char = Character(
        name="Sera",
        description="A dockworker.",
        first_mes="The fog is thick tonight, {{user}}.",
        alternate_greetings=["Meet me at the warehouse instead."],
        avatar_path="/images/sera.png",
        world_id=world.id,
    )
    session.add_all([loc, char])
    session.commit()

    # Check visual cover fallback in GET /worlds
    worlds_resp = client.get("/api/v2/worlds")
    assert worlds_resp.status_code == 200
    w_row = next(w for w in worlds_resp.json() if w["id"] == world.id)
    assert w_row["resolved_cover_image_path"] == "/images/pier.png"
    assert len(w_row["preview_avatars"]) == 1

    # Preview is read-only; accepted proposals are applied explicitly.
    re_resp = client.post(f"/api/v2/worlds/{world.id}/re-enrich", json={"use_ai": False})
    assert re_resp.status_code == 200, re_resp.text
    preview = re_resp.json()
    assert preview["base_revision"] == 0
    assert preview["review_id"]
    assert preview["proposals"]
    scenario_proposals = [row for row in preview["proposals"] if row["op"] == "create" and row["kind"] == "scenario"]
    assert [row["value"]["opening_message"] for row in scenario_proposals] == [
        "The fog is thick tonight, {{user}}.",
        "Meet me at the warehouse instead.",
    ]

    apply_resp = client.post(
        f"/api/v2/worlds/{world.id}/re-enrich/apply",
        json={
            "base_revision": preview["base_revision"],
            "review_id": preview["review_id"],
            "proposals": preview["proposals"],
        },
    )
    assert apply_resp.status_code == 200, apply_resp.text
    applied = apply_resp.json()
    assert applied["world_revision"] == 1
    assert len(applied["created"].get("persona", [])) == 1
    assert len(applied["created"].get("scenario", [])) == 2

    # Dashboard returns personas + enriched scenarios + resolved cover
    dash = client.get(f"/api/v2/worlds/{world.id}/dashboard").json()
    assert dash["resolved_cover_image_path"] == "/images/pier.png"
    assert len(dash["personas"]) == 1
    assert len(dash["scenarios"]) == 2
    assert dash["scenarios"][0]["scenario_kind"] == "opening"
    assert dash["scenarios"][0]["location_id"] == loc.id
    assert dash["scenarios"][0]["suggested_persona_id"] == dash["personas"][0]["id"]
    launch_resp = client.post(f"/api/v2/scenarios/{dash['scenarios'][0]['id']}/launch", json={"mode": "chat"})
    assert launch_resp.status_code == 200, launch_resp.text
    launch = launch_resp.json()
    assert launch["mode"] == "chat"
    assert launch["chat_id"] and launch["timeline_id"]
