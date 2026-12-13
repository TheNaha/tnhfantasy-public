"""Tests for Living World schedules, location-graph travel, and presence resolution."""

from __future__ import annotations

from core.entities import Character, Location, Timeline, World, WorldEdge
from services import timeline_service
from services.context_builder import build_system_prompt_sections
from services.living_world_service import compute_travel_path, resolve_present_characters
from services.world_ownership import link_to_world


def _seed_living_world(session):
    world = World(
        name="Cinderport",
        description="A misty harbor city built on volcanic basalt.",
        calendar={
            "day_noun": "Day",
            "hours_per_day": 24,
            "minutes_per_hour": 60,
            "phases": [
                {"name": "Dawn", "start_tick": 300},
                {"name": "Morning", "start_tick": 480},
                {"name": "Afternoon", "start_tick": 780},
                {"name": "Evening", "start_tick": 1080},
                {"name": "Night", "start_tick": 1320},
            ],
            "tick_phases": ["Evening"],
        },
    )
    session.add(world)
    session.flush()

    harbor = Location(name="Iron Harbor", map_x=0.2, map_y=0.5, description="Busy docks.")
    market = Location(name="Spice Market", map_x=0.5, map_y=0.4, description="Crowded stalls.")
    citadel = Location(name="Basalt Citadel", map_x=0.8, map_y=0.3, description="Fortress overlooking the bay.")
    for loc in (harbor, market, citadel):
        link_to_world(session, loc, world.id)
        session.add(loc)
    session.flush()

    # Connect Harbor -(20m)-> Market -(40m)-> Citadel, and Harbor -(120m)-> Citadel (longer direct route)
    session.add(
        WorldEdge(
            source_entity_type="location",
            source_entity_id=harbor.id,
            target_entity_type="location",
            target_entity_id=market.id,
            relation_type="connects_to",
            label="Dockside Stairs",
            edge_metadata={"travel_ticks": 20},
        )
    )
    session.add(
        WorldEdge(
            source_entity_type="location",
            source_entity_id=market.id,
            target_entity_type="location",
            target_entity_id=citadel.id,
            relation_type="connects_to",
            label="High Bridge",
            edge_metadata={"travel_ticks": 40},
        )
    )
    session.add(
        WorldEdge(
            source_entity_type="location",
            source_entity_id=harbor.id,
            target_entity_type="location",
            target_entity_id=citadel.id,
            relation_type="connects_to",
            label="Sea Cliff Trail",
            edge_metadata={"travel_ticks": 120},
        )
    )

    captain = Character(
        name="Captain Vane",
        description="Harbor master.",
        default_location="Iron Harbor",
        schedule=[
            {"phase": "Morning", "start_tick": 480, "end_tick": 780, "location_name": "Iron Harbor", "activity": "Inspecting cargo manifests"},
            {"phase": "Evening", "start_tick": 1080, "end_tick": 1320, "location_name": "Basalt Citadel", "activity": "Briefing the council"},
        ],
    )
    merchant = Character(
        name="Mina",
        description="Tea merchant.",
        default_location="Spice Market",
        schedule=[
            {"phase": "Morning", "start_tick": 480, "end_tick": 1080, "location_name": "Spice Market", "activity": "Brewing spiced tea"},
            {"phase": "Night", "start_tick": 1320, "end_tick": 300, "location_name": "Iron Harbor", "activity": "Smuggling lantern oil"},
        ],
    )
    for c in (captain, merchant):
        link_to_world(session, c, world.id)
        session.add(c)
    session.commit()
    return world, harbor, market, citadel, captain, merchant


def test_npc_schedule_presence_and_prompt_injection(client, session):
    world, harbor, market, citadel, captain, merchant = _seed_living_world(session)

    # Morning (tick 540): Captain at Iron Harbor, Mina at Spice Market
    harbor_morning = resolve_present_characters(session, world.id, harbor.id, tick=540)
    assert [p["name"] for p in harbor_morning] == ["Captain Vane"]
    assert "cargo" in harbor_morning[0]["activity"].lower()

    # Overnight wrap (tick 60 = 01:00 AM, inside 1320..300): Mina is at Iron Harbor
    harbor_night = resolve_present_characters(session, world.id, harbor.id, tick=60)
    assert any(p["name"] == "Mina" and "lantern" in p["activity"].lower() for p in harbor_night)

    # Live state_snapshot npc_whereabouts override moves Captain Vane to Spice Market
    market_override = resolve_present_characters(
        session,
        world.id,
        market.id,
        tick=540,
        state_snapshot={"npc_whereabouts": {"Captain Vane": "Spice Market"}},
    )
    names = {p["name"] for p in market_override}
    assert {"Captain Vane", "Mina"} <= names

    # B-1 (2026-12-11): the world tick writes DICT whereabouts
    # ({location|station, day, phase}); the resolver must accept that
    # shape, not just hand-written strings — stringifying the dict
    # produced a repr key that never matched any location.
    market_dict = resolve_present_characters(
        session,
        world.id,
        market.id,
        tick=540,
        state_snapshot={
            "npc_whereabouts": {
                "Captain Vane": {"location": "Spice Market", "day": 2, "phase": "Morning"}
            }
        },
    )
    dict_names = {p["name"] for p in market_dict}
    assert "Captain Vane" in dict_names
    captain_entry = next(p for p in market_dict if p["name"] == "Captain Vane")
    assert captain_entry.get("source") == "override"

    # HTTP endpoint GET /api/v2/worlds/{world_id}/presence
    pres_resp = client.get(f"/api/v2/worlds/{world.id}/presence?tick=1100")
    assert pres_resp.status_code == 200, pres_resp.text
    pres = pres_resp.json()
    assert pres["phase"] == "Evening"
    assert any(p["name"] == "Captain Vane" for p in pres["by_location"][citadel.id])

    # System prompt builder injects [Present at Basalt Citadel (Evening)]
    sections = build_system_prompt_sections(
        session,
        character=captain,
        location_id=citadel.id,
        story_location=citadel.name,
        story_time="Evening",
        state_snapshot={"world_clock": {"day": 1, "tick": 1100, "time_of_day": "Evening", "location": citadel.name}},
    )
    presence_sec = next((s for s in sections if s["key"] == "world_presence"), None)
    assert presence_sec is not None
    assert "Captain Vane" in presence_sec["content"]
    assert "Briefing the council" in presence_sec["content"]


def test_dijkstra_travel_and_timeline_travel_endpoint(client, session):
    world, harbor, market, citadel, captain, _ = _seed_living_world(session)

    # Shortest path Harbor -> Citadel should go via Spice Market (20 + 40 = 60 ticks, not 120)
    route = compute_travel_path(session, world.id, harbor.id, citadel.id)
    assert route["reachable"] is True
    assert route["travel_ticks"] == 60
    assert [step["name"] for step in route["path"]] == ["Iron Harbor", "Spice Market", "Basalt Citadel"]

    # Create a chat anchored at Iron Harbor at 1050 (30m before Evening at 1080)
    chat_resp = client.post(
        "/api/v2/chats",
        json={
            "name": "Harbor Patrol",
            "world_id": world.id,
            "character_id": captain.id,
            "location_id": harbor.id,
            "story_location": harbor.name,
            "start_day": 1,
            "start_tick": 1050,
            "require_anchor": True,
        },
    )
    assert chat_resp.status_code == 200, chat_resp.text
    chat = chat_resp.json()
    tl_id = chat["timeline_id"]

    # Travel to Basalt Citadel (+60 ticks -> 1110, crosses into Evening tick_phase!)
    travel_resp = client.post(
        f"/api/v2/timelines/{tl_id}/travel",
        json={"destination_location_id": citadel.id},
    )
    assert travel_resp.status_code == 200, travel_resp.text
    travel = travel_resp.json()
    assert travel["clock"]["day"] == 1
    assert travel["clock"]["tick"] == 1110
    assert travel["clock"]["phase"] == "Evening"
    assert travel["destination"]["id"] == citadel.id
    assert any(p["name"] == "Captain Vane" for p in travel["present_characters"])

    # Timeline has both travel and world_tick commits
    tl = session.get(Timeline, tl_id)
    commits = timeline_service.commits_of(session, tl)
    kinds = [c.kind for c in commits]
    assert "travel" in kinds
    assert "world_tick" in kinds

    # Enriched dashboard exposes location_edges and character schedule
    dash = client.get(f"/api/v2/worlds/{world.id}/dashboard").json()
    assert len(dash["location_edges"]) == 3
    assert any(c["name"] == "Captain Vane" and len(c["schedule"]) == 2 for c in dash["characters"])

def test_repeat_travel_to_destination_is_a_noop(client, session):
    """A second identical travel POST must not append a commit or advance the clock.

    Regression: identical POSTs appended two travel commits and duplicated
    chronology (+45 ticks, then +0). At the tip (HEAD == tip) the timeline
    already sits at the destination, so the repeat returns existing state.
    """
    from core.entities import Chat

    world, harbor, market, citadel, captain, _ = _seed_living_world(session)
    chat_resp = client.post(
        "/api/v2/chats",
        json={
            "name": "Idempotent Travel",
            "world_id": world.id,
            "character_id": captain.id,
            "location_id": harbor.id,
            "story_location": harbor.name,
            "start_day": 1,
            "start_tick": 1050,
            "require_anchor": True,
        },
    )
    assert chat_resp.status_code == 200, chat_resp.text
    tl_id = chat_resp.json()["timeline_id"]
    chat_id = chat_resp.json()["id"]

    first = client.post(f"/api/v2/timelines/{tl_id}/travel", json={"destination_location_id": citadel.id})
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["clock"]["tick"] == 1110

    from services import timeline_service as _ts

    tl = session.get(Timeline, tl_id)
    commits_before = _ts.commits_of(session, tl)
    chat_before = session.get(Chat, chat_id)
    chrono_before = list((chat_before.state_snapshot or {}).get("world_clock", {}).get("chronology_log") or [])

    second = client.post(f"/api/v2/timelines/{tl_id}/travel", json={"destination_location_id": citadel.id})
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert second_body.get("already_there") is True
    # HEAD after the first travel may be a world_tick commit appended after
    # the travel commit (phase crossing), so compare against HEAD-before.
    assert second_body["commit_id"] == commits_before[-1].id
    assert second_body["clock"]["tick"] == first_body["clock"]["tick"]
    assert second_body["route"]["travel_ticks"] == 0

    session.refresh(tl)
    commits_after = _ts.commits_of(session, tl)
    assert len(commits_after) == len(commits_before)
    assert [c.id for c in commits_after] == [c.id for c in commits_before]

    session.refresh(chat_before)
    chrono_after = list((chat_before.state_snapshot or {}).get("world_clock", {}).get("chronology_log") or [])
    assert chrono_after == chrono_before

    # Same guarantee via Idempotency-Key replay: same key, same response.
    keyed = client.post(
        f"/api/v2/timelines/{tl_id}/travel",
        json={"destination_location_id": citadel.id},
        headers={"Idempotency-Key": "travel-test-key-1"},
    )
    assert keyed.status_code == 200, keyed.text
    assert keyed.json().get("already_there") is True
