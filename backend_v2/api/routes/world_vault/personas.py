from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, field_validator, model_validator
from sqlmodel import Session

from api.deps import get_session, get_persona_repo
from api.routes.world_vault.list_pagination import (
    page_params,
    set_page_headers,
    total_rows,
)
from api.routes.world_vault.crud_tails import apply_update, delete_entity, get_or_404, persist_new
from api.routes.world_vault.update_guards import reject_explicit_null
from core.entities import Persona
from core.exceptions import ValidationError
from infrastructure.repositories.persona_repo import PersonaRepository
from services.world_ownership import require_world, resolve_world_or_bucket

router = APIRouter()


class PersonaUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    world_id: str | None = None

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v):
        if v is not None and not v.strip():
            raise ValueError("Persona name cannot be blank")
        return v

    @model_validator(mode="after")
    def _reject_null_name(self):
        # The field validator above only sees strings; an explicit `null` used
        # to pass and then `.strip()` in the route raised AttributeError (500).
        reject_explicit_null(self, ("name",))
        return self


class PersonaCreate(BaseModel):
    """Create body for POST /personas. See `CharacterCreateRequest`."""

    model_config = {"extra": "forbid"}

    name: str
    description: str | None = None
    world_id: str | None = None


@router.get("", response_model=list[Persona])
def list_personas(
    response: Response,
    session: Session = Depends(get_session),
    persona_repo: PersonaRepository = Depends(get_persona_repo),
    page: tuple[int | None, int] = Depends(page_params),
):
    """Every persona, or one page of them (see `list_pagination`)."""
    limit, offset = page
    personas = persona_repo.list() if limit is None else persona_repo.list_page(limit, offset)
    set_page_headers(
        response,
        total=total_rows(session, Persona),
        limit=limit,
        offset=offset,
        returned=len(personas),
    )
    return list(personas)


@router.post("", response_model=Persona)
def create_persona(
    payload: PersonaCreate,
    session: Session = Depends(get_session),
    persona_repo: PersonaRepository = Depends(get_persona_repo),
):
    if not (payload.name or "").strip():
        raise ValidationError("Persona name is required")
    payload.world_id = resolve_world_or_bucket(session, payload.world_id)
    persona = Persona(**{**payload.model_dump(), "name": payload.name.strip()})
    return persist_new(session, persona)


@router.get("/{persona_id}", response_model=Persona)
def get_persona(
    persona_id: str,
    persona_repo: PersonaRepository = Depends(get_persona_repo),
):
    return get_or_404(persona_repo.get(persona_id), "Persona", persona_id)


@router.put("/{persona_id}", response_model=Persona)
def update_persona(
    persona_id: str,
    update_data: PersonaUpdate,
    session: Session = Depends(get_session),
    persona_repo: PersonaRepository = Depends(get_persona_repo),
):
    persona = get_or_404(persona_repo.get(persona_id), "Persona", persona_id)
    if update_data.world_id is not None:
        require_world(session, update_data.world_id)
    return apply_update(
        session,
        persona,
        update_data,
        world=True,
        allowed={"name", "description"},
        transforms={"name": lambda v: v.strip()},
    )


@router.delete("/{persona_id}")
def delete_persona(
    persona_id: str,
    session: Session = Depends(get_session),
    persona_repo: PersonaRepository = Depends(get_persona_repo),
):
    persona = get_or_404(persona_repo.get(persona_id), "Persona", persona_id)
    # Chats referencing this persona keep their per-chat strings; the link is dropped.
    return delete_entity(session, persona, kind="persona", label="Persona")
