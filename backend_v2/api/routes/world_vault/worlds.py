import copy
from datetime import datetime, timezone

from pydantic import field_validator
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, model_validator

from api.routes.world_vault.crud_tails import apply_update, delete_entity, get_or_404, persist_new
from api.routes.world_vault.update_guards import reject_explicit_null

from api.deps import get_session, get_world_repo
from api.routes.world_vault.list_pagination import (
    page_params,
    set_page_headers,
    total_rows,
)
from infrastructure.repositories.world_repo import WorldRepository
from core.entities import (
    Character,
    Chat,
    Location,
    Lorebook,
    Scenario,
    Story,
    Timeline,
    TimelineCommit,
    VoiceModel,
    World,
    WorldEdge,
)
from core.exceptions import NotFoundError
from core.exceptions import ValidationError
from services.world_ownership import MEMBER_TABLES, detach_world, members_of
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

router = APIRouter()

# How far back `_latest_world_lived_snapshot` scans for a snapshot-carrying
# commit. The newest is virtually always at the head; 200 sealed commits
# back is generous headroom for story timelines whose snapshots are sparse.
_LATEST_SNAPSHOT_SCAN_LIMIT = 200


class WorldCreate(BaseModel):
    name: str
    description: str | None = None
    # Per-world calendar labels ({"day_noun", "phases", "era_name"}); omitted →
    # the entity default vocabulary. Arbitrary labels only, no date engine.
    calendar: dict | None = None


class WorldUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    calendar: dict | None = None

    @model_validator(mode="after")
    def _reject_null_required(self):
        # `name` is NOT NULL; an explicit null reached `setattr` and then
        # `commit()` as an IntegrityError (500).
        reject_explicit_null(self, ("name",))
        return self


def _validate_tick_phases(calendar: dict | None) -> None:
    """Every `calendar.tick_phases` entry must be one of the calendar's phases."""
    if not isinstance(calendar, dict):
        return
    raw = calendar.get("tick_phases")
    if raw is None:
        return
    phases = calendar.get("phases")
    if not isinstance(phases, (list, tuple)) or not phases:
        phases = ["Dawn", "Morning", "Midday", "Afternoon", "Evening", "Night"]
    if not isinstance(raw, (list, tuple)):
        raise ValidationError("calendar.tick_phases must be a list of phase labels")
    # Canonical `phases` entries are band dicts ({name, start_tick}); compare
    # names so a stored band-dict calendar validates against string labels
    # (and vice versa) instead of dict-vs-string equality.
    phase_names = [
        entry["name"] if isinstance(entry, dict) and isinstance(entry.get("name"), str) else entry
        for entry in phases
    ]
    for entry in raw:
        name = entry["name"] if isinstance(entry, dict) and isinstance(entry.get("name"), str) else entry
        if name not in phase_names:
            raise ValidationError(
                f"calendar.tick_phases entry {entry!r} is not in this world's calendar phases {phase_names!r}"
            )


@router.get("")
def list_worlds(
    response: Response,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
    page: tuple[int | None, int] = Depends(page_params),
):
    """Every world, each carrying the size of its roster.

    The counts replace the id arrays this route used to return verbatim.
    `world_id` on each member is the ownership of record, so "what is in this
    world" is a GROUP BY over the member tables rather than a column on the
    world row. The world page's badges and the "Added to every reply" line in
    `WorldLinkRow` read these.

    One grouped scan per member table, not one per world: seven indexed queries
    regardless of how many worlds exist. The arrays this replaces cost a single
    row read, but they had to be kept in step by hand, which is why they are
    gone.
    """
    limit, offset = page
    worlds = world_repo.list() if limit is None else world_repo.list_page(limit, offset)
    set_page_headers(
        response,
        total=total_rows(session, World),
        limit=limit,
        offset=offset,
        returned=len(worlds),
    )
    counts = {w.id: {label: 0 for _model, label in MEMBER_TABLES} for w in worlds}
    for model, label in MEMBER_TABLES:
        rows = session.exec(
            select(model.world_id, func.count(model.id)).where(model.world_id.is_not(None)).group_by(model.world_id)
        ).all()
        for world_id, total in rows:
            if world_id in counts:
                counts[world_id][label] = int(total)
    return [{**w.model_dump(), "counts": counts[w.id]} for w in worlds]


@router.get("/{world_id}")
def get_world(
    world_id: str, session: Session = Depends(get_session), world_repo: WorldRepository = Depends(get_world_repo)
):
    return get_or_404(world_repo.get(world_id), "World", world_id)


@router.post("", response_model=World)
def create_world(
    world_in: WorldCreate,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Create an empty world.

    A world has no members on creation — a Character, Lorebook, Location,
    Scenario or VoiceModel is put IN one by setting its own `world_id` through
    `services.world_ownership.link_to_world`. There is deliberately no way to
    pass a roster here: the membership arrays this route used to accept were the
    half of the two-columns-one-relationship bug that had no sync path at all,
    and `PUT` could overwrite `chat_ids`/`story_ids` without touching the FKs
    that own them.
    """
    _validate_tick_phases(world_in.calendar)
    world = World(
        name=world_in.name,
        description=world_in.description,
        **({"calendar": world_in.calendar} if world_in.calendar else {}),
    )
    return persist_new(session, world)


@router.put("/{world_id}", response_model=World)
def update_world(
    world_id: str,
    update_data: WorldUpdate,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Rename or redescribe a world. Membership is not editable here.

    Same rule as create: a member's world is `member.world_id`, written by the
    member's own route through `link_to_world`. Editing it from the world side
    is what let the old index and the FKs disagree.
    """
    _validate_tick_phases(update_data.calendar)
    world = get_or_404(world_repo.get(world_id), "World", world_id)
    return apply_update(session, world, update_data)


@router.delete("/{world_id}")
def delete_world(
    world_id: str, session: Session = Depends(get_session), world_repo: WorldRepository = Depends(get_world_repo)
):
    world = get_or_404(world_repo.get(world_id), "World", world_id)
    if world.is_shared_bucket:
        raise ValidationError("The Freeform / shared world cannot be deleted.")
    # `world_id` has no ON DELETE clause on any member table, so deleting the
    # world without clearing them left members pointing at a row that no longer
    # existed — including the lorebooks and locations that are merged into every
    # prompt built for a chat that lives in that world.
    # kind=None + detach pre_delete, NOT scrub kind "world": the scrub
    # additionally drops graph nodes/edges (see crud_tails docstring).
    return delete_entity(
        session,
        world,
        kind=None,
        label="World",
        pre_delete=lambda s, w: detach_world(s, w.id),
    )


@router.get("/{world_id}/dashboard")
def get_world_dashboard(
    world_id: str, session: Session = Depends(get_session), world_repo: WorldRepository = Depends(get_world_repo)
):
    """What is in this world, resolved through the FKs.

    The old version joined the six id arrays against the tables. It now reads
    `world_id` on each member, which is the same indexed lookup and cannot
    desync from the roster the world page shows.
    """
    world = get_or_404(world_repo.get(world_id), "World", world_id)

    characters = members_of(session, world_id, Character)
    stories = members_of(session, world_id, Story)
    chats = members_of(session, world_id, Chat)
    locations = members_of(session, world_id, Location)
    lorebooks = members_of(session, world_id, Lorebook)
    scenarios = members_of(session, world_id, Scenario)
    voices = members_of(session, world_id, VoiceModel)

    return {
        "world": world,
        "characters": [{"id": c.id, "name": c.name} for c in characters],
        "stories": [{"id": s.id, "title": s.title} for s in stories],
        "chats": [{"id": c.id, "name": c.name} for c in chats],
        "locations": [{"id": l.id, "name": l.name} for l in locations],
        "lorebooks": [{"id": l.id, "name": l.name} for l in lorebooks],
        "scenarios": [{"id": s.id, "name": s.name} for s in scenarios],
        "voices": [{"id": v.id, "name": v.name} for v in voices],
    }


class CrossoverCreate(BaseModel):
    target_world_id: str
    note: str | None = None


@router.post("/{world_id}/crossovers")
def create_crossover(
    world_id: str,
    payload: CrossoverCreate,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Grant content from `world_id` permission to be used inside another world.

    The grant is a labelled `WorldEdge` between the two world rows — the same
    store the relationship graph reads, so the reason a foreign entity is
    usable in a chat is visible on the graph and on the World page instead of
    being an unexplained cross-world leak. Idempotent per world pair (the
    unique index on WorldEdge endpoints+relation enforces one grant).
    """
    source = get_or_404(world_repo.get(world_id), "World", world_id)
    target = get_or_404(world_repo.get(payload.target_world_id), "World", payload.target_world_id)
    from services.world_ownership import CROSSOVER_RELATION, crossover_grant

    existing = crossover_grant(session, source.id, target.id)
    if existing is not None:
        return existing
    edge = WorldEdge(
        source_entity_type="world",
        source_entity_id=source.id,
        target_entity_type="world",
        target_entity_id=target.id,
        relation_type=CROSSOVER_RELATION,
        label=(payload.note or "").strip() or f"Crossover from {source.name}",
    )
    session.add(edge)
    try:
        session.commit()
    except IntegrityError:
        # Concurrent duplicate grant hit the unique index (idx_world_edge_unique):
        # return the existing edge instead of surfacing a 500.
        session.rollback()
        existing = crossover_grant(session, source.id, target.id)
        if existing is not None:
            return existing
        raise
    session.refresh(edge)
    return edge


def _latest_world_lived_snapshot(session: Session, world_id: str) -> dict:
    """Latest sealed commit snapshot's lived state in a world, or `{}`.

    Walks the world's sealed commits newest-first and returns the first
    `state_snapshot` dict found (chat commits carry it directly; story
    commits carry it nested). Deterministic genesis input for crossovers:
    no LLM merge call — the Statekeeper reconciles narratively on turn 1.

    Bounded at `_LATEST_SNAPSHOT_SCAN_LIMIT` rows: the newest snapshot is
    almost always at the head, and loading a world's entire commit history
    (one row per turn/tick, forever) to find it was unbounded growth on
    every crossover creation. `yield_per` streams, so rows past the first
    hit are never materialized at all.
    """
    stmt = (
        select(TimelineCommit)
        .join(Timeline, TimelineCommit.timeline_id == Timeline.id)
        .where(Timeline.world_id == world_id, TimelineCommit.sealed_at.is_not(None))
        .order_by(TimelineCommit.created_at.desc())
        .limit(_LATEST_SNAPSHOT_SCAN_LIMIT)
        .execution_options(yield_per=50)
    )
    for commit in session.exec(stmt).partitions():
        snap = commit.snapshot_after
        if not isinstance(snap, dict):
            continue
        lived = snap.get("state_snapshot")
        if isinstance(lived, dict):
            return copy.deepcopy(lived)
        if "world_clock" in snap:
            return copy.deepcopy(snap)
    return {}


class CrossoverTimelineCreate(BaseModel):
    source_world_id: str
    target_world_id: str
    name: str
    kind: str = "chat"

    @field_validator("kind")
    @classmethod
    def _check_kind(cls, value: str) -> str:
        if value not in ("chat", "story"):
            # Must be ValueError: Pydantic converts only that to a 422.
            # The ComfyError ValidationError propagates as an unhandled 500.
            raise ValueError("kind must be 'chat' or 'story'")
        return value

    @model_validator(mode="after")
    def _check_distinct_worlds(self):
        if self.source_world_id == self.target_world_id:
            raise ValueError("source_world_id and target_world_id must differ")
        return self


@router.post("/crossovers/timeline")
def create_crossover_timeline(
    payload: CrossoverTimelineCreate,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Mint a crossover world + timeline seeded from two parent worlds.

    Requires an existing crossover grant between the parents (either
    direction). The new world inherits the source world's calendar; its
    genesis snapshot is the deterministic merge of both parents' latest
    lived snapshots (source wins on conflicts, source clock wins).
    """
    from services.world_ownership import CROSSOVER_RELATION, crossover_grant, link_to_world

    source = get_or_404(world_repo.get(payload.source_world_id), "World", payload.source_world_id)
    target = get_or_404(world_repo.get(payload.target_world_id), "World", payload.target_world_id)
    if (
        crossover_grant(session, source.id, target.id) is None
        and crossover_grant(session, target.id, source.id) is None
    ):
        raise ValidationError("crossover grant required before creating a crossover timeline")

    now = datetime.now(timezone.utc)
    new_world = World(
        name=payload.name,
        description=f"Crossover of {source.name} and {target.name}",
        calendar=copy.deepcopy(source.calendar) if source.calendar else None,
    )
    new_world = persist_new(session, new_world)

    owner_chat = None
    owner_story = None
    if payload.kind == "chat":
        owner_chat = Chat(name=payload.name, created_at=now, updated_at=now)
        link_to_world(session, owner_chat, new_world.id)
    else:
        owner_story = Story(title=payload.name, created_at=now, updated_at=now)
        link_to_world(session, owner_story, new_world.id)
    owner = owner_chat or owner_story
    session.add(owner)
    session.commit()
    session.refresh(owner)
    session.refresh(new_world)

    source_snap = _latest_world_lived_snapshot(session, source.id)
    target_snap = _latest_world_lived_snapshot(session, target.id)
    merged: dict = {}
    merged.update(target_snap)
    merged.update(source_snap)
    if isinstance(source_snap.get("world_clock"), dict):
        merged["world_clock"] = copy.deepcopy(source_snap["world_clock"])
    elif isinstance(target_snap.get("world_clock"), dict):
        merged["world_clock"] = copy.deepcopy(target_snap["world_clock"])
    merged["crossover_of"] = [source.id, target.id]

    from services import timeline_service as _ts

    timeline = _ts.create_timeline(
        session,
        world_id=new_world.id,
        kind=payload.kind,
        name=payload.name,
        chat_id=owner_chat.id if owner_chat else None,
        story_id=owner_story.id if owner_story else None,
    )
    try:
        genesis = _ts.head_commit(session, timeline)
        if genesis is not None:
            if owner_chat is not None:
                genesis.snapshot_after = merged
            else:
                genesis.snapshot_after = {
                    "memory": None,
                    "chapter_id": None,
                    "beat_id": None,
                    "state_snapshot": merged,
                }
            session.add(genesis)
            if owner_chat is not None:
                owner_chat.state_snapshot = copy.deepcopy(merged)
                session.add(owner_chat)
    except Exception as _stamp_exc:
        from infrastructure.logging import get_logger

        get_logger("worlds").warning("crossover_genesis_stamp_failed", name=payload.name, error=str(_stamp_exc))

    for _parent_id, _parent_name in ((source.id, source.name), (target.id, target.name)):
        _existing = session.exec(
            select(WorldEdge).where(
                WorldEdge.source_entity_type == "world",
                WorldEdge.source_entity_id == new_world.id,
                WorldEdge.target_entity_type == "world",
                WorldEdge.target_entity_id == _parent_id,
                WorldEdge.relation_type == CROSSOVER_RELATION,
            )
        ).first()
        if _existing is None:
            session.add(
                WorldEdge(
                    source_entity_type="world",
                    source_entity_id=new_world.id,
                    target_entity_type="world",
                    target_entity_id=_parent_id,
                    relation_type=CROSSOVER_RELATION,
                    label=f"Crossover genesis from {_parent_name}",
                )
            )
    session.commit()
    session.refresh(timeline)
    return {
        "world_id": new_world.id,
        "timeline_id": timeline.id,
        "chat_id": owner_chat.id if owner_chat else None,
        "story_id": owner_story.id if owner_story else None,
    }


@router.get("/{world_id}/crossovers")
def list_crossovers(
    world_id: str, session: Session = Depends(get_session), world_repo: WorldRepository = Depends(get_world_repo)
):
    """Every crossover grant touching this world, in both directions."""
    get_or_404(world_repo.get(world_id), "World", world_id)
    from services.world_ownership import CROSSOVER_RELATION

    edges = session.exec(
        select(WorldEdge).where(
            WorldEdge.relation_type == CROSSOVER_RELATION,
            or_(WorldEdge.source_entity_id == world_id, WorldEdge.target_entity_id == world_id),
        )
    ).all()
    grants = list(edges)

    # One batched name lookup instead of a session.get per edge.
    other_ids = {
        edge.target_entity_id if edge.source_entity_id == world_id else edge.source_entity_id for edge in grants
    } - {world_id}
    names: dict[str, str] = {}
    if other_ids:
        names = {
            w.id: w.name for w in session.exec(select(World).where(World.id.in_(other_ids))).all()
        }

    def _world_name(wid: str) -> str | None:
        return names.get(wid)

    return [
        {
            **edge.model_dump(),
            "direction": "outgoing" if edge.source_entity_id == world_id else "incoming",
            "other_world_id": edge.target_entity_id if edge.source_entity_id == world_id else edge.source_entity_id,
            "other_world_name": _world_name(
                edge.target_entity_id if edge.source_entity_id == world_id else edge.source_entity_id
            ),
        }
        for edge in grants
    ]


@router.delete("/{world_id}/crossovers/{edge_id}")
def delete_crossover(
    world_id: str,
    edge_id: str,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Revoke a crossover grant. Chats already using foreign content keep
    working until their next save, which then fails the compatibility gate."""
    get_or_404(world_repo.get(world_id), "World", world_id)
    from services.world_ownership import CROSSOVER_RELATION

    edge = session.get(WorldEdge, edge_id)
    if (
        edge is None
        or edge.relation_type != CROSSOVER_RELATION
        or world_id not in (edge.source_entity_id, edge.target_entity_id)
    ):
        raise NotFoundError("Crossover", edge_id)
    session.delete(edge)
    session.commit()
    return {"deleted": True, "id": edge_id}
