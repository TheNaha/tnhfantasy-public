"""Timeline invariants: snapshot-per-commit fork fidelity, rewind restore,
auto-fork shape, and delete-with-timeline (the Postgres FK order).

These pin the mechanisms the timeline UI stands on. The fork test is the
regression for the original `create_branch` bug: a branch copied messages but
never scoped state, so forking from message 3 of 40 continued with HEAD state.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session, select

from core.entities import (
    Chat,
    Message,
    MessageKind,
    MessageRole,
    Story,
    Story,
    StoryBeat,
    StoryChapter,
    Timeline,
    TimelineCommit,
    World,
)
from services import timeline_service
from services.updater_service import _apply_updater_result

NOW = datetime.now(timezone.utc)


@pytest.fixture
def world(session: Session) -> World:
    w = World(name="Veyr")
    session.add(w)
    session.commit()
    session.refresh(w)
    return w


def _turn(session, chat, timeline, n, item):
    user = Message(
        chat_id=chat.id,
        role=MessageRole.USER,
        kind=MessageKind.USER,
        content=f"user {n}",
        created_at=NOW + timedelta(minutes=n * 10),
    )
    session.add(user)
    session.flush()
    reply = Message(
        chat_id=chat.id,
        role=MessageRole.CHAR,
        kind=MessageKind.CHAR,
        content=f"char {n}",
        created_at=NOW + timedelta(minutes=n * 10 + 1),
    )
    session.add(reply)
    session.flush()
    commit = timeline_service.append_commit(
        session,
        timeline,
        kind="chat_turn",
        message_id=reply.id,
        snapshot_after=dict(chat.state_snapshot or {}),
    )
    result = _apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=None,
        raw_text='{"inventory_add": ["%s"]}' % item,
    )
    assert result.get("applied") is True
    return user, reply, commit


@pytest.fixture
def two_turn_chat(session: Session, world: World):
    chat = Chat(
        name="Market run",
        world_id=world.id,
        state_snapshot={
            "world_clock": {"day": 1, "time_of_day": "Evening", "location": "Market"},
            "inventory": [],
        },
    )
    session.add(chat)
    session.commit()
    session.refresh(chat)
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        name=chat.name,
    )
    u1, r1, c1 = _turn(session, chat, timeline, 1, "brass key")
    u2, r2, c2 = _turn(session, chat, timeline, 2, "iron amulet")
    session.refresh(chat)
    return chat, timeline, (u1, r1, c1), (u2, r2, c2)


def test_statekeeper_seals_turn_commits(session, two_turn_chat):
    _chat, _tl, (_u1, _r1, c1), (_u2, _r2, c2) = two_turn_chat
    session.refresh(c1)
    session.refresh(c2)
    assert c1.sealed_at is not None and c2.sealed_at is not None
    assert c1.snapshot_after["inventory"] == ["brass key"]
    assert c2.snapshot_after["inventory"] == ["brass key", "iron amulet"]


def test_fork_from_turn1_user_message_restores_initial_state(session, two_turn_chat):
    chat, _tl, (u1, _r1, _c1), _t2 = two_turn_chat
    from api.routes.world_vault.branches import CreateBranchRequest, create_branch
    from infrastructure.repositories.chat_repo import ChatRepository

    result = create_branch(
        chat.id,
        CreateBranchRequest(message_id=u1.id, branch_name="alt"),
        session=session,
        chat_repo=ChatRepository(session),
    )
    fork = session.get(Chat, result["chat_id"])
    assert fork is not None and fork.id != chat.id
    # The state U1 was written against: the initial snapshot, not HEAD.
    assert fork.state_snapshot.get("inventory") == []
    assert result["snapshot_approximate"] is False


def test_fork_from_turn2_user_message_restores_turn1_state(session, two_turn_chat):
    chat, _tl, _t1, (u2, _r2, _c2) = two_turn_chat
    from api.routes.world_vault.branches import CreateBranchRequest, create_branch
    from infrastructure.repositories.chat_repo import ChatRepository

    result = create_branch(
        chat.id,
        CreateBranchRequest(message_id=u2.id, branch_name="alt"),
        session=session,
        chat_repo=ChatRepository(session),
    )
    fork = session.get(Chat, result["chat_id"])
    assert fork.state_snapshot.get("inventory") == ["brass key"]
    assert result["snapshot_approximate"] is False


def test_delete_chat_with_timeline_scrubs_timeline(client, session, two_turn_chat):
    chat, timeline, _t1, _t2 = two_turn_chat
    chat_id, timeline_id = chat.id, timeline.id
    resp = client.delete(f"/api/v2/chats/{chat_id}")
    assert resp.status_code == 200, resp.text
    session.expire_all()
    # Core-level count: the ORM identity map still holds the deleted instances
    # and would raise ObjectDeletedError on attribute refresh.
    from sqlalchemy import func as _func

    assert session.exec(select(_func.count()).select_from(Timeline).where(Timeline.id == timeline_id)).one() == 0
    assert session.exec(select(_func.count()).select_from(Chat).where(Chat.id == chat_id)).one() == 0
    assert (
        session.exec(
            select(_func.count()).select_from(TimelineCommit).where(TimelineCommit.timeline_id == timeline_id)
        ).one()
        == 0
    )


def test_delete_story_with_timeline_scrubs_timeline(client, session, world: World):
    from api.routes.world_vault.stories import append_beat

    story = Story(title="The Tithe", world_id=world.id, memory="due")
    session.add(story)
    session.commit()
    session.refresh(story)
    timeline_service.create_timeline(session, world_id=world.id, kind="story", story_id=story.id, name=story.title)
    chapter = StoryChapter(story_id=story.id, chapter_number=1, title="Chapter 1", content="")
    session.add(chapter)
    session.commit()
    append_beat(chapter, session, role="narrator", content="Opening.")
    session.commit()

    resp = client.delete(f"/api/v2/stories/{story.id}")
    assert resp.status_code == 200, resp.text
    session.expire_all()
    assert session.exec(select(Story).where(Story.id == story.id)).first() is None
    assert session.exec(select(Timeline).where(Timeline.story_id == story.id)).all() == []


def test_create_timeline_rejects_phase_outside_world_calendar(session):
    from core.exceptions import ValidationError

    w = World(
        name="Cycles",
        calendar={"day_noun": "Cycle", "phases": ["Red", "Green"], "era_name": None},
    )
    session.add(w)
    session.commit()
    session.refresh(w)
    chat = Chat(name="Cycle chat", world_id=w.id)
    session.add(chat)
    session.commit()
    session.refresh(chat)
    with pytest.raises(ValidationError):
        timeline_service.create_timeline(
            session, world_id=w.id, kind="chat", chat_id=chat.id, name=chat.name, start_phase="Blue"
        )


def test_advance_clock_wraps_into_next_day(session, world: World):
    world.calendar = {"day_noun": "Day", "phases": ["Dawn", "Morning", "Night"], "era_name": None}
    assert timeline_service.advance_clock(world, day=2, phase="Night", steps=1) == (3, "Dawn")
    assert timeline_service.advance_clock(world, day=2, phase="Morning", steps=3) == (3, "Morning")
    assert timeline_service.advance_clock(world, day=2, phase="Morning", steps=0) == (2, "Morning")
    assert timeline_service.format_clock(world, 2, "Night") == "Day 2 · 16:00 · Night"


def test_snap_phase_falls_back_to_first_phase(session, world: World):
    world.calendar = {"day_noun": "Cycle", "phases": ["Red", "Green"], "era_name": None}
    assert timeline_service.snap_phase(world, "Blue") == "Red"
    assert timeline_service.snap_phase(world, "Day 9 · Green") == "Green"
    assert timeline_service.snap_phase(None, "Evening") == "Evening"


def test_resolve_calendar_spreads_legacy_string_phases(session, world: World):
    world.calendar = {"day_noun": "Day", "phases": ["Dawn", "Midday", "Night"], "era_name": None}
    cal = timeline_service.resolve_calendar(world)
    assert cal["ticks_per_day"] == 1440
    assert cal["phases"] == [
        {"name": "Dawn", "start_tick": 0},
        {"name": "Midday", "start_tick": 480},
        {"name": "Night", "start_tick": 960},
    ]
    assert timeline_service.phase_at_tick(cal, 479) == "Dawn"
    assert timeline_service.phase_at_tick(cal, 480) == "Midday"
    assert timeline_service.tick_of_phase(cal, "Night") == 960


def test_resolve_calendar_never_raises_on_infinity(session, world: World):
    """`int(float("inf"))` raises OverflowError, not ValueError.

    `World.calendar` is client-writable JSON and `resolve_calendar`
    promises never to raise; an `inf` slipped past the TypeError/
    ValueError guards and broke every clock consumer with a 500.
    """
    world.calendar = {
        "day_noun": "Day",
        "hours_per_day": float("inf"),
        "minutes_per_hour": float("nan"),
        "epoch_year": float("inf"),
        "phases": [{"name": "Dawn", "start_tick": float("inf")}, {"name": "Night", "start_tick": 100}],
    }
    cal = timeline_service.resolve_calendar(world)
    # inf/nan numerics fall back to defaults; the inf-startTick band is dropped.
    assert cal["hours_per_day"] == 24
    assert cal["epoch_year"] == 1
    assert [p["name"] for p in cal["phases"]] == ["Night"]


def test_crossover_create_validators_raise_value_error_not_comfy_error():
    """Pydantic converts only ValueError to a 422.

    `CrossoverTimelineCreate` raised the ComfyError `ValidationError`
    inside its validators, which propagated raw and surfaced as a 500.
    """
    from pydantic import ValidationError as PydanticValidationError

    from api.routes.world_vault.worlds import CrossoverTimelineCreate

    with pytest.raises(PydanticValidationError):
        CrossoverTimelineCreate(source_world_id="a", target_world_id="a", name="x")
    with pytest.raises(PydanticValidationError):
        CrossoverTimelineCreate(source_world_id="a", target_world_id="b", name="x", kind="bogus")


def test_advance_ticks_wraps_custom_day_shape(session, world: World):
    # A 14-hour day of 40-minute hours: 560 ticks/day.
    world.calendar = {
        "day_noun": "Bell",
        "phases": [{"name": "Watch", "start_tick": 0}, {"name": "Deep", "start_tick": 280}],
        "hours_per_day": 14,
        "minutes_per_hour": 40,
        "era_name": None,
    }
    assert timeline_service.advance_ticks(world, day=2, tick=559, minutes=1) == (3, 0)
    assert timeline_service.advance_ticks(world, day=2, tick=100, minutes=500) == (3, 40)
    assert timeline_service.advance_ticks(world, day=2, tick=100, minutes=0) == (2, 100)
    assert timeline_service.advance_ticks(world, day=1, tick=0, minutes=-50) == (1, 0)


def test_format_clock_tick_with_era(session, world: World):
    world.calendar = {
        "day_noun": "Day",
        "era_name": "United Federation",
        "epoch_year": 390,
        "epoch_day_index": 85,
        "days_per_year": 360,
        "hours_per_day": 24,
        "minutes_per_hour": 60,
        "phases": [
            {"name": "Night Watch", "start_tick": 0},
            {"name": "Morning Watch", "start_tick": 360},
            {"name": "Evening", "start_tick": 1080},
        ],
    }
    assert (
        timeline_service.format_clock_tick(world, 1, 554)
        == "86th day of United Federation Year 390 · 09:14 · Morning Watch"
    )
    # Legacy adapter renders the same moment from its phase label.
    assert timeline_service.format_clock(world, 1, "Morning Watch") == (
        "86th day of United Federation Year 390 · 06:00 · Morning Watch"
    )


def test_format_clock_tick_without_era(session, world: World):
    world.calendar = {"day_noun": "Bell", "phases": ["Dawn", "Night"], "era_name": None}
    assert timeline_service.format_clock_tick(world, 7, 60) == "Bell 7 · 01:00 · Dawn"


def test_migration_128_tick_clock(session):
    from infrastructure.migrations.steps import _migration_128_tick_clock

    w = World(
        name="Tick World", calendar={"day_noun": "Bell", "phases": ["Dawn", "Evening", "Night"], "era_name": None}
    )
    session.add(w)
    session.commit()
    session.refresh(w)
    chat = Chat(
        name="Tick Chat",
        world_id=w.id,
        state_snapshot={"world_clock": {"day": 3, "time_of_day": "Evening", "location": "Pier"}},
    )
    session.add(chat)
    session.commit()
    session.refresh(chat)
    tl = Timeline(
        world_id=w.id,
        kind="chat",
        chat_id=chat.id,
        name="Tick Chat",
        start_day=3,
        start_phase="Evening",
        start_location_label="Pier",
    )
    session.add(tl)
    session.flush()
    commit = TimelineCommit(
        timeline_id=tl.id,
        seq=1,
        parent_commit_ids=[],
        kind="system",
        clock_day=3,
        clock_phase="Evening",
        sealed_at=NOW,
    )
    session.add(commit)
    session.commit()
    _migration_128_tick_clock(session.connection())
    session.commit()
    session.expire_all()
    # 3 phases over 1440 ticks: Dawn 0, Evening 480, Night 960.
    refreshed_world = session.get(World, w.id)
    assert refreshed_world.calendar["phases"][1] == {"name": "Evening", "start_tick": 480}
    assert refreshed_world.calendar["hours_per_day"] == 24
    refreshed_tl = session.get(Timeline, tl.id)
    assert refreshed_tl.start_tick == 480
    assert refreshed_tl.start_phase == "Evening"
    refreshed_commit = session.get(TimelineCommit, commit.id)
    assert refreshed_commit.clock_tick == 480
    clock = session.get(Chat, chat.id).state_snapshot["world_clock"]
    assert clock["tick"] == 480
    assert clock["time_of_day"] == "Evening"
    assert clock["day"] == 3


def test_append_commit_snaps_invalid_phase(session, two_turn_chat):
    _chat, timeline, _t1, _t2 = two_turn_chat
    commit = timeline_service.append_commit(session, timeline, kind="chat_turn", clock_day=0, clock_phase="Bogus")
    assert commit.clock_day == 1
    assert commit.clock_phase == timeline_service.calendar_phases(session.get(World, timeline.world_id))[0]


def test_story_commit_carries_state_snapshot(session, world: World):
    from api.routes.world_vault.stories import _append_story_commit

    story = Story(title="Carry", world_id=world.id, memory="m")
    session.add(story)
    session.commit()
    session.refresh(story)
    timeline = timeline_service.create_timeline(
        session, world_id=world.id, kind="story", story_id=story.id, name=story.title
    )
    lived = {"world_clock": {"day": 2, "time_of_day": "Morning", "location": "Keep"}, "inventory": ["rope"]}
    timeline_service.append_commit(
        session,
        timeline,
        kind="story_beat",
        snapshot_after={"memory": "m", "beat_id": "seed", "state_snapshot": lived},
        sealed=True,
    )
    chapter = StoryChapter(story_id=story.id, chapter_number=1, title="C1", content="")
    session.add(chapter)
    session.commit()
    _beat = StoryBeat(chapter_id=chapter.id, position=0, role="narrator", content="Seed beat.")
    session.add(_beat)
    session.commit()
    session.refresh(_beat)
    _append_story_commit(session, chapter, _beat.id)
    session.commit()
    head = timeline_service.head_commit(session, timeline)
    # Superseded 2026-12-16: story commits now advance the clock by the
    # per-beat baseline and normalise phase from tick, instead of carrying
    # the snapshot byte-identical. Inventory/location/day carry unchanged.
    carried = head.snapshot_after["state_snapshot"]
    assert carried["inventory"] == lived["inventory"]
    assert carried["world_clock"]["day"] == 2
    assert carried["world_clock"]["location"] == "Keep"
    assert carried["world_clock"]["tick"] == (960 + timeline_service.STORY_BEAT_BASELINE_TICKS)
    assert carried["world_clock"]["time_of_day"] == timeline_service.phase_at_tick(
        timeline_service.resolve_calendar(world), carried["world_clock"]["tick"]
    )
    assert head.clock_day == 2
    assert head.clock_phase == carried["world_clock"]["time_of_day"]


def test_migration_124_normalizes_clocks(session):
    from infrastructure.migrations.steps import _migration_124_normalize_timeline_clocks

    w = World(name="Old Cycles", calendar={"day_noun": "Cycle", "phases": ["Red", "Green"], "era_name": None})
    session.add(w)
    session.commit()
    session.refresh(w)
    chat = Chat(name="Legacy", world_id=w.id, state_snapshot={"world_clock": {"day": 1, "time_of_day": "Blue"}})
    session.add(chat)
    session.commit()
    session.refresh(chat)
    # Bypass service validation to seed legacy invalid rows, as prod had them.
    tl = Timeline(
        world_id=w.id,
        kind="chat",
        chat_id=chat.id,
        name="Legacy",
        start_day=0,
        start_phase="Blue",
        start_location_label="",
    )
    session.add(tl)
    session.flush()
    commit = TimelineCommit(
        timeline_id=tl.id, seq=1, parent_commit_ids=[], kind="system", clock_day=0, clock_phase="Blue", sealed_at=NOW
    )
    session.add(commit)
    session.commit()
    _migration_124_normalize_timeline_clocks(session.connection())
    session.commit()
    session.expire_all()
    refreshed_tl = session.get(Timeline, tl.id)
    assert refreshed_tl.start_phase == "Red"
    assert refreshed_tl.start_day == 1
    assert refreshed_tl.start_location_label == "Starting Scene"
    refreshed_commit = session.get(TimelineCommit, commit.id)
    assert refreshed_commit.clock_phase == "Red"
    assert refreshed_commit.clock_day == 1
    assert session.get(Chat, chat.id).state_snapshot["world_clock"]["time_of_day"] == "Red"


def test_crossover_timeline_requires_grant_and_seeds_genesis(client, session, world: World):
    other = World(name="Other Shore")
    session.add(other)
    session.commit()
    session.refresh(other)

    denied = client.post(
        "/api/v2/worlds/crossovers/timeline",
        json={"source_world_id": world.id, "target_world_id": other.id, "name": "Nope", "kind": "chat"},
    )
    assert denied.status_code == 400, denied.text

    grant = client.post(f"/api/v2/worlds/{world.id}/crossovers", json={"target_world_id": other.id})
    assert grant.status_code in (200, 201), grant.text

    created = client.post(
        "/api/v2/worlds/crossovers/timeline",
        json={"source_world_id": world.id, "target_world_id": other.id, "name": "Two Shores", "kind": "chat"},
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["world_id"] not in (world.id, other.id)
    assert body["chat_id"]
    genesis = session.exec(
        select(TimelineCommit).where(TimelineCommit.timeline_id == body["timeline_id"]).order_by(TimelineCommit.seq)
    ).first()
    assert genesis.snapshot_after["crossover_of"] == [world.id, other.id]


def test_create_chat_rejected_phase_persists_no_chat(client, session, world: World):
    """A bogus explicit start_phase must fail without an orphan Chat row."""
    from sqlalchemy import func as _func

    before = session.exec(select(_func.count()).select_from(Chat)).one()
    resp = client.post(
        "/api/v2/chats",
        json={"name": "Bad phase", "world_id": world.id, "start_phase": "BogusPhase"},
    )
    assert resp.status_code == 400, resp.text
    session.expire_all()
    after = session.exec(select(_func.count()).select_from(Chat)).one()
    assert after == before


def test_migration_125_heals_pure_fork_mints_only(session, world: World):
    """Migration 125 nulls branch_id only for single-generation fork mints.

    A pure fork (every message on one non-null branch) becomes readable via
    the default NULL thread. A mixed chat — NULL originals beside branch
    copies — is a live multi-thread chat and must be left untouched.
    """
    from infrastructure.migrations.steps import _migration_125_fork_branch_pointer

    parent_tl = Timeline(world_id=world.id, kind="chat", name="Parent")
    session.add(parent_tl)
    session.commit()
    session.refresh(parent_tl)

    pure = Chat(name="Pure fork", world_id=world.id)
    session.add(pure)
    session.commit()
    session.refresh(pure)
    pure_tl = Timeline(
        world_id=world.id,
        kind="chat",
        chat_id=pure.id,
        name="Pure fork",
        forked_from_timeline_id=parent_tl.id,
        forked_from_commit_id=None,
    )
    session.add(pure_tl)
    session.flush()
    pure.timeline_id = pure_tl.id
    m1 = Message(chat_id=pure.id, role=MessageRole.USER, content="a", branch_id="b1")
    m2 = Message(chat_id=pure.id, role=MessageRole.CHAR, content="b", branch_id="b1")
    session.add_all([m1, m2])

    mixed = Chat(name="Mixed fork", world_id=world.id)
    session.add(mixed)
    session.commit()
    session.refresh(mixed)
    mixed_tl = Timeline(
        world_id=world.id,
        kind="chat",
        chat_id=mixed.id,
        name="Mixed fork",
        forked_from_timeline_id=parent_tl.id,
    )
    session.add(mixed_tl)
    session.flush()
    mixed.timeline_id = mixed_tl.id
    m3 = Message(chat_id=mixed.id, role=MessageRole.USER, content="c", branch_id=None)
    m4 = Message(chat_id=mixed.id, role=MessageRole.CHAR, content="d", branch_id="b2")
    session.add_all([m3, m4])
    session.commit()

    _migration_125_fork_branch_pointer(session.connection())
    session.commit()
    session.expire_all()

    assert session.get(Message, m1.id).branch_id is None
    assert session.get(Message, m2.id).branch_id is None
    assert session.get(Chat, pure.id).active_branch_id is None
    # Mixed chat untouched: threads not merged.
    assert session.get(Message, m3.id).branch_id is None
    assert session.get(Message, m4.id).branch_id == "b2"


def test_timeline_payload_carries_world_day_noun(client, session, world: World):
    """The spine payload names the world's day noun so the UI never hardcodes 'Day'."""
    from api.routes.world_vault.timelines import _timeline_payload

    world.calendar = {"day_noun": "Bell", "phases": ["First Toll", "Second Toll"], "era_name": None}
    session.add(world)
    session.commit()
    chat = Chat(name="Bell chat", world_id=world.id)
    session.add(chat)
    session.commit()
    session.refresh(chat)
    tl = timeline_service.create_timeline(
        session, world_id=world.id, kind="chat", chat_id=chat.id, name="Bell chat", start_phase="First Toll"
    )
    session.commit()
    payload = _timeline_payload(session, tl)
    assert payload["timeline"]["day_noun"] == "Bell"


def test_timeline_payload_caps_commits_and_flags_truncation(session, world: World):
    """A years-long chat's spine read must not ship its whole history.

    The cap keeps the newest commits (head/tip are always among them) and
    flags the truncation so the client knows the list is partial.
    """
    from api.routes.world_vault.timelines import SPINE_COMMIT_LIMIT, _timeline_payload

    chat = Chat(name="Long chat", world_id=world.id)
    session.add(chat)
    session.commit()
    session.refresh(chat)
    tl = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id, name="Long chat")
    session.commit()
    for i in range(SPINE_COMMIT_LIMIT + 5):
        timeline_service.append_commit(session, tl, kind="chat_turn", summary=f"turn {i}")
    session.commit()
    payload = _timeline_payload(session, tl)
    assert payload["truncated"] is True
    assert payload["total_commits"] == SPINE_COMMIT_LIMIT + 6  # + genesis
    assert len(payload["commits"]) == SPINE_COMMIT_LIMIT
    # Newest first-class data survives: tip is the last appended commit.
    assert payload["tip_commit_id"] == payload["commits"][-1]["id"]


def test_seed_initial_state_snapshot_honors_start_day():
    """A fresh seeded clock starts on the timeline's start_day, not Day 1."""
    from services.updater_service import seed_initial_state_snapshot

    snap = seed_initial_state_snapshot(story_location="Old Bell Tower", start_day=7)
    assert snap["world_clock"]["day"] == 7
    assert snap["world_clock"]["chronology_log"][0]["day"] == 7

    defaulted = seed_initial_state_snapshot(story_location="Old Bell Tower")
    assert defaulted["world_clock"]["day"] == 1


def test_timeline_payload_pages_backwards_with_before_seq(session, world: World):
    """`before_seq` windows to older commits so the spine can page back."""
    from api.routes.world_vault.timelines import _timeline_payload

    chat = Chat(name="Paged chat", world_id=world.id)
    session.add(chat)
    session.commit()
    session.refresh(chat)
    tl = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id, name="Paged chat")
    session.commit()
    for i in range(4):
        timeline_service.append_commit(session, tl, kind="chat_turn", summary=f"turn {i}")
    session.commit()

    latest = _timeline_payload(session, tl)
    assert latest["total_commits"] == 5
    assert latest["has_older"] is False
    assert latest["oldest_seq"] == 1

    older = _timeline_payload(session, tl, before_seq=3)
    assert [c["seq"] for c in older["commits"]] == [1, 2]
    assert older["oldest_seq"] == 1
    # Head/tip still describe the whole timeline, not the window.
    assert older["tip_commit_id"] == latest["tip_commit_id"]
    assert older["total_commits"] == 5


def test_append_time_jump_sets_clock_and_seals(session, world: World):
    """A time jump is a sealed commit that rewrites the chat's live clock."""
    chat = Chat(
        name="Jump chat",
        world_id=world.id,
        state_snapshot={"world_clock": {"day": 1, "time_of_day": "Evening", "tick": 960}},
    )
    session.add(chat)
    session.commit()
    session.refresh(chat)
    tl = timeline_service.create_timeline(
        session, world_id=world.id, kind="chat", chat_id=chat.id, name="Jump chat", start_phase="Evening"
    )
    session.commit()

    commit = timeline_service.append_time_jump(session, tl, day=14, phase="Dawn", summary="Three winters later")
    session.commit()
    session.refresh(chat)

    assert commit.kind == "time_jump"
    assert commit.sealed_at is not None
    assert commit.clock_day == 14
    assert commit.clock_phase == "Dawn"
    assert commit.clock_tick == 0
    clock = chat.state_snapshot["world_clock"]
    assert clock["day"] == 14
    assert clock["time_of_day"] == "Dawn"
    assert chat.story_time.startswith("Day 14")


def test_append_time_jump_refuses_rewound_timeline(session, world: World):
    """Jumping while HEAD is behind the tip would rewrite the abandoned
    future's clock lineage — refused until HEAD returns to the tip."""
    from core.exceptions import ValidationError

    chat = Chat(name="Rewound jump", world_id=world.id)
    session.add(chat)
    session.commit()
    session.refresh(chat)
    tl = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id, name="Rewound jump")
    session.commit()
    timeline_service.append_commit(session, tl, kind="chat_turn", sealed=True)
    session.commit()
    session.refresh(tl)
    genesis = timeline_service.commits_of(session, tl)[0]
    tl.head_commit_id = genesis.id
    session.add(tl)
    session.commit()

    with pytest.raises(ValidationError):
        timeline_service.append_time_jump(session, tl, day=9, phase="Night")


# --- 2026-12-10 B-32/B-33/B-34/B-35/B-36 regression tests -------------------


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan"), "inf", "two", None])
def test_advance_ticks_never_raises_on_bad_inputs(world: World, bad):
    """`advance_ticks`/`format_clock_tick` promised tolerant coercion but only
    caught TypeError/ValueError — `int(float("inf"))` raises OverflowError and
    broke every clock consumer (B-32)."""
    assert timeline_service.advance_ticks(world, day=bad, tick=0, minutes=0) == (1, 0)
    assert timeline_service.advance_ticks(world, day=1, tick=bad, minutes=0)[1] == 0
    assert timeline_service.advance_ticks(world, day=1, tick=0, minutes=bad) == (1, 0)
    rendered = timeline_service.format_clock_tick(world, bad, bad)
    assert isinstance(rendered, str) and rendered


def test_advance_clock_coerces_bad_steps(world: World):
    """`advance_clock` never coerced `steps`: a float raised TypeError, `inf`
    raised OverflowError (B-32)."""
    day, phase = timeline_service.advance_clock(world, day=1, phase="Dawn", steps=float("inf"))
    assert day >= 1 and isinstance(phase, str)
    day, _ = timeline_service.advance_clock(world, day=1, phase="Dawn", steps=1.0)
    assert day >= 1


def test_validate_tick_phases_accepts_band_dict_phases(world: World):
    """Band dicts are the canonical stored `phases` shape; `_validate_tick_phases`
    compared string labels against raw dicts and 400ed legitimate calendars
    (B-33)."""
    from core.exceptions import ValidationError

    from api.routes.world_vault.worlds import _validate_tick_phases

    band_calendar = {
        "phases": [{"name": "Dawn", "start_tick": 0}, {"name": "Night", "start_tick": 100}],
        "tick_phases": ["Dawn", "Night"],
    }
    _validate_tick_phases(band_calendar)  # must not raise
    with pytest.raises(ValidationError):
        _validate_tick_phases({**band_calendar, "tick_phases": ["Noon"]})


def test_create_chat_request_bounds_start_day():
    """`start_day = 10**20` overflowed the PG INTEGER column at insert (B-35)."""
    from pydantic import ValidationError as PydanticValidationError

    from api.routes.world_vault.chats import CreateChatRequest

    with pytest.raises(PydanticValidationError):
        CreateChatRequest(start_day=10**20)
    assert CreateChatRequest(start_day=1).start_day == 1


def test_create_timeline_clamps_huge_start_day(session: Session, world: World):
    chat = Chat(name="Wide day", world_id=world.id)
    session.add(chat)
    session.commit()
    tl = timeline_service.create_timeline(
        session, world_id=world.id, kind="chat", chat_id=chat.id, name="Wide day", start_day=10**20
    )
    assert tl.start_day == 1


def test_sampler_and_map_fields_reject_non_finite():
    """Float fields accepted inf/nan; sampler values flow verbatim into the
    provider workflow where inf serialises to invalid strict JSON (B-36)."""
    from pydantic import ValidationError as PydanticValidationError

    from api.routes.world_vault.chats import UpdateChatRequest
    from api.routes.world_vault.locations import LocationCreate, LocationUpdate

    for bad in (float("inf"), float("nan")):
        with pytest.raises(PydanticValidationError):
            UpdateChatRequest(temperature=bad)
        with pytest.raises(PydanticValidationError):
            LocationCreate(name="Peak", map_x=bad)
        with pytest.raises(PydanticValidationError):
            LocationUpdate(map_x=bad)
    assert UpdateChatRequest(temperature=0.7).temperature == 0.7
    assert LocationCreate(name="Peak", map_x=1.5).map_x == 1.5


def test_config_number_rejects_non_finite():
    """`_check_range` let nan through (both comparisons false) and inf past
    one-sided bounds (B-36)."""
    from config import _number

    for bad in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(ValueError):
            _number("ai", "maxContextTokens", bad)
    assert _number("ai", "maxContextTokens", 4096) == 4096.0
    assert _number("ai", "maxContextTokens", None) is None


def test_coerce_int_string_branch_never_raises_on_inf():
    """`coerce_int("inf")` raised OverflowError while the float branch was
    guarded — a stored `{"day": "inf"}` clock broke every tick (B-32)."""
    from services.updater_service import coerce_int

    assert coerce_int("inf", 7) == 7
    assert coerce_int("-inf", 7) == 7
    assert coerce_int("inf", 7) is not None
    assert coerce_int(float("inf"), 7) == 7
    assert coerce_int("3", 7) == 3


def test_fork_story_at_beat_reports_approximate_without_snapshot(session: Session, world: World):
    """`fork_story_at_beat` hardcoded `snapshot_approximate: False` even when
    the anchor had no snapshot at all (B-34); clients could not distinguish an
    exact fork from an empty-state one."""
    from api.routes.world_vault.timelines import fork_story_at_beat

    story = Story(title="Fork me", world_id=world.id, memory="m")
    session.add(story)
    session.commit()
    session.refresh(story)
    tl = timeline_service.create_timeline(session, world_id=world.id, kind="story", story_id=story.id, name=story.title)
    session.commit()
    chapter = StoryChapter(story_id=story.id, chapter_number=1, title="C1", content="")
    session.add(chapter)
    session.commit()
    session.refresh(chapter)
    beat = StoryBeat(chapter_id=chapter.id, position=0, role="narrator", content="Opening.")
    session.add(beat)
    session.commit()
    session.refresh(beat)
    # Legacy bare beat. New appends supply a full snapshot automatically.
    from core.entities import TimelineCommit

    prior = timeline_service.head_commit(session, tl)
    anchor = TimelineCommit(
        timeline_id=tl.id,
        seq=prior.seq + 1,
        parent_commit_ids=[prior.id],
        kind="story_beat",
        beat_id=beat.id,
        snapshot_after=None,
    )
    session.add(anchor)
    session.flush()
    tl.head_commit_id = anchor.id
    session.commit()

    result = fork_story_at_beat(session, story, beat)
    assert result["snapshot_approximate"] is True


def test_fork_story_at_beat_exact_when_snapshot_present(session: Session, world: World):
    from api.routes.world_vault.timelines import fork_story_at_beat

    story = Story(title="Fork exact", world_id=world.id, memory="m")
    session.add(story)
    session.commit()
    session.refresh(story)
    tl = timeline_service.create_timeline(session, world_id=world.id, kind="story", story_id=story.id, name=story.title)
    session.commit()
    chapter = StoryChapter(story_id=story.id, chapter_number=1, title="C1", content="")
    session.add(chapter)
    session.commit()
    session.refresh(chapter)
    beat = StoryBeat(chapter_id=chapter.id, position=0, role="narrator", content="Opening.")
    session.add(beat)
    session.commit()
    session.refresh(beat)
    lived = {"world_clock": {"day": 1, "time_of_day": "Dawn", "location": "Keep"}}
    timeline_service.append_commit(
        session,
        tl,
        kind="story_beat",
        beat_id=beat.id,
        snapshot_after={"memory": "m", "state_snapshot": lived},
        sealed=True,
    )
    session.commit()

    result = fork_story_at_beat(session, story, beat)
    assert result["snapshot_approximate"] is False


def test_latest_commits_matches_full_list_tail(session: Session, world: World):
    """The bounded spine query must return exactly the newest N commits in
    seq order — the same window the old load-all-then-slice produced
    (2026-12-10 I-10)."""
    chat = Chat(name="Bounded", world_id=world.id)
    session.add(chat)
    session.commit()
    session.refresh(chat)
    tl = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id, name="Bounded")
    session.commit()
    for i in range(12):
        timeline_service.append_commit(session, tl, kind="chat_turn", summary=f"turn {i}")
    session.commit()

    full = timeline_service.commits_of(session, tl)
    tail = timeline_service.latest_commits(session, tl, 5)
    assert [c.id for c in tail] == [c.id for c in full[-5:]]
    assert timeline_service.commit_count(session, tl) == len(full)
    # Limit above the total returns everything, in order.
    assert [c.id for c in timeline_service.latest_commits(session, tl, 10_000)] == [c.id for c in full]


def test_create_crossover_grant_race_returns_existing_edge():
    """Concurrent duplicate grants hit `idx_world_edge_unique`; the route
    check-then-inserts without catching IntegrityError and 500ed (B-31
    companion finding). The handler now rolls back and returns the edge."""
    from unittest.mock import patch

    from sqlalchemy.exc import IntegrityError

    from api.routes.world_vault.worlds import CrossoverCreate, create_crossover
    from core.entities import WorldEdge

    class _Repo:
        def __init__(self, entity):
            self._entity = entity

        def get(self, _id):
            return self._entity

    source = World(name="Origin")
    existing = WorldEdge(
        source_entity_type="world",
        source_entity_id="src",
        target_entity_type="world",
        target_entity_id="dst",
        relation_type="crossover",
        label="Crossover from Origin",
    )
    calls = {"n": 0}

    def fake_grant(_session, _src, _dst):
        calls["n"] += 1
        return existing if calls["n"] > 1 else None

    class _Session:
        def add(self, _edge):
            pass

        def commit(self):
            raise IntegrityError("INSERT", {}, Exception("dup"))

        def rollback(self):
            pass

        def refresh(self, _edge):
            pass

    with patch("services.world_ownership.crossover_grant", side_effect=fake_grant):
        result = create_crossover(
            "src",
            CrossoverCreate(target_world_id="dst"),
            session=_Session(),
            world_repo=_Repo(source),
        )
    # The repos return the same stub object; assert the existing edge came back.
    assert result is existing


# --- Clock rollback + seal regression (live dogfood repro) -------------------
# A chat seeded at Evening/tick 960 had its clock rewritten to Dawn/tick 0
# by a phase-only Statekeeper delta (chronology tick 0 after tick 960), and
# chat_turn/story_beat/system commits were left sealed_at=null forever.


def _clock_chat(session, world, clock, *, story_time=None):
    chat = Chat(
        name="Clock chat",
        world_id=world.id,
        story_time=story_time,
        state_snapshot={"world_clock": clock, "inventory": []},
    )
    session.add(chat)
    session.commit()
    session.refresh(chat)
    tl = timeline_service.create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id, name=chat.name)
    session.commit()
    return chat, tl


def test_phase_only_delta_never_rolls_tick_back_same_day(session, world: World):
    """The dogfood repro: Evening 960 + a Dawn phase word stays Evening 960."""
    from services.updater_service import _apply_updater_result

    chat, _tl = _clock_chat(
        session,
        world,
        {"day": 1, "tick": 960, "time_of_day": "Evening", "location": "Market"},
        story_time="Dawn",
    )
    result = _apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=None,
        raw_text='{"story_time": "Dawn", "chronology_event": "The sun rose."}',
    )
    assert result.get("applied") is True
    session.refresh(chat)
    clock = chat.state_snapshot["world_clock"]
    assert clock["tick"] == 960
    assert clock["time_of_day"] == "Evening"
    assert chat.story_time == "Evening"
    assert clock["chronology_log"][-1]["tick"] == 960


def test_phase_only_delta_keeps_tick_inside_band(session, world: World):
    """Re-reporting the current phase must not reset to the band start."""
    from services.updater_service import _apply_updater_result

    chat, _tl = _clock_chat(
        session,
        world,
        {"day": 1, "tick": 1000, "time_of_day": "Evening", "location": "Market"},
        story_time="Evening",
    )
    result = _apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=None,
        raw_text='{"inventory_add": ["map"]}',
    )
    assert result.get("applied") is True
    session.refresh(chat)
    clock = chat.state_snapshot["world_clock"]
    assert clock["tick"] == 1000
    assert clock["time_of_day"] == "Evening"


def test_phase_only_forward_advance_uses_band_start(session, world: World):
    """A phase ahead of the prior tick still advances, to its band start."""
    from services.updater_service import _apply_updater_result

    chat, _tl = _clock_chat(
        session,
        world,
        {"day": 1, "tick": 100, "time_of_day": "Dawn", "location": "Market"},
        story_time="Evening",
    )
    result = _apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=None,
        raw_text='{"story_time": "Evening"}',
    )
    assert result.get("applied") is True
    session.refresh(chat)
    clock = chat.state_snapshot["world_clock"]
    assert clock["tick"] == 960
    assert clock["time_of_day"] == "Evening"


def test_explicit_tick_before_prior_wraps_to_next_day(session, world: World):
    """02:15 after a 16:00 clock is past midnight, not a same-day rollback."""
    from services.updater_service import _apply_updater_result

    chat, _tl = _clock_chat(
        session,
        world,
        {"day": 1, "tick": 960, "time_of_day": "Evening", "location": "Market"},
        story_time="Evening",
    )
    result = _apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=None,
        raw_text='{"story_time": "02:15 AM"}',
    )
    assert result.get("applied") is True
    session.refresh(chat)
    clock = chat.state_snapshot["world_clock"]
    assert clock["day"] == 2
    assert clock["tick"] == 135
    assert clock["time_of_day"] == "Dawn"


def test_seed_infers_phase_from_greeting_not_evening_default(session):
    """No default_time: the greeting's dawn seeds Dawn, not Evening 960."""
    from core.entities import Character
    from services.updater_service import seed_initial_state_snapshot

    char = Character(name="Pip", first_mes="At dawn, Pip wakes in the harbor mist.")
    snap = seed_initial_state_snapshot(character=char, session=session)
    clock = snap["world_clock"]
    assert clock["time_of_day"] == "Dawn"
    assert clock["tick"] == 300

    plain = seed_initial_state_snapshot(character=Character(name="Pip", first_mes="Hello, traveler."), session=session)
    assert plain["world_clock"]["time_of_day"].endswith("Dawn")
    assert plain["world_clock"]["tick"] == 300


def test_bound_commit_seals_even_when_newer_turn_appended(session, world: World):
    """A delayed Statekeeper cannot apply turn 1 after turn 2 owns HEAD."""
    from services import play_guard
    from services.updater_service import _apply_updater_result

    chat, timeline = _clock_chat(
        session,
        world,
        {"day": 1, "tick": 960, "time_of_day": "Evening", "location": "Market"},
        story_time="Evening",
    )
    from copy import deepcopy

    initial = {"world_clock": dict(chat.state_snapshot["world_clock"]), "inventory": []}
    commit1 = timeline_service.append_commit(session, timeline, kind="chat_turn", snapshot_after=initial, sealed=False)
    before_first = deepcopy(commit1.snapshot_after)
    origin1 = play_guard.play_origin(timeline, chat.active_branch_id)

    commit2_snapshot = {
        "world_clock": dict(chat.state_snapshot["world_clock"]),
        "inventory": ["brass key", "iron amulet"],
    }
    commit2 = timeline_service.append_commit(
        session, timeline, kind="chat_turn", snapshot_after=commit2_snapshot, sealed=False
    )
    before_second = deepcopy(commit2.snapshot_after)
    session.commit()

    result = _apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=None,
        raw_text='{"inventory_add": ["late key"]}',
        triggered_gates=["gate_inventory_or_items"],
        commit_id=commit1.id,
        play_origin=origin1,
        elapsed_ticks=5,
    )
    assert result == {"applied": False, "world_disposition": "superseded"}
    session.refresh(chat)
    session.refresh(commit1)
    session.refresh(commit2)
    assert chat.state_snapshot["inventory"] == ["brass key", "iron amulet"]
    assert commit1.sealed_at is not None
    assert commit1.snapshot_after == before_first
    assert commit2.sealed_at is None
    assert commit2.snapshot_after == before_second


def test_unbound_apply_seals_latest_open_and_sweeps_older_open(session, world: World):
    """Legacy unbound jobs: the latest open chat_turn seals with the new
    snapshot; older open turns are swept sealed, snapshots untouched."""
    from services.updater_service import _apply_updater_result

    chat, tl = _clock_chat(
        session,
        world,
        {"day": 1, "tick": 960, "time_of_day": "Evening", "location": "Market"},
        story_time="Evening",
    )
    c1 = timeline_service.append_commit(session, tl, kind="chat_turn", snapshot_after={"inventory": ["a"]})
    c2 = timeline_service.append_commit(session, tl, kind="chat_turn", snapshot_after={"inventory": ["a", "b"]})
    # The live snapshot the Statekeeper advances must carry a/b (it reads
    # Chat.state_snapshot, not the commits' entry snapshots).
    chat.state_snapshot = {"world_clock": dict(chat.state_snapshot["world_clock"]), "inventory": ["a", "b"]}
    session.add(chat)
    session.commit()
    result = _apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=None,
        raw_text='{"inventory_add": ["c"]}',
    )
    assert result.get("applied") is True
    session.refresh(c1)
    session.refresh(c2)
    assert c2.sealed_at is not None
    assert c2.snapshot_after["inventory"] == ["a", "b", "c"]
    assert c1.sealed_at is not None
    assert c1.snapshot_after["inventory"] == ["a"]


def test_story_statekeeper_stamps_sealed_at_on_beat_commit(session, world: World):
    """Story apply must stamp sealed_at, not just snapshot_after."""
    from services.updater_service import _apply_story_updater_result

    story = Story(
        title="Clock story",
        state_snapshot={
            "world_clock": {"day": 1, "tick": 960, "time_of_day": "Evening", "location": "Market"},
            "inventory": [],
        },
    )
    session.add(story)
    session.commit()
    session.refresh(story)
    tl = timeline_service.create_timeline(session, world_id=world.id, kind="story", story_id=story.id, name=story.title)
    session.commit()
    chapter = StoryChapter(story_id=story.id, chapter_number=1, title="Ch 1", content="")
    session.add(chapter)
    session.commit()
    session.refresh(chapter)
    beat = StoryBeat(chapter_id=chapter.id, position=0, role="narrator", content="Opening beat.")
    session.add(beat)
    session.commit()
    session.refresh(beat)
    beat_commit = timeline_service.append_commit(
        session,
        tl,
        kind="story_beat",
        beat_id=beat.id,
        snapshot_after={"memory": None, "beat_id": beat.id, "state_snapshot": dict(story.state_snapshot)},
        sealed=True,
    )
    session.commit()
    session.refresh(beat_commit)
    assert beat_commit.sealed_at is not None  # appended sealed at write time

    # Simulate a legacy unsealed story_beat (pre-fix rows): apply must seal it.
    beat_commit.sealed_at = None
    session.add(beat_commit)
    session.commit()

    result = _apply_story_updater_result(
        session,
        story_id=story.id,
        raw_text='{"story_time": "Dawn", "scene_summary": "Dawn broke over the market."}',
    )
    assert result.get("applied") is True
    session.refresh(beat_commit)
    assert beat_commit.sealed_at is not None
    assert beat_commit.snapshot_after["state_snapshot"]["world_clock"]["tick"] == 960
    assert beat_commit.snapshot_after["state_snapshot"]["world_clock"]["time_of_day"] == "Evening"
    session.refresh(story)
    assert story.state_snapshot["world_clock"]["tick"] == 960
