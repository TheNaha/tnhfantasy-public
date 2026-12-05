# Prompts API - Saved prompt library with CRUD and FTS5 full-text search
#
# Prompts are server-side (SQLite `prompts` table) for cross-device sync.
# SQLite FTS5 virtual table (`prompts_fts`) keeps the full-text search index
# automatically up to date via INSERT/UPDATE/DELETE triggers.
#
# KEY ENDPOINTS:
#   GET    /api/prompts          – List / search prompts (supports q, category, favorite)
#   POST   /api/prompts          – Create a new prompt
#   GET    /api/prompts/{id}     – Get a single prompt
#   PUT    /api/prompts/{id}     – Replace a prompt
#   DELETE /api/prompts/{id}     – Delete a prompt
#   POST   /api/prompts/{id}/use – Increment usage counter
#   GET    /api/prompts/categories – List all distinct categories
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import text, update
from sqlmodel import Session, or_, select

from api.deps import get_session, get_prompt_repo
from api.routes.world_vault.update_guards import reject_explicit_null
from core.entities import Prompt
from core.exceptions import ComfyError, NotFoundError, ProviderError
from core.sql_search import LIKE_ESCAPE_CHAR, like_contains
from core.upload_validation import MAX_BATCH_ITEMS, require_batch_size
from infrastructure.logging import get_logger
from infrastructure.repositories.prompt_repo import PromptRepository

logger = get_logger("prompts_route")


router = APIRouter(prefix="/api/prompts", tags=["prompts"])
# Ceiling on any `search`/`q`/`query` term this module accepts, in characters.
# The routes below ILIKE it against application-owned text, and the reader is
# unauthenticated, so an unbounded term is a free full scan.
from core.sql_search import MAX_SEARCH_LENGTH



# Request/Response models
class PromptCreate(BaseModel):
    name: str = ""
    text: str
    negative: str | None = None
    category: str = "Custom"
    description: str | None = None
    tags: list[str] = []
    favorite: bool = False
    settings: dict | None = None


class PromptUpdate(BaseModel):
    name: str | None = None
    text: str | None = None
    negative: str | None = None
    category: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    favorite: bool | None = None
    settings: dict | None = None

    @model_validator(mode="after")
    def _reject_null_required(self):
        # `name`, `text`, `category` and `favorite` are NOT NULL; an
        # explicit null reached `setattr` and then `commit()` as an
        # IntegrityError (500). `tags` is a nullable JSON column, so a
        # null there is stored as-is (documented, not guarded).
        reject_explicit_null(self, ("name", "text", "category", "favorite"))
        return self


class PromptBulkImport(BaseModel):
    prompts: list[PromptCreate]


class PromptMagicRequest(BaseModel):
    # Every call is one paid LLM completion, and the reader is unauthenticated.
    # Same ceiling as a search term: past it the request is a client bug, not a
    # prompt.
    prompt: str = Field(max_length=MAX_SEARCH_LENGTH * 4)


# CRUD endpoints
#
# Plain `def`, not `async def`: these query the request-scoped session
# synchronously, and FastAPI only keeps that off the event loop when the whole
# route body is sync.

@router.get("")
def list_prompts(
    q: str | None = Query(None, max_length=MAX_SEARCH_LENGTH, description="Search query for FTS5"),
    category: str | None = Query(None, description="Filter by category"),
    favorite: bool | None = Query(None, description="Filter favorites only"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session)
):
    """
    List prompts with optional search and filtering.
    Uses FTS5 for fast full-text search when query is provided.
    """
    try:
        # Use simple ILIKE search for now until full text search is optimized
        if q and q.strip():
            search_query = like_contains(q.strip())
            stmt = select(Prompt).where(
                or_(
                    Prompt.name.ilike(search_query, escape=LIKE_ESCAPE_CHAR),
                    Prompt.text.ilike(search_query, escape=LIKE_ESCAPE_CHAR),
                    Prompt.description.ilike(search_query, escape=LIKE_ESCAPE_CHAR),
                )
            )
            if category:
                stmt = stmt.where(Prompt.category == category)
            if favorite is not None:
                stmt = stmt.where(Prompt.favorite == favorite)
            
            stmt = stmt.order_by(Prompt.updated_at.desc()).limit(limit).offset(offset)
            prompts = session.exec(stmt).all()
        else:
            # No search query - simple listing with filters
            stmt = select(Prompt)
            
            if category:
                stmt = stmt.where(Prompt.category == category)
            if favorite is not None:
                stmt = stmt.where(Prompt.favorite == favorite)
            
            stmt = stmt.order_by(Prompt.updated_at.desc()).limit(limit).offset(offset)
            prompts = session.exec(stmt).all()
        
        return {
            "prompts": prompts,
            "count": len(prompts)
        }
    
    except ComfyError:
        raise
    except Exception as e:
        raise ComfyError(str(e))


@router.get("/categories")
def get_categories(session: Session = Depends(get_session)):
    """Get all unique categories."""
    result = session.execute(text("SELECT DISTINCT category FROM prompts ORDER BY category"))
    categories = [row[0] for row in result]
    # Always include default categories
    defaults = ['All', 'Portrait', 'Landscape', 'Anime', 'Abstract', 'Realistic', 'Custom']
    all_cats = list(set(defaults + categories))
    return {"categories": sorted(all_cats)}


@router.get("/favorites")
def get_favorites(
    limit: int = Query(20, ge=1, le=100),
    session: Session = Depends(get_session)
):
    """Get favorite prompts."""
    from api.deps import get_prompt_repo
    repo = get_prompt_repo(session)
    prompts = repo.get_favorite_prompts(limit)
    return {"prompts": prompts}


@router.get("/most-used")
def get_most_used(
    limit: int = Query(10, ge=1, le=50),
    session: Session = Depends(get_session)
):
    """Get most frequently used prompts."""
    from api.deps import get_prompt_repo
    repo = get_prompt_repo(session)
    prompts = repo.get_top_prompts(limit)
    return {"prompts": prompts}


@router.get("/export")
def export_prompts(session: Session = Depends(get_session)):
    """Export all prompts as JSON (for backup)."""
    from api.deps import get_prompt_repo
    repo = get_prompt_repo(session)
    prompts = repo.get_all_prompts()
    return {"prompts": prompts}


@router.get("/{prompt_id}")
def get_prompt(prompt_id: str, session: Session = Depends(get_session), prompt_repo: PromptRepository = Depends(get_prompt_repo)):
    """Get a single prompt by ID."""
    prompt = prompt_repo.get(prompt_id)
    if not prompt:
        raise NotFoundError("Resource", "Prompt not found")
    return prompt


@router.post("")
def create_prompt(data: PromptCreate, session: Session = Depends(get_session)):
    """Create a new prompt."""
    prompt = Prompt(
        name=data.name,
        text=data.text,
        negative=data.negative,
        category=data.category,
        description=data.description,
        tags=data.tags,
        favorite=data.favorite,
        settings=data.settings
    )
    session.add(prompt)
    session.commit()
    session.refresh(prompt)
    return prompt


@router.put("/{prompt_id}")
def update_prompt(prompt_id: str, data: PromptUpdate, session: Session = Depends(get_session), prompt_repo: PromptRepository = Depends(get_prompt_repo)):
    """Update an existing prompt."""
    prompt = prompt_repo.get(prompt_id)
    if not prompt:
        raise NotFoundError("Resource", "Prompt not found")
    
    # Update only provided fields
    update_data = data.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(prompt, key, value)
    
    prompt.updated_at = datetime.now(timezone.utc)
    session.add(prompt)
    session.commit()
    session.refresh(prompt)
    return prompt


@router.delete("/{prompt_id}")
def delete_prompt(prompt_id: str, session: Session = Depends(get_session), prompt_repo: PromptRepository = Depends(get_prompt_repo)):
    """Delete a prompt."""
    prompt = prompt_repo.get(prompt_id)
    if not prompt:
        raise NotFoundError("Resource", "Prompt not found")
    session.delete(prompt)
    session.commit()
    
    return {"success": True, "message": f"Prompt {prompt_id} deleted"}


@router.post("/{prompt_id}/use")
def increment_usage(prompt_id: str, session: Session = Depends(get_session), prompt_repo: PromptRepository = Depends(get_prompt_repo)):
    """Increment usage count for a prompt (called when prompt is used).

    The increment is a single UPDATE ... SET usage_count = usage_count + 1.
    The old read-modify-write (`prompt.usage_count += 1` on a loaded row)
    lost updates under concurrent calls: two requests read the same value
    and both wrote value+1.
    """
    stmt = (
        update(Prompt)
        .where(Prompt.id == prompt_id)
        .values(usage_count=Prompt.usage_count + 1, updated_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    result = session.exec(stmt)
    if not result.rowcount:
        session.rollback()
        raise NotFoundError("Resource", "Prompt not found")
    session.commit()
    session.expire_all()
    prompt = prompt_repo.get(prompt_id)
    return {"usage_count": prompt.usage_count if prompt else 0}


@router.post("/import")
def import_prompts(data: PromptBulkImport, session: Session = Depends(get_session)):
    """Bulk import prompts (for migration from localStorage)."""
    require_batch_size(data.prompts, MAX_BATCH_ITEMS, field="prompts")
    imported = []
    
    for prompt_data in data.prompts:
        prompt = Prompt(
            name=prompt_data.name,
            text=prompt_data.text,
            negative=prompt_data.negative,
            category=prompt_data.category,
            description=prompt_data.description,
            tags=prompt_data.tags,
            favorite=prompt_data.favorite,
            settings=prompt_data.settings
        )
        session.add(prompt)
        imported.append(prompt)
    
    session.commit()
    
    # Refresh to get IDs
    for prompt in imported:
        session.refresh(prompt)
    session.commit()
    
    return {
        "success": True,
        "imported": len(imported),
        "prompts": imported
    }



@router.post("/magic")
async def magic_prompt(
    request: PromptMagicRequest,
):
    """
    Enriches a simple prompt into a highly detailed ComfyUI prompt using the LLM worker.

    The route owns NO request-scoped session: it waits up to 60s for the job, and a
    `Depends(get_session)` session would pin a pooled connection (and its
    transaction) for that whole time. Each step that touches the database opens a
    short-lived session instead.
    """
    from core.entities import JobStatus
    from core.events import wait_for_job_completion
    from infrastructure.database import get_session_context
    from services.job_submission_service import submit_llm_job
    from services.job_processing import cancel_job as cancel_job_processing
    from services.job_service import JobService

    from config import get_system_prompt_blocks

    default_magic = (
        "You are an expert AI image generation prompt engineer. "
        "Your task is to take a simple user idea and expand it into a highly detailed, "
        "comma-separated list of Danbooru-style tags and visual descriptions suitable for Stable Diffusion / ComfyUI. "
        "Include lighting, camera angles, quality modifiers (masterpiece, best quality, ultra-detailed), "
        "and specific subject details. "
        "Return ONLY the expanded prompt text, nothing else. No conversational text."
    )
    system_prompt = (get_system_prompt_blocks() or {}).get("magic_prompt") or default_magic

    workflow = {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": request.prompt}
        ]
    }

    async with get_session_context() as submit_session:
        job = await submit_llm_job(
            submit_session,
            workflow,
            metadata={"source": "magic_prompt"},
        )
        job_id = job.id

    # Wait for the LLM job to complete (enqueue + event-bus wait, no busy polling).
    # No session is open here.
    try:
        status, output = await wait_for_job_completion(job_id, timeout=60.0)
    except Exception:
        try:
            async with get_session_context() as cancel_session:
                await cancel_job_processing(
                    job_service=JobService(cancel_session), job_id=job_id, reason="magic_prompt_timeout"
                )
        except Exception:
            logger.exception("magic_prompt_cancel_failed", job_id=job_id, reason="magic_prompt_timeout")
            pass
        raise
    if status == JobStatus.COMPLETED.value or status == "job.completed":
        if output:
            enriched_text = output.get("content") or output.get("text") or ""
            if enriched_text and enriched_text.strip():
                return {"enriched_prompt": enriched_text.strip()}
        return {"enriched_prompt": request.prompt}

    try:
        async with get_session_context() as cancel_session:
            await cancel_job_processing(
                job_service=JobService(cancel_session), job_id=job_id, reason=f"magic_prompt_failed:{status}"
            )
    except Exception:
        logger.exception("magic_prompt_cancel_failed", job_id=job_id, reason=f"magic_prompt_failed:{status}")
        pass
    # The job failed upstream (worker timeout, provider gone), which is a 502
    # everywhere else in the app — `ProviderError` is what `error_handlers.py`
    # maps to 502. A bare `ComfyError` is the catch-all and answers 500, telling
    # the client the request was malformed when the provider was.
    raise ProviderError("llm", f"Magic prompt failed: {status}")
