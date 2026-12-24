from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

from sqlmodel import select

from api.routes.world_vault.branches import ensure_playable_chat, fork_chat_at
from api.routes.world_vault.timelines import RewindRequest, fork_story_at_beat, rewind_timeline
from core.entities import (
    Chat,
    Job,
    JobStatus,
    Location,
    Message,
    MessageKind,
    MessageRole,
    Story,
    StoryBeat,
    StoryChapter,
    Timeline,
    TimelineCommit,
    TimelineEpisode,
    World,
)
from services import timeline_service


def _world(session):
    world = World(name="Moment branches")
    session.add(world)
    session.flush()
    return world


def _location(session, world, name):
    location = Location(name=name, world_id=world.id)
    session.add(location)
    session.flush()
    return location


def _clock_state(day, tick, location, *, inventory=None, skills=None, **extra):
    state = {
        "world_clock": {
            "day": day,
            "tick": tick,
            "time_of_day": timeline_service.phase_at_tick(timeline_service.resolve_calendar(None), tick),
            "location_id": location.id if location else None,
            "location": location.name if location else None,
        },
        "inventory": list(inventory or []),
        "user_skills": list(skills or []),
    }
    state.update(copy.deepcopy(extra))
    return state


def _chat_timeline(session, world, name, state, *, location=None):
    chat = Chat(
        name=name,
        world_id=world.id,
        state_snapshot=copy.deepcopy(state),
        location_id=location.id if location else None,
        story_location=location.name if location else None,
    )
    session.add(chat)
    session.flush()
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        name=name,
        start_day=state.get("world_clock", {}).get("day", 1),
        start_tick=state.get("world_clock", {}).get("tick", 0),
        start_location_id=location.id if location else None,
        start_location_label=location.name if location else "Starting Scene",
        initial_snapshot=copy.deepcopy(state),
    )
    session.flush()
    return chat, timeline


def _message(session, chat, role, content, created_at, *, parent_id=None):
    message = Message(
        chat_id=chat.id,
        role=role,
        kind=MessageKind.USER if role == MessageRole.USER else MessageKind.CHAR,
        content=content,
        created_at=created_at,
        updated_at=created_at,
        parent_id=parent_id,
    )
    session.add(message)
    session.flush()
    return message


def _turn(session, chat, timeline, number, state, base_time, event_id):
    user = _message(session, chat, MessageRole.USER, f"player {number}", base_time)
    reply = _message(
        session,
        chat,
        MessageRole.CHAR,
        f"reply {number}",
        base_time + timedelta(seconds=1),
        parent_id=user.id,
    )
    chat.state_snapshot = copy.deepcopy(state)
    commit = timeline_service.append_commit(
        session,
        timeline,
        kind="chat_turn",
        message_id=reply.id,
        snapshot_after=copy.deepcopy(state),
        clock_day=state["world_clock"]["day"],
        clock_tick=state["world_clock"]["tick"],
        clock_location_id=state["world_clock"]["location_id"],
        clock_location_label=state["world_clock"]["location"],
        sealed=True,
    )
    commit.world_events = [{"id": event_id, "kind": "action", "summary": event_id, "changes": []}]
    session.add(commit)
    session.flush()
    return user, reply, commit


def test_fork_at_message_less_anchor_keeps_intermediate_states_and_event_ids(session):
    world = _world(session)
    home = _location(session, world, "Home")
    station = _location(session, world, "Station")
    garden = _location(session, world, "Garden")
    initial = _clock_state(1, 10, home)
    chat, timeline = _chat_timeline(session, world, "The route", initial, location=home)
    chat.share_token = "private-share-token"
    chat.idle_sim_enabled = True
    story = Story(title="Shared owner", world_id=world.id, chat_id=chat.id, state_snapshot=initial)
    session.add(story)
    session.flush()
    timeline.story_id = story.id
    story.timeline_id = timeline.id
    chat.story_id = story.id
    session.add_all([timeline, story, chat])

    base_time = datetime.now(timezone.utc) + timedelta(minutes=1)
    state_one = _clock_state(1, 45, station, inventory=["key"])
    _user_one, reply_one, commit_one = _turn(session, chat, timeline, 1, state_one, base_time, "source-turn-one:0")
    state_two = _clock_state(1, 90, station, inventory=["key", "map"])
    _user_two, reply_two, _commit_two = _turn(
        session, chat, timeline, 2, state_two, base_time + timedelta(minutes=2), "source-turn-two:0"
    )
    marker_state = _clock_state(2, 0, garden, inventory=["key", "map", "note"])
    chat.state_snapshot = copy.deepcopy(marker_state)
    marker = timeline_service.append_commit(
        session,
        timeline,
        kind="world_tick",
        snapshot_after=copy.deepcopy(marker_state),
        clock_day=2,
        clock_tick=0,
        clock_location_id=garden.id,
        clock_location_label=garden.name,
        summary="A courier arrived",
        sealed=True,
    )
    marker.world_events = [{"id": "source-tick:0", "kind": "plan", "summary": "Courier arrived", "changes": []}]
    session.add(marker)
    episode = TimelineEpisode(
        timeline_id=timeline.id,
        chat_id=chat.id,
        world_id=world.id,
        turn_start=1,
        turn_end=2,
        summary="Parent-only episode",
    )
    pending = Job(task_type="llm", status=JobStatus.PENDING)
    pending.metadata_ = {"chat_id": chat.id}
    session.add_all([episode, pending])
    session.flush()

    forked = fork_chat_at(session, chat, anchor_commit=marker, branch_name="After the courier")
    child = forked["chat"]
    child_timeline = forked["timeline"]
    assert child.id != chat.id
    assert child.story_id is None
    assert child.idle_sim_enabled is False
    assert child.share_token is None
    assert child.state_snapshot["inventory"] == ["key", "map", "note"]
    assert child.location_id == garden.id
    assert child.story_location == garden.name
    assert child_timeline.start_location_id == garden.id
    assert child_timeline.forked_from_commit_id == marker.id

    child_commits = session.exec(
        select(TimelineCommit).where(TimelineCommit.timeline_id == child_timeline.id).order_by(TimelineCommit.seq)
    ).all()
    copied_one = next(commit for commit in child_commits if commit.message_id == forked["old_to_new"][reply_one.id])
    copied_two = next(commit for commit in child_commits if commit.message_id == forked["old_to_new"][reply_two.id])
    copied_user_two = next(
        commit for commit in child_commits if commit.message_id == forked["old_to_new"][_user_two.id]
    )
    assert copied_user_two.snapshot_after["inventory"] == ["key"]
    assert copied_one.kind == commit_one.kind
    assert copied_one.snapshot_after["inventory"] == ["key"]
    assert copied_one.world_events[0]["id"] == "source-turn-one:0"
    assert copied_two.snapshot_after["inventory"] == ["key", "map"]
    assert copied_two.world_events[0]["id"] == "source-turn-two:0"
    assert child_commits[-1].kind == "world_tick"
    assert child_commits[-1].snapshot_after["inventory"] == ["key", "map", "note"]
    assert child_commits[-1].world_events[0]["id"] == "source-tick:0"
    assert session.exec(select(TimelineEpisode).where(TimelineEpisode.chat_id == child.id)).all() == []
    assert all(job.metadata_.get("chat_id") != child.id for job in session.exec(select(Job)).all())
    assert session.get(Job, pending.id) is not None


def test_empty_genesis_fork_uses_the_genesis_snapshot_not_owner_cache(session):
    world = _world(session)
    home = _location(session, world, "Start")
    future = _location(session, world, "Later")
    initial = _clock_state(1, 0, home, inventory=["seed"])
    chat, timeline = _chat_timeline(session, world, "Empty run", initial, location=home)
    genesis = timeline_service.head_commit(session, timeline)
    chat.state_snapshot = _clock_state(5, 200, future, inventory=["future item"])
    chat.location_id = future.id
    chat.story_location = future.name
    chat.story_time = "future"
    session.add(chat)

    forked = fork_chat_at(session, chat, anchor_commit=genesis, branch_name="At the beginning")
    child = forked["chat"]
    child_timeline = forked["timeline"]
    child_head = timeline_service.head_commit(session, child_timeline)
    assert forked["old_to_new"] == {}
    assert forked["snapshot_approximate"] is False
    assert child.state_snapshot["inventory"] == ["seed"]
    assert child.location_id == home.id
    assert child.story_location == home.name
    assert child_timeline.start_location_id == home.id
    assert child_head.snapshot_after["world_clock"]["day"] == 1
    assert child_timeline.last_played_at is None
    assert child_timeline.play_version == 0


def test_ensure_playable_chat_flushes_without_claiming_or_committing(session):
    world = _world(session)
    home = _location(session, world, "Start")
    initial = _clock_state(1, 0, home)
    chat, timeline = _chat_timeline(session, world, "Rewound", initial, location=home)
    genesis = timeline_service.head_commit(session, timeline)
    later = timeline_service.append_commit(
        session,
        timeline,
        kind="world_tick",
        snapshot_after={**copy.deepcopy(initial), "scene_summary": "abandoned"},
        sealed=True,
    )
    timeline.head_commit_id = genesis.id
    timeline.play_version = 7
    session.add(timeline)
    session.commit()

    forked_chat = ensure_playable_chat(session, chat)
    forked_id = forked_chat.id
    assert forked_id != chat.id
    assert forked_chat.state_snapshot.get("scene_summary") is None
    assert timeline.play_version == 7
    assert timeline_service.head_commit(session, timeline).id == genesis.id
    assert timeline_service.tip_commit(session, timeline).id == later.id

    session.rollback()
    session.expire_all()
    assert session.get(Chat, forked_id) is None


def test_rewind_time_loop_is_an_owner_overlay_and_standard_rewind_discards_it(session):
    world = _world(session)
    first = _location(session, world, "First scene")
    second = _location(session, world, "Future scene")
    base = _clock_state(1, 0, first, skills=["steady"])
    base["relationships"] = [{"character_id": "ally", "status": "friend"}]
    chat, timeline = _chat_timeline(session, world, "Loop run", base, location=first)
    genesis = timeline_service.head_commit(session, timeline)

    future = _clock_state(
        3,
        85,
        second,
        inventory=["silver key"],
        skills=["steady", "lockpick"],
        scene_summary="A future-only scene",
    )
    future["world_clock"]["chronology_log"] = [{"day": 3, "event": "Saw the comet"}]
    chat.state_snapshot = copy.deepcopy(future)
    chat.location_id = second.id
    chat.story_location = second.name
    later = timeline_service.append_commit(
        session,
        timeline,
        kind="chat_turn",
        snapshot_after=copy.deepcopy(future),
        clock_day=3,
        clock_tick=85,
        clock_location_id=second.id,
        clock_location_label=second.name,
        sealed=True,
    )
    session.add(chat)
    session.flush()
    immutable_genesis = copy.deepcopy(genesis.snapshot_after)

    result = rewind_timeline(
        timeline.id,
        RewindRequest(commit_id=genesis.id, play_version=0, mode="time_loop", retain_inventory=True),
        session=session,
    )
    assert result["play_version"] == 1
    assert timeline.head_commit_id == genesis.id
    assert timeline_service.tip_commit(session, timeline).id == later.id
    assert timeline.last_played_at is not None
    assert chat.state_snapshot["world_clock"]["location_id"] == first.id
    assert chat.state_snapshot["inventory"] == ["silver key"]
    assert chat.state_snapshot["user_skills"] == ["steady", "lockpick"]
    assert chat.state_snapshot.get("scene_summary") is None
    assert chat.state_snapshot["relationships"] == base["relationships"]
    assert chat.state_snapshot["time_loop"]["to_seq"] == genesis.seq
    assert genesis.snapshot_after == immutable_genesis
    assert "time_loop" not in genesis.snapshot_after

    forked = fork_chat_at(session, chat, anchor_commit=genesis, branch_name="Loop continuation")
    assert forked["chat"].state_snapshot["time_loop"]["to_seq"] == genesis.seq
    assert forked["chat"].state_snapshot["inventory"] == ["silver key"]

    cleared = rewind_timeline(
        timeline.id,
        RewindRequest(commit_id=genesis.id, play_version=1, mode="standard"),
        session=session,
    )
    assert cleared["play_version"] == 2
    assert timeline.head_commit_id == genesis.id
    assert timeline_service.tip_commit(session, timeline).id == later.id
    assert "time_loop" not in chat.state_snapshot
    assert chat.state_snapshot["inventory"] == []
    assert "lockpick" not in chat.state_snapshot["user_skills"]
    assert chat.state_snapshot["relationships"] == base["relationships"]
    assert chat.location_id == first.id
    assert chat.story_location == first.name
    assert genesis.snapshot_after == immutable_genesis


def test_fork_here_accepts_an_empty_rewound_prefix_and_stamps_child(client, session):
    world = _world(session)
    home = _location(session, world, "Opening")
    initial = _clock_state(1, 0, home)
    chat, timeline = _chat_timeline(session, world, "Empty rewind", initial, location=home)
    genesis = timeline_service.head_commit(session, timeline)
    future = timeline_service.append_commit(
        session,
        timeline,
        kind="world_tick",
        snapshot_after={**copy.deepcopy(initial), "scene_summary": "future"},
        sealed=True,
    )
    timeline.head_commit_id = genesis.id
    session.add(timeline)
    session.commit()

    response = client.post(
        f"/api/v2/timelines/{timeline.id}/fork-here",
        json={"play_version": timeline.play_version},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    child = session.get(Chat, payload["chat_id"])
    child_timeline = session.get(Timeline, payload["timeline_id"])
    assert child is not None and child.id != chat.id
    assert child.state_snapshot["world_clock"]["location_id"] == home.id
    assert child_timeline.forked_from_commit_id == genesis.id
    assert child_timeline.last_played_at is not None
    assert child_timeline.play_version == 0
    assert timeline_service.tip_commit(session, timeline).id == future.id


def test_fork_here_requires_a_rewound_chat_timeline(client, session):
    world = _world(session)
    home = _location(session, world, "Current path")
    state = _clock_state(1, 0, home)
    _chat, live_timeline = _chat_timeline(session, world, "Not rewound", state, location=home)
    session.commit()

    live_response = client.post(
        f"/api/v2/timelines/{live_timeline.id}/fork-here",
        json={"play_version": live_timeline.play_version},
    )
    assert live_response.status_code == 409, live_response.text
    assert live_response.json()["code"] == "WORLD_CONFLICT"
    assert live_timeline.play_version == 0

    story = Story(title="Story only", world_id=world.id, state_snapshot=copy.deepcopy(state))
    session.add(story)
    session.flush()
    story_timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="story",
        story_id=story.id,
        name=story.title,
        initial_snapshot={"memory": "opening", "state_snapshot": copy.deepcopy(state)},
    )
    story_genesis = timeline_service.head_commit(session, story_timeline)
    timeline_service.append_commit(
        session,
        story_timeline,
        kind="story_beat",
        snapshot_after={"memory": "later", "state_snapshot": {**copy.deepcopy(state), "scene_summary": "later"}},
        sealed=True,
    )
    story_timeline.head_commit_id = story_genesis.id
    session.add(story_timeline)
    session.commit()

    story_response = client.post(
        f"/api/v2/timelines/{story_timeline.id}/fork-here",
        json={"play_version": story_timeline.play_version},
    )
    assert story_response.status_code == 409, story_response.text
    assert story_response.json()["code"] == "WORLD_CONFLICT"
    assert story_timeline.play_version == 0


def test_stale_play_versions_reject_time_jump_and_rewind(client, session):
    world = _world(session)
    home = _location(session, world, "Clock room")
    state = _clock_state(1, 0, home)
    _chat, timeline = _chat_timeline(session, world, "Stale clock", state, location=home)
    genesis = timeline_service.head_commit(session, timeline)
    future = timeline_service.append_commit(
        session,
        timeline,
        kind="world_tick",
        snapshot_after={**copy.deepcopy(state), "scene_summary": "future"},
        sealed=True,
    )
    session.commit()
    before = timeline_service.commit_count(session, timeline)

    response = client.post(
        f"/api/v2/timelines/{timeline.id}/time-jump",
        json={"day": 2, "tick": 10, "play_version": 1},
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "WORLD_CONFLICT"
    rewind = client.post(
        f"/api/v2/timelines/{timeline.id}/rewind",
        json={"commit_id": genesis.id, "play_version": 1},
    )
    assert rewind.status_code == 409, rewind.text
    assert rewind.json()["code"] == "WORLD_CONFLICT"
    assert timeline.play_version == 0
    assert timeline.head_commit_id == future.id
    assert timeline_service.commit_count(session, timeline) == before


def test_story_fork_copies_reachable_beat_moments_and_wrapper_pointers(session):
    world = _world(session)
    story = Story(title="Beat path", world_id=world.id, memory="future memory", state_snapshot={})
    session.add(story)
    session.flush()
    initial = {"world_clock": {"day": 1, "tick": 0, "location": "Old Hall"}, "inventory": []}
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="story",
        story_id=story.id,
        name=story.title,
        start_day=1,
        start_tick=0,
        start_location_label="Old Hall",
        initial_snapshot={"memory": "opening memory", "chapter_id": None, "beat_id": None, "state_snapshot": initial},
    )
    chapter = StoryChapter(story_id=story.id, chapter_number=1, title="Chapter one", content="")
    session.add(chapter)
    session.flush()
    beat_one = StoryBeat(chapter_id=chapter.id, position=0, role="narrator", content="Find the key.")
    session.add(beat_one)
    session.flush()
    beat_two = StoryBeat(
        chapter_id=chapter.id,
        position=1,
        parent_beat_id=beat_one.id,
        role="narrator",
        content="Open the gate.",
    )
    session.add(beat_two)
    session.flush()
    state_one = {"world_clock": {"day": 1, "tick": 20, "location": "Old Hall"}, "inventory": ["key"]}
    first_commit = timeline_service.append_commit(
        session,
        timeline,
        kind="story_beat",
        beat_id=beat_one.id,
        snapshot_after={
            "memory": "memory after key",
            "chapter_id": chapter.id,
            "beat_id": beat_one.id,
            "state_snapshot": state_one,
        },
        clock_day=1,
        clock_tick=20,
        clock_location_label="Old Hall",
        sealed=True,
    )
    first_commit.world_events = [{"id": "story-origin-1:0", "kind": "action", "summary": "Found key", "changes": []}]
    session.add(first_commit)
    state_two = {"world_clock": {"day": 1, "tick": 40, "location": "Gate"}, "inventory": ["key", "seal"]}
    second_commit = timeline_service.append_commit(
        session,
        timeline,
        kind="story_beat",
        beat_id=beat_two.id,
        snapshot_after={
            "memory": "memory after gate",
            "chapter_id": chapter.id,
            "beat_id": beat_two.id,
            "state_snapshot": state_two,
        },
        clock_day=1,
        clock_tick=40,
        clock_location_label="Gate",
        sealed=True,
    )
    second_commit.world_events = [{"id": "story-origin-2:0", "kind": "place", "summary": "Opened gate", "changes": []}]
    session.add(second_commit)
    story.state_snapshot = copy.deepcopy(state_two)
    session.add(story)
    session.flush()

    forked = fork_story_at_beat(session, story, beat_two, "Alternate gate")
    child_story = forked["story"]
    child_timeline = forked["timeline"]
    child_beats = {
        beat.content: beat
        for beat in session.exec(
            select(StoryBeat)
            .join(StoryChapter, StoryBeat.chapter_id == StoryChapter.id)
            .where(StoryChapter.story_id == child_story.id)
        ).all()
    }
    child_commits = session.exec(
        select(TimelineCommit).where(TimelineCommit.timeline_id == child_timeline.id).order_by(TimelineCommit.seq)
    ).all()
    one = next(commit for commit in child_commits if commit.beat_id == child_beats["Find the key."].id)
    two = next(commit for commit in child_commits if commit.beat_id == child_beats["Open the gate."].id)
    assert child_story.memory == "memory after gate"
    assert child_story.state_snapshot["inventory"] == ["key", "seal"]
    assert child_beats["Open the gate."].parent_beat_id == child_beats["Find the key."].id
    assert one.snapshot_after["memory"] == "memory after key"
    assert one.snapshot_after["beat_id"] == child_beats["Find the key."].id
    assert one.snapshot_after["state_snapshot"]["inventory"] == ["key"]
    assert one.world_events[0]["id"] == "story-origin-1:0"
    assert two.snapshot_after["memory"] == "memory after gate"
    assert two.snapshot_after["state_snapshot"]["inventory"] == ["key", "seal"]
    assert two.world_events[0]["id"] == "story-origin-2:0"
    assert child_timeline.forked_from_commit_id == second_commit.id


def test_time_jump_to_current_moment_is_a_noop(session, client):
    world = _world(session)
    home = _location(session, world, "Still here")
    state = _clock_state(1, 0, home)
    _chat, timeline = _chat_timeline(session, world, "No-op clock", state, location=home)
    timeline.play_version = 4
    session.add(timeline)
    session.commit()
    before = timeline_service.commit_count(session, timeline)

    response = client.post(
        f"/api/v2/timelines/{timeline.id}/time-jump",
        json={
            "day": 1,
            "tick": 0,
            "location_id": home.id,
            "location_label": home.name,
            "play_version": 4,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["changed"] is False
    assert response.json()["play_version"] == 4
    assert timeline.play_version == 4
    assert timeline.last_played_at is None
    assert timeline_service.commit_count(session, timeline) == before
    head = timeline_service.head_commit(session, timeline)
    rewind = client.post(
        f"/api/v2/timelines/{timeline.id}/rewind",
        json={"commit_id": head.id, "play_version": 4},
    )
    assert rewind.status_code == 200, rewind.text
    assert rewind.json()["play_version"] == 4
    assert timeline.play_version == 4
    assert timeline.last_played_at is None
    assert timeline_service.commit_count(session, timeline) == before
