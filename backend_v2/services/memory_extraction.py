"""Auto-extraction of character memories from chat conversations.

When a chat reply finalizes (no more tool calls), this service can enqueue
a background LLM job that reads recent messages and extracts durable memories
for the character's autobiographical memory store.
"""

import json
from datetime import datetime, timezone

from sqlmodel import Session, select

from core.entities import Chat, CharacterMemory, Message, MessageRole, Timeline
from infrastructure.logging import get_logger
from infrastructure.repositories.message_repo import resolve_effective_branch
from infrastructure.db_recovery import _rollback_if_poisoned
from services.decision_schema import MEMORY_EXTRACTION_SCHEMA

logger = get_logger("memory_extraction")

# Marks a row that was written without a vector because the embedding model was
# unavailable, so the memory is findable (`tags @> '["embedding-pending"]'`) and
# not mistaken for a deliberate NULL. See create_memories_from_extraction.
EMBEDDING_PENDING_TAG = "embedding-pending"

# How many recent messages the extraction prompt sees.
MEMORY_EXTRACTION_WINDOW = 20
# How many *newly answered* user turns are worth a billed LLM call. Two, so the
# extraction has something to connect — a single new turn is often small talk.
MEMORY_EXTRACTION_MIN_NEW_TURNS = 2

# Cosine-distance cutoff for treating a newly extracted memory as a near-duplicate
# of one the character already has.
#
# Deliberately very tight. This is not a relevance filter — retrieval has its own
# cutoff (`rag_pipeline.rag_max_distance`) and loosening this would start
# discarding genuinely distinct facts. 0.06 on MiniLM sentence embeddings is
# "the same sentence, lightly reworded", which is what regenerating a reply
# produces. An exact normalised-content match is also checked, and is what
# catches the common case at zero cost.
MEMORY_DEDUP_MAX_DISTANCE = 0.06


MEMORY_AUDIENCE_TAG_PREFIX = "world-audience:"


def _normalise_audience(value) -> list[str] | None:
    if not isinstance(value, (list, tuple, set)):
        return None
    audience: list[str] = []
    for raw_key in value:
        if not isinstance(raw_key, str):
            return None
        key = raw_key.strip()
        if key in ("public", "persona"):
            pass
        elif key.startswith("character:") and key.removeprefix("character:"):
            pass
        else:
            return None
        if key not in audience:
            audience.append(key)
    return ["public"] if "public" in audience else audience


def memory_audience_from_tags(tags: list[str] | None) -> list[str] | None:
    """Read persisted viewer scopes; None denotes a legacy row without provenance."""
    if tags is None:
        return None
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        return []
    markers = [tag[len(MEMORY_AUDIENCE_TAG_PREFIX) :] for tag in tags if tag.startswith(MEMORY_AUDIENCE_TAG_PREFIX)]
    if not markers:
        return None
    return _normalise_audience(markers) or []


def _catalog_ids(catalog: dict | None, kind: str) -> set[str] | None:
    if catalog is None:
        return None
    if not isinstance(catalog, dict):
        return set()
    if kind not in catalog:
        return None
    rows = catalog.get(kind)
    return set(rows) if isinstance(rows, dict) else set()


def _catalog_allows_viewer(catalog: dict | None, viewer: str | None) -> bool:
    if viewer in (None, "director", "persona", "public"):
        return True
    if not isinstance(viewer, str) or not viewer.startswith("character:"):
        return False
    if catalog is not None and (not isinstance(catalog, dict) or "characters" not in catalog):
        return False
    characters = _catalog_ids(catalog, "characters")
    return characters is None or viewer.removeprefix("character:") in characters


def _catalog_at_chat_moment(session: Session, chat: Chat) -> dict:
    if not chat.timeline_id:
        return {}
    from services.timeline_service import resolve_moment
    from services.world_architect.additions import catalog_at, revision_of

    timeline = session.get(Timeline, chat.timeline_id)
    if timeline is None:
        return {"characters": {}}
    snapshot = resolve_moment(session, timeline).get("snapshot")
    if not isinstance(snapshot, dict):
        return {"characters": {}}
    return catalog_at(session, chat.world_id, revision_of(snapshot), kinds=("character",))


def _memory_visible_to(memory: CharacterMemory, *, viewer: str | None, catalog: dict | None) -> bool:
    if viewer is None or viewer == "director":
        return True
    if not _catalog_allows_viewer(catalog, viewer):
        return False
    audience = memory_audience_from_tags(memory.tags)
    characters = _catalog_ids(catalog, "characters")
    if catalog is not None and characters is None:
        return False
    if (
        audience is not None
        and characters is not None
        and any(key.startswith("character:") and key.removeprefix("character:") not in characters for key in audience)
    ):
        return False
    if audience is None:
        tags = memory.tags if isinstance(memory.tags, list) else []
        return memory.timeline_id is None and memory.source_kind in (None, "canon") and "auto-extracted" not in tags
    from services.world_knowledge import allows

    return allows(audience, viewer)


def _message_is_excluded(message: Message) -> bool:
    meta = message.message_metadata if isinstance(message.message_metadata, dict) else {}
    return bool(
        meta.get("book_only")
        or meta.get("skip_state_update")
        or meta.get("needs_review")
        or meta.get("rejected")
        or meta.get("world_disposition") in ("book_only", "superseded", "needs_review")
    )


def _source_audience(messages: list[Message], *, catalog: dict | None = None) -> list[str] | None:
    if not messages:
        return None
    from services.world_knowledge import message_audience

    characters = _catalog_ids(catalog, "characters")
    audience: list[str] | None = None
    for message in messages:
        try:
            current = _normalise_audience(message_audience(message))
        except (AttributeError, TypeError):
            return None
        if current is None:
            return None
        if (
            catalog is not None
            and characters is None
            and (message.character_id is not None or any(key.startswith("character:") for key in current))
        ):
            return None
        if characters is not None and (
            message.character_id is not None
            and message.character_id not in characters
            or any(key.startswith("character:") and key.removeprefix("character:") not in characters for key in current)
        ):
            return None
        if audience is None:
            audience = current
        elif "public" in audience:
            audience = current
        elif "public" not in current:
            audience = [key for key in audience if key in current]
    return audience


def memory_extraction_model(session) -> str:
    """The model an extraction job should run on.

    `ROLE_BY_KIND` routes `memory_extraction` to the `util` role, but the entry
    was inert: this was the only roleplay-adjacent LLM path that passed no
    `model` at all, so `workflow["model"]` was None and the engine silently fell
    back to whatever the selected provider declares. An extraction could
    therefore bill a model the router had explicitly ruled out for it.
    """
    from services.llm_config import resolve_llm_target

    return resolve_llm_target("memory_extraction", session).model_id


def memory_extraction_enabled() -> bool:
    """Whether a chat reply may enqueue the memory-extraction LLM call.

    Config `ai.memoryExtractionEnabled`, default true. There was no gate before,
    so this ran as an unconditional billed call — and not only on real replies:
    `generate_swipe` and `regenerate_reply` both default to `type_="chat_reply"`,
    and the idle simulator fires one for a turn the user never wrote.
    """
    import config as app_config

    try:
        ai_block = app_config.get_config().get("ai") or {}
    except Exception:  # pragma: no cover - config read failures default to on
        return True
    return bool(ai_block.get("memoryExtractionEnabled", True))


EXTRACTION_PROMPT = """You are the long-term memory of a character living inside a persistent world. From the conversation below, extract only what that character would still carry in a month: durable facts, not momentary weather.

Rules:
- Extract 1-5 items maximum, one concise sentence each: facts about the user and others still true next week, commitments (promises, debts, secrets, threats), relationship changes, world facts discovered.
- Never extract greetings or small talk, current-beat emotions (mood is live state, not memory), anything either party could not have learned here, or dialogue restated as fact.
- When in doubt, extract nothing: a false memory does more damage than a missing one.
- Output ONLY a JSON array of strings. If nothing qualifies, output: []

Conversation:
{messages}
"""


def _recent_messages(
    session: Session,
    chat_id: str,
    branch_id: str | None = None,
    *,
    viewer: str | None = None,
    catalog: dict | None = None,
) -> list[Message]:
    """Newest eligible messages on the active branch and reachable timeline head, newest first."""
    chat = session.get(Chat, chat_id)
    if chat is None or not _catalog_allows_viewer(catalog, viewer):
        return []
    branch_id = resolve_effective_branch(session, chat_id, branch_id)
    from services.chat_utils import history_at_head

    try:
        recent = history_at_head(
            session,
            chat,
            branch_id=branch_id,
            viewer=viewer or "director",
            limit=MEMORY_EXTRACTION_WINDOW,
            tail=True,
        )
        if viewer and viewer != "director":
            from services.world_knowledge import visible_messages

            recent = visible_messages(recent, viewer=viewer)
    except (AttributeError, TypeError):
        return []
    return list(
        reversed(
            [
                message
                for message in recent
                if message.role in (MessageRole.USER, MessageRole.CHAR)
                and (message.content or "").strip()
                and not _message_is_excluded(message)
            ]
        )
    )


def should_extract_memories(recent: list[Message]) -> bool:
    """Are there enough *newly complete* user turns to be worth an extraction?

    The previous test was `len(user_msgs) >= 2` over the newest 20 messages. Once
    a chat passed 20 messages that is true forever: any normal user/character
    alternation puts at least two user messages in the window, so every single
    chat reply enqueued a second, separately billed LLM job. The gate was
    supposed to be a throttle and was a constant.

    A turn counts as new when the character has already answered it — i.e. there
    is a non-user message after it. The message that triggered the extraction
    IS that answer, so the turn it completes is excluded and the one before it
    is the first candidate. A conversation that alternates
    user/character/user/character therefore yields two user messages before the
    trigger, and the third is the trigger itself: the gate is closed until the
    user sends a fourth.
    """
    answered = False
    new_user_turns = 0
    for message in recent:  # newest first
        if message.role != MessageRole.USER:
            answered = True
            continue
        if answered:
            new_user_turns += 1
    return new_user_turns >= MEMORY_EXTRACTION_MIN_NEW_TURNS


def build_extraction_messages(recent: list[Message]) -> list[str]:
    """Render eligible messages with speaker identity, oldest first."""
    lines = []
    for message in reversed(recent):
        if _message_is_excluded(message) or not (message.content or "").strip():
            continue
        if message.role == MessageRole.USER:
            speaker = "User"
        else:
            speaker = f"Character {message.character_id}" if message.character_id else "Character"
        lines.append(f"{speaker}: {message.content.strip()}")
    return lines


async def enqueue_memory_extraction(
    session: Session,
    chat_id: str,
    character_id: str,
    job_service,
    branch_id: str | None = None,
    *,
    viewer: str | None = None,
    catalog: dict | None = None,
) -> bool:
    """Enqueue a background LLM job to extract memories from a chat.

    `branch_id` scopes the transcript to the thread the reply belongs to;
    extraction from an interleaved multi-branch transcript produced memories
    of conversations that never happened in one thread.
    """
    if not memory_extraction_enabled():
        logger.debug("memory_extraction_disabled", chat_id=chat_id)
        return False
    chat = session.get(Chat, chat_id)
    if chat is None:
        return False
    branch_id = resolve_effective_branch(session, chat_id, branch_id)
    viewer = viewer or f"character:{character_id}"
    if catalog is None and chat.timeline_id:
        catalog = _catalog_at_chat_moment(session, chat)
    if not _catalog_allows_viewer(catalog, viewer):
        return False
    from services.play_guard import capture_origin, matches_origin
    from services.world_knowledge import allows

    origin = capture_origin(session, chat, branch_id)
    recent = _recent_messages(session, chat_id, branch_id, viewer=viewer, catalog=catalog)
    if not should_extract_memories(recent):
        return False
    source_audience = _source_audience(recent, catalog=catalog)
    if source_audience is None or not allows(source_audience, viewer):
        return False

    from config import get_system_prompt_blocks
    from services.llm_workflow import build_llm_workflow

    lines = build_extraction_messages(recent)
    if not lines:
        return False

    tmpl = (get_system_prompt_blocks() or {}).get("memory_extraction") or EXTRACTION_PROMPT
    if "{messages}" in tmpl:
        prompt = tmpl.format(messages="\n".join(lines))
    else:
        prompt = f"{tmpl}\n\nConversation:\n" + "\n".join(lines)
    workflow, metadata = build_llm_workflow(
        messages=[{"role": "user", "content": prompt}],
        type_="memory_extraction",
        chat_id=chat_id,
        character_id=character_id,
        workspace="chat",
        source="auto_memory",
        # Routed by `applyStreamUpdate` to the streaming store, which renders any
        # job with a `chat_id` as a character reply bubble — so an extraction
        # appeared as a second "X is thinking…" under the reply it was derived
        # from. Same mechanism that already suppresses a swipe, extended to
        # background work generally.
        model=memory_extraction_model(session),
        session=session,
        background=True,
        response_format=MEMORY_EXTRACTION_SCHEMA,
        extra_metadata={
            "branch_id": branch_id,
            "play_origin": origin,
            "source_audience": source_audience,
            "source_viewer": viewer,
            "source_chat_id": chat_id,
            "source_world_revision": catalog.get("revision") if catalog else None,
        },
    )

    try:
        if origin is not None and not matches_origin(session, origin):
            return False
        job = await job_service.create_job(task_type="llm", workflow=workflow, metadata=metadata)
        from services.job_queue import queue_manager

        await queue_manager.enqueue(job.id, task_type="llm")
        logger.info("memory_extraction_enqueued", chat_id=chat_id, job_id=job.id)
        return True
    except Exception as exc:
        logger.warning("memory_extraction_enqueue_failed", chat_id=chat_id, error=str(exc))
        return False


def parse_extraction_result(text: str) -> list[str]:
    """Parse the LLM's JSON array output into a list of memory strings."""
    if not text:
        return []
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text
        if text.endswith("```"):
            text = text[:-3]
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and isinstance(parsed.get("memories"), list):
            parsed = parsed["memories"]
        if isinstance(parsed, list):
            result = []
            for item in parsed:
                content = item.get("content") if isinstance(item, dict) else item
                if isinstance(content, str) and content.strip():
                    result.append(content.strip())
            return result
    except json.JSONDecodeError:
        pass
    return []


def _normalize_memory_text(text: str) -> str:
    """Case- and whitespace-insensitive form of a memory, for exact dedup.

    The extractor is an LLM, so the same fact comes back with different casing
    and line breaks between runs. Normalising both is what makes exact matching
    actually catch regeneration instead of only catching byte-identical output.
    """
    return " ".join(str(text or "").split()).strip().casefold()


def _existing_normalized_contents(
    session: Session,
    character_id: str,
    *,
    timeline_id: str | None = None,
    viewer: str | None = None,
    catalog: dict | None = None,
) -> set[str]:
    """Normalised, visible memory content for exact deduplication."""
    stmt = select(CharacterMemory).where(CharacterMemory.character_id == character_id)
    if timeline_id:
        from services.timeline_service import timeline_ancestry_ceilings, timeline_visibility_clause

        ceilings = timeline_ancestry_ceilings(session, timeline_id)
        stmt = stmt.where(timeline_visibility_clause(CharacterMemory, ceilings))
    return {
        _normalize_memory_text(memory.content)
        for memory in session.exec(stmt).all()
        if memory.content and _memory_visible_to(memory, viewer=viewer, catalog=catalog)
    }


def _near_duplicate_ids(
    session: Session,
    character_id: str,
    embedding: list[float],
    *,
    timeline_id: str | None = None,
    viewer: str | None = None,
    catalog: dict | None = None,
) -> set[str]:
    """Visible IDs within `MEMORY_DEDUP_MAX_DISTANCE`; SQLite uses exact dedup only."""
    try:
        stmt = select(CharacterMemory, CharacterMemory.embedding.cosine_distance(embedding)).where(
            CharacterMemory.character_id == character_id,
            CharacterMemory.embedding.is_not(None),
            CharacterMemory.embedding.cosine_distance(embedding) < MEMORY_DEDUP_MAX_DISTANCE,
        )
        if timeline_id:
            from services.timeline_service import timeline_ancestry_ceilings, timeline_visibility_clause

            stmt = stmt.where(
                timeline_visibility_clause(CharacterMemory, timeline_ancestry_ceilings(session, timeline_id))
            )
        rows = session.exec(stmt.order_by(CharacterMemory.embedding.cosine_distance(embedding)).limit(20)).all()
    except Exception as exc:  # pragma: no cover - pgvector edge cases, or SQLite
        logger.warning("memory_dedup_vector_query_failed", error=str(exc))
        _rollback_if_poisoned(session)
        return set()
    return {
        memory.id
        for memory, distance in rows
        if distance is not None and _memory_visible_to(memory, viewer=viewer, catalog=catalog)
    }


def create_memories_from_extraction(
    session: Session,
    character_id: str,
    memories: list[str],
    *,
    timeline_id: str | None = None,
    commit_seq: int | None = None,
    source_kind: str | None = None,
    audience: list[str] | None = None,
    play_origin: dict | None = None,
    branch_id: str | None = None,
    source_chat_id: str | None = None,
    viewer: str | None = None,
    catalog: dict | None = None,
    commit: bool = True,
) -> int:
    """Persist extracted memories as CharacterMemory rows with embeddings.

    An embedding failure is recorded, not swallowed. It used to be a bare
    `except Exception: pass`, which committed the row with `embedding = NULL`
    and no trace: `POST /api/v2/memories/search/semantic` runs a pgvector cosine
    search that can never match NULL, so a memory written while the embedding
    model was unloaded or OOM-ing was invisible to semantic recall for the rest
    of its life with nothing anywhere saying why.

    ``audience`` is server-derived source provenance, persisted in reserved
    ``tags`` markers because CharacterMemory has no audience column. ``play_origin``
    rejects delayed results from a changed head. Set ``commit=False`` when a
    caller already owns the guarded transaction; that path only stages and flushes.

    On failure the row is still written — the memory itself is the valuable part
    and it stays visible in the keyword/list paths — and it is tagged
    ``embedding-pending`` so the gap is greppable
    (``tags @> '["embedding-pending"]'``) and re-drivable by a reindex, which
    selects on ``embedding IS NULL``. A dedicated ``embedding_error`` column
    would be better than a tag; that needs an entity column plus a migration and
    is outside this module's scope.
    """
    memories = [memory.strip() for memory in memories if isinstance(memory, str) and memory.strip()]
    if not memories:
        return 0

    if play_origin is not None:
        if not isinstance(play_origin, dict) or not play_origin.get("timeline_id"):
            return 0
        if timeline_id and timeline_id != play_origin["timeline_id"]:
            return 0
        timeline_id = timeline_id or play_origin["timeline_id"]

    source_chat = session.get(Chat, source_chat_id) if source_chat_id else None
    if source_chat is not None and source_chat.timeline_id:
        if timeline_id and timeline_id != source_chat.timeline_id:
            return 0
        timeline_id = timeline_id or source_chat.timeline_id
    if timeline_id:
        timeline = session.get(Timeline, timeline_id)
        if timeline is None:
            return 0
        if source_chat is None and timeline.chat_id:
            source_chat = session.get(Chat, timeline.chat_id)
        if source_chat is None or source_chat.timeline_id != timeline_id:
            return 0
        branch_id = resolve_effective_branch(session, source_chat.id, branch_id)
        from services.play_guard import capture_origin, matches_origin

        if play_origin is None:
            play_origin = capture_origin(session, source_chat, branch_id)
        if (
            play_origin is None
            or play_origin.get("timeline_id") != timeline_id
            or play_origin.get("branch_id") != source_chat.active_branch_id
            or not matches_origin(session, play_origin)
        ):
            return 0
        from services.timeline_service import current_head_seq

        head_seq = current_head_seq(session, timeline_id)
        if commit_seq is not None and commit_seq != head_seq:
            return 0
        commit_seq = head_seq
    elif source_chat is not None:
        branch_id = resolve_effective_branch(session, source_chat.id, branch_id)
        from services.play_guard import capture_origin, matches_origin

        if play_origin is None:
            play_origin = capture_origin(session, source_chat, branch_id)
        if play_origin is not None and (
            play_origin.get("branch_id") != source_chat.active_branch_id or not matches_origin(session, play_origin)
        ):
            return 0
    elif play_origin is not None:
        return 0

    if catalog is None and timeline_id and source_chat is not None:
        catalog = _catalog_at_chat_moment(session, source_chat)
    scoped_viewer = viewer or f"character:{character_id}"
    if (
        isinstance(scoped_viewer, str)
        and scoped_viewer.startswith("character:")
        and scoped_viewer.removeprefix("character:") != character_id
    ):
        return 0
    if not _catalog_allows_viewer(catalog, scoped_viewer):
        return 0
    if audience is not None:
        resolved_audience = _normalise_audience(audience)
        if resolved_audience is None:
            return 0
    elif source_chat is not None:
        recent = _recent_messages(
            session,
            source_chat.id,
            branch_id,
            viewer=scoped_viewer,
            catalog=catalog,
        )
        resolved_audience = _source_audience(recent, catalog=catalog)
    else:
        resolved_audience = None
    if (timeline_id or source_chat_id or viewer is not None) and resolved_audience is None:
        return 0
    if resolved_audience is not None:
        from services.world_knowledge import allows

        characters = _catalog_ids(catalog, "characters")
        if characters is not None and any(
            key.startswith("character:") and key.removeprefix("character:") not in characters
            for key in resolved_audience
        ):
            return 0
        if not resolved_audience or not allows(resolved_audience, scoped_viewer):
            return 0

    from services.embedding_service import get_embedding_service

    emb_svc = get_embedding_service()

    # Drop anything the character already has, BEFORE paying for embeddings.
    #
    # There was no dedup at all, and the extraction hook fires for more than real
    # replies: `generate_swipe` and `regenerate_reply` both default to
    # `type_="chat_reply"`, and the idle simulator fires one for a turn the user
    # never wrote. `should_extract_memories` counts only USER messages, so a
    # swipe leaves the count unchanged and re-opens the gate. Regenerating a reply
    # therefore re-ran extraction over a near-identical 20-message window and
    # inserted a second copy of the same 1-5 memories, permanently.
    #
    # That is not just table bloat. Duplicates are mutual nearest neighbours, so
    # a fixed top-N retrieval returned the same copies for *every* query — the
    # memory store's effective capacity was a handful of entries no matter how
    # many turns had passed.
    #
    # Two passes, cheapest first: an exact normalised-content match catches the
    # common regeneration case with no vector maths at all, and the embedding
    # comparison only runs on what survives.
    existing_contents = _existing_normalized_contents(
        session,
        character_id,
        timeline_id=timeline_id,
        viewer=scoped_viewer if resolved_audience is not None else None,
        catalog=catalog,
    )
    candidates = [m for m in memories if _normalize_memory_text(m) not in existing_contents]
    # Also dedup within this batch: the extractor can return the same fact twice.
    seen_in_batch: set[str] = set()
    deduped: list[str] = []
    for content in candidates:
        key = _normalize_memory_text(content)
        if key in seen_in_batch:
            continue
        seen_in_batch.add(key)
        deduped.append(content)

    duplicate_count = len(memories) - len(deduped)
    if duplicate_count:
        logger.info(
            "memory_extraction_duplicates_dropped",
            character_id=character_id,
            dropped=duplicate_count,
            kept=len(deduped),
        )
    if not deduped:
        return 0
    memories = deduped

    # One batched forward pass, not one per memory. The batched API already
    # exists and `rag_pipeline` already uses it; the per-item loop made this the
    # only embedding call site in the app that did N forward passes for N
    # memories, on a caller that runs on the event loop.
    #
    # A batch failure falls back to per-item so one un-embeddable memory does not
    # cost the other four their vectors — the same shape `rag_pipeline` uses, and
    # the same reason the docstring above cares about NULL vectors.
    # `errors` is kept per index so a NULL vector is still attributable to a
    # specific memory and a specific reason in the log.
    embeddings: list[list[float] | None] = [None] * len(memories)
    errors: list[Exception | None] = [None] * len(memories)
    try:
        batch = emb_svc.generate_embeddings(list(memories))
        if len(batch) == len(memories):
            embeddings = list(batch)
        else:
            raise ValueError(f"generate_embeddings returned {len(batch)} vectors for {len(memories)} memories")
    except Exception as exc:
        logger.warning(
            "memory_extraction_embedding_batch_failed",
            character_id=character_id,
            count=len(memories),
            error=str(exc),
        )
        for index, content in enumerate(memories):
            try:
                embeddings[index] = emb_svc.generate_embedding(content)
                errors[index] = None
            except Exception as item_exc:
                errors[index] = item_exc

    pending_rows: list[CharacterMemory] = []
    created = 0
    embedding_failures = 0
    near_duplicates = 0
    for content, embedding, error in zip(memories, embeddings, errors, strict=True):
        # Second dedup pass, now that vectors exist: the extractor can restate
        # something the character has under slightly different wording, which the
        # normalised exact match cannot see. Skipped when this memory has no
        # vector (it failed to embed), and when the store is SQLite.
        if embedding is not None and commit:
            if _near_duplicate_ids(
                session,
                character_id,
                embedding,
                timeline_id=timeline_id,
                viewer=scoped_viewer if resolved_audience is not None else None,
                catalog=catalog,
            ):
                near_duplicates += 1
                logger.info(
                    "memory_extraction_near_duplicate_dropped",
                    character_id=character_id,
                    content_preview=content[:60],
                )
                continue
        now = datetime.now(timezone.utc)
        tags = ["auto-extracted"]
        if resolved_audience is not None:
            tags.extend(f"{MEMORY_AUDIENCE_TAG_PREFIX}{key}" for key in resolved_audience)
            if not resolved_audience:
                tags.append(MEMORY_AUDIENCE_TAG_PREFIX)
        mem = CharacterMemory(
            character_id=character_id,
            content=content,
            tags=tags,
            importance=5,
            timeline_id=timeline_id,
            commit_seq=commit_seq,
            source_kind=source_kind or ("turn" if timeline_id else "canon"),
            created_at=now,
            updated_at=now,
        )
        if embedding is None:
            embedding_failures += 1
            mem.tags = [*mem.tags, EMBEDDING_PENDING_TAG]
            logger.warning(
                "memory_extraction_embedding_failed",
                character_id=character_id,
                content_preview=content[:60],
                error=str(error) if error is not None else "no vector returned",
            )
        else:
            mem.embedding = embedding
        pending_rows.append(mem)
        created += 1

    if created == 0:
        return 0
    if play_origin is not None:
        from services.play_guard import matches_origin

        if not matches_origin(session, play_origin):
            return 0
    if source_chat is not None:
        live_branch = session.exec(select(Chat.active_branch_id).where(Chat.id == source_chat.id)).first()
        if live_branch != branch_id:
            return 0

    if not commit:
        session.add_all(pending_rows)
        session.flush()
        return created

    savepoint = session.begin_nested()
    try:
        session.add_all(pending_rows)
        session.flush()
        if play_origin is not None and not matches_origin(session, play_origin):
            savepoint.rollback()
            return 0
        if source_chat is not None:
            live_branch = session.exec(select(Chat.active_branch_id).where(Chat.id == source_chat.id)).first()
            if live_branch != branch_id:
                savepoint.rollback()
                return 0
        savepoint.commit()
    except Exception:
        if savepoint.is_active:
            savepoint.rollback()
        raise
    session.commit()
    logger.info(
        "memories_auto_created",
        character_id=character_id,
        count=created,
        exact_duplicates_dropped=duplicate_count,
        near_duplicates_dropped=near_duplicates,
        embedding_failures=embedding_failures,
    )
    return created
