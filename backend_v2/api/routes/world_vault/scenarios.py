from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, model_validator
from sqlmodel import Session, select
from typing import Any, Literal

from api.deps import get_scenario_repo, get_session
from api.routes.world_vault.list_pagination import (
    page_params,
    set_page_headers,
    total_rows,
)
from api.routes.world_vault.crud_tails import apply_update, delete_entity, get_or_404, persist_new
from api.routes.world_vault.update_guards import reject_explicit_null
from infrastructure.repositories.scenario_repo import ScenarioRepository
from services.scenario_launch import (
    LaunchScenarioRequest as _LaunchScenarioRequest,
    launch_scenario_bundle as _launch_scenario_bundle,
)
from services.world_ownership import assert_world_compatible, require_world, resolve_world_or_bucket
from core.entities import Chat, Scenario, Story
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


@router.post("/{scenario_id}/launch")
def launch_scenario(
    scenario_id: str,
    req: _LaunchScenarioRequest | None = None,
    session: Session = Depends(get_session),
    scenario_repo: ScenarioRepository = Depends(get_scenario_repo),
):
    """Launch a new Chat or Story directly from a Scenario bundle (1-click entry)."""
    scenario = get_or_404(scenario_repo.get(scenario_id), "Scenario", scenario_id)
    return _launch_scenario_bundle(session, scenario, req or _LaunchScenarioRequest())
