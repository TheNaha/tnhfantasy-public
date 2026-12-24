from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlmodel import select

from core.entities import (
    Character,
    CharacterMemory,
    Chat,
    Lorebook,
    LorebookEntry,
    Message,
    MessageRole,
    TimelineEpisode,
    World,
)
from services import rag_spaces_service, timeline_service
from services.episodic_memory_service import compress_chat_episodes_if_needed
from services.play_guard import capture_origin
from services.memory_extraction import create_memories_from_extraction, parse_extraction_result
from services.rag_pipeline import search_lorebook_entries, search_memories


def _seed(session):
    world = World(name="Audience Test World", description="A quiet neighborhood.")
    session.add(world)
    session.flush()
    character = Character(name="Mira", world_id=world.id)
    session.add(character)
    session.flush()
    chat = Chat(name="Mira Run", world_id=world.id, character_id=character.id)
    session.add(chat)
    session.flush()
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        name="Audience Test",
    )
    chat.timeline_id = timeline.id
    session.add(chat)
    session.commit()
    return world, character, chat, timeline


def _append_messages(session, chat, character, specs):
    now = datetime.now(timezone.utc)
    messages = []
    for index, (role, text, metadata) in enumerate(specs):
        message = Message(
            chat_id=chat.id,
            role=role,
            content=text,
            character_id=character.id if role == MessageRole.CHAR else None,
            message_metadata=metadata,
            created_at=now - timedelta(seconds=30 - index),
            updated_at=now - timedelta(seconds=30 - index),
        )
        session.add(message)
        messages.append(message)
    session.flush()
    head = timeline_service.append_commit(
        session,
        timeline_service.timeline_for_chat(session, chat),
        kind="chat_turn",
        message_id=messages[-1].id,
        summary="Latest test turn",
    )
    session.commit()
    return messages, head


class _IdentityReranker:
    def rerank(self, query, items, *, text_fn, limit):
        return [(item, 1.0) for item in items[:limit]]


def _fake_vector_search(candidate_sets):
    def search(_session, *, candidate_ids, **_kwargs):
        ids = set(candidate_ids or ())
        candidate_sets.append(ids)
        return [(entity_id, 1.0) for entity_id in sorted(ids)]

    return search


def _catalog(world, character, lorebook=None, entries=()):
    result = {
        "world_id": world.id,
        "revision": 0,
        "characters": {character.id: character},
    }
    if lorebook is not None:
        result["lorebooks"] = {lorebook.id: lorebook}
        result["lorebook_entries"] = {entry.id: entry for entry in entries}
    return result


def test_legacy_episode_requires_unbranched_public_source_history(session):
    world, character, chat, timeline = _seed(session)
    specs = [
        (MessageRole.USER, "We inspect the garden gate.", None),
        (MessageRole.CHAR, "Mira finds a brass key.", None),
        (MessageRole.USER, "I keep the key safe.", None),
        (MessageRole.CHAR, "The gate opens quietly.", None),
    ]
    _messages, head = _append_messages(session, chat, character, specs)
    legacy = TimelineEpisode(
        timeline_id=timeline.id,
        chat_id=chat.id,
        world_id=world.id,
        commit_seq=head.seq,
        turn_start=1,
        turn_end=4,
        summary="Mira found a brass key at the garden gate.",
    )
    session.add(legacy)
    session.commit()

    found = rag_spaces_service.hybrid_rerank_episodes(
        session,
        chat_id=chat.id,
        timeline_id=timeline.id,
        query="brass key",
        limit=3,
        viewer="persona",
    )
    assert [episode.id for episode in found] == [legacy.id]
    # Existing standalone/legacy callers that do not request a projection keep
    # their pre-audience behavior.
    assert rag_spaces_service.hybrid_rerank_episodes(
        session, chat_id=chat.id, timeline_id=timeline.id, query="brass key", limit=3
    ) == [legacy]


def test_private_legacy_episode_is_not_admitted_to_persona_context(session):
    world, character, chat, timeline = _seed(session)
    private = f"character:{character.id}"
    specs = [
        (MessageRole.USER, "We meet in the atrium.", None),
        (
            MessageRole.CHAR,
            "Mira secretly pockets the ORCHID-17 key.",
            {"is_cutaway": True, "visibility": "offscreen_cutaway", "audience": [private]},
        ),
        (MessageRole.USER, "The clock chimes.", None),
        (MessageRole.CHAR, "Mira returns to the atrium.", None),
    ]
    _messages, head = _append_messages(session, chat, character, specs)
    legacy = TimelineEpisode(
        timeline_id=timeline.id,
        chat_id=chat.id,
        world_id=world.id,
        commit_seq=head.seq,
        turn_start=1,
        turn_end=4,
        summary="Mira took the ORCHID-17 key.",
    )
    session.add(legacy)
    session.commit()

    assert (
        rag_spaces_service.hybrid_rerank_episodes(
            session,
            chat_id=chat.id,
            timeline_id=timeline.id,
            query="ORCHID-17",
            limit=3,
            viewer="persona",
        )
        == []
    )


def test_episode_vector_candidates_are_filtered_by_audience_and_catalog(session, monkeypatch):
    world, character, chat, timeline = _seed(session)
    head = timeline_service.head_commit(session, timeline)
    private = f"character:{character.id}"
    visible_episodes = [
        TimelineEpisode(
            timeline_id=timeline.id,
            chat_id=chat.id,
            world_id=world.id,
            commit_seq=head.seq,
            turn_start=index,
            turn_end=index + 1,
            summary=f"The public market story {index} mentions ORCHID-17.",
            audience=["persona"],
        )
        for index in (1, 3)
    ]
    private_episode = TimelineEpisode(
        timeline_id=timeline.id,
        chat_id=chat.id,
        world_id=world.id,
        commit_seq=head.seq,
        turn_start=5,
        turn_end=6,
        summary="Private ORCHID-17 observation.",
        audience=[private],
    )
    catalog_hidden = TimelineEpisode(
        timeline_id=timeline.id,
        chat_id=chat.id,
        world_id=world.id,
        commit_seq=head.seq,
        turn_start=7,
        turn_end=8,
        summary="ORCHID-17 introduced with a later character.",
        audience=["persona", "character:later-addition"],
    )
    malformed = TimelineEpisode(
        timeline_id=timeline.id,
        chat_id=chat.id,
        world_id=world.id,
        commit_seq=head.seq,
        turn_start=9,
        turn_end=10,
        summary="Malformed audience ORCHID-17.",
        audience={"viewer": "persona"},
    )
    session.add_all([*visible_episodes, private_episode, catalog_hidden, malformed])
    session.commit()

    candidate_sets = []
    monkeypatch.setattr(
        rag_spaces_service,
        "_embed_query_with_fallback",
        lambda *_args, **_kwargs: (SimpleNamespace(id="fixture-space"), [1.0, 0.0], False),
    )
    monkeypatch.setattr(rag_spaces_service, "_vector_search_entity_ids", _fake_vector_search(candidate_sets))
    monkeypatch.setattr(rag_spaces_service, "get_reranker_service", lambda: _IdentityReranker())

    result = rag_spaces_service.hybrid_rerank_episodes(
        session,
        chat_id=chat.id,
        timeline_id=timeline.id,
        query="ORCHID-17",
        limit=1,
        viewer="persona",
        catalog=_catalog(world, character),
    )

    assert result
    assert all(episode.id in {visible.id for visible in visible_episodes} for episode in result)
    assert candidate_sets
    assert private_episode.id not in candidate_sets[0]
    assert catalog_hidden.id not in candidate_sets[0]
    assert malformed.id not in candidate_sets[0]


def test_catalog_filters_ordinary_and_vector_lorebook_hits(session, monkeypatch):
    world, character, _chat, _timeline = _seed(session)
    lorebook = Lorebook(name="Revision Zero", world_id=world.id)
    session.add(lorebook)
    session.flush()
    visible = LorebookEntry(lorebook_id=lorebook.id, keys=["orchid"], content="The public orchid blooms.")
    hidden = LorebookEntry(lorebook_id=lorebook.id, keys=["orchid"], content="A later addition hides ORCHID-17.")
    session.add_all([visible, hidden])
    session.commit()
    catalog = _catalog(world, character, lorebook, [visible])

    ordinary = search_lorebook_entries(
        session,
        [lorebook.id],
        "orchid",
        limit=5,
        q_vec_computed=True,
        viewer="persona",
        catalog=catalog,
    )
    assert [entry.id for entry in ordinary] == [visible.id]

    candidate_sets = []
    monkeypatch.setattr(
        rag_spaces_service,
        "_embed_query_with_fallback",
        lambda *_args, **_kwargs: (SimpleNamespace(id="fixture-space"), [1.0, 0.0], False),
    )
    monkeypatch.setattr(rag_spaces_service, "_vector_search_entity_ids", _fake_vector_search(candidate_sets))
    monkeypatch.setattr(rag_spaces_service, "get_reranker_service", lambda: _IdentityReranker())
    hybrid, _meta = rag_spaces_service.hybrid_rerank_lorebook_entries(
        session,
        [lorebook.id],
        "orchid",
        limit=1,
        skip_reranker=True,
        viewer="persona",
        catalog=catalog,
    )
    assert [entry.id for entry in hybrid] == [visible.id]
    assert candidate_sets and hidden.id not in candidate_sets[0]


def test_extraction_window_excludes_unseen_and_unresolved_messages(session):
    from services.memory_extraction import _recent_messages, build_extraction_messages

    world, character, chat, _timeline = _seed(session)
    other = "character:unseen"
    specs = [
        (MessageRole.USER, "I share a clue with Mira.", {"audience": [f"character:{character.id}"]}),
        (MessageRole.CHAR, "Mira hears the clue.", {"audience": [f"character:{character.id}"]}),
        (
            MessageRole.CHAR,
            "UNSEEN_CUTAWAY_SECRET",
            {"is_cutaway": True, "visibility": "offscreen_cutaway", "audience": [other]},
        ),
        (MessageRole.CHAR, "UNRESOLVED_SECRET", {"needs_review": True, "audience": [f"character:{character.id}"]}),
        (MessageRole.USER, "BOOK_ONLY_SECRET", {"book_only": True, "audience": [f"character:{character.id}"]}),
    ]
    _append_messages(session, chat, character, specs)

    recent = _recent_messages(
        session,
        chat.id,
        viewer=f"character:{character.id}",
        catalog=_catalog(world, character),
    )
    rendered = "\n".join(build_extraction_messages(recent))
    assert "Mira hears the clue" in rendered
    assert "UNSEEN_CUTAWAY_SECRET" not in rendered
    assert "UNRESOLVED_SECRET" not in rendered
    assert "BOOK_ONLY_SECRET" not in rendered


def test_memory_retrieval_scopes_private_rows_and_respects_catalog(session):
    world, character, _chat, timeline = _seed(session)
    head = timeline_service.head_commit(session, timeline)
    persona_memory = CharacterMemory(
        character_id=character.id,
        content="The public bell rings at dawn.",
        timeline_id=timeline.id,
        commit_seq=head.seq,
        source_kind="turn",
        tags=["auto-extracted", "world-audience:persona", f"world-audience:character:{character.id}"],
    )
    private_memory = CharacterMemory(
        character_id=character.id,
        content="Mira alone saw ORCHID-17.",
        timeline_id=timeline.id,
        commit_seq=head.seq,
        source_kind="turn",
        tags=["auto-extracted", f"world-audience:character:{character.id}"],
    )
    hidden_catalog_memory = CharacterMemory(
        character_id=character.id,
        content="A later character knows ORCHID-17.",
        timeline_id=timeline.id,
        commit_seq=head.seq,
        source_kind="turn",
        tags=["auto-extracted", "world-audience:persona", "world-audience:character:later-addition"],
    )
    canon_memory = CharacterMemory(character_id=character.id, content="Mira grew up by the river.", tags=["canon"])
    unscoped_auto_memory = CharacterMemory(
        character_id=character.id,
        content="An old extraction may contain a private cutaway.",
        tags=["auto-extracted"],
    )
    session.add_all([persona_memory, private_memory, hidden_catalog_memory, canon_memory, unscoped_auto_memory])
    session.commit()

    player_rows = search_memories(
        session,
        character.id,
        "",
        limit=10,
        timeline_id=timeline.id,
        viewer="persona",
        catalog=_catalog(world, character),
    )
    assert {row.content for row in player_rows} == {persona_memory.content, canon_memory.content}
    assert unscoped_auto_memory.content not in {row.content for row in player_rows}
    assert hidden_catalog_memory.content not in {row.content for row in player_rows}

    absent_catalog_rows = search_memories(
        session,
        character.id,
        "",
        limit=10,
        timeline_id=timeline.id,
        viewer="persona",
        catalog={"world_id": world.id, "characters": {}},
    )
    assert absent_catalog_rows == []


@pytest.mark.asyncio
async def test_compression_counts_only_active_branch_messages_through_head(session):
    _world, character, chat, timeline = _seed(session)
    chat.active_branch_id = "active-branch"
    session.add(chat)
    session.flush()
    now = datetime.now(timezone.utc)
    active = []
    for index in range(4):
        message = Message(
            chat_id=chat.id,
            role=MessageRole.USER if index % 2 == 0 else MessageRole.CHAR,
            character_id=character.id if index % 2 else None,
            content=f"Active turn {index}.",
            branch_id="active-branch",
            message_metadata={"audience": ["persona", f"character:{character.id}"]},
            created_at=now - timedelta(seconds=30 - index),
            updated_at=now - timedelta(seconds=30 - index),
        )
        session.add(message)
        active.append(message)
    session.flush()
    timeline_service.append_commit(
        session,
        timeline,
        kind="chat_turn",
        message_id=active[-1].id,
        summary="Head of active thread",
    )
    future_time = datetime.now(timezone.utc) + timedelta(seconds=1)
    for index in range(4):
        session.add(
            Message(
                chat_id=chat.id,
                role=MessageRole.CHAR,
                character_id=character.id,
                content=f"Sibling turn {index}.",
                branch_id="sibling-branch",
                message_metadata={"audience": ["persona", f"character:{character.id}"]},
                created_at=now - timedelta(seconds=10 - index),
                updated_at=now - timedelta(seconds=10 - index),
            )
        )
        session.add(
            Message(
                chat_id=chat.id,
                role=MessageRole.USER,
                content=f"Unplayed future turn {index}.",
                branch_id="active-branch",
                message_metadata={"audience": ["persona", f"character:{character.id}"]},
                created_at=future_time + timedelta(seconds=index),
                updated_at=future_time + timedelta(seconds=index),
            )
        )
    session.commit()

    result = await compress_chat_episodes_if_needed(session, chat.id, force=True)
    assert result["created"] is False
    assert result["reason"] == "below_threshold"
    assert result["total_turns"] == 4
    assert session.exec(select(TimelineEpisode).where(TimelineEpisode.chat_id == chat.id)).first() is None


@pytest.mark.asyncio
async def test_forced_compression_intersects_audience_and_omits_unusable_messages(session, monkeypatch):
    world, character, chat, timeline = _seed(session)
    private = f"character:{character.id}"
    specs = [
        (MessageRole.CHAR, "Mira found a copper key in the market.", {"audience": ["persona", private]}),
        (
            MessageRole.CHAR,
            "Mira conceals a second clue from the player.",
            {"is_cutaway": True, "visibility": "offscreen_cutaway", "audience": [private]},
        ),
        (MessageRole.USER, "BOOK_ONLY_SECRET_TEXT", {"book_only": True, "audience": ["persona", private]}),
        (MessageRole.CHAR, "UNRESOLVED_SECRET_TEXT", {"needs_review": True, "audience": ["persona", private]}),
        (MessageRole.USER, "Recent one.", None),
        (MessageRole.CHAR, "Recent two.", {"audience": ["persona", private]}),
        (MessageRole.USER, "Recent three.", None),
        (MessageRole.CHAR, "Recent four.", {"audience": ["persona", private]}),
    ]
    _messages, _head = _append_messages(session, chat, character, specs)
    captured = {}

    async def summarize(_session, *, system_prompt, user_content, floor):
        captured["system_prompt"] = system_prompt
        captured["user_content"] = user_content
        return "Mira found a copper key, then concealed a separate clue from the player."

    monkeypatch.setattr("services.world_onboarding_service._run_field_text", summarize)
    result = await compress_chat_episodes_if_needed(session, chat.id, force=True)

    assert result["created"] is True
    episode = session.get(TimelineEpisode, result["episode_id"])
    assert episode.audience == [private]
    assert "Mira found a copper key" in captured["user_content"]
    assert "conceals a second clue" in captured["user_content"]
    assert "BOOK_ONLY_SECRET_TEXT" not in captured["user_content"]
    assert "UNRESOLVED_SECRET_TEXT" not in captured["user_content"]
    assert "Do not add causes, private facts" in captured["system_prompt"]


@pytest.mark.asyncio
async def test_delayed_compression_and_memory_replays_are_discarded(session, monkeypatch):
    world, character, chat, timeline = _seed(session)
    specs = [
        (
            MessageRole.CHAR,
            f"Mira reports a durable fact {index}.",
            {"audience": ["persona", f"character:{character.id}"]},
        )
        if index % 2
        else (MessageRole.USER, f"I ask about event {index}.", {"audience": ["persona", f"character:{character.id}"]})
        for index in range(8)
    ]
    _messages, _head = _append_messages(session, chat, character, specs)
    origin = capture_origin(session, chat)
    old_seq = timeline_service.current_head_seq(session, timeline.id)
    original_summary = "A sufficiently detailed summary of the earlier conversation."

    async def delayed_summary(_session, *, system_prompt, user_content, floor):
        timeline_service.append_commit(session, timeline, kind="chat_turn", summary="A newer accepted turn")
        return original_summary

    monkeypatch.setattr("services.world_onboarding_service._run_field_text", delayed_summary)
    result = await compress_chat_episodes_if_needed(session, chat.id, force=True)
    assert result == {"created": False, "reason": "stale_origin"}
    assert session.exec(select(TimelineEpisode).where(TimelineEpisode.chat_id == chat.id)).first() is None

    # A result tied to the same earlier head cannot be stamped onto a later one.
    created = create_memories_from_extraction(
        session,
        character.id,
        ["A fact from the superseded result."],
        timeline_id=timeline.id,
        commit_seq=old_seq,
        source_kind="turn",
        audience=[f"character:{character.id}"],
        play_origin=origin,
        branch_id=chat.active_branch_id,
        source_chat_id=chat.id,
        viewer=f"character:{character.id}",
    )
    assert created == 0
    assert (
        session.exec(
            select(CharacterMemory).where(CharacterMemory.content == "A fact from the superseded result.")
        ).first()
        is None
    )


def test_memory_commit_false_stages_without_committing(session, monkeypatch):
    _world, character, _chat, _timeline = _seed(session)

    class FakeEmbeddings:
        def generate_embeddings(self, texts):
            return [[0.01] * 384 for _ in texts]

        def generate_embedding(self, text):
            return [0.01] * 384

    monkeypatch.setattr("services.embedding_service.get_embedding_service", lambda: FakeEmbeddings())
    content = "This fact is staged inside the caller transaction."
    assert create_memories_from_extraction(session, character.id, [content], commit=False) == 1
    assert session.exec(select(CharacterMemory).where(CharacterMemory.content == content)).first() is not None

    session.rollback()
    assert session.exec(select(CharacterMemory).where(CharacterMemory.content == content)).first() is None


def test_malformed_extraction_and_audience_fail_closed(session):
    _world, character, _chat, _timeline = _seed(session)
    assert parse_extraction_result('{"memories": ["ok", null, {"content": "also ok"}, {"content": 7}]}') == [
        "ok",
        "also ok",
    ]
    assert parse_extraction_result("not json") == []
    assert (
        create_memories_from_extraction(
            session,
            character.id,
            ["A fact with malformed scope."],
            audience=["persona", {"viewer": "character"}],
        )
        == 0
    )
    assert (
        session.exec(select(CharacterMemory).where(CharacterMemory.content == "A fact with malformed scope.")).first()
        is None
    )
