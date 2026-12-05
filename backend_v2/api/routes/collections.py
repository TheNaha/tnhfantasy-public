# Collections API - CRUD for user-curated image collections (albums)
#
# Collections allow users to organise gallery images into named groups.
# Images are linked via the `collection_images` join table – the actual
# PNG files live in the output directory and are referenced by filename.
#
# KEY ENDPOINTS:
#   GET    /api/v2/collections                      – List all collections with image counts
#   POST   /api/v2/collections                      – Create a collection
#   GET    /api/v2/collections/{id}                 – Get collection (optionally with images)
#   PUT    /api/v2/collections/{id}                 – Update collection name/color/description
#   DELETE /api/v2/collections/{id}                 – Delete collection (images NOT deleted)
#   POST   /api/v2/collections/{id}/images          – Add images to collection
#   DELETE /api/v2/collections/{id}/images          – Remove images from collection
#   POST   /api/v2/collections/import               – Bulk import (for localStorage migration)
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, model_validator
from sqlmodel import Session

from api.deps import get_collection_repo, get_session
from api.routes.world_vault.update_guards import reject_explicit_null
from api.routes.world_vault.list_pagination import MAX_PAGE_SIZE, set_page_headers
from core.entities import Collection, CollectionImage
from core.exceptions import NotFoundError
from core.upload_validation import require_batch_size
from infrastructure.repositories.collection_repo import CollectionRepository

router = APIRouter(prefix="/api/v2/collections", tags=["collections"])


# Request/Response models
class CollectionCreate(BaseModel):
    name: str
    color: str = "#3B82F6"
    description: str | None = None
    character_id: str | None = None
    workspace: str | None = None  # Scope album: 'image' | 'chat' | 'story' (issue #5)


class CollectionUpdate(BaseModel):
    name: str | None = None
    color: str | None = None
    description: str | None = None

    @model_validator(mode="after")
    def _reject_null_required(self):
        # `name` and `color` are NOT NULL; an explicit null reached
        # `setattr` and then `commit()` as an IntegrityError (500).
        reject_explicit_null(self, ("name", "color"))
        return self


class AddImages(BaseModel):
    images: list[str]  # List of image filenames


class CollectionImportItem(BaseModel):
    """One collection from a localStorage migration.

    Typed rather than `dict`: the handler iterates `images`, and a client that
    sent a bare string made that iteration produce one row per character.
    """
    name: str = "Untitled"
    color: str = "#3B82F6"
    description: str | None = None
    images: list[str] = []


class CollectionBulkImport(BaseModel):
    """For migrating from localStorage."""
    collections: list[CollectionImportItem]


class CollectionMove(BaseModel):
    """Move image filenames from one collection to another (cross-workspace)."""
    from_collection_id: str
    to_collection_id: str
    images: list[str]  # List of image filenames to move


# CRUD endpoints

@router.get("")
def list_collections(
    response: Response,
    workspace: str | None = None,
    limit: int | None = Query(
        default=None, ge=1, le=MAX_PAGE_SIZE,
        description=f"Collections to return (max {MAX_PAGE_SIZE}). Omit for all.",
    ),
    offset: int = Query(default=0, ge=0),
    repo: CollectionRepository = Depends(get_collection_repo),
):
    """Collections with image counts, optionally filtered by workspace.

    This route returns an envelope (`{"collections": [...]}`), not a bare array,
    so it does not use `list_pagination`'s `paginate` — but it takes the same
    `limit`/`offset` and writes the same headers through
    `set_page_headers`, so a caller paging one vault list can page them all
    (and the four header names have one writer).
    """
    collections = repo.list_collections_with_counts(
        workspace=workspace, limit=limit, offset=offset
    )
    if limit is not None:
        total = repo.count_collections(workspace=workspace)
        set_page_headers(
            response,
            total=total,
            limit=limit,
            offset=offset,
            returned=len(collections),
        )
    elif offset:
        # Same rule as `set_page_headers`: an offset with no limit is a caller
        # bug that would otherwise be invisible.
        raise RequestValidationError(
            [{"loc": ("query", "offset"), "msg": "offset requires limit", "type": "value_error"}]
        )
    return {"collections": collections}


@router.post("/import")
def import_collections(data: CollectionBulkImport, session: Session = Depends(get_session), repo: CollectionRepository = Depends(get_collection_repo)):
    """Bulk import collections (for migration from localStorage)."""
    imported = []
    
    # Every batch here feeds an unbounded `add_all` / `IN (...)`, so they are
    # capped at the boundary like every other batch route in this API.
    require_batch_size(data.collections, field="collections")
    for col_data in data.collections:
        require_batch_size(col_data.images, field="collections[].images")
        collection = Collection(
            name=col_data.name,
            color=col_data.color,
            description=col_data.description
        )
        repo.create_collection(collection)
        
        images = col_data.images
        new_images = []
        for filename in images:
            img = CollectionImage(
                collection_id=collection.id,
                image_filename=filename
            )
            new_images.append(img)
            
        if new_images:
            repo.add_collection_images(new_images)
            
        if images:
            collection.thumbnail = images[0]
            repo.update_collection(collection)
            
        imported.append({
            "id": collection.id,
            "name": collection.name,
            "image_count": len(images)
        })
        
    session.commit()
    return {
        "success": True,
        "imported": len(imported),
        "collections": imported
    }


@router.post("/move")
def move_images_between_collections(
    data: CollectionMove,
    session: Session = Depends(get_session),
    repo: CollectionRepository = Depends(get_collection_repo),
):
    """Move image filenames from one collection to another (cross-workspace).

    Images are added to the destination collection (skipping duplicates) and
    removed from the source collection in a single transaction. The actual PNG
    files are never copied or deleted — only the collection_images associations
    change (issue #5).
    """
    from datetime import datetime as _dt, timezone as _tz

    # Same guard as the sibling add/remove routes: the ids go straight into an
    # `IN (...)`, and an unbounded list hits the bind-parameter ceiling as an
    # unmapped 500.
    require_batch_size(data.images, field="images")

    source = repo.get_collection(data.from_collection_id)
    if not source:
        raise NotFoundError("Collection", data.from_collection_id)
    destination = repo.get_collection(data.to_collection_id)
    if not destination:
        raise NotFoundError("Collection", data.to_collection_id)

    if data.from_collection_id == data.to_collection_id:
        return {"success": True, "moved": 0, "message": "source and destination are the same collection"}

    # Only images that actually belong to the source are movable — moving a
    # filename the source doesn't own is a no-op, never an add-to-destination.
    src_images = {img.image_filename for img in repo.get_collection_images_by_filenames(source.id, data.images)}
    movable = [fn for fn in data.images if fn in src_images]
    if not movable:
        return {
            "success": True,
            "moved": 0,
            "added_to_destination": 0,
            "removed_from_source": 0,
        }

    # Add to destination, skipping filenames already present there.
    existing = repo.get_collection_images_by_filenames(destination.id, movable)
    existing_filenames = {img.image_filename for img in existing}
    new_links = [
        CollectionImage(collection_id=destination.id, image_filename=filename)
        for filename in movable
        if filename not in existing_filenames
    ]
    repo.add_collection_images(new_links)

    # Remove from source.
    moved = repo.remove_collection_images(source.id, movable)

    now = _dt.now(_tz.utc)
    source.updated_at = now
    if new_links:
        destination.thumbnail = movable[0]
    destination.updated_at = now
    repo.update_collection(source)
    repo.update_collection(destination)
    session.commit()

    return {
        "success": True,
        "moved": moved,
        "added_to_destination": len(new_links),
        "removed_from_source": moved,
    }


def _serialize_collection(repo: CollectionRepository, collection: Collection, include_images: bool) -> dict:
    result = {
        "id": collection.id,
        "name": collection.name,
        "color": collection.color,
        "description": collection.description,
        "thumbnail": collection.thumbnail,
        "character_id": collection.character_id,
        "workspace": collection.workspace,
        "created_at": collection.created_at,
        "updated_at": collection.updated_at,
    }

    if include_images:
        images = repo.get_collection_images(collection.id)
        result["images"] = [img.image_filename for img in images]
        result["image_count"] = len(images)

    return result


@router.get("/by-character/{character_id}")
def get_character_collection(
    character_id: str,
    include_images: bool = Query(True),
    repo: CollectionRepository = Depends(get_collection_repo),
):
    """Get or create the auto-generated collection for a character."""
    collection = repo.get_collection_by_character_id(character_id)
    if not collection:
        return None

    return _serialize_collection(repo, collection, include_images)


@router.get("/by-characters")
def get_character_collections_batch(
    ids: str = Query("", max_length=2000, description="Comma-separated character ids"),
    include_images: bool = Query(True),
    repo: CollectionRepository = Depends(get_collection_repo),
):
    """Batch variant of by-character: one round-trip for N character cards."""
    from collections import defaultdict

    character_ids = [i.strip() for i in ids.split(",") if i.strip()]
    if not character_ids:
        return {}
    # The ids go straight into an `IN (...)`; unbounded they hit the
    # bind-parameter ceiling as an unmapped 500. The 2000-character ceiling on
    # the parameter is the effective bound — a UUID is 36 characters, so it
    # admits ~55 ids, while a list long enough to break the query needs far
    # more. A separate item cap would be unreachable behind it.

    collections = repo.get_collections_by_character_ids(character_ids)
    col_by_char = {c.character_id: c for c in collections if c.character_id}

    images_by_col = defaultdict(list)
    if include_images and collections:
        col_ids = [c.id for c in collections]
        for img in repo.get_images_for_collections(col_ids):
            images_by_col[img.collection_id].append(img.image_filename)

    result: dict[str, dict | None] = {}
    for character_id in set(character_ids):
        col = col_by_char.get(character_id)
        if not col:
            result[character_id] = None
            continue
        serialized = {
            "id": col.id,
            "name": col.name,
            "color": col.color,
            "description": col.description,
            "thumbnail": col.thumbnail,
            "character_id": col.character_id,
            "workspace": col.workspace,
            "created_at": col.created_at,
            "updated_at": col.updated_at,
        }
        if include_images:
            imgs = images_by_col[col.id]
            serialized["images"] = imgs
            serialized["image_count"] = len(imgs)
        result[character_id] = serialized
    return result


@router.get("/export")
def export_collections(repo: CollectionRepository = Depends(get_collection_repo)):
    """Export all collections (for backup)."""
    from collections import defaultdict

    collections = repo.get_all_collections()
    if not collections:
        return {"collections": []}

    collection_ids = [c.id for c in collections]
    all_images = repo.get_images_for_collections(collection_ids)

    images_by_collection = defaultdict(list)
    for img in all_images:
        images_by_collection[img.collection_id].append(img.image_filename)

    result = []
    for col in collections:
        result.append({
            "id": col.id,
            "name": col.name,
            "color": col.color,
            "description": col.description,
            "images": images_by_collection.get(col.id, []),
            "created_at": col.created_at.isoformat(),
            "updated_at": col.updated_at.isoformat()
        })

    return {"collections": result}


@router.get("/{collection_id}")
def get_collection(
    collection_id: str, 
    include_images: bool = Query(True),
    repo: CollectionRepository = Depends(get_collection_repo)
):
    """Get a single collection with its images."""
    collection = repo.get_collection(collection_id)
    if not collection:
        raise NotFoundError("Collection", str(collection_id))
    
    result = {
        "id": collection.id,
        "name": collection.name,
        "color": collection.color,
        "description": collection.description,
        "thumbnail": collection.thumbnail,
        "character_id": collection.character_id,
        "workspace": collection.workspace,
        "created_at": collection.created_at,
        "updated_at": collection.updated_at,
    }
    
    if include_images:
        images = repo.get_collection_images(collection_id)
        result["images"] = [img.image_filename for img in images]
        result["image_count"] = len(images)
    
    return result


@router.post("")
def create_collection(data: CollectionCreate, session: Session = Depends(get_session), repo: CollectionRepository = Depends(get_collection_repo)):
    """Create a new collection."""
    collection = Collection(
        name=data.name,
        color=data.color,
        description=data.description,
        character_id=data.character_id,
        workspace=data.workspace
    )
    repo.create_collection(collection)
    session.commit()
    session.refresh(collection)

    return collection


@router.put("/{collection_id}")
def update_collection(
    collection_id: str, 
    data: CollectionUpdate, 
    session: Session = Depends(get_session),
    repo: CollectionRepository = Depends(get_collection_repo)
):
    """Update a collection's name, color, or description."""
    collection = repo.get_collection(collection_id)
    if not collection:
        raise NotFoundError("Collection", str(collection_id))
    
    update_data = data.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(collection, key, value)
    
    collection.updated_at = datetime.now(timezone.utc)
    repo.update_collection(collection)
    session.commit()
    session.refresh(collection)
    
    return collection


@router.delete("/{collection_id}")
def delete_collection(collection_id: str, session: Session = Depends(get_session), repo: CollectionRepository = Depends(get_collection_repo)):
    """Delete a collection (images are NOT deleted, only the association)."""
    collection = repo.get_collection(collection_id)
    if not collection:
        raise NotFoundError("Collection", str(collection_id))
    
    repo.delete_collection(collection)
    session.commit()
    
    return {"success": True, "message": f"Collection {collection_id} deleted"}


@router.post("/{collection_id}/images")
def add_images_to_collection(
    collection_id: str, 
    data: AddImages, 
    session: Session = Depends(get_session),
    repo: CollectionRepository = Depends(get_collection_repo)
):
    """Add images to a collection."""
    require_batch_size(data.images, field="images")
    collection = repo.get_collection(collection_id)
    if not collection:
        raise NotFoundError("Collection", str(collection_id))
    
    added = []
    existing_images = repo.get_collection_images_by_filenames(collection_id, data.images)
    existing_filenames = {img.image_filename for img in existing_images}
    
    new_images = []
    for filename in data.images:
        if filename not in existing_filenames:
            ci = CollectionImage(
                collection_id=collection_id,
                image_filename=filename
            )
            new_images.append(ci)
            added.append(filename)
            
    repo.add_collection_images(new_images)
    
    if added:
        collection.thumbnail = added[0]
        collection.updated_at = datetime.now(timezone.utc)
        repo.update_collection(collection)
    
    session.commit()
    
    return {"success": True, "added": len(added), "images": added}


@router.delete("/{collection_id}/images")
def remove_images_from_collection(
    collection_id: str, 
    data: AddImages, 
    session: Session = Depends(get_session),
    repo: CollectionRepository = Depends(get_collection_repo)
):
    """Remove images from a collection."""
    require_batch_size(data.images, field="images")
    collection = repo.get_collection(collection_id)
    if not collection:
        raise NotFoundError("Collection", str(collection_id))
    
    removed = repo.remove_collection_images(collection_id, data.images)
    
    remaining = repo.get_latest_collection_image(collection_id)
    collection.thumbnail = remaining.image_filename if remaining else None
    collection.updated_at = datetime.now(timezone.utc)
    repo.update_collection(collection)
    session.commit()
    
    return {"success": True, "removed": removed}
