"""Dynamic Multi-Embedding Space manager, Hybrid RRF search, and CPU Reranker pipeline.

Supports multiple simultaneous embedding spaces at each model's full native dimension
(e.g. `gemini/gemini-embedding-2` at 3072-dim via OmniRoute alongside `BAAI/bge-small-en-v1.5`
at 384-dim on local CPU), with 1-click active space switching, background index rebuilds,
automatic graceful fallback on remote quota/network errors, and CPU CrossEncoder reranking.
"""

from __future__ import annotations

import hashlib
import math
import threading
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func
from sqlmodel import Session, select

from core.pipeline_limits import RAG_EPISODE_TOP, RAG_KEYWORD_CANDIDATES, RAG_RRF_TOP, RAG_VECTOR_CANDIDATES

from core.entities import (
    Chat,
    CharacterMemory,
    EmbeddingSpace,
    EmbeddingVector,
    LorebookEntry,
    Message,
    MessageRole,
    Timeline,
    TimelineEpisode,
)
from infrastructure.logging import get_logger
from services.embedding_service import get_embedding_service
from services.reranker_service import get_reranker_service, reranker_config

logger = get_logger("rag_spaces_service")


def _catalog_ids(catalog: dict | None, key: str) -> set[str] | None:
    if catalog is None:
        return None
    if not isinstance(catalog, dict):
        return set()
    if key not in catalog:
        return None
    rows = catalog.get(key)
    return set(rows) if isinstance(rows, dict) else set()


def _catalog_allows_viewer(catalog: dict | None, viewer: str | None) -> bool:
    if viewer is None or viewer in ("director", "persona", "public"):
        return True
    if not isinstance(viewer, str) or not viewer.startswith("character:"):
        return False
    if catalog is not None and "characters" not in catalog:
        return False
    characters = _catalog_ids(catalog, "characters")
    return characters is None or viewer.removeprefix("character:") in characters


def _validated_audience(audience, catalog: dict | None) -> list[str] | None:
    if not isinstance(audience, (list, tuple, set)):
        return None
    characters = _catalog_ids(catalog, "characters")
    result: list[str] = []
    for key in audience:
        if not isinstance(key, str):
            return None
        key = key.strip()
        if key in ("public", "persona"):
            pass
        elif key.startswith("character:") and key.removeprefix("character:"):
            if catalog is not None and characters is None:
                return None
            if characters is not None and key.removeprefix("character:") not in characters:
                return None
        else:
            return None
        if key not in result:
            result.append(key)
    return result


def _message_excluded_from_summary(message: Message) -> bool:
    meta = message.message_metadata if isinstance(message.message_metadata, dict) else {}
    return bool(
        meta.get("book_only")
        or meta.get("skip_state_update")
        or meta.get("needs_review")
        or meta.get("rejected")
        or meta.get("world_disposition") in ("superseded", "needs_review")
    )


def _legacy_episode_is_safe(
    session: Session,
    episode: TimelineEpisode,
    *,
    viewer: str,
    timeline_id: str | None,
    catalog: dict | None,
) -> bool:
    """Legacy summaries have no occurrence scope; admit only verifiably public source history."""
    from services.world_knowledge import allows, message_audience

    active_timeline = session.get(Timeline, timeline_id) if timeline_id else None
    if active_timeline is not None and active_timeline.forked_from_timeline_id:
        return False
    chat = session.get(Chat, episode.chat_id)
    if chat is None or chat.active_branch_id is not None:
        return False
    source_timeline_id = episode.timeline_id or chat.timeline_id
    source_timeline = session.get(Timeline, source_timeline_id) if source_timeline_id else None
    if source_timeline is not None and source_timeline.forked_from_timeline_id:
        return False

    from services.chat_utils import history_at_head

    characters = _catalog_ids(catalog, "characters")
    offset = 0
    turn = 0
    verified = 0
    page_size = 256
    while turn < episode.turn_end:
        page = history_at_head(
            session,
            chat,
            branch_id=None,
            viewer="director",
            limit=page_size,
            offset=offset,
            tail=False,
        )
        if not page:
            break
        offset += len(page)
        for message in page:
            if message.role not in (MessageRole.USER, MessageRole.CHAR):
                continue
            turn += 1
            if turn < episode.turn_start:
                continue
            if turn > episode.turn_end:
                break
            if _message_excluded_from_summary(message):
                return False
            try:
                audience = message_audience(message)
            except (AttributeError, TypeError):
                return False
            if not allows(audience, viewer):
                return False
            if characters is not None and (
                message.character_id is not None
                and message.character_id not in characters
                or any(
                    key.startswith("character:") and key.removeprefix("character:") not in characters
                    for key in audience
                )
            ):
                return False
            verified += 1
        if len(page) < page_size:
            break
    return verified == max(0, episode.turn_end - episode.turn_start + 1) and verified > 0


def _episode_visible_to(
    session: Session,
    episode: TimelineEpisode,
    *,
    viewer: str | None,
    catalog: dict | None,
    timeline_id: str | None,
) -> bool:
    if catalog is not None and (not isinstance(catalog, dict) or "characters" not in catalog):
        return False
    if catalog and catalog.get("world_id") and episode.world_id and episode.world_id != catalog["world_id"]:
        return False
    active_timeline = session.get(Timeline, timeline_id) if timeline_id else None
    if (
        viewer is not None
        and active_timeline is not None
        and active_timeline.forked_from_timeline_id
        and episode.timeline_id is not None
        and episode.commit_seq is None
    ):
        return False
    if episode.audience is not None and catalog is not None and _validated_audience(episode.audience, catalog) is None:
        return False
    if episode.audience is None:
        if viewer is None:
            return catalog is None
        return _legacy_episode_is_safe(
            session,
            episode,
            viewer=viewer,
            timeline_id=timeline_id,
            catalog=catalog,
        )
    if viewer is None:
        return True
    if viewer == "director":
        return True
    if not _catalog_allows_viewer(catalog, viewer):
        return False
    audience = _validated_audience(episode.audience, catalog)
    if audience is None:
        return False
    from services.world_knowledge import allows

    return allows(audience, viewer)


# In-memory live progress tracker for background index rebuilds (keyed by space_id)
_REBUILD_PROGRESS: dict[str, dict[str, Any]] = {}
_REBUILD_LOCK = threading.Lock()

# Query-path timeout, bounded retries, and cooldown circuit breaker so a flaky
# remote embedding provider recovers on transient hiccups, avoids stalling chat
# routes, and gracefully falls back to the configured local standby space.
QUERY_EMBED_TIMEOUT_SECONDS = 3.0
QUERY_EMBED_MAX_RETRIES = 1
QUERY_EMBED_RETRY_BASE_DELAY = 0.2
_PRIMARY_COOLDOWN_SECONDS = 120.0
_SPACE_COOLDOWN_UNTIL: dict[str, float] = {}
_SPACE_COOLDOWN_LOCK = threading.Lock()


def _is_space_in_cooldown(space_id: str) -> bool:
    with _SPACE_COOLDOWN_LOCK:
        until = _SPACE_COOLDOWN_UNTIL.get(space_id)
        if until is None:
            return False
        if time.monotonic() >= until:
            _SPACE_COOLDOWN_UNTIL.pop(space_id, None)
            return False
        return True


def _mark_space_failed(space_id: str) -> None:
    with _SPACE_COOLDOWN_LOCK:
        _SPACE_COOLDOWN_UNTIL[space_id] = time.monotonic() + _PRIMARY_COOLDOWN_SECONDS


def _clear_space_cooldown(space_id: str) -> None:
    with _SPACE_COOLDOWN_LOCK:
        _SPACE_COOLDOWN_UNTIL.pop(space_id, None)


def _content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:24]


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (na * nb)


def get_rebuild_progress(space_id: str) -> dict[str, Any]:
    with _REBUILD_LOCK:
        return dict(_REBUILD_PROGRESS.get(space_id) or {"status": "idle", "processed": 0, "total": 0, "failed": 0})


def get_active_and_fallback_spaces(session: Session) -> tuple[EmbeddingSpace | None, EmbeddingSpace | None]:
    spaces = list(session.exec(select(EmbeddingSpace)).all())
    active = next((s for s in spaces if s.is_active), None)
    fallback = next((s for s in spaces if s.is_fallback and (active is None or s.id != active.id)), None)
    return active, fallback


def _embed_query_with_fallback(
    session: Session,
    query: str,
    *,
    preferred_space_id: str | None = None,
) -> tuple[EmbeddingSpace | None, list[float] | None, bool]:
    """Embed `query` using the active space with bounded retries, falling back to the standby space on failure.

    Returns `(used_space, query_vector, used_fallback)`.
    """
    emb_svc = get_embedding_service()
    if preferred_space_id:
        primary = session.get(EmbeddingSpace, preferred_space_id)
        _, fallback = get_active_and_fallback_spaces(session)
        if fallback is not None and primary is not None and fallback.id == primary.id:
            fallback = None
    else:
        primary, fallback = get_active_and_fallback_spaces(session)

    if primary is not None and primary.vector_count > 0:
        if _is_space_in_cooldown(primary.id):
            logger.debug("primary_embedding_space_in_cooldown_skipping", space_id=primary.id)
        else:
            try:
                vecs = emb_svc.embed_for_space(
                    session,
                    primary,
                    [query],
                    timeout=QUERY_EMBED_TIMEOUT_SECONDS,
                    max_retries=QUERY_EMBED_MAX_RETRIES,
                    retry_base_delay=QUERY_EMBED_RETRY_BASE_DELAY,
                )
                if vecs and vecs[0]:
                    _clear_space_cooldown(primary.id)
                    return primary, vecs[0], False
            except Exception as exc:
                _mark_space_failed(primary.id)
                logger.warning(
                    "primary_embedding_space_failed_falling_back",
                    space_id=primary.id,
                    fallback_space_id=fallback.id if fallback is not None else None,
                    cooldown_seconds=_PRIMARY_COOLDOWN_SECONDS,
                    retries=QUERY_EMBED_MAX_RETRIES,
                    error=str(exc),
                )

    if fallback is not None and fallback.vector_count > 0:
        try:
            vecs = emb_svc.embed_for_space(
                session,
                fallback,
                [query],
                timeout=QUERY_EMBED_TIMEOUT_SECONDS,
            )
            if vecs and vecs[0]:
                return fallback, vecs[0], True
        except Exception as exc:
            logger.warning(
                "fallback_embedding_space_failed",
                space_id=fallback.id,
                error=str(exc),
            )
    return None, None, False


def _vector_search_entity_ids(
    session: Session,
    *,
    space_id: str,
    entity_type: str,
    query_vec: list[float],
    candidate_ids: set[str] | None = None,
    limit: int = 20,
) -> list[tuple[str, float]]:
    """Return `[(entity_id, cosine_similarity), ...]` ordered highest similarity first."""
    bind = getattr(session, "bind", None)
    is_pg = bool(bind and getattr(bind, "dialect", None) and bind.dialect.name == "postgresql")

    if is_pg:
        stmt = select(
            EmbeddingVector.entity_id,
            (1.0 - EmbeddingVector.embedding.cosine_distance(query_vec)).label("sim"),
        ).where(
            EmbeddingVector.space_id == space_id,
            EmbeddingVector.entity_type == entity_type,
            EmbeddingVector.embedding.is_not(None),
            EmbeddingVector.dimensions == len(query_vec),
        )
        if candidate_ids is not None:
            if not candidate_ids:
                return []
            stmt = stmt.where(EmbeddingVector.entity_id.in_(list(candidate_ids)))
        stmt = stmt.order_by(EmbeddingVector.embedding.cosine_distance(query_vec)).limit(limit)
        rows = session.exec(stmt).all()
        return [(str(eid), float(sim or 0.0)) for eid, sim in rows]

    # SQLite fallback for unit tests
    stmt = select(EmbeddingVector).where(
        EmbeddingVector.space_id == space_id,
        EmbeddingVector.entity_type == entity_type,
        EmbeddingVector.dimensions == len(query_vec),
    )
    if candidate_ids is not None:
        if not candidate_ids:
            return []
        stmt = stmt.where(EmbeddingVector.entity_id.in_(list(candidate_ids)))
    rows = list(session.exec(stmt).all())
    scored: list[tuple[str, float]] = []
    for row in rows:
        vec = row.embedding
        if isinstance(vec, list) and len(vec) == len(query_vec):
            scored.append((row.entity_id, _cosine_similarity(query_vec, vec)))
    scored.sort(key=lambda pair: pair[1], reverse=True)
    return scored[:limit]


def _keyword_score_texts(query: str, items: dict[str, str]) -> list[tuple[str, float]]:
    """Fast token-overlap BM25-style lexical ranking for Hybrid RRF fusion."""
    q_tokens = {tok.lower() for tok in query.replace(",", " ").replace(".", " ").split() if len(tok) >= 3}
    if not q_tokens:
        return []
    scored: list[tuple[str, float]] = []
    for eid, body in items.items():
        low = (body or "").lower()
        hits = sum(1 for tok in q_tokens if tok in low)
        if hits > 0:
            scored.append((eid, float(hits) / len(q_tokens)))
    scored.sort(key=lambda pair: pair[1], reverse=True)
    return scored


def _rrf_fuse(
    vec_ranked: list[tuple[str, float]],
    kw_ranked: list[tuple[str, float]],
    *,
    k: int = 60,
    limit: int = 15,
) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion combining dense vector rank and lexical keyword rank."""
    scores: dict[str, float] = {}
    for rank, (eid, _sim) in enumerate(vec_ranked, 1):
        scores[eid] = scores.get(eid, 0.0) + 1.0 / (k + rank)
    for rank, (eid, _kw) in enumerate(kw_ranked, 1):
        scores[eid] = scores.get(eid, 0.0) + 1.0 / (k + rank)
    fused = sorted(scores.items(), key=lambda pair: pair[1], reverse=True)
    return fused[:limit]


def hybrid_rerank_lorebook_entries(
    session: Session,
    lorebook_ids: list[str],
    query: str,
    *,
    limit: int = 6,
    space_id: str | None = None,
    skip_reranker: bool = False,
    timeline_id: str | None = None,
    viewer: str | None = None,
    catalog: dict | None = None,
) -> tuple[list[LorebookEntry], dict[str, Any]]:
    """Hybrid RRF (pgvector active space + keyword) -> CPU CrossEncoder rerank for Lorebook entries."""
    if not lorebook_ids or not (query or "").strip() or not _catalog_allows_viewer(catalog, viewer):
        return [], {"used_space": None, "used_fallback": False, "reranked": False}
    if catalog is not None and (
        not isinstance(catalog, dict) or "lorebooks" not in catalog or "lorebook_entries" not in catalog
    ):
        return [], {"used_space": None, "used_fallback": False, "reranked": False}

    catalog_lorebooks = _catalog_ids(catalog, "lorebooks")
    if catalog_lorebooks is not None:
        lorebook_ids = [lorebook_id for lorebook_id in lorebook_ids if lorebook_id in catalog_lorebooks]
        if not lorebook_ids:
            return [], {"used_space": None, "used_fallback": False, "reranked": False}
    catalog_entry_ids = _catalog_ids(catalog, "lorebook_entries")
    if catalog_entry_ids is not None and not catalog_entry_ids:
        return [], {"used_space": None, "used_fallback": False, "reranked": False}

    from services.timeline_service import timeline_ancestry_ceilings, timeline_visibility_clause

    _ceilings = timeline_ancestry_ceilings(session, timeline_id) if timeline_id else None
    entries_stmt = select(LorebookEntry).where(
        LorebookEntry.lorebook_id.in_(lorebook_ids),
        LorebookEntry.enabled.is_(True),
        timeline_visibility_clause(LorebookEntry, _ceilings),
    )
    if catalog_entry_ids is not None:
        entries_stmt = entries_stmt.where(LorebookEntry.id.in_(catalog_entry_ids))
    all_entries = list(session.exec(entries_stmt).all())
    if not all_entries:
        return [], {"used_space": None, "used_fallback": False, "reranked": False}

    # Always-on / constant keyless entries are preserved separately
    always_on: list[LorebookEntry] = []
    searchable: list[LorebookEntry] = []
    for e in all_entries:
        if getattr(e, "always_on", False) or not (e.keys or []):
            always_on.append(e)
        else:
            searchable.append(e)

    by_id = {e.id: e for e in searchable}
    used_space, q_vec, used_fallback = _embed_query_with_fallback(session, query, preferred_space_id=space_id)

    vec_ranked: list[tuple[str, float]] = []
    if used_space is not None and q_vec is not None and by_id:
        vec_ranked = _vector_search_entity_ids(
            session,
            space_id=used_space.id,
            entity_type="lorebook_entry",
            query_vec=q_vec,
            candidate_ids=set(by_id.keys()),
            limit=RAG_VECTOR_CANDIDATES,
        )

    text_map = {eid: f"{' '.join(e.keys or [])} {e.content or ''}".strip() for eid, e in by_id.items()}
    kw_ranked = _keyword_score_texts(query, text_map)[:RAG_VECTOR_CANDIDATES]

    fused = _rrf_fuse(vec_ranked, kw_ranked, limit=RAG_KEYWORD_CANDIDATES)
    candidates = [by_id[eid] for eid, _ in fused if eid in by_id]

    rerank_meta = reranker_config()
    eff_limit = max(1, limit - min(len(always_on), 2))
    if skip_reranker:
        reranked_pairs = [(e, 0.0) for e in candidates[:eff_limit]]
    else:
        reranked_pairs = get_reranker_service().rerank(
            query,
            candidates,
            text_fn=lambda e: f"{' '.join(e.keys or [])}: {e.content or ''}",
            limit=eff_limit,
        )
    chosen = list(always_on[:2]) + [e for e, _sc in reranked_pairs]
    # Deduplicate preserving order
    seen: set[str] = set()
    final: list[LorebookEntry] = []
    for e in chosen:
        if e.id not in seen:
            seen.add(e.id)
            final.append(e)

    meta = {
        "used_space": used_space.id if used_space else None,
        "used_fallback": used_fallback,
        "reranked": bool(rerank_meta["enabled"] and candidates),
        "reranker_model": rerank_meta["model"] if rerank_meta["enabled"] else None,
        "vector_hits": len(vec_ranked),
        "keyword_hits": len(kw_ranked),
        "scores": {e.id: round(sc, 4) for e, sc in reranked_pairs},
    }
    return final[:limit], meta


def hybrid_rerank_episodes(
    session: Session,
    *,
    chat_id: str | None = None,
    timeline_id: str | None = None,
    query: str,
    limit: int = 3,
    viewer: str | None = None,
    catalog: dict | None = None,
) -> list[TimelineEpisode]:
    """Retrieve the most relevant past TimelineEpisodes using active embedding space + CPU reranker."""
    if not (query or "").strip() or limit <= 0 or not _catalog_allows_viewer(catalog, viewer):
        return []
    stmt = select(TimelineEpisode)
    active_timeline_id = timeline_id
    chat_owner = session.get(Chat, chat_id) if chat_id else None
    if not active_timeline_id and chat_owner:
        active_timeline_id = chat_owner.timeline_id
    if viewer is not None and active_timeline_id is None and chat_owner and chat_owner.active_branch_id is not None:
        return []
    if active_timeline_id:
        from sqlalchemy import and_, or_

        from services.timeline_service import timeline_ancestry_ceilings, timeline_visibility_clause

        _ep_ceilings = timeline_ancestry_ceilings(session, active_timeline_id)
        stmt = stmt.where(timeline_visibility_clause(TimelineEpisode, _ep_ceilings))
        if chat_id:
            scoped = [TimelineEpisode.timeline_id.in_(list(_ep_ceilings))]
            scoped.append(and_(TimelineEpisode.timeline_id.is_(None), TimelineEpisode.chat_id == chat_id))
            stmt = stmt.where(or_(*scoped))
        else:
            stmt = stmt.where(TimelineEpisode.timeline_id.in_(list(_ep_ceilings)))
    elif chat_id:
        stmt = stmt.where(TimelineEpisode.chat_id == chat_id)
    else:
        return []
    episodes = list(session.exec(stmt.order_by(TimelineEpisode.turn_start.asc(), TimelineEpisode.id)).all())
    episodes = [
        episode
        for episode in episodes
        if _episode_visible_to(
            session,
            episode,
            viewer=viewer,
            catalog=catalog,
            timeline_id=active_timeline_id,
        )
    ]
    if not episodes:
        return []
    if len(episodes) <= limit:
        return episodes

    by_id = {ep.id: ep for ep in episodes}
    used_space, q_vec, _ = _embed_query_with_fallback(session, query)
    vec_ranked: list[tuple[str, float]] = []
    if used_space is not None and q_vec is not None:
        vec_ranked = _vector_search_entity_ids(
            session,
            space_id=used_space.id,
            entity_type="timeline_episode",
            query_vec=q_vec,
            candidate_ids=set(by_id.keys()),
            limit=RAG_RRF_TOP,
        )
    kw_ranked = _keyword_score_texts(query, {eid: ep.summary for eid, ep in by_id.items()})[:RAG_RRF_TOP]
    fused = _rrf_fuse(vec_ranked, kw_ranked, limit=RAG_EPISODE_TOP)
    candidates = [by_id[eid] for eid, _ in fused if eid in by_id]
    if not candidates:
        # No vector/keyword signal at all: recency is the only sane pick.
        return episodes[-limit:]
    reranked = get_reranker_service().rerank(
        query,
        candidates,
        text_fn=lambda ep: ep.summary,
        limit=limit,
    )
    # Empty here means every candidate scored below the reranker cutoff —
    # returning recency anyway would defeat the cutoff (audit S-B6).
    return [ep for ep, _ in reranked]


def upsert_entity_embedding(
    session: Session,
    *,
    space: EmbeddingSpace,
    entity_type: str,
    entity_id: str,
    text: str,
    vector: list[float],
) -> None:
    now = datetime.now(timezone.utc)
    chash = _content_hash(text)
    existing = session.exec(
        select(EmbeddingVector).where(
            EmbeddingVector.space_id == space.id,
            EmbeddingVector.entity_type == entity_type,
            EmbeddingVector.entity_id == entity_id,
        )
    ).first()
    if existing is not None:
        existing.embedding = vector
        existing.dimensions = len(vector)
        existing.content_hash = chash
        existing.updated_at = now
        session.add(existing)
    else:
        session.add(
            EmbeddingVector(
                space_id=space.id,
                entity_type=entity_type,
                entity_id=entity_id,
                dimensions=len(vector),
                embedding=vector,
                content_hash=chash,
                updated_at=now,
            )
        )


def embed_entity_into_active_spaces(
    session: Session,
    *,
    entity_type: str,
    entity_id: str,
    text: str,
) -> int:
    """Embed a single newly created LorebookEntry, CharacterMemory, or TimelineEpisode into active & fallback spaces."""
    if not (text or "").strip():
        return 0
    active, fallback = get_active_and_fallback_spaces(session)
    targets = [s for s in (active, fallback) if s is not None]
    if not targets:
        return 0
    emb_svc = get_embedding_service()
    written = 0
    for sp in targets:
        try:
            vecs = emb_svc.embed_for_space(session, sp, [text])
            if vecs and vecs[0]:
                upsert_entity_embedding(
                    session,
                    space=sp,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    text=text,
                    vector=vecs[0],
                )
                if not sp.dimensions:
                    sp.dimensions = len(vecs[0])
                sp.vector_count = int(
                    session.exec(select(func.count(EmbeddingVector.id)).where(EmbeddingVector.space_id == sp.id)).one()
                    or 0
                )
                sp.status = "ready"
                sp.updated_at = datetime.now(timezone.utc)
                session.add(sp)
                written += 1
        except Exception as exc:
            # Roll back before touching the session for the next space: a
            # failed flush leaves it poisoned, and the next space's writes
            # (or the final commit) would fail with it (audit S-B3).
            try:
                session.rollback()
            except Exception:
                pass
            logger.warning("embed_entity_space_failed", space_id=sp.id, entity_type=entity_type, error=str(exc))
    if written:
        try:
            session.commit()
        except Exception as exc:
            try:
                session.rollback()
            except Exception:
                pass
            logger.warning("embed_entity_commit_failed", entity_type=entity_type, entity_id=entity_id, error=str(exc))
            return 0
    return written


def rebuild_embedding_space(session: Session, space_id: str, *, force: bool = True) -> dict[str, Any]:
    """Rebuild all vectors (lorebook entries, character memories, timeline episodes) for `space_id`."""
    space = session.get(EmbeddingSpace, space_id)
    if space is None:
        raise ValueError(f"Embedding space '{space_id}' not found")

    entries = list(session.exec(select(LorebookEntry)).all())
    memories = list(session.exec(select(CharacterMemory)).all())
    episodes = list(session.exec(select(TimelineEpisode)).all())

    items: list[tuple[str, str, str]] = []
    for e in entries:
        txt = f"{' '.join(e.keys or [])} {e.content or ''}".strip()
        if txt:
            items.append(("lorebook_entry", e.id, txt))
    for m in memories:
        txt = (m.content or "").strip()
        if txt:
            items.append(("character_memory", m.id, txt))
    for ep in episodes:
        txt = (ep.summary or "").strip()
        if txt:
            items.append(("timeline_episode", ep.id, txt))

    total = len(items)
    now = datetime.now(timezone.utc)
    space.status = "building"
    space.last_error = None
    space.updated_at = now
    session.add(space)
    session.commit()

    with _REBUILD_LOCK:
        _REBUILD_PROGRESS[space_id] = {"status": "building", "processed": 0, "total": total, "failed": 0}

    emb_svc = get_embedding_service()
    processed = 0
    failed = 0
    detected_dim: int | None = space.dimensions

    try:
        batch_size = 12
        for i in range(0, total, batch_size):
            chunk = items[i : i + batch_size]
            texts = [c[2] for c in chunk]
            try:
                vecs = emb_svc.embed_for_space(session, space, texts)
                if len(vecs) != len(chunk):
                    raise RuntimeError(f"Expected {len(chunk)} vectors, got {len(vecs)}")
                for (etype, eid, txt), vec in zip(chunk, vecs):
                    detected_dim = len(vec)
                    upsert_entity_embedding(
                        session,
                        space=space,
                        entity_type=etype,
                        entity_id=eid,
                        text=txt,
                        vector=vec,
                    )
                    processed += 1
                session.commit()
            except Exception as exc:
                session.rollback()
                failed += len(chunk)
                space.last_error = str(exc)[:400]
                logger.warning("embedding_space_batch_failed", space_id=space_id, error=str(exc))
            with _REBUILD_LOCK:
                _REBUILD_PROGRESS[space_id] = {
                    "status": "building",
                    "processed": processed,
                    "total": total,
                    "failed": failed,
                }

        count_after = int(
            session.exec(select(func.count(EmbeddingVector.id)).where(EmbeddingVector.space_id == space_id)).one() or 0
        )
        space.dimensions = detected_dim or space.dimensions
        space.vector_count = count_after
        # "partial" when some entries failed (audit S-B5): the old ternary
        # reported "ready" whenever anything processed, hiding failures.
        if failed == 0:
            space.status = "ready" if (count_after > 0 or total == 0) else "error"
        elif processed == 0 and total > 0:
            space.status = "error"
        else:
            space.status = "partial"
        space.last_built_at = datetime.now(timezone.utc)
        space.updated_at = datetime.now(timezone.utc)
        session.add(space)
        session.commit()
        with _REBUILD_LOCK:
            _REBUILD_PROGRESS[space_id] = {
                "status": space.status,
                "processed": processed,
                "total": total,
                "failed": failed,
                "dimensions": space.dimensions,
            }
        return {
            "space_id": space_id,
            "status": space.status,
            "dimensions": space.dimensions,
            "processed": processed,
            "total": total,
            "failed": failed,
            "vector_count": count_after,
            "last_error": space.last_error,
        }
    except Exception as exc:
        # Roll back first: the inner per-entry handler may have left the
        # session in a failed state, and committing the error row on a
        # poisoned session would fail too (audit S-B5).
        try:
            session.rollback()
        except Exception:
            pass
        space.status = "error"
        space.last_error = str(exc)[:400]
        space.updated_at = datetime.now(timezone.utc)
        session.add(space)
        session.commit()
        with _REBUILD_LOCK:
            _REBUILD_PROGRESS[space_id] = {
                "status": "error",
                "processed": processed,
                "total": total,
                "failed": total - processed,
                "error": str(exc)[:250],
            }
        raise


def test_retrieval_pipeline(
    session: Session,
    *,
    query: str,
    world_id: str | None = None,
    space_id: str | None = None,
    limit: int = 6,
) -> dict[str, Any]:
    """Live Retrieval Tester for `/llm-studio`: shows active/fallback space, hybrid hits, and reranked scores."""
    from core.entities import Lorebook

    lb_stmt = select(Lorebook.id)
    if world_id:
        lb_stmt = lb_stmt.where(Lorebook.world_id == world_id)
    lorebook_ids = list(session.exec(lb_stmt).all())
    entries, meta = hybrid_rerank_lorebook_entries(
        session,
        lorebook_ids,
        query,
        limit=limit,
        space_id=space_id,
    )
    scores = meta.get("scores") or {}
    return {
        "query": query,
        "meta": meta,
        "results": [
            {
                "id": e.id,
                "lorebook_id": e.lorebook_id,
                "keys": e.keys or [],
                "category": e.category,
                "always_on": bool(getattr(e, "always_on", False)),
                "rerank_score": scores.get(e.id),
                "content": (e.content or "")[:400],
            }
            for e in entries
        ],
    }
