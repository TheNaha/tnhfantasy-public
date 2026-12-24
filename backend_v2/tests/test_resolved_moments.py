from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session

from core.entities import (
    Chat,
    Location,
    Message,
    MessageKind,
    MessageRole,
    Story,
    TimelineCommit,
    World,
    WorldEnrichment,
)
from core.exceptions import ValidationError, WorldConflict
from services import timeline_service


def _world(session: Session, name: str = "Moment World") -> World:
    world = World(name=name)
    session.add(world)
    session.flush()
    return world


def _place(session: Session, world: World, name: str) -> Location:
    place = Location(name=name, world_id=world.id)
    session.add(place)
    session.flush()
    return place


def _chat(session: Session, world: World, name: str, snapshot: dict | None = None) -> Chat:
    chat = Chat(name=name, world_id=world.id, state_snapshot=snapshot or {})
    session.add(chat)
    session.flush()
    return chat


def test_genesis_and_resolver_keep_exact_tick_zero_and_linked_place(session: Session):
    world = _world(session)
    world.calendar = {
        "day_noun": "Cycle",
        "hours_per_day": 20,
        "minutes_per_hour": 50,
        "phases": [{"name": "Quiet", "start_tick": 0}, {"name": "Bright", "start_tick": 300}],
    }
    home = _place(session, world, "Home")
    chat = _chat(
        session,
        world,
        "Tick Zero",
        {
            "world_clock": {
                "day": 2,
                "tick": 0,
                "time_of_day": "Bright",
                "location_id": home.id,
                "location": home.name,
                "sub_location": "north room",
            },
            "inventory": [],
            "scene_character_ids": [],
        },
    )
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        start_day=1,
        start_tick=73,
    )

    genesis = timeline_service.head_commit(session, timeline)
    moment = timeline_service.resolve_moment(session, timeline)
    clock = moment["snapshot"]["world_clock"]

    assert genesis is not None and genesis.snapshot_after["world_clock"]["tick"] == 0
    assert genesis.snapshot_after["world_revision"] == 0
    assert clock["day"] == 2
    assert clock["tick"] == 0
    assert clock["time_of_day"] == "Quiet"
    assert clock["location_id"] == home.id
    assert clock["location"] == "Home"
    assert clock["sub_location"] == "north room"
    assert moment["approximate"] is False
    assert chat.location_id == home.id


def test_pointer_only_story_marker_uses_prior_state_and_its_own_clock(session: Session):
    world = _world(session)
    home = _place(session, world, "Home")
    cafe = _place(session, world, "Café")
    story = Story(
        title="Pointer gaps",
        world_id=world.id,
        state_snapshot={"inventory": ["future wafer"], "scene_character_ids": []},
        location_ids=[cafe.id],
    )
    session.add(story)
    session.flush()
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="story",
        story_id=story.id,
        initial_snapshot={
            "memory": "opening memory",
            "chapter_id": "opening-chapter",
            "beat_id": "opening-beat",
            "state_snapshot": {
                "world_clock": {"day": 1, "tick": 17, "location_id": home.id, "location": home.name},
                "inventory": ["old key"],
                "scene_character_ids": [],
            },
        },
    )
    genesis = timeline_service.head_commit(session, timeline)
    assert genesis is not None
    marker = TimelineCommit(
        timeline_id=timeline.id,
        seq=2,
        parent_commit_ids=[genesis.id],
        kind="system",
        snapshot_after={"memory": "pointer only", "chapter_id": "later", "beat_id": "later-beat"},
        clock_day=2,
        clock_tick=0,
        clock_phase="Night",
        clock_location_id=cafe.id,
        clock_location_label=cafe.name,
    )
    session.add(marker)
    session.flush()
    timeline.head_commit_id = marker.id
    session.add(timeline)
    session.flush()
    later_owner_state = {"inventory": ["future wafer"], "world_clock": {"day": 8, "tick": 99}}
    story.state_snapshot = later_owner_state
    session.flush()

    moment = timeline_service.resolve_moment(session, timeline)
    clock = moment["snapshot"]["world_clock"]

    assert moment["approximate"] is True
    assert moment["snapshot"]["inventory"] == ["old key"]
    assert "future wafer" not in moment["snapshot"]["inventory"]
    assert clock["day"] == 2
    assert clock["tick"] == 0
    assert clock["time_of_day"] == timeline_service.phase_at_tick(timeline_service.resolve_calendar(world), 0)
    assert clock["location_id"] == cafe.id
    assert moment["snapshot"].get("memory") is None
    assert story.state_snapshot == later_owner_state


def test_historical_missing_snapshot_is_neutral_not_future_owner_state(session: Session):
    world = _world(session)
    home = _place(session, world, "Home")
    chat = _chat(session, world, "Legacy", {"inventory": ["future ring"], "scene_character_ids": []})
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        start_day=3,
        start_tick=0,
        start_location_id=home.id,
    )
    genesis = timeline_service.head_commit(session, timeline)
    assert genesis is not None
    genesis.snapshot_after = None
    marker = TimelineCommit(
        timeline_id=timeline.id,
        seq=2,
        parent_commit_ids=[genesis.id],
        kind="system",
        clock_day=4,
        clock_tick=0,
        clock_location_id=None,
        clock_location_label=None,
    )
    session.add(marker)
    session.flush()
    timeline.head_commit_id = marker.id
    session.add(timeline)
    chat.state_snapshot = {
        "inventory": ["future ring"],
        "world_clock": {"day": 8, "tick": 42, "location_id": home.id, "location": home.name},
        "scene_character_ids": [],
    }
    session.flush()

    moment = timeline_service.resolve_moment(session, timeline, at=genesis)

    assert moment["approximate"] is True
    assert "inventory" not in moment["snapshot"]
    assert moment["snapshot"]["world_clock"]["day"] == 3
    assert moment["snapshot"]["world_clock"]["tick"] == 0
    assert moment["snapshot"]["world_clock"].get("location_id") == home.id


def test_resolver_rejects_a_foreign_commit_anchor(session: Session):
    world = _world(session, "Anchor ownership")
    first_chat = _chat(session, world, "First")
    second_chat = _chat(session, world, "Second")
    first = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=first_chat.id)
    second = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=second_chat.id)
    second_head = timeline_service.head_commit(session, second)
    assert second_head is not None

    with pytest.raises(ValidationError):
        timeline_service.resolve_moment(session, first, at=second_head)


def test_live_tip_without_snapshot_may_use_legacy_owner_state_approximately(session: Session):
    world = _world(session)
    chat = _chat(session, world, "Legacy tip")
    timeline = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id)
    head = timeline_service.head_commit(session, timeline)
    assert head is not None
    head.snapshot_after = None
    chat.state_snapshot = {
        "world_clock": {"day": 6, "tick": 0, "location": "Old free-text place"},
        "inventory": ["legacy key"],
        "scene_character_ids": [],
    }
    session.flush()

    before = dict(chat.state_snapshot)
    moment = timeline_service.resolve_moment(session, timeline)

    assert moment["approximate"] is True
    assert moment["snapshot"]["inventory"] == ["legacy key"]
    assert moment["snapshot"]["world_clock"]["day"] == 6
    assert moment["snapshot"]["world_clock"]["tick"] == 0
    assert moment["snapshot"]["world_clock"].get("location_id") is None
    assert chat.state_snapshot == before


def test_conflicting_legacy_scene_keeps_label_and_clears_wrong_place_id(session: Session):
    world = _world(session)
    home = _place(session, world, "Home")
    cafe = _place(session, world, "Café")
    chat = _chat(
        session,
        world,
        "Conflict",
        {
            "world_clock": {
                "day": 1,
                "tick": 0,
                "location_id": home.id,
                "location": cafe.name,
            },
            "scene_character_ids": [],
        },
    )
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        start_location_id=home.id,
    )

    moment = timeline_service.resolve_moment(session, timeline)
    clock = moment["snapshot"]["world_clock"]

    assert clock["location"] == "Café"
    assert clock.get("location_id") is None
    assert clock["location_needs_linking"] is True
    assert chat.story_location == "Café"
    assert chat.location_id is None

    label_chat = _chat(
        session,
        world,
        "Name-linked place",
        {"world_clock": {"day": 1, "tick": 0, "location": home.name}, "scene_character_ids": []},
    )
    label_timeline = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=label_chat.id)
    assert timeline_service.resolve_moment(session, label_timeline)["snapshot"]["world_clock"]["location_id"] == home.id


def test_sealing_updates_only_its_open_commit(session: Session):
    world = _world(session, "Immutable ancestors")
    chat = _chat(
        session,
        world,
        "Sealed turn",
        {"world_clock": {"day": 1, "tick": 0}, "inventory": [], "scene_character_ids": []},
    )
    timeline = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id)
    genesis = timeline_service.head_commit(session, timeline)
    assert genesis is not None
    opened = timeline_service.append_commit(
        session,
        timeline,
        kind="chat_turn",
        snapshot_after=chat.state_snapshot,
        sealed=False,
    )
    chat.state_snapshot = {
        **chat.state_snapshot,
        "inventory": ["earned key"],
    }
    session.flush()

    sealed = timeline_service.seal_commit(session, opened, snapshot_after=chat.state_snapshot)

    assert sealed is opened
    assert genesis.snapshot_after["inventory"] == []
    assert opened.snapshot_after["inventory"] == ["earned key"]


def test_shared_owner_projection_is_exact_and_old_commit_cannot_overwrite_head(session: Session):
    world = _world(session)
    home = _place(session, world, "Home")
    cafe = _place(session, world, "Café")
    chat = _chat(session, world, "Shared", {"inventory": ["stale chat item"]})
    story = Story(
        title="Shared Story",
        world_id=world.id,
        state_snapshot={"inventory": ["stale story item"]},
        location_ids=[cafe.id, home.id],
        memory="writer memory",
    )
    session.add(story)
    session.flush()
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        story_id=story.id,
        initial_snapshot={
            "world_clock": {"day": 1, "tick": 0, "location_id": home.id, "location": home.name},
            "inventory": [],
            "scene_character_ids": [],
        },
    )
    first = timeline_service.append_commit(
        session,
        timeline,
        kind="chat_turn",
        snapshot_after={
            "world_clock": {"day": 2, "tick": 0, "location_id": cafe.id, "location": cafe.name},
            "scene_character_ids": [],
        },
        sealed=True,
    )
    assert "inventory" not in chat.state_snapshot
    assert "inventory" not in story.state_snapshot
    assert chat.location_id == cafe.id
    assert story.location_ids == [cafe.id, home.id]
    assert story.memory == "writer memory"

    second = timeline_service.append_commit(
        session,
        timeline,
        kind="world_pulse",
        snapshot_after={
            "world_clock": {"day": 3, "tick": 1, "location_id": home.id, "location": home.name},
            "inventory": ["current item"],
            "scene_character_ids": [],
        },
        sealed=True,
    )
    assert second.id == timeline.head_commit_id
    timeline.head_commit_id = first.id
    session.add(timeline)
    chat.state_snapshot = {"kept": "newer owner value"}
    session.flush()
    timeline_service.sync_timeline_owners(session, second)

    assert chat.state_snapshot == {"kept": "newer owner value"}
    assert timeline_service.head_commit(session, timeline).id == first.id


def test_fork_inherits_anchor_state_and_legacy_empty_genesis_stays_empty(session: Session):
    world = _world(session)
    place = _place(session, world, "Pier")
    source_chat = _chat(session, world, "Source")
    source = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=source_chat.id,
        initial_snapshot={
            "world_clock": {"day": 2, "tick": 0, "location_id": place.id, "location": place.name},
            "inventory": ["anchor key"],
            "world_revision": 0,
            "scene_character_ids": [],
        },
    )
    genesis = timeline_service.head_commit(session, source)
    assert genesis is not None
    timeline_service.append_commit(
        session,
        source,
        kind="chat_turn",
        snapshot_after={
            "world_clock": {"day": 5, "tick": 90, "location_id": place.id, "location": place.name},
            "inventory": ["future key"],
            "scene_character_ids": [],
        },
        sealed=True,
    )
    fork_chat = _chat(session, world, "Child", {"inventory": ["stale owner inventory"]})
    fork = timeline_service.fork_timeline(
        session,
        source,
        at_commit=genesis,
        new_name="At genesis",
        chat_id=fork_chat.id,
    )
    fork_state = timeline_service.head_commit(session, fork).snapshot_after
    assert fork_state["inventory"] == ["anchor key"]
    assert fork_state["world_clock"]["day"] == 2
    assert fork_state["world_clock"]["tick"] == 0
    assert fork.forked_from_commit_id == genesis.id

    legacy_chat = _chat(session, world, "Legacy source", {"inventory": ["future owner item"]})
    legacy_source = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=legacy_chat.id)
    legacy_genesis = timeline_service.head_commit(session, legacy_source)
    assert legacy_genesis is not None
    legacy_genesis.snapshot_after = None
    timeline_service.append_commit(
        session,
        legacy_source,
        kind="chat_turn",
        snapshot_after={"world_clock": {"day": 2, "tick": 0}, "inventory": ["later"], "scene_character_ids": []},
        sealed=True,
    )
    empty_child_chat = _chat(session, world, "Empty child", {"inventory": ["future owner item"]})
    empty_child = timeline_service.fork_timeline(
        session,
        legacy_source,
        at_commit=legacy_genesis,
        new_name="Empty genesis child",
        chat_id=empty_child_chat.id,
    )
    empty_state = timeline_service.head_commit(session, empty_child).snapshot_after
    assert "inventory" not in empty_state
    assert "future owner item" not in empty_child_chat.state_snapshot.get("inventory", [])


def test_projection_can_be_suppressed_during_prefix_copy(session: Session):
    world = _world(session, "No projection copy")
    chat = _chat(session, world, "Prefix owner", {"owner_setting": "preserve"})
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        initial_snapshot={
            "world_clock": {"day": 1, "tick": 0},
            "inventory": ["anchor item"],
            "scene_character_ids": [],
        },
        project=False,
    )
    copied = timeline_service.append_commit(
        session,
        timeline,
        kind="chat_turn",
        snapshot_after={
            "world_clock": {"day": 1, "tick": 5},
            "inventory": ["copied item"],
            "scene_character_ids": [],
            "world_revision": 0,
        },
        sealed=True,
        project=False,
    )

    assert chat.timeline_id == timeline.id
    assert chat.state_snapshot == {"owner_setting": "preserve"}
    assert copied.snapshot_after["inventory"] == ["copied item"]


def test_time_loop_overlay_is_head_scoped_and_survives_only_the_new_fork(session: Session):
    world = _world(session)
    chat = _chat(session, world, "Looper")
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        initial_snapshot={
            "world_clock": {"day": 1, "tick": 10},
            "inventory": ["starting coin"],
            "user_skills": ["read"],
            "scene_character_ids": [],
        },
    )
    genesis = timeline_service.head_commit(session, timeline)
    assert genesis is not None
    future = timeline_service.append_commit(
        session,
        timeline,
        kind="chat_turn",
        snapshot_after={
            "world_clock": {"day": 4, "tick": 20},
            "inventory": ["future coin"],
            "user_skills": ["read", "listen"],
            "scene_character_ids": [],
        },
        sealed=True,
    )
    timeline.head_commit_id = genesis.id
    chat.state_snapshot = {
        "world_clock": {"day": 1, "tick": 10},
        "inventory": ["starting coin", "retained coin"],
        "user_skills": ["read", "listen"],
        "time_loop": {"to_seq": genesis.seq, "retained_inventory": True, "retained_memories": ["Day 4: The bell rang"]},
        "scene_character_ids": [],
    }
    session.add(timeline)
    session.flush()

    rewound = timeline_service.resolve_moment(session, timeline)
    future_read = timeline_service.resolve_moment(session, timeline, at=future)
    child_chat = _chat(session, world, "Loop branch")
    child = timeline_service.fork_timeline(
        session,
        timeline,
        at_commit=genesis,
        new_name="After the loop",
        chat_id=child_chat.id,
    )

    assert rewound["rewound"] is True
    assert rewound["snapshot"]["inventory"] == ["starting coin", "retained coin"]
    assert rewound["snapshot"]["user_skills"] == ["read", "listen"]
    assert rewound["snapshot"]["time_loop"]["to_seq"] == genesis.seq
    assert "time_loop" not in future_read["snapshot"]
    assert "retained coin" not in future_read["snapshot"]["inventory"]
    assert "time_loop" not in genesis.snapshot_after
    assert timeline_service.head_commit(session, child).snapshot_after["time_loop"]["to_seq"] == genesis.seq


def test_story_time_jump_wraps_flat_lived_state_and_preserves_wrapper(session: Session):
    world = _world(session, "Story time jump")
    home = _place(session, world, "Home")
    observatory = _place(session, world, "Observatory")
    story = Story(
        title="Clock test",
        world_id=world.id,
        memory="ongoing author memory",
        state_snapshot={"world_clock": {"day": 1, "tick": 3}, "scene_character_ids": []},
        location_ids=[home.id],
    )
    session.add(story)
    session.flush()
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="story",
        story_id=story.id,
        initial_snapshot={
            "memory": "anchor memory",
            "chapter_id": "chapter-1",
            "beat_id": "beat-1",
            "state_snapshot": {
                "world_clock": {"day": 1, "tick": 3, "location_id": home.id, "location": home.name},
                "scene_character_ids": [],
            },
        },
    )

    commit = timeline_service.append_time_jump(
        session,
        timeline,
        day=3,
        tick=0,
        location_id=observatory.id,
        location_label=observatory.name,
    )
    snapshot = commit.snapshot_after
    lived = snapshot["state_snapshot"]

    assert snapshot["memory"] == "anchor memory"
    assert snapshot["chapter_id"] == "chapter-1"
    assert snapshot["beat_id"] == "beat-1"
    assert lived["world_clock"]["day"] == 3
    assert lived["world_clock"]["tick"] == 0
    assert commit.clock_day == 3 and commit.clock_tick == 0
    assert story.state_snapshot["world_clock"]["location_id"] == observatory.id
    assert story.location_ids == [observatory.id, home.id]


def test_claim_moment_is_compare_and_swap_and_stamp_play_is_explicit(session: Session):
    world = _world(session)
    chat = _chat(session, world, "Guard")
    timeline = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id)
    head = timeline_service.head_commit(session, timeline)
    assert head is not None
    session.commit()

    timeline_service.claim_moment(session, timeline, play_version=0, head_commit_id=head.id)
    assert timeline.play_version == 1
    session.commit()
    with pytest.raises(WorldConflict):
        timeline_service.claim_moment(session, timeline, play_version=0, head_commit_id=head.id)
    session.refresh(timeline)
    assert timeline.play_version == 1

    timeline_service.append_commit(
        session,
        timeline,
        kind="world_pulse",
        snapshot_after={"world_clock": {"day": 2, "tick": 0}, "scene_character_ids": []},
        sealed=True,
    )
    session.commit()
    with pytest.raises(WorldConflict):
        timeline_service.claim_moment(session, timeline, play_version=1, head_commit_id=head.id)
    session.refresh(timeline)
    assert timeline.play_version == 1

    played_at = datetime(2026, 1, 2, 3, 4, tzinfo=timezone(timedelta(hours=2)))
    timeline_service.stamp_play(timeline, at=played_at)
    assert timeline.last_played_at == datetime(2026, 1, 2, 1, 4, tzinfo=timezone.utc)


def test_resume_prefers_play_stamps_then_uses_real_activity_fallback(session: Session):
    world = _world(session)
    older_chat = _chat(session, world, "Previously played")
    older = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=older_chat.id)
    newer_chat = _chat(session, world, "New but unplayed")
    newer = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=newer_chat.id)
    older.last_played_at = datetime(2026, 6, 1, tzinfo=timezone.utc)
    session.add(older)
    session.flush()

    resume = timeline_service.resume_by_world(session, [world.id])[world.id]

    assert resume["timeline_id"] == older.id
    assert resume["played_at"] == older.last_played_at.isoformat()
    assert resume["approximate"] is False
    assert newer.id != resume["timeline_id"]

    other_world = _world(session, "Legacy resume")
    played_chat = _chat(session, other_world, "Has user action")
    played_timeline = timeline_service.create_timeline(
        session, world_id=other_world.id, kind="chat", chat_id=played_chat.id
    )
    idle_chat = _chat(session, other_world, "Created later")
    timeline_service.create_timeline(session, world_id=other_world.id, kind="chat", chat_id=idle_chat.id)
    action_at = datetime(2026, 8, 2, 10, tzinfo=timezone.utc)
    session.add(
        Message(
            chat_id=played_chat.id,
            role=MessageRole.USER,
            kind=MessageKind.USER,
            content="I open the door.",
            created_at=action_at,
        )
    )
    session.flush()

    legacy_resume = timeline_service.resume_by_world(session, [other_world.id])[other_world.id]
    assert legacy_resume["timeline_id"] == played_timeline.id
    assert legacy_resume["played_at"] == action_at.isoformat()
    assert legacy_resume["approximate"] is True


def test_resume_fallback_ignores_unplayed_provisioned_lives(session: Session):
    world = _world(session, "Provisioned runs")
    regular_chat = _chat(session, world, "Manual life")
    regular = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=regular_chat.id)
    provisioned_chat = _chat(session, world, "Batch life")
    provisioned = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=provisioned_chat.id,
        initial_snapshot={
            "world_clock": {"day": 1, "tick": 0},
            "scene_character_ids": [],
            "provisioned": True,
        },
    )
    regular.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    provisioned.created_at = datetime(2026, 2, 1, tzinfo=timezone.utc)
    session.add(regular)
    session.add(provisioned)
    session.flush()

    resume = timeline_service.resume_by_world(session, [world.id])[world.id]
    assert resume["timeline_id"] == regular.id
    assert resume["approximate"] is True


def test_merge_restores_target_revision_and_projects_merged_head(session: Session):
    world = _world(session, "Pinned merge")
    place = _place(session, world, "Station")
    session.add_all(
        [
            WorldEnrichment(world_id=world.id, version=1, changes={"created": {}, "filled": [], "seed": {}}),
            WorldEnrichment(world_id=world.id, version=2, changes={"created": {}, "filled": [], "seed": {}}),
        ]
    )
    session.flush()
    target_chat = _chat(session, world, "Target")
    target = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=target_chat.id,
        initial_snapshot={
            "world_clock": {"day": 1, "tick": 0, "location_id": place.id, "location": place.name},
            "inventory": ["target item"],
            "scene_character_ids": [],
        },
    )
    source_chat = _chat(session, world, "Source")
    source = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=source_chat.id,
        initial_snapshot={
            "world_clock": {"day": 2, "tick": 0, "location_id": place.id, "location": place.name},
            "inventory": ["source item"],
            "scene_character_ids": [],
        },
    )
    target_head = timeline_service.head_commit(session, target)
    source_head = timeline_service.head_commit(session, source)
    assert target_head is not None and source_head is not None
    target_head.snapshot_after = {**target_head.snapshot_after, "world_revision": 1}
    target_chat.state_snapshot = {**target_chat.state_snapshot, "world_revision": 1}
    source_head.snapshot_after = {**source_head.snapshot_after, "world_revision": 2}
    source_chat.state_snapshot = {**source_chat.state_snapshot, "world_revision": 2}
    session.flush()

    result = timeline_service.execute_timeline_merge(
        session,
        target,
        source_timeline=source,
        strategy="source_wins",
        record_canon=False,
    )
    merged = session.get(TimelineCommit, result["commit_id"])

    assert merged.snapshot_after["world_revision"] == 1
    assert target_chat.state_snapshot["world_revision"] == 1
    assert target_chat.state_snapshot["inventory"] == ["target item", "source item"]
    assert target_chat.location_id == place.id
