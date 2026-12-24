"""Preview and apply additive revisions to an existing World Vault catalog.

A preview is a detached draft. The only durable write is an explicitly
reviewed, revisioned diff accepted by :func:`apply_review`.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError as PydanticValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from core.entities import (
    Character,
    Location,
    Lorebook,
    LorebookEntry,
    Persona,
    Scenario,
    World,
    WorldEdge,
    WorldEnrichment,
)
from core.exceptions import NotFoundError, ValidationError, WorldConflict
from services import timeline_service
from services.timeline_state import NpcPlan, SceneObject
from services.updater_service import snapshot_copy
from services.world_architect.additions import latest_revision
from services.world_architect.materialize import resolve_seed, stage_book
from services.world_ownership import members_of


_CREATE_KINDS = frozenset({"character", "location", "edge", "persona", "scenario", "lorebook"})
_FILL_FIELDS = {
    "character": frozenset({"description", "schedule", "default_location"}),
    "location": frozenset({"description", "atmosphere"}),
    "persona": frozenset({"description"}),
    "scenario": frozenset(
        {
            "character_ids",
            "suggested_persona_id",
            "start_day",
            "start_tick",
            "start_phase",
            "location_id",
            "lorebook_ids",
            "opening_message",
            "initial_state_snapshot",
        }
    ),
}
_CREATE_FIELDS = {
    "character": frozenset(
        {
            "name",
            "description",
            "personality",
            "first_mes",
            "summary",
            "default_location",
            "default_location_ref",
            "schedule",
            "presence_kind",
            "cast_tier",
            "binding_scope",
            "role_function",
            "agentive",
            "tags",
            "visual_tags",
        }
    ),
    "location": frozenset({"name", "description", "atmosphere", "tags", "image_prompt", "map_x", "map_y"}),
    "persona": frozenset({"name", "description"}),
    "edge": frozenset(
        {
            "source_entity_type",
            "source",
            "target_entity_type",
            "target",
            "relation_type",
            "label",
            "edge_metadata",
        }
    ),
    "scenario": frozenset(
        {
            "name",
            "description",
            "prompt_template",
            "opening_message",
            "character_id",
            "character_ids",
            "location_id",
            "start_day",
            "start_tick",
            "start_phase",
            "lorebook_ids",
            "suggested_persona_id",
            "scenario_kind",
            "group_id",
            "variant_index",
            "is_primary",
            "initial_state_snapshot",
        }
    ),
    "lorebook": frozenset({"name", "description", "entries"}),
}
_FILL_FIELDS = MappingProxyType(_FILL_FIELDS)
_CREATE_FIELDS = MappingProxyType(_CREATE_FIELDS)
_REF_KEY = "$proposal_ref"


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    character_id: str | None = None
    use_ai: bool = False

    @field_validator("character_id")
    @classmethod
    def _nonblank_character_id(cls, value: str | None) -> str | None:
        if value is not None and not value:
            raise ValueError("character_id must not be blank")
        return value


class ReviewProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    ref: str = Field(min_length=1, max_length=128)
    op: Literal["create", "fill"]
    kind: Literal["character", "location", "edge", "persona", "scenario", "lorebook"]
    id: str | None = None
    field: str | None = None
    value: Any
    requires: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def _operation_shape(self):
        if self.op == "create":
            if self.kind not in _CREATE_KINDS or self.id is not None or self.field is not None:
                raise ValueError("create proposals need a creatable kind and no target id or field")
        else:
            if self.kind not in _FILL_FIELDS or not self.id or self.field not in _FILL_FIELDS[self.kind]:
                raise ValueError("fill proposals need an allowed target field")
        if len(self.requires) != len(set(self.requires)) or self.ref in self.requires:
            raise ValueError("requires must contain distinct proposal refs other than this proposal")
        if any(not item.strip() for item in self.requires):
            raise ValueError("requires entries must not be blank")
        if self.op == "create":
            if not isinstance(self.value, dict) or set(self.value) - _CREATE_FIELDS[self.kind]:
                raise ValueError(f"unsupported fields for a new {self.kind}")
            if self.kind != "edge" and (not isinstance(self.value.get("name"), str) or not self.value["name"].strip()):
                raise ValueError(f"a new {self.kind} needs a name")
            if self.kind == "scenario":
                required = {
                    "prompt_template",
                    "opening_message",
                    "character_ids",
                    "location_id",
                    "start_day",
                    "start_tick",
                    "start_phase",
                    "lorebook_ids",
                    "suggested_persona_id",
                    "initial_state_snapshot",
                }
                if required - set(self.value):
                    raise ValueError("an opening proposal is missing a playable field")
                if (
                    not isinstance(self.value["opening_message"], str)
                    or not self.value["opening_message"].strip()
                    or type(self.value["start_day"]) is not int
                    or self.value["start_day"] < 1
                    or type(self.value["start_tick"]) is not int
                    or self.value["start_tick"] < 0
                    or not isinstance(self.value["start_phase"], str)
                    or not isinstance(self.value["initial_state_snapshot"], dict)
                    or not isinstance(self.value["character_ids"], list)
                    or not isinstance(self.value["lorebook_ids"], list)
                ):
                    raise ValueError("an opening proposal has invalid clock, seed, or references")
            if self.kind == "character":
                if self.value.get("presence_kind") not in Character.PRESENCE_KINDS:
                    raise ValueError("a character needs a supported presence kind")
                if (
                    self.value.get("cast_tier") not in Character.CAST_TIERS
                    or self.value.get("binding_scope") not in Character.BINDING_SCOPES
                ):
                    raise ValueError("a character needs a supported cast binding")
                if type(self.value.get("agentive")) is not bool:
                    raise ValueError("agentive status must be explicit")
        else:
            value = self.value
            if value is None or (isinstance(value, str) and not value.strip()) or value == [] or value == {}:
                raise ValueError("a fill needs a nonblank value")
            field = self.field
            if field in {
                "description",
                "atmosphere",
                "default_location",
                "opening_message",
                "start_phase",
            } and not isinstance(value, str):
                raise ValueError("this fill field needs text")
            if field in {"schedule", "character_ids", "lorebook_ids"} and not isinstance(value, list):
                raise ValueError("this fill field needs a list")
            if field in {"start_day", "start_tick"} and type(value) is not int:
                raise ValueError("this fill field needs an integer")
            if field == "initial_state_snapshot" and not isinstance(value, dict):
                raise ValueError("an opening seed must be an object")
        _request_proposal_shape(self.op, self.kind, self.field, self.value)
        return self


class ApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    base_revision: int = Field(ge=0)
    review_id: str
    proposals: list[ReviewProposal]

    @field_validator("review_id")
    @classmethod
    def _valid_review_uuid(cls, value: str) -> str:
        try:
            return str(uuid.UUID(value))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("review_id must be a UUID") from exc

    @model_validator(mode="after")
    def _distinct_proposal_refs(self):
        refs = [proposal.ref for proposal in self.proposals]
        if len(refs) != len(set(refs)):
            raise ValueError("proposal refs must be unique")
        return self


def _request_ref(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if not isinstance(value, dict) or set(value) - {_REF_KEY, "id", "name"}:
        return False
    identity = value.get(_REF_KEY) or value.get("id")
    return (
        isinstance(identity, str)
        and bool(identity.strip())
        and not (_REF_KEY in value and "id" in value)
        and isinstance(value.get("name"), str)
        and bool(value["name"].strip())
    )


def _request_seed_shape(seed: Any) -> bool:
    if not isinstance(seed, dict) or set(seed) - {
        "world_clock",
        "opening_context",
        "scene_character_ids",
        "objects",
        "npc_plans",
        "inventory",
    }:
        return False
    if seed.get("inventory", []) not in ([], None):
        return False
    clock = seed.get("world_clock")
    if not isinstance(clock, dict) or set(clock) - {"day", "tick", "time_of_day", "location"}:
        return False
    if (
        type(clock.get("day")) is not int
        or clock["day"] < 1
        or type(clock.get("tick")) is not int
        or clock["tick"] < 0
        or not isinstance(clock.get("time_of_day"), str)
        or not isinstance(clock.get("location"), str)
        or not clock["location"].strip()
    ):
        return False
    if not isinstance(seed.get("scene_character_ids", []), list) or any(
        not isinstance(item, str) or not item.strip() for item in seed.get("scene_character_ids", [])
    ):
        return False
    objects = seed.get("objects", [])
    if not isinstance(objects, list):
        return False
    object_ids = set()
    for item in objects:
        if (
            not isinstance(item, dict)
            or set(item) - {"id", "name", "holder", "portable", "condition", "character_id"}
            or not isinstance(item.get("id"), str)
            or not item["id"].strip()
            or item["id"] in object_ids
            or not isinstance(item.get("name"), str)
            or not item["name"].strip()
            or not isinstance(item.get("holder"), str)
            or not item["holder"].startswith(("location:", "character:"))
            or item["holder"].endswith(":")
            or type(item.get("portable", True)) is not bool
            or item.get("condition", "intact") not in {"intact", "damaged", "broken"}
            or item.get("character_id") is not None
            and not isinstance(item["character_id"], str)
        ):
            return False
        object_ids.add(item["id"])
    plans = seed.get("npc_plans", [])
    if not isinstance(plans, list):
        return False
    plan_ids = set()
    for plan in plans:
        if (
            not isinstance(plan, dict)
            or set(plan)
            - {"id", "actor_id", "goal", "location_id", "due_in_ticks", "action", "object_id", "target_id", "status"}
            or not isinstance(plan.get("id"), str)
            or not plan["id"].strip()
            or plan["id"] in plan_ids
            or not isinstance(plan.get("actor_id"), str)
            or not plan["actor_id"].strip()
            or not isinstance(plan.get("goal"), str)
            or not plan["goal"].strip()
            or not isinstance(plan.get("location_id"), str)
            or not plan["location_id"].strip()
            or type(plan.get("due_in_ticks")) is not int
            or plan["due_in_ticks"] < 1
            or plan.get("action") not in {"visit", "meet", "give", "repair", "attempt"}
            or plan.get("status", "pending") != "pending"
            or "due_day" in plan
            or "due_tick" in plan
        ):
            return False
        if plan.get("action") in {"meet", "give"} and (
            not isinstance(plan.get("target_id"), str)
            or not plan["target_id"].strip()
            or plan["target_id"] == plan["actor_id"]
        ):
            return False
        if plan.get("action") in {"give", "repair"} and (
            not isinstance(plan.get("object_id"), str) or not plan["object_id"].strip()
        ):
            return False
        if plan.get("target_id") is not None and not isinstance(plan["target_id"], str):
            return False
        if plan.get("object_id") is not None and not isinstance(plan["object_id"], str):
            return False
        plan_ids.add(plan["id"])
    context = seed.get("opening_context")
    return context is None or isinstance(context, (str, dict))


def _request_proposal_shape(op: str, kind: str, field: str | None, value: Any) -> None:
    if op == "fill":
        if field in {"description", "atmosphere", "default_location", "opening_message", "start_phase"}:
            if not isinstance(value, str) or not value.strip():
                raise ValueError("this fill needs nonblank text")
        elif field in {"character_ids", "lorebook_ids"}:
            if not isinstance(value, list) or not value or any(not _request_ref(row) for row in value):
                raise ValueError("this fill needs catalog references")
        elif field in {"location_id", "suggested_persona_id"}:
            expected = "location" if field == "location_id" else "persona"
            if not _request_ref(value):
                raise ValueError(f"this fill needs a {expected} reference")
        elif field == "start_day":
            if type(value) is not int or value < 1:
                raise ValueError("start_day must be positive")
        elif field == "start_tick":
            if type(value) is not int or value < 0:
                raise ValueError("start_tick must be nonnegative")
        elif field == "schedule":
            if not isinstance(value, list) or not value:
                raise ValueError("schedule must be a nonempty list")
        elif field == "initial_state_snapshot":
            if not _request_seed_shape(value):
                raise ValueError("initial_state_snapshot is not a valid opening seed")
        return
    if kind == "edge":
        if (
            not isinstance(value, dict)
            or set(value) - _CREATE_FIELDS["edge"]
            or value.get("source_entity_type") not in {"character", "location"}
            or value.get("target_entity_type") not in {"character", "location"}
            or not _request_ref(value.get("source"))
            or not _request_ref(value.get("target"))
            or not isinstance(value.get("relation_type"), str)
            or not value["relation_type"].strip()
            or not isinstance(value.get("edge_metadata"), dict)
        ):
            raise ValueError("edge proposal has invalid endpoints or metadata")
        metadata = value["edge_metadata"]
        if value["relation_type"] == "connects_to":
            if (
                value["source_entity_type"] != "location"
                or value["target_entity_type"] != "location"
                or set(metadata) - {"travel_ticks", "terrain", "bidirectional", "route_desc"}
                or type(metadata.get("travel_ticks")) is not int
                or metadata["travel_ticks"] < 1
                or type(metadata.get("bidirectional")) is not bool
            ):
                raise ValueError("travel edges need two places, positive time, and a direction")
        elif (
            value["source_entity_type"] != "character"
            or value["target_entity_type"] != "character"
            or set(metadata) - {"affinity", "history"}
        ):
            raise ValueError("relationship edges need character endpoints and supported metadata")
        return
    if not isinstance(value, dict) or set(value) - _CREATE_FIELDS[kind]:
        raise ValueError(f"new {kind} has an invalid field set")
    if not isinstance(value.get("name"), str) or not value["name"].strip():
        raise ValueError(f"new {kind} needs a name")
    if kind == "location":
        if any(
            key in value and value[key] is not None and not isinstance(value[key], str)
            for key in ("description", "atmosphere", "image_prompt")
        ):
            raise ValueError("location text fields must be strings")
        if "tags" in value and (
            not isinstance(value["tags"], list) or any(not isinstance(tag, str) for tag in value["tags"])
        ):
            raise ValueError("location tags must be strings")
        if any(
            key in value and (type(value[key]) not in (int, float) or not 0 <= value[key] <= 1)
            for key in ("map_x", "map_y")
        ):
            raise ValueError("location coordinates must be between 0 and 1")
    elif kind == "character":
        if (
            value.get("presence_kind") not in Character.PRESENCE_KINDS
            or value.get("cast_tier") not in Character.CAST_TIERS
            or value.get("binding_scope") not in Character.BINDING_SCOPES
        ):
            raise ValueError("character presence and binding must be supported")
        if type(value.get("agentive")) is not bool:
            raise ValueError("character agentive status must be explicit")
        if value.get("default_location_ref") is not None and not _request_ref(value["default_location_ref"]):
            raise ValueError("character base place is invalid")
        if "schedule" in value:
            schedule_fields = {"phase", "location_name", "location_id", "location_ref", "activity", "probability"}
            if not isinstance(value["schedule"], list) or any(
                not isinstance(slot, dict) or set(slot) - schedule_fields for slot in value["schedule"]
            ):
                raise ValueError("character schedule must be a list of supported slots")
    elif kind == "persona":
        if value.get("description") is not None and not isinstance(value["description"], str):
            raise ValueError("persona description must be text")
    elif kind == "lorebook":
        if not isinstance(value.get("entries"), list) or not value["entries"]:
            raise ValueError("lorebook needs generated entries")
        entry_fields = {
            "content",
            "keys",
            "category",
            "tags",
            "secondary_keys",
            "case_sensitive",
            "selective_logic",
            "probability",
            "enabled",
            "constant",
            "always_on",
            "origin",
            "selected",
        }
        for entry in value["entries"]:
            if (
                not isinstance(entry, dict)
                or set(entry) - entry_fields
                or not isinstance(entry.get("content"), str)
                or not entry["content"].strip()
                or not isinstance(entry.get("keys"), list)
                or not entry["keys"]
                or any(not isinstance(key, str) or not key.strip() for key in entry["keys"])
            ):
                raise ValueError("generated lore entries need only supported content and trigger fields")
            for flag in ("enabled", "case_sensitive", "constant", "always_on", "selected"):
                if flag in entry and type(entry[flag]) is not bool:
                    raise ValueError("generated lore flags must be booleans")
            if entry.get("origin") != "generated" or entry.get("constant", False) or entry.get("always_on", False):
                raise ValueError("generated lore cannot rewrite source activation flags")
            if entry.get("selected", True) is not True:
                raise ValueError("new generated lore must be selected explicitly")
            for key in ("tags", "secondary_keys"):
                if key in entry and (
                    not isinstance(entry[key], list) or any(not isinstance(item, str) for item in entry[key])
                ):
                    raise ValueError("generated lore tags and secondary keys must be text lists")
            if entry.get("probability") is not None and (
                type(entry["probability"]) is not int or not 0 <= entry["probability"] <= 100
            ):
                raise ValueError("generated lore probability must be 0 to 100")
    elif kind == "scenario":
        required = {
            "prompt_template",
            "opening_message",
            "character_ids",
            "location_id",
            "start_day",
            "start_tick",
            "start_phase",
            "lorebook_ids",
            "suggested_persona_id",
            "initial_state_snapshot",
        }
        if (
            required - set(value)
            or not isinstance(value["opening_message"], str)
            or not value["opening_message"].strip()
        ):
            raise ValueError("scenario is missing playable fields")
        if (
            type(value["start_day"]) is not int
            or value["start_day"] < 1
            or type(value["start_tick"]) is not int
            or value["start_tick"] < 0
        ):
            raise ValueError("scenario clock is invalid")
        if not isinstance(value["prompt_template"], str) or not isinstance(value["start_phase"], str):
            raise ValueError("scenario text or phase is invalid")
        if not isinstance(value["character_ids"], list) or any(not _request_ref(row) for row in value["character_ids"]):
            raise ValueError("scenario cast is invalid")
        if not isinstance(value["lorebook_ids"], list) or any(not _request_ref(row) for row in value["lorebook_ids"]):
            raise ValueError("scenario lore references are invalid")
        if not _request_ref(value["location_id"]) or not _request_ref(value["suggested_persona_id"]):
            raise ValueError("scenario location or persona is invalid")
        if not _request_seed_shape(value["initial_state_snapshot"]):
            raise ValueError("scenario seed is invalid")


def _copy(value: Any) -> Any:
    # snapshot_copy expects a mapping: lists (greetings, tags, and seeds)
    # must retain both their array shape and their order.
    return snapshot_copy(value) if isinstance(value, dict) else copy.deepcopy(value)


def _blank(value: Any) -> bool:
    """Only absent, blank text, and empty containers are fillable."""
    return (
        value is None
        or (isinstance(value, str) and not value.strip())
        or (isinstance(value, (list, dict)) and not value)
    )


def _key(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def _content_key(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def _location_key(value: Any) -> str:
    from services.world_onboarding_service import _location_name_key

    return _location_name_key(str(value or ""))


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _row_data(row: Any) -> dict[str, Any]:
    """Copy scalar/JSON columns only; embeddings and timestamps are not catalog facts."""
    return {
        column.name: _copy(getattr(row, column.name))
        for column in row.__table__.columns
        if column.name not in {"embedding", "created_at", "updated_at"}
    }


def _load_catalog(session: Session, world_id: str) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    models = {
        "character": Character,
        "location": Location,
        "persona": Persona,
        "lorebook": Lorebook,
        "scenario": Scenario,
    }
    objects = {
        kind: sorted(members_of(session, world_id, model), key=lambda row: (_key(getattr(row, "name", "")), row.id))
        for kind, model in models.items()
    }
    members = {kind: [_row_data(row) for row in rows] for kind, rows in objects.items()}
    book_ids = [row.id for row in objects["lorebook"]]
    entries = (
        list(
            session.exec(
                select(LorebookEntry).where(
                    LorebookEntry.lorebook_id.in_(book_ids), LorebookEntry.timeline_id.is_(None)
                )
            ).all()
        )
        if book_ids
        else []
    )
    entries.sort(key=lambda row: row.id)
    objects["lorebook_entry"] = entries
    members["lorebook_entry"] = [_row_data(row) for row in entries]

    member_ids_by_type = {
        kind: {row["id"] for row in rows} for kind, rows in members.items() if kind != "lorebook_entry"
    }
    all_ids = set().union(*member_ids_by_type.values()) if member_ids_by_type else set()
    edge_rows = (
        list(
            session.exec(
                select(WorldEdge).where(
                    WorldEdge.source_entity_id.in_(all_ids), WorldEdge.target_entity_id.in_(all_ids)
                )
            ).all()
        )
        if all_ids
        else []
    )
    edge_rows = [
        row
        for row in edge_rows
        if row.source_entity_id in member_ids_by_type.get(row.source_entity_type, set())
        and row.target_entity_id in member_ids_by_type.get(row.target_entity_type, set())
    ]
    edge_rows.sort(key=lambda row: row.id)
    objects["edge"] = edge_rows
    members["edge"] = [_row_data(row) for row in edge_rows]
    return members, objects


def _catalog_fingerprint(world: dict[str, Any], members: dict[str, list[dict[str, Any]]]) -> str:
    facts = {
        "world": {
            "id": world["id"],
            "name": world["name"],
            "description": world.get("description"),
            "calendar": world.get("calendar") or {},
            "is_shared_bucket": bool(world.get("is_shared_bucket")),
        },
        "members": {kind: sorted(rows, key=lambda row: row["id"]) for kind, rows in members.items()},
    }
    return hashlib.sha256(_json(facts).encode("utf-8")).hexdigest()


def _raise_stale(world_id: str, revision: int, message: str = "The world changed. Preview its additions again."):
    raise WorldConflict(
        message,
        field="world_revision",
        details={"world_id": world_id, "world_revision": revision, "action": "preview"},
    )


def has_card_evidence(character: dict[str, Any]) -> bool:
    return bool(
        character.get("card_spec")
        or character.get("card_spec_version")
        or character.get("creator")
        or character.get("character_version")
        or character.get("group_greetings")
        or str(character.get("first_mes") or "").strip()
        or any(str(item or "").strip() for item in character.get("alternate_greetings") or [])
        or str(character.get("scenario") or "").strip()
        or character.get("card_metadata")
    )


def _choose_source(
    session: Session, world_id: str, members: dict[str, list[dict[str, Any]]], requested_id: str | None
) -> dict[str, Any] | None:
    characters = members["character"]
    if requested_id:
        selected = next((row for row in characters if row["id"] == requested_id), None)
        if selected is None:
            if session.get(Character, requested_id) is None:
                raise NotFoundError("Character", requested_id)
            raise ValidationError("Choose a character that belongs to this world.", field="character_id")
        return selected
    candidates = [row for row in characters if has_card_evidence(row)]
    if len(candidates) > 1:
        raise ValidationError("Choose the source character to focus this review.", field="character_id")
    return candidates[0] if candidates else None


def _field_origins(row: dict[str, Any], fields: tuple[str, ...]) -> dict[str, str]:
    return {field: "user" for field in fields if not _blank(row.get(field))}


def _character_draft(row: dict[str, Any], *, create_character: bool) -> dict[str, Any]:
    metadata = row.get("card_metadata") if isinstance(row.get("card_metadata"), dict) else {}
    result = {
        "id": row["id"],
        "existing_character_id": row["id"],
        "name": row.get("name") or "",
        "description": row.get("description") or "",
        "personality": row.get("personality") or "",
        "scenario": row.get("scenario") or "",
        "first_mes": row.get("first_mes") or "",
        "alternate_greetings": _copy(row.get("alternate_greetings") or []),
        "summary": row.get("summary") or "",
        "suggested_persona": row.get("suggested_persona") or "",
        "default_time": row.get("default_time") or "",
        "default_location": row.get("default_location") or "",
        "schedule": _copy(row.get("schedule") or []),
        "presence_kind": row.get("presence_kind") or "person",
        "cast_tier": row.get("cast_tier") or "main",
        "binding_scope": row.get("binding_scope") or "world",
        "role_function": row.get("role_function") or "",
        "agentive": bool(metadata.get("agentive")),
        "card_metadata": _copy(metadata),
        "selected": True,
        "create_character": create_character,
        "origin": "generated",
        "field_origins": _field_origins(
            row,
            (
                "name",
                "description",
                "personality",
                "scenario",
                "first_mes",
                "alternate_greetings",
                "summary",
                "suggested_persona",
                "default_time",
                "default_location",
                "schedule",
                "presence_kind",
                "cast_tier",
                "binding_scope",
                "role_function",
            ),
        ),
    }
    return result


def _location_draft(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row.get("name") or "",
        "description": row.get("description") or "",
        "atmosphere": row.get("atmosphere") or "",
        "tags": _copy(row.get("tags") or []),
        "image_prompt": row.get("image_prompt") or "",
        "map_x": row.get("map_x"),
        "map_y": row.get("map_y"),
        "selected": True,
        "origin": "generated",
        "field_origins": _field_origins(
            row, ("name", "description", "atmosphere", "tags", "image_prompt", "map_x", "map_y")
        ),
    }


def _scenario_draft(
    row: dict[str, Any],
    *,
    members: dict[str, list[dict[str, Any]]],
    scenario_index: int,
) -> dict[str, Any]:
    chars_by_id = {item["id"]: item for item in members["character"]}
    places_by_id = {item["id"]: item for item in members["location"]}
    personas_by_id = {item["id"]: item for item in members["persona"]}
    location = places_by_id.get(row.get("location_id"))
    persona = personas_by_id.get(row.get("suggested_persona_id"))
    opening = row.get("opening_message") or ""
    seed = _copy(row.get("initial_state_snapshot") or {})
    result = {
        "id": row["id"],
        "title": row.get("name") or "",
        "description": row.get("description") or "",
        "first_mes": opening,
        "location_name": location.get("name") if location else "",
        "story_time": row.get("start_phase") or "",
        "start_day": row.get("start_day"),
        "start_tick": row.get("start_tick"),
        "start_phase": row.get("start_phase"),
        "cast_names": [
            chars_by_id[char_id]["name"] for char_id in row.get("character_ids") or [] if char_id in chars_by_id
        ],
        "persona_name": persona.get("name") if persona else None,
        "initial_state_snapshot": seed,
        "opening_context": {
            "scenario": row.get("description") or row.get("prompt_template") or "",
            "greeting": opening,
            "source_order": scenario_index,
        },
        "selected": True,
        "is_primary": bool(row.get("is_primary")),
        "variant_index": row.get("variant_index", scenario_index),
        "origin": "generated",
        "field_origins": _field_origins(
            row,
            (
                "name",
                "description",
                "opening_message",
                "location_id",
                "character_ids",
                "suggested_persona_id",
                "start_day",
                "start_tick",
                "start_phase",
                "lorebook_ids",
                "initial_state_snapshot",
            ),
        ),
    }
    if not seed:
        result["initial_state_snapshot"] = {}
    return result


def _source_card(character: dict[str, Any] | None) -> dict[str, Any]:
    if character is None:
        return {}
    card = {
        key: _copy(character.get(key))
        for key in (
            "name",
            "description",
            "personality",
            "scenario",
            "first_mes",
            "alternate_greetings",
            "suggested_persona",
            "creator_notes",
            "system_prompt",
            "append_system_prompt",
        )
        if character.get(key) not in (None, "", [], {})
    }
    metadata = character.get("card_metadata") if isinstance(character.get("card_metadata"), dict) else {}
    for key in (
        "world_description",
        "world_premise",
        "shared_premise",
        "rules",
        "world_rules",
        "setting_rules",
        "constraints",
        "explicit_constraints",
        "disallowed_behaviors",
        "author_fields",
    ):
        if metadata.get(key) not in (None, "", [], {}):
            card[key] = _copy(metadata[key])
    card["presence_kind"] = character.get("presence_kind")
    card["agentive"] = bool(metadata.get("agentive"))
    return card


def _persona_guess(world: dict[str, Any], source: dict[str, Any] | None) -> dict[str, Any]:
    from services.world_onboarding_service import _infer_persona_from_card

    character_name = str((source or {}).get("name") or world.get("name") or "Traveler")
    return _infer_persona_from_card(
        character_name,
        str((source or {}).get("description") or world.get("description") or ""),
        str((source or {}).get("scenario") or ""),
        str((source or {}).get("first_mes") or ""),
        (source or {}).get("suggested_persona"),
    )


def _matching_scenario(
    scenarios: list[dict[str, Any]], source_id: str, variant_index: int, greeting: str
) -> tuple[dict[str, Any] | None, bool]:
    openings = [row for row in scenarios if row.get("scenario_kind", "opening") == "opening"]
    by_variant = [
        row for row in openings if row.get("character_id") == source_id and row.get("variant_index", 0) == variant_index
    ]
    if len(by_variant) == 1:
        return by_variant[0], False
    if len(by_variant) > 1:
        return None, True
    exact = [
        row
        for row in openings
        if (str(row.get("opening_message") or row.get("prompt_template") or "").strip() == greeting.strip())
    ]
    if len(exact) == 1:
        return exact[0], False
    return None, len(exact) > 1


def _base_blueprint(
    world: dict[str, Any], members: dict[str, list[dict[str, Any]]], source: dict[str, Any] | None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from services.world_onboarding_service import _build_scenarios_from_greetings

    characters = members["character"]
    focused_source = source
    primary = source or (characters[0] if characters else None)
    char_rows = [_character_draft(primary, create_character=False)] if primary else []
    secondary_rows = [
        _character_draft(row, create_character=False)
        for row in characters
        if primary is None or row["id"] != primary["id"]
    ]
    if not char_rows:
        # A world description or catalog can still be enriched without inventing
        # a persistent character. This row exists only inside the draft.
        premise = str(world.get("description") or "").strip()
        char_rows = [
            {
                "id": None,
                "name": world.get("name") or "World",
                "description": premise,
                "personality": "",
                "scenario": "",
                "first_mes": "",
                "alternate_greetings": [],
                "presence_kind": "setting",
                "cast_tier": "main",
                "binding_scope": "world",
                "role_function": "",
                "agentive": False,
                "selected": True,
                "create_character": False,
                "origin": "generated",
                "field_origins": {"name": "user", "description": "user", "presence_kind": "user"},
            }
        ]
    locations = [_location_draft(row) for row in members["location"]]
    loc_by_id = {row["id"]: row for row in members["location"]}
    char_by_id = {row["id"]: row for row in characters}

    scenario_rows: list[dict[str, Any]] = []
    bindings: list[dict[str, Any]] = []
    if focused_source is not None:
        phases = timeline_service.resolve_calendar(type("CalendarWorld", (), {"calendar": world.get("calendar")})())
        first_phase = phases["phases"][0]["name"]
        raw_greetings = focused_source.get("alternate_greetings")
        alternate_greetings = raw_greetings if isinstance(raw_greetings, list) else []
        scenario_evidence = str(focused_source.get("scenario") or "").strip()
        default_location = str(
            focused_source.get("default_location")
            or (members["location"][0]["name"] if len(members["location"]) == 1 else "")
        )
        generated = _build_scenarios_from_greetings(
            str(focused_source.get("name") or "Traveler"),
            scenario_evidence,
            str(focused_source.get("first_mes") or ""),
            alternate_greetings,
            default_location,
            str(focused_source.get("default_time") or first_phase),
        )
        if not generated and scenario_evidence:
            context = {
                "scenario": scenario_evidence,
                "greeting": "",
                "source_field": "scenario",
                "source_order": 0,
            }
            generated = [
                {
                    "id": "scenario_0",
                    "title": f"{focused_source.get('name') or 'Traveler'} — Opening",
                    "description": scenario_evidence[:500],
                    "first_mes": "",
                    "location_name": default_location,
                    "story_time": first_phase,
                    "start_day": 1,
                    "start_tick": None,
                    "start_phase": None,
                    "cast_names": [],
                    "persona_name": None,
                    "objects": [],
                    "npc_plans": [],
                    "opening_context": context,
                    "initial_state_snapshot": {"opening_context": context},
                    "field_origins": {
                        "title": "generated",
                        "description": "card",
                        "first_mes": "missing",
                        "location_name": "card" if default_location else "generated",
                        "opening_context": "card",
                    },
                    "is_primary": True,
                    "selected": True,
                    "variant_index": 0,
                    "origin": "generated",
                }
            ]
        for candidate in generated:
            index = int((candidate.get("opening_context") or {}).get("source_order", len(scenario_rows)))
            greeting = str(candidate.get("first_mes") or "").strip()
            existing, ambiguous = _matching_scenario(members["scenario"], focused_source["id"], index, greeting)
            if ambiguous:
                bindings.append({"row": None, "collision": True})
                scenario_rows.append(candidate)
                continue
            if existing is not None:
                candidate["id"] = existing["id"]
                candidate["title"] = existing.get("name") or candidate.get("title")
                candidate["description"] = existing.get("description") or candidate.get("description")
                if existing.get("opening_message"):
                    candidate["first_mes"] = existing["opening_message"]
                if existing.get("location_id") in loc_by_id:
                    candidate["location_name"] = loc_by_id[existing["location_id"]]["name"]
                if existing.get("start_day") is not None:
                    candidate["start_day"] = existing["start_day"]
                if existing.get("start_tick") is not None:
                    candidate["start_tick"] = existing["start_tick"]
                if existing.get("start_phase"):
                    candidate["start_phase"] = existing["start_phase"]
                    candidate["story_time"] = existing["start_phase"]
                candidate["cast_names"] = [
                    char_by_id[char_id]["name"]
                    for char_id in existing.get("character_ids") or []
                    if char_id in char_by_id
                ]
                persona = next(
                    (row for row in members["persona"] if row["id"] == existing.get("suggested_persona_id")), None
                )
                candidate["persona_name"] = persona.get("name") if persona else candidate.get("persona_name")
                candidate["initial_state_snapshot"] = _copy(existing.get("initial_state_snapshot") or {})
                candidate["is_primary"] = bool(existing.get("is_primary"))
                candidate["variant_index"] = existing.get("variant_index", index)
            bindings.append({"row": existing, "collision": False})
            scenario_rows.append(candidate)
    else:
        for index, row in enumerate(members["scenario"]):
            if row.get("scenario_kind", "opening") != "opening":
                continue
            candidate = _scenario_draft(row, members=members, scenario_index=index)
            bindings.append({"row": row, "collision": False})
            scenario_rows.append(candidate)

    entries = []
    for row in members["lorebook_entry"]:
        entries.append(
            {
                "id": row["id"],
                "keys": _copy(row.get("keys") or []),
                "content": row.get("content") or "",
                "category": row.get("category"),
                "tags": _copy(row.get("tags") or []),
                "case_sensitive": bool(row.get("case_sensitive")),
                "selective_logic": row.get("selective_logic"),
                "probability": row.get("probability"),
                "enabled": bool(row.get("enabled", True)),
                "always_on": bool(row.get("always_on", False)),
                "secondary_keys": _copy(row.get("secondary_keys") or []),
                "origin": "user",
                "selected": True,
            }
        )

    place_name_by_id = {row["id"]: row["name"] for row in members["location"]}
    char_name_by_id = {row["id"]: row["name"] for row in characters}
    location_connections = []
    relationships = []
    for edge in members["edge"]:
        source_name = place_name_by_id.get(edge.get("source_entity_id"))
        target_name = place_name_by_id.get(edge.get("target_entity_id"))
        if (
            edge.get("relation_type") == "connects_to"
            and edge.get("source_entity_type") == "location"
            and edge.get("target_entity_type") == "location"
            and source_name
            and target_name
        ):
            metadata = edge.get("edge_metadata") if isinstance(edge.get("edge_metadata"), dict) else {}
            location_connections.append(
                {
                    "from": source_name,
                    "to": target_name,
                    "travel_ticks": metadata.get("travel_ticks", 20),
                    "terrain": metadata.get("terrain") or edge.get("label") or "route",
                    "route_desc": metadata.get("route_desc") or "",
                    "bidirectional": metadata.get("bidirectional", True),
                    "origin": "user",
                    "selected": True,
                }
            )
        source_name = char_name_by_id.get(edge.get("source_entity_id"))
        target_name = char_name_by_id.get(edge.get("target_entity_id"))
        if (
            edge.get("source_entity_type") == "character"
            and edge.get("target_entity_type") == "character"
            and source_name
            and target_name
        ):
            metadata = edge.get("edge_metadata") if isinstance(edge.get("edge_metadata"), dict) else {}
            relationships.append(
                {
                    "source_name": source_name,
                    "target_name": target_name,
                    "target_type": "character",
                    "relation_type": edge.get("relation_type") or "relationship",
                    "status": edge.get("label") or "",
                    "affinity": metadata.get("affinity", 50),
                    "history": metadata.get("history") or "",
                    "origin": "user",
                    "selected": True,
                }
            )

    source_card = _source_card(focused_source)
    persona_guess = _persona_guess(world, focused_source)
    if members["persona"]:
        persona = members["persona"][0]
        persona_draft = {
            "create": False,
            "name": persona.get("name") or "Traveler",
            "description": persona.get("description") or "",
            "origin": "generated",
            "field_origins": _field_origins(persona, ("name", "description")),
        }
        archetypes = [
            {
                "name": row.get("name") or "",
                "description": row.get("description") or "",
                "origin": "generated",
                "field_origins": _field_origins(row, ("name", "description")),
            }
            for row in members["persona"][1:]
        ]
    else:
        persona_draft = {
            "create": True,
            "name": persona_guess.get("name") or "Traveler",
            "description": persona_guess.get("description") or "",
            "origin": "generated",
            "field_origins": {},
        }
        archetypes = []

    return {
        "world": {
            "name": world.get("name") or "World",
            "description": world.get("description") or "",
            "calendar": _copy(world.get("calendar") or {}),
            "art_prompts": {},
            "origin": "generated",
            "field_origins": {"name": "user", "description": "user", "calendar": "user"},
        },
        "source_card": source_card,
        "characters": char_rows,
        "secondary_npcs": secondary_rows,
        "locations": locations,
        "location_connections": location_connections,
        "relationships": relationships,
        "scenarios": scenario_rows,
        "persona": persona_draft,
        "persona_archetypes": archetypes,
        "lorebook": {
            "create": False,
            "name": f"{world.get('name') or 'World'} — World Lore",
            "description": f"Generated, keyed lore for {world.get('name') or 'this world'}.",
            "generated_book": {"name": f"{world.get('name') or 'World'} — World Lore"},
            "entries": entries,
        },
        "initial_state_snapshot": {},
        "analysis_meta": {"enrichment_report": {"scale": "local", "warnings": [], "conflicts": []}},
    }, bindings


def _entity_ref(
    row: dict[str, Any] | None = None, *, proposal_ref: str | None = None, name: str | None = None
) -> dict[str, Any]:
    if proposal_ref:
        return {_REF_KEY: proposal_ref, "name": name or ""}
    if row is None:
        raise ValueError("an entity reference needs a row or proposal ref")
    return {"id": row["id"], "name": row.get("name") or ""}


def _proposal_ref(
    proposal: dict[str, Any], *, world_id: str, base_revision: int, review_id: str, fingerprint: str
) -> str:
    body = {key: _copy(value) for key, value in proposal.items() if key != "ref"}
    body["requires"] = sorted(set(body.get("requires") or []))
    context = {
        "world_id": world_id,
        "base_revision": base_revision,
        "review_id": review_id,
        "fingerprint": fingerprint,
        "proposal": body,
    }
    return hashlib.sha256(_json(context).encode("utf-8")).hexdigest()


def _make_proposal(
    proposals: list[dict[str, Any]],
    *,
    world_id: str,
    base_revision: int,
    review_id: str,
    fingerprint: str,
    op: str,
    kind: str,
    value: Any,
    reason: str,
    requires: set[str] | list[str] = (),
    target_id: str | None = None,
    field: str | None = None,
) -> str:
    proposal_value = _copy(value)
    if kind == "location" and isinstance(proposal_value, dict):
        raw_tags = proposal_value.get("tags")
        clean_tags = (
            [tag.strip() for tag in raw_tags if isinstance(tag, str) and tag.strip()]
            if isinstance(raw_tags, list)
            else []
        )
        if raw_tags != clean_tags:
            proposal_value["tags"] = clean_tags
    row = {
        "op": op,
        "kind": kind,
        "value": proposal_value,
        "requires": sorted(set(requires)),
        "reason": reason,
    }
    if target_id is not None:
        row["id"] = target_id
    if field is not None:
        row["field"] = field
    row["ref"] = _proposal_ref(
        row,
        world_id=world_id,
        base_revision=base_revision,
        review_id=review_id,
        fingerprint=fingerprint,
    )
    proposals.append(row)
    return row["ref"]


def _matches_by_name(rows: list, name: str, *, location: bool = False) -> list:
    """Match detached preview values and locked apply rows by the very same key."""
    normalize = _location_key if location else _key
    target = normalize(name)
    if not target:
        return []
    return [row for row in rows if normalize(row.get("name") if isinstance(row, dict) else row.name) == target]


def _agentive(row: dict[str, Any]) -> bool:
    metadata = row.get("card_metadata") if isinstance(row.get("card_metadata"), dict) else {}
    return bool(
        row.get("agentive") or row.get("is_agentive") or metadata.get("agentive") or metadata.get("is_agentive")
    )


def _can_act(row: dict[str, Any]) -> bool:
    kind = row.get("presence_kind") or "person"
    return kind == "person" or (kind == "entity" and _agentive(row))


def _location_candidate(
    name: str,
    *,
    description: str = "",
    atmosphere: str = "",
    tags: list[str] | None = None,
    image_prompt: str = "",
    map_x: Any = None,
    map_y: Any = None,
    origin: str = "source",
) -> dict[str, Any] | None:
    clean = str(name or "").strip()
    if not clean or len(clean) > 100 or "{{" in clean or "\n" in clean or not _location_key(clean):
        return None
    result = {
        "name": clean,
        "description": str(description or "").strip(),
        "atmosphere": str(atmosphere or "").strip(),
        "tags": [str(tag).strip() for tag in (tags or []) if isinstance(tag, str) and tag.strip()],
        "image_prompt": str(image_prompt or "").strip(),
        "map_x": map_x,
        "map_y": map_y,
        "origin": origin,
    }
    return result


def _build_seed(
    candidate: dict[str, Any],
    *,
    world: dict[str, Any],
    calendar: dict[str, Any],
    location: dict[str, Any],
    characters: list[dict[str, Any]],
    locations: list[dict[str, Any]],
    cast: list[dict[str, Any]],
    opening_text: str,
    day: int,
    tick: int,
    phase: str,
    warnings: list[str],
) -> tuple[dict[str, Any], set[str], dict[str, Any]]:
    """Validate opening-local objects/plans and keep deadlines relative to launch."""
    raw_snapshot = candidate.get("initial_state_snapshot")
    raw_snapshot = raw_snapshot if isinstance(raw_snapshot, dict) else {}
    snapshot_objects = raw_snapshot.get("objects")
    snapshot_plans = raw_snapshot.get("npc_plans")
    raw_objects = (
        snapshot_objects if isinstance(snapshot_objects, list) and snapshot_objects else candidate.get("objects")
    )
    raw_plans = snapshot_plans if isinstance(snapshot_plans, list) and snapshot_plans else candidate.get("npc_plans")
    raw_objects = raw_objects if isinstance(raw_objects, list) else []
    raw_plans = raw_plans if isinstance(raw_plans, list) else []
    all_characters = characters
    location_matches = lambda label: _matches_by_name(
        [row for row in locations if row.get("name")], str(label or ""), location=True
    )
    character_matches = lambda label: _matches_by_name(
        [row for row in all_characters if row.get("name")], str(label or "")
    )
    requires: set[str] = set()
    objects: list[dict[str, Any]] = []
    object_aliases: dict[str, dict[str, Any]] = {}

    for raw in raw_objects:
        if not isinstance(raw, dict):
            warnings.append("Skipped a malformed opening object.")
            continue
        name = str(raw.get("name") or "").strip()
        holder_raw = str(raw.get("holder") or "").strip()
        holder_kind, separator, holder_name = holder_raw.partition(":")
        if not name or not separator or holder_kind not in {"location", "character"}:
            if holder_raw.casefold() == "persona":
                warnings.append(f"Skipped persona inventory item {name or 'without a name'}.")
            else:
                warnings.append(f"Skipped an opening object with an unsupported holder: {name or 'unnamed'}.")
            continue
        matches = location_matches(holder_name) if holder_kind == "location" else character_matches(holder_name)
        if len(matches) != 1:
            warnings.append(f"Skipped an opening object with an ambiguous holder: {name}.")
            continue
        holder = matches[0]
        if holder.get("proposal_ref"):
            requires.add(holder["proposal_ref"])
        if holder_kind == "character" and not holder.get("id") and not holder.get("proposal_ref"):
            warnings.append(f"Skipped an opening object with an unresolved holder: {name}.")
            continue
        portable = raw.get("portable", True)
        condition = str(raw.get("condition") or "intact").strip().lower()
        if type(portable) is not bool or condition not in {"intact", "damaged", "broken"}:
            warnings.append(f"Skipped an invalid opening object: {name}.")
            continue
        if not portable and holder_kind != "location":
            warnings.append(f"Skipped a fixed object that is not placed in a location: {name}.")
            continue
        object_card_name = None
        if raw.get("character_id"):
            card_matches = character_matches(raw.get("character_id"))
            if len(card_matches) != 1 or card_matches[0].get("presence_kind") != "object":
                warnings.append(f"Skipped an opening object with an unresolved object card: {name}.")
                continue
            object_card = card_matches[0]
            object_card_name = object_card["name"]
            if object_card.get("proposal_ref"):
                requires.add(object_card["proposal_ref"])
        object_id = f"object:{uuid.uuid4()}"
        item = {
            "id": object_id,
            "name": name[:120],
            "holder": f"{holder_kind}:{holder['name']}",
            "portable": portable,
            "condition": condition,
        }
        if object_card_name:
            item["character_id"] = object_card_name
        try:
            SceneObject.model_validate(item)
        except PydanticValidationError:
            warnings.append(f"Skipped an invalid opening object: {name}.")
            continue
        objects.append(item)
        for alias in (raw.get("id"), raw.get("name")):
            if isinstance(alias, str) and alias.strip():
                object_aliases[_key(alias)] = item
        object_aliases[_key(object_id)] = item

    plans: list[dict[str, Any]] = []
    for raw in raw_plans:
        if not isinstance(raw, dict):
            warnings.append("Skipped a malformed NPC plan.")
            continue
        if "due_day" in raw or "due_tick" in raw or raw.get("cause_event_id") or raw.get("in_transit"):
            warnings.append("Skipped an NPC plan with an absolute or historical deadline.")
            continue
        action = str(raw.get("action") or "attempt").strip().lower()
        if action not in {"visit", "meet", "give", "repair", "tell", "attempt"}:
            warnings.append("Skipped an NPC plan with an unsupported action.")
            continue
        if action == "tell" or raw.get("thread_id"):
            warnings.append("Skipped a disclosure plan without a reviewed, shared obligation.")
            continue
        try:
            delay = raw.get("due_in_ticks")
            if type(delay) is not int or delay < 1:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            warnings.append("Skipped an NPC plan without a positive relative deadline.")
            continue
        actor_matches = character_matches(raw.get("actor_id"))
        place_matches = location_matches(raw.get("location_id"))
        target_matches = character_matches(raw.get("target_id")) if raw.get("target_id") else []
        if len(actor_matches) != 1 or not _can_act(actor_matches[0]) or len(place_matches) != 1:
            warnings.append("Skipped an NPC plan with an unresolved actor or place.")
            continue
        actor = actor_matches[0]
        place = place_matches[0]
        target = target_matches[0] if len(target_matches) == 1 else None
        if raw.get("target_id") and target is None:
            warnings.append("Skipped an NPC plan with an unresolved target.")
            continue
        if action in {"meet", "give"} and (target is None or target is actor or not _can_act(target)):
            warnings.append("Skipped an NPC plan without a distinct agentive target.")
            continue
        if actor.get("proposal_ref"):
            requires.add(actor["proposal_ref"])
        if place.get("proposal_ref"):
            requires.add(place["proposal_ref"])
        if target and target.get("proposal_ref"):
            requires.add(target["proposal_ref"])
        object_row = None
        raw_object = raw.get("object_id")
        if raw_object:
            object_row = object_aliases.get(_key(raw_object))
            if object_row is None:
                warnings.append("Skipped an NPC plan with an unresolved object.")
                continue
            if action in {"give", "repair"} and not object_row:
                continue
        if action in {"give", "repair"} and object_row is None:
            warnings.append("Skipped an NPC plan that needs an object.")
            continue
        actor_holder = f"character:{actor['name']}"
        place_holder = f"location:{place['name']}"
        if action == "give" and (object_row["holder"] != actor_holder or target is None):
            warnings.append("Skipped a gift plan without an object held by its actor.")
            continue
        if action == "repair" and (
            object_row["condition"] != "damaged" or object_row["holder"] not in {actor_holder, place_holder}
        ):
            warnings.append("Skipped a repair plan without an accessible damaged object.")
            continue
        if object_row and object_row["holder"].startswith("location:"):
            # Place-held objects are the only objects introduced as shared defaults.
            pass
        elif action == "repair":
            warnings.append("Skipped a repair plan that depends on a character-held object.")
            continue
        plan = {
            "id": f"plan:{uuid.uuid4()}",
            "actor_id": actor["name"],
            "goal": str(raw.get("goal") or "").strip()[:220],
            "location_id": place["name"],
            "due_in_ticks": delay,
            "action": action,
            "status": "pending",
        }
        if not plan["goal"]:
            warnings.append("Skipped an NPC plan without a goal.")
            continue
        if object_row:
            plan["object_id"] = object_row["id"]
        if target:
            plan["target_id"] = target["name"]
        # Exercise the shared record validator after converting only in memory.
        due_day, due_tick_offset = divmod(tick + delay, calendar["ticks_per_day"])
        due_day += day
        validation_row = {
            **{key: value for key, value in plan.items() if key != "due_in_ticks"},
            "actor_id": actor.get("id") or actor.get("proposal_ref") or actor["name"],
            "location_id": place.get("id") or place.get("proposal_ref") or place["name"],
            "due_day": due_day,
            "due_tick": due_tick_offset,
        }
        if target:
            validation_row["target_id"] = target.get("id") or target.get("proposal_ref") or target["name"]
        try:
            NpcPlan.model_validate(validation_row)
        except PydanticValidationError:
            warnings.append("Skipped an invalid NPC plan.")
            continue
        plans.append(plan)

    # Do not introduce facts about existing objects/plans a second time. The
    # snapshot is the only source for this seed and every accepted item is new.
    seed = {
        "world_clock": {
            "day": day,
            "tick": tick,
            "time_of_day": phase,
            "location": location.get("name"),
        },
        "opening_context": _copy(candidate.get("opening_context") or opening_text),
        "objects": objects,
        "npc_plans": plans,
        "inventory": [],
    }
    cast_ids = [row.get("id") or row.get("proposal_ref") for row in cast]
    cast_ids = [value for value in cast_ids if value]
    seed["scene_character_ids"] = cast_ids
    revision_seed = {"objects": [], "npc_plans": []}
    for item in objects:
        if item["holder"].startswith("location:"):
            revision_seed["objects"].append(_copy(item))
    for plan in plans:
        # An introduction may not create a give/tell effect from an unseen
        # actor/object; location defaults can safely support visit/meet/attempt.
        if plan["action"] in {"visit", "meet", "attempt"}:
            revision_seed["npc_plans"].append(_copy(plan))
        elif plan["action"] == "repair" and plan.get("object_id") in {item["id"] for item in revision_seed["objects"]}:
            revision_seed["npc_plans"].append(_copy(plan))
    return seed, requires, revision_seed


def _add_warnings_from_ai(blueprint: dict[str, Any], warnings: list[str]) -> None:
    report = (blueprint.get("analysis_meta") or {}).get("enrichment_report") or {}
    for warning in report.get("warnings") or []:
        if isinstance(warning, str) and warning not in warnings:
            warnings.append(warning)
    for conflict in report.get("conflicts") or []:
        if isinstance(conflict, dict):
            reason = str(conflict.get("reason") or "Check this suggestion against the source.")
            message = f"{conflict.get('path') or 'suggestion'}: {reason}"
            if message not in warnings:
                warnings.append(message)


def _create_proposals(
    *,
    world: dict[str, Any],
    members: dict[str, list[dict[str, Any]]],
    source: dict[str, Any] | None,
    blueprint: dict[str, Any],
    bindings: list[dict[str, Any]],
    review_id: str,
    base_revision: int,
    fingerprint: str,
    warnings: list[str],
) -> list[dict[str, Any]]:
    from services.world_onboarding_service import _build_character_schedule, _curate_locations

    proposals: list[dict[str, Any]] = []

    def _proposal(proposal_rows: list[dict[str, Any]], **kwargs) -> str:
        return _make_proposal(
            proposal_rows,
            world_id=world["id"],
            base_revision=base_revision,
            review_id=review_id,
            fingerprint=fingerprint,
            **kwargs,
        )

    locations = members["location"]
    characters = members["character"]
    personas = members["persona"]
    books = members["lorebook"]
    scenarios = members["scenario"]
    existing_entries = members["lorebook_entry"]
    calendar_world = type("CalendarWorld", (), {"calendar": world.get("calendar") or {}})()
    calendar = timeline_service.resolve_calendar(calendar_world)
    current_phase_names = [item["name"] for item in calendar["phases"]]
    ticks_per_day = calendar["ticks_per_day"]

    existing_location_by_id = {row["id"]: row for row in locations}
    existing_character_by_id = {row["id"]: row for row in characters}
    existing_persona_by_id = {row["id"]: row for row in personas}
    existing_scenario_by_id = {row["id"]: row for row in scenarios}

    # Locations are candidates only when the card, a member's existing binding,
    # or an explicit generated suggestion names them. A greeting never becomes
    # a Character's shared default location.
    location_candidates: list[dict[str, Any]] = []
    seen_location_candidates: dict[str, dict[str, Any]] = {}

    def add_location(raw: dict[str, Any] | None, *, reason: str) -> None:
        if not raw:
            return
        candidate = _location_candidate(
            raw.get("name"),
            description=raw.get("description") or "",
            atmosphere=raw.get("atmosphere") or "",
            tags=raw.get("tags") if isinstance(raw.get("tags"), list) else [],
            image_prompt=raw.get("image_prompt") or "",
            map_x=raw.get("map_x"),
            map_y=raw.get("map_y"),
            origin=raw.get("origin") or "source",
        )
        if candidate is None:
            return
        key = _location_key(candidate["name"])
        matches = _matches_by_name(locations, candidate["name"], location=True)
        if matches:
            if len(matches) > 1:
                warnings.append(f"Location name is ambiguous; skipped addition: {candidate['name']}.")
            return
        prior = seen_location_candidates.get(key)
        if prior is not None:
            # A source name wins; generated detail may only fill its blank fields.
            for field in ("description", "atmosphere", "tags", "image_prompt", "map_x", "map_y"):
                if _blank(prior.get(field)) and not _blank(candidate.get(field)):
                    prior[field] = _copy(candidate[field])
            return
        candidate["reason"] = reason
        seen_location_candidates[key] = candidate
        location_candidates.append(candidate)

    # A card's binding and its opening-local places are separate evidence: the
    # former may name a base place, the latter only names a place for that start.
    candidate_scenarios = blueprint.get("scenarios") if isinstance(blueprint.get("scenarios"), list) else []

    def is_source_opening(candidate: dict[str, Any]) -> bool:
        context = candidate.get("opening_context")
        origins = candidate.get("field_origins") if isinstance(candidate.get("field_origins"), dict) else {}
        return bool(
            source
            and isinstance(context, dict)
            and context.get("source_field") in {"first_mes", "alternate_greetings"}
            and str(context.get("greeting") or "").strip()
            and origins.get("first_mes") == "card"
        )

    for row in characters:
        default_location = str(row.get("default_location") or "").strip()
        if default_location and not _matches_by_name(locations, default_location, location=True):
            add_location(
                {"name": default_location, "origin": "source"},
                reason="Create the place already named by a character's base location.",
            )
    if source:
        default_location = str(source.get("default_location") or "").strip()
        if default_location and not _matches_by_name(locations, default_location, location=True):
            add_location(
                {"name": default_location, "origin": "source"}, reason="Create the place already named by this card."
            )
    for candidate in candidate_scenarios:
        source_opening = is_source_opening(candidate) if isinstance(candidate, dict) else False
        if (
            isinstance(candidate, dict)
            and (candidate.get("selected", True) or source_opening)
            and str(candidate.get("location_name") or "").strip()
        ):
            add_location(
                {"name": candidate.get("location_name"), "origin": "card"},
                reason="The opening names a place that is not yet in this world's catalog.",
            )

    # Generated locations pass the same deterministic quality gate used by the
    # card flow. Existing/source-named locations above are never rejected by it.
    ai_location_rows = []
    for row in blueprint.get("locations") or []:
        if not isinstance(row, dict) or row.get("id") in existing_location_by_id or not row.get("selected", True):
            continue
        ai_location_rows.append(row)
    if ai_location_rows:
        curated = _curate_locations(
            copy.deepcopy(ai_location_rows),
            char_name=str((source or {}).get("name") or world.get("name") or "World"),
            primary_name="",
            cap=12,
        )
        for row in curated:
            add_location(row, reason="Add a reviewed place suggested from the shared world evidence.")
        kept_keys = {_location_key(row.get("name")) for row in curated}
        for row in ai_location_rows:
            if _location_key(row.get("name")) not in kept_keys:
                warnings.append(f"Skipped a low-confidence generated place: {str(row.get('name') or 'unnamed')[:80]}.")

    location_ref_by_key: dict[str, str] = {}
    location_candidate_by_key: dict[str, dict[str, Any]] = {}
    location_descriptor_by_key: dict[str, dict[str, Any]] = {}
    for candidate in location_candidates:
        key = _location_key(candidate["name"])
        # Re-check unique matching immediately before suggesting the row.
        existing = _matches_by_name(locations, candidate["name"], location=True)
        if existing:
            continue
        value = {
            key: _copy(candidate[key])
            for key in ("name", "description", "atmosphere", "tags", "image_prompt", "map_x", "map_y")
            if not _blank(candidate.get(key))
        }
        if "tags" not in value:
            value["tags"] = []
        if value.get("map_x") is not None and (
            type(value["map_x"]) not in (float, int) or not 0 <= value["map_x"] <= 1
        ):
            value.pop("map_x", None)
        if value.get("map_y") is not None and (
            type(value["map_y"]) not in (float, int) or not 0 <= value["map_y"] <= 1
        ):
            value.pop("map_y", None)
        ref = _proposal(
            proposals,
            op="create",
            kind="location",
            value=value,
            reason=candidate.get("reason") or "Add a reviewed location named by the available world evidence.",
        )
        location_ref_by_key[key] = ref
        location_candidate_by_key[key] = candidate
        location_descriptor_by_key[key] = _entity_ref(proposal_ref=ref, name=candidate["name"])

    def location_descriptor(name: Any) -> dict[str, Any] | None:
        key = _location_key(name)
        if not key:
            return None
        matches = _matches_by_name(locations, str(name), location=True)
        if len(matches) == 1:
            return _entity_ref(matches[0])
        if len(matches) > 1:
            warnings.append(f"Location name is ambiguous; no automatic link was proposed: {str(name)[:80]}.")
            return None
        return location_descriptor_by_key.get(key)

    # Current and generated actors share one name resolver. New rows are never
    # created from the existing roster; only explicitly generated, unowned rows
    # in the bounded draft can become Character proposals.
    character_descriptor_by_key: dict[str, dict[str, Any]] = {
        _key(row.get("name")): _entity_ref(row) for row in characters if _key(row.get("name"))
    }
    character_ref_by_key: dict[str, str] = {}
    for row in blueprint.get("secondary_npcs") or []:
        if not isinstance(row, dict) or row.get("existing_character_id") or row.get("id") in existing_character_by_id:
            continue
        if not row.get("selected", True) or row.get("create_character") is False or not row.get("name"):
            continue
        name = str(row.get("name") or "").strip()
        name_key = _key(name)
        if not name_key:
            warnings.append("Skipped a generated character without a name.")
            continue
        matches = _matches_by_name(characters, name)
        if matches or name_key in character_ref_by_key:
            warnings.append(f"Generated character collides with an existing name; skipped: {name[:80]}.")
            continue
        presence = row.get("presence_kind") or "person"
        if presence not in Character.PRESENCE_KINDS:
            warnings.append(f"Skipped {name[:80]} because its presence kind is invalid.")
            continue
        tier = row.get("cast_tier") or "main"
        binding = row.get("binding_scope") or ("location" if tier == "role" else "world")
        if tier not in Character.CAST_TIERS or binding not in Character.BINDING_SCOPES:
            warnings.append(f"Skipped {name[:80]} because its cast binding is invalid.")
            continue
        location_name = str(row.get("default_location") or "").strip()
        default_location_ref = location_descriptor(location_name) if location_name else None
        if binding == "location" and default_location_ref is None:
            warnings.append(f"Skipped location-bound character {name[:80]} without a named base place.")
            continue
        schedule = _clean_schedule_suggestion(row.get("schedule"), location_descriptor, warnings, name)
        value = {
            "name": name,
            "presence_kind": presence,
            "cast_tier": tier,
            "binding_scope": binding,
            "agentive": bool(row.get("agentive") or row.get("is_agentive")),
        }
        for field in ("description", "personality", "first_mes", "summary", "role_function"):
            if isinstance(row.get(field), str) and row[field].strip():
                value[field] = row[field].strip()
        for field in ("tags", "visual_tags"):
            if isinstance(row.get(field), list):
                value[field] = [item.strip() for item in row[field] if isinstance(item, str) and item.strip()]
        if default_location_ref:
            value["default_location_ref"] = default_location_ref
        if schedule:
            value["schedule"] = schedule
        if tier == "role" and not str(value.get("role_function") or "").strip():
            warnings.append(f"Skipped role character {name[:80]} without a job.")
            continue
        requires = _proposal_refs(value)
        ref = _proposal(
            proposals,
            op="create",
            kind="character",
            value=value,
            requires=requires,
            reason="Add a distinct, reviewed cast member suggested from the shared world evidence.",
        )
        character_ref_by_key[name_key] = ref
        character_descriptor_by_key[name_key] = _entity_ref(proposal_ref=ref, name=name)

    def character_descriptor(name: Any) -> dict[str, Any] | None:
        target = _key(name)
        if not target:
            return None
        matches = _matches_by_name(characters, str(name))
        if len(matches) == 1:
            return _entity_ref(matches[0])
        if len(matches) > 1:
            warnings.append(f"Character name is ambiguous; no automatic link was proposed: {str(name)[:80]}.")
            return None
        return character_descriptor_by_key.get(target)

    # A single existing persona is a deterministic default. With no persona,
    # the card helper supplies the editable proposal; multiple existing
    # personas require a unique name from the opening instead of first-row wins.
    persona_ref: str | None = None
    persona_descriptor: dict[str, Any] | None = None
    if not personas:
        persona_draft = blueprint.get("persona") if isinstance(blueprint.get("persona"), dict) else {}
        guess = _persona_guess(world, source)
        name = str(persona_draft.get("name") or guess.get("name") or "Traveler").strip()[:60]
        description = str(persona_draft.get("description") or guess.get("description") or "").strip()[:500]
        if not name:
            name = "Traveler"
        persona_ref = _proposal(
            proposals,
            op="create",
            kind="persona",
            value={"name": name, "description": description},
            reason="Create a playable persona template from the card or world premise.",
        )
        persona_descriptor = _entity_ref(proposal_ref=persona_ref, name=name)
    elif len(personas) == 1:
        persona_descriptor = _entity_ref(personas[0])
    else:
        persona_draft = blueprint.get("persona") if isinstance(blueprint.get("persona"), dict) else {}
        candidate_name = str(persona_draft.get("name") or "").strip()
        matched = _matches_by_name(personas, candidate_name) if candidate_name else []
        if len(matched) == 1:
            persona_descriptor = _entity_ref(matched[0])

    # Create one editable generated book, never append into an authored or
    # activated book. Duplicates are compared using complete normalized text.
    generated_book_ref: str | None = None
    generated_book_descriptor: dict[str, Any] | None = None
    lore = blueprint.get("lorebook") if isinstance(blueprint.get("lorebook"), dict) else {}
    raw_entries = [
        entry
        for entry in (lore.get("entries") or [])
        if isinstance(entry, dict) and entry.get("origin") == "generated" and entry.get("selected", True)
    ]
    seen_content = {_content_key(row.get("content")) for row in existing_entries if _content_key(row.get("content"))}
    clean_entries: list[dict[str, Any]] = []
    for row in raw_entries:
        content = str(row.get("content") or "").strip()
        keys = [str(key).strip() for key in row.get("keys") or [] if isinstance(key, str) and key.strip()]
        signature = _content_key(content)
        if not content or not keys:
            warnings.append("Skipped generated lore without complete text or a trigger key.")
            continue
        if signature in seen_content:
            warnings.append("Skipped generated lore that duplicates canon text.")
            continue
        seen_content.add(signature)
        entry = {
            "content": content,
            "keys": keys[:10],
            "category": str(row.get("category") or "").strip() or None,
            "tags": [str(tag).strip() for tag in row.get("tags") or [] if isinstance(tag, str) and tag.strip()],
            "secondary_keys": [
                str(key).strip() for key in row.get("secondary_keys") or [] if isinstance(key, str) and key.strip()
            ],
            "case_sensitive": bool(row.get("case_sensitive", False)),
            "selective_logic": row.get("selective_logic") if isinstance(row.get("selective_logic"), str) else None,
            "probability": row.get("probability")
            if type(row.get("probability")) is int and 0 <= row["probability"] <= 100
            else None,
            "enabled": bool(row.get("enabled", True)),
            "constant": False,
            "always_on": False,
            "origin": "generated",
            "selected": True,
        }
        clean_entries.append(entry)
    if clean_entries:
        book_name = str(
            ((lore.get("generated_book") or {}).get("name") if isinstance(lore.get("generated_book"), dict) else "")
            or lore.get("name")
            or f"{world.get('name') or 'World'} — World Lore"
        ).strip()
        name_matches = _matches_by_name(books, book_name)
        if name_matches:
            warnings.append(f"Skipped generated lore because a book with that name already exists: {book_name[:80]}.")
        else:
            generated_book_ref = _proposal(
                proposals,
                op="create",
                kind="lorebook",
                value={
                    "name": book_name,
                    "description": str(
                        lore.get("description") or f"Generated keyed lore for {world.get('name') or 'this world'}"
                    ).strip(),
                    "entries": clean_entries,
                },
                reason="Keep new keyed lore together in its own editable world book.",
            )
            generated_book_descriptor = _entity_ref(proposal_ref=generated_book_ref, name=book_name)

    # Spatial routes and social links are additions only. Existing WorldEdge
    # rows are never edited, even when a generated label/metadata differs.
    edge_rows = members["edge"]
    edge_keys: set[tuple[str, str, str, str, str]] = set()
    for edge in edge_rows:
        edge_keys.add(
            (
                edge.get("source_entity_type") or "",
                edge.get("source_entity_id") or "",
                edge.get("target_entity_type") or "",
                edge.get("target_entity_id") or "",
                edge.get("relation_type") or "",
            )
        )
    candidate_edges: list[dict[str, Any]] = []
    for row in blueprint.get("location_connections") or []:
        if isinstance(row, dict) and row.get("selected", True) and row.get("origin") == "generated":
            candidate_edges.append({"type": "route", **row})
    for row in blueprint.get("relationships") or []:
        if isinstance(row, dict) and row.get("selected", True) and row.get("origin") == "generated":
            candidate_edges.append({"type": "relationship", **row})
    seen_edge_keys: set[tuple[str, str, str, str, str]] = set()
    for row in candidate_edges:
        if row["type"] == "route":
            source_ref = location_descriptor(row.get("from") or row.get("source"))
            target_ref = location_descriptor(row.get("to") or row.get("target"))
            relation_type = "connects_to"
            source_type = target_type = "location"
            try:
                ticks = row.get("travel_ticks")
                if type(ticks) is not int or ticks < 1:
                    raise ValueError
            except (TypeError, ValueError):
                warnings.append("Skipped a route without a positive travel time.")
                continue
            terrain = str(row.get("terrain") or "route").strip()[:80] or "route"
            bidirectional = row.get("bidirectional", True)
            if type(bidirectional) is not bool:
                warnings.append("Skipped a route with an invalid direction flag.")
                continue
            edge_metadata = {"travel_ticks": ticks, "terrain": terrain, "bidirectional": bidirectional}
            route_desc = str(row.get("route_desc") or "").strip()[:220]
            if route_desc:
                edge_metadata["route_desc"] = route_desc
            label = f"{terrain} ({ticks}m)"
        else:
            if row.get("target_type") != "character":
                continue
            source_ref = character_descriptor(row.get("source_name"))
            target_ref = character_descriptor(row.get("target_name"))
            relation_type = str(row.get("relation_type") or "relationship").strip().lower()[:40]
            if not relation_type or not re.fullmatch(r"[a-z0-9 _-]+", relation_type):
                warnings.append("Skipped a generated relationship with an invalid type.")
                continue
            source_type = target_type = "character"
            label = str(row.get("status") or relation_type).strip()[:100] or relation_type
            edge_metadata = {}
            if type(row.get("affinity")) is int and 0 <= row["affinity"] <= 100:
                edge_metadata["affinity"] = row["affinity"]
            if str(row.get("history") or "").strip():
                edge_metadata["history"] = str(row["history"]).strip()[:240]
        if not source_ref or not target_ref:
            continue
        if source_ref.get("id") and source_ref["id"] == target_ref.get("id"):
            continue
        source_identity = source_ref.get("id") or source_ref.get(_REF_KEY)
        target_identity = target_ref.get("id") or target_ref.get(_REF_KEY)
        if not source_identity or not target_identity:
            continue
        directed = (source_type, source_identity, target_type, target_identity, relation_type)
        reverse = (target_type, target_identity, source_type, source_identity, relation_type)
        is_bidirectional = row.get("bidirectional", True) if row["type"] == "route" else True
        if (
            directed in edge_keys
            or directed in seen_edge_keys
            or (is_bidirectional and (reverse in edge_keys or reverse in seen_edge_keys))
        ):
            warnings.append("Skipped a generated edge already present in the world graph.")
            continue
        seen_edge_keys.add(directed)
        requires = {ref for endpoint in (source_ref, target_ref) if (ref := endpoint.get(_REF_KEY))}
        _proposal(
            proposals,
            op="create",
            kind="edge",
            value={
                "source_entity_type": source_type,
                "source": source_ref,
                "target_entity_type": target_type,
                "target": target_ref,
                "relation_type": relation_type,
                "label": label,
                "edge_metadata": edge_metadata,
            },
            requires=requires,
            reason="Add a reviewed relationship between two existing or newly proposed world members.",
        )

    # Bind each reviewed opening to catalog IDs without importing the first
    # opening's state into siblings. All references to new rows are explicit.
    all_characters: list[dict[str, Any]] = [{**row, "proposal_ref": None} for row in characters]
    for row in blueprint.get("secondary_npcs") or []:
        if not isinstance(row, dict) or not row.get("name"):
            continue
        ref = character_ref_by_key.get(_key(row.get("name")))
        if ref:
            agentive = bool(row.get("agentive") or row.get("is_agentive"))
            all_characters.append(
                {
                    "id": None,
                    "name": str(row.get("name")).strip(),
                    "proposal_ref": ref,
                    "presence_kind": row.get("presence_kind") or "person",
                    "agentive": agentive,
                    "card_metadata": {"agentive": agentive},
                }
            )
    all_locations: list[dict[str, Any]] = [{**row, "proposal_ref": None} for row in locations]
    for key, descriptor in location_descriptor_by_key.items():
        all_locations.append({"id": None, "name": descriptor.get("name"), "proposal_ref": descriptor[_REF_KEY]})

    generated_scenario_refs: list[str] = []
    current_primary = any(
        row.get("is_primary") for row in scenarios if row.get("scenario_kind", "opening") == "opening"
    )
    conflict_paths = {
        str(row.get("path") or "")
        for row in ((blueprint.get("analysis_meta") or {}).get("enrichment_report") or {}).get("conflicts") or []
        if isinstance(row, dict)
    }
    for index, candidate in enumerate(candidate_scenarios):
        if not isinstance(candidate, dict):
            continue
        source_opening = is_source_opening(candidate)
        opening_draft = candidate.get("opening_draft") if isinstance(candidate.get("opening_draft"), dict) else {}
        generated_opening = (
            str(candidate.get("first_mes") or "").strip()
            and (candidate.get("field_origins") or {}).get("first_mes") == "generated"
        ) or (str(opening_draft.get("text") or "").strip() and opening_draft.get("origin") == "generated")
        path_prefixes = {f"scenarios.{index}.first_mes", f"scenarios.{candidate.get('id')}.first_mes"}
        has_opening_conflict = any(path in conflict_paths for path in path_prefixes)
        if source_opening and has_opening_conflict:
            warnings.append("A card-authored opening was retained for explicit review despite an audit conflict.")
        if (
            not candidate.get("selected", True)
            and not source_opening
            and (not generated_opening or has_opening_conflict)
        ):
            continue
        if generated_opening:
            warnings.append("A generated opening is available only as an explicit review proposal.")
        binding = bindings[index] if index < len(bindings) else {"row": None, "collision": False}
        if binding.get("collision"):
            warnings.append("A greeting matches more than one existing opening; no proposal was made for it.")
            continue
        target_row = binding.get("row")
        if target_row is None and candidate.get("id") in existing_scenario_by_id:
            target_row = existing_scenario_by_id[candidate["id"]]
        greeting = str(
            candidate.get("first_mes")
            or candidate.get("opening_message")
            or (
                (candidate.get("opening_draft") or {}).get("text")
                if isinstance(candidate.get("opening_draft"), dict)
                else ""
            )
            or ""
        ).strip()
        if not greeting:
            warnings.append(
                f"Opening {str(candidate.get('title') or candidate.get('name') or index + 1)[:80]} needs reviewed text."
            )
            continue
        title = str(candidate.get("title") or candidate.get("name") or "").strip()
        if not title:
            source_name = str((source or {}).get("name") or world.get("name") or "World")
            title = f"{source_name} — Opening {index + 1}"
        title = title[:100]
        place = location_descriptor(candidate.get("location_name"))
        if place is None and len(locations) == 1:
            place = _entity_ref(locations[0])
            warnings.append(f"Used the only catalogued place as the starting point for {title[:80]}.")
        if place is None:
            warnings.append(f"Opening has no unambiguous named starting place: {title[:80]}.")
            continue
        if _REF_KEY in place:
            place_row = next((row for row in all_locations if row.get("proposal_ref") == place[_REF_KEY]), None)
        else:
            place_row = existing_location_by_id.get(place.get("id"))
        if place_row is None:
            warnings.append(f"Opening has an unresolved starting place: {title[:80]}.")
            continue

        cast_names = candidate.get("cast_names") if isinstance(candidate.get("cast_names"), list) else []
        if not cast_names and source is not None and _can_act(source):
            cast_names = [source.get("name")]
        cast: list[dict[str, Any]] = []
        seen_cast: set[str] = set()
        for name in cast_names:
            descriptor = character_descriptor(name)
            if descriptor is None:
                continue
            identity = descriptor.get("id") or descriptor.get(_REF_KEY)
            if not identity or identity in seen_cast:
                continue
            actor = (
                existing_character_by_id.get(descriptor["id"])
                if descriptor.get("id")
                else next((item for item in all_characters if item.get("proposal_ref") == descriptor[_REF_KEY]), None)
            )
            if actor and _can_act(actor):
                cast.append({**actor, "proposal_ref": descriptor.get(_REF_KEY)})
                seen_cast.add(identity)
        if cast_names and not cast:
            warnings.append(f"Opening has no resolvable present cast; it remains narrator-led: {title[:80]}.")

        persona_name = str(candidate.get("persona_name") or "").strip()
        persona_value: dict[str, Any] | None = None
        if persona_name:
            matching_personas = _matches_by_name(personas, persona_name)
            if len(matching_personas) == 1:
                persona_value = _entity_ref(matching_personas[0])
            elif len(matching_personas) > 1:
                warnings.append(f"Persona is ambiguous for opening {title[:80]}.")
        if persona_value is None:
            if persona_descriptor is not None and (len(personas) <= 1 or persona_name):
                persona_value = persona_descriptor
            elif len(personas) > 1:
                warnings.append(f"Choose a persona before linking opening {title[:80]}.")
        existing_persona_id = target_row.get("suggested_persona_id") if target_row else None
        if target_row and existing_persona_id:
            if existing_persona_id in existing_persona_by_id:
                persona_value = _entity_ref(existing_persona_by_id[existing_persona_id])
            else:
                warnings.append(f"Preserved an opening's nonempty persona link outside this catalog: {title[:80]}.")

        if target_row is None and persona_value is None:
            warnings.append(f"Opening has no unambiguous persona and was not proposed: {title[:80]}.")
            continue
        if target_row is not None:
            primary = bool(target_row.get("is_primary"))
        else:
            primary = not current_primary and not generated_scenario_refs and bool(candidate.get("is_primary", True))

        exact_tick = candidate.get("start_tick")
        if exact_tick is None:
            snapshot_clock = (candidate.get("initial_state_snapshot") or {}).get("world_clock")
            if isinstance(snapshot_clock, dict) and type(snapshot_clock.get("tick")) is int:
                exact_tick = snapshot_clock["tick"]
        if type(exact_tick) is not int or not 0 <= exact_tick < ticks_per_day:
            exact_tick = None
        phase_hint = str(
            candidate.get("start_phase")
            or candidate.get("story_time")
            or (
                ((candidate.get("initial_state_snapshot") or {}).get("world_clock") or {}).get("time_of_day")
                if isinstance(candidate.get("initial_state_snapshot"), dict)
                else ""
            )
            or current_phase_names[0]
        ).strip()
        if exact_tick is None:
            phase = timeline_service.snap_phase(calendar_world, phase_hint)
            tick = timeline_service.tick_of_phase(calendar, phase)
        else:
            tick = exact_tick
            phase = timeline_service.phase_at_tick(calendar, tick)
        day = candidate.get("start_day")
        if type(day) is not int or day < 1:
            day = 1
        if target_row:
            # Existing zero values are real clock positions and are never gaps.
            if target_row.get("start_tick") is not None:
                tick = target_row["start_tick"]
                if type(tick) is int and 0 <= tick < ticks_per_day:
                    phase = timeline_service.phase_at_tick(calendar, tick)
            elif target_row.get("start_phase"):
                phase = timeline_service.snap_phase(calendar_world, target_row["start_phase"])
                tick = timeline_service.tick_of_phase(calendar, phase)
            if target_row.get("start_day") is not None:
                day = target_row["start_day"]

        available_books = [_entity_ref(row) for row in books]
        if generated_book_descriptor:
            available_books.append(generated_book_descriptor)
        raw_seed_snapshot = candidate.get("initial_state_snapshot")
        raw_seed_snapshot = raw_seed_snapshot if isinstance(raw_seed_snapshot, dict) else {}
        seed_for_candidate = {**candidate, "initial_state_snapshot": raw_seed_snapshot}
        opening_seed, seed_requires, revision_seed = _build_seed(
            seed_for_candidate,
            world=world,
            calendar=calendar,
            location=place_row,
            characters=all_characters,
            locations=all_locations,
            cast=cast,
            opening_text=greeting,
            day=day,
            tick=tick,
            phase=phase,
            warnings=warnings,
        )
        cast_refs = [
            _entity_ref(proposal_ref=row["proposal_ref"], name=row["name"])
            if row.get("proposal_ref")
            else _entity_ref(row)
            for row in cast
        ]
        base_requires = set(seed_requires)
        if _REF_KEY in place:
            base_requires.add(place[_REF_KEY])
        if persona_value and _REF_KEY in persona_value:
            base_requires.add(persona_value[_REF_KEY])
        for item in cast_refs:
            if _REF_KEY in item:
                base_requires.add(item[_REF_KEY])
        for item in available_books:
            if _REF_KEY in item:
                base_requires.add(item[_REF_KEY])
        if target_row is None:
            value = {
                "name": title,
                "description": str(candidate.get("description") or "").strip()[:1000] or None,
                "prompt_template": "",
                "opening_message": greeting,
                "character_id": source.get("id") if source else None,
                "character_ids": cast_refs,
                "location_id": place,
                "start_day": day,
                "start_tick": tick,
                "start_phase": phase,
                "lorebook_ids": available_books,
                "suggested_persona_id": persona_value,
                "scenario_kind": "opening",
                "group_id": review_id if source else None,
                "variant_index": int(candidate.get("variant_index", index))
                if type(candidate.get("variant_index", index)) is int
                else index,
                "is_primary": primary,
                "initial_state_snapshot": opening_seed,
            }
            if value["description"] is None:
                value.pop("description")
            create_ref = _proposal(
                proposals,
                op="create",
                kind="scenario",
                value=value,
                requires=base_requires,
                reason=(
                    "Review this generated opening text before adding a new life."
                    if generated_opening
                    else "Add this independent opening without changing existing lives or sibling paths."
                ),
            )
            generated_scenario_refs.append(create_ref)
            continue

        # Fill one missing column at a time. Each saved before value is absent,
        # blank text, or an empty container so catalog_at can restore it.
        scenario_fill_refs: dict[str, str] = {}

        def propose_fill(field: str, value: Any, reason: str, *, requires: set[str] | None = None) -> str | None:
            if field not in _FILL_FIELDS["scenario"] or not _blank(target_row.get(field)) or _blank(value):
                return None
            locked = (target_row.get("initial_state_snapshot") or {}).get("locked_fields") or []
            if field in locked or f"scenarios.{target_row['id']}.{field}" in locked:
                warnings.append(f"Preserved a locked opening field: {title[:80]} ({field}).")
                return None
            return _proposal(
                proposals,
                op="fill",
                kind="scenario",
                target_id=target_row["id"],
                field=field,
                value=value,
                requires=requires or set(),
                reason=reason,
            )

        if greeting:
            reason = (
                "Review this generated opening text before adding it to the existing opening."
                if generated_opening
                else "Keep the reviewed greeting as this opening's text."
            )
            ref = propose_fill("opening_message", greeting, reason)
            if ref:
                scenario_fill_refs["opening_message"] = ref
        if cast_refs:
            ref = propose_fill(
                "character_ids",
                cast_refs,
                "Link only the people or agentive entities present in this opening.",
                requires={item[_REF_KEY] for item in cast_refs if _REF_KEY in item},
            )
            if ref:
                scenario_fill_refs["character_ids"] = ref
        if persona_value:
            ref = propose_fill(
                "suggested_persona_id",
                persona_value,
                "Choose the unambiguous persona proposed for this opening.",
                requires={persona_value[_REF_KEY]} if _REF_KEY in persona_value else set(),
            )
            if ref:
                scenario_fill_refs["suggested_persona_id"] = ref
        if target_row.get("start_day") is None:
            ref = propose_fill("start_day", day, "Give this opening an editable starting day.")
            if ref:
                scenario_fill_refs["start_day"] = ref
        if target_row.get("start_tick") is None:
            ref = propose_fill("start_tick", tick, "Give this opening an exact starting tick in the world's calendar.")
            if ref:
                scenario_fill_refs["start_tick"] = ref
        if _blank(target_row.get("start_phase")):
            ref = propose_fill("start_phase", phase, "Derive the phase from this opening's exact start tick.")
            if ref:
                scenario_fill_refs["start_phase"] = ref
        if target_row.get("location_id") is None:
            ref = propose_fill(
                "location_id",
                place,
                "Link this opening to its named starting place.",
                requires={place[_REF_KEY]} if _REF_KEY in place else set(),
            )
            if ref:
                scenario_fill_refs["location_id"] = ref
        if _blank(target_row.get("lorebook_ids")) and available_books:
            propose_fill(
                "lorebook_ids",
                available_books,
                "Attach the canon books available to a new life in this world.",
                requires={item[_REF_KEY] for item in available_books if _REF_KEY in item},
            )
        if _blank(target_row.get("initial_state_snapshot")):
            persona_is_local = (
                target_row.get("suggested_persona_id") in existing_persona_by_id
                if target_row.get("suggested_persona_id") is not None
                else bool(persona_value)
            )
            location_is_local = (
                target_row.get("location_id") in existing_location_by_id
                if target_row.get("location_id") is not None
                else bool(place)
            )
            cast_is_local = all(
                char_id in existing_character_by_id for char_id in (target_row.get("character_ids") or [])
            )
            valid_clock = type(day) is int and day >= 1 and type(tick) is int and 0 <= tick < ticks_per_day
            if persona_is_local and location_is_local and cast_is_local and valid_clock:
                seed_requires = set(base_requires)
                seed_requires.update(
                    scenario_fill_refs.get(field)
                    for field in (
                        "location_id",
                        "suggested_persona_id",
                        "character_ids",
                        "start_day",
                        "start_tick",
                        "start_phase",
                    )
                    if scenario_fill_refs.get(field)
                )
                propose_fill(
                    "initial_state_snapshot",
                    opening_seed,
                    "Seed only the reviewed opening's scene, place-held objects, and relative NPC plans.",
                    requires=seed_requires,
                )
            else:
                warnings.append(
                    f"No opening seed proposed until its place, persona, cast, and clock are resolvable: {title[:80]}."
                )

    # Fill missing persona descriptions and location atmosphere/descriptions
    # only from grounded source text or suggestions returned by the bounded pass.
    draft_characters = list(blueprint.get("characters") or []) + list(blueprint.get("secondary_npcs") or [])
    draft_chars_by_id = {
        row.get("existing_character_id") or row.get("id"): row
        for row in draft_characters
        if isinstance(row, dict) and (row.get("existing_character_id") or row.get("id"))
    }
    shared_text = "\n".join(
        [str(world.get("description") or "")]
        + [
            str((source or {}).get(field) or "")
            for field in ("description", "personality", "creator_notes", "system_prompt")
        ]
        + [str(row.get("content") or "") for row in existing_entries if row.get("enabled", True)]
    ).casefold()
    for row in characters:
        if not _blank(row.get("description")):
            continue
        suggested = draft_chars_by_id.get(row["id"], {}).get("description")
        if _blank(suggested) and not _blank(row.get("summary")):
            suggested = row.get("summary")
        if not _blank(suggested):
            _proposal(
                proposals,
                op="fill",
                kind="character",
                target_id=row["id"],
                field="description",
                value=str(suggested).strip(),
                reason="Fill an empty character description from its existing summary or reviewed enrichment.",
            )
        draft_row = draft_chars_by_id.get(row["id"], {})
        if _blank(row.get("default_location")) and not _blank(draft_row.get("default_location")):
            proposed_location = str(draft_row["default_location"]).strip()
            # Shared default locations may not be sourced from an opening.
            if _key(proposed_location) in shared_text:
                resolved = location_descriptor(proposed_location)
                if resolved and "id" in resolved:
                    _proposal(
                        proposals,
                        op="fill",
                        kind="character",
                        target_id=row["id"],
                        field="default_location",
                        value=resolved["name"],
                        reason="Link the character to a base place supported by shared world evidence.",
                    )
        if _blank(row.get("schedule")) and _can_act(row) and not _blank(row.get("default_location")):
            default_matches = _matches_by_name(locations, str(row.get("default_location")), location=True)
            if len(default_matches) == 1:
                schedule = _build_character_schedule(
                    str(row.get("name") or "Character"),
                    str(row.get("presence_kind") or "person"),
                    calendar,
                    [{"name": default_matches[0]["name"]}],
                    raw_schedule=None,
                )
                if schedule:
                    _proposal(
                        proposals,
                        op="fill",
                        kind="character",
                        target_id=row["id"],
                        field="schedule",
                        value=schedule,
                        reason="Add a deterministic routine anchored to the character's existing base place.",
                    )

    draft_locations = [row for row in blueprint.get("locations") or [] if isinstance(row, dict)]
    for row in locations:
        candidate = next((item for item in draft_locations if item.get("id") == row["id"]), None)
        if candidate is None:
            matches = _matches_by_name(draft_locations, str(row.get("name") or ""), location=True)
            candidate = matches[0] if len(matches) == 1 else None
        if candidate is None:
            continue
        for field in ("description", "atmosphere"):
            if _blank(row.get(field)) and not _blank(candidate.get(field)):
                _proposal(
                    proposals,
                    op="fill",
                    kind="location",
                    target_id=row["id"],
                    field=field,
                    value=str(candidate[field]).strip(),
                    reason=f"Fill the empty place {field} from its reviewed world description.",
                )

    for row in personas:
        if _blank(row.get("description")):
            candidate = blueprint.get("persona") if isinstance(blueprint.get("persona"), dict) else {}
            if not _blank(candidate.get("description")) and _matches_by_name(
                personas, str(candidate.get("name") or "")
            ) == [row]:
                _proposal(
                    proposals,
                    op="fill",
                    kind="persona",
                    target_id=row["id"],
                    field="description",
                    value=str(candidate["description"]).strip(),
                    reason="Fill the empty persona description from its reviewed template.",
                )

    return proposals


def _clean_schedule_suggestion(
    raw: Any,
    location_descriptor,
    warnings: list[str],
    character_name: str,
) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    cleaned: list[dict[str, Any]] = []
    seen_phases: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        phase = str(item.get("phase") or "").strip()
        name = str(item.get("location_name") or item.get("location") or "").strip()
        place = location_descriptor(name) if name else None
        if not phase or not place or _key(phase) in seen_phases:
            warnings.append(f"Skipped an unresolved routine slot for {character_name[:80]}.")
            continue
        row = {
            "phase": phase,
            "location_name": place["name"],
            "activity": str(item.get("activity") or f"Present at {place['name']}").strip()[:180],
            "probability": item.get("probability", 1.0),
        }
        if _REF_KEY in place:
            row["location_ref"] = place
        else:
            row["location_id"] = place["id"]
        cleaned.append(row)
        seen_phases.add(_key(phase))
    return cleaned


def _validate_materialized_seed(seed: dict[str, Any], *, world: World, members: dict[str, list[Any]]) -> None:
    if seed.get("inventory"):
        raise ValidationError("An enrichment seed cannot grant persona inventory.", field="proposals")
    clock = seed.get("world_clock")
    calendar = timeline_service.resolve_calendar(world)
    if (
        not isinstance(clock, dict)
        or type(clock.get("day")) is not int
        or clock["day"] < 1
        or type(clock.get("tick")) is not int
        or not 0 <= clock["tick"] < calendar["ticks_per_day"]
        or clock.get("time_of_day") != timeline_service.phase_at_tick(calendar, clock["tick"])
        or clock.get("location_id") not in {row.id for row in members["location"]}
    ):
        raise ValidationError("An opening seed clock must point at a valid local place and time.", field="proposals")
    characters = {row.id: row for row in members["character"]}
    locations = {row.id: row for row in members["location"]}
    objects: dict[str, SceneObject] = {}
    linked_object_cards: set[str] = set()
    for raw in seed.get("objects") or []:
        try:
            item = SceneObject.model_validate(raw)
        except PydanticValidationError as exc:
            raise ValidationError("An opening object is invalid.", field="proposals") from exc
        if item.id in objects or item.holder == "persona":
            raise ValidationError(
                "Opening object IDs must be unique and cannot grant persona inventory.", field="proposals"
            )
        holder_kind, _, holder_id = item.holder.partition(":")
        if holder_kind == "location":
            if holder_id not in locations:
                raise ValidationError("An opening object holder is outside this world.", field="proposals")
        elif holder_kind == "character":
            if holder_id not in characters or not item.portable:
                raise ValidationError(
                    "A held opening object needs a local character and must be portable.", field="proposals"
                )
        else:
            raise ValidationError("An opening object needs a local place or character holder.", field="proposals")
        if item.character_id and (
            item.character_id not in characters or (characters[item.character_id].presence_kind or "person") != "object"
        ):
            raise ValidationError("An opening object card is outside this world.", field="proposals")
        if item.character_id and item.character_id in linked_object_cards:
            raise ValidationError("Each object card may be linked to only one physical item.", field="proposals")
        if item.character_id:
            linked_object_cards.add(item.character_id)
        objects[item.id] = item
    cast = set(seed.get("scene_character_ids") or [])
    if any(char_id not in characters or not _can_act(_row_data(characters[char_id])) for char_id in cast):
        raise ValidationError("Opening company must be local, present agentive characters.", field="proposals")
    plans_seen = set()
    for raw in seed.get("npc_plans") or []:
        if not isinstance(raw, dict) or "due_in_ticks" not in raw or "due_day" in raw or "due_tick" in raw:
            raise ValidationError("NPC plans need relative deadlines, not absolute history.", field="proposals")
        if raw.get("thread_id") or raw.get("action") == "tell":
            raise ValidationError("An introduction cannot disclose an unreviewed fact.", field="proposals")
        delay = raw.pop("due_in_ticks")
        if type(delay) is not int or delay < 1:
            raise ValidationError("NPC plans need positive relative deadlines.", field="proposals")
        total = clock["tick"] + delay
        due_day = clock["day"] + total // calendar["ticks_per_day"]
        due_tick = total % calendar["ticks_per_day"]
        normalized = {**raw, "due_day": due_day, "due_tick": due_tick}
        try:
            plan = NpcPlan.model_validate(normalized)
        except PydanticValidationError as exc:
            raise ValidationError("An NPC plan is invalid.", field="proposals") from exc
        if plan.id in plans_seen:
            raise ValidationError("NPC plan IDs must be unique.", field="proposals")
        plans_seen.add(plan.id)
        actor = characters.get(plan.actor_id)
        if actor is None or not _can_act(_row_data(actor)):
            raise ValidationError("NPC plans belong only to local person or agentive actors.", field="proposals")
        if plan.location_id not in locations or (plan.target_id and plan.target_id not in characters):
            raise ValidationError("NPC plan references must belong to this world.", field="proposals")
        if plan.action in {"meet", "give"} and plan.target_id and not _can_act(_row_data(characters[plan.target_id])):
            raise ValidationError("Meeting and gift plans need an agentive target.", field="proposals")
        obj = objects.get(plan.object_id) if plan.object_id else None
        if plan.object_id and obj is None:
            raise ValidationError("NPC plan object is not in this opening.", field="proposals")
        if plan.action == "give" and (obj is None or obj.holder != f"character:{plan.actor_id}"):
            raise ValidationError("A gift plan needs an object held by its actor.", field="proposals")
        if plan.action == "repair" and (
            obj is None
            or obj.condition != "damaged"
            or obj.holder not in {f"character:{plan.actor_id}", f"location:{plan.location_id}"}
        ):
            raise ValidationError("A repair plan needs an accessible damaged object.", field="proposals")
        raw["due_in_ticks"] = delay


def _build_review_seed_for_row(
    value: dict[str, Any],
    *,
    world: World,
    members: dict[str, list[Any]],
    created_by_ref: dict[str, Any],
) -> dict[str, Any]:
    """Resolve name/ref-based opening seed references at the write boundary."""
    location = _resolve_row_ref(value.get("location_id"), "location", members, created_by_ref)
    persona = _resolve_row_ref(value.get("suggested_persona_id"), "persona", members, created_by_ref)
    if location is None or persona is None:
        raise WorldConflict(
            "An opening dependency is no longer available.", field="world_revision", details={"action": "preview"}
        )
    cast = [_resolve_row_ref(item, "character", members, created_by_ref) for item in value.get("character_ids") or []]
    if any(row is None for row in cast):
        raise WorldConflict(
            "An opening cast reference is no longer available.", field="world_revision", details={"action": "preview"}
        )
    actors_by_id = {row.id: row for row in members["character"]}
    refs = {row.id: row.id for row in [*members["character"], *members["location"]]}
    draft = {
        "initial_state_snapshot": _resolve_seed_references(
            value.get("initial_state_snapshot") or {}, models=members, created_by_ref=created_by_ref
        ),
        "start_day": value["start_day"],
        "start_tick": value["start_tick"],
        "start_phase": value["start_phase"],
        "first_mes": value["opening_message"],
    }
    seed = resolve_seed(
        draft,
        refs,
        cast=[row.id for row in cast if row is not None],
        location=location,
        persona=persona,
        actors=actors_by_id,
    )
    _validate_materialized_seed(seed, world=world, members=members)
    seed["inventory"] = []
    return seed


def _resolve_row_ref(value: Any, kind: str, members: dict[str, list[Any]], created_by_ref: dict[str, Any]):
    if isinstance(value, str):
        rows = members.get(kind, [])
        return next((row for row in rows if row.id == value), None)
    if not isinstance(value, dict):
        return None
    proposal_ref = value.get(_REF_KEY)
    if proposal_ref:
        row = created_by_ref.get(proposal_ref)
        return row if row is not None and _row_kind(row) == kind else None
    row_id = value.get("id")
    if not isinstance(row_id, str):
        return None
    return next((row for row in members.get(kind, []) if row.id == row_id), None)


def _row_kind(row: Any) -> str | None:
    if isinstance(row, Character):
        return "character"
    if isinstance(row, Location):
        return "location"
    if isinstance(row, Persona):
        return "persona"
    if isinstance(row, Lorebook):
        return "lorebook"
    if isinstance(row, Scenario):
        return "scenario"
    if isinstance(row, WorldEdge):
        return "edge"
    return None


def _proposal_refs(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        ref = value.get(_REF_KEY)
        if isinstance(ref, str):
            found.add(ref)
        for child in value.values():
            found.update(_proposal_refs(child))
    elif isinstance(value, list):
        for child in value:
            found.update(_proposal_refs(child))
    return found


def _canonical_proposal(proposal: ReviewProposal | dict[str, Any]) -> dict[str, Any]:
    row = proposal.model_dump(exclude_none=True) if isinstance(proposal, ReviewProposal) else copy.deepcopy(proposal)
    row["requires"] = sorted(set(row.get("requires") or []))
    return row


def _selection_digest(proposals: list[ReviewProposal] | list[dict[str, Any]]) -> tuple[list[str], str]:
    normalized = [_canonical_proposal(proposal) for proposal in proposals]
    normalized.sort(key=lambda row: row["ref"])
    refs = [row["ref"] for row in normalized]
    digest = hashlib.sha256(_json(normalized).encode("utf-8")).hexdigest()
    return refs, digest


def _conflict(message: str, *, world_id: str, revision: int, details: dict[str, Any] | None = None):
    extra = {"world_id": world_id, "world_revision": revision, "action": "preview"}
    if details:
        extra.update(details)
    raise WorldConflict(message, field="world_revision", details=extra)


def _revalidate_proposals(
    req: ApplyRequest,
    *,
    world: World,
    members_data: dict[str, list[dict[str, Any]]],
    fingerprint: str,
    current_revision: int,
) -> list[dict[str, Any]]:
    accepted = [_canonical_proposal(row) for row in req.proposals]
    if len({row["ref"] for row in accepted}) != len(accepted):
        raise ValidationError("Choose each proposal only once.", field="proposals")
    for row in accepted:
        expected = _proposal_ref(
            row,
            world_id=world.id,
            base_revision=req.base_revision,
            review_id=req.review_id,
            fingerprint=fingerprint,
        )
        if expected != row["ref"]:
            _conflict(
                "A proposal changed or belongs to another catalog revision.",
                world_id=world.id,
                revision=current_revision,
            )
    chosen = {row["ref"] for row in accepted}
    missing = sorted({dep for row in accepted for dep in row.get("requires", []) if dep not in chosen})
    if missing:
        _conflict(
            "Select the prerequisites for each accepted proposal.",
            world_id=world.id,
            revision=current_revision,
            details={"missing_requires": missing},
        )
    for row in accepted:
        refs = _proposal_refs(row.get("value"))
        if refs - chosen:
            _conflict(
                "A proposal contains an unselected or dangling reference.", world_id=world.id, revision=current_revision
            )
        _validate_proposal_value(row, world=world, members_data=members_data)
    _check_selected_duplicates(accepted, members_data, world.id, current_revision)
    return accepted


def _reference_identity(value: Any, kind: str) -> str:
    if isinstance(value, str) and value.strip():
        return f"{kind}:{value}"
    if not isinstance(value, dict) or set(value) - {_REF_KEY, "id", "name"}:
        raise ValidationError("A catalog reference has an invalid shape.", field="proposals")
    identifier = value.get(_REF_KEY) or value.get("id")
    if not isinstance(identifier, str) or not identifier.strip() or (_REF_KEY in value and "id" in value):
        raise ValidationError("A catalog reference needs one ID or proposal ref.", field="proposals")
    if not isinstance(value.get("name"), str) or not value["name"].strip():
        raise ValidationError("A catalog reference needs a display name.", field="proposals")
    return f"{kind}:{identifier}"


def _validate_schedule_value(value: Any, world: World, members: dict[str, list[dict[str, Any]]]) -> None:
    if not isinstance(value, list) or not value:
        raise ValidationError("A schedule needs at least one routine slot.", field="proposals")
    calendar = timeline_service.resolve_calendar(world)
    phases = {phase["name"] for phase in calendar["phases"]}
    seen = set()
    locations_by_id = {row["id"]: row for row in members["location"]}
    for row in value:
        allowed = {"phase", "location_name", "location_id", "location_ref", "activity", "probability"}
        if not isinstance(row, dict) or set(row) - allowed:
            raise ValidationError("A schedule slot has an invalid shape.", field="proposals")
        if not isinstance(row.get("phase"), str) or row["phase"] not in phases or row["phase"] in seen:
            raise ValidationError("A schedule slot needs a distinct world-calendar phase.", field="proposals")
        seen.add(row["phase"])
        if row.get("location_ref") is not None:
            _reference_identity(row["location_ref"], "location")
        elif row.get("location_id") is not None:
            ref = _reference_identity(row["location_id"], "location")
            if ref.startswith("location:") and ref[9:] not in locations_by_id:
                raise ValidationError("A schedule slot place is outside this world.", field="proposals")
        elif not isinstance(row.get("location_name"), str) or not row["location_name"].strip():
            raise ValidationError("A schedule slot needs a named place.", field="proposals")
        elif len(_matches_by_name(members["location"], row["location_name"], location=True)) != 1:
            raise ValidationError("A schedule slot place must resolve uniquely in this world.", field="proposals")
        if row.get("activity") is not None and not isinstance(row["activity"], str):
            raise ValidationError("A schedule activity must be text.", field="proposals")
        probability = row.get("probability", 1.0)
        if type(probability) not in (int, float) or not 0 <= probability <= 1:
            raise ValidationError("A schedule probability must be between 0 and 1.", field="proposals")


def _validate_opening_seed(value: Any, world: World) -> None:
    allowed = {"world_clock", "opening_context", "scene_character_ids", "objects", "npc_plans", "inventory"}
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValidationError("An opening seed contains unsupported fields.", field="proposals")
    if value.get("inventory", []) not in ([], None):
        raise ValidationError("An enrichment seed cannot grant persona inventory.", field="proposals")
    if not isinstance(value.get("scene_character_ids", []), list) or any(
        not isinstance(item, str) or not item.strip() for item in value.get("scene_character_ids", [])
    ):
        raise ValidationError("An opening seed cast must be a list of IDs.", field="proposals")
    clock = value.get("world_clock")
    if not isinstance(clock, dict) or set(clock) - {"day", "tick", "time_of_day", "location"}:
        raise ValidationError("An opening seed needs a local clock.", field="proposals")
    calendar = timeline_service.resolve_calendar(world)
    if (
        type(clock.get("day")) is not int
        or clock["day"] < 1
        or type(clock.get("tick")) is not int
        or not 0 <= clock["tick"] < calendar["ticks_per_day"]
        or not isinstance(clock.get("time_of_day"), str)
        or clock["time_of_day"] not in {phase["name"] for phase in calendar["phases"]}
        or not isinstance(clock.get("location"), str)
        or not clock["location"].strip()
    ):
        raise ValidationError("An opening seed clock must match its world's calendar and place.", field="proposals")
    objects = value.get("objects", [])
    if not isinstance(objects, list):
        raise ValidationError("Opening objects must be a list.", field="proposals")
    object_ids = set()
    for row in objects:
        allowed_object = {"id", "name", "holder", "portable", "condition", "character_id"}
        if not isinstance(row, dict) or set(row) - allowed_object:
            raise ValidationError("An opening object has unsupported fields.", field="proposals")
        try:
            item = SceneObject.model_validate(row)
        except PydanticValidationError as exc:
            raise ValidationError("An opening object is invalid.", field="proposals") from exc
        if item.holder == "persona" or item.holder.startswith("persona:"):
            raise ValidationError("An enrichment seed cannot grant persona inventory.", field="proposals")
        if item.id in object_ids:
            raise ValidationError("Opening object IDs must be unique.", field="proposals")
        object_ids.add(item.id)
    plans = value.get("npc_plans", [])
    if not isinstance(plans, list):
        raise ValidationError("NPC plans must be a list.", field="proposals")
    plan_ids = set()
    for row in plans:
        allowed_plan = {
            "id",
            "actor_id",
            "goal",
            "location_id",
            "due_in_ticks",
            "action",
            "object_id",
            "target_id",
            "status",
        }
        if not isinstance(row, dict) or set(row) - allowed_plan:
            raise ValidationError("An NPC plan has unsupported fields.", field="proposals")
        if (
            not isinstance(row.get("id"), str)
            or not row["id"].strip()
            or row["id"] in plan_ids
            or not isinstance(row.get("actor_id"), str)
            or not row["actor_id"].strip()
            or not isinstance(row.get("location_id"), str)
            or not row["location_id"].strip()
            or not isinstance(row.get("goal"), str)
            or not row["goal"].strip()
            or type(row.get("due_in_ticks")) is not int
            or row["due_in_ticks"] < 1
            or "due_day" in row
            or "due_tick" in row
        ):
            raise ValidationError(
                "An NPC plan needs a positive relative deadline and named references.", field="proposals"
            )
        plan_ids.add(row["id"])
    context = value.get("opening_context")
    if context is not None and not isinstance(context, (str, dict)):
        raise ValidationError("Opening context must be text or a structured source block.", field="proposals")


def _validate_proposal_value(
    row: dict[str, Any], *, world: World, members_data: dict[str, list[dict[str, Any]]]
) -> None:
    op, kind, value = row["op"], row["kind"], row.get("value")
    if op == "fill":
        field = row.get("field")
        if kind not in _FILL_FIELDS or field not in _FILL_FIELDS[kind] or not row.get("id"):
            raise ValidationError("This fill field is not supported.", field="proposals")
        if value is None or (isinstance(value, (str, list, dict)) and _blank(value)):
            raise ValidationError("A fill needs a nonblank value.", field="proposals")
        if field in {"description", "atmosphere", "default_location", "opening_message", "start_phase"}:
            if not isinstance(value, str) or not value.strip():
                raise ValidationError("This fill needs nonblank text.", field="proposals")
        if field == "schedule":
            _validate_schedule_value(value, world, members_data)
        if field in {"character_ids", "lorebook_ids"}:
            if not isinstance(value, list) or not value:
                raise ValidationError("This fill needs at least one catalog reference.", field="proposals")
            expected = "character" if field == "character_ids" else "lorebook"
            seen = set()
            for item in value:
                identity = _reference_identity(item, expected)
                if identity in seen:
                    raise ValidationError("Duplicate catalog reference.", field="proposals")
                seen.add(identity)
        if field in {"location_id", "suggested_persona_id"}:
            expected = "location" if field == "location_id" else "persona"
            _reference_identity(value, expected)
        if field == "start_day" and (type(value) is not int or value < 1):
            raise ValidationError("An opening day must be positive.", field="proposals")
        if field == "default_location":
            if not _matches_by_name(members_data["location"], value, location=True):
                raise ValidationError("A character base place must belong to this world.", field="proposals")
        if field == "start_tick":
            cal = timeline_service.resolve_calendar(world)
            if type(value) is not int or not 0 <= value < cal["ticks_per_day"]:
                raise ValidationError("An opening tick must be inside the world's day.", field="proposals")
        if field == "start_phase":
            cal = timeline_service.resolve_calendar(world)
            if value not in {phase["name"] for phase in cal["phases"]}:
                raise ValidationError("Choose a phase in the world's calendar.", field="proposals")
        if field == "initial_state_snapshot":
            _validate_opening_seed(value, world)
        return
    if kind not in _CREATE_KINDS or not isinstance(value, dict):
        raise ValidationError("A create proposal has an invalid shape.", field="proposals")
    if set(value) - _CREATE_FIELDS[kind]:
        raise ValidationError(f"Unsupported fields for a new {kind}.", field="proposals")
    if kind != "edge" and (not isinstance(value.get("name"), str) or not value["name"].strip()):
        raise ValidationError(f"A new {kind} needs a name.", field="proposals")
    if kind == "location":
        for field in ("description", "atmosphere", "image_prompt"):
            if field in value and value[field] is not None and not isinstance(value[field], str):
                raise ValidationError(f"Location {field} must be text.", field="proposals")
        if len(value["name"]) > 100:
            raise ValidationError("Location names are limited to 100 characters.", field="proposals")
        for coord in ("map_x", "map_y"):
            if coord in value and (type(value[coord]) not in (int, float) or not 0 <= value[coord] <= 1):
                raise ValidationError("Location coordinates must be between 0 and 1.", field="proposals")
        if "tags" in value and not _string_list(value["tags"]):
            raise ValidationError("Location tags must be text values.", field="proposals")
    elif kind == "character":
        if value.get("presence_kind") not in Character.PRESENCE_KINDS:
            raise ValidationError("A new character needs a supported presence kind.", field="proposals")
        if (
            value.get("cast_tier") not in Character.CAST_TIERS
            or value.get("binding_scope") not in Character.BINDING_SCOPES
        ):
            raise ValidationError("A new character needs a supported cast binding.", field="proposals")
        if type(value.get("agentive")) is not bool:
            raise ValidationError("Agentive status must be explicit.", field="proposals")
        if value.get("binding_scope") == "location" and not value.get("default_location_ref"):
            raise ValidationError("A location-bound character needs a base place.", field="proposals")
        if value.get("default_location_ref"):
            _reference_identity(value["default_location_ref"], "location")
        for field in ("description", "personality", "first_mes", "summary", "role_function"):
            if field in value and value[field] is not None and not isinstance(value[field], str):
                raise ValidationError(f"Character {field} must be text.", field="proposals")
        if value.get("cast_tier") == "role" and not str(value.get("role_function") or "").strip():
            raise ValidationError("A role character needs a job.", field="proposals")
        for field in ("tags", "visual_tags"):
            if field in value and not _string_list(value[field]):
                raise ValidationError(f"{field} must contain text values.", field="proposals")
        if "schedule" in value:
            _validate_schedule_value(value["schedule"], world, members_data)
    elif kind == "persona":
        if not isinstance(value.get("name"), str) or not isinstance(value.get("description", ""), str):
            raise ValidationError("A persona needs text fields.", field="proposals")
    elif kind == "lorebook":
        if not isinstance(value.get("entries"), list) or not value["entries"]:
            raise ValidationError("A generated lorebook needs keyed entries.", field="proposals")
        if value.get("description") is not None and not isinstance(value["description"], str):
            raise ValidationError("A generated lorebook description must be text.", field="proposals")
        for entry in value["entries"]:
            allowed = {
                "content",
                "keys",
                "category",
                "tags",
                "secondary_keys",
                "case_sensitive",
                "selective_logic",
                "probability",
                "enabled",
                "constant",
                "always_on",
                "origin",
                "selected",
            }
            if (
                not isinstance(entry, dict)
                or set(entry) - allowed
                or not str(entry.get("content") or "").strip()
                or not _string_list(entry.get("keys"))
            ):
                raise ValidationError("A generated lore entry needs content and trigger keys.", field="proposals")
            if any(key in entry for key in ("constant", "always_on")) and entry.get("origin") != "generated":
                raise ValidationError("Generated lore cannot rewrite activation flags.", field="proposals")
    elif kind == "edge":
        if set(value) - _CREATE_FIELDS["edge"]:
            raise ValidationError("An edge proposal contains unsupported fields.", field="proposals")
        if value.get("source_entity_type") not in {"character", "location"} or value.get("target_entity_type") not in {
            "character",
            "location",
        }:
            raise ValidationError("An edge endpoint must be a local character or place.", field="proposals")
        _reference_identity(value.get("source"), value["source_entity_type"])
        _reference_identity(value.get("target"), value["target_entity_type"])
        relation = value.get("relation_type")
        source_type, target_type = value.get("source_entity_type"), value.get("target_entity_type")
        if relation == "connects_to":
            metadata = value.get("edge_metadata")
            if (
                source_type != "location"
                or target_type != "location"
                or not isinstance(metadata, dict)
                or set(metadata) - {"travel_ticks", "terrain", "bidirectional", "route_desc"}
            ):
                raise ValidationError("Travel edges need two locations and route metadata.", field="proposals")
            if (
                type(metadata.get("travel_ticks")) is not int
                or metadata["travel_ticks"] < 1
                or type(metadata.get("bidirectional")) is not bool
            ):
                raise ValidationError("Travel edges need a positive cost and direction.", field="proposals")
        elif (
            source_type != "character"
            or target_type != "character"
            or not isinstance(relation, str)
            or not relation.strip()
        ):
            raise ValidationError("Relationship edges need two characters and a relation type.", field="proposals")
    elif kind == "scenario":
        required = (
            "name",
            "prompt_template",
            "opening_message",
            "character_ids",
            "location_id",
            "start_day",
            "start_tick",
            "start_phase",
            "lorebook_ids",
            "suggested_persona_id",
            "initial_state_snapshot",
        )
        if any(field not in value for field in required):
            raise ValidationError("An opening proposal is missing a playable field.", field="proposals")
        if not isinstance(value["opening_message"], str) or not value["opening_message"].strip():
            raise ValidationError("A new opening needs reviewed text.", field="proposals")
        if type(value["start_day"]) is not int or value["start_day"] < 1 or type(value["start_tick"]) is not int:
            raise ValidationError("An opening needs a valid day and exact tick.", field="proposals")
        cal = timeline_service.resolve_calendar(world)
        if value["start_tick"] < 0 or value["start_tick"] >= cal["ticks_per_day"]:
            raise ValidationError("An opening tick must be inside the world's day.", field="proposals")
        if not isinstance(value.get("start_phase"), str) or value["start_phase"] != timeline_service.phase_at_tick(
            cal, value["start_tick"]
        ):
            raise ValidationError("An opening phase must match its exact tick.", field="proposals")
        if not isinstance(value["prompt_template"], str):
            raise ValidationError("An opening prompt template must be text.", field="proposals")
        _reference_identity(value["location_id"], "location")
        _reference_identity(value["suggested_persona_id"], "persona")
        for item in value["character_ids"]:
            _reference_identity(item, "character")
        for item in value["lorebook_ids"]:
            _reference_identity(item, "lorebook")
        _validate_opening_seed(value["initial_state_snapshot"], world)


def _string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)


def _check_selected_duplicates(
    proposals: list[dict[str, Any]], members: dict[str, list[dict[str, Any]]], world_id: str, revision: int
) -> None:
    names: dict[tuple[str, str], str] = {}
    edge_set = {
        (
            row.get("source_entity_type"),
            row.get("source_entity_id"),
            row.get("target_entity_type"),
            row.get("target_entity_id"),
            row.get("relation_type"),
        )
        for row in members["edge"]
    }
    for proposal in proposals:
        value = proposal["value"]
        if proposal["op"] == "fill":
            continue
        kind = proposal["kind"]
        if kind in {"character", "persona", "lorebook"}:
            key = _key(value.get("name"))
        elif kind == "location":
            key = _location_key(value.get("name"))
        elif kind == "scenario":
            key = f"{value.get('character_id') or ''}:{value.get('variant_index', 0)}"
        else:
            key = ""
        if key:
            marker = (kind, key)
            if marker in names:
                _conflict(
                    "Two selected additions resolve to the same catalog row.", world_id=world_id, revision=revision
                )
            names[marker] = proposal["ref"]
        if kind == "edge":
            source = value.get("source") or {}
            target = value.get("target") or {}
            source_id = source.get("id") or source.get(_REF_KEY)
            target_id = target.get("id") or target.get(_REF_KEY)
            signature = (
                value.get("source_entity_type"),
                source_id,
                value.get("target_entity_type"),
                target_id,
                value.get("relation_type"),
            )
            if signature in edge_set:
                _conflict(
                    "A proposed edge is already present in the world graph.", world_id=world_id, revision=revision
                )
            edge_set.add(signature)
        if kind == "lorebook":
            content = {_content_key(entry.get("content")) for entry in value.get("entries", [])}
            if len(content) != len(value.get("entries", [])):
                _conflict("A generated lorebook contains duplicate entries.", world_id=world_id, revision=revision)


def _current_value(row: Any, field: str) -> Any:
    return getattr(row, field)


def _fill_is_still_blank(row: Any, field: str) -> bool:
    if field not in _FILL_FIELDS.get(_row_kind(row) or "", set()):
        return False
    value = _current_value(row, field)
    return (
        value is None if field in {"start_day", "start_tick", "location_id", "suggested_persona_id"} else _blank(value)
    )


def _check_live_targets(
    proposals: list[dict[str, Any]],
    *,
    models: dict[str, list[Any]],
    world: World,
    revision: int,
) -> None:
    by_kind = {kind: {row.id: row for row in rows} for kind, rows in models.items()}
    locations = models["location"]
    books = models["lorebook"]
    scenarios = models["scenario"]
    edges = models["edge"]
    for proposal in proposals:
        value = proposal["value"]
        if proposal["op"] == "fill":
            target = by_kind.get(proposal["kind"], {}).get(proposal.get("id"))
            if (
                target is None
                or getattr(target, "world_id", None) != world.id
                or not _fill_is_still_blank(target, proposal["field"])
            ):
                raise WorldConflict(
                    "A fill target changed after preview. Review a fresh proposal set.",
                    field="world_revision",
                    details={"world_id": world.id, "world_revision": revision, "action": "preview"},
                )
            continue
        kind = proposal["kind"]
        if kind in {"character", "persona"}:
            matches = _matches_by_name(models[kind], value["name"])
        elif kind == "location":
            matches = _matches_by_name(locations, value["name"], location=True)
        elif kind == "lorebook":
            matches = _matches_by_name(books, value["name"])
            canon_content = {
                _content_key(entry.content) for entry in models.get("lorebook_entry", []) if _content_key(entry.content)
            }
            if any(_content_key(entry.get("content")) in canon_content for entry in value.get("entries", [])):
                matches = [value]
        elif kind == "scenario":
            opening = str(value.get("opening_message") or "").strip()
            source_id = value.get("character_id")
            matches = [
                row
                for row in scenarios
                if row.scenario_kind == "opening"
                and (
                    (source_id and row.character_id == source_id and row.variant_index == value.get("variant_index"))
                    or str(row.opening_message or row.prompt_template or "").strip() == opening
                )
            ]
        elif kind == "edge":
            source = _resolve_row_ref(value.get("source"), value.get("source_entity_type"), models, {})
            target = _resolve_row_ref(value.get("target"), value.get("target_entity_type"), models, {})
            matches = [
                edge
                for edge in edges
                if source is not None
                and target is not None
                and edge.source_entity_type == value.get("source_entity_type")
                and edge.source_entity_id == source.id
                and edge.target_entity_type == value.get("target_entity_type")
                and edge.target_entity_id == target.id
                and edge.relation_type == value.get("relation_type")
            ]
        else:
            matches = []
        if matches:
            raise WorldConflict(
                "An addition now matches an existing catalog row. Review a fresh proposal set.",
                field="world_revision",
                details={"world_id": world.id, "world_revision": revision, "action": "preview"},
            )


def _resolve_value_ref(
    value: Any,
    expected_kind: str,
    *,
    models: dict[str, list[Any]],
    created_by_ref: dict[str, Any],
) -> Any:
    if isinstance(value, str):
        row = next((item for item in models.get(expected_kind, []) if item.id == value), None)
        return row
    return _resolve_row_ref(value, expected_kind, models, created_by_ref)


def _resolve_seed_references(
    raw_seed: dict[str, Any],
    *,
    models: dict[str, list[Any]],
    created_by_ref: dict[str, Any],
) -> dict[str, Any]:
    seed = _copy(raw_seed)
    for item in seed.get("objects") or []:
        if not isinstance(item, dict):
            continue
        holder_kind, separator, holder_value = str(item.get("holder") or "").partition(":")
        if not separator:
            raise ValidationError("An opening object needs a holder.", field="proposals")
        expected = "location" if holder_kind == "location" else "character" if holder_kind == "character" else None
        if expected is None:
            raise ValidationError("An enrichment object cannot be held by the persona.", field="proposals")
        matches = _matches_by_name(
            [
                *_plain_model_rows(models.get(expected, [])),
                *_plain_model_rows([row for row in created_by_ref.values() if _row_kind(row) == expected]),
            ],
            holder_value,
            location=expected == "location",
        )
        if len(matches) != 1:
            raise ValidationError("An opening object holder is ambiguous.", field="proposals")
        item["holder"] = f"{holder_kind}:{matches[0]['id']}"
        if item.get("character_id"):
            card_matches = _matches_by_name(
                [
                    *_plain_model_rows(models["character"]),
                    *_plain_model_rows([row for row in created_by_ref.values() if isinstance(row, Character)]),
                ],
                item["character_id"],
            )
            if len(card_matches) != 1 or card_matches[0].get("presence_kind") != "object":
                raise ValidationError("An opening object card is outside this world.", field="proposals")
            item["character_id"] = card_matches[0]["id"]
    for plan in seed.get("npc_plans") or []:
        if not isinstance(plan, dict):
            continue
        for field, kind in (("actor_id", "character"), ("target_id", "character"), ("location_id", "location")):
            if not plan.get(field):
                continue
            rows = [
                *_plain_model_rows(models.get(kind, [])),
                *_plain_model_rows([row for row in created_by_ref.values() if _row_kind(row) == kind]),
            ]
            matches = _matches_by_name(rows, plan[field], location=kind == "location")
            if len(matches) != 1:
                raise ValidationError("An NPC plan reference is ambiguous or outside this world.", field="proposals")
            plan[field] = matches[0]["id"]
    return seed


def _plain_model_rows(rows: list[Any]) -> list[dict[str, Any]]:
    return [_row_data(row) for row in rows]


def _fill_value(
    proposal: dict[str, Any],
    *,
    models: dict[str, list[Any]],
    created_by_ref: dict[str, Any],
    world: World,
    target: Any,
) -> Any:
    field = proposal["field"]
    value = proposal["value"]
    kind = proposal["kind"]
    if kind == "scenario" and field == "initial_state_snapshot":
        resolved = _copy(value)
        resolved["scene_character_ids"] = list(target.character_ids or [])

        calendar = timeline_service.resolve_calendar(world)
        scenario_shell = {
            "location_id": target.location_id,
            "suggested_persona_id": target.suggested_persona_id,
            "character_ids": target.character_ids or [],
            "start_day": target.start_day if target.start_day is not None else 1,
            "start_tick": target.start_tick if target.start_tick is not None else 0,
            "start_phase": (
                timeline_service.phase_at_tick(calendar, target.start_tick)
                if type(target.start_tick) is int and 0 <= target.start_tick < calendar["ticks_per_day"]
                else target.start_phase or calendar["phases"][0]["name"]
            ),
            "opening_message": target.opening_message or "",
            "initial_state_snapshot": resolved,
        }
        resolved_seed = _build_review_seed_for_row(
            scenario_shell, world=world, members=models, created_by_ref=created_by_ref
        )
        return resolved_seed
    if kind == "scenario":
        if field == "location_id":
            return _resolved_id(_resolve_value_ref(value, "location", models=models, created_by_ref=created_by_ref))
        if field == "suggested_persona_id":
            return _resolved_id(_resolve_value_ref(value, "persona", models=models, created_by_ref=created_by_ref))
        if field == "character_ids":
            rows = [
                _resolve_value_ref(item, "character", models=models, created_by_ref=created_by_ref) for item in value
            ]
            if any(row is None for row in rows):
                raise WorldConflict(
                    "An opening cast reference is no longer available.",
                    field="world_revision",
                    details={"action": "preview"},
                )
            return list(dict.fromkeys(row.id for row in rows))
        if field == "lorebook_ids":
            rows = [
                _resolve_value_ref(item, "lorebook", models=models, created_by_ref=created_by_ref) for item in value
            ]
            if any(row is None for row in rows):
                raise WorldConflict(
                    "An opening book reference is no longer available.",
                    field="world_revision",
                    details={"action": "preview"},
                )
            return list(dict.fromkeys(row.id for row in rows))
    if kind == "character" and field == "schedule":
        return _resolve_schedule_value(value, models=models, created_by_ref=created_by_ref)
    return _copy(value)


def _resolved_id(value: Any) -> str:
    if value is None or not getattr(value, "id", None):
        raise WorldConflict(
            "A proposal reference is no longer available.", field="world_revision", details={"action": "preview"}
        )
    return value.id


def _resolve_schedule_value(
    value: list[dict[str, Any]], *, models: dict[str, list[Any]], created_by_ref: dict[str, Any]
) -> list[dict[str, Any]]:
    out = []
    for item in value:
        row = dict(item)
        ref = row.pop("location_ref", None)
        if ref is not None:
            loc = _resolve_value_ref(ref, "location", models=models, created_by_ref=created_by_ref)
            if loc is None:
                raise WorldConflict(
                    "A routine place reference is no longer available.",
                    field="world_revision",
                    details={"action": "preview"},
                )
            row["location_id"] = loc.id
            row["location_name"] = loc.name
        out.append(row)
    return out


def _collect_revision_seed(seed: dict[str, Any], created_seed: dict[str, list[dict[str, Any]]]) -> None:
    object_ids = {item.get("id") for item in created_seed["objects"]}
    for raw in seed.get("objects") or []:
        try:
            item = SceneObject.model_validate(raw)
        except Exception:
            continue
        if item.holder.startswith("location:") and item.id not in object_ids:
            created_seed["objects"].append(item.model_dump(exclude_none=True))
            object_ids.add(item.id)
    for raw in seed.get("npc_plans") or []:
        if not isinstance(raw, dict) or "due_in_ticks" not in raw or "due_day" in raw or "due_tick" in raw:
            continue
        action = raw.get("action")
        if action not in {"visit", "meet", "attempt", "repair"}:
            continue
        if action == "repair" and raw.get("object_id") not in object_ids:
            continue
        if not any(item.get("id") == raw.get("id") for item in created_seed["npc_plans"]):
            created_seed["npc_plans"].append(_copy(raw))


def _ordered(accepted: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rank = {"location": 0, "character": 1, "persona": 1, "lorebook": 1, "edge": 2, "scenario": 3}
    fill_rank = {
        "location_id": 0,
        "suggested_persona_id": 1,
        "character_ids": 2,
        "start_day": 3,
        "start_tick": 4,
        "start_phase": 5,
        "lorebook_ids": 6,
        "opening_message": 7,
        "initial_state_snapshot": 8,
    }
    return sorted(
        accepted,
        key=lambda row: (
            0 if row["op"] == "create" else 1,
            rank.get(row["kind"], 4),
            fill_rank.get(row.get("field"), -1),
            row["ref"],
        ),
    )


def _fill_target(proposal: dict[str, Any], models: dict[str, list[Any]]) -> Any:
    return next((row for row in models.get(proposal["kind"], []) if row.id == proposal.get("id")), None)


def _apply_create(
    proposal: dict[str, Any],
    *,
    session: Session,
    world: World,
    models: dict[str, list[Any]],
    created_by_ref: dict[str, Any],
    created: dict[str, list[str]],
    created_seed: dict[str, list[dict[str, Any]]],
    review_id: str,
) -> Any:
    kind, value = proposal["kind"], proposal["value"]
    if kind == "location":
        row = Location(
            name=value["name"],
            description=value.get("description") or None,
            atmosphere=value.get("atmosphere") or None,
            tags=_copy(value.get("tags") or []),
            image_prompt=value.get("image_prompt") or None,
            map_x=value.get("map_x"),
            map_y=value.get("map_y"),
            world_id=world.id,
        )
        session.add(row)
        session.flush()
        models["location"].append(row)
        created["location"].append(row.id)
        created_by_ref[proposal["ref"]] = row
        return row
    if kind == "character":
        default_location = value.get("default_location")
        if value.get("default_location_ref"):
            default_location = _resolved_id(
                _resolve_value_ref(
                    value["default_location_ref"], "location", models=models, created_by_ref=created_by_ref
                )
            )
            default_location = next(row.name for row in models["location"] if row.id == default_location)
        schedule = _resolve_schedule_value(value.get("schedule") or [], models=models, created_by_ref=created_by_ref)
        metadata = {"agentive": True} if value.get("agentive") else {}
        row = Character(
            name=value["name"],
            description=value.get("description"),
            personality=value.get("personality"),
            first_mes=value.get("first_mes"),
            summary=value.get("summary"),
            default_location=default_location,
            schedule=_copy(schedule),
            presence_kind=value["presence_kind"],
            cast_tier=value["cast_tier"],
            binding_scope=value["binding_scope"],
            role_function=value.get("role_function"),
            tags=_copy(value.get("tags") or []),
            visual_tags=_copy(value.get("visual_tags") or []),
            card_metadata=metadata or None,
            world_id=world.id,
            lorebook_ids=[],
        )
        session.add(row)
        session.flush()
        models["character"].append(row)
        created["character"].append(row.id)
        created_by_ref[proposal["ref"]] = row
        return row
    if kind == "persona":
        row = Persona(name=value["name"], description=value.get("description") or "", world_id=world.id)
        session.add(row)
        session.flush()
        models["persona"].append(row)
        created["persona"].append(row.id)
        created_by_ref[proposal["ref"]] = row
        return row
    if kind == "lorebook":
        book, entries = stage_book(
            session,
            world,
            {"name": value["name"], "description": value.get("description"), "entries": _copy(value["entries"])},
        )
        models["lorebook"].append(book)
        models.setdefault("lorebook_entry", []).extend(entries)
        created["lorebook"].append(book.id)
        created["lorebook_entry"].extend(row.id for row in entries)
        created_by_ref[proposal["ref"]] = book
        return book
    if kind == "edge":
        source = _resolve_value_ref(
            value["source"], value["source_entity_type"], models=models, created_by_ref=created_by_ref
        )
        target = _resolve_value_ref(
            value["target"], value["target_entity_type"], models=models, created_by_ref=created_by_ref
        )
        if source is None or target is None:
            raise WorldConflict(
                "An edge endpoint is no longer available.", field="world_revision", details={"action": "preview"}
            )
        relation_type = value["relation_type"]
        is_bidirectional = (
            bool((value.get("edge_metadata") or {}).get("bidirectional", True))
            if relation_type == "connects_to"
            else True
        )
        if any(
            edge.relation_type == relation_type
            and (
                (
                    edge.source_entity_type == value["source_entity_type"]
                    and edge.source_entity_id == source.id
                    and edge.target_entity_type == value["target_entity_type"]
                    and edge.target_entity_id == target.id
                )
                or (
                    is_bidirectional
                    and edge.source_entity_type == value["target_entity_type"]
                    and edge.source_entity_id == target.id
                    and edge.target_entity_type == value["source_entity_type"]
                    and edge.target_entity_id == source.id
                )
            )
            for edge in models["edge"]
        ):
            raise WorldConflict(
                "An edge with these endpoints already exists.",
                field="world_revision",
                details={"world_id": world.id, "action": "preview"},
            )
        row = WorldEdge(
            source_entity_type=value["source_entity_type"],
            source_entity_id=source.id,
            target_entity_type=value["target_entity_type"],
            target_entity_id=target.id,
            relation_type=value["relation_type"],
            label=str(value.get("label") or "")[:100] or None,
            edge_metadata=_copy(value.get("edge_metadata") or {}),
        )
        session.add(row)
        session.flush()
        models["edge"].append(row)
        created["edge"].append(row.id)
        created_by_ref[proposal["ref"]] = row
        return row
    if kind == "scenario":
        location = _resolve_row_ref(value["location_id"], "location", models, created_by_ref)
        persona = _resolve_row_ref(value["suggested_persona_id"], "persona", models, created_by_ref)
        cast = [_resolve_row_ref(item, "character", models, created_by_ref) for item in value["character_ids"]]
        books = [_resolve_row_ref(item, "lorebook", models, created_by_ref) for item in value["lorebook_ids"]]
        if location is None or persona is None or any(row is None for row in cast) or any(row is None for row in books):
            raise WorldConflict(
                "An opening dependency is no longer available.", field="world_revision", details={"action": "preview"}
            )
        if any(not _can_act(_row_data(row)) for row in cast):
            raise ValidationError(
                "Opening cast may include only present people or agentive entities.", field="proposals"
            )
        actual_value = {
            **value,
            "location_id": location.id,
            "suggested_persona_id": persona.id,
            "character_ids": [row.id for row in cast],
            "lorebook_ids": [row.id for row in books],
        }
        actual_value["initial_state_snapshot"] = _build_review_seed_for_row(
            actual_value,
            world=world,
            members=models,
            created_by_ref=created_by_ref,
        )
        row = Scenario(
            name=actual_value["name"],
            description=actual_value.get("description"),
            prompt_template=actual_value["prompt_template"],
            world_id=world.id,
            group_id=actual_value.get("group_id"),
            variant_index=actual_value.get("variant_index", 0),
            character_id=actual_value.get("character_id"),
            is_primary=actual_value.get("is_primary", False),
            scenario_kind="opening",
            character_ids=_copy(actual_value["character_ids"]),
            location_id=actual_value["location_id"],
            start_day=actual_value["start_day"],
            start_tick=actual_value["start_tick"],
            start_phase=actual_value["start_phase"],
            lorebook_ids=_copy(actual_value["lorebook_ids"]),
            suggested_persona_id=actual_value["suggested_persona_id"],
            opening_message=actual_value["opening_message"],
            initial_state_snapshot=_copy(actual_value["initial_state_snapshot"]),
        )
        if row.character_id and not any(item.id == row.character_id for item in models["character"]):
            raise WorldConflict(
                "An opening source character is outside this world.",
                field="world_revision",
                details={"action": "preview"},
            )
        session.add(row)
        session.flush()
        _collect_revision_seed(row.initial_state_snapshot or {}, created_seed)
        models["scenario"].append(row)
        created["scenario"].append(row.id)
        created_by_ref[proposal["ref"]] = row
        return row
    raise ValidationError("Unsupported create operation.", field="proposals")


def _apply_fill(
    proposal: dict[str, Any],
    *,
    models: dict[str, list[Any]],
    created_by_ref: dict[str, Any],
    world: World,
    created_seed: dict[str, list[dict[str, Any]]],
    filled: list[dict[str, Any]],
) -> None:
    target = _fill_target(proposal, models)
    if target is None or not _fill_is_still_blank(target, proposal["field"]):
        raise WorldConflict(
            "A fill target changed after preview.",
            field="world_revision",
            details={"world_id": world.id, "action": "preview"},
        )
    field = proposal["field"]
    before = _copy(getattr(target, field))
    value = _fill_value(
        proposal,
        models=models,
        created_by_ref=created_by_ref,
        world=world,
        target=target,
    )
    setattr(target, field, _copy(value))
    if proposal["kind"] == "scenario" and field == "initial_state_snapshot":
        _collect_revision_seed(target.initial_state_snapshot or {}, created_seed)
    if hasattr(target, "updated_at"):
        target.updated_at = datetime.now(timezone.utc)
    filled.append({"kind": proposal["kind"], "id": target.id, "field": field, "before": before})


def _response_from_enrichment(row: WorldEnrichment) -> dict[str, Any]:
    changes = row.changes or {}
    return {
        "world_id": row.world_id,
        "world_revision": row.version,
        "review_id": row.id,
        "created": _copy(changes.get("created") or {}),
        "filled": _copy(changes.get("filled") or []),
    }


def _return_idempotent(
    row: WorldEnrichment,
    req: ApplyRequest,
    *,
    world_id: str,
    selection: tuple[list[str], str] | None = None,
) -> dict[str, Any]:
    if row.world_id != world_id:
        raise WorldConflict("This review id was already used for another world.", field="world_revision")
    changes = row.changes or {}
    if req.base_revision != row.version - 1:
        raise WorldConflict("This review id was already applied at a different base revision.", field="world_revision")
    if selection is not None:
        refs, digest = selection
        if refs != sorted(changes.get("selected_refs") or []) or digest != changes.get("selected_digest"):
            raise WorldConflict("This review id was already used with a different selection.", field="world_revision")
    return _response_from_enrichment(row)


async def preview_world(session: Session, world_id: str, req: PreviewRequest) -> dict[str, Any]:
    """Build a read-only, reviewable diff; default path makes no provider call."""
    if not isinstance(req, PreviewRequest):
        req = PreviewRequest.model_validate(req)
    try:
        world_row = session.get(World, world_id)
        if world_row is None:
            raise NotFoundError("World", world_id)
        if world_row.is_shared_bucket:
            raise ValidationError("The shared bucket cannot be enriched.", field="world_id")
        world = _row_data(world_row)
        members, _objects = _load_catalog(session, world_id)
        source = _choose_source(session, world_id, members, req.character_id)
        if not any(
            [
                str(world.get("description") or "").strip(),
                members["character"],
                members["location"],
                members["persona"],
                members["lorebook"],
                members["scenario"],
                members["edge"],
                members["lorebook_entry"],
            ]
        ):
            raise ValidationError("Add source material before enriching this world.", field="source")
        revision = latest_revision(session, world_id)
        fingerprint = _catalog_fingerprint(world, members)
        blueprint, bindings = _base_blueprint(world, members, source)
        session.rollback()

        warnings: list[str] = []
        if req.use_ai:
            try:
                from services.world_architect.architect_engine import apply_three_wave_enrichment

                if blueprint.get("characters"):
                    blueprint = await apply_three_wave_enrichment(session, copy.deepcopy(blueprint))
                else:
                    # The architect expects a focal draft row. `_base_blueprint`
                    # supplies a temporary setting row from the existing world,
                    # never a persistent character.
                    blueprint = await apply_three_wave_enrichment(session, copy.deepcopy(blueprint))
                _add_warnings_from_ai(blueprint, warnings)
            except Exception as exc:
                warnings.append(
                    f"AI enrichment was unavailable; deterministic proposals were retained ({str(exc)[:160]})."
                )
        review_id = str(uuid.uuid4())
        proposals = _create_proposals(
            world=world,
            members=members,
            source=source,
            blueprint=blueprint,
            bindings=bindings,
            review_id=review_id,
            base_revision=revision,
            fingerprint=fingerprint,
            warnings=warnings,
        )
        if not proposals:
            warnings.append("No gaps found.")
        return {
            "world_id": world_id,
            "base_revision": revision,
            "review_id": review_id,
            "proposals": proposals,
            "warnings": warnings,
        }
    finally:
        # Read-only preview must not leave any ORM/provider utility side effects
        # pending in its request-scoped session.
        session.rollback()


def _fresh_rows_for_apply(
    session: Session, world_id: str
) -> tuple[World | None, dict[str, list[dict[str, Any]]], dict[str, list[Any]]]:
    world = session.exec(
        select(World).where(World.id == world_id).with_for_update().execution_options(populate_existing=True)
    ).first()
    if world is None:
        return None, {}, {}
    members, objects = _load_catalog(session, world_id)
    return world, members, objects


def _precheck_dependencies(
    proposals: list[dict[str, Any]], members: dict[str, list[Any]], world_id: str, revision: int
) -> None:
    ids = {kind: {row.id for row in rows} for kind, rows in members.items()}
    refs = {proposal["ref"]: proposal for proposal in proposals}
    for proposal in proposals:
        for dependency in proposal.get("requires", []):
            if dependency not in refs:
                _conflict("A selected proposal is missing a prerequisite.", world_id=world_id, revision=revision)
        for row_ref in _proposal_refs(proposal.get("value")):
            dependency = refs.get(row_ref)
            if dependency is None or dependency["op"] != "create":
                _conflict(
                    "A proposal reference does not name a selected addition.", world_id=world_id, revision=revision
                )
    for proposal in proposals:
        if proposal["op"] != "fill":
            continue
        if proposal["id"] not in ids.get(proposal["kind"], set()):
            _conflict("A fill target no longer belongs to this world.", world_id=world_id, revision=revision)


def _serializable_changes(
    created: dict[str, list[str]],
    filled: list[dict[str, Any]],
    seed: dict[str, list[dict[str, Any]]],
    selected_refs: list[str],
    selected_digest: str,
) -> dict[str, Any]:
    return {
        "created": {kind: ids for kind, ids in created.items() if ids},
        "filled": _copy(filled),
        "seed": {"objects": _copy(seed["objects"]), "npc_plans": _copy(seed["npc_plans"])},
        "selected_refs": selected_refs,
        "selected_digest": selected_digest,
    }


def apply_review(session: Session, world_id: str, req: ApplyRequest) -> dict[str, Any]:
    """Atomically apply a reviewed subset, or return its saved result on retry."""
    if not isinstance(req, ApplyRequest):
        req = ApplyRequest.model_validate(req)
    selection = _selection_digest(req.proposals)
    try:
        # Start this operation from a fresh transaction and hold the world row
        # lock until the revision and all member writes commit together.
        if session.in_transaction():
            session.rollback()
        world, member_data, model_rows = _fresh_rows_for_apply(session, world_id)
        if world is None:
            raise NotFoundError("World", world_id)
        if world.is_shared_bucket:
            raise ValidationError("The shared bucket cannot be enriched.", field="world_id")
        existing = session.exec(select(WorldEnrichment).where(WorldEnrichment.id == req.review_id)).first()
        if existing is not None:
            if existing.world_id != world_id:
                raise WorldConflict("This review id was already applied to another world.", field="world_revision")
            response = _return_idempotent(existing, req, world_id=world_id, selection=selection)
            session.rollback()
            return response
        current_revision = latest_revision(session, world_id)
        if current_revision != req.base_revision:
            _raise_stale(world_id, current_revision)
        fingerprint = _catalog_fingerprint(_row_data(world), member_data)
        accepted = _revalidate_proposals(
            req,
            world=world,
            members_data=member_data,
            fingerprint=fingerprint,
            current_revision=current_revision,
        )
        _precheck_dependencies(accepted, model_rows, world_id, current_revision)
        if not accepted:
            session.rollback()
            return {
                "world_id": world_id,
                "world_revision": current_revision,
                "review_id": req.review_id,
                "created": {},
                "filled": [],
            }
        _check_live_targets(accepted, models=model_rows, world=world, revision=current_revision)

        created: dict[str, list[str]] = defaultdict(list)
        filled: list[dict[str, Any]] = []
        created_by_ref: dict[str, Any] = {}
        created_seed: dict[str, list[dict[str, Any]]] = {"objects": [], "npc_plans": []}
        for proposal in _ordered(accepted):
            if proposal["op"] == "create":
                _apply_create(
                    proposal,
                    session=session,
                    world=world,
                    models=model_rows,
                    created_by_ref=created_by_ref,
                    created=created,
                    created_seed=created_seed,
                    review_id=req.review_id,
                )
            else:
                _apply_fill(
                    proposal,
                    models=model_rows,
                    created_by_ref=created_by_ref,
                    world=world,
                    created_seed=created_seed,
                    filled=filled,
                )
        changes = _serializable_changes(dict(created), filled, created_seed, selection[0], selection[1])
        enrichment = WorldEnrichment(
            id=req.review_id,
            world_id=world_id,
            version=req.base_revision + 1,
            changes=changes,
        )
        session.add(enrichment)
        session.flush()
        session.commit()
        return _response_from_enrichment(enrichment)
    except IntegrityError as exc:
        session.rollback()
        saved = session.exec(select(WorldEnrichment).where(WorldEnrichment.id == req.review_id)).first()
        if saved is not None:
            if saved.world_id == world_id:
                response = _return_idempotent(saved, req, world_id=world_id, selection=selection)
                session.rollback()
                return response
            raise WorldConflict("This review id was already applied to another world.", field="world_revision") from exc
        revision = latest_revision(session, world_id)
        _raise_stale(world_id, revision, "The catalog changed while this review was being applied.")
    except Exception:
        session.rollback()
        raise


def _apply_seed_for_fill(
    row: Scenario,
    value: dict[str, Any],
    *,
    world: World,
    models: dict[str, list[Any]],
    created_by_ref: dict[str, Any],
    created_seed: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    resolved = _resolve_seed_references(value, models=models, created_by_ref=created_by_ref)
    # Existing-opening seed proposals carry these direct values as descriptor
    # objects so they can be displayed without another query in the UI.
    location_id = value.get("world_clock", {}).get("location_id")
    location = _resolve_value_ref(location_id, "location", models=models, created_by_ref=created_by_ref)
    persona_value = value.get("suggested_persona_id")
    persona = _resolve_value_ref(persona_value, "persona", models=models, created_by_ref=created_by_ref)
    if location is None:
        location = next((item for item in models["location"] if item.id == row.location_id), None)
    if persona is None:
        persona = next((item for item in models["persona"] if item.id == row.suggested_persona_id), None)
    if location is None or persona is None:
        raise WorldConflict(
            "An opening seed dependency is no longer available.", field="world_revision", details={"action": "preview"}
        )
    cast_ids = value.get("scene_character_ids") or row.character_ids or []
    cast = [next((item for item in models["character"] if item.id == char_id), None) for char_id in cast_ids]
    if any(item is None for item in cast):
        raise WorldConflict(
            "An opening seed cast is no longer available.", field="world_revision", details={"action": "preview"}
        )
    refs: dict[str, str] = {}
    for kind in ("character", "location"):
        for item in models[kind]:
            refs[item.id] = item.id
            refs[item.name] = item.id
            refs[_key(item.name)] = item.id
    for item in created_by_ref.values():
        if isinstance(item, (Character, Location)):
            refs[item.id] = item.id
            refs[item.name] = item.id
            refs[_key(item.name)] = item.id
    seed = resolve_seed(
        {
            "initial_state_snapshot": resolved,
            "start_day": row.start_day or 1,
            "start_tick": row.start_tick if row.start_tick is not None else 0,
            "start_phase": row.start_phase or timeline_service.resolve_calendar(world)["phases"][0]["name"],
            "first_mes": row.opening_message or "",
        },
        refs,
        cast=[item.id for item in cast if item is not None],
        location=location,
        persona=persona,
        actors={item.id: item for item in models["character"]},
    )
    seed["inventory"] = []
    _collect_revision_seed(seed, created_seed)
    return seed
