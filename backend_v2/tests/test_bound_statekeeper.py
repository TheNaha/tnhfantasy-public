from __future__ import annotations

import copy
import json

from sqlmodel import select

from core.entities import (
    Character,
    CharacterMemory,
    Chat,
    Location,
    LorebookEntry,
    Message,
    MessageKind,
    MessageRole,
    Story,
    StoryBeat,
    StoryChapter,
    World,
)
from services import timeline_service
from services.play_guard import play_origin
from services.updater_service import apply_story_updater_result, apply_updater_result


def _world(session):
    world = World(name="Bound Statekeeper", calendar={"tick_phases": ["Night"]})
    session.add(world)
    session.flush()
    home = Location(name="Foundry", world_id=world.id)
    elsewhere = Location(name="Riverside", world_id=world.id)
    speaker = Character(name="Mira", world_id=world.id, presence_kind="person")
    attendee = Character(
        name="Tamsin",
        world_id=world.id,
        presence_kind="person",
        default_location=elsewhere.name,
    )
    session.add_all([home, elsewhere, speaker, attendee])
    session.commit()
    return world, home, elsewhere, speaker, attendee


def _chat_run(session, world, home, speaker, *, snapshot=None):
    state = snapshot or {
        "world_clock": {
            "day": 1,
            "tick": 105,
            "time_of_day": timeline_service.phase_at_tick(timeline_service.resolve_calendar(world), 105),
            "location_id": home.id,
            "location": home.name,
        },
        "scene_character_ids": [speaker.id],
        "objects": [],
        "inventory": [],
        "weather": "Clear",
        "character_mood": "Calm",
        "scene_summary": "The foreground scene continues.",
    }
    chat = Chat(
        name="Bound scene",
        world_id=world.id,
        character_id=speaker.id,
        story_location=home.name,
        location_id=home.id,
        story_time=state["world_clock"]["time_of_day"],
        state_snapshot=copy.deepcopy(state),
    )
    session.add(chat)
    session.commit()
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        name=chat.name,
        start_day=1,
        start_tick=state["world_clock"]["tick"],
        start_location_id=home.id,
        start_location_label=home.name,
        initial_snapshot=state,
    )
    session.commit()
    return chat, timeline, state


def _append_chat_output(session, chat, timeline, snapshot, *, kind="chat_turn", metadata=None, sealed=False):
    message = Message(
        chat_id=chat.id,
        role=MessageRole.CHAR,
        kind=MessageKind.PROSE if kind in ("prose_beat", "cutaway_beat") else MessageKind.CHAR,
        character_id=chat.character_id,
        content="The scene unfolds.",
        message_metadata=metadata or {},
    )
    session.add(message)
    session.flush()
    clock = snapshot["world_clock"]
    commit = timeline_service.append_commit(
        session,
        timeline,
        kind=kind,
        message_id=message.id,
        snapshot_after=copy.deepcopy(snapshot),
        clock_day=clock["day"],
        clock_tick=clock["tick"],
        clock_phase=clock["time_of_day"],
        clock_location_id=clock.get("location_id"),
        clock_location_label=clock.get("location"),
        summary="A scene unfolds.",
        sealed=sealed,
    )
    session.commit()
    return message, commit


def test_bound_chat_statekeeper_reduces_effects_and_only_advances_unspent_ticks(session):
    world, home, _, speaker, _ = _world(session)
    state = {
        "world_clock": {
            "day": 1,
            "tick": 105,
            "time_of_day": timeline_service.phase_at_tick(timeline_service.resolve_calendar(world), 105),
            "location_id": home.id,
            "location": home.name,
        },
        "scene_character_ids": [speaker.id],
        "objects": [
            {
                "id": "brass-coin",
                "name": "Brass coin",
                "holder": f"location:{home.id}",
                "portable": True,
                "condition": "intact",
            }
        ],
        "inventory": [],
    }
    chat, timeline, state = _chat_run(session, world, home, speaker, snapshot=state)
    _, source = _append_chat_output(session, chat, timeline, state)
    origin = play_origin(timeline, chat.active_branch_id)

    result = apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=speaker.id,
        raw_text=json.dumps(
            {
                "object_operations": [{"action": "take", "actor_id": "persona", "object_id": "brass-coin"}],
                "clock_minutes_delta": 20,
                "scene_summary": "Mira pockets the brass coin.",
            }
        ),
        triggered_gates=["gate_inventory_or_items", "gate_world_clock"],
        commit_id=source.id,
        play_origin=origin,
        elapsed_ticks=5,
    )

    session.refresh(chat)
    session.refresh(source)
    session.refresh(timeline)
    assert result["applied"] is True
    assert chat.state_snapshot["objects"][0]["holder"] == "persona"
    assert chat.state_snapshot["inventory"] == ["Brass coin"]
    assert chat.state_snapshot["world_clock"]["tick"] == 120
    assert source.sealed_at is not None
    assert any(event["kind"] == "action" for event in source.world_events)
    assert result["play_origin"]["head_commit_id"] == source.id
    assert result["play_origin"]["play_version"] == origin["play_version"] + 1
    assert timeline.play_version == origin["play_version"] + 1


def test_bound_same_head_old_version_is_superseded(session):
    world, home, _, speaker, _ = _world(session)
    chat, timeline, state = _chat_run(session, world, home, speaker)
    message, source = _append_chat_output(session, chat, timeline, state)
    origin = play_origin(timeline, chat.active_branch_id)
    source_before = copy.deepcopy(source.snapshot_after)

    # Rewind-and-return can keep the same head ID; the version token still changes.
    timeline.play_version += 1
    session.add(timeline)
    session.commit()
    before = copy.deepcopy(chat.state_snapshot)

    result = apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=speaker.id,
        raw_text='{"character_mood":"Shaken"}',
        triggered_gates=["gate_character_mood"],
        commit_id=source.id,
        play_origin=origin,
        elapsed_ticks=5,
    )

    session.refresh(chat)
    session.refresh(source)
    assert result == {"applied": False, "world_disposition": "superseded"}
    assert chat.state_snapshot == before
    assert source.snapshot_after == source_before
    assert source.sealed_at is not None
    assert message.message_metadata == {}


def test_cutaway_statekeeper_stays_scoped_and_does_not_recharge_time(session):
    world, home, elsewhere, speaker, attendee = _world(session)
    state = {
        "world_clock": {
            "day": 1,
            "tick": 165,
            "time_of_day": timeline_service.phase_at_tick(timeline_service.resolve_calendar(world), 165),
            "location_id": home.id,
            "location": home.name,
        },
        "scene_character_ids": [speaker.id],
        "objects": [],
        "inventory": ["Map"],
        "weather": "Clear",
        "character_mood": "Calm",
        "scene_summary": "The player waits in the foundry.",
    }
    chat, timeline, state = _chat_run(session, world, home, speaker, snapshot=state)
    message, source = _append_chat_output(
        session,
        chat,
        timeline,
        state,
        kind="cutaway_beat",
        metadata={
            "is_cutaway": True,
            "visibility": "offscreen_cutaway",
            "cutaway_character_ids": [attendee.id],
            "cutaway_location_id": elsewhere.id,
            "audience": [f"character:{attendee.id}"],
        },
    )
    origin = play_origin(timeline, chat.active_branch_id)

    result = apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=speaker.id,
        raw_text=json.dumps(
            {
                "weather": "Rain drums on the riverside windows.",
                "npc_whereabouts": {
                    attendee.id: {
                        "location_id": elsewhere.id,
                        "location": elsewhere.name,
                        "activity": "Waiting out the storm",
                    }
                },
                "consequence_threads": [
                    {
                        "id": "sealed-letter",
                        "summary": "Tamsin hides the sealed letter from the watch.",
                        "scope": "local",
                        "witnesses": ["persona"],
                        "known_by": ["persona"],
                    }
                ],
                "clock_minutes_delta": 60,
                "character_mood": "Terrified",
                "inventory_add": ["Unseen diamond"],
                "scene_summary": "The player finds the diamond.",
                "new_memories": ["Tamsin hid the letter."],
                "new_lore": [{"keys": ["sealed letter"], "content": "The letter is forged."}],
            }
        ),
        triggered_gates=[
            "gate_weather_environment",
            "gate_current_activity",
            "gate_quests_or_goals",
            "gate_character_mood",
            "gate_inventory_or_items",
            "gate_durable_memory",
            "gate_lore_discovery",
        ],
        commit_id=source.id,
        play_origin=origin,
        elapsed_ticks=60,
        cutaway_mode=True,
    )

    session.refresh(chat)
    session.refresh(source)
    clock = chat.state_snapshot["world_clock"]
    assert result["applied"] is True
    assert clock["tick"] == 165
    assert clock["location_id"] == home.id
    assert chat.state_snapshot["weather"] == "Clear"
    assert chat.state_snapshot["character_mood"] == "Calm"
    assert chat.state_snapshot["scene_summary"] == "The player waits in the foundry."
    assert chat.state_snapshot["inventory"] == ["Map"]
    assert chat.state_snapshot["location_states"][elsewhere.name]["summary"].startswith("Weather:")
    thread = chat.state_snapshot["consequence_threads"][0]
    assert thread["audience"] == [f"character:{attendee.id}"]
    assert "persona" not in thread["audience"]
    assert source.summary == "A private Meanwhile scene occurred."
    assert source.world_events
    assert all(event["audience"] == [f"character:{attendee.id}"] for event in source.world_events)
    assert result["events"] == []
    assert not session.exec(select(CharacterMemory)).all()
    assert not session.exec(select(LorebookEntry)).all()
    assert message.message_metadata["is_cutaway"] is True
    assert chat.state_snapshot["last_updater_result"]["deltas"] == {}


def test_contradicted_bound_action_marks_source_for_review_without_lore_or_memory(session):
    world, home, elsewhere, speaker, recipient = _world(session)
    state = {
        "world_clock": {
            "day": 1,
            "tick": 120,
            "time_of_day": timeline_service.phase_at_tick(timeline_service.resolve_calendar(world), 120),
            "location_id": home.id,
            "location": home.name,
        },
        "scene_character_ids": [speaker.id],
        "objects": [
            {"id": "kept-key", "name": "Kept key", "holder": "persona", "portable": True, "condition": "intact"}
        ],
        "inventory": ["Kept key"],
    }
    chat, timeline, state = _chat_run(session, world, home, speaker, snapshot=state)
    message, source = _append_chat_output(session, chat, timeline, state)
    origin = play_origin(timeline, chat.active_branch_id)
    before = copy.deepcopy(chat.state_snapshot)

    result = apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=speaker.id,
        raw_text=json.dumps(
            {
                "object_operations": [
                    {
                        "action": "give",
                        "actor_id": "persona",
                        "object_id": "kept-key",
                        "target_id": recipient.id,
                    }
                ],
                "new_memories": ["Mira handed away the kept key."],
                "new_lore": [{"keys": ["kept key"], "content": "The recipient now owns the key."}],
                "scene_summary": "Mira hands the key to Tamsin.",
            }
        ),
        triggered_gates=["gate_inventory_or_items", "gate_durable_memory", "gate_lore_discovery"],
        commit_id=source.id,
        play_origin=origin,
        elapsed_ticks=5,
    )

    session.refresh(chat)
    session.refresh(message)
    session.refresh(timeline)
    assert result == {"applied": False, "reason": "needs_review", "world_disposition": "needs_review"}
    assert message.message_metadata["needs_review"] is True
    assert chat.state_snapshot == before
    assert timeline.play_version == origin["play_version"]
    assert not session.exec(select(CharacterMemory)).all()
    assert not session.exec(select(LorebookEntry)).all()


def test_bound_story_updater_appends_after_sealed_beat(session):
    world, home, _, _, _ = _world(session)
    state = {
        "world_clock": {
            "day": 1,
            "tick": 200,
            "time_of_day": timeline_service.phase_at_tick(timeline_service.resolve_calendar(world), 200),
            "location_id": home.id,
            "location": home.name,
        },
        "inventory": [],
    }
    story = Story(title="Bound chapter", world_id=world.id, state_snapshot=copy.deepcopy(state), location_ids=[home.id])
    session.add(story)
    session.commit()
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="story",
        story_id=story.id,
        name=story.title,
        start_day=1,
        start_tick=200,
        start_location_id=home.id,
        start_location_label=home.name,
        initial_snapshot=state,
    )
    chapter = StoryChapter(story_id=story.id, chapter_number=1, title="Chapter", content="")
    session.add(chapter)
    session.flush()
    beat = StoryBeat(chapter_id=chapter.id, position=0, role="narrator", content="Fog closes over the foundry.")
    session.add(beat)
    session.flush()
    wrapper = {
        "memory": "Remember the foundry.",
        "chapter_id": chapter.id,
        "beat_id": beat.id,
        "state_snapshot": copy.deepcopy(state),
    }
    source = timeline_service.append_commit(
        session,
        timeline,
        kind="story_beat",
        beat_id=beat.id,
        snapshot_after=wrapper,
        clock_day=1,
        clock_tick=200,
        clock_phase=state["world_clock"]["time_of_day"],
        clock_location_id=home.id,
        clock_location_label=home.name,
        summary="Fog closes over the foundry.",
        sealed=True,
    )
    session.commit()
    original_snapshot = copy.deepcopy(source.snapshot_after)
    origin = play_origin(timeline)

    result = apply_story_updater_result(
        session,
        story_id=story.id,
        raw_text='{"weather":"Low fog","scene_summary":"Fog closes over the foundry."}',
        triggered_gates=["gate_weather_environment"],
        commit_id=source.id,
        play_origin=origin,
        elapsed_ticks=15,
    )

    session.refresh(story)
    session.refresh(source)
    session.refresh(timeline)
    commits = timeline_service.commits_of(session, timeline)
    updater_commit = commits[-1]
    assert result["applied"] is True
    assert story.state_snapshot["weather"] == "Low fog"
    assert source.snapshot_after == original_snapshot
    assert source.sealed_at is not None
    assert updater_commit.kind == "state_updater"
    assert updater_commit.parent_commit_ids == [source.id]
    assert updater_commit.snapshot_after["state_snapshot"]["weather"] == "Low fog"
    assert timeline.play_version == origin["play_version"] + 1
    assert result["play_origin"]["head_commit_id"] == updater_commit.id
