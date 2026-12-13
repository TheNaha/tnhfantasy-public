"""RAG & Embeddings Studio API routes (`/api/v2/rag-studio`).

Manages dynamic multi-model embedding spaces (remote OpenAI-compatible like OmniRoute
Gemini Embedding 2 + local CPU models like BGE Small), live index rebuilds, CPU
Cross-Encoder reranker configuration, and a Live Retrieval Tester.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends
from pydantic import BaseModel
from sqlmodel import Session, select

import config as app_config
from api.deps import get_session
from core.entities import (
    CharacterMemory,
    EmbeddingSpace,
    EmbeddingVector,
    LorebookEntry,
    Provider,
    TimelineEpisode,
    World,
)
from core.exceptions import NotFoundError, ValidationError
from infrastructure.database import get_session_sync
from services.embedding_service import get_embedding_service
from services.rag_spaces_service import (
    get_rebuild_progress,
    rebuild_embedding_space,
    test_retrieval_pipeline,
)
from services.reranker_service import AVAILABLE_CPU_RERANKERS, reranker_config

router = APIRouter()


class CreateEmbeddingSpaceRequest(BaseModel):
    id: str | None = None
    name: str
    backend: str = "openai_compatible"  # "openai_compatible" | "local_sentence_transformers"
    provider_id: str | None = None
    model_name: str
    probe: bool = True


class ActivateSpaceRequest(BaseModel):
    role: str = "active"  # "active" | "fallback"


class RebuildSpaceRequest(BaseModel):
    sync: bool = False


class UpdateRerankerRequest(BaseModel):
    enabled: bool | None = None
    model: str | None = None
    min_score: float | None = None


class TestRetrievalRequest(BaseModel):
    query: str
    world_id: str | None = None
    space_id: str | None = None
    limit: int = 6


def _run_rebuild_background(space_id: str) -> None:
    with get_session_sync() as bg_session:
        try:
            rebuild_embedding_space(bg_session, space_id)
        except Exception:
            pass


def _slugify(val: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (val or "").strip().lower()).strip("-")
    return slug[:64] or "custom-space"


@router.get("/spaces")
def list_embedding_spaces(session: Session = Depends(get_session)):
    """List all registered embedding spaces, coverage stats, CPU reranker config, and providers."""
    spaces = list(
        session.exec(
            select(EmbeddingSpace).order_by(EmbeddingSpace.is_active.desc(), EmbeddingSpace.created_at.asc())
        ).all()
    )
    from core.entities import EmbeddingVector

    live_lore_ids = set(session.exec(select(LorebookEntry.id)).all())
    live_mem_ids = set(session.exec(select(CharacterMemory.id)).all())
    live_ep_ids = set(session.exec(select(TimelineEpisode.id)).all())
    lore_cnt = len(live_lore_ids)
    mem_cnt = len(live_mem_ids)
    ep_cnt = len(live_ep_ids)
    total_entities = lore_cnt + mem_cnt + ep_cnt
    live_ids_by_type = {
        "lorebook_entry": live_lore_ids,
        "character_memory": live_mem_ids,
        "timeline_episode": live_ep_ids,
    }
    # Compute live non-orphaned vector counts per space so deleted/rerolled rows
    # never inflate the UI ratio above 100% (e.g. 730 / 655).
    live_counts: dict[str, int] = {}
    rows = session.exec(
        select(EmbeddingVector.space_id, EmbeddingVector.entity_type, EmbeddingVector.entity_id)
    ).all()
    for sp_id, e_type, e_id in rows:
        valid = live_ids_by_type.get(str(e_type))
        if valid is not None and str(e_id) in valid:
            live_counts[str(sp_id)] = live_counts.get(str(sp_id), 0) + 1

    providers = [
        {"id": p.id, "name": getattr(p, "display_name", None) or getattr(p, "name", None) or p.id, "type": p.type}
        for p in session.exec(select(Provider)).all()
    ]
    worlds = [
        {"id": w.id, "name": w.name}
        for w in session.exec(select(World).order_by(World.name.asc())).all()
    ]

    return {
        "spaces": [
            {
                **sp.model_dump(),
                "vector_count": live_counts.get(sp.id, 0),
                "progress": get_rebuild_progress(sp.id),
            }
            for sp in spaces
        ],
        "corpus": {
            "lorebook_entries": lore_cnt,
            "character_memories": mem_cnt,
            "timeline_episodes": ep_cnt,
            "total": total_entities,
        },
        "reranker": reranker_config(),
        "available_rerankers": list(AVAILABLE_CPU_RERANKERS),
        "providers": providers,
        "worlds": worlds,
    }


@router.post("/spaces")
async def create_embedding_space(
    req: CreateEmbeddingSpaceRequest,
    session: Session = Depends(get_session),
):
    """Register a new embedding space (remote OpenAI-compatible or local CPU) and optionally probe dimensions."""
    if req.backend not in ("openai_compatible", "local_sentence_transformers"):
        raise ValidationError("backend must be 'openai_compatible' or 'local_sentence_transformers'")
    if not req.name.strip() or not req.model_name.strip():
        raise ValidationError("name and model_name are required")
    if req.backend == "openai_compatible" and not (req.provider_id or "").strip():
        raise ValidationError("provider_id is required for openai_compatible embedding spaces")

    space_id = _slugify(req.id or f"{req.provider_id or 'local'}-{req.model_name}")
    if session.get(EmbeddingSpace, space_id) is not None:
        raise ValidationError(f"Embedding space '{space_id}' already exists")

    now = datetime.now(timezone.utc)
    space = EmbeddingSpace(
        id=space_id,
        name=req.name.strip()[:120],
        backend=req.backend,
        provider_id=(req.provider_id or "").strip() or None,
        model_name=req.model_name.strip(),
        dimensions=None,
        is_active=False,
        is_fallback=False,
        status="empty",
        vector_count=0,
        created_at=now,
        updated_at=now,
    )

    if req.probe:
        try:
            vecs = await asyncio.to_thread(get_embedding_service().embed_for_space, session, space, ["dimension probe"])
            if vecs and vecs[0]:
                space.dimensions = len(vecs[0])
        except Exception as exc:
            space.last_error = f"Probe failed: {str(exc)[:250]}"

    session.add(space)
    session.commit()
    session.refresh(space)
    return space


@router.delete("/spaces/{space_id}")
def delete_embedding_space(space_id: str, session: Session = Depends(get_session)):
    """Delete a non-active embedding space and its stored vectors."""
    space = session.get(EmbeddingSpace, space_id)
    if space is None:
        raise NotFoundError("EmbeddingSpace", space_id)
    if space.is_active:
        raise ValidationError("Cannot delete the currently active embedding space. Activate another space first.")
    vecs = list(session.exec(select(EmbeddingVector).where(EmbeddingVector.space_id == space_id)).all())
    for v in vecs:
        session.delete(v)
    session.delete(space)
    session.commit()
    return {"deleted": True, "space_id": space_id}


@router.post("/spaces/{space_id}/activate")
def activate_embedding_space(
    space_id: str,
    req: ActivateSpaceRequest,
    session: Session = Depends(get_session),
):
    """Switch the active primary or standby fallback embedding space in real time."""
    space = session.get(EmbeddingSpace, space_id)
    if space is None:
        raise NotFoundError("EmbeddingSpace", space_id)
    role = (req.role or "active").strip().lower()
    if role not in ("active", "fallback"):
        raise ValidationError("role must be 'active' or 'fallback'")

    now = datetime.now(timezone.utc)
    all_spaces = list(session.exec(select(EmbeddingSpace)).all())
    for sp in all_spaces:
        if role == "active":
            sp.is_active = sp.id == space_id
        else:
            sp.is_fallback = sp.id == space_id
        sp.updated_at = now
        session.add(sp)
    session.commit()
    session.refresh(space)
    return {"space_id": space_id, "role": role, "is_active": space.is_active, "is_fallback": space.is_fallback}


@router.post("/spaces/{space_id}/rebuild")
async def trigger_rebuild_embedding_space(
    space_id: str,
    req: RebuildSpaceRequest,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
):
    """Rebuild all vectors for an embedding space (async background job by default, or sync=true)."""
    space = session.get(EmbeddingSpace, space_id)
    if space is None:
        raise NotFoundError("EmbeddingSpace", space_id)
    if req.sync:
        result = await asyncio.to_thread(rebuild_embedding_space, session, space_id)
        return result
    background_tasks.add_task(_run_rebuild_background, space_id)
    return {"queued": True, "space_id": space_id, "progress": get_rebuild_progress(space_id)}


@router.get("/spaces/{space_id}/rebuild-status")
def get_space_rebuild_status(space_id: str, session: Session = Depends(get_session)):
    space = session.get(EmbeddingSpace, space_id)
    if space is None:
        raise NotFoundError("EmbeddingSpace", space_id)
    return {
        "space_id": space_id,
        "status": space.status,
        "dimensions": space.dimensions,
        "vector_count": space.vector_count,
        "last_error": space.last_error,
        "progress": get_rebuild_progress(space_id),
    }


@router.patch("/reranker")
def update_reranker_settings(req: UpdateRerankerRequest):
    """Update CPU Cross-Encoder reranker settings in config.json."""
    cfg = app_config.get_config()
    ai = dict(cfg.get("ai") or {})
    if req.enabled is not None:
        ai["rerankerEnabled"] = bool(req.enabled)
    if req.model is not None and req.model.strip():
        ai["rerankerModel"] = req.model.strip()
    if req.min_score is not None:
        ai["rerankerMinScore"] = max(-15.0, min(15.0, float(req.min_score)))
    cfg["ai"] = ai
    app_config.save_config(cfg)
    return reranker_config()


@router.post("/test-retrieval")
async def run_live_retrieval_test(
    req: TestRetrievalRequest,
    session: Session = Depends(get_session),
):
    """Test Hybrid RRF + CPU Cross-Encoder Reranking live against your World Vault lorebooks."""
    if not (req.query or "").strip():
        raise ValidationError("query is required")
    return await asyncio.to_thread(
        test_retrieval_pipeline,
        session,
        query=req.query.strip(),
        world_id=req.world_id or None,
        space_id=req.space_id or None,
        limit=max(1, min(15, int(req.limit or 6))),
    )
