

import asyncio
from datetime import datetime, timezone
import os
import unicodedata
from fastapi import APIRouter, BackgroundTasks, Depends
from pydantic import BaseModel
from sqlmodel import Session, delete, select

from api.deps import (
    get_model_service_v2,
    get_session,
    get_session_context,
)
from api.routes.websocket import broadcast_to_all
from core.exceptions import ComfyError, NotFoundError, ValidationError
from infrastructure.http_client import get_http_client
from infrastructure.logging import model_logger

from .schemas import *  # noqa: F401, F403

logger = model_logger()

# CivitAI rate-limits bursts, so models are resynced strictly one at a time and a
# 429 is backed off (honoring `Retry-After`) and retried until the limit clears,
# rather than failing the sweep or hammering the API.
RESYNC_MAX_RETRIES = 8
RESYNC_INITIAL_BACKOFF_SECONDS = 2.0
RESYNC_MAX_BACKOFF_SECONDS = 60.0

CIVITAI_FULL_RESYNC_INTERVAL_SECONDS = int(os.getenv("COMFY_CIVITAI_FULL_RESYNC_INTERVAL_SECONDS", "172800"))
CIVITAI_RANDOM_RESYNC_INTERVAL_SECONDS = int(os.getenv("COMFY_CIVITAI_RANDOM_RESYNC_INTERVAL_SECONDS", "300"))
CIVITAI_RANDOM_RESYNC_BATCH_SIZE = int(os.getenv("COMFY_CIVITAI_RANDOM_RESYNC_BATCH_SIZE", "5"))

_RESYNC_IN_PROGRESS = False
_RESYNC_STATE: dict[str, Any] = {
    "in_progress": False,
    "mode": None,
    "processed": 0,
    "total": 0,
    "current_model": None,
    "started_at": None,
    "last_completed_at": None,
    "results": {"success": 0, "failed": 0, "errors": []},
}


def get_resync_status() -> dict[str, Any]:
    """Return a snapshot of the current metadata resync state.

    The nested `results` dict (and its `errors` list) is copied too. A shallow
    `dict(_RESYNC_STATE)` shared the live list with every caller: the status
    route serialised it while a run appended to it, and a test or dashboard
    that kept the returned object kept observing later mutations.
    """
    snapshot = dict(_RESYNC_STATE)
    results = snapshot.get("results")
    if isinstance(results, dict):
        snapshot["results"] = {**results, "errors": list(results.get("errors") or [])}
    return snapshot
router = APIRouter()

# Tag provenance. CivitAI owns the rows it scraped and replaces them wholesale
# on resync; `user` rows are hand-typed and must survive that. See
# core.entities.ModelTag.
MODEL_TAG_SOURCE_CIVITAI = "civitai"
MODEL_TAG_SOURCE_USER = "user"

# Long enough for "pose: kneeling hands up, 4h, hires, character-loRA" and short
# enough that the whole table stays a reasonable tag list in the UI.
MAX_TAG_LENGTH = 64


def _normalize_user_tag(raw_tag: str) -> str:
    """Trim and length-bound a user-typed tag, or raise."""
    tag = " ".join((raw_tag or "").split())
    if not tag:
        raise ValidationError("Tag must not be empty")
    if len(tag) > MAX_TAG_LENGTH:
        raise ValidationError(f"Tag must be {MAX_TAG_LENGTH} characters or fewer")
    return tag


def add_user_model_tag(session: Session, model_id: str, raw_tag: str) -> dict:
    """Attach a `source='user'` tag to a model.

    Idempotent: re-adding an existing tag returns it unchanged rather than
    tripping `uq_model_tag`. A tag CivitAI also reports is kept as the single
    existing row instead of being duplicated, matching the one-row-per
    (model_id, tag) constraint.
    """
    from core.entities import ModelTag, ModelV2

    if not session.get(ModelV2, model_id):
        raise NotFoundError("Model", f"Model '{model_id}' not found")

    tag = _normalize_user_tag(raw_tag)

    existing = session.exec(
        select(ModelTag).where(ModelTag.model_id == model_id, ModelTag.tag == tag)
    ).first()
    if existing:
        return {"tag": existing.tag, "source": existing.source, "created": False}

    session.add(ModelTag(model_id=model_id, tag=tag, source=MODEL_TAG_SOURCE_USER))
    session.commit()
    return {"tag": tag, "source": MODEL_TAG_SOURCE_USER, "created": True}


def remove_user_model_tag(session: Session, model_id: str, raw_tag: str) -> bool:
    """Remove a `source='user'` tag. Returns True if a row was deleted.

    Refuses to touch a CivitAI-owned row: a user must not be able to strip a
    scraped tag that the next resync would put straight back.
    """
    from core.entities import ModelTag, ModelV2

    if not session.get(ModelV2, model_id):
        raise NotFoundError("Model", f"Model '{model_id}' not found")

    tag = _normalize_user_tag(raw_tag)
    row = session.exec(
        select(ModelTag).where(
            ModelTag.model_id == model_id,
            ModelTag.tag == tag,
            ModelTag.source == MODEL_TAG_SOURCE_USER,
        )
    ).first()
    if not row:
        return False

    session.delete(row)
    session.commit()
    return True


def list_model_tags(session: Session, model_id: str) -> list[dict]:
    """All tags on a model with their provenance, for the UI to group by."""
    from core.entities import ModelTag, ModelV2

    if not session.get(ModelV2, model_id):
        raise NotFoundError("Model", f"Model '{model_id}' not found")

    rows = session.exec(
        select(ModelTag).where(ModelTag.model_id == model_id).order_by(ModelTag.tag)
    ).all()
    return [{"tag": r.tag, "source": r.source} for r in rows]


def _civitai_headers() -> dict[str, str]:
    """CivitAI request headers — the service's single implementation."""
    from services.external_model_service import civitai_headers

    return civitai_headers()


def _apply_civitai_metadata(model, civitai_data: dict, session) -> None:
    """
    Apply CivitAI API response data to a model entity and its related tags/versions.
    Shared by single-model resync and background resync.
    """
    from core.entities import ModelImage, ModelTag

    stats = civitai_data.get("stats") or {}
    creator = civitai_data.get("creator") or {}

    model.name = civitai_data.get("name") or model.name
    model.description = civitai_data.get("description", model.description)
    model.nsfw = civitai_data.get("nsfw", model.nsfw)

    new_nsfw_level = civitai_data.get("nsfwLevel")
    if new_nsfw_level is not None:
        model.nsfw_level = new_nsfw_level

    model.creator_username = creator.get("username")
    model.creator_image = creator.get("image")
    model.stats_downloads = stats.get("downloadCount") or 0
    model.stats_thumbs_up = stats.get("thumbsUpCount") or 0
    model.stats_thumbs_down = stats.get("thumbsDownCount") or 0
    model.stats_comments = stats.get("commentCount") or 0
    now_utc = datetime.now(timezone.utc)
    model.stats_updated_at = now_utc
    model.updated_at = now_utc
    # Update tags - delete ONLY the CivitAI-owned rows. The previous blanket
    # delete by model_id destroyed every user-typed tag on every resync, and
    # there was no writer path to put one back.
    session.exec(
        delete(ModelTag).where(
            ModelTag.model_id == model.id,
            ModelTag.source == MODEL_TAG_SOURCE_CIVITAI,
        )
    )
    # Re-read rather than trusting the delete: a surviving user row with the
    # same text would violate uq_model_tag on insert, and is deliberately
    # skipped — one row per (model_id, tag), owned by whoever got there first.
    known = set(session.exec(select(ModelTag.tag).where(ModelTag.model_id == model.id)).all())
    for tag in civitai_data.get("tags", []):
        name = " ".join((tag or "").split()) if isinstance(tag, str) else ""
        if not name or name in known:
            continue
        session.add(ModelTag(model_id=model.id, tag=name, source=MODEL_TAG_SOURCE_CIVITAI))
        known.add(name)

    # Update file sizes and preview images from versions
    civitai_versions = civitai_data.get("modelVersions", [])
    if civitai_versions:
        local_versions = model.versions
        for lv in local_versions:
            cv = next((v for v in civitai_versions if v.get("id") == lv.civitai_version_id), None)
            if not cv:
                cv = next((v for v in civitai_versions if v.get("name", "").lower() == lv.name.lower()), None)
            if cv:
                civitai_files = cv.get("files", [])
                if civitai_files:
                    primary_civitai = next((f for f in civitai_files if f.get("primary")), civitai_files[0])
                    civitai_size_kb = primary_civitai.get("sizeKB")
                    if civitai_size_kb is not None:
                        local_files = lv.files
                        for lf in local_files:
                            if not lf.size_kb or lf.size_kb == 0:
                                lf.size_kb = float(civitai_size_kb)
                                session.add(lf)

                # Synchronize preview images (up to 20 images)
                cv_images = cv.get("images", [])
                if cv_images:
                    existing_images = session.exec(
                        select(ModelImage).where(ModelImage.version_id == lv.id)
                    ).all()
                    existing_by_url = {img.url: img for img in existing_images}

                    for i, img_data in enumerate(cv_images[:20]):
                        img_url = img_data.get("url")
                        if not img_url:
                            continue
                        img_nsfw_level = img_data.get("nsfwLevel")
                        if img_nsfw_level is None:
                            img_nsfw_level = 3 if img_data.get("nsfw") else 1

                        if img_url in existing_by_url:
                            existing_img = existing_by_url[img_url]
                            if existing_img.width is None:
                                existing_img.width = img_data.get("width")
                            if existing_img.height is None:
                                existing_img.height = img_data.get("height")
                            if existing_img.blurhash is None:
                                existing_img.blurhash = img_data.get("hash")
                            if existing_img.nsfw_level is None or existing_img.nsfw_level == 1:
                                existing_img.nsfw_level = img_nsfw_level
                            session.add(existing_img)
                        else:
                            new_img = ModelImage(
                                version_id=lv.id,
                                url=img_url,
                                width=img_data.get("width"),
                                height=img_data.get("height"),
                                blurhash=img_data.get("hash"),
                                type=img_data.get("type", "image"),
                                nsfw_level=img_nsfw_level,
                                has_meta=img_data.get("hasMeta", False),
                                has_positive_prompt=img_data.get("hasPositivePrompt", False),
                                sort_order=i,
                            )
                            session.add(new_img)
                            existing_by_url[img_url] = new_img

    session.add(model)


# ============================================================================
# MAINTENANCE ENDPOINTS
# ============================================================================

@router.post("/cleanup-orphans")
def cleanup_orphan_models(session: Session = Depends(get_session)):
    """
    Remove models that have no versions (orphaned during failed imports or migration).
    These models cannot be used and should be cleaned up.
    """
    from sqlmodel import delete

    # Find all models with no versions using a LEFT JOIN in a single query
    from api.deps import get_model_repo_v2
    from core.entities import ModelTag
    repo = get_model_repo_v2(session)
    orphans = repo.get_orphan_models()
    
    # Delete orphans
    deleted = []
    if orphans:
        orphan_ids = [model.id for model, _ in orphans]
        session.exec(delete(ModelTag).where(ModelTag.model_id.in_(orphan_ids)))
        for model, _ in orphans:
            session.delete(model)
            deleted.append(model.name)
    
    session.commit()
    
    return {
        "status": "success",
        "message": f"Cleaned up {len(deleted)} orphan models",
        "deleted_models": deleted
    }


@router.post("/{model_id}/check-dependencies")
async def check_dependencies(
    model_id: str,
    session: Session = Depends(get_session)
):
    """
    Check for and auto-download dependencies (CLIP, VAE) for a model.
    Useful for Flux/AuraFlow models if dependencies failed to download initially.
    """
    
    service = get_model_service_v2(session)

    # Get model to check existence. Synchronous repository read behind a
    # decorative `async def` in the service, so it went through `to_thread`
    # rather than running inline on the event loop.
    model = await asyncio.to_thread(service.get_model, model_id)

    # Get base model from default version
    versions = model.get("versions", [])
    if not versions:
        raise ValidationError("Model has no versions")
        
    default_v = next((v for v in versions if v.get("is_default")), versions[0])
    base_model = default_v.get("base_model")
    
    if not base_model:
        raise ValidationError("Model has no base model information")
    
    # Trigger check
    result = await service.check_and_trigger_dependencies(base_model_name=base_model)
    
    return {
        "status": "success",
        "result": result
    }


@router.post("/{model_id}/resync")
async def resync_model_from_civitai(
    model_id: str,
    session: Session = Depends(get_session)
):
    """
    Re-sync a model's metadata from CivitAI.
    This can fix models that were imported with incomplete data.
    
    Note: This only updates model-level metadata (name, description, stats).
    Version/file data cannot be updated without re-downloading.
    """
    from core.entities import ModelV2

    # The route awaits CivitAI, so the model lookup before it and the metadata
    # write after it both run in a worker thread (own sessions there).
    civitai_model_id = await asyncio.to_thread(_civitai_id_for_resync, model_id)

    # Fetch fresh data from CivitAI with civitai.red fallback and 429 retry
    headers = _civitai_headers()
    http_client = get_http_client()
    domains = ["civitai.com", "civitai.red"]
    civitai_data = None
    last_error = None

    for domain in domains:
        url = f"https://{domain}/api/v1/models/{civitai_model_id}"
        domain_not_found = False
        for attempt in range(RESYNC_MAX_RETRIES):
            try:
                response = await http_client.get(url, headers=headers, timeout=30.0)
            except TypeError:
                response = await http_client.get(url, timeout=30.0)
            except Exception as e:
                last_error = e
                break

            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                try:
                    wait = float(retry_after) if retry_after is not None else RESYNC_INITIAL_BACKOFF_SECONDS * (2 ** attempt)
                except ValueError:
                    wait = RESYNC_INITIAL_BACKOFF_SECONDS
                await asyncio.sleep(min(wait, RESYNC_MAX_BACKOFF_SECONDS))
                last_error = ComfyError("API error: 429")
                continue

            if response.status_code == 404:
                domain_not_found = True
                last_error = ComfyError(f"CivitAI API error: {response.status_code}")
                break

            if response.status_code != 200:
                raise ComfyError(f"CivitAI API error: {response.status_code}")

            civitai_data = response.json()
            break

        if civitai_data is not None or not domain_not_found:
            break

    if civitai_data is None:
        raise ComfyError(f"Failed to fetch from CivitAI: {last_error!s}")

    # Apply metadata using shared helper
    return await asyncio.to_thread(
        _apply_resync_sync, model_id, civitai_data
    )


def _civitai_id_for_resync(model_id: str) -> str:
    """The model's CivitAI id, or 404/422. Runs off the event loop, own session."""
    from core.entities import ModelV2
    from infrastructure.database import get_session_sync

    with get_session_sync() as session:
        model = session.get(ModelV2, model_id)
        if not model:
            raise NotFoundError("Resource", "Model not found")
        if not model.civitai_model_id:
            raise ValidationError("Model has no CivitAI ID - cannot resync")
        return model.civitai_model_id


def _apply_resync_sync(model_id: str, civitai_data: dict) -> dict:
    """Apply fetched CivitAI metadata to the model and build the response."""
    from core.entities import ModelV2
    from infrastructure.database import get_session_sync

    with get_session_sync() as session:
        model = session.get(ModelV2, model_id)
        if not model:
            raise NotFoundError("Resource", "Model not found")

        _apply_civitai_metadata(model, civitai_data, session)
        session.commit()

        service = get_model_service_v2(session)

        return {
            "status": "success",
            "message": f"Resynced model '{model.name}' from CivitAI",
            "model": service.repo.model_to_dict(model)
        }


# ============================================================================
# MODEL TAGS (user-authored)
# ============================================================================

class AddUserTagRequest(BaseModel):
    """Body for adding a hand-typed tag to a model."""
    tag: str


@router.get("/{model_id}/tags")
def list_model_tags_endpoint(
    model_id: str,
    session: Session = Depends(get_session)
):
    """List a model's tags with their provenance (`civitai` or `user`)."""
    return {"tags": list_model_tags(session, model_id)}


@router.post("/{model_id}/tags", status_code=201)
def add_user_model_tag_endpoint(
    model_id: str,
    request: AddUserTagRequest,
    session: Session = Depends(get_session)
):
    """
    Add a `source='user'` tag to a model.

    This is the writer path that used not exist: `ModelTag` rows could only ever
    come from a CivitAI resync, which then deleted them on the next resync, so
    there was no way to record "this LoRA is the one for Character X" anywhere
    the tag search could see. User tags survive resyncs; `PUT`-style overwrite
    of a CivitAI tag is deliberately not offered, because the next resync would
    undo it.
    """
    result = add_user_model_tag(session, model_id, request.tag)
    return {"status": "success", "model_id": model_id, **result}


@router.delete("/{model_id}/tags/{tag}")
def remove_user_model_tag_endpoint(
    model_id: str,
    tag: str,
    session: Session = Depends(get_session)
):
    """
    Remove a `source='user'` tag. Returns 404 when there is no such user tag;
    a CivitAI-owned tag is never removed here.
    """
    if not remove_user_model_tag(session, model_id, tag):
        raise NotFoundError("Model tag", f"No user tag '{tag}' on model '{model_id}'")
    return {"status": "success", "model_id": model_id, "tag": tag}

async def run_background_resync(sample_size: int | None = None, mode: str = "full") -> dict[str, Any]:
    """Run a metadata resync for eligible models in the background.

    Args:
        sample_size: If provided and > 0, randomly samples up to this many models.
        mode: Identifier for the resync mode ("full" or "random").
    """
    import random
    from api.deps import get_model_repo_v2
    from core.exceptions import ComfyError
    from services.external_model_service import ExternalModelService

    global _RESYNC_IN_PROGRESS, _RESYNC_STATE

    if _RESYNC_IN_PROGRESS:
        return {"status": "already_running", "success": 0, "failed": 0, "errors": []}

    _RESYNC_IN_PROGRESS = True
    _RESYNC_STATE["in_progress"] = True
    _RESYNC_STATE["mode"] = mode
    _RESYNC_STATE["processed"] = 0
    _RESYNC_STATE["total"] = 0
    _RESYNC_STATE["current_model"] = "Initializing..."
    _RESYNC_STATE["started_at"] = datetime.now(timezone.utc).isoformat()
    _RESYNC_STATE["results"] = {"success": 0, "failed": 0, "errors": []}

    try:
        async with get_session_context() as bg_session:
            repo = get_model_repo_v2(bg_session)
            all_models = repo.get_models_for_resync()

            if not all_models:
                _RESYNC_STATE["current_model"] = "No models eligible for resync"
                return {"success": 0, "failed": 0, "errors": []}

            if sample_size is not None and sample_size > 0 and len(all_models) > sample_size:
                models = random.sample(all_models, sample_size)
            else:
                models = all_models

            results = {"success": 0, "failed": 0, "errors": []}
            total = len(models)
            _RESYNC_STATE["total"] = total

            async def report(status, current_model, processed):
                _RESYNC_STATE["current_model"] = current_model
                _RESYNC_STATE["processed"] = processed
                _RESYNC_STATE["results"] = results
                await broadcast_to_all("RESYNC_PROGRESS", {
                    "status": status,
                    "mode": mode,
                    "processed": processed,
                    "total": total,
                    "results": results,
                    "current_model": current_model,
                })

            await report("started", "Starting...", 0)

            http_client = get_http_client()
            headers = _civitai_headers()

            async def fetch_one(model):
                domains = ["civitai.com", "civitai.red"]
                last_error = None

                for domain in domains:
                    url = f"https://{domain}/api/v1/models/{model.civitai_model_id}"
                    domain_not_found = False

                    for attempt in range(RESYNC_MAX_RETRIES):
                        try:
                            response = await http_client.get(url, headers=headers, timeout=30.0)
                        except TypeError:
                            response = await http_client.get(url, timeout=30.0)
                        except Exception as exc:
                            return None, exc

                        if response.status_code == 429:
                            retry_after = response.headers.get("Retry-After")
                            if retry_after is not None:
                                try:
                                    wait = float(retry_after)
                                except ValueError:
                                    wait = RESYNC_INITIAL_BACKOFF_SECONDS
                            else:
                                wait = min(
                                    RESYNC_INITIAL_BACKOFF_SECONDS * (2 ** attempt),
                                    RESYNC_MAX_BACKOFF_SECONDS,
                                )
                            await report(
                                "processing",
                                f"{model.name or model.id} (rate limited, retrying in {int(wait)}s)",
                                index_ref[0],
                            )
                            await asyncio.sleep(wait)
                            last_error = ComfyError("API error: 429")
                            continue

                        if response.status_code == 404:
                            domain_not_found = True
                            last_error = ComfyError("API error: 404")
                            break

                        if response.status_code != 200:
                            return None, ComfyError(f"API error: {response.status_code}")

                        return response.json(), None

                    if not domain_not_found:
                        break

                return None, last_error

            index_ref = [0]
            external_service = ExternalModelService()

            for index, model in enumerate(models):
                index_ref[0] = index
                model_id_str = str(model.id)
                current_model = model.name or model_id_str

                await report("processing", current_model, index)

                civitai_data, error = await fetch_one(model)

                if civitai_data is None:
                    results["failed"] += 1
                    results["errors"].append({"model_id": model_id_str, "error": str(error)})
                    await report("processing", current_model, index + 1)
                    continue

                # Community showcase images enrichment for versions with < 5 images
                try:
                    civitai_versions = civitai_data.get("modelVersions", [])
                    for cv in civitai_versions:
                        existing_cv_imgs = cv.get("images", [])
                        if len(existing_cv_imgs) == 0 and model.civitai_model_id and cv.get("id"):
                            community_imgs = await external_service.get_civitai_community_images(
                                model.civitai_model_id,
                                cv.get("id"),
                                limit=10,
                            )
                            if community_imgs:
                                seen_urls = {img.get("url") for img in existing_cv_imgs if img.get("url")}
                                for c_img in community_imgs:
                                    if c_img.get("url") and c_img["url"] not in seen_urls:
                                        existing_cv_imgs.append(c_img)
                                        seen_urls.add(c_img["url"])
                                cv["images"] = existing_cv_imgs
                except Exception as enrich_exc:
                    logger.debug("community_images_enrichment_failed", model_id=model_id_str, error=str(enrich_exc))

                def _apply_one():
                    try:
                        _apply_civitai_metadata(model, civitai_data, bg_session)
                        bg_session.commit()
                    except Exception:
                        bg_session.rollback()
                        raise

                try:
                    await asyncio.to_thread(_apply_one)
                    results["success"] += 1
                except Exception as exc:
                    results["failed"] += 1
                    results["errors"].append({"model_id": model_id_str, "error": str(exc)})
                await report("processing", current_model, index + 1)

            await report("completed", "Done", total)
            return results
    finally:
        _RESYNC_IN_PROGRESS = False
        _RESYNC_STATE["in_progress"] = False
        _RESYNC_STATE["last_completed_at"] = datetime.now(timezone.utc).isoformat()


async def run_randomized_background_resync(batch_size: int = CIVITAI_RANDOM_RESYNC_BATCH_SIZE) -> dict[str, Any]:
    """Run a rapid incremental metadata resync on a random batch of models."""
    return await run_background_resync(sample_size=batch_size, mode="random")


class ResyncAllRequest(BaseModel):
    """Request options for triggering a metadata resync."""
    mode: str = "full"
    sample_size: int | None = None


@router.post("/resync-all")
async def resync_all(
    payload: ResyncAllRequest | None = None,
    session: Session = Depends(get_session),
):
    """Fetch latest metadata from CivitAI for eligible models in the background."""
    from api.deps import get_model_repo_v2
    from infrastructure.background_tasks import start_background_task

    global _RESYNC_IN_PROGRESS

    if _RESYNC_IN_PROGRESS:
        return {
            "status": "already_running",
            "count": _RESYNC_STATE.get("total", 0),
            "progress": get_resync_status(),
        }

    req_mode = (payload.mode if payload else "full") or "full"
    sample_size = payload.sample_size if payload else None
    if req_mode == "random" and not sample_size:
        sample_size = CIVITAI_RANDOM_RESYNC_BATCH_SIZE

    def _load_resync_models():
        # Own session in-thread (BK-1 class): the repo wraps the request
        # session, which must never enter a worker thread. Ids only cross.
        from infrastructure.database import get_session_sync

        with get_session_sync() as _s:
            return [m.id for m in get_model_repo_v2(_s).get_models_for_resync(include_relations=False)]

    model_ids = await asyncio.to_thread(_load_resync_models)
    models = model_ids  # count/sample logic below only needs the cardinality
    if not models:
        return {"status": "no_models", "count": 0}

    count = min(sample_size, len(models)) if sample_size else len(models)
    start_background_task(
        run_background_resync(sample_size=sample_size, mode=req_mode),
        task_name=f"civitai_resync_{req_mode}",
        timeout=0,  # No timeout for deep sweeps
    )

    return {"status": "processing", "count": count, "mode": req_mode}


# ============================================================================
# BACKFILL UTILITY
# ============================================================================

@router.post("/backfill-statuses")
async def backfill_provider_statuses(
    session: Session = Depends(get_session)
):
    """
    Backfill provider_statuses for all models by querying each provider.
    Useful for migrating existing models or after worker issues.
    """
    from services.provider_runtime import resolve_provider_runtime_async

    service = get_model_service_v2(session)

    from api.deps import get_provider_service
    provider_service = get_provider_service(session)
    providers = provider_service.get_enabled_providers()

    all_models = await service.list_models(include_versions=True)
    all_files_by_path = {}
    for model in all_models:
        for version in model.get("versions", []):
            file = version.get("file")
            if not file:
                continue
            fname = file.get("filename") or file.get("storage_filename")
            if not fname:
                continue
            storage_path = f"models/{model['directory']}/{fname}"
            all_files_by_path[storage_path] = file["id"]
            all_files_by_path[unicodedata.normalize("NFC", storage_path)] = file["id"]
            orig_fname = file.get("original_filename")
            if orig_fname:
                orig_sp = f"models/{model['directory']}/{orig_fname}"
                all_files_by_path[orig_sp] = file["id"]
                all_files_by_path[unicodedata.normalize("NFC", orig_sp)] = file["id"]
    results = {
        "providers_checked": 0,
        "models_updated": 0,
        "errors": []
    }
    
    # Imported, not re-derived. `_DIRECTORY_TO_MODEL_TYPE` is a
    # directory -> model TYPE map, so a directory that is not a model type is
    # silently invisible here: deriving the sweep list from it dropped
    # `models/clip_vision` and both `models/ultralytics/*` trees, which is a
    # whole directory's files never marked found — and the same keying rule
    # the reconciler matches on, so they stay pending on every tick.
    from services.engines.base import MODEL_DIRECTORIES
    
    import asyncio
    
    tasks = []

    # ONE semaphore per request, created before the provider loop.
    #
    # It used to be created inside the loop and closed over by
    # `check_directory_bounded`, but the coroutines are only awaited after the
    # loop ends, so late binding made every task use the LAST provider's
    # semaphore — with the default limit of 1, all providers serialised behind
    # one slot instead of one each.
    list_concurrency = max(1, int(os.getenv("COMFY_RECONCILIATION_LIST_CONCURRENCY", "1")))
    listing_semaphore = asyncio.Semaphore(list_concurrency)

    def _collect_ready_updates(provider_id, directory, provider_files):
        updates = []
        for provider_file in provider_files or []:
            if not isinstance(provider_file, dict):
                continue
            storage_path = provider_file.get("path") or provider_file.get("storage_path")
            if not storage_path:
                name = provider_file.get("name")
                if not name:
                    continue
                storage_path = f"{directory}/{name}"

            norm_path = unicodedata.normalize("NFC", storage_path)
            basename = os.path.basename(norm_path.replace("\\", "/"))
            canon_dir = directory.replace("models/", "", 1) if directory.startswith("models/") else directory
            canon_sp = f"models/{canon_dir}/{basename}"

            file_id = (
                all_files_by_path.get(storage_path)
                or all_files_by_path.get(norm_path)
                or all_files_by_path.get(canon_sp)
                or all_files_by_path.get(f"{directory}/{basename}")
            )
            if file_id:
                updates.append((provider_id, file_id))
        return updates
    async def check_directory_engine(provider_id, directory, engine):
        try:
            files = await engine.list_models(directory)
        except Exception as e:
            results["errors"].append(f"Failed to query {provider_id} at {directory}: {e!s}")
            return []
        return _collect_ready_updates(provider_id, directory, files)
    
    for provider in providers:
        runtime = await resolve_provider_runtime_async(provider)
        if getattr(runtime, "mode", "") == "in_process":
            from services.engines.engine_factory import get_engine

            engine = get_engine(provider.id, provider)
            # LLM/TTS engines own no model tree; querying them wastes one
            # upstream call per image directory, same reason the container
            # path skips llm worker_types below. A plain Direct ComfyUI has
            # no mutation surface but still reports loadables via
            # /object_info, so it stays in for discovery.
            if engine is None:
                continue
            if not getattr(engine, "manages_model_files", False) and not getattr(
                engine, "supports_discovery_reconcile", False
            ):
                continue

            results["providers_checked"] += 1

            async def check_directory_bounded(pid, d, eng):
                async with listing_semaphore:
                    return await check_directory_engine(pid, d, eng)

            for directory in MODEL_DIRECTORIES:
                tasks.append(check_directory_bounded(provider.id, directory, engine))
            continue

        # Only in-process engines can be queried; anything else is skipped.
            
    all_updates = await asyncio.gather(*tasks)
    
    for directory_updates in all_updates:
        for provider_id, file_id in directory_updates:
            try:
                # Synchronous upsert + commit; this handler is `async def`
                # because of the provider fan-out above it, so the write needs
                # the thread hop.
                await asyncio.to_thread(
                    service.update_provider_file_status,
                    provider_id=provider_id,
                    file_id=file_id,
                    status="ready",
                )
                results["models_updated"] += 1
            except Exception as e:
                results["errors"].append(str(e))
    
    return results
