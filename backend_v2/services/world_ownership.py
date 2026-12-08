"""The World ↔ member relationship, in both directions, in one place.

A `World` owns Characters, Lorebooks, Locations, Scenarios, VoiceModels, Stories
and Chats. Ownership is a nullable `world_id` on each member table — seven
columns, each pointing at `worlds.id`.

It used to be six JSON id arrays on the `worlds` row, read by the world page and
the prompt builder, plus the two `world_id` FKs that
`_migration_077_campaigns_to_worlds` had added for chats and stories. So the
same relationship was described twice for chats and stories, and once (as a
guess) for everything else. Two columns describing one relationship is the shape
that produced this codebase's worst bug class, and it shipped the desync:
`PUT /api/v2/worlds/{id}` accepted `chat_ids` and `story_ids` directly while the
FK side that syncs them went through here, so a world could list a chat the chat
did not belong to; and `lorebook_ids`, `scenario_ids` and `voice_ids` had no
scrub path at all, so deleting an entity left its id in the array forever.

Migration `090_world_membership_fks` collapsed all of it onto `world_id`. The
rule now is the same one that applied to the FK pair and it holds for every
member: a caller that wants to move something between worlds writes
`member.world_id` through `link_to_world`, and a caller that wants to know
what a world contains reads `members_of`. Nothing else in the tree assigns
`world_id` or filters on it — the entity is the only writer, the FK is the only
reader, and there is nothing to desync because there is only one thing to
write.
"""

from collections.abc import Sequence
from datetime import datetime

from sqlmodel import Session, select

from infrastructure.logging import get_logger

logger = get_logger("world_ownership")

from core.entities import (
    Chat,
    Character,
    Lorebook,
    Location,
    Persona,
    Scenario,
    Story,
    VoiceModel,
    World,
    Timeline,
    WorldEdge,
)
from core.exceptions import NotFoundError, ValidationError

# Every member table and the label a NotFoundError uses for it. The tuple order
# is the order `detach_world` and `members_of` visit tables in, and it is the
# order the migration backfilled in — deliberately the same, so the two cannot
# disagree about which entity a world "already had".
MEMBER_TABLES: tuple[tuple[type, str], ...] = (
    (Character, "Character"),
    (Lorebook, "Lorebook"),
    (Location, "Location"),
    (Scenario, "Scenario"),
    (VoiceModel, "VoiceModel"),
    (Story, "Story"),
    (Chat, "Chat"),
    # Timeline after its hosts: chat_id/story_id are plain indexed columns
    # (no FK), so detach order cannot cycle, and a deleted world's
    # timelines re-home with their chats/stories instead of dangling.
    (Timeline, "Timeline"),
    (Persona, "Persona"),
)


def link_to_world(session: Session, entity, world_id: str | None) -> None:
    """Point `entity` at `world_id`. `None` detaches, leaving it in no world.

    One function for every member type, because the write is one column
    assignment and there is no index to keep in step any more. Detaching is a
    real operation rather than a no-op: the previous world's roster is derived
    from the FK, so clearing it is all that is needed — but it must actually
    happen, or the world keeps showing a member it does not own.
    """
    entity.world_id = world_id or None
    session.add(entity)


def require_world(session: Session, world_id: str | None) -> World | None:
    """Resolve a requested world, or `None` when none was requested.

    Raises rather than silently dropping an unknown id: an entity that looks
    like it belongs to a world but does not is exactly the state the World
    feature used to ship.
    """
    if not world_id:
        return None
    world = session.get(World, world_id)
    if world is None:
        raise NotFoundError("World", world_id)
    return world


SHARED_BUCKET_NAME = "Freeform / shared"


def shared_bucket(session: Session) -> World:
    """The one shared/freeform bucket world, created on first use.

    "No world" is an explicit row, never a null: members that genuinely have
    no world of their own live here, visibly. Exactly one row carries
    `is_shared_bucket`; a pre-existing world with the bucket's name is adopted
    rather than twinned (migration 121 does the same dance in raw SQL).
    """
    bucket = session.exec(select(World).where(World.is_shared_bucket == True)).first()  # noqa: E712
    if bucket is not None:
        return bucket
    bucket = session.exec(select(World).where(World.name == SHARED_BUCKET_NAME)).first()
    if bucket is None:
        bucket = World(
            name=SHARED_BUCKET_NAME,
            description="Shared freeform bucket: members with no world of their own live here.",
            is_shared_bucket=True,
        )
        session.add(bucket)
        session.flush()
    else:
        bucket.is_shared_bucket = True
        session.add(bucket)
        session.flush()
    return bucket


def is_shared_bucket_world(session: Session, world_id: str | None) -> bool:
    """True when `world_id` names the bucket (or nothing at all)."""
    if not world_id:
        return True
    world = session.get(World, world_id)
    return bool(world is not None and world.is_shared_bucket)


def resolve_world_or_bucket(session: Session, world_id: str | None) -> str:
    """A member's world, guaranteed: the requested world or the bucket.

    Validates a requested id exactly like `require_world` (404 on unknown),
    then substitutes the bucket for "none requested". Every create path goes
    through here so a member can never be persisted worldless.
    """
    if world_id:
        require_world(session, world_id)
        return world_id
    return shared_bucket(session).id


def members_of(session: Session, world_id: str, model: type) -> Sequence:
    """The world's members of one type, in the direction the FK means.

    An indexed lookup on `world_id`, not a scan of the world's old id array.
    Ordering is by the entity's own `name`/`title`/`id` where one exists so the
    world page and the prompt builder see the same order.
    """
    return list(session.exec(select(model).where(model.world_id == world_id)).all())


def detach_world(session: Session, world_id: str) -> None:
    """Move every member of a world being deleted into the shared bucket.

    `world_id` is NOT NULL (migration 122) and has no ON DELETE clause on any
    member table, so deleting the world without this left members pointing at
    a row that no longer existed — and nulling them is no longer legal. The
    bucket is the explicit home for worldless content, so members land there,
    visibly, instead of vanishing from every world-scoped view.

    Covers every member table, not just chats and stories: that is the whole
    point of the FK form. `scrub_entity_references` delegates here rather than
    repeating the loops. Deleting a single member needs no mirror of this: its
    `world_id` lives on its own row and goes away with it. Deleting the bucket
    itself is rejected at the route (and here, belt-and-braces).
    """
    if is_shared_bucket_world(session, world_id):
        return
    bucket_id = shared_bucket(session).id
    for model, _label in MEMBER_TABLES:
        for entity in session.exec(select(model).where(model.world_id == world_id)).all():
            entity.world_id = bucket_id
            session.add(entity)


def apply_world_id(session: Session, entity, update_data: dict) -> None:
    """Apply a member's `world_id` from an update payload, or leave it alone.
    The distinction this preserves is "field absent" versus "field is null".
    A member's route dumps with `exclude_unset=True`, so an absent `world_id`
    is not in the dict at all and a partial update cannot move a member from
    its world by accident — the same reason `chats.py` keeps a `_WORLD_ID_UNSET`
    sentinel for its own full-replacement PUT. An explicit `null` lands in the
    shared bucket: membership is mandatory, so there is no detach-to-null.

    `require_world` first, so a typo'd world id is a 404 rather than a stored FK
    pointing at a row that does not exist. That is what the old world-side
    arrays could not do: `PUT /api/v2/worlds/{id}` accepted any string.
    """
    if "world_id" not in update_data:
        return
    world_id = resolve_world_or_bucket(session, update_data.get("world_id"))
    if world_id != getattr(entity, "world_id", None):
        _kind = type(entity).__name__
        assert_no_ungranted_references(session, entity, world_id, kind=_kind)
    link_to_world(session, entity, world_id)


def world_scenario(session: Session, world_id: str) -> Scenario | None:
    """The world's fallback scenario, or None.

    A world's scenarios are `Scenario.world_id == world_id` — a set with no
    stored order, unlike the array this replaces which had one. Ordering is
    primary-first (`is_primary`), then variant order, then recency/id: a
    greeting group's canonical opening must win over its variants, which
    happen to share one batch timestamp (the old `(created_at, id)` order
    made that pick a UUID coin flip).
    """
    rows = session.exec(select(Scenario).where(Scenario.world_id == world_id)).all()
    ordered = sorted(
        rows,
        key=lambda s: (
            0 if getattr(s, "is_primary", False) else 1,
            s.variant_index or 0,
            s.created_at or datetime.min,
            s.id,
        ),
    )
    return ordered[0] if ordered else None


CROSSOVER_RELATION = "crossover"


def crossover_grant(session: Session, source_world_id: str, target_world_id: str) -> WorldEdge | None:
    """The crossover grant from one world into another, or None.

    A grant is a `WorldEdge` between the two world rows — the graph's own
    store, so "why is this Veyr location usable here?" has the same answer
    everywhere: one labelled edge, visible in the graph and on the World page.
    """
    return session.exec(
        select(WorldEdge).where(
            WorldEdge.source_entity_type == "world",
            WorldEdge.source_entity_id == source_world_id,
            WorldEdge.target_entity_type == "world",
            WorldEdge.target_entity_id == target_world_id,
            WorldEdge.relation_type == CROSSOVER_RELATION,
        )
    ).first()


def ensure_crossover_grant(
    session: Session, source_world_id: str, target_world_id: str, *, note: str | None = None
) -> WorldEdge:
    """Create the directional crossover grant if missing; return it either way.

    Idempotent per ordered pair (unique index backs it). This is the one
    minting path: the dedicated endpoints, the World Architect auto-grant,
    and the onboarding crossover commit all consent through here, so a grant
    row can never be forged around existence checks (the generic graph-edge
    endpoint refuses world→world crossover rows — see `graph_edges.py`).
    """
    existing = crossover_grant(session, source_world_id, target_world_id)
    if existing is not None:
        return existing
    source = session.get(World, source_world_id)
    label = note or (f"Crossover from {source.name}" if source is not None else "Crossover")
    edge = WorldEdge(
        source_entity_type="world",
        source_entity_id=source_world_id,
        target_entity_type="world",
        target_entity_id=target_world_id,
        relation_type=CROSSOVER_RELATION,
        label=label,
    )
    session.add(edge)
    session.flush()
    return edge


def assert_no_ungranted_references(session: Session, entity, new_world_id: str, *, kind: str) -> None:
    """Refuse re-homing `entity` while ungranted hosts still reference it.

    The reverse gate: `assert_world_compatible` guards attaching an entity
    to a host; this guards moving the entity away. Scans chats/stories (the
    hosts that persist references) for rows in other worlds pointing at
    `entity` where no grant new_world → host_world exists. Raises naming the
    blocking hosts; the move is the user's explicit decision to make after
    granting or detaching, never a silent breakage.
    """
    from core.entities import Chat as _Chat
    from core.entities import Story as _Story

    entity_id = entity.id
    blockers: list[str] = []

    def _blocked(host_world_id: str | None, host_label: str) -> bool:
        if not host_world_id or host_world_id == new_world_id:
            return False
        if is_shared_bucket_world(session, new_world_id):
            return False
        return crossover_grant(session, new_world_id, host_world_id) is None

    for chat in session.exec(select(_Chat)).all():
        refs = (
            chat.character_id == entity_id
            or entity_id in (chat.additional_character_ids or [])
            or chat.location_id == entity_id
            or chat.scenario_id == entity_id
            or chat.persona_id == entity_id
            or entity_id in (chat.active_lorebook_ids or [])
        )
        if refs and _blocked(chat.world_id, "chat"):
            blockers.append(f"chat '{chat.name or chat.id}'")
    for story in session.exec(select(_Story)).all():
        refs = (
            entity_id in (story.character_ids or [])
            or entity_id in (story.location_ids or [])
            or story.scenario_id == entity_id
            or story.persona_id == entity_id
            or entity_id in (story.lorebook_ids or [])
        )
        if refs and _blocked(story.world_id, "story"):
            blockers.append(f"story '{story.title or story.id}'")
    if blockers:
        shown = ", ".join(blockers[:3]) + ("…" if len(blockers) > 3 else "")
        raise ValidationError(
            f"Cannot move {kind} '{getattr(entity, 'name', None) or entity_id}' to another world: "
            f"still referenced by {shown} without a crossover grant. Grant the crossover or detach first."
        )


def assert_world_compatible(session: Session, entity, world_id: str | None, *, kind: str) -> None:
    """Gate one attachment: `entity` may be used inside `world_id`'s scope.

    Passes silently when the entity is in the same world, when the ENTITY is
    in the shared bucket (deliberately worldless content usable anywhere), or
    covered by a crossover grant from its world into this one. Raises
    `ValidationError` naming the owning world otherwise. The bucket as a
    *scope* is not a passport: a bucket-scoped chat holding real-world
    content needs a grant into the bucket like any other world (existing
    rows keep reading; the gate fires on the next attach/PATCH).
    """
    entity_world_id = getattr(entity, "world_id", None)
    if not entity_world_id or not world_id or entity_world_id == world_id:
        return
    if is_shared_bucket_world(session, entity_world_id):
        return
    if crossover_grant(session, entity_world_id, world_id) is not None:
        return
    owner = session.get(World, entity_world_id)
    owner_name = owner.name if owner is not None else entity_world_id
    entity_name = getattr(entity, "name", None) or getattr(entity, "title", None) or entity_world_id
    raise ValidationError(
        f"{kind} '{entity_name}' belongs to world '{owner_name}' — grant a crossover from that world first."
    )


def _fill_world_before_insert(mapper, connection, target) -> None:
    """Safety net: a member inserted without a world lands in the bucket.

    Route create paths resolve the world explicitly via
    `resolve_world_or_bucket`; this listener covers the long tail of direct
    constructions (onboarding materializations, tests, background workers)
    so the NOT NULL column can never reject a legitimate write. Explicit
    values are never overwritten.
    """
    if getattr(target, "world_id", None):
        return
    from sqlmodel import Session as _Session

    try:
        with _Session(connection) as session:
            target.world_id = shared_bucket(session).id
    except Exception as exc:
        # Never let the safety net break the insert it protects; the NOT NULL
        # constraint will surface a genuinely broken write as itself. Log the
        # real cause first, or the constraint error reads as a mystery.
        logger.warning(
            "world_bucket_fill_failed",
            table=getattr(target, "__tablename__", type(target).__name__),
            error=str(exc),
        )


def _register_bucket_fill() -> None:
    from sqlalchemy import event

    for model, _label in MEMBER_TABLES:
        event.listen(model, "before_insert", _fill_world_before_insert)


_register_bucket_fill()
