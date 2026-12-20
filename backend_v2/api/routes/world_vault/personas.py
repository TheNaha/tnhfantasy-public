from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, field_validator, model_validator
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
from core.exceptions import NotFoundError, ValidationError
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


class PersonaJournalEntryCreate(BaseModel):
    note: str = Field(min_length=1, max_length=2000)
    world_id: str | None = None
    world_name: str | None = None
    chat_id: str | None = None
    entry_kind: str = Field(default="note", max_length=32)


class PersonaTravelWorldRequest(BaseModel):
    world_id: str = Field(min_length=1)
    character_id: str | None = None
    travel_note: str | None = Field(default=None, max_length=500)


@router.get("/{persona_id}/journal")
def list_persona_journal(
    persona_id: str,
    persona_repo: PersonaRepository = Depends(get_persona_repo),
):
    persona = get_or_404(persona_repo.get(persona_id), "Persona", persona_id)
    entries = list(getattr(persona, "journal", None) or [])
    return {"persona_id": persona.id, "persona_name": persona.name, "entries": entries}


@router.post("/{persona_id}/journal")
def add_persona_journal_entry(
    persona_id: str,
    payload: PersonaJournalEntryCreate,
    session: Session = Depends(get_session),
    persona_repo: PersonaRepository = Depends(get_persona_repo),
):
    import uuid
    from datetime import datetime, timezone
    from core.entities import World

    persona = get_or_404(persona_repo.get(persona_id), "Persona", persona_id)
    w_name = payload.world_name
    if payload.world_id and not w_name:
        w = session.get(World, payload.world_id)
        if w:
            w_name = w.name
    entry = {
        "id": str(uuid.uuid4()),
        "entry_kind": payload.entry_kind.strip() or "note",
        "note": payload.note.strip(),
        "world_id": payload.world_id,
        "world_name": w_name,
        "chat_id": payload.chat_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    # Reassign full list so MutableList persists reliably.
    current = list(getattr(persona, "journal", None) or [])
    current.append(entry)
    persona.journal = current[-100:]
    persona.updated_at = datetime.now(timezone.utc)
    session.add(persona)
    session.commit()
    session.refresh(persona)
    return {"persona_id": persona.id, "entry": entry, "count": len(persona.journal)}


@router.delete("/{persona_id}/journal/{entry_id}")
def delete_persona_journal_entry(
    persona_id: str,
    entry_id: str,
    session: Session = Depends(get_session),
    persona_repo: PersonaRepository = Depends(get_persona_repo),
):
    from datetime import datetime, timezone

    persona = get_or_404(persona_repo.get(persona_id), "Persona", persona_id)
    current = list(getattr(persona, "journal", None) or [])
    kept = [e for e in current if e.get("id") != entry_id]
    if len(kept) == len(current):
        raise NotFoundError("PersonaJournalEntry", entry_id)
    persona.journal = kept
    persona.updated_at = datetime.now(timezone.utc)
    session.add(persona)
    session.commit()
    return {"persona_id": persona.id, "deleted": entry_id, "count": len(kept)}


@router.post("/{persona_id}/travel-to-world")
def travel_persona_to_world(
    persona_id: str,
    payload: PersonaTravelWorldRequest,
    session: Session = Depends(get_session),
    persona_repo: PersonaRepository = Depends(get_persona_repo),
):
    """Launch a new chat in `world_id` carrying this persona and log a cross-world journal entry."""
    import uuid
    from datetime import datetime, timezone
    from sqlmodel import select
    from core.entities import Character, Chat
    from services.timeline_service import create_timeline, snap_phase, resolve_calendar, tick_of_phase
    from services.updater_service import seed_initial_state_snapshot

    persona = get_or_404(persona_repo.get(persona_id), "Persona", persona_id)
    target_world = require_world(session, payload.world_id)
    char = None
    if payload.character_id:
        char = session.get(Character, payload.character_id)
    if char is None:
        char = session.exec(
            select(Character).where(Character.world_id == target_world.id).order_by(Character.created_at.asc()).limit(1)
        ).first()

    recent_notes = [str(e.get("note") or "").strip() for e in list(getattr(persona, "journal", None) or [])[-3:] if e.get("note")]
    snap = seed_initial_state_snapshot(
        session=session,
        character=char,
        persona=persona,
        persona_name=persona.name,
        persona_description=persona.description,
    )
    # Snap clock phase onto target world's custom calendar so crossing into
    # worlds with custom phases (e.g. Low Tide..Floodwatch) never raises 400.
    _cal = resolve_calendar(target_world)
    _wc = dict(snap.get("world_clock") or {}) if isinstance(snap.get("world_clock"), dict) else {}
    _eff_phase = snap_phase(target_world, _wc.get("time_of_day"))
    if _eff_phase:
        _wc["time_of_day"] = _eff_phase
        _wc["tick"] = tick_of_phase(_cal, _eff_phase)
        snap["world_clock"] = _wc
    if recent_notes:
        snap["cross_world_journal"] = recent_notes
    now = datetime.now(timezone.utc)
    chat = Chat(
        name=f"{persona.name} in {target_world.name}",
        world_id=target_world.id,
        character_id=char.id if char else None,
        persona_id=persona.id,
        persona_name=persona.name,
        persona_description=persona.description,
        world_role=payload.travel_note.strip() if payload.travel_note else "Traveler from another world",
        story_time=_eff_phase or None,
        state_snapshot=snap,
        created_at=now,
        updated_at=now,
    )
    session.add(chat)
    session.flush()
    tl = create_timeline(
        session,
        world_id=target_world.id,
        kind="chat",
        chat_id=chat.id,
        name=chat.name,
        start_phase=_eff_phase or None,
        initial_snapshot=snap,
    )
    chat.timeline_id = tl.id
    session.add(chat)

    travel_entry = {
        "id": str(uuid.uuid4()),
        "entry_kind": "travel",
        "note": (payload.travel_note or f"Crossed into {target_world.name}.").strip(),
        "world_id": target_world.id,
        "world_name": target_world.name,
        "chat_id": chat.id,
        "created_at": now.isoformat(),
    }
    journal = list(getattr(persona, "journal", None) or [])
    journal.append(travel_entry)
    persona.journal = journal[-100:]
    persona.updated_at = now
    session.add(persona)
    session.commit()
    session.refresh(chat)
    return {"chat_id": chat.id, "timeline_id": tl.id, "world_id": target_world.id, "world_name": target_world.name, "journal_entry": travel_entry}
