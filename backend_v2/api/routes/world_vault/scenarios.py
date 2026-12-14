from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, model_validator
from sqlmodel import Session, select
from typing import Any, Literal
import copy
from datetime import datetime, timezone

from api.deps import get_scenario_repo, get_session
from api.routes.world_vault.list_pagination import (
    page_params,
    set_page_headers,
    total_rows,
)
from api.routes.world_vault.crud_tails import apply_update, delete_entity, get_or_404, persist_new
from api.routes.world_vault.update_guards import reject_explicit_null
from infrastructure.repositories.scenario_repo import ScenarioRepository
from services.world_ownership import assert_world_compatible, link_to_world, require_world, resolve_world_or_bucket
from core.entities import (
    Character,
    Chat,
    Location,
    Message,
    MessageKind,
    MessageRole,
    Persona,
    Scenario,
    Story,
    StoryBeat,
    StoryBeatRole,
    StoryChapter,
    Timeline,
    TimelineCommit,
    World,
)
from core.exceptions import NotFoundError

router = APIRouter()


class ScenarioCreate(BaseModel):
    """Create body for POST /scenarios. See `CharacterCreateRequest`."""

    model_config = {"extra": "forbid"}

    name: str
    description: str | None = None
    prompt_template: str
    default_checkpoint: str | None = None
    default_voice_profile: str | None = None
    # Which World this entity belongs to. Ownership of record lives on the
    # member, not in an array on the `worlds` row — see `services/
    # world_ownership.py`. Absent means "leave alone"; an explicit null detaches.
    world_id: str | None = None
    # Display grouping for greeting-variant rows (see `Scenario.group_id`).
    # Without this field the create route's primary-promotion check
    # (`scenario.is_primary and scenario.group_id`) could never fire on
    # create — `group_id` was always None from `payload.model_dump()`.
    group_id: str | None = None
    is_primary: bool = False
    scenario_kind: Literal["opening", "transfer"] = "opening"
    character_ids: list[str] = Field(default_factory=list)
    character_id: str | None = None
    location_id: str | None = None
    start_day: int | None = Field(default=None, ge=1, le=2_147_483_647)
    start_tick: int | None = Field(default=None, ge=0)
    start_phase: str | None = None
    lorebook_ids: list[str] = Field(default_factory=list)
    suggested_persona_id: str | None = None
    opening_message: str | None = None
    initial_state_snapshot: dict[str, Any] = Field(default_factory=dict)
    cover_image_path: str | None = None
    source_timeline_id: str | None = None
    source_commit_id: str | None = None
    handoff_summary: str | None = None


class ScenarioUpdate(BaseModel):
    """Strict optional-field update model for PUT/PATCH /scenarios/{id}.

    `default_checkpoint` and `default_voice_profile` were missing here even
    though `Scenario` declares them and the Scenarios page renders both in its
    edit form. Pydantic's default `extra='ignore'` dropped them, the route
    returned 200, the UI toasted "Scenario updated", and the values never
    changed — every field in the form after the third was uneditable from the
    moment the scenario was created. `extra="forbid"` so the next missing field
    is a 422 instead of another silent no-op.
    """

    model_config = {"extra": "forbid"}

    name: str | None = None
    description: str | None = None
    prompt_template: str | None = None
    default_checkpoint: str | None = None
    default_voice_profile: str | None = None
    # Which World this entity belongs to. Ownership of record lives on the
    # member, not in an array on the `worlds` row — see `services/
    # world_ownership.py`. Absent means "leave alone"; an explicit null detaches.
    world_id: str | None = None
    # Display grouping (see `Scenario.group_id`); settable so a hand-made
    # scenario can join a greeting group and take primacy in it.
    group_id: str | None = None
    # Mark this row its group's canonical opening; setting it clears the
    # flag on every sibling in the same group (see the update route).
    is_primary: bool | None = None
    scenario_kind: Literal["opening", "transfer"] | None = None
    character_ids: list[str] | None = None
    character_id: str | None = None
    location_id: str | None = None
    start_day: int | None = Field(default=None, ge=1, le=2_147_483_647)
    start_tick: int | None = Field(default=None, ge=0)
    start_phase: str | None = None
    lorebook_ids: list[str] | None = None
    suggested_persona_id: str | None = None
    opening_message: str | None = None
    initial_state_snapshot: dict[str, Any] | None = None
    cover_image_path: str | None = None
    source_timeline_id: str | None = None
    source_commit_id: str | None = None
    handoff_summary: str | None = None

    @model_validator(mode="after")
    def _reject_null_required(self):
        # `name`, `prompt_template` and `is_primary` are NOT NULL; an
        # explicit null would reach `commit()` as an IntegrityError (500)
        # and poison the session.
        reject_explicit_null(self, ("name", "prompt_template", "is_primary", "scenario_kind"))
        return self


@router.get("", response_model=list[Scenario])
def list_scenarios(
    response: Response,
    world_id: str | None = None,
    scenario_kind: str | None = None,
    session: Session = Depends(get_session),
    scenario_repo: ScenarioRepository = Depends(get_scenario_repo),
    page: tuple[int | None, int] = Depends(page_params),
):
    """Every scenario, or one page of them (optionally filtered by world_id / scenario_kind)."""
    limit, offset = page
    if world_id is not None or scenario_kind is not None:
        stmt = select(Scenario)
        if world_id is not None:
            stmt = stmt.where(Scenario.world_id == world_id)
        if scenario_kind is not None:
            stmt = stmt.where(Scenario.scenario_kind == scenario_kind)
        stmt = stmt.order_by(Scenario.is_primary.desc(), Scenario.created_at.desc())
        # SQL-side count + window (audit A-4): was load-all-then-slice.
        from sqlalchemy import func as _func

        total = int(session.exec(select(_func.count()).select_from(stmt.subquery())).one() or 0)
        if limit is None:
            scenarios = list(session.exec(stmt).all())
        else:
            scenarios = list(session.exec(stmt.limit(limit).offset(offset)).all())
    else:
        scenarios = scenario_repo.list() if limit is None else scenario_repo.list_page(limit, offset)
        total = total_rows(session, Scenario)
    set_page_headers(
        response,
        total=total,
        limit=limit,
        offset=offset,
        returned=len(scenarios),
    )
    return list(scenarios)


def _clear_group_primaries(session: Session, scenario: Scenario) -> None:
    """Unmark every other primary in `scenario`'s group (one canonical opening)."""
    if not scenario.group_id:
        return
    from sqlmodel import select

    for sibling in session.exec(
        select(Scenario).where(
            Scenario.group_id == scenario.group_id, Scenario.id != scenario.id, Scenario.is_primary.is_(True)
        )
    ).all():
        sibling.is_primary = False
        session.add(sibling)


@router.post("", response_model=Scenario)
def create_scenario(
    payload: ScenarioCreate,
    session: Session = Depends(get_session),
    scenario_repo: ScenarioRepository = Depends(get_scenario_repo),
):
    require_world(session, payload.world_id)
    payload.world_id = resolve_world_or_bucket(session, payload.world_id)
    scenario = Scenario(**payload.model_dump())
    if scenario.is_primary and scenario.group_id:
        _clear_group_primaries(session, scenario)
    return persist_new(session, scenario)


@router.get("/{scenario_id}", response_model=Scenario)
def get_scenario(
    scenario_id: str,
    session: Session = Depends(get_session),
    scenario_repo: ScenarioRepository = Depends(get_scenario_repo),
):
    return get_or_404(scenario_repo.get(scenario_id), "Scenario", scenario_id)


@router.put("/{scenario_id}", response_model=Scenario)
def update_scenario(
    scenario_id: str,
    update_data: ScenarioUpdate,
    session: Session = Depends(get_session),
    scenario_repo: ScenarioRepository = Depends(get_scenario_repo),
):
    scenario = get_or_404(scenario_repo.get(scenario_id), "Scenario", scenario_id)
    if update_data.is_primary:
        _clear_group_primaries(session, scenario)
    return apply_update(
        session,
        scenario,
        update_data,
        world=True,
        allowed={
            "name",
            "description",
            "prompt_template",
            "default_checkpoint",
            "default_voice_profile",
            "group_id",
            "is_primary",
            "scenario_kind",
            "character_ids",
            "character_id",
            "location_id",
            "start_day",
            "start_tick",
            "start_phase",
            "lorebook_ids",
            "suggested_persona_id",
            "opening_message",
            "initial_state_snapshot",
            "cover_image_path",
            "source_timeline_id",
            "source_commit_id",
            "handoff_summary",
        },
    )


@router.delete("/{scenario_id}")
def delete_scenario(
    scenario_id: str,
    session: Session = Depends(get_session),
    scenario_repo: ScenarioRepository = Depends(get_scenario_repo),
):
    scenario = get_or_404(scenario_repo.get(scenario_id), "Scenario", scenario_id)
    return delete_entity(session, scenario, kind="scenario", label="Scenario")


class ApplyScenarioRequest(BaseModel):
    target_type: Literal["chat", "story"]
    target_id: str


def _append_directive(existing: str | None, directive: str | None) -> str | None:
    """Add a scenario directive to a chat's existing append block.

    Re-applying the same scenario is a no-op rather than a duplicate, so a user
    who clicks Apply twice does not pay for the same paragraph twice.
    """
    directive = (directive or "").strip()
    if not directive:
        return existing
    if not existing or not existing.strip():
        return directive
    if directive in existing:
        return existing
    return f"{existing.rstrip()}\n\n{directive}"


@router.post("/{scenario_id}/apply")
def apply_scenario(
    scenario_id: str,
    req: ApplyScenarioRequest,
    session: Session = Depends(get_session),
    scenario_repo: ScenarioRepository = Depends(get_scenario_repo),
):
    """Apply a scenario's prompt_template and defaults to a chat or story."""
    scenario = scenario_repo.get(scenario_id)
    if not scenario:
        raise NotFoundError("Scenario", scenario_id)

    result = {"scenario_id": scenario_id, "scenario_name": scenario.name}
    if scenario.default_checkpoint:
        result["default_checkpoint"] = scenario.default_checkpoint
    if scenario.default_voice_profile:
        result["default_voice_profile"] = scenario.default_voice_profile

    if req.target_type == "chat":
        chat = session.get(Chat, req.target_id)
        if not chat:
            raise NotFoundError("Chat", req.target_id)
        # Same border as every other attachment: a foreign scenario's text
        # must not land in this chat's prompt without a crossover grant.
        assert_world_compatible(session, scenario, chat.world_id, kind="Scenario")
        # `append_system_prompt`, NOT `system_prompt_override`.
        #
        # The override *replaces* everything character-related:
        # `build_system_prompt_sections` breaks out of the character loop when
        # it is set, and separately gates `mes_example` on its absence. So
        # clicking "Apply" on this page — a button labelled as adding a
        # directive — silently removed the character's description, personality,
        # scenario, system_prompt, append_system_prompt and example dialogue
        # from every subsequent turn of that chat, with nothing shown to the
        # user and no log line. The chat simply started answering out of
        # character.
        #
        # The override is still the right tool for its actual purpose, which is
        # the explicit "Chat Prompt" tab, and its replace-semantics are
        # documented in the builder. What was wrong was this button reaching
        # for it.
        chat.scenario_id = scenario_id
        chat.append_system_prompt = _append_directive(chat.append_system_prompt, scenario.prompt_template)
        session.add(chat)
        session.commit()
        session.refresh(chat)
        result["applied_to"] = "chat"
        result["chat_id"] = req.target_id
        result["applied_via"] = "append_system_prompt"
    elif req.target_type == "story":
        story = session.get(Story, req.target_id)
        if not story:
            raise NotFoundError("Story", req.target_id)
        assert_world_compatible(session, scenario, story.world_id, kind="Scenario")
        story.scenario_id = scenario_id
        session.add(story)
        session.commit()
        session.refresh(story)
        result["applied_to"] = "story"
        result["story_id"] = req.target_id

    return result


class LaunchScenarioRequest(BaseModel):
    """Launch a Chat or Story directly from a Scenario bundle (opening or transfer)."""

    mode: Literal["chat", "story"] = "chat"
    name: str | None = None
    persona_id: str | None = None
    persona_name: str | None = None
    character_ids: list[str] | None = None
    location_id: str | None = None
    start_day: int | None = Field(default=None, ge=1, le=2_147_483_647)
    start_tick: int | None = Field(default=None, ge=0)
    start_phase: str | None = None
    lorebook_ids: list[str] | None = None


def launch_scenario_bundle(
    session: Session,
    scenario: Scenario,
    req: LaunchScenarioRequest,
) -> dict[str, Any]:
    """Create a live Chat or Story + Timeline from a Scenario bundle."""
    from services import timeline_service as _ts
    from services.chat_utils import substitute_tavern_vars
    from services.updater_service import seed_initial_state_snapshot, snapshot_copy

    world = session.get(World, scenario.world_id)
    cal = _ts.resolve_calendar(world)

    # Resolve cast: explicit override -> scenario.character_ids -> [scenario.character_id] -> world characters
    cast_ids: list[str] = []
    if req.character_ids is not None:
        cast_ids = [cid for cid in req.character_ids if cid]
    elif scenario.character_ids:
        cast_ids = [cid for cid in scenario.character_ids if cid]
    elif scenario.character_id:
        cast_ids = [scenario.character_id]
    if not cast_ids and world:
        world_chars = session.exec(select(Character).where(Character.world_id == world.id)).all()
        if world_chars:
            cast_ids = [world_chars[0].id]

    primary_char = session.get(Character, cast_ids[0]) if cast_ids else None
    additional_char_ids = cast_ids[1:] if len(cast_ids) > 1 else []

    # Resolve persona: explicit override -> scenario.suggested_persona_id -> world persona -> None
    persona_id = req.persona_id if req.persona_id is not None else scenario.suggested_persona_id
    persona = session.get(Persona, persona_id) if persona_id else None
    if persona is None and req.persona_id is None and world:
        world_persona = session.exec(select(Persona).where(Persona.world_id == world.id)).first()
        if world_persona is not None:
            persona = world_persona
            persona_id = world_persona.id
    effective_persona_name = (req.persona_name or "").strip() or (persona.name if persona else "User")
    effective_persona_desc = persona.description if persona else None

    # Resolve location
    loc_id = req.location_id if req.location_id is not None else scenario.location_id
    loc = session.get(Location, loc_id) if loc_id else None
    if loc is None and world:
        loc = session.exec(select(Location).where(Location.world_id == world.id)).first()
        loc_id = loc.id if loc else None
    loc_label = (
        loc.name
        if loc
        else (primary_char.default_location if primary_char and primary_char.default_location else "Starting Scene")
    )

    # Resolve start clock
    start_day = req.start_day if req.start_day is not None else (scenario.start_day or 1)
    start_phase = (
        req.start_phase or scenario.start_phase or (cal["phases"][0]["name"] if cal.get("phases") else "Evening")
    )
    start_tick = (
        req.start_tick
        if req.start_tick is not None
        else (scenario.start_tick if scenario.start_tick is not None else _ts.tick_of_phase(cal, start_phase))
    )
    start_phase = _ts.phase_at_tick(cal, start_tick)
    story_time_label = _ts.format_clock_tick(world, start_day, start_tick)

    # Resolve lorebooks
    lorebook_ids = list(req.lorebook_ids) if req.lorebook_ids is not None else list(scenario.lorebook_ids or [])

    # Resolve state snapshot (transfer inherits source commit snapshot; opening seeds fresh)
    base_snap: dict[str, Any] = {}
    source_commit = session.get(TimelineCommit, scenario.source_commit_id) if scenario.source_commit_id else None
    source_timeline = session.get(Timeline, scenario.source_timeline_id) if scenario.source_timeline_id else None
    if isinstance(scenario.initial_state_snapshot, dict) and scenario.initial_state_snapshot:
        base_snap = snapshot_copy(scenario.initial_state_snapshot)
    elif source_commit is not None:
        _csnap, _ = _ts.snapshot_at(session, source_commit)
        if isinstance(_csnap, dict):
            base_snap = snapshot_copy(
                _csnap.get("state_snapshot") if isinstance(_csnap.get("state_snapshot"), dict) else _csnap
            )

    if not base_snap:
        base_snap = seed_initial_state_snapshot(
            session=session,
            character=primary_char,
            scenario=scenario,
            persona=persona,
            story_location=loc_label,
            story_time=start_phase,
            start_day=start_day,
            start_tick=start_tick,
        )
    else:
        wc = dict(base_snap.get("world_clock") or {})
        wc["day"] = start_day
        wc["tick"] = start_tick
        wc["time_of_day"] = start_phase
        wc["location"] = loc_label
        base_snap["world_clock"] = wc

    now = datetime.now(timezone.utc)
    launch_title = (req.name or "").strip() or scenario.name

    # Opening text
    raw_opening = (scenario.opening_message or "").strip()
    if not raw_opening and scenario.scenario_kind == "opening" and primary_char and primary_char.first_mes:
        raw_opening = primary_char.first_mes.strip()
    if raw_opening:
        raw_opening = substitute_tavern_vars(
            raw_opening,
            char=primary_char.name if primary_char else "Character",
            user=effective_persona_name,
        )

    if req.mode == "chat":
        chat = Chat(
            name=launch_title,
            character_id=primary_char.id if primary_char else None,
            additional_character_ids=additional_char_ids,
            world_id=scenario.world_id,
            scenario_id=scenario.id,
            persona_id=persona_id,
            persona_name=effective_persona_name,
            persona_description=effective_persona_desc,
            location_id=loc_id,
            story_location=loc_label,
            story_time=story_time_label,
            active_lorebook_ids=lorebook_ids,
            append_system_prompt=(scenario.prompt_template or "").strip() or None,
            state_snapshot=copy.deepcopy(base_snap),
            created_at=now,
            updated_at=now,
        )
        session.add(chat)
        session.flush()
        link_to_world(session, chat, scenario.world_id)

        if source_timeline is not None and source_commit is not None:
            tl = _ts.fork_timeline(
                session,
                source_timeline,
                at_commit=source_commit,
                new_name=launch_title,
                chat_id=chat.id,
                start_day=start_day,
                start_phase=start_phase,
                start_tick=start_tick,
                start_location_id=loc_id,
                start_location_label=loc_label,
                initial_snapshot=base_snap,
            )
        else:
            tl = _ts.create_timeline(
                session,
                world_id=scenario.world_id,
                kind="chat",
                chat_id=chat.id,
                name=launch_title,
                start_day=start_day,
                start_phase=start_phase,
                start_tick=start_tick,
                start_location_id=loc_id,
                start_location_label=loc_label,
                initial_snapshot=base_snap,
            )
        chat.timeline_id = tl.id
        session.add(chat)

        if scenario.handoff_summary and scenario.handoff_summary.strip():
            session.add(
                Message(
                    chat_id=chat.id,
                    role=MessageRole.SYSTEM,
                    kind=MessageKind.SYSTEM,
                    content=f"[Previously on this timeline]\n{scenario.handoff_summary.strip()}",
                    message_metadata={"transfer_scenario_id": scenario.id},
                    created_at=now,
                )
            )
        if raw_opening:
            session.add(
                Message(
                    chat_id=chat.id,
                    role=MessageRole.CHAR,
                    kind=MessageKind.CHAR,
                    content=raw_opening,
                    speaker_id=primary_char.id if primary_char else None,
                    speaker_name=primary_char.name if primary_char else None,
                    created_at=now,
                )
            )
        session.commit()
        session.refresh(chat)
        return {
            "mode": "chat",
            "chat_id": chat.id,
            "story_id": None,
            "timeline_id": tl.id,
            "scenario_id": scenario.id,
        }

    # Story mode
    story = Story(
        title=launch_title,
        description=scenario.description or scenario.handoff_summary or "",
        world_id=scenario.world_id,
        scenario_id=scenario.id,
        character_ids=cast_ids,
        location_ids=[loc_id] if loc_id else [],
        lorebook_ids=lorebook_ids,
        state_snapshot=copy.deepcopy(base_snap),
        statekeeper_enabled=True,
        created_at=now,
        updated_at=now,
    )
    session.add(story)
    session.flush()
    link_to_world(session, story, scenario.world_id)

    if source_timeline is not None and source_commit is not None:
        tl = _ts.fork_timeline(
            session,
            source_timeline,
            at_commit=source_commit,
            new_name=launch_title,
            story_id=story.id,
            start_day=start_day,
            start_phase=start_phase,
            start_tick=start_tick,
            start_location_id=loc_id,
            start_location_label=loc_label,
            initial_snapshot=base_snap,
        )
    else:
        tl = _ts.create_timeline(
            session,
            world_id=scenario.world_id,
            kind="story",
            story_id=story.id,
            name=launch_title,
            start_day=start_day,
            start_phase=start_phase,
            start_tick=start_tick,
            start_location_id=loc_id,
            start_location_label=loc_label,
            initial_snapshot=base_snap,
        )
    story.timeline_id = tl.id
    session.add(story)

    seed_prose = "\n\n".join(filter(None, [(scenario.handoff_summary or "").strip(), raw_opening]))
    chapter = StoryChapter(
        story_id=story.id,
        chapter_number=1,
        title="Chapter 1",
        content=seed_prose,
        created_at=now,
        updated_at=now,
    )
    session.add(chapter)
    session.flush()
    if seed_prose:
        session.add(
            StoryBeat(
                chapter_id=chapter.id,
                position=0,
                role=StoryBeatRole.NARRATOR,
                content=seed_prose,
                created_at=now,
            )
        )
    session.commit()
    session.refresh(story)
    return {
        "mode": "story",
        "chat_id": None,
        "story_id": story.id,
        "timeline_id": tl.id,
        "scenario_id": scenario.id,
    }


@router.post("/{scenario_id}/launch")
def launch_scenario(
    scenario_id: str,
    req: LaunchScenarioRequest | None = None,
    session: Session = Depends(get_session),
    scenario_repo: ScenarioRepository = Depends(get_scenario_repo),
):
    """Launch a new Chat or Story directly from a Scenario bundle (1-click entry)."""
    scenario = get_or_404(scenario_repo.get(scenario_id), "Scenario", scenario_id)
    return launch_scenario_bundle(session, scenario, req or LaunchScenarioRequest())
