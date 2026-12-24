from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlmodel import Session

from core.entities import (
    Character,
    Chat,
    Lorebook,
    LorebookEntry,
    Location,
    Message,
    MessageKind,
    MessageRole,
    Story,
    World,
)
from core.exceptions import ValidationError
from services import timeline_service
from services.context_builder import (
    build_chat_context_with_sections,
    build_context,
    build_system_prompt_sections,
    chat_context_kwargs,
    story_context_kwargs,
)
from services.world_architect.additions import catalog_at

_SECRET = "ORCHID-17"


def _seed(session: Session, *, scene_character_ids=None):
    world = World(name="Audience World", description="A quiet place for a shared story.")
    session.add(world)
    session.flush()
    location = Location(name="Station Cafe", world_id=world.id, description="A bright cafe beside the station.")
    session.add(location)
    session.flush()

    primary = Character(
        name="Mira",
        world_id=world.id,
        description="A traveler with silver hair and a blue coat.",
        personality="Patient and observant.",
        scenario="PRIMARY-ORIGINAL-SCENARIO",
        first_mes="PRIMARY-ORIGINAL-GREETING",
        system_prompt="PRIMARY-PRIVATE-CARD",
        checkpoint="test-checkpoint.safetensors",
    )
    informed = Character(
        name="Ouchi",
        world_id=world.id,
        description="A regular with a red scarf.",
        personality="INFORMANT-PRIVATE-PERSONALITY",
        scenario="OTHER-ORIGINAL-SCENARIO",
        first_mes="OTHER-ORIGINAL-GREETING",
        alternate_greetings=["OTHER-ALTERNATE-GREETING"],
        system_prompt="INFORMANT-PRIVATE-CARD",
        checkpoint="test-checkpoint.safetensors",
    )
    session.add_all([primary, informed])
    session.flush()

    scene_ids = list(scene_character_ids) if scene_character_ids is not None else [primary.id, informed.id]
    snapshot = {
        "world_revision": 0,
        "world_clock": {
            "day": 1,
            "tick": 30,
            "time_of_day": "Dawn",
            "location_id": location.id,
            "location": location.name,
        },
        "scene_character_ids": scene_ids,
        "opening_context": "ACCEPTED-OPENING-FRAMING",
        "consequence_threads": [
            {
                "id": "orchid-knowledge",
                "scope": "local",
                "status": "active",
                "summary": f"Ouchi alone knows {_SECRET}.",
                "audience": [f"character:{informed.id}"],
            }
        ],
    }
    chat = Chat(
        name="Cafe life",
        world_id=world.id,
        character_id=primary.id,
        additional_character_ids=[informed.id],
        persona_name="Rin",
        location_id=location.id,
        story_location=location.name,
        story_time="Dawn",
        state_snapshot=snapshot,
    )
    session.add(chat)
    session.flush()
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        name="Cafe life",
        start_day=1,
        start_tick=30,
        start_location_id=location.id,
        initial_snapshot=snapshot,
    )
    session.commit()
    session.refresh(chat)
    return world, location, primary, informed, chat, timeline


def _append_message(
    session, chat, timeline, location, *, role, content, character_id=None, audience=None, metadata=None
):
    now = datetime(2026, 12, 22, tzinfo=timezone.utc) + timedelta(
        seconds=timeline_service.head_commit(session, timeline).seq
    )
    message = Message(
        chat_id=chat.id,
        role=role,
        kind=MessageKind.CHAR if role == MessageRole.CHAR else MessageKind.USER,
        content=content,
        character_id=character_id,
        message_metadata={"audience": audience or ["persona"], **(metadata or {})},
        created_at=now,
        updated_at=now,
    )
    session.add(message)
    session.flush()
    timeline_service.append_commit(
        session,
        timeline,
        kind="chat_turn",
        message_id=message.id,
        snapshot_after=chat.state_snapshot,
        clock_day=1,
        clock_phase="Dawn",
        clock_tick=30,
        clock_location_id=location.id,
        clock_location_label=location.name,
        summary=content[:80],
        sealed=True,
    )
    session.commit()
    return message


def _prompt_text(session, **kwargs) -> str:
    sections = build_system_prompt_sections(session, **kwargs)
    return "\n\n".join(section.get("content", "") for section in sections)


def test_primary_actor_gets_only_own_card_and_known_facts(session):
    world, location, primary, informed, chat, _timeline = _seed(session)

    kwargs = chat_context_kwargs(chat, characters=[primary, informed], session=session)
    assert kwargs["active_character_id"] == primary.id
    assert kwargs["viewer"] == f"character:{primary.id}"
    assert [row.id for row in kwargs["characters"]] == [primary.id]

    prompt = _prompt_text(session, **kwargs)
    assert "PRIMARY-PRIVATE-CARD" in prompt
    assert "A regular with a red scarf" in prompt
    assert "INFORMANT-PRIVATE-CARD" not in prompt
    assert "INFORMANT-PRIVATE-PERSONALITY" not in prompt
    assert "OTHER-ORIGINAL-SCENARIO" not in prompt
    assert "OTHER-ORIGINAL-GREETING" not in prompt
    assert "OTHER-ALTERNATE-GREETING" not in prompt
    assert "PRIMARY-ORIGINAL-SCENARIO" not in prompt
    assert "ACCEPTED-OPENING-FRAMING" in prompt
    assert _SECRET not in prompt

    narrator_kwargs = chat_context_kwargs(
        chat,
        characters=[primary, informed],
        session=session,
        active_character_id=None,
    )
    assert narrator_kwargs["viewer"] == "persona"
    assert "active_character_id" not in narrator_kwargs
    narrator_prompt = _prompt_text(session, **narrator_kwargs)
    assert "A traveler with silver hair" in narrator_prompt
    assert "PRIMARY-PRIVATE-CARD" not in narrator_prompt
    assert "INFORMANT-PRIVATE-CARD" not in narrator_prompt
    assert _SECRET not in narrator_prompt


def test_unbound_legacy_chat_can_select_a_rostered_secondary_actor(session):
    world, _location, primary, informed, _chat, _timeline = _seed(session)
    chat = Chat(
        name="Legacy group chat",
        world_id=world.id,
        character_id=primary.id,
        additional_character_ids=[informed.id],
        state_snapshot={"world_clock": {"day": 1, "tick": 30, "time_of_day": "Dawn"}},
    )
    session.add(chat)
    session.commit()
    session.refresh(chat)

    kwargs = chat_context_kwargs(
        chat,
        characters=[primary, informed],
        session=session,
        active_character_id=informed.id,
    )
    assert kwargs["viewer"] == f"character:{informed.id}"
    assert kwargs["active_character_id"] == informed.id
    assert [row.id for row in kwargs["characters"]] == [informed.id]

    prompt = _prompt_text(session, **kwargs)
    assert "INFORMANT-PRIVATE-CARD" in prompt
    assert "PRIMARY-PRIVATE-CARD" not in prompt
    assert "A traveler with silver hair and a blue coat" in prompt


def test_story_context_links_a_unique_location_label_in_a_lived_moment(session):
    world, location, primary, _informed, _chat, _chat_timeline = _seed(session)
    snapshot = {
        "world_revision": 0,
        "world_clock": {
            "day": 1,
            "tick": 30,
            "time_of_day": "Dawn",
            "location": location.name,
        },
        "scene_character_ids": [primary.id],
    }
    story = Story(
        title="Labelled scene",
        world_id=world.id,
        character_ids=[primary.id],
        location_ids=[location.id],
        state_snapshot=snapshot,
    )
    session.add(story)
    session.flush()
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="story",
        story_id=story.id,
        name=story.title,
        start_day=1,
        start_tick=30,
        start_location_label=location.name,
        initial_snapshot=snapshot,
    )
    session.commit()
    session.refresh(story)

    kwargs = story_context_kwargs(story, characters=[primary], session=session)
    assert kwargs["location_id"] == location.id
    assert kwargs["story_location"] == location.name
    assert kwargs["active_timeline_id"] == timeline.id


def test_default_without_present_primary_uses_narrator_not_roster_guess(session):
    _world, _location, primary, informed, chat, _timeline = _seed(session, scene_character_ids=[])
    # The reviewed scene is corrected to contain only Ouchi; Mira remains the Chat's
    # primary roster row but is not a confirmed speaker in this moment.
    chat.state_snapshot = {**chat.state_snapshot, "scene_character_ids": [informed.id]}
    session.add(chat)
    session.commit()
    timeline = timeline_service.timeline_for_chat(session, chat)
    head = timeline_service.head_commit(session, timeline)
    head.snapshot_after = chat.state_snapshot
    session.add(head)
    session.commit()

    kwargs = chat_context_kwargs(chat, characters=[primary, informed], session=session)
    assert kwargs["viewer"] == "persona"
    assert "active_character_id" not in kwargs
    assert kwargs["characters"] == []
    prompt = _prompt_text(session, **kwargs)
    assert "A regular with a red scarf" in prompt
    assert "INFORMANT-PRIVATE-CARD" not in prompt
    assert _SECRET not in prompt


def test_explicit_absent_actor_is_rejected_without_revealing_the_fact(session):
    _world, _location, primary, informed, chat, _timeline = _seed(session, scene_character_ids=[])
    try:
        chat_context_kwargs(
            chat,
            characters=[primary, informed],
            session=session,
            active_character_id=informed.id,
        )
    except ValidationError as exc:
        assert exc.field == "active_character_id"
        assert _SECRET not in str(exc)
    else:
        raise AssertionError("an absent actor must not receive a prompt")


def test_informed_actor_receives_only_their_cutaway_history(session):
    _world, location, primary, informed, chat, timeline = _seed(session)
    _append_message(
        session,
        chat,
        timeline,
        location,
        role=MessageRole.CHAR,
        content=f"Ouchi quietly says {_SECRET}.",
        character_id=informed.id,
        audience=[f"character:{informed.id}"],
        metadata={"is_cutaway": True, "visibility": "offscreen_cutaway"},
    )

    result = build_context(
        session,
        "chat",
        chat,
        [],
        characters=[primary, informed],
        active_character_id=informed.id,
    )
    prompt_text = "\n".join([result[0], *(message.get("content", "") for message in result[1])])
    assert "INFORMANT-PRIVATE-CARD" in prompt_text
    assert _SECRET in prompt_text
    assert "OTHER-ORIGINAL-SCENARIO" not in prompt_text


def test_suggestion_rag_query_excludes_cutaway_secret_before_retrieval(session, monkeypatch):
    world, location, primary, informed, chat, timeline = _seed(session)
    book = Lorebook(name="Public notes", world_id=world.id)
    session.add(book)
    session.flush()
    session.add(LorebookEntry(lorebook_id=book.id, keys=[], content="The cafe serves tea."))
    session.commit()

    hidden = Message(
        chat_id=chat.id,
        role=MessageRole.CHAR,
        kind=MessageKind.CHAR,
        content=f"The card contains {_SECRET}.",
        character_id=informed.id,
        message_metadata={
            "is_cutaway": True,
            "visibility": "offscreen_cutaway",
            "audience": [f"character:{informed.id}"],
        },
    )
    visible = Message(
        chat_id=chat.id,
        role=MessageRole.USER,
        kind=MessageKind.USER,
        content="What should I say?",
        message_metadata={"audience": ["persona", f"character:{primary.id}"]},
    )
    seen = {}

    def fake_search(_session, _book_ids, query, **kwargs):
        seen["query"] = query
        seen["kwargs"] = kwargs
        return []

    monkeypatch.setattr("services.rag_pipeline.search_lorebook_entries", fake_search)
    catalog = catalog_at(session, world.id, 0)
    _system, history, _sections = build_chat_context_with_sections(
        session,
        [hidden, visible],
        characters=[primary, informed],
        lorebook_ids=[book.id],
        world_id=world.id,
        active_timeline_id=timeline.id,
        state_snapshot=chat.state_snapshot,
        viewer="persona",
        catalog=catalog,
        persona_name="Rin",
        story_location=location.name,
        story_time="Dawn",
    )
    assert _SECRET not in seen["query"]
    assert seen["kwargs"]["viewer"] == "persona"
    assert seen["kwargs"]["catalog"] is catalog
    assert _SECRET not in str(history)


def test_timeline_episode_candidates_are_rechecked_for_viewer(session, monkeypatch):
    from services import rag_spaces_service

    world, _location, primary, informed, chat, timeline = _seed(session)
    private_message = Message(
        chat_id=chat.id,
        role=MessageRole.CHAR,
        kind=MessageKind.CHAR,
        content=f"Only Ouchi sees {_SECRET}.",
        character_id=informed.id,
        message_metadata={
            "is_cutaway": True,
            "visibility": "offscreen_cutaway",
            "audience": [f"character:{informed.id}"],
        },
    )
    episodes = [
        SimpleNamespace(
            id="player",
            audience=["persona", f"character:{primary.id}"],
            turn_start=1,
            turn_end=2,
            summary="The cafe is open.",
        ),
        SimpleNamespace(
            id="other-actor",
            audience=[f"character:{informed.id}"],
            turn_start=2,
            turn_end=3,
            summary=f"{_SECRET} is hidden.",
        ),
        SimpleNamespace(id="legacy", audience=None, turn_start=3, turn_end=4, summary=f"Legacy {_SECRET} summary."),
    ]
    seen = {}

    def fake_episodes(*_args, **kwargs):
        seen.update(kwargs)
        return episodes

    monkeypatch.setattr(rag_spaces_service, "hybrid_rerank_episodes", fake_episodes)
    result = build_context(session, "chat", chat, [private_message], characters=[primary, informed])
    prompt = "\n".join([result[0], *(message.get("content", "") for message in result[1])])
    assert "The cafe is open." in prompt
    assert _SECRET not in prompt
    assert seen["viewer"] == f"character:{primary.id}"
    assert seen["catalog"]["world_id"] == world.id


def test_cutaway_uses_only_shared_participant_knowledge(session):
    world, location, primary, informed, chat, timeline = _seed(session)
    secret = Message(
        chat_id=chat.id,
        role=MessageRole.CHAR,
        kind=MessageKind.CHAR,
        content=f"Ouchi privately mentions {_SECRET}.",
        character_id=informed.id,
        message_metadata={
            "is_cutaway": True,
            "visibility": "offscreen_cutaway",
            "audience": [f"character:{informed.id}"],
        },
    )
    shared = Message(
        chat_id=chat.id,
        role=MessageRole.CHAR,
        kind=MessageKind.CHAR,
        content="Mira and Ouchi agree to meet at the station at dusk.",
        character_id=primary.id,
        message_metadata={"audience": [f"character:{primary.id}", f"character:{informed.id}"]},
    )
    catalog = catalog_at(session, world.id, 0)
    _system, history, sections = build_chat_context_with_sections(
        session,
        [secret, shared],
        characters=[],
        world_id=world.id,
        active_timeline_id=timeline.id,
        state_snapshot=chat.state_snapshot,
        viewer="persona",
        catalog=catalog,
        cutaway_character_ids=[primary.id, informed.id],
        cutaway_location_id=location.id,
        public_cast=[
            {"id": primary.id, "name": primary.name, "description": primary.description},
            {"id": informed.id, "name": informed.name, "description": informed.description},
        ],
    )
    history_text = "\n".join(message.get("content", "") for message in history)
    assert "Mira and Ouchi agree" in history_text
    assert _SECRET not in history_text
    cutaway = next(section for section in sections if section["key"] == "cutaway_scope")
    assert "Mira, Ouchi" in cutaway["content"]
    assert _SECRET not in cutaway["content"]


def test_illustration_prompt_uses_visible_scene_history(session, monkeypatch):
    import services.agent_variants as agent_variants
    import services.illustrator_service as illustrator_service
    from services.job_queue import queue_manager

    world, location, primary, informed, chat, timeline = _seed(session)
    _append_message(
        session,
        chat,
        timeline,
        location,
        role=MessageRole.USER,
        content="Rin watches the rain hit the cafe window.",
        audience=["persona", f"character:{primary.id}", f"character:{informed.id}"],
    )
    _append_message(
        session,
        chat,
        timeline,
        location,
        role=MessageRole.CHAR,
        content=f"Ouchi pockets {_SECRET} off-screen.",
        character_id=informed.id,
        audience=[f"character:{informed.id}"],
        metadata={"is_cutaway": True, "visibility": "offscreen_cutaway"},
    )

    class CapturingJobService:
        created = None

        async def create_job(self, **kwargs):
            self.created = kwargs
            return SimpleNamespace(id="illustrator-job")

    async def no_enqueue(*_args, **_kwargs):
        return None

    captured = {}

    def fake_workflow(**kwargs):
        captured.update(kwargs)
        return {"messages": kwargs["messages"]}, {"source": kwargs["source"]}

    monkeypatch.setattr(agent_variants, "resolve_agent", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(queue_manager, "enqueue", no_enqueue)
    monkeypatch.setattr("services.llm_workflow.build_llm_workflow", fake_workflow)
    job_id = asyncio.run(
        illustrator_service.enqueue_scene_illustration_job(
            session,
            job_service=CapturingJobService(),
            chat_id=chat.id,
            character_id=primary.id,
        )
    )
    assert job_id == "illustrator-job"
    image_context = captured["messages"][1]["content"]
    assert "Rin watches the rain" in image_context
    assert _SECRET not in image_context


def test_shared_story_uses_active_persona_history_but_keeps_director_book_view(session):
    _world, location, primary, informed, chat, timeline = _seed(session)
    _append_message(
        session,
        chat,
        timeline,
        location,
        role=MessageRole.USER,
        content="I wait by the cafe window.",
        audience=["persona", f"character:{primary.id}", f"character:{informed.id}"],
    )
    _append_message(
        session,
        chat,
        timeline,
        location,
        role=MessageRole.CHAR,
        content=f"Ouchi quietly repeats {_SECRET}.",
        character_id=informed.id,
        audience=[f"character:{informed.id}"],
        metadata={"is_cutaway": True, "visibility": "offscreen_cutaway"},
    )
    story = Story(
        title="Shared Book View",
        world_id=chat.world_id,
        timeline_id=timeline.id,
        character_ids=[primary.id, informed.id],
        state_snapshot={},
    )
    session.add(story)
    session.commit()

    player_result = build_context(
        session,
        "story",
        story,
        [{"role": "assistant", "content": f"DISCARDED-FUTURE-{_SECRET}"}],
    )
    player_text = "\n".join([player_result[0], *(message.get("content", "") for message in player_result[1])])
    assert "I wait by the cafe window" in player_text
    assert _SECRET not in player_text
    assert "DISCARDED-FUTURE" not in player_text

    author_result = build_context(session, "story", story, [], viewer="director")
    author_text = "\n".join([author_result[0], *(message.get("content", "") for message in author_result[1])])
    assert _SECRET in author_text
