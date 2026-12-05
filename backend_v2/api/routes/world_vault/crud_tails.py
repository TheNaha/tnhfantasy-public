"""Shared create/update/delete tails for the World Vault resources.

The eleven vault resources each repeated the same tail — stamp
`created_at`/`updated_at`, `add`/`commit`/`refresh`; on update
`model_dump(exclude_unset=True)` → world-id handling → setattr loop →
stamp → commit; on delete get → scrub → delete → commit →
`{"message": "<Label> deleted"}`. The tails had already drifted once
(the voices PUT/PATCH `strip_none` split, 2026-12-06) and the scrub
line is load-bearing: a new entity type that forgets it leaks
references forever. These helpers make the common shape one call and
keep every divergence an explicit parameter.

Behaviour notes (preserved from the per-route copies):

- `apply_update(world=True)` runs `apply_world_id` (absent = leave,
  explicit null = detach, validates first) BEFORE any null stripping,
  matching characters PATCH ordering: an explicit-null world detach
  fires even when other nulls are stripped.
- `strip_none` (voices PATCH) drops explicit nulls; `skip_none_fields`
  drops nulls for named fields only (lorebook-entry asymmetry).
- Chats/stories do NOT use `world=True`: their sentinel
  (empty-string-detaches) world semantics differ and stay bespoke.
- Worlds delete uses `kind=None` + `pre_delete=detach_world`, NOT
  scrub kind `"world"` — the scrub additionally drops graph
  nodes/edges, which would change behaviour.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel
from sqlmodel import Session

from core.exceptions import NotFoundError
from services.reference_cleanup import scrub_entity_references
from services.world_ownership import apply_world_id


def get_or_404(entity: Any, label: str, entity_id: str) -> Any:
    """Return `entity` or raise the resource's usual 404."""
    if not entity:
        raise NotFoundError(label, entity_id)
    return entity


def persist_new(
    session: Session,
    entity: Any,
    *,
    stamp: bool = True,
    post_commit: Callable[[Session, Any], None] | None = None,
):
    """Stamp (unless `stamp=False`), add, commit, refresh; then hook."""
    if stamp:
        now = datetime.now(timezone.utc)
        entity.created_at = now
        entity.updated_at = now
    session.add(entity)
    session.commit()
    session.refresh(entity)
    if post_commit is not None:
        post_commit(session, entity)
    return entity


def apply_update(
    session: Session,
    entity: Any,
    update: BaseModel,
    *,
    strip_none: bool = False,
    allowed: set[str] | None = None,
    world: bool = False,
    transforms: dict[str, Callable[[Any], Any]] | None = None,
    skip_none_fields: Iterable[str] = (),
    stamp: bool = True,
    before_apply: Callable[[Session, Any, dict], None] | None = None,
    after_add: Callable[[Session, Any, dict], None] | None = None,
    post_commit: Callable[[Session, Any, dict], None] | None = None,
):
    """Apply an exclude-unset update dump to `entity` and persist.

    Ordering matches the original per-route bodies: world-id handling
    first, then the `allowed` whitelist, then `before_apply`, then the
    setattr loop (null handling, then per-field transforms), stamp,
    add, `after_add`, commit+refresh, `post_commit`.
    """
    data = update.model_dump(exclude_unset=True)
    if world:
        apply_world_id(session, entity, data)
        data.pop("world_id", None)
    if allowed is not None:
        data = {k: v for k, v in data.items() if k in allowed}
    if before_apply is not None:
        before_apply(session, entity, data)
    skip_none = set(skip_none_fields)
    for key, value in data.items():
        if value is None and (strip_none or key in skip_none):
            continue
        if transforms and key in transforms:
            value = transforms[key](value)
        setattr(entity, key, value)
    if stamp:
        entity.updated_at = datetime.now(timezone.utc)
    session.add(entity)
    if after_add is not None:
        after_add(session, entity, data)
    session.commit()
    session.refresh(entity)
    if post_commit is not None:
        post_commit(session, entity, data)
    return entity


def delete_entity(
    session: Session,
    entity: Any,
    *,
    kind: str | None,
    label: str,
    pre_delete: Callable[[Session, Any], None] | None = None,
    result: dict | None = None,
):
    """Scrub (unless `kind=None`), delete, commit; return the message."""
    if pre_delete is not None:
        pre_delete(session, entity)
    if kind:
        scrub_entity_references(session, kind, entity.id)
    session.delete(entity)
    session.commit()
    return result if result is not None else {"message": f"{label} deleted"}
