    Story,
    StoryBeat,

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
    assert timeline_service.format_clock(world, 2, "Night") == "Day 2, Night"


def test_snap_phase_falls_back_to_first_phase(session, world: World):
    world.calendar = {"day_noun": "Cycle", "phases": ["Red", "Green"], "era_name": None}
    assert timeline_service.snap_phase(world, "Blue") == "Red"
    assert timeline_service.snap_phase(world, "Day 9 · Green") == "Green"
    assert timeline_service.snap_phase(None, "Evening") == "Evening"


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
    assert head.snapshot_after["state_snapshot"] == lived
    assert head.clock_day == 2
    assert head.clock_phase == "Morning"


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
