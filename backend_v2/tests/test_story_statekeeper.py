"""Tests for unified Story Mode Statekeeper & bidirectional Chat <-> Story state handoff."""

from __future__ import annotations

import json
from sqlmodel import select

from core.entities import Character, Location, Scenario, Story, World
from services import timeline_service
from services.context_builder import story_context_kwargs
from services.updater_service import apply_story_updater_result, infer_story_beat_gates
from services.world_ownership import link_to_world


def _seed_story(session, client):
    world = World(
        name="Mistvale",
        calendar={
            "day_noun": "Day",
            "hours_per_day": 24,
            "minutes_per_hour": 60,
            "phases": [
                {"name": "Dawn", "start_tick": 300},
                {"name": "Morning", "start_tick": 480},
                {"name": "Evening", "start_tick": 1080},
                {"name": "Night", "start_tick": 1320},
            ],
            "tick_phases": ["Night"],
        },
    )
    session.add(world)
    session.flush()

    char = Character(name="Rowan", description="A cautious ranger.")
    loc = Location(name="Pine Outpost", description="A wooden watchtower.")
    scen = Scenario(name="Winter Watch", description="Storm clouds gather over the ridge.")
    link_to_world(session, char, world.id)
    link_to_world(session, loc, world.id)
    link_to_world(session, scen, world.id)
    session.add(char)
    session.add(loc)
    session.add(scen)
    session.commit()

    resp = client.post(
        "/api/v2/stories",
        json={
            "title": "The Mistvale Chronicles",
            "world_id": world.id,
            "character_ids": [char.id],
            "location_ids": [loc.id],
            "scenario_id": scen.id,
            "start_day": 1,
            "start_tick": 1080,
            "require_anchor": True,
        },
    )
    assert resp.status_code == 200, resp.text
    return world, char, loc, scen, resp.json()


def test_story_statekeeper_updates_snapshot_clock_and_phase_crossing(client, session):
    world, _, _, _, story_json = _seed_story(session, client)
    story_id = story_json["id"]

    gates = infer_story_beat_gates(
        "Night fell hard as Rowan entered the Sunken Shrine, shivering in the storm and clutching a rusted brass key."
    )
    assert "gate_world_clock" in gates
    assert "gate_location_or_scene" in gates
    assert "gate_inventory_or_items" in gates
    assert "gate_weather_environment" in gates

    deltas = {
        "story_location": "Sunken Shrine",
        "story_time": "22:30",
        "clock_day_delta": 1,
        "character_mood": "Tense & alert",
        "weather": "Driving rainstorm",
        "inventory_add": ["Rusted Brass Key"],
        "scene_summary": "Rowan reached the Sunken Shrine at nightfall.",
        "chronology_event": "Entered the Sunken Shrine with the brass key.",
    }
    res = apply_story_updater_result(
        session,
        story_id=story_id,
        raw_text=json.dumps(deltas),
        triggered_gates=gates,
    )
    assert res["applied"] is True

    story = session.get(Story, story_id)
    assert story is not None
    snap = story.state_snapshot
    assert snap["character_mood"] == "Tense & alert"
    assert snap["weather"] == "Driving rainstorm"
    assert "Rusted Brass Key" in snap["inventory"]
    assert snap["world_clock"]["day"] == 2
    assert snap["world_clock"]["tick"] == 22 * 60 + 30
    assert snap["world_clock"]["time_of_day"] == "Night"
    assert snap["world_clock"]["location"] == "Sunken Shrine"

    # New location was auto-materialized in Mistvale and linked to the Story
    shrine = session.exec(select(Location).where(Location.name == "Sunken Shrine", Location.world_id == world.id)).first()
    assert shrine is not None
    assert shrine.id in (story.location_ids or [])

    # Phase crossing into "Night" emitted a world_tick commit
    tl = timeline_service.timeline_for_story(session, story)
    assert tl is not None
    commits = timeline_service.commits_of(session, tl)
    assert any(c.kind == "world_tick" and c.clock_phase == "Night" for c in commits)

    # story_context_kwargs exposes live state_snapshot, location, and time
    kwargs = story_context_kwargs(story, session=session)
    assert kwargs["story_location"] == "Sunken Shrine"
    assert kwargs["story_time"] == "Night"
    assert kwargs["state_snapshot"]["character_mood"] == "Tense & alert"


def test_bidirectional_chat_story_handoff_preserves_state_snapshot(client, session):
    _, _, _, _, story_json = _seed_story(session, client)
    story_id = story_json["id"]

    # Update story snapshot & toggle statekeeper via PUT
    upd = client.put(
        f"/api/v2/stories/{story_id}",
        json={
            "statekeeper_enabled": False,
            "state_snapshot": {
                "character_mood": "Determined",
                "inventory": ["Silver Lantern"],
                "world_clock": {"day": 4, "tick": 540, "time_of_day": "Morning", "location": "Pine Outpost"},
            },
        },
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["statekeeper_enabled"] is False
    assert upd.json()["state_snapshot"]["inventory"] == ["Silver Lantern"]

    # Story -> Chat handoff preserves full state_snapshot
    chat_resp = client.post(f"/api/v2/stories/{story_id}/start-chat", json={})
    assert chat_resp.status_code == 200, chat_resp.text
    chat_id = chat_resp.json()["chat_id"]
    chat_get = client.get(f"/api/v2/chats/{chat_id}")
    assert chat_get.status_code == 200
    chat_data = chat_get.json()
    assert chat_data["state_snapshot"]["character_mood"] == "Determined"
    assert "Silver Lantern" in chat_data["state_snapshot"]["inventory"]

    # Chat -> Story export preserves full state_snapshot directly on Story
    export_resp = client.post(f"/api/v2/chats/{chat_id}/export-story")
    assert export_resp.status_code == 200, export_resp.text
    exported_story_id = export_resp.json()["story_id"]
    exported_story = client.get(f"/api/v2/stories/{exported_story_id}").json()
    assert exported_story["state_snapshot"]["character_mood"] == "Determined"
    assert "Silver Lantern" in exported_story["state_snapshot"]["inventory"]
