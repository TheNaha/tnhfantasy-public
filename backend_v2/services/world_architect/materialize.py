"""Non-committing materializers for reviewed World Vault additions."""

from __future__ import annotations

import re

from sqlalchemy import func
from sqlmodel import Session, select

from core.entities import Lorebook, LorebookEntry, World
from core.exceptions import ValidationError
from services.updater_service import snapshot_copy


def _strings(value):
    return [s.strip() for s in value if isinstance(s, str) and s.strip()] if isinstance(value, list) else []


def _signature(text):
    return " ".join(text.casefold().split())


def stage_book(session: Session, world: World, draft: dict, *, embedded: bool = False, reuse: bool = False):
    """Return (book, new entries). Do not deduplicate authored lines with different triggers."""
    name = draft["name"].strip()
    book = None
    seen = set()
    if reuse:
        book = session.exec(
            select(Lorebook).where(Lorebook.world_id == world.id, func.lower(Lorebook.name) == name.lower())
        ).first()
    if book:
        seen.update(
            _signature(text)
            for text in session.exec(
                select(LorebookEntry.content).where(
                    LorebookEntry.lorebook_id == book.id, LorebookEntry.timeline_id.is_(None)
                )
            )
        )
    else:
        book = Lorebook(name=name, description=draft.get("description"), world_id=world.id)
        session.add(book)
        session.flush()
    new = []
    for entry in draft.get("entries", []):
        if not isinstance(entry, dict) or not entry.get("selected", True):
            continue
        body = entry.get("content") or ""
        if not isinstance(body, str) or not body.strip():
            continue
        signature = _signature(body)
        if not embedded and signature in seen:
            continue
        seen.add(signature)
        keys = [] if entry.get("constant") else _strings(entry.get("keys"))
        generated = entry.get("origin") == "generated"
        if generated and not keys:
            raise ValidationError("Generated lore needs a trigger.", field="lorebook.entries")
        row = LorebookEntry(
            lorebook_id=book.id,
            content=body,
            keys=keys,
            category=entry.get("category"),
            tags=_strings(entry.get("tags")),
            secondary_keys=_strings(entry.get("secondary_keys")),
            case_sensitive=bool(entry.get("case_sensitive")),
            selective_logic=entry.get("selective_logic"),
            probability=entry.get("probability"),
            enabled=bool(entry.get("enabled", True)),
            always_on=not generated and (not keys or bool(entry.get("always_on"))),
        )
        new.append(row)
        session.add(row)
    session.flush()
    return book, new


def stage_books(session: Session, world: World, draft: dict, disambiguated_from: str | None):
    if not draft.get("create") or not draft.get("name"):
        return None, [], []
    source, editable = [], []
    for entry in draft.get("entries") or []:
        if isinstance(entry, dict) and entry.get("selected", True):
            (source if entry.get("origin") == "card" else editable).append(entry)
    embedded_id, books, rows = None, [], []
    if source:
        source_meta = draft.get("embedded_book") or {}
        embedded, new_rows = stage_book(
            session,
            world,
            {
                "name": source_meta.get("name") or draft["name"],
                "description": source_meta.get("description") or draft.get("description"),
                "entries": source,
            },
            embedded=True,
        )
        embedded_id = embedded.id
        books.append(embedded_id)
        rows.extend(new_rows)
    if editable or not source:
        meta = draft.get("generated_book") or {}
        name = (meta.get("name") or f"{world.name} — World Lore") if source else draft["name"]
        if disambiguated_from:
            name = re.sub(re.escape(disambiguated_from), lambda _: world.name, name, count=1, flags=re.IGNORECASE)
        if source and _signature(name) == _signature(embedded.name):
            name += " (expanded)"
        book, new_rows = stage_book(
            session,
            world,
            {"name": name, "description": meta.get("description") or draft.get("description"), "entries": editable},
            reuse=not source,
        )
        books.append(book.id)
        rows.extend(new_rows)
    return embedded_id, books, rows


def resolve_seed(draft: dict, refs: dict, *, cast: list[str], location, persona, actors: dict):
    """Turn stable draft keys into IDs once. Keep per-opening relative deadlines until launch."""
    seed = snapshot_copy(draft["initial_state_snapshot"])
    for key in ("world_revision", "provisioned", "time_loop", "npc_whereabouts", "world_events"):
        seed.pop(key, None)
    wc = {
        "location_id": location.id,
        "location": location.name,
        "day": draft["start_day"],
        "tick": draft["start_tick"],
        "time_of_day": draft["start_phase"],
        "chronology_log": [],
    }
    seed.update(world_clock=wc, scene_character_ids=cast)
    seed.setdefault("opening_context", draft["first_mes"])
    for item in seed.get("objects", []):
        kind, _, ref = item["holder"].partition(":")
        if ref:
            item["holder"] = f"{kind}:{refs[ref]}"
        if item.get("character_id"):
            item["character_id"] = refs[item["character_id"]]
    for plan in seed.get("npc_plans", []):
        for key in ("actor_id", "location_id", "target_id"):
            if plan.get(key):
                plan[key] = refs[plan[key]]
    names = {}
    actor_ids = {actor.id for actor in actors.values()}
    for actor in actors.values():
        key = actor.name.strip().casefold()
        names[key] = None if key in names else actor.id
    for thread in seed.get("consequence_threads", []):
        observers = []
        for who in thread.get("known_by") or []:
            key = str(who).strip().casefold()
            if key in ("{{user}}", "persona", persona.name.casefold()):
                observers.append("persona")
            elif who_id := names.get(key) or refs.get(who):
                if who_id in actor_ids:
                    observers.append("character:" + who_id)
        for who in thread.get("witnesses") or []:
            label = str(who).strip().casefold()
            if label in ("{{user}}", "persona", persona.name.casefold()):
                observers.append("persona")
            elif (who_id := names.get(label) or refs.get(who)) in cast:
                observers.append("character:" + who_id)
        thread["audience"] = ["public"] if thread.get("visibility") == "public" else list(dict.fromkeys(observers))
        thread["known_by"] = list(dict.fromkeys(observers))
        thread.pop("cause_event_id", None)
    return seed
