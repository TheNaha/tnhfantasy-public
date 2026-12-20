import copy
from datetime import datetime, timezone

from pydantic import field_validator
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, model_validator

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

from infrastructure.logging import get_logger

logger = get_logger("worlds")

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
    simulation_lenses: list[str] | None = None


class WorldUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    calendar: dict | None = None
    cover_image_path: str | None = None
    map_image_path: str | None = None
    art_prompts: dict | None = None
    simulation_lenses: list[str] | None = None

    @model_validator(mode="after")
    def _reject_null_required(self):
        # `name` is NOT NULL; an explicit null reached `setattr` and then
        # `commit()` as an IntegrityError (500).
        reject_explicit_null(self, ("name",))
        return self


def _validate_simulation_lenses(lenses: list[str] | None) -> list[str] | None:
    if lenses is None:
        return None
    valid = set(World.SIMULATION_LENSES)
    cleaned: list[str] = []
    for item in lenses:
        val = str(item or "").strip().lower()
        if val not in valid:
            raise ValidationError(
                f"simulation_lenses entries must be one of {list(World.SIMULATION_LENSES)}, got {item!r}"
            )
        if val not in cleaned:
            cleaned.append(val)
    return cleaned


def _validate_tick_phases(calendar: dict | None) -> None:
    """Validate `calendar.phases` entries (normalizing `start_minute` -> `start_tick`) and `calendar.tick_phases`."""
    if not isinstance(calendar, dict):
        return
    phases = calendar.get("phases")
    if isinstance(phases, (list, tuple)) and phases:
        normalized_phases: list = []
        for entry in phases:
            if isinstance(entry, dict):
                name = str(entry.get("name") or "").strip()
                if not name:
                    raise ValidationError("calendar.phases dict entries must include a non-empty 'name'")
                if entry.get("start_tick") is None:
                    if entry.get("start_minute") is not None:
                        entry = {**entry, "start_tick": int(entry["start_minute"])}
                        entry.pop("start_minute", None)
                    else:
                        raise ValidationError(
                            f"calendar.phases entry {entry!r} must include 'start_tick' (integer tick of day)"
                        )
                normalized_phases.append(entry)
            else:
                normalized_phases.append(entry)
        calendar["phases"] = normalized_phases
    raw = calendar.get("tick_phases")
    if raw is None:
        return
    if not isinstance(phases, (list, tuple)) or not phases:
        phases = ["Dawn", "Morning", "Midday", "Afternoon", "Evening", "Night"]
    else:
        phases = calendar["phases"]
    if not isinstance(raw, (list, tuple)):
        raise ValidationError("calendar.tick_phases must be a list of phase labels")
    phase_names = [
        entry["name"] if isinstance(entry, dict) and isinstance(entry.get("name"), str) else entry for entry in phases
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

    # Batch-fetch visual fallback art (location images + character avatars) so
    # every World card has rich artwork even before generating a dedicated cover.
    world_ids = [w.id for w in worlds]
    loc_art_by_world: dict[str, str] = {}
    char_avatars_by_world: dict[str, list[dict]] = {wid: [] for wid in world_ids}
    entity_counts_by_world: dict[str, dict[str, int]] = {
        wid: {"main": 0, "role": 0, "system": 0, "total": 0} for wid in world_ids
    }
    if world_ids:
        from services.chat_utils import (
            effective_cast_tier,
            is_interface_or_object_presence,
            is_setting_presence,
        )

        for wid, img in session.exec(
            select(Location.world_id, Location.image_path).where(
                Location.world_id.in_(world_ids), Location.image_path.is_not(None)
            )
        ).all():
            if wid and img and wid not in loc_art_by_world:
                loc_art_by_world[wid] = img
        for wid, cid, cname, av, pkind, ctier in session.exec(
            select(
                Character.world_id,
                Character.id,
                Character.name,
                Character.avatar_path,
                Character.presence_kind,
                Character.cast_tier,
            ).where(Character.world_id.in_(world_ids))
        ).all():
            if wid in entity_counts_by_world:
                ec = entity_counts_by_world[wid]
                ec["total"] += 1
                if is_interface_or_object_presence(pkind) or is_setting_presence(pkind):
                    ec["system"] += 1
                elif (ctier or "").strip().lower() == "role" or effective_cast_tier(type("_C", (), {"cast_tier": ctier})()) == "role":
                    ec["role"] += 1
                else:
                    ec["main"] += 1
            if wid in char_avatars_by_world and len(char_avatars_by_world[wid]) < 4:
                char_avatars_by_world[wid].append({"id": cid, "name": cname, "avatar_path": av, "presence_kind": pkind})

    out = []
    for w in worlds:
        avatars = char_avatars_by_world.get(w.id, [])
        first_avatar = next((f"/api/v2/characters/{a['id']}/avatar" for a in avatars if a.get("avatar_path")), None)
        resolved_cover = w.cover_image_path or loc_art_by_world.get(w.id) or first_avatar
        out.append(
            {
                **w.model_dump(),
                "counts": counts[w.id],
                "entity_counts": entity_counts_by_world.get(w.id, {"main": 0, "role": 0, "system": 0, "total": 0}),
                "resolved_cover_image_path": resolved_cover,
                "preview_avatars": avatars,
                "is_bucket": bool(getattr(w, "is_default", False))
                or (w.name or "").strip().lower().startswith("freeform"),
            }
        )
    return out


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
    lenses = _validate_simulation_lenses(world_in.simulation_lenses)
    world = World(
        name=world_in.name,
        description=world_in.description,
        **({"calendar": world_in.calendar} if world_in.calendar else {}),
        **({"simulation_lenses": lenses} if lenses is not None else {}),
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
    if update_data.simulation_lenses is not None:
        update_data.simulation_lenses = _validate_simulation_lenses(update_data.simulation_lenses)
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
    world_id: str,
    timeline_id: str | None = "latest",
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """What is in this world, resolved through the FKs, overlaid with the active timeline by default.

    Pass `timeline_id=canon` for the untouched Day-0 Genesis state, `timeline_id=latest` (default)
    for the most recently active timeline, or an explicit `timeline_id`.
    """
    world = get_or_404(world_repo.get(world_id), "World", world_id)

    characters = members_of(session, world_id, Character)
    stories = members_of(session, world_id, Story)
    chats = members_of(session, world_id, Chat)
    locations = members_of(session, world_id, Location)
    lorebooks = members_of(session, world_id, Lorebook)
    scenarios = members_of(session, world_id, Scenario)
    voices = members_of(session, world_id, VoiceModel)
    from core.entities import Persona
    from services import timeline_service
    from services.timeline_state import resolve_world_overlay

    personas = list(session.exec(select(Persona).where(Persona.world_id == world_id)).all())

    # Resolve available timelines and the active overlay view (Canon vs Live Timeline)
    world_timelines = list(
        session.exec(select(Timeline).where(Timeline.world_id == world_id).order_by(Timeline.updated_at.desc())).all()
    )
    available_timelines = [
        {
            "id": tl.id,
            "name": tl.name,
            "chat_id": tl.chat_id,
            "story_id": tl.story_id,
            "updated_at": tl.updated_at.isoformat() if tl.updated_at else None,
        }
        for tl in world_timelines
    ]

    selected_tl: Timeline | None = None
    req_tl = (timeline_id or "latest").strip()
    if req_tl.lower() != "canon":
        if req_tl.lower() == "latest":
            selected_tl = world_timelines[0] if world_timelines else None
        else:
            selected_tl = next((tl for tl in world_timelines if tl.id == req_tl), None)

    overlay: dict = {}
    active_view: dict = {
        "mode": "canon",
        "timeline_id": None,
        "timeline_name": None,
        "chat_id": None,
        "story_id": None,
        "head_commit_seq": None,
        "world_clock": None,
    }
    if selected_tl is not None:
        head = timeline_service.head_commit(session, selected_tl)
        lived_state: dict = {}
        if head is not None and isinstance(head.snapshot_after, dict):
            if isinstance(head.snapshot_after.get("state_snapshot"), dict):
                lived_state = head.snapshot_after["state_snapshot"]
            else:
                lived_state = head.snapshot_after
        elif selected_tl.chat_id:
            tl_chat = session.get(Chat, selected_tl.chat_id)
            if tl_chat and isinstance(tl_chat.state_snapshot, dict):
                lived_state = tl_chat.state_snapshot
        elif selected_tl.story_id:
            tl_story = session.get(Story, selected_tl.story_id)
            if tl_story and isinstance(tl_story.state_snapshot, dict):
                lived_state = tl_story.state_snapshot

        # AK-6: reuse the member lists loaded above instead of re-querying
        # characters/locations twice more inside presence+overlay.
        overlay = resolve_world_overlay(
            session, world_id, lived_state, characters=list(characters), locations=list(locations)
        )
        active_view = {
            "mode": "timeline",
            "timeline_id": selected_tl.id,
            "timeline_name": selected_tl.name,
            "chat_id": selected_tl.chat_id,
            "story_id": selected_tl.story_id,
            "head_commit_seq": head.seq if head is not None else 0,
            "world_clock": overlay.get("world_clock"),
        }

    loc_ids = [l.id for l in locations]
    location_edges = []
    if loc_ids:
        raw_edges = session.exec(
            select(WorldEdge).where(
                WorldEdge.source_entity_type == "location",
                WorldEdge.target_entity_type == "location",
                WorldEdge.relation_type == "connects_to",
                WorldEdge.source_entity_id.in_(loc_ids),
            )
        ).all()
        location_edges = [
            {
                "id": e.id,
                "source_location_id": e.source_entity_id,
                "target_location_id": e.target_entity_id,
                "label": e.label,
                "travel_ticks": (e.edge_metadata or {}).get("travel_ticks", 30)
                if isinstance(e.edge_metadata, dict)
                else 30,
                "terrain": (e.edge_metadata or {}).get("terrain") if isinstance(e.edge_metadata, dict) else None,
                "route_desc": (e.edge_metadata or {}).get("route_desc") if isinstance(e.edge_metadata, dict) else None,
                "bidirectional": (e.edge_metadata or {}).get("bidirectional", True)
                if isinstance(e.edge_metadata, dict)
                else True,
            }
            for e in raw_edges
            if e.target_entity_id in loc_ids
        ]

    char_ids = [c.id for c in characters]
    character_edges = []
    if char_ids:
        raw_char_edges = session.exec(
            select(WorldEdge).where(
                WorldEdge.source_entity_type == "character",
                WorldEdge.target_entity_type == "character",
                WorldEdge.source_entity_id.in_(char_ids),
            )
        ).all()
        character_edges = [
            {
                "id": e.id,
                "source_character_id": e.source_entity_id,
                "target_character_id": e.target_entity_id,
                "relation_type": e.relation_type,
                "label": e.label,
            }
            for e in raw_char_edges
            if e.target_entity_id in char_ids
        ]

    resolved_cover = (
        world.cover_image_path
        or next((l.image_path for l in locations if l.image_path), None)
        or next((f"/api/v2/characters/{c.id}/avatar" for c in characters if c.avatar_path), None)
    )

    char_overlays = overlay.get("characters") or {}
    loc_overlays = overlay.get("locations") or {}
    from services.chat_utils import (
        effective_binding_scope,
        effective_cast_tier,
        infer_world_simulation_lenses,
        is_interface_or_object_presence,
        is_setting_presence,
    )

    effective_lenses = infer_world_simulation_lenses(world, characters)
    _ec = {"main": 0, "role": 0, "system": 0, "total": len(characters)}
    for _c in characters:
        _pk = getattr(_c, "presence_kind", None)
        if is_interface_or_object_presence(_pk) or is_setting_presence(_pk):
            _ec["system"] += 1
        elif effective_cast_tier(_c) == "role":
            _ec["role"] += 1
        else:
            _ec["main"] += 1

    return {
        "world": world,
        "resolved_cover_image_path": resolved_cover,
        "effective_simulation_lenses": effective_lenses,
        "entity_counts": _ec,
        "active_view": active_view,
        "available_timelines": available_timelines,
        "world_flags": overlay.get("world_flags") or [],
        "consequence_threads": overlay.get("consequence_threads") or [],
        "scene_extras": overlay.get("scene_extras") or [],
        "chronology_log": overlay.get("chronology_log") or [],
        "characters": [
            {
                "id": c.id,
                "name": c.name,
                "avatar_path": c.avatar_path,
                "presence_kind": getattr(c, "presence_kind", None),
                "cast_tier": effective_cast_tier(c),
                "binding_scope": effective_binding_scope(c),
                "role_function": getattr(c, "role_function", None),
                "summary": getattr(c, "summary", None),
                "description": c.description,
                "personality": c.personality,
                "first_mes": c.first_mes,
                "default_location": c.default_location,
                "default_time": c.default_time,
                "schedule": (char_overlays.get(c.id) or {}).get("effective_schedule")
                if char_overlays.get(c.id)
                else (getattr(c, "schedule", None) or []),
                "base_schedule": getattr(c, "schedule", None) or [],
                "routine_modified": bool((char_overlays.get(c.id) or {}).get("routine_modified")),
                "current_location_name": (char_overlays.get(c.id) or {}).get("current_location_name"),
                "current_activity": (char_overlays.get(c.id) or {}).get("current_activity"),
                "relationship_live": (char_overlays.get(c.id) or {}).get("relationship_live"),
            }
            for c in characters
        ],
        "personas": [
            {
                "id": p.id,
                "name": p.name,
                "description": p.description,
                "avatar_path": getattr(p, "avatar_path", None),
                "world_id": p.world_id,
            }
            for p in personas
        ],
        "stories": [{"id": s.id, "title": s.title, "timeline_id": s.timeline_id} for s in stories],
        "chats": [
            {"id": c.id, "name": c.name, "character_id": c.character_id, "timeline_id": c.timeline_id} for c in chats
        ],
        "locations": [
            {
                "id": l.id,
                "name": l.name,
                "description": l.description,
                "atmosphere": l.atmosphere,
                "image_path": l.image_path,
                "image_prompt": getattr(l, "image_prompt", None),
                "map_x": l.map_x,
                "map_y": l.map_y,
                "tags": l.tags or [],
                "live_status": (loc_overlays.get(l.id) or {}).get("live_status"),
                "live_summary": (loc_overlays.get(l.id) or {}).get("live_summary"),
                "present_characters": (loc_overlays.get(l.id) or {}).get("present_characters") or [],
            }
            for l in locations
        ],
        "location_edges": location_edges,
        "character_edges": character_edges,
        "lorebooks": [{"id": l.id, "name": l.name, "description": l.description} for l in lorebooks],
        "scenarios": [
            {
                "id": s.id,
                "name": s.name,
                "description": s.description,
                "prompt_template": s.prompt_template,
                "scenario_kind": getattr(s, "scenario_kind", "opening") or "opening",
                "is_primary": s.is_primary,
                "character_id": s.character_id,
                "character_ids": getattr(s, "character_ids", None) or [],
                "location_id": getattr(s, "location_id", None),
                "start_day": getattr(s, "start_day", None),
                "start_tick": getattr(s, "start_tick", None),
                "start_phase": getattr(s, "start_phase", None),
                "lorebook_ids": getattr(s, "lorebook_ids", None) or [],
                "suggested_persona_id": getattr(s, "suggested_persona_id", None),
                "opening_message": getattr(s, "opening_message", None),
                "cover_image_path": getattr(s, "cover_image_path", None),
                "source_timeline_id": getattr(s, "source_timeline_id", None),
                "source_commit_id": getattr(s, "source_commit_id", None),
                "handoff_summary": getattr(s, "handoff_summary", None),
            }
            for s in scenarios
        ],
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
        logger.warning("crossover_genesis_stamp_failed", name=payload.name, error=str(_stamp_exc))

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
        names = {w.id: w.name for w in session.exec(select(World).where(World.id.in_(other_ids))).all()}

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


#: Lanes per world page read. A world's timelines are chats/stories (bounded
#: by the vault's own size); newest activity first so a busy world's live
#: lanes lead. The cap keeps a pathological world (thousands of chats) from
#: turning the dashboard modal into an unbounded scan.
_WORLD_TIMELINE_LIMIT = 200


@router.get("/{world_id}/timelines")
def list_world_timelines(
    world_id: str, session: Session = Depends(get_session), world_repo: WorldRepository = Depends(get_world_repo)
):
    """Every timeline lived in this world, as lanes for the world view.

    Each lane carries its start clock/place, HEAD and tip commits (day,
    tick, phase, location, summary), fork lineage, and commit count, so the
    Worlds page can render the forest — lane depth from `forked_from_*`
    pointers, HEAD position within the lane — without one spine read per
    timeline. Head/tip/counts are batched: one grouped count scan, one
    head-commit lookup, one tip scan (max seq per timeline via a subquery).
    """
    world = get_or_404(world_repo.get(world_id), "World", world_id)
    from services import timeline_service

    timelines = session.exec(
        select(Timeline)
        .where(Timeline.world_id == world_id)
        .order_by(Timeline.updated_at.desc(), Timeline.id)
        .limit(_WORLD_TIMELINE_LIMIT)
    ).all()
    if not timelines:
        return {"world_id": world_id, "calendar": timeline_service.resolve_calendar(world), "timelines": []}

    ids = [t.id for t in timelines]
    counts = {
        str(tid): int(n)
        for tid, n in session.exec(
            select(TimelineCommit.timeline_id, func.count(TimelineCommit.id))
            .where(TimelineCommit.timeline_id.in_(ids))
            .group_by(TimelineCommit.timeline_id)
        ).all()
    }
    # Tip = max-seq commit per timeline (one subquery, not a scan per lane).
    tip_subq = (
        select(TimelineCommit.timeline_id, func.max(TimelineCommit.seq).label("max_seq"))
        .where(TimelineCommit.timeline_id.in_(ids))
        .group_by(TimelineCommit.timeline_id)
        .subquery()
    )
    tip_rows = session.exec(
        select(TimelineCommit).join(
            tip_subq,
            (TimelineCommit.timeline_id == tip_subq.c.timeline_id) & (TimelineCommit.seq == tip_subq.c.max_seq),
        )
    ).all()
    tips = {c.timeline_id: c for c in tip_rows}
    head_ids = [t.head_commit_id for t in timelines if t.head_commit_id]
    heads = (
        {c.id: c for c in session.exec(select(TimelineCommit).where(TimelineCommit.id.in_(head_ids))).all()}
        if head_ids
        else {}
    )
    # Chat -> character link, batched: the new-chat wizard's "your timelines
    # with X" strip filters lanes by the selected character, which only the
    # owning Chat row knows.
    chat_ids = [t.chat_id for t in timelines if t.chat_id]
    character_by_chat = (
        {c.id: c.character_id for c in session.exec(select(Chat).where(Chat.id.in_(chat_ids))).all()}
        if chat_ids
        else {}
    )

    def _commit_brief(commit):
        if commit is None:
            return None
        return {
            "id": commit.id,
            "seq": commit.seq,
            "kind": commit.kind,
            "clock_day": commit.clock_day,
            "clock_phase": commit.clock_phase,
            "clock_tick": commit.clock_tick,
            "clock_location_label": commit.clock_location_label,
            "summary": commit.summary,
        }

    cal = timeline_service.resolve_calendar(world)
    return {
        "world_id": world_id,
        "calendar": cal,
        "timelines": [
            {
                "id": t.id,
                "kind": t.kind,
                "chat_id": t.chat_id,
                "character_id": character_by_chat.get(t.chat_id) if t.chat_id else None,
                "story_id": t.story_id,
                "name": t.name,
                "status": t.status,
                "start_day": t.start_day,
                "start_phase": t.start_phase,
                "start_tick": t.start_tick,
                "start_location_label": t.start_location_label,
                "forked_from_timeline_id": t.forked_from_timeline_id,
                "forked_from_commit_id": t.forked_from_commit_id,
                "head_commit_id": t.head_commit_id,
                "commit_count": counts.get(t.id, 0),
                "head": _commit_brief(heads.get(t.head_commit_id)),
                "tip": _commit_brief(tips.get(t.id)),
                "created_at": t.created_at.isoformat() if t.created_at else None,
                "updated_at": t.updated_at.isoformat() if t.updated_at else None,
            }
            for t in timelines
        ],
    }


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


class WorldArtGenerateRequest(BaseModel):
    art_kind: str = "cover"  # "cover" | "map"
    prompt: str | None = None
    # Bounds (B-6): unbounded values reached provider payloads unchecked.
    # Restored 2026-12-14 (audit B-6: overhaul commit dropped the Field).
    width: int = Field(default=1280, ge=64, le=4096)
    height: int = Field(default=720, ge=64, le=4096)


@router.post("/{world_id}/generate-art")
async def generate_world_art(
    world_id: str,
    req: WorldArtGenerateRequest | None = None,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Queue a ComfyUI image job for a World's cover banner or illustrated atlas map."""
    world = get_or_404(world_repo.get(world_id), "World", world_id)
    art_kind = (req.art_kind if req else "cover").strip().lower()
    if art_kind not in ("cover", "map"):
        raise ValidationError("art_kind must be 'cover' or 'map'")

    art_prompts = world.art_prompts if isinstance(world.art_prompts, dict) else {}
    default_prompt = art_prompts.get("map_prompt") if art_kind == "map" else art_prompts.get("cover_prompt")
    if not default_prompt:
        if art_kind == "map":
            default_prompt = (
                f"Illustrated fantasy cartography map of {world.name}, {world.description or ''}, "
                "parchment texture, hand-drawn landmarks, top-down atlas view, rich detail, no text"
            )
        else:
            default_prompt = (
                f"Wide establishing landscape of {world.name}, {world.description or ''}, "
                "cinematic fantasy environment art, atmospheric lighting, painterly detail, no text"
            )
    prompt_text = (req.prompt if req and req.prompt else default_prompt).strip()

    from config import resolve_default_checkpoint
    from services.image_submission import submit_image_job

    checkpoint = resolve_default_checkpoint()
    job = await submit_image_job(
        session,
        prompt=prompt_text,
        checkpoint=checkpoint,
        filename_prefix="WorldMap" if art_kind == "map" else "WorldCover",
        source="world_art",
        workspace="world",
        extra_metadata={"world_id": world.id, "art_kind": art_kind},
    )
    return {"job_id": job.id, "world_id": world.id, "art_kind": art_kind, "prompt": prompt_text}


class FillMissingArtRequest(BaseModel):
    dry_run: bool = True
    include_cover: bool = True
    include_map: bool = False
    include_locations: bool = True
    include_characters: bool = True
    max_jobs: int = Field(default=12, ge=1, le=25)


@router.post("/{world_id}/fill-missing-art")
async def fill_missing_world_art(
    world_id: str,
    req: FillMissingArtRequest | None = None,
    session: Session = Depends(get_session),
):
    """Preview (dry_run=true) or queue image generation jobs for a world's missing art assets."""
    from services.world_art_service import compute_missing_art, queue_missing_art

    world = session.get(World, world_id)
    if not world:
        raise NotFoundError("World", world_id)
    data = req or FillMissingArtRequest()
    if data.dry_run:
        return {**compute_missing_art(session, world), "dry_run": True}
    return await queue_missing_art(
        session,
        world,
        include_cover=data.include_cover,
        include_map=data.include_map,
        include_locations=data.include_locations,
        include_characters=data.include_characters,
        max_jobs=data.max_jobs,
    )


@router.get("/{world_id}/presence")
def get_world_presence(
    world_id: str,
    tick: int | None = None,
    phase: str | None = None,
    timeline_id: str | None = None,
    session: Session = Depends(get_session),
):
    """Resolve where every character in `world_id` is at a given tick or calendar phase.

    When `timeline_id` is passed, applies that timeline's live `state_snapshot`
    (NPC whereabouts overrides and clock defaults when tick/phase are omitted).
    """
    from services.living_world_service import resolve_world_presence

    state_snapshot = None
    if timeline_id:
        tl = session.get(Timeline, timeline_id)
        if tl and tl.world_id == world_id:
            if tl.chat_id:
                c = session.get(Chat, tl.chat_id)
                state_snapshot = c.state_snapshot if c else None
            elif tl.story_id:
                s = session.get(Story, tl.story_id)
                state_snapshot = s.state_snapshot if s else None
            if tick is None and not phase and isinstance(state_snapshot, dict):
                wc = state_snapshot.get("world_clock") or {}
                if isinstance(wc.get("tick"), int):
                    tick = wc["tick"]
                elif wc.get("time_of_day"):
                    phase = str(wc["time_of_day"])

    return resolve_world_presence(session, world_id, tick=tick, phase=phase, state_snapshot=state_snapshot)


@router.get("/{world_id}/travel-path")
def get_world_travel_path(
    world_id: str,
    from_location_id: str,
    to_location_id: str,
    session: Session = Depends(get_session),
):
    """Compute shortest travel path and tick cost between two locations in `world_id`."""
    from services.living_world_service import compute_travel_path

    return compute_travel_path(session, world_id, from_location_id, to_location_id)


@router.get("/{world_id}/timeline-graph")
def get_world_timeline_graph(
    world_id: str,
    commits_per_timeline: int = 120,
    session: Session = Depends(get_session),
):
    """Return the Git-style commit DAG across all Chat and Story timelines in `world_id`."""
    from services import timeline_service

    capped = max(10, min(int(commits_per_timeline), 300))
    return timeline_service.build_world_timeline_graph(session, world_id, commits_per_timeline=capped)


@router.post("/{world_id}/re-enrich")
def re_enrich_world(
    world_id: str,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Upgrade an existing World in-place with Living World Persona, Scenario bundles, and Lorebook hygiene."""
    from datetime import datetime, timezone
    from core.entities import LorebookEntry, Persona
    from services import timeline_service
    from services.world_onboarding_service import _infer_persona_from_card, _infer_time_from_text

    world = get_or_404(world_repo.get(world_id), "World", world_id)
    characters = members_of(session, world_id, Character)
    locations = members_of(session, world_id, Location)
    lorebooks = members_of(session, world_id, Lorebook)
    scenarios = members_of(session, world_id, Scenario)
    personas = list(session.exec(select(Persona).where(Persona.world_id == world_id)).all())

    cal = timeline_service.resolve_calendar(world)
    default_phase = cal["phases"][0]["name"] if cal.get("phases") else "Evening"
    default_tick = timeline_service.tick_of_phase(cal, default_phase)
    primary_char = characters[0] if characters else None
    default_loc = locations[0] if locations else None
    all_char_ids = [c.id for c in characters]
    all_lb_ids = [lb.id for lb in lorebooks]
    now = datetime.now(timezone.utc)

    personas_created = 0
    world_persona = personas[0] if personas else None
    if world_persona is None:
        inferred = (
            _infer_persona_from_card(
                primary_char.name,
                primary_char.description or "",
                primary_char.scenario or "",
                primary_char.first_mes or "",
                getattr(primary_char, "suggested_persona", None),
            )
            if primary_char
            else {}
        )
        pname = str(inferred.get("name") or inferred.get("role_title") or f"{world.name} Protagonist").strip()[:60]
        pdesc = str(inferred.get("description") or "").strip() or f"A protagonist living in {world.name}."
        world_persona = Persona(
            name=pname,
            description=pdesc,
            world_id=world.id,
            created_at=now,
            updated_at=now,
        )
        session.add(world_persona)
        session.flush()
        personas_created += 1

    scenarios_upgraded = 0
    scenarios_created = 0
    loc_by_name = {(l.name or "").strip().lower(): l for l in locations}

    for scen in scenarios:
        changed = False
        if not getattr(scen, "scenario_kind", None):
            scen.scenario_kind = "opening"
            changed = True
        if not (scen.character_ids or []) and all_char_ids:
            scen.character_ids = [scen.character_id] if scen.character_id else all_char_ids[:4]
            changed = True
        scen_prose = scen.opening_message or scen.prompt_template or ""
        if not scen.location_id and locations:
            matched_loc = None
            low_prose = scen_prose.lower()
            for lname, lobj in loc_by_name.items():
                if len(lname) >= 3 and lname in low_prose:
                    matched_loc = lobj
                    break
            if matched_loc is None and primary_char and primary_char.default_location:
                matched_loc = loc_by_name.get(primary_char.default_location.strip().lower())
            scen.location_id = (matched_loc or default_loc).id
            changed = True
        if scen.start_day is None:
            scen.start_day = 1
            changed = True
        if not scen.start_phase:
            inferred_time = _infer_time_from_text(scen_prose, scen.description or "")
            raw_phase = (
                inferred_time
                or (primary_char.default_time if primary_char and primary_char.default_time else None)
                or default_phase
            )
            scen.start_phase = timeline_service.snap_phase(world, raw_phase)
            changed = True
        if scen.start_tick is None:
            scen.start_tick = timeline_service.tick_of_phase(cal, scen.start_phase)
            changed = True
        if not (scen.lorebook_ids or []) and all_lb_ids:
            scen.lorebook_ids = all_lb_ids
            changed = True
        if not scen.suggested_persona_id and world_persona:
            scen.suggested_persona_id = world_persona.id
            changed = True
        if not scen.opening_message and scen.scenario_kind == "opening":
            scen.opening_message = scen.prompt_template or (primary_char.first_mes if primary_char else None)
            changed = True
        if changed:
            scen.updated_at = now
            session.add(scen)
            scenarios_upgraded += 1

    # If the world has no scenarios at all but has a character with first_mes / alternate_greetings, mint First Scenarios
    if not scenarios and primary_char:
        greetings = [
            g for g in [primary_char.first_mes, *(primary_char.alternate_greetings or [])] if g and str(g).strip()
        ]
        if not greetings:
            greetings = [f"Begin your journey in {world.name} with {primary_char.name}."]
        for idx, gtext in enumerate(greetings[:8]):
            scen = Scenario(
                name=f"{primary_char.name} — Opening" if idx == 0 else f"{primary_char.name} — Alternate Start #{idx}",
                description=f"Starting scenario in {world.name}.",
                prompt_template=str(gtext).strip(),
                opening_message=str(gtext).strip(),
                world_id=world.id,
                character_id=primary_char.id,
                character_ids=all_char_ids[:4],
                location_id=default_loc.id if default_loc else None,
                start_day=1,
                start_phase=default_phase,
                start_tick=default_tick,
                lorebook_ids=all_lb_ids,
                suggested_persona_id=world_persona.id if world_persona else None,
                scenario_kind="opening",
                is_primary=(idx == 0),
                variant_index=idx,
                created_at=now,
                updated_at=now,
            )
            session.add(scen)
            scenarios_created += 1

    # Lorebook hygiene: keyless entries -> always_on=True, keyed entries -> always_on=False (if not explicitly set)
    lore_entries_updated = 0
    if all_lb_ids:
        lb_entries = list(session.exec(select(LorebookEntry).where(LorebookEntry.lorebook_id.in_(all_lb_ids))).all())
        for e in lb_entries:
            keys = [k for k in (e.keys or []) if k]
            if not keys and not e.always_on:
                e.always_on = True
                session.add(e)
                lore_entries_updated += 1

    session.commit()
    return {
        "world_id": world.id,
        "personas_created": personas_created,
        "scenarios_upgraded": scenarios_upgraded,
        "scenarios_created": scenarios_created,
        "lore_entries_updated": lore_entries_updated,
    }


WORLD_ART_PRESETS: dict[str, dict] = {
    "illustrious": {
        "label": "Illustrious XL",
        "dialect": "danbooru",
        "quality_prefix": "masterpiece, best quality, absurdres, highres, detailed background",
        "negative_prompt": "lowres, bad quality, worst quality, text, watermark, signature, logo, blurry, jpeg artifacts, username, artist name, bad anatomy, extra digits",
        "steps": 28,
        "cfg": 5.5,
        "sampler_name": "euler_ancestral",
        "scheduler": "normal",
    },
    "pony": {
        "label": "Pony XL",
        "dialect": "danbooru",
        "quality_prefix": "score_9, score_8_up, score_7_up, source_anime, masterpiece, detailed background",
        "negative_prompt": "score_6, score_5, score_4, lowres, bad quality, worst quality, text, watermark, signature, blurry, 3d, realistic, photo, bad anatomy",
        "steps": 28,
        "cfg": 6.0,
        "sampler_name": "euler_ancestral",
        "scheduler": "normal",
    },
    "sdxl": {
        "label": "SDXL",
        "dialect": "natural",
        "quality_prefix": "masterpiece, best quality, rich atmospheric lighting, cinematic composition",
        "negative_prompt": "lowres, blurry, worst quality, text, watermark, signature, deformed, bad anatomy",
        "steps": 26,
        "cfg": 6.5,
        "sampler_name": "dpmpp_2m",
        "scheduler": "karras",
    },
    "flux": {
        "label": "Flux",
        "dialect": "natural",
        "quality_prefix": "",
        "negative_prompt": "",
        "steps": 24,
        "cfg": 3.5,
        "sampler_name": "euler",
        "scheduler": "simple",
    },
}

_ART_KIND_DIMENSIONS: dict[str, tuple[int, int]] = {
    "cover": (1216, 832),
    "map": (1024, 1024),
    "location": (1216, 832),
    "scenario": (1216, 832),
    "avatar": (832, 1216),
    "persona": (832, 1216),
}


class ArtStudioTarget(BaseModel):
    kind: str  # "cover" | "map" | "location" | "scenario" | "avatar" | "persona"
    target_id: str | None = None


class ArtStudioSuggestRequest(BaseModel):
    model_family: str = "illustrious"
    style_hint: str = ""
    targets: list[ArtStudioTarget] = []


class ArtStudioBatchItem(BaseModel):
    kind: str  # "cover" | "map" | "location" | "scenario" | "avatar"
    target_id: str | None = None
    prompt: str
    negative_prompt: str | None = None
    # Bounded like WorldArtGenerateRequest; these flow into job payloads
    # and (for steps/cfg below) onto the persisted World row (audit B-6).
    width: int | None = Field(default=None, ge=64, le=4096)
    height: int | None = Field(default=None, ge=64, le=4096)


class ArtStudioBatchGenerateRequest(BaseModel):
    model_family: str = "illustrious"
    checkpoint: str | None = None
    lora: str | None = None
    style_hint: str = ""
    negative_prompt: str | None = None
    steps: int | None = Field(default=None, ge=1, le=150)
    cfg: float | None = Field(default=None, ge=0, le=30)
    sampler_name: str | None = None
    scheduler: str | None = None
    items: list[ArtStudioBatchItem] = []


@router.post("/{world_id}/art-studio/suggest-prompts")
async def suggest_world_art_prompts(
    world_id: str,
    req: ArtStudioSuggestRequest,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Use the LLM to author model-family-native prompts (Illustrious/Pony Danbooru tags or SDXL/Flux prose)."""
    from services.world_onboarding_service import _run_llm_json

    world = get_or_404(world_repo.get(world_id), "World", world_id)
    family = (req.model_family or "illustrious").strip().lower()
    if family not in WORLD_ART_PRESETS:
        family = "illustrious"
    preset = WORLD_ART_PRESETS[family]
    style_hint = (req.style_hint or "").strip()

    from core.entities import Persona

    locations = {l.id: l for l in members_of(session, world_id, Location)}
    scenarios = {s.id: s for s in members_of(session, world_id, Scenario)}
    characters = {c.id: c for c in members_of(session, world_id, Character)}
    personas = {p.id: p for p in session.exec(select(Persona).where(Persona.world_id == world_id)).all()}

    # Build target descriptors
    resolved_targets: list[dict] = []
    for idx, t in enumerate(req.targets[:24]):
        kind = (t.kind or "").strip().lower()
        if kind not in _ART_KIND_DIMENSIONS:
            continue
        w_dim, h_dim = _ART_KIND_DIMENSIONS[kind]
        label = kind.title()
        context_text = ""
        if kind == "cover":
            label = f"{world.name} — Cover Banner"
            context_text = f"World establishing landscape for {world.name}: {(world.description or '')[:360]}"
        elif kind == "map":
            label = f"{world.name} — Atlas Map"
            loc_names = ", ".join(l.name for l in list(locations.values())[:8])
            context_text = (
                f"Textless top-down illustrated fantasy cartography map of {world.name} showing visual landmarks only "
                f"(rivers, roads, buildings, terrain representing {loc_names}; NO text, NO words, NO letters, NO labels). "
                f"Setting: {(world.description or '')[:220]}"
            )
        elif kind == "location" and t.target_id in locations:
            loc = locations[t.target_id]
            label = loc.name
            context_text = f"Empty scenery for location '{loc.name}': {(loc.description or '')[:260]} Atmosphere: {(loc.atmosphere or '')[:140]}"
        elif kind == "scenario" and t.target_id in scenarios:
            sc = scenarios[t.target_id]
            loc = locations.get(sc.location_id) if sc.location_id else None
            label = sc.name
            context_text = f"Scene illustration for scenario '{sc.name}' ({sc.start_phase or 'Day'} at {loc.name if loc else world.name}): {(sc.description or sc.opening_message or '')[:260]}"
        elif kind == "avatar" and t.target_id in characters:
            ch = characters[t.target_id]
            label = ch.name
            context_text = f"Character portrait for {ch.name} ({ch.presence_kind or 'person'}): {(ch.summary or ch.description or '')[:320]}"
        elif kind == "persona" and t.target_id in personas:
            pr = personas[t.target_id]
            label = pr.name
            context_text = (
                f"Protagonist / player persona portrait for {pr.name} in {world.name}: {(pr.description or '')[:320]}"
            )
        else:
            continue

        resolved_targets.append(
            {
                "index": idx,
                "kind": kind,
                "target_id": t.target_id,
                "label": label,
                "context": context_text,
                "width": w_dim,
                "height": h_dim,
            }
        )

    if not resolved_targets:
        return {"model_family": family, "preset": preset, "prompts": []}

    dialect_instr = (
        "Write crisp comma-separated Danbooru booru tags (e.g., `scenery, no humans, indoors, afternoon light, concrete stairwell, dust particles`). "
        "For cover/map/location items ALWAYS include `scenery, no humans, no text`. "
        "For avatar items write a clean upper-body portrait tag list (`1girl` or `1boy` or `solo`, hair, eyes, outfit, expression, lighting, simple atmospheric background). "
        "Do NOT include quality prefix tags like masterpiece/score_9 (those are prepended automatically)."
        if preset["dialect"] == "danbooru"
        else "Write vivid, concise visual art descriptions (1-2 sentences, concrete lighting, lens/framing, materials, mood). "
        "For cover/map/location items keep them empty of people (`no people, no text`)."
    )
    import config as _app_config

    _blocks = _app_config.get_system_prompt_blocks()
    _base_art_prompt = (
        _blocks.get("world_art_studio") or _app_config.DEFAULT_CONFIG["system_prompts"]["world_art_studio"]
    )
    sys_prompt = (
        f"{_base_art_prompt}\n"
        f"Target model family: {preset['label']} ({preset['dialect']} dialect). {dialect_instr}\n"
        'Return strict JSON only (no markdown): {"prompts": [{"index": 0, "prompt": "..."}]}'
    )
    items_block = "\n".join(
        f"{item['index']}. [{item['kind']}] {item['label']} — {item['context']}" for item in resolved_targets
    )
    user_prompt = (
        f"World: {world.name}\n"
        + (f"Global Visual Style Hint: {style_hint}\n" if style_hint else "")
        + f"\nTargets to write prompts for:\n{items_block}"
    )

    llm_by_idx: dict[int, str] = {}
    try:
        parsed, _ = await _run_llm_json(
            session,
            kind="world_onboarding",
            system_prompt=sys_prompt,
            user_content=user_prompt,
            max_output_tokens=2000,
            temperature=0.35,
            timeout=60.0,
        )
        if isinstance(parsed, dict) and isinstance(parsed.get("prompts"), list):
            for p in parsed["prompts"]:
                if isinstance(p, dict) and isinstance(p.get("index"), int) and p.get("prompt"):
                    llm_by_idx[p["index"]] = str(p["prompt"]).strip()
    except Exception as _art_exc:
        # Fallback below uses generic context-derived prompts; log so a dead
        # LLM path is visible instead of silently degrading art suggestions.
        logger.warning("suggest_world_art_prompts_llm_failed", error=str(_art_exc))

    prefix_parts = [p for p in (preset["quality_prefix"], style_hint) if p]
    prefix = ", ".join(prefix_parts)
    out = []
    for item in resolved_targets:
        body = llm_by_idx.get(item["index"]) or item["context"]
        if (
            preset["dialect"] == "danbooru"
            and item["kind"] in ("cover", "map", "location")
            and "no humans" not in body.lower()
        ):
            body = f"scenery, no humans, {body}, no text"
        if item["kind"] == "map" and "no text" not in body.lower():
            body = f"{body}, no text, no letters, no labels, textless map"
        full_prompt = f"{prefix}, {body}" if prefix else body
        neg_prompt = preset["negative_prompt"]
        if item["kind"] == "map":
            extra_map_neg = "text, letters, words, labels, typography, calligraphy, English text, title, banner text"
            neg_prompt = f"{neg_prompt}, {extra_map_neg}" if neg_prompt else extra_map_neg
        out.append(
            {
                "kind": item["kind"],
                "target_id": item["target_id"],
                "label": item["label"],
                "prompt": full_prompt[:700],
                "negative_prompt": neg_prompt,
                "width": item["width"],
                "height": item["height"],
            }
        )

    return {
        "model_family": family,
        "preset": preset,
        "prompts": out,
    }


@router.post("/{world_id}/art-studio/batch-generate")
async def batch_generate_world_art(
    world_id: str,
    req: ArtStudioBatchGenerateRequest,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Queue a batch of ComfyUI jobs (Cover, Map, Locations, Scenarios, NPC Avatars) with full model-family settings."""
    from config import resolve_default_checkpoint
    from core.workflow_builder import build_image_job_workflow
    from services.job_submission_service import JobSubmissionService
    from services.model_availability_service import ModelAvailabilityService

    world = get_or_404(world_repo.get(world_id), "World", world_id)
    if not req.items:
        raise ValidationError("At least one illustration item is required")

    family = (req.model_family or "illustrious").strip().lower()
    preset = WORLD_ART_PRESETS.get(family, WORLD_ART_PRESETS["illustrious"])

    steps = int(req.steps) if req.steps is not None else int(preset["steps"])
    cfg = float(req.cfg) if req.cfg is not None else float(preset["cfg"])
    sampler_name = (req.sampler_name or preset["sampler_name"]).strip()
    scheduler = (req.scheduler or preset["scheduler"]).strip()
    default_neg = req.negative_prompt if req.negative_prompt is not None else preset["negative_prompt"]

    availability = ModelAvailabilityService(session)
    fallback_ckpt = req.checkpoint or resolve_default_checkpoint()
    resolved_ckpt = availability.get_available_checkpoint(fallback_ckpt) or fallback_ckpt

    # Save studio profile on the World so preferences persist
    art_prompts = dict(world.art_prompts or {}) if isinstance(world.art_prompts, dict) else {}
    art_prompts["studio_profile"] = {
        "model_family": family,
        "checkpoint": resolved_ckpt,
        "lora": req.lora or "",
        "style_hint": (req.style_hint or "").strip(),
        "negative_prompt": default_neg,
        "steps": steps,
        "cfg": cfg,
        "sampler_name": sampler_name,
        "scheduler": scheduler,
    }
    world.art_prompts = art_prompts
    world.updated_at = datetime.now(timezone.utc)
    session.add(world)
    session.commit()

    submission = JobSubmissionService(session)
    queued: list[dict] = []
    for item in req.items[:24]:
        kind = (item.kind or "").strip().lower()
        if kind not in _ART_KIND_DIMENSIONS or not (item.prompt or "").strip():
            continue
        def_w, def_h = _ART_KIND_DIMENSIONS[kind]
        w_dim = int(item.width or def_w)
        h_dim = int(item.height or def_h)
        neg = item.negative_prompt if item.negative_prompt is not None else default_neg

        extra_meta: dict = {"world_id": world.id, "art_studio_family": family}
        source = "world_art"
        char_id: str | None = None
        if kind in ("cover", "map"):
            source = "world_art"
            extra_meta["art_kind"] = kind
        elif kind == "location" and item.target_id:
            source = "location_image"
            extra_meta["location_id"] = item.target_id
        elif kind == "scenario" and item.target_id:
            source = "scenario_cover"
            extra_meta["scenario_id"] = item.target_id
        elif kind == "avatar" and item.target_id:
            source = "character_avatar"
            char_id = item.target_id
        elif kind == "persona" and item.target_id:
            source = "persona_avatar"
            extra_meta["persona_id"] = item.target_id
        else:
            continue

        workflow, metadata = build_image_job_workflow(
            prompt=item.prompt.strip(),
            negative=neg,
            checkpoint=resolved_ckpt,
            lora=req.lora or None,
            filename_prefix=f"world_{kind}_{world.id[:8]}",
            width=w_dim,
            height=h_dim,
            steps=steps,
            cfg=cfg,
            sampler_name=sampler_name,
            scheduler=scheduler,
            source=source,
            workspace="roleplay",
            character_id=char_id,
            extra_metadata=extra_meta,
        )
        job = await submission.create_and_enqueue_job(workflow, metadata=metadata, task_type="image")
        queued.append(
            {
                "job_id": job.id,
                "kind": kind,
                "target_id": item.target_id,
                "status": job.status,
            }
        )

    return {
        "world_id": world.id,
        "model_family": family,
        "checkpoint": resolved_ckpt,
        "queued_count": len(queued),
        "jobs": queued,
    }


@router.post("/{world_id}/lorekeeper/consolidate")
async def consolidate_world_memories(
    world_id: str,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Run the off-path Lorekeeper Agent to consolidate and deduplicate long-term character memories.

    The LLM calls stay on the loop (they await `_run_llm_json`); the sync
    segments — member/memory reads, local embedding encodes, delete/commit —
    run in the offload pool with a fresh session each, so nothing sync blocks
    the loop and no session crosses threads (house pattern).
    """
    import asyncio as _asyncio

    from core.entities import CharacterMemory
    from services.world_onboarding_service import _run_llm_json

    world = get_or_404(world_repo.get(world_id), "World", world_id)
    world_name = world.name

    def _load_char_work(char_id: str):
        """(char name, memories) for one character, own session."""
        from infrastructure.database import get_session_sync

        with get_session_sync() as s:
            ch = s.get(Character, char_id)
            mems = list(
                s.exec(
                    select(CharacterMemory)
                    .where(CharacterMemory.character_id == char_id)
                    .order_by(CharacterMemory.created_at.desc())
                    .limit(40)
                ).all()
            )
            return (
                ch.name if ch else "?",
                [(m.id, m.importance, (m.content or "").strip()[:260]) for m in mems],
            )

    def _apply_groups(groups):
        """Apply merged groups; embed off-loop. Returns (n_groups, n_removed)."""
        from infrastructure.database import get_session_sync

        emb_svc = None
        try:
            from services.embedding_service import get_embedding_service

            emb_svc = get_embedding_service()
        except Exception:
            emb_svc = None
        n_groups = 0
        n_removed = 0
        now = datetime.now(timezone.utc)
        with get_session_sync() as s:
            for memo_id, content, imp, drop_ids in groups:
                keeper = s.get(CharacterMemory, memo_id)
                if keeper is None:
                    continue
                vec = emb_svc.generate_embedding(content) if emb_svc is not None else None
                keeper.content = content[:1200]
                keeper.importance = imp
                if vec:
                    keeper.embedding = vec
                keeper.last_accessed_at = now
                s.add(keeper)
                for dup_id in drop_ids:
                    dup = s.get(CharacterMemory, dup_id)
                    if dup is not None:
                        s.delete(dup)
                        n_removed += 1
                n_groups += 1
            s.commit()
        return n_groups, n_removed

    chars = members_of(session, world_id, Character)
    reviewed = 0
    consolidated_groups = 0
    removed_duplicates = 0
    if not chars:
        return {"world_id": world.id, "reviewed": 0, "consolidated_groups": 0, "removed_duplicates": 0}

    import config as _app_config

    from core.entities import AgentProfile

    agent = session.exec(select(AgentProfile).where(AgentProfile.slug == "lorekeeper")).first()
    _blocks = _app_config.get_system_prompt_blocks()
    sys_prompt = (
        _blocks.get("lorekeeper_consolidate")
        or (agent.system_prompt_template if agent and agent.system_prompt_template else None)
        or _app_config.DEFAULT_CONFIG["system_prompts"]["lorekeeper_consolidate"]
    )

    for ch in chars:
        _ch_name, mem_rows = await _asyncio.to_thread(_load_char_work, ch.id)
        if len(mem_rows) < 4:
            continue
        reviewed += len(mem_rows)
        mem_ids = {row[0] for row in mem_rows}
        mem_lines = "\n".join(f"- id={mid} (importance={imp:.2f}): {content}" for mid, imp, content in mem_rows)
        parsed, _ = await _run_llm_json(
            session,
            kind="world_onboarding",
            system_prompt=sys_prompt,
            user_content=f"World: {world_name}\nCharacter: {_ch_name}\n\nMemories:\n{mem_lines}",
            max_output_tokens=1400,
            temperature=0.2,
            timeout=60.0,
        )
        if not isinstance(parsed, dict) or not isinstance(parsed.get("consolidated"), list):
            continue
        groups = []
        for group in parsed["consolidated"]:
            if not isinstance(group, dict):
                continue
            merged_ids = [mid for mid in (group.get("merged_ids") or []) if mid in mem_ids]
            new_content = str(group.get("content") or "").strip()
            if len(merged_ids) < 2 or not new_content:
                continue
            try:
                imp = max(0.1, min(1.0, float(group.get("importance", 0.7))))
            except (TypeError, ValueError, OverflowError):
                imp = 0.7
            groups.append((merged_ids[0], new_content, imp, merged_ids[1:]))
        if groups:
            # Per-character isolation: each character's groups commit in
            # _apply_groups, so one character's embed failure must not 500
            # the request after earlier characters already persisted (the
            # pre-offload code committed once at the end; a failure then
            # rolled everything back). Consolidation is idempotent — a
            # re-run picks up whatever remains.
            try:
                n_groups, n_removed = await _asyncio.to_thread(_apply_groups, groups)
            except Exception as _apply_exc:
                logger.warning(
                    "consolidate_memories_apply_failed",
                    character_id=ch.id,
                    error=str(_apply_exc),
                )
                continue
            consolidated_groups += n_groups
            removed_duplicates += n_removed

    return {
        "world_id": world.id,
        "reviewed": reviewed,
        "consolidated_groups": consolidated_groups,
        "removed_duplicates": removed_duplicates,
    }


_OVERSEER_AUDIT_JOBS: dict[str, dict] = {}
_OVERSEER_AUDIT_TASKS: set = set()


class OverseerAuditRequest(BaseModel):
    async_mode: bool = False


@router.post("/{world_id}/overseer/audit")
async def run_world_lore_overseer(
    world_id: str,
    req: OverseerAuditRequest | None = None,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Run the Lore Overseer (World Judge) agent on an existing World to audit livability and fill concrete gaps.

    When `async_mode: true` is passed, queues the audit in a tracked background
    task and returns `{audit_job_id, status: "running"}` immediately so clients
    can poll `GET /api/v2/worlds/{world_id}/overseer/audit/{audit_job_id}` without
    hitting reverse-proxy request timeouts.
    """
    import asyncio
    import uuid as _uuid

    get_or_404(world_repo.get(world_id), "World", world_id)
    from services.world_architect import run_overseer_on_world

    if not (req and req.async_mode):
        return await run_overseer_on_world(session, world_id)

    job_id = str(_uuid.uuid4())
    _OVERSEER_AUDIT_JOBS[job_id] = {
        "audit_job_id": job_id,
        "world_id": world_id,
        "status": "running",
        "result": None,
        "error": None,
    }
    # Bound in-memory history
    if len(_OVERSEER_AUDIT_JOBS) > 50:
        for old_k in list(_OVERSEER_AUDIT_JOBS.keys())[:-50]:
            _OVERSEER_AUDIT_JOBS.pop(old_k, None)

    async def _run_bg() -> None:
        from infrastructure.deps import get_session_context

        try:
            async with get_session_context() as bg_session:
                res = await run_overseer_on_world(bg_session, world_id)
            _OVERSEER_AUDIT_JOBS[job_id]["status"] = "completed"
            _OVERSEER_AUDIT_JOBS[job_id]["result"] = res
        except Exception as exc:
            logger.warning("overseer_audit_bg_failed", world_id=world_id, job_id=job_id, error=str(exc))
            _OVERSEER_AUDIT_JOBS[job_id]["status"] = "failed"
            _OVERSEER_AUDIT_JOBS[job_id]["error"] = str(exc)[:300]

    task = asyncio.create_task(_run_bg())
    _OVERSEER_AUDIT_TASKS.add(task)
    task.add_done_callback(_OVERSEER_AUDIT_TASKS.discard)
    return _OVERSEER_AUDIT_JOBS[job_id]


@router.get("/{world_id}/overseer/audit/{audit_job_id}")
def get_world_lore_overseer_status(
    world_id: str,
    audit_job_id: str,
):
    """Poll status of a background Lore Overseer audit."""
    rec = _OVERSEER_AUDIT_JOBS.get(audit_job_id)
    if not rec or rec.get("world_id") != world_id:
        raise NotFoundError("OverseerAuditJob", audit_job_id)
    return rec


@router.post("/{world_id}/reroll")
async def reroll_world(
    world_id: str,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Single-click Full Reroll of an existing World using the uncapped 3-Wave Architect & 30-45 Encyclopedia Lorebook."""
    get_or_404(world_repo.get(world_id), "World", world_id)
    from services.world_architect import reroll_world_from_scratch

    return await reroll_world_from_scratch(session, world_id)


class PromoteDiscoveredNpcRequest(BaseModel):
    name: str
    summary: str | None = None
    default_location: str | None = None
    chat_id: str | None = None
    cast_tier: str = "role"  # "role" (Tier 1 one-job NPC) | "main" (Tier 2 full cast)
    presence_kind: str = "person"
    binding_scope: str | None = None
    role_function: str | None = None


@router.post("/{world_id}/npcs/promote")
def promote_discovered_npc(
    world_id: str,
    payload: PromoteDiscoveredNpcRequest,
    session: Session = Depends(get_session),
    world_repo: WorldRepository = Depends(get_world_repo),
):
    """Promote an emergent Extra or discovered NPC into a Tier 1 Role NPC or Tier 2 Main Cast Character."""
    world = get_or_404(world_repo.get(world_id), "World", world_id)
    clean_name = (payload.name or "").strip()
    if not clean_name:
        raise ValidationError("NPC name is required")

    target_tier = (payload.cast_tier or "role").strip().lower()
    if target_tier not in Character.CAST_TIERS:
        raise ValidationError(f"cast_tier must be one of {list(Character.CAST_TIERS)}")
    target_kind = (payload.presence_kind or "person").strip().lower()
    if target_kind not in Character.PRESENCE_KINDS:
        raise ValidationError(f"presence_kind must be one of {list(Character.PRESENCE_KINDS)}")
    target_scope = (payload.binding_scope or ("location" if target_tier == "role" else "world")).strip().lower()
    if target_scope not in Character.BINDING_SCOPES:
        raise ValidationError(f"binding_scope must be one of {list(Character.BINDING_SCOPES)}")

    existing = session.exec(
        select(Character).where(
            Character.world_id == world_id,
            func.lower(Character.name) == clean_name.lower(),
        )
    ).first()
    now = datetime.now(timezone.utc)
    if existing is None:
        lorebooks = members_of(session, world_id, Lorebook)
        summary_text = (payload.summary or "").strip() or f"A recurring character encountered in {world.name}."
        existing = Character(
            name=clean_name[:80],
            summary=summary_text[:300],
            description=summary_text,
            presence_kind=target_kind,
            cast_tier=target_tier,
            binding_scope=target_scope,
            role_function=((payload.role_function or payload.summary or "").strip()[:240] or None),
            default_location=(payload.default_location or "").strip() or None,
            world_id=world_id,
            lorebook_ids=[lb.id for lb in lorebooks],
            created_at=now,
            updated_at=now,
        )
        session.add(existing)
        session.flush()
    else:
        # Allow upgrading an existing Role NPC to Main Cast (or updating its role_function).
        if target_tier == "main" and getattr(existing, "cast_tier", None) == "role":
            existing.cast_tier = "main"
            existing.binding_scope = "world"
        if payload.role_function:
            existing.role_function = payload.role_function.strip()[:240]
        existing.updated_at = now
        session.add(existing)
        session.flush()

    # Remove from chat's discovered_npcs and scene_extras lists if chat_id was supplied
    if payload.chat_id:
        chat = session.get(Chat, payload.chat_id)
        if chat and isinstance(chat.state_snapshot, dict):
            from services.updater_service import snapshot_copy

            snap = snapshot_copy(chat.state_snapshot)
            changed = False
            for list_key in ("discovered_npcs", "scene_extras"):
                items = snap.get(list_key)
                if isinstance(items, list):
                    filtered = [
                        d
                        for d in items
                        if not (isinstance(d, dict) and str(d.get("name") or "").strip().lower() == clean_name.lower())
                    ]
                    if len(filtered) != len(items):
                        snap[list_key] = filtered
                        changed = True
            if changed:
                chat.state_snapshot = snap
                chat.updated_at = now
                session.add(chat)

    session.commit()
    session.refresh(existing)
    return {
        "promoted": True,
        "character": {
            "id": existing.id,
            "name": existing.name,
            "cast_tier": existing.cast_tier or "main",
            "presence_kind": existing.presence_kind or "person",
            "binding_scope": existing.binding_scope or "world",
            "role_function": existing.role_function,
            "summary": existing.summary,
            "default_location": existing.default_location,
            "world_id": existing.world_id,
        },
    }


@router.post("/{world_id}/generate-starter-art")
async def generate_world_starter_art(
    world_id: str,
    max_locations: int = 4,
    max_portraits: int = 3,
    session: Session = Depends(get_session),
):
    """Queue style-matched starter backdrops & missing secondary NPC portraits for a world.

    Gracefully skips and reports when no image-capable provider is enabled/online.
    """
    from core.entities import Provider as _Provider
    from services.image_submission import submit_image_job
    from services.model_availability_service import ModelAvailabilityService

    world = session.get(World, world_id)
    if not world:
        raise NotFoundError("World", world_id)
    style_tokens = str(((world.art_prompts or {}).get("style_tokens")) or "").strip()
    enabled_img_providers = [
        p
        for p in session.exec(select(_Provider)).all()
        if getattr(p, "enabled", False)
        and str(getattr(p, "type", "")).lower() in ("modal", "beam", "direct_url", "remote_comfy", "remote_hybrid")
    ]
    if not enabled_img_providers:
        return {
            "world_id": world.id,
            "queued_jobs": [],
            "skipped": True,
            "reason": "No enabled image provider available",
        }

    ckpt = None
    try:
        avail = ModelAvailabilityService(session).list_available_checkpoints()
        if avail:
            ckpt = avail[0] if isinstance(avail[0], str) else avail[0].get("name")
    except Exception:
        ckpt = None

    queued: list[dict] = []
    locs = [
        l for l in session.exec(select(Location).where(Location.world_id == world.id)).all()
        if not l.image_path and "auto-discovered" not in (l.tags or [])
    ]
    for loc in locs[: max(0, min(8, max_locations))]:
        prompt = (loc.image_prompt or f"scenic environment art of {loc.name} in {world.name}, atmospheric lighting, no characters").strip()
        if style_tokens and style_tokens.split(",")[0].strip().lower() not in prompt.lower():
            prompt = f"{prompt}, {style_tokens}"
        try:
            job = await submit_image_job(
                session,
                prompt=prompt[:900],
                checkpoint=ckpt,
                filename_prefix="LocationArt",
                source="location_image",
                workspace="world",
                extra_metadata={"location_id": loc.id, "world_id": world.id},
            )
            queued.append({"kind": "location", "id": loc.id, "name": loc.name, "job_id": job.id})
        except Exception as exc:
            queued.append({"kind": "location", "id": loc.id, "name": loc.name, "error": str(exc)[:160]})

    chars = [
        c for c in session.exec(select(Character).where(Character.world_id == world.id)).all()
        if not c.avatar_path and (c.presence_kind or "person") == "person"
    ]
    for ch in chars[: max(0, min(6, max_portraits))]:
        tags = ", ".join(ch.visual_tags or [])
        prompt = f"portrait of {ch.name}, {tags or (ch.summary or ch.description or '')[:220]}, expressive upper body"
        if style_tokens:
            prompt = f"{prompt}, {style_tokens}"
        try:
            job = await submit_image_job(
                session,
                prompt=prompt[:900],
                checkpoint=ckpt,
                filename_prefix="CharPortrait",
                source="character_avatar",
                workspace="world",
                character_id=ch.id,
                extra_metadata={"character_id": ch.id, "world_id": world.id},
            )
            queued.append({"kind": "character", "id": ch.id, "name": ch.name, "job_id": job.id})
        except Exception as exc:
            queued.append({"kind": "character", "id": ch.id, "name": ch.name, "error": str(exc)[:160]})

    return {
        "world_id": world.id,
        "queued_jobs": queued,
        "skipped": False,
    }
