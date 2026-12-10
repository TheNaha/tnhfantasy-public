import asyncio
from datetime import datetime, timezone
import math
import os

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile
from pydantic import BaseModel, model_validator
from sqlmodel import Session, select, func

from api.deps import get_location_repo, get_session, get_session_sync
from api.routes.world_vault.list_pagination import (
    page_params,
    set_page_headers,
    total_rows,
)
from api.routes.world_vault.crud_tails import apply_update, delete_entity, get_or_404, persist_new
from api.routes.world_vault.update_guards import reject_explicit_null
from infrastructure.repositories.location_repo import LocationRepository
from services.world_ownership import require_world, resolve_world_or_bucket
from core.entities import Location
from core.exceptions import NotFoundError, ValidationError
from core.sql_search import LIKE_ESCAPE_CHAR, like_contains
from core.upload_validation import (
    MAX_AVATAR_SIZE_MB,
    inspect_image,
    read_upload_bounded,
    require_declared_size,
)
import config as app_config

router = APIRouter()

MAX_LOCATION_IMAGE_BYTES = MAX_AVATAR_SIZE_MB * 1024 * 1024
# Ceiling on the location search term, in characters.
from core.sql_search import MAX_SEARCH_LENGTH


class LocationCreate(BaseModel):
    name: str
    description: str | None = None
    atmosphere: str | None = None
    tags: list[str] | None = None
    image_path: str | None = None
    image_prompt: str | None = None
    map_x: float | None = None
    map_y: float | None = None
    # Which World this entity belongs to. Ownership of record lives on the
    # member, not in an array on the `worlds` row — see `services/
    # world_ownership.py`. Absent means "leave alone"; an explicit null detaches.
    world_id: str | None = None

    @model_validator(mode="after")
    def _finite_map_coords(self):
        # float fields accept inf/nan by default; a map coordinate must be a
        # real number (inf serialises to invalid JSON downstream).
        for field in ("map_x", "map_y"):
            value = getattr(self, field)
            if value is not None and not math.isfinite(value):
                raise ValueError(f"{field} must be finite")
        return self


class LocationUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    atmosphere: str | None = None
    tags: list[str] | None = None
    image_path: str | None = None
    image_prompt: str | None = None
    map_x: float | None = None
    map_y: float | None = None
    # Which World this entity belongs to. Ownership of record lives on the
    # member, not in an array on the `worlds` row — see `services/
    # world_ownership.py`. Absent means "leave alone"; an explicit null detaches.
    world_id: str | None = None

    @model_validator(mode="after")
    def _finite_map_coords(self):
        # float fields accept inf/nan by default; a map coordinate must be a
        # real number (inf serialises to invalid JSON downstream).
        for field in ("map_x", "map_y"):
            value = getattr(self, field)
            if value is not None and not math.isfinite(value):
                raise ValueError(f"{field} must be finite")
        return self

    @model_validator(mode="after")
    def _reject_null_name(self):
        # name is a NOT NULL column: an explicit {"name": null} is a client bug
        # and must surface as a 422 instead of an IntegrityError (500).
        reject_explicit_null(self, ("name",))
        return self


@router.get("", response_model=list[Location])
def list_locations(
    response: Response,
    session: Session = Depends(get_session),
    location_repo: LocationRepository = Depends(get_location_repo),
    page: tuple[int | None, int] = Depends(page_params),
):
    """Every location, or one page of them (see `list_pagination`)."""
    limit, offset = page
    locations = location_repo.list() if limit is None else location_repo.list_page(limit, offset)
    set_page_headers(
        response,
        total=total_rows(session, Location),
        limit=limit,
        offset=offset,
        returned=len(locations),
    )
    return list(locations)


@router.post("", response_model=Location)
def create_location(
    location_in: LocationCreate,
    session: Session = Depends(get_session),
    location_repo: LocationRepository = Depends(get_location_repo),
):
    if location_in.image_path:
        raise ValidationError("Use the image upload endpoint to set image_path")
    require_world(session, location_in.world_id)
    location_in.world_id = resolve_world_or_bucket(session, location_in.world_id)
    location = Location(
        name=location_in.name,
        description=location_in.description,
        atmosphere=location_in.atmosphere,
        tags=location_in.tags or [],
        image_path=location_in.image_path,
        map_x=location_in.map_x,
        map_y=location_in.map_y,
        world_id=location_in.world_id,
    )
    return persist_new(session, location)


@router.get("/search", response_model=list[Location])
def search_locations(
    q: str = Query(..., max_length=MAX_SEARCH_LENGTH),
    limit: int = Query(100, ge=1, le=500),
    session: Session = Depends(get_session),
    location_repo: LocationRepository = Depends(get_location_repo),
):
    pattern = func.lower(like_contains(q))
    # `.limit(limit)` is the point of the parameter that was added above it.
    # Without it a bare `.all()` returns every matching location — on a large
    # world vault that is the whole table, JSON-serialised into the response,
    # for an autocomplete.
    return session.exec(
        select(Location)
        .where(
            func.lower(Location.name).like(pattern, escape=LIKE_ESCAPE_CHAR)
            | func.lower(Location.description).like(pattern, escape=LIKE_ESCAPE_CHAR)
        )
        .order_by(Location.name)
        .limit(limit)
    ).all()


@router.get("/{location_id}", response_model=Location)
def get_location(
    location_id: str,
    session: Session = Depends(get_session),
    location_repo: LocationRepository = Depends(get_location_repo),
):
    return get_or_404(location_repo.get(location_id), "Location", location_id)


@router.put("/{location_id}", response_model=Location)
def update_location(
    location_id: str,
    update_data: LocationUpdate,
    session: Session = Depends(get_session),
    location_repo: LocationRepository = Depends(get_location_repo),
):
    return patch_location(location_id, update_data, session, location_repo)


@router.patch("/{location_id}", response_model=Location)
def patch_location(
    location_id: str,
    update_data: LocationUpdate,
    session: Session = Depends(get_session),
    location_repo: LocationRepository = Depends(get_location_repo),
):
    location = get_or_404(location_repo.get(location_id), "Location", location_id)

    # image_path is server-owned (upload endpoint); refuse it here exactly
    # as before, before world handling or any setattr.
    if update_data.image_path:
        raise ValidationError("Use the image upload endpoint to set image_path")
    return apply_update(session, location, update_data, world=True)


@router.delete("/{location_id}")
def delete_location(
    location_id: str,
    session: Session = Depends(get_session),
    location_repo: LocationRepository = Depends(get_location_repo),
):
    location = get_or_404(location_repo.get(location_id), "Location", location_id)
    return delete_entity(session, location, kind="location", label="Location")


@router.post("/{location_id}/image")
async def upload_location_image(location_id: str, file: UploadFile = File(...)):
    # threads with their own thread-local session.
    await asyncio.to_thread(_require_location, location_id)

    # Bounded + content-verified: the client-supplied extension is replaced by
    # the detected format so the stored path always matches the bytes.
    require_declared_size(file, MAX_LOCATION_IMAGE_BYTES)
    content = await read_upload_bounded(file, MAX_LOCATION_IMAGE_BYTES)
    _, _, ext = inspect_image(content, field="file", label="Location image")

    base_dir = app_config.settings.location_image_dir
    image_path = f"{base_dir}/{location_id}/image{ext}"

    def _write_image(base_dir: str, location_id: str, image_path: str, content: bytes) -> str:
        # Blocking filesystem work off the event loop.
        os.makedirs(f"{base_dir}/{location_id}", exist_ok=True)
        with open(image_path, "wb") as buffer:
            buffer.write(content)
        return image_path

    await asyncio.to_thread(_write_image, base_dir, location_id, image_path, content)

    await asyncio.to_thread(_save_location_image, location_id, image_path)
    return {"message": "Image uploaded", "image_path": image_path}


class GenerateLocationImageRequest(BaseModel):
    prompt: str | None = None
    checkpoint: str | None = None


def _location_image_inputs(session: Session, location_id: str, req: GenerateLocationImageRequest):
    """Sync read phase of `generate_location_image` (runs via run_db).

    The route used to `repo.get` + checkpoint resolution inline in an
    `async def`, blocking the event loop on DB reads (B-8). Returns
    `(prompt, checkpoint, location_id, world_id)` or raises NotFoundError
    via the caller's get_or_404 semantics (None → caller raises).
    """
    from core.entities import Location
    from services.model_availability_service import ModelAvailabilityService

    location = session.get(Location, location_id)
    if location is None:
        return None
    prompt = (req.prompt or "").strip() or (location.image_prompt or "").strip()
    if not prompt:
        parts = [
            location.name,
            (location.description or "")[:220],
            (location.atmosphere or "")[:160],
            ", ".join(location.tags or []),
            "wide establishing environmental illustration, atmospheric lighting, no text",
        ]
        prompt = ", ".join(p for p in parts if p)
    checkpoint = req.checkpoint or ModelAvailabilityService(session).resolve_checkpoint()
    return prompt, checkpoint, location.id, location.world_id


@router.post("/{location_id}/generate-image")
async def generate_location_image(
    location_id: str,
    request: GenerateLocationImageRequest | None = None,
    session: Session = Depends(get_session),
    location_repo: LocationRepository = Depends(get_location_repo),
):
    """Queue a ComfyUI scene illustration job for this Location using its `image_prompt` or description."""
    from infrastructure.db_executor import run_db
    from services.image_submission import submit_image_job

    req = request or GenerateLocationImageRequest()
    inputs = await run_db(_location_image_inputs, session, location_id, req)
    if inputs is None:
        # Re-read through the repo dependency so the 404 matches every
        # other route in this module; the offloaded phase already
        # established absence, so this is a formality.
        get_or_404(location_repo.get(location_id), "Location", location_id)
        raise NotFoundError("Location", location_id)
    prompt, checkpoint, loc_id, world_id = inputs
    job = await submit_image_job(
        session,
        prompt=prompt,
        checkpoint=checkpoint,
        filename_prefix="LocationScene",
        source="location_image",
        workspace="world",
        extra_metadata={"location_id": loc_id, "world_id": world_id},
    )
    return {"job_id": job.id, "status": "queued", "location_id": loc_id, "prompt": prompt}


def _require_location(location_id: str) -> None:
    """404 before the upload is consumed, off the event loop."""
    with get_session_sync() as db_session:
        repo = LocationRepository(db_session)
        if not repo.get(location_id):
            raise NotFoundError("Location", location_id)


def _save_location_image(
    location_id: str,
    image_path: str,
) -> None:
    """Persist the stored image path on the location."""
    with get_session_sync() as db_session:
        repo = LocationRepository(db_session)
        location = repo.get(location_id)
        if location is None:
            return
        location.image_path = image_path
        location.updated_at = datetime.now(timezone.utc)
        db_session.add(location)
        db_session.commit()
