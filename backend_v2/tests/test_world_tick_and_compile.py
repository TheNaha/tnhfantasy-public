"""Characterisation tests for the two async onboarding helpers that had none.

`compile_chat_to_story` and `run_world_tick` are reachable from a button on the
chat and world screens. They are `async def` only because a novelisation /
simulation LLM call sits in the middle; the database reads and writes around it
used to run inline on the event loop, so one click stalled every other request
and the WebSocket broadcast pump for the length of a full chat scan.

The tests pin the behaviour that must survive moving that work onto the offload
pool: the story and its first chapter are created with the beats, the world tick
moves the clock, and both fall back to the deterministic path when no provider
can answer.
"""

from datetime import datetime, timezone

import pytest

from core.entities import (
    Character,
    Chat,
    Location,
    Message,
    MessageRole,
    Story,
    StoryChapter,
    TimelineCommit,
    World,
)


def _seed_chat(session, with_image: bool = False):
    world = World(name="Verdant Reach")
    session.add(world)
    session.commit()
    session.refresh(world)

    # In the world, so `run_world_tick`'s member query finds it.
    character = Character(name="Aria", world_id=world.id)
    session.add(character)
    session.commit()
    session.refresh(character)

    chat = Chat(
        name="The Crossroads",
        character_id=character.id,
        persona_name="Traveller",
        story_location="Crossroads",
        world_id=world.id,
    )
    session.add(chat)
    session.commit()
    session.refresh(chat)
    from services import timeline_service as _ts

    _ts.create_timeline(session, world_id=world.id, kind="chat", chat_id=chat.id, name=chat.name)
    session.commit()
    session.refresh(chat)

    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.USER,
            content="We should head north.",
            created_at=datetime.now(timezone.utc),
        )
    )
    session.add(
        Message(
            chat_id=chat.id,
            role=MessageRole.CHAR,
            content="Then north it is.",
            image_path="chats/x/panel.png" if with_image else None,
            created_at=datetime.now(timezone.utc),
        )
    )
    session.commit()
    return world, character, chat


class TestCompileChatToStory:
    @pytest.mark.asyncio
    async def test_creates_a_story_with_one_chapter_and_the_turns_as_beats(self, session, monkeypatch):
        from services import world_onboarding_service as svc

        async def _no_llm(*_args, **_kwargs):
            return None, "heuristic"

        monkeypatch.setattr(svc, "_run_llm_json", _no_llm)
        _world, character, chat = _seed_chat(session, with_image=True)

        result = await svc.compile_chat_to_story(session, chat_id=chat.id)

        story = session.get(Story, result["story_id"])
        assert story is not None
        assert story.title == "The Crossroads"
        # The chat's own character comes along as the story's cast.
        assert story.character_ids == [character.id]
        # Provenance: the story inherits the chat's world so the member tables
        # agree with the dashboard.
        assert story.world_id == chat.world_id

        chapter = session.get(StoryChapter, result["chapter_id"])
        assert chapter is not None
        assert chapter.story_id == story.id
        assert chapter.chapter_number == 1
        assert "We should head north." in chapter.content
        # One narration beat per turn, plus one for the image.
        assert result["beats_count"] >= 2
        assert any(beat.get("type") == "image" for beat in chapter.beats)

    @pytest.mark.asyncio
    async def test_uses_the_novelised_prose_when_the_llm_answers(self, session, monkeypatch):
        from services import world_onboarding_service as svc

        async def _llm(*_args, **_kwargs):
            return {"chapter_title": "Chapter 1: North", "prose": "They walked north."}, "llm:p:m"

        monkeypatch.setattr(svc, "_run_llm_json", _llm)
        _world, _character, chat = _seed_chat(session)

        result = await svc.compile_chat_to_story(session, chat_id=chat.id)

        chapter = session.get(StoryChapter, result["chapter_id"])
        assert chapter.title == "Chapter 1: North"
        assert chapter.content == "They walked north."

    @pytest.mark.asyncio
    async def test_unknown_chat_is_a_404(self, session):
        from services import world_onboarding_service as svc
        from core.exceptions import NotFoundError

        with pytest.raises(NotFoundError):
            await svc.compile_chat_to_story(session, chat_id="missing")


class TestRunWorldTick:
    @pytest.mark.asyncio
    async def test_advances_the_clock_and_logs_the_events(self, session, monkeypatch):
        from services import world_onboarding_service as svc

        async def _no_llm(*_args, **_kwargs):
            return None, "heuristic"

        monkeypatch.setattr(svc, "_run_llm_json", _no_llm)
        world, character, chat = _seed_chat(session)
        session.add(Location(name="North Road", world_id=world.id))
        chat.state_snapshot = {"world_clock": {"day": 3, "time_of_day": "Night"}}
        session.add(chat)
        session.commit()

        result = await svc.run_world_tick(
            session,
            world_id=world.id,
            time_advance_label="+1 Day",
            active_chat_id=chat.id,
        )

        assert result["world_id"] == world.id
        assert result["events"], "the deterministic fallback always emits events"
        session.expire_all()
        refreshed = session.get(Chat, chat.id)
        clock = refreshed.state_snapshot["world_clock"]
        assert clock["day"] == 4
        # "+1 Day" advances a full calendar cycle: same phase, next day.
        # (The old hard-coded Night -> Morning rewrite is gone.)
        assert clock["time_of_day"] == "Night"
        assert len(clock["chronology_log"]) >= 1
        assert refreshed.story_time == "Day 4 · 20:00 · Night"
        # Off-screen movement lives in the snapshot, never on the shared
        # Character row (which would leak across sibling timelines).
        assert session.get(Character, character.id).default_location is None
        assert "Aria" in refreshed.state_snapshot.get("npc_whereabouts", {})
        assert result["timeline_commit_id"] is not None
        assert result["clock"] == {"day": 4, "tick": 1200, "phase": "Night"}
        tick_commit = session.get(TimelineCommit, result["timeline_commit_id"])
        assert tick_commit is not None
        assert tick_commit.kind == "world_tick"
        assert tick_commit.sealed_at is not None
        assert tick_commit.snapshot_after["world_clock"]["day"] == 4

    @pytest.mark.asyncio
    async def test_unknown_world_is_a_404(self, session):
        from services import world_onboarding_service as svc
        from core.exceptions import NotFoundError

        with pytest.raises(NotFoundError):
            await svc.run_world_tick(session, world_id="missing")

    @pytest.mark.asyncio
    async def test_the_clock_survives_a_reload_and_advances_again(self, session, monkeypatch):
        """The tick's only top-level change is its nested `world_clock`.

        `dict(chat.state_snapshot or {})` copies the top level only, and
        `coerce_dict` hands back the object it is given, so mutating the clock
        mutated the ORM's own loaded value too: the new dict compared equal to
        the old one, no UPDATE was emitted, and `story_time` advanced to "Day 4"
        while `state_snapshot.world_clock` stayed at "Day 3" — the HUD clock and
        the header date disagreed, permanently. `snapshot_copy` breaks the
        aliasing; a second tick proves the first one was really persisted.
        """
        from services import world_onboarding_service as svc

        async def _no_llm(*_args, **_kwargs):
            return None, "heuristic"

        monkeypatch.setattr(svc, "_run_llm_json", _no_llm)
        world, _character, chat = _seed_chat(session)
        chat.state_snapshot = {"world_clock": {"day": 3, "time_of_day": "Night"}}
        session.add(chat)
        session.commit()

        await svc.run_world_tick(session, world_id=world.id, active_chat_id=chat.id)
        session.expire_all()
        assert session.get(Chat, chat.id).state_snapshot["world_clock"]["day"] == 4

        await svc.run_world_tick(session, world_id=world.id, active_chat_id=chat.id)
        session.expire_all()
        assert session.get(Chat, chat.id).state_snapshot["world_clock"]["day"] == 5

    async def test_tick_on_rewound_timeline_auto_forks(self, session, monkeypatch):
        """Rewound HEAD != tip: the tick forks at HEAD (like a send), carries
        its advanced snapshot into the fork, appends a sealed tick commit
        there, and leaves the original chat/timeline byte-identical."""
        from sqlmodel import select as _select

        from services import timeline_service as _ts
        from services import world_onboarding_service as svc

        async def _no_llm(*_args, **_kwargs):
            return None, "heuristic"

        monkeypatch.setattr(svc, "_run_llm_json", _no_llm)
        world, _character, chat = _seed_chat(session)
        chat.state_snapshot = {"world_clock": {"day": 3, "time_of_day": "Night"}}
        session.add(chat)
        session.commit()

        timeline = _ts.timeline_for_chat(session, chat)
        assert timeline is not None
        _ts.append_commit(session, timeline, kind="chat_turn", sealed=True)
        _ts.append_commit(session, timeline, kind="chat_turn", sealed=True)
        session.commit()
        session.refresh(timeline)
        commits = _ts.commits_of(session, timeline)
        # Rewind HEAD to genesis (seq 1); seqs 2..3 remain as the abandoned tip.
        timeline.head_commit_id = commits[0].id
        session.add(timeline)
        session.commit()
        orig_id = chat.id
        orig_timeline_id = timeline.id

        result = await svc.run_world_tick(
            session,
            world_id=world.id,
            time_advance_label="+1 Phase",
            active_chat_id=chat.id,
        )

        # A fork was minted and the tick commit landed in it.
        assert result["forked_chat_id"] is not None
        assert result["forked_chat_id"] != orig_id
        assert result["timeline_commit_id"] is not None
        session.expire_all()
        forked = session.get(Chat, result["forked_chat_id"])
        assert forked is not None
        assert forked.state_snapshot["world_clock"]["day"] == 4
        fork_timeline = _ts.timeline_for_chat(session, forked)
        assert fork_timeline is not None
        assert fork_timeline.forked_from_timeline_id == orig_timeline_id
        tick_commits = session.exec(
            _select(TimelineCommit).where(
                TimelineCommit.timeline_id == fork_timeline.id, TimelineCommit.kind == "world_tick"
            )
        ).all()
        assert len(tick_commits) == 1
        assert tick_commits[0].sealed_at is not None
        # The original chat and its abandoned future are untouched — clock
        # AND tick-written keys (npc_whereabouts must not leak across).
        original = session.get(Chat, orig_id)
        assert original.state_snapshot["world_clock"]["day"] == 3
        assert "npc_whereabouts" not in (original.state_snapshot or {})
        assert forked.state_snapshot.get("npc_whereabouts")
        orig_ticks = session.exec(
            _select(TimelineCommit).where(
                TimelineCommit.timeline_id == orig_timeline_id, TimelineCommit.kind == "world_tick"
            )
        ).all()
        assert orig_ticks == []

    @pytest.mark.asyncio
    async def test_tick_rewound_to_tick_commit_forks_full_prefix(self, session, monkeypatch):
        """HEAD rewound onto a `world_tick` commit (no message_id): the
        auto-fork must resolve to the nearest message-bearing ancestor and
        copy the full lived prefix — not fork empty at genesis."""
        from sqlmodel import select as _select

        from services import timeline_service as _ts
        from services import world_onboarding_service as svc

        async def _no_llm(*_args, **_kwargs):
            return None, "heuristic"

        monkeypatch.setattr(svc, "_run_llm_json", _no_llm)
        world, _character, chat = _seed_chat(session)
        chat.state_snapshot = {"world_clock": {"day": 3, "time_of_day": "Night"}}
        session.add(chat)
        session.commit()

        timeline = _ts.timeline_for_chat(session, chat)
        assert timeline is not None
        # A message-bearing turn commit (the seeded reply), then a sealed
        # world_tick commit (no message), then one more turn so HEAD can
        # sit BEHIND the tick when rewound onto it.
        reply = session.exec(
            _select(Message).where(Message.chat_id == chat.id, Message.role == MessageRole.CHAR)
        ).first()
        assert reply is not None
        _ts.append_commit(session, timeline, kind="chat_turn", message_id=reply.id, sealed=True)
        tick_commit = _ts.append_commit(session, timeline, kind="world_tick", sealed=True)
        _ts.append_commit(session, timeline, kind="chat_turn", sealed=True)
        session.commit()
        session.refresh(timeline)
        timeline.head_commit_id = tick_commit.id
        session.add(timeline)
        session.commit()
        orig_id = chat.id
        orig_timeline_id = timeline.id
        seeded_messages = session.exec(_select(Message).where(Message.chat_id == orig_id)).all()
        assert seeded_messages, "seed chat must carry messages for the prefix assertion"

        result = await svc.run_world_tick(
            session,
            world_id=world.id,
            time_advance_label="+1 Day",
            active_chat_id=chat.id,
        )

        assert result["forked_chat_id"] is not None
        assert result["forked_chat_id"] != orig_id
        session.expire_all()
        forked = session.get(Chat, result["forked_chat_id"])
        fork_msgs = session.exec(_select(Message).where(Message.chat_id == forked.id)).all()
        # Full prefix copied (same count as the original's seeded messages),
        # not the empty/genesis fork the old anchor resolution produced.
        assert len(fork_msgs) == len(seeded_messages)
        fork_timeline = _ts.timeline_for_chat(session, forked)
        assert fork_timeline is not None
        assert fork_timeline.forked_from_timeline_id == orig_timeline_id
        assert fork_timeline.forked_from_commit_id == tick_commit.id

    @pytest.mark.asyncio
    async def test_tick_survives_append_collision_and_persists_clock(self, session, monkeypatch):
        """A seq collision on the tick's commit append must not 500 the tick
        NOR roll back the tick's snapshot/clock writes.

        `append_commit` computes head.seq + 1 under a unique constraint; a
        concurrent writer can claim that seq first. The append runs in a
        savepoint so only the commit is lost — this pins that the chat's
        advanced clock still reaches the DB (the expiry semantics matter:
        a plain rollback would discard it too).
        """
        from services import timeline_service as _ts
        from services import world_onboarding_service as svc

        async def _no_llm(*_args, **_kwargs):
            return None, "heuristic"

        monkeypatch.setattr(svc, "_run_llm_json", _no_llm)
        world, _character, chat = _seed_chat(session)
        chat.state_snapshot = {"world_clock": {"day": 3, "time_of_day": "Night"}}
        session.add(chat)
        session.commit()

        real_append = _ts.append_commit

        def _colliding_append(_session, _timeline, **kwargs):
            # Simulate the unique-constraint collision at flush time, after
            # partial work, so the savepoint rollback has something to undo.
            _session.add(TimelineCommit(timeline_id=_timeline.id, seq=999999, kind="chat_turn"))
            _session.flush()
            raise RuntimeError("duplicate key value violates unique constraint")

        monkeypatch.setattr(_ts, "append_commit", _colliding_append)

        result = await svc.run_world_tick(
            session,
            world_id=world.id,
            time_advance_label="+1 Day",
            active_chat_id=chat.id,
        )

        assert result["timeline_commit_id"] is None
        session.expire_all()
        refreshed = session.get(Chat, chat.id)
        assert refreshed.state_snapshot["world_clock"]["day"] == 4
        assert refreshed.state_snapshot["world_clock"]["time_of_day"] == "Night"
        # The colliding row never landed either.
        from sqlmodel import select as _select

        bogus = session.exec(_select(TimelineCommit).where(TimelineCommit.seq == 999999)).all()
        assert bogus == []
        session.expire_all()
        # And the real append path still works afterwards.
        monkeypatch.setattr(_ts, "append_commit", real_append)
        follow_up = await svc.run_world_tick(
            session,
            world_id=world.id,
            time_advance_label="+1 Day",
            active_chat_id=chat.id,
        )
        assert follow_up["timeline_commit_id"] is not None

    @pytest.mark.asyncio
    async def test_tick_keeps_entity_station_and_excludes_places(self, session, monkeypatch):
        """Presence-aware tick: an `entity` actor keeps a station (never a
        commuting location), and a `place` card is excluded from the cast."""
        from services import world_onboarding_service as svc

        async def _no_llm(*_args, **_kwargs):
            return None, "heuristic"

        monkeypatch.setattr(svc, "_run_llm_json", _no_llm)
        world, character, chat = _seed_chat(session)
        character.presence_kind = "entity"
        session.add(character)
        place = Character(name="Mistvale", world_id=world.id, presence_kind="place")
        session.add(place)
        session.commit()

        result = await svc.run_world_tick(
            session,
            world_id=world.id,
            time_advance_label="+1 Phase",
            active_chat_id=chat.id,
        )

        session.expire_all()
        refreshed = session.get(Chat, chat.id)
        whereabouts = refreshed.state_snapshot.get("npc_whereabouts", {})
        # Aria (entity) keeps a station; Mistvale (place) never appears.
        assert "station" in whereabouts.get(character.name, {})
        assert "location" not in whereabouts.get(character.name, {})
        assert place.name not in whereabouts
        assert result["events"]
