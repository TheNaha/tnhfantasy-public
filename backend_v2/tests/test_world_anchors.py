"""Tests for World Anchor enforcement and commit-fork creation on Chats and Stories."""

from __future__ import annotations

from sqlmodel import select

from core.entities import Character, Location, Scenario, Timeline, TimelineCommit, World
from services import timeline_service
from services.world_ownership import link_to_world


def _seed_world_entities(session):
    world = World(
        name="Sunspire",
        calendar={
            "day_noun": "Sol",
            "hours_per_day": 24,
            "minutes_per_hour": 60,
            "phases": [
                {"name": "Dawn", "start_tick": 300},
                {"name": "Midday", "start_tick": 660},
                {"name": "Evening", "start_tick": 1080},
                {"name": "Night", "start_tick": 1320},
            ],
        },
    )
    session.add(world)
    session.flush()

    char = Character(name="Lyra", description="A sharp-eyed astronomer.")
    link_to_world(session, char, world.id)
    loc = Location(name="Observatory Spire", description="Glass dome above the clouds.")
    link_to_world(session, loc, world.id)
    scen = Scenario(name="Eclipse Watch", description="The twin moons align tonight.")
    link_to_world(session, scen, world.id)
    session.add(char)
    session.add(loc)
    session.add(scen)
    session.commit()
    session.refresh(world)
    session.refresh(char)
    session.refresh(loc)
    session.refresh(scen)
    return world, char, loc, scen


def test_chat_require_anchor_rejects_missing_and_accepts_complete(client, session):
    world, char, loc, _ = _seed_world_entities(session)

    # Missing start_day & time & location with require_anchor=True must fail
    bad = client.post(
        "/api/v2/chats",
        json={
            "name": "Unanchored Chat",
            "world_id": world.id,
            "character_id": char.id,
            "require_anchor": True,
        },
    )
    assert bad.status_code == 400

    # Complete anchor succeeds and populates Timeline + state_snapshot
    ok = client.post(
        "/api/v2/chats",
        json={
            "name": "Anchored Chat",
            "world_id": world.id,
            "character_id": char.id,
            "location_id": loc.id,
            "story_location": loc.name,
            "start_day": 3,
            "start_tick": 720,
            "require_anchor": True,
        },
    )
    assert ok.status_code == 200, ok.text
    chat = ok.json()
    assert chat["location_id"] == loc.id
    assert chat["story_location"] == loc.name
    assert chat["state_snapshot"]["world_clock"]["day"] == 3
    assert chat["state_snapshot"]["world_clock"]["tick"] == 720

    tl = session.exec(select(Timeline).where(Timeline.chat_id == chat["id"])).first()
    assert tl is not None
    assert tl.start_day == 3
    assert tl.start_tick == 720
    assert tl.start_location_id == loc.id
    genesis = session.get(TimelineCommit, tl.head_commit_id)
    assert genesis is not None
    assert genesis.snapshot_after is not None
    assert genesis.snapshot_after["world_clock"]["day"] == 3


def test_chat_and_story_fork_from_commit_inherit_world_state(client, session):
    world, char, loc, scen = _seed_world_entities(session)

    base_resp = client.post(
        "/api/v2/chats",
        json={
            "name": "Prime Timeline",
            "world_id": world.id,
            "character_id": char.id,
            "location_id": loc.id,
            "story_location": loc.name,
            "start_day": 5,
            "start_tick": 1100,
            "require_anchor": True,
        },
    )
    assert base_resp.status_code == 200, base_resp.text
    base_chat = base_resp.json()
    base_tl = session.exec(select(Timeline).where(Timeline.chat_id == base_chat["id"])).first()
    assert base_tl is not None

    commit = timeline_service.append_commit(
        session,
        base_tl,
        kind="chat_turn",
        snapshot_after={
            "character_mood": "Electrified",
            "inventory": ["Star Chart"],
            "world_clock": {"day": 6, "tick": 360, "time_of_day": "Dawn", "location": loc.name},
        },
        clock_day=6,
        clock_tick=360,
        clock_location_id=loc.id,
        clock_location_label=loc.name,
        summary="Found the Star Chart",
        sealed=True,
    )
    session.commit()

    # Fork a new Chat directly from that commit
    fork_chat_resp = client.post(
        "/api/v2/chats",
        json={
            "name": "Parallel Chat",
            "character_id": char.id,
            "fork_from_commit_id": commit.id,
        },
    )
    assert fork_chat_resp.status_code == 200, fork_chat_resp.text
    fork_chat = fork_chat_resp.json()
    assert fork_chat["world_id"] == world.id
    assert fork_chat["state_snapshot"]["character_mood"] == "Electrified"
    assert "Star Chart" in fork_chat["state_snapshot"]["inventory"]
    fork_chat_tl = session.exec(select(Timeline).where(Timeline.chat_id == fork_chat["id"])).first()
    assert fork_chat_tl is not None
    assert fork_chat_tl.forked_from_commit_id == commit.id
    assert fork_chat_tl.start_day == 6
    assert fork_chat_tl.start_tick == 360

    # Fork a Story directly from that same Chat commit (cross-kind lineage)
    fork_story_resp = client.post(
        "/api/v2/stories",
        json={
            "title": "Parallel Story Arc",
            "character_ids": [char.id],
            "location_ids": [loc.id],
            "scenario_id": scen.id,
            "fork_from_commit_id": commit.id,
        },
    )
    assert fork_story_resp.status_code == 200, fork_story_resp.text
    fork_story = fork_story_resp.json()
    assert fork_story["world_id"] == world.id
    assert fork_story["state_snapshot"]["character_mood"] == "Electrified"
    fork_story_tl = session.exec(select(Timeline).where(Timeline.story_id == fork_story["id"])).first()
    assert fork_story_tl is not None
    assert fork_story_tl.kind == "story"
    assert fork_story_tl.forked_from_commit_id == commit.id
    assert fork_story_tl.start_day == 6
    assert fork_story_tl.start_tick == 360


def test_story_require_anchor_rejects_missing_and_seeds_snapshot(client, session):
    world, char, loc, scen = _seed_world_entities(session)

    bad = client.post(
        "/api/v2/stories",
        json={
            "title": "Unanchored Story",
            "world_id": world.id,
            "character_ids": [char.id],
            "location_ids": [loc.id],
            "scenario_id": scen.id,
            "require_anchor": True,
        },
    )
    assert bad.status_code == 400

    ok = client.post(
        "/api/v2/stories",
        json={
            "title": "Anchored Story",
            "world_id": world.id,
            "character_ids": [char.id],
            "location_ids": [loc.id],
            "scenario_id": scen.id,
            "start_day": 2,
            "start_tick": 690,
            "require_anchor": True,
        },
    )
    assert ok.status_code == 200, ok.text
    story = ok.json()
    assert story["state_snapshot"]["world_clock"]["day"] == 2
    assert story["state_snapshot"]["world_clock"]["tick"] == 690
    assert story["statekeeper_enabled"] is True
    tl = session.exec(select(Timeline).where(Timeline.story_id == story["id"])).first()
    assert tl is not None
    assert tl.start_day == 2
    assert tl.start_tick == 690
