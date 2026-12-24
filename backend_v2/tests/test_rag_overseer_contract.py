"""Contract tests for Multi-Embedding Spaces, Hybrid RRF, Plural NPC Splitting, and Structured LLM."""

from __future__ import annotations

from datetime import datetime, timezone

from core.entities import EmbeddingSpace, Lorebook, LorebookEntry, World
from services.rag_spaces_service import _rrf_fuse, upsert_entity_embedding
from services.world_architect import split_plural_or_collective_npc


def test_plural_and_collective_npc_splitting():
    assert split_plural_or_collective_npc("Yuna's Parents") == ["Yuna's Mother", "Yuna's Father"]
    assert split_plural_or_collective_npc("Students") == []
    assert split_plural_or_collective_npc("Townsfolk") == []
    assert split_plural_or_collective_npc("Dr. Alcott") == ["Dr. Alcott"]


def test_rrf_fusion_combines_dense_and_keyword_ranks():
    vec = [("a", 0.9), ("b", 0.8), ("c", 0.7)]
    kw = [("b", 1.0), ("d", 0.5)]
    fused = _rrf_fuse(vec, kw, limit=4)
    # 'b' appears in both lists so it must rank #1
    assert fused[0][0] == "b"
    assert {eid for eid, _ in fused} == {"a", "b", "c", "d"}


def test_multi_space_embedding_vectors_store_different_dimensions(session):
    now = datetime.now(timezone.utc)
    world = World(name="Vector Test World", description="Neutral town.", created_at=now, updated_at=now)
    session.add(world)
    session.commit()
    session.refresh(world)

    lb = Lorebook(name="Codex", world_id=world.id, created_at=now, updated_at=now)
    session.add(lb)
    session.commit()
    session.refresh(lb)

    entry = LorebookEntry(
        lorebook_id=lb.id,
        keys=["magic"],
        content="Arcane energy flows through copper conduits.",
        created_at=now,
        updated_at=now,
    )
    session.add(entry)
    session.commit()
    session.refresh(entry)

    sp_big = EmbeddingSpace(
        id="test-big",
        name="Big Remote",
        backend="openai_compatible",
        provider_id="omniroute",
        model_name="gemini/gemini-embedding-2",
        dimensions=8,
        is_active=True,
        status="ready",
        created_at=now,
        updated_at=now,
    )
    sp_small = EmbeddingSpace(
        id="test-small",
        name="Small Local",
        backend="local_sentence_transformers",
        model_name="BAAI/bge-small-en-v1.5",
        dimensions=4,
        is_fallback=True,
        status="ready",
        created_at=now,
        updated_at=now,
    )
    session.add(sp_big)
    session.add(sp_small)
    session.commit()

    upsert_entity_embedding(
        session,
        space=sp_big,
        entity_type="lorebook_entry",
        entity_id=entry.id,
        text=entry.content,
        vector=[0.1] * 8,
    )
    upsert_entity_embedding(
        session,
        space=sp_small,
        entity_type="lorebook_entry",
        entity_id=entry.id,
        text=entry.content,
        vector=[0.2] * 4,
    )
    session.commit()

    assert sp_big.dimensions == 8
    assert sp_small.dimensions == 4


def test_rag_studio_spaces_endpoint(client, session):
    now = datetime.now(timezone.utc)
    sp = EmbeddingSpace(
        id="local-bge-small-en-v1-5",
        name="BGE Small EN v1.5",
        backend="local_sentence_transformers",
        model_name="BAAI/bge-small-en-v1.5",
        dimensions=384,
        is_active=True,
        status="empty",
        created_at=now,
        updated_at=now,
    )
    session.add(sp)
    session.commit()

    res = client.get("/api/v2/rag-studio/spaces")
    assert res.status_code == 200
    body = res.json()
    assert len(body["spaces"]) >= 1
    assert "reranker" in body
    assert "available_rerankers" in body


def test_explicit_name_extractor_and_uncapped_token_budget(session, monkeypatch):
    from services.world_architect.architect_engine import (
        DEEP_LOREBOOK_DOMAINS,
        _is_generic_or_title_char_name,
        extract_explicit_character_name,
    )
    from services.world_onboarding_service import _field_token_budget

    assert _is_generic_or_title_char_name("Shy girlfriend") is True
    assert _is_generic_or_title_char_name("Yuna") is False
    assert extract_explicit_character_name("# Yuna Identity\nName: Yuna\nAge: 19\nArchetype: Shy Girlfriend") == "Yuna"
    assert len(DEEP_LOREBOOK_DOMAINS) == 6

    monkeypatch.setattr(
        "services.llm_config.effective_limits",
        lambda _s, _k: {"max_output_tokens": 128000, "context_budget": 920576},
    )
    # Default uncapped call follows the provider's full 128k output limit
    assert _field_token_budget(session) == 128000
    # Explicit cap is still respected for callers/tests that pass one
    assert _field_token_budget(session, floor=800, cap=8192) == 8192


def test_kv_cache_usage_parsing_and_static_prefix_stability(session):
    from core.entities import Character, Chat
    from services.context_builder import build_chat_context_with_sections
    from services.engines.base import usage_from_anthropic, usage_from_google, usage_from_openai
    from services.world_architect.architect_engine import _scrub_old_name_on_character

    u_oai = usage_from_openai(
        {
            "prompt_tokens": 10000,
            "completion_tokens": 500,
            "total_tokens": 10500,
            "prompt_tokens_details": {"cached_tokens": 8200},
        }
    )
    assert u_oai is not None and u_oai.cached_tokens == 8200

    u_anth = usage_from_anthropic(
        {
            "input_tokens": 2000,
            "output_tokens": 300,
            "cache_read_input_tokens": 1500,
            "cache_creation_input_tokens": 400,
        }
    )
    assert u_anth is not None and u_anth.cached_tokens == 1500 and u_anth.cache_creation_tokens == 400

    u_goog = usage_from_google({"promptTokenCount": 5000, "candidatesTokenCount": 200, "cachedContentTokenCount": 4000})
    assert u_goog is not None and u_goog.cached_tokens == 4000

    # Chat defaults to 0 autonomous continuations
    assert Chat(name="Test").max_autonomous_turns == 0

    # Card metadata / wardrobe scrub removes stale pre-rename trope names
    ch = Character(
        name="Yuna",
        summary="A quiet college student (Shy girlfriend).",
        card_metadata={"wardrobe": [{"name": "Casual", "outfit": "Relaxed attire suited to Shy girlfriend's style"}]},
    )
    _scrub_old_name_on_character(ch, "Shy girlfriend", "Yuna")
    assert "Shy girlfriend" not in (ch.summary or "")
    assert "Yuna's style" in ch.card_metadata["wardrobe"][0]["outfit"]

    # Static-Prefix / Dynamic-Tail stability across turns with changing state_snapshot
    session.add(ch)
    session.commit()
    msgs = [{"role": "user", "content": "Hello Yuna!"}]
    _, ctx_turn1, _ = build_chat_context_with_sections(
        session,
        msgs,
        characters=[ch],
        character_id=ch.id,
        state_snapshot={"weather": "Sunny", "character_mood": "Calm"},
    )
    _, ctx_turn2, _ = build_chat_context_with_sections(
        session,
        msgs,
        characters=[ch],
        character_id=ch.id,
        state_snapshot={"weather": "Heavy Rain", "character_mood": "Nervous"},
    )
    assert ctx_turn1[0]["role"] == "system"
    assert ctx_turn1[0]["content"] == ctx_turn2[0]["content"]
    assert any("[Live Scene Context — Current Turn]" in m["content"] for m in ctx_turn2[1:])


def test_scene_transition_narrator_and_promote_npc(client, session):
    from core.entities import Chat, World
    from services.pipeline_stages import should_trigger_scene_transition_narrator

    # 1. Decoupled Scene-Transition Narrator fires on location/time/weather shift and respects 3-msg cooldown
    plain_msgs = [
        {"role": "user", "kind": "user", "content": "Let's walk to the library."},
        {"role": "char", "kind": "char", "content": "Okay, let's go."},
    ]
    assert (
        should_trigger_scene_transition_narrator(
            allow_narration=True,
            triggered_gates=["gate_location_or_scene"],
            applied_fields=["story_location"],
            recent_messages=plain_msgs,
        )
        is True
    )
    assert (
        should_trigger_scene_transition_narrator(
            allow_narration=False,
            triggered_gates=["gate_location_or_scene"],
            applied_fields=["story_location"],
            recent_messages=plain_msgs,
        )
        is False
    )
    # Cooldown blocks if a narrator message appeared in the last 3 meaningful messages
    with_recent_narrator = plain_msgs + [{"role": "system", "kind": "narrator", "content": "Rain streaks the glass."}]
    assert (
        should_trigger_scene_transition_narrator(
            allow_narration=True,
            triggered_gates=["gate_weather_environment"],
            applied_fields=["weather"],
            recent_messages=with_recent_narrator,
        )
        is False
    )

    # 2. Promote discovered NPC endpoint creates Character and clears discovered_npcs entry
    world = World(name="Blossom Campus", description="A quiet campus.")
    session.add(world)
    session.flush()
    chat = Chat(
        name="Campus Walk",
        world_id=world.id,
        state_snapshot={"discovered_npcs": [{"name": "Kanno-san", "summary": "Cafe manager", "mentions": 2}]},
    )
    session.add(chat)
    session.commit()

    res = client.post(
        f"/api/v2/worlds/{world.id}/npcs/promote",
        json={"name": "Kanno-san", "summary": "Second-floor cafe manager", "chat_id": chat.id},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["promoted"] is True
    assert body["character"]["name"] == "Kanno-san"
    session.refresh(chat)
    assert chat.state_snapshot["discovered_npcs"] == []
