"""Prepare branch-bound Statekeeper deltas without mutating live rows.

The Statekeeper is an extractor, not a second authority for the world.  Bound
outputs are checked against their captured timeline moment and replayed through
the same pure scene reducer as authored actions before any ORM write is made.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from core.entities import Chat, Message, Story, StoryBeat, Timeline, TimelineCommit
from core.exceptions import ValidationError, WorldConflict
from services.decision_schema import GATE_FIELD_MAP, ALWAYS_ALLOWED_UPDATER_FIELDS, allowed_updater_fields
from services.timeline_state import merge_state_deltas, normalize_consequence_threads, normalize_timeline_state


@dataclass
class PreparedStatekeeper:
    timeline: Timeline
    commit: TimelineCommit
    origin: dict[str, Any]
    branch_id: str | None
    snapshot: dict[str, Any]
    initial_snapshot: dict[str, Any]
    deltas: dict[str, Any]
    events: list[dict[str, Any]]
    catalog: dict[str, Any]
    cutaway: bool
    cutaway_character_ids: list[str]
    cutaway_location_id: str | None
    audience: list[str]
    extra_ticks: int
    dropped_keys: list[str]
    source_audience: list[str]
    source_message: Message | None = None
    source_beat: StoryBeat | None = None


def _eligible_actor(actor: Any) -> bool:
    """Interfaces, objects and place-cards are not people in an operation."""
    return (
        getattr(actor, "presence_kind", None) in (None, "person", "entity")
        and getattr(actor, "binding_scope", None) != "user"
    )


def _eligible_plan_actor(actor: Any) -> bool:
    # `presence_kind="entity"` is the explicit declaration that a non-person
    # card is still an actor (ship, AI, household spirit, and similar).
    return _eligible_actor(actor)


def _lookup(rows: dict[str, Any], value: Any):
    if not isinstance(value, str) or not value.strip():
        return None
    key = value.strip()
    if key in rows:
        return rows[key]
    matches = [row for row in rows.values() if str(getattr(row, "name", "")).strip().casefold() == key.casefold()]
    return matches[0] if len(matches) == 1 else None


def _actor_id(value: Any, catalog: dict[str, Any], *, allow_persona: bool = True) -> str | None:
    if allow_persona and value == "persona":
        return "persona"
    actor = _lookup(catalog.get("characters", {}), value)
    return actor.id if actor is not None and _eligible_actor(actor) else None


def _location_id(value: Any, catalog: dict[str, Any]) -> str | None:
    location = _lookup(catalog.get("locations", {}), value)
    return location.id if location is not None else None


def _row_key(actor: Any, catalog: dict[str, Any]) -> str:
    # The living-world readers use names when unique and IDs when they are not.
    return actor.name if _lookup(catalog.get("characters", {}), actor.name) is actor else actor.id


def _source_cutaway(session, owner, commit, catalog):
    if isinstance(owner, Chat):
        message = session.get(Message, commit.message_id) if commit.message_id else None
        meta = message.message_metadata if message and isinstance(message.message_metadata, dict) else {}
        cutaway = bool(meta.get("is_cutaway") or meta.get("visibility") == "offscreen_cutaway")
        raw_ids = meta.get("cutaway_character_ids")
        raw_location_id = meta.get("cutaway_location_id")
        if cutaway:
            if not isinstance(raw_ids, list) or any(not isinstance(item, str) for item in raw_ids):
                return message, None, True, [], None, "The cutaway has no validated participant list."
            participants = []
            for raw_id in raw_ids:
                actor = catalog.get("characters", {}).get(raw_id)
                if actor is None or not _eligible_actor(actor):
                    return message, None, True, [], None, "The cutaway includes a character unavailable in this life."
                if raw_id not in participants:
                    participants.append(raw_id)
            location_id = raw_location_id if isinstance(raw_location_id, str) else None
            if location_id and location_id not in catalog.get("locations", {}):
                return message, None, True, [], None, "The cutaway place is unavailable in this life."
            if raw_location_id and location_id is None:
                return message, None, True, [], None, "The cutaway place is invalid."
            return message, None, True, participants, location_id, None
        return message, None, False, [], None, None

    beat = session.get(StoryBeat, commit.beat_id) if commit.beat_id else None
    meta = beat.extra if beat and isinstance(beat.extra, dict) else {}
    cutaway = bool(meta.get("is_cutaway") or meta.get("visibility") == "offscreen_cutaway")
    if not cutaway:
        return None, beat, False, [], None, None
    raw_ids = meta.get("cutaway_character_ids")
    if not isinstance(raw_ids, list) or any(not isinstance(item, str) for item in raw_ids):
        return None, beat, True, [], None, "The cutaway has no validated participant list."
    participants = []
    for raw_id in raw_ids:
        actor = catalog.get("characters", {}).get(raw_id)
        if actor is None or not _eligible_actor(actor):
            return None, beat, True, [], None, "The cutaway includes a character unavailable in this life."
        if raw_id not in participants:
            participants.append(raw_id)
    raw_location_id = meta.get("cutaway_location_id")
    location_id = raw_location_id if isinstance(raw_location_id, str) else None
    if raw_location_id and location_id not in catalog.get("locations", {}):
        return None, beat, True, [], None, "The cutaway place is unavailable in this life."
    return None, beat, True, participants, location_id, None


def _bound_source(session, owner, commit_id, play_origin):
    from services import timeline_service as ts
    from services.play_guard import matches_origin

    timeline_id = getattr(owner, "timeline_id", None)
    if not timeline_id or not isinstance(play_origin, dict):
        return None
    timeline = session.get(Timeline, timeline_id)
    if timeline is None or play_origin.get("timeline_id") != timeline.id or not matches_origin(session, play_origin):
        return None
    source_id = commit_id or play_origin.get("head_commit_id")
    commit = session.get(TimelineCommit, source_id) if source_id else None
    if (
        commit is None
        or commit.timeline_id != timeline.id
        or commit.id != timeline.head_commit_id
        or commit.id != play_origin.get("head_commit_id")
        or timeline.world_id != getattr(owner, "world_id", None)
    ):
        return None
    if isinstance(owner, Chat):
        if timeline.chat_id != owner.id or owner.active_branch_id != play_origin.get("branch_id"):
            return None
        if commit.kind not in ("chat_turn", "prose_beat", "cutaway_beat"):
            return None
    else:
        if timeline.story_id != owner.id or commit.kind not in ("story_beat", "prose_beat", "cutaway_beat"):
            return None

    moment = ts.resolve_moment(session, timeline)
    if (
        moment.get("head_commit_id") != commit.id
        or moment.get("rewound")
        or moment.get("approximate")
        or not isinstance(moment.get("snapshot"), dict)
    ):
        return None
    return timeline, commit, copy.deepcopy(moment["snapshot"])


def _normalize_whereabouts(raw, catalog, snapshot, *, cutaway_ids, cutaway):
    if not isinstance(raw, dict):
        return {}
    actors, locations = catalog.get("characters", {}), catalog.get("locations", {})
    accepted = {}
    for raw_actor, value in raw.items():
        actor = _lookup(actors, raw_actor)
        if actor is None or not _eligible_actor(actor) or (cutaway and actor.id not in cutaway_ids):
            continue
        if isinstance(value, str):
            location_value, activity = value, "Present"
        elif isinstance(value, dict):
            location_value = value.get("location_id") or value.get("location") or value.get("station")
            activity = str(value.get("activity") or "Present").strip()
        else:
            continue
        location_id = _location_id(location_value, catalog)
        if location_id is None:
            continue
        from services.scene_rules import at_location

        current_location_id = at_location(snapshot, catalog, actor.id)
        if current_location_id is None or current_location_id != location_id:
            raise WorldConflict("The passage moves a character without a validated arrival.", field="npc_whereabouts")
        actor_location = _location_id(getattr(actor, "default_location", None), catalog)
        if getattr(actor, "binding_scope", None) == "location" and location_id != actor_location:
            continue
        location = locations[location_id]
        key = _row_key(actor, catalog)
        entry = {"location": location.name, "location_id": location_id, "activity": activity[:120]}
        for field in ("day", "tick"):
            if isinstance(value, dict) and type(value.get(field)) is int and value[field] >= 0:
                entry[field] = value[field]
        if isinstance(value, dict) and isinstance(value.get("phase"), str) and value["phase"].strip():
            entry["phase"] = value["phase"].strip()[:40]
        accepted[key] = entry
    return accepted


def _normalize_schedules(raw, catalog, *, cutaway):
    if cutaway or not isinstance(raw, dict):
        return {}
    accepted = {}
    for raw_actor, slots in raw.items():
        actor = _lookup(catalog.get("characters", {}), raw_actor)
        if (
            actor is None
            or not _eligible_actor(actor)
            or getattr(actor, "presence_kind", None) not in (None, "person")
            or getattr(actor, "cast_tier", None) == "role"
            or getattr(actor, "binding_scope", None) == "location"
            or not isinstance(slots, list)
        ):
            continue
        clean = []
        for slot in slots:
            if not isinstance(slot, dict):
                continue
            location_id = _location_id(
                slot.get("location_id") or slot.get("location_name") or slot.get("location"), catalog
            )
            phase = str(slot.get("phase") or "").strip()
            if not location_id or not phase:
                continue
            clean.append(
                {
                    "phase": phase,
                    "location_id": location_id,
                    "location_name": catalog["locations"][location_id].name,
                    "activity": str(slot.get("activity") or "").strip()[:120],
                    "reason": str(slot.get("reason") or "").strip()[:160],
                }
            )
        if clean:
            accepted[_row_key(actor, catalog)] = clean
    return accepted


def _normalize_location_states(raw, catalog, *, cutaway_location_id, cutaway):
    if not isinstance(raw, dict):
        return {}
    accepted = {}
    locations = catalog.get("locations", {})
    for name, state in raw.items():
        location_id = _location_id(name, catalog)
        if location_id is None or (cutaway and location_id != cutaway_location_id):
            continue
        if isinstance(state, str):
            value = state.strip()
            if value:
                accepted[locations[location_id].name] = value[:80]
        elif isinstance(state, dict):
            status = str(state.get("status") or "").strip()[:80]
            summary = str(state.get("summary") or "").strip()[:240]
            if status or summary:
                accepted[locations[location_id].name] = {"status": status or "Changed", "summary": summary}
    return accepted


def _normalize_operations(raw_ops, catalog, snapshot, *, cutaway_ids, cutaway):
    if raw_ops is None:
        return []
    if not isinstance(raw_ops, list):
        raise ValidationError("Statekeeper operations must be a list.", field="object_operations")
    from core.pipeline_limits import WORLD_DECISION_MAX_OPERATIONS
    from services.turn_effects import Operation

    if len(raw_ops) > WORLD_DECISION_MAX_OPERATIONS:
        raise WorldConflict("The Statekeeper proposed too many effects.", field="action")
    normalized = []
    for raw in raw_ops:
        if not isinstance(raw, dict):
            raise ValidationError("Invalid Statekeeper operation.", field="object_operations")
        op = copy.deepcopy(raw)
        actor_id = _actor_id(op.get("actor_id"), catalog)
        if actor_id is None or cutaway and (actor_id == "persona" or actor_id not in cutaway_ids):
            raise ValidationError("The operation names an unavailable actor.", field="actor_id")
        op["actor_id"] = actor_id
        for field in ("target_id",):
            if op.get(field) is not None:
                target_id = _actor_id(op[field], catalog, allow_persona=False)
                if target_id is None or cutaway and target_id not in cutaway_ids:
                    raise ValidationError("The operation names an unavailable recipient.", field=field)
                op[field] = target_id
        if op.get("location_id") is not None:
            location_id = _location_id(op["location_id"], catalog)
            if location_id is None:
                raise ValidationError("The operation names an unavailable place.", field="location_id")
            op["location_id"] = location_id
        if op.get("action") == "plan":
            value = op.get("value")
            if not isinstance(value, dict):
                raise ValidationError("An NPC plan needs a validated record.", field="npc_plans")
            plan = copy.deepcopy(value)
            plan_actor = _actor_id(plan.get("actor_id"), catalog, allow_persona=False)
            plan_row = catalog.get("characters", {}).get(plan_actor) if plan_actor else None
            if plan_actor is None or not _eligible_plan_actor(plan_row) or cutaway and plan_actor not in cutaway_ids:
                raise ValidationError("The plan names an unavailable actor.", field="npc_plans")
            if plan.get("location_id") is not None:
                location_id = _location_id(plan["location_id"], catalog)
                if location_id is None:
                    raise ValidationError("The plan names an unavailable place.", field="npc_plans")
                plan["location_id"] = location_id
            if plan.get("target_id") is not None:
                target_id = _actor_id(plan["target_id"], catalog, allow_persona=False)
                if target_id is None or cutaway and target_id not in cutaway_ids:
                    raise ValidationError("The plan names an unavailable target.", field="npc_plans")
                plan["target_id"] = target_id
            # Causal links and transit are server-owned; a new proposal cannot set them.
            plan.pop("cause_event_id", None)
            plan.pop("in_transit", None)
            plan["actor_id"] = plan_actor
            plan["status"] = "pending"
            op["value"] = plan
        normalized.append(Operation.model_validate(op).model_dump(exclude_none=True))
    return normalized


def _plan_operations(raw_plans, catalog, *, cutaway_ids, cutaway):
    if raw_plans is None:
        return []
    if not isinstance(raw_plans, list):
        raise ValidationError("NPC plans must be a list.", field="npc_plans")
    operations = []
    for raw in raw_plans:
        if not isinstance(raw, dict):
            raise ValidationError("Invalid NPC plan.", field="npc_plans")
        plan = copy.deepcopy(raw)
        actor_id = _actor_id(plan.get("actor_id"), catalog, allow_persona=False)
        actor = catalog.get("characters", {}).get(actor_id) if actor_id else None
        if actor_id is None or not _eligible_plan_actor(actor) or cutaway and actor_id not in cutaway_ids:
            raise ValidationError("The plan names an unavailable actor.", field="npc_plans")
        if plan.get("location_id") is not None:
            location_id = _location_id(plan["location_id"], catalog)
            if location_id is None:
                raise ValidationError("The plan names an unavailable place.", field="npc_plans")
            plan["location_id"] = location_id
        for field in ("target_id",):
            if plan.get(field) is not None:
                target_id = _actor_id(plan[field], catalog, allow_persona=False)
                if target_id is None or cutaway and target_id not in cutaway_ids:
                    raise ValidationError("The plan names an unavailable target.", field="npc_plans")
                plan[field] = target_id
        plan.pop("cause_event_id", None)
        plan.pop("in_transit", None)
        plan["actor_id"] = actor_id
        plan["status"] = "pending"
        operations.append({"action": "plan", "actor_id": actor_id, "value": plan})
    return operations


def _presence_operations(raw, snapshot, catalog, *, cutaway):
    if raw is None or cutaway:
        return []
    if not isinstance(raw, list):
        raise ValidationError("Scene membership must be a list.", field="scene_character_ids")
    from services.scene_rules import activate_scene

    current = activate_scene(snapshot, catalog).get("scene_character_ids", [])
    wanted = []
    for value in raw:
        actor_id = _actor_id(value, catalog, allow_persona=False)
        if actor_id is None:
            raise ValidationError("Scene membership names an unavailable actor.", field="scene_character_ids")
        if actor_id not in wanted:
            wanted.append(actor_id)
    location_id = (snapshot.get("world_clock") or {}).get("location_id")
    if (set(current) ^ set(wanted)) and not location_id:
        raise WorldConflict("The current place must be linked before confirming company.", field="scene_character_ids")
    return [
        *(
            {"action": "arrive", "actor_id": actor_id, "location_id": location_id}
            for actor_id in wanted
            if actor_id not in current
        ),
        *(
            {"action": "leave", "actor_id": actor_id, "location_id": location_id}
            for actor_id in current
            if actor_id not in wanted
        ),
    ]


def _thread_operations(raw, snapshot, catalog, *, actor_id, cutaway):
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValidationError("Consequence threads must be a list.", field="consequence_threads")
    if cutaway and actor_id is None:
        return []
    current = {item["id"]: item for item in normalize_consequence_threads(snapshot)}
    operations = []
    for item in raw:
        normalized = normalize_consequence_threads({"consequence_threads": [item]})
        if not normalized:
            continue
        thread = normalized[0]
        previous = current.get(thread["id"])
        if previous:
            if thread.get("status") == "resolved" and previous.get("status") != "resolved":
                operations.append({"action": "resolve_thread", "actor_id": actor_id, "thread_id": thread["id"]})
            continue
        value = {
            key: thread[key]
            for key in ("id", "summary", "scope", "due_day", "due_tick", "deadline_label")
            if key in thread
        }
        operations.append({"action": "open_thread", "actor_id": actor_id, "value": value})
    return operations


def _validate_relationships(raw, catalog, *, cutaway):
    if cutaway or not isinstance(raw, list):
        return []
    accepted = []
    for update in raw:
        if not isinstance(update, dict):
            continue
        item = dict(update)
        if str(item.get("target_type") or "character").lower() == "user":
            item["target_type"] = "user"
            item["target_name"] = str(item.get("target_name") or "User").strip() or "User"
            accepted.append(item)
            continue
        actor = _lookup(catalog.get("characters", {}), item.get("target_id") or item.get("target_name"))
        if actor is None or not _eligible_actor(actor):
            continue
        item["target_type"] = "character"
        item["target_name"] = actor.name
        item["target_id"] = actor.id
        accepted.append(item)
    return accepted


def _source_fields(session, owner, commit, catalog, cutaway_mode):
    message, beat, cutaway, participants, location_id, problem = _source_cutaway(session, owner, commit, catalog)
    if cutaway_mode and not cutaway:
        problem = "The updater's cutaway flag does not match its bound passage."
    return message, beat, cutaway, participants, location_id, problem


def prepare_bound_update(
    session,
    owner: Chat | Story,
    *,
    parsed_deltas: dict[str, Any],
    triggered_gates: list[str] | None,
    commit_id: str | None,
    play_origin: dict[str, Any] | None,
    elapsed_ticks: int | None,
    character_id: str | None = None,
    cutaway_mode: bool = False,
) -> tuple[PreparedStatekeeper | None, dict[str, Any] | None]:
    """Resolve, gate, validate and reduce one output before its first live write.

    ``(None, None)`` means the caller is on the legacy unbound path.  A result
    dict is returned for stale or contradicted bound output; otherwise the
    prepared object is safe to claim and stage.
    """
    if play_origin is None:
        return None, None
    bound = _bound_source(session, owner, commit_id, play_origin)
    if bound is None:
        return None, {"applied": False, "world_disposition": "superseded"}
    timeline, source_commit, resolved_snapshot = bound

    from services.world_architect.additions import scene_catalog

    snapshot = normalize_timeline_state(resolved_snapshot)
    initial_snapshot = copy.deepcopy(snapshot)
    catalog = scene_catalog(session, timeline.world_id, snapshot)
    source_message, source_beat, cutaway, cutaway_ids, cutaway_location_id, problem = _source_fields(
        session, owner, source_commit, catalog, cutaway_mode
    )
    source_metadata = (
        source_message.message_metadata
        if source_message is not None and isinstance(source_message.message_metadata, dict)
        else (source_beat.extra if source_beat is not None and isinstance(source_beat.extra, dict) else {})
    )
    if any(
        source_metadata.get(key) for key in ("book_only", "skip_state_update", "needs_review", "rejected")
    ) or source_metadata.get("world_disposition") in ("superseded", "needs_review"):
        return None, {"applied": False, "world_disposition": "superseded"}
    if problem:
        return None, {"applied": False, "reason": "needs_review", "world_disposition": "needs_review"}
    if cutaway and source_message is None and source_beat is None:
        return None, {"applied": False, "reason": "needs_review", "world_disposition": "needs_review"}

    known_fields = set(ALWAYS_ALLOWED_UPDATER_FIELDS)
    for fields in GATE_FIELD_MAP.values():
        known_fields.update(fields)
    safe_gates = list(triggered_gates or [])
    permitted = allowed_updater_fields(safe_gates, snapshot.get("director_mode"))
    if permitted is None:
        permitted = known_fields
    else:
        permitted = set(permitted) & known_fields
    dropped_keys = sorted(key for key in parsed_deltas if key not in permitted)
    deltas = {key: copy.deepcopy(value) for key, value in parsed_deltas.items() if key in permitted}

    from services.world_knowledge import message_audience, scene_audience

    source_audience = (
        message_audience(source_message)
        if source_message is not None
        else list((source_beat.extra if isinstance(source_beat.extra, dict) else {}).get("audience") or ["public"])
        if source_beat is not None
        else []
    )
    if not cutaway and source_message is not None:
        # A prose commit whose audience excludes the persona is an off-screen
        # cutaway even when the job did not flag one. Resolve that before the
        # cutaway safety checks so they apply to this passage too.
        active_character_keys = {f"character:{actor_id}" for actor_id in catalog.get("characters", {})}
        source_audience = [
            key for key in source_audience if key in ("persona", "public") or key in active_character_keys
        ]
        if not ({"persona", "public"} & set(source_audience)):
            cutaway = True
            cutaway_ids = [key.removeprefix("character:") for key in source_audience if key.startswith("character:")]

    roster = [
        actor_id
        for actor_id in snapshot.get("scene_character_ids", [])
        if actor_id in catalog.get("characters", {}) and _eligible_actor(catalog["characters"][actor_id])
    ]
    if cutaway and set(cutaway_ids) & set(roster):
        return None, {"applied": False, "reason": "needs_review", "world_disposition": "needs_review"}
    snapshot["scene_character_ids"] = roster

    if cutaway:
        audience = [f"character:{actor_id}" for actor_id in cutaway_ids]
        if cutaway_location_id:
            location = catalog["locations"][cutaway_location_id]
            where = dict(snapshot.get("npc_whereabouts") or {})
            for actor_id in cutaway_ids:
                actor = catalog["characters"][actor_id]
                where[_row_key(actor, catalog)] = {
                    "location": location.name,
                    "location_id": cutaway_location_id,
                    "activity": "Present in the off-screen scene",
                }
            snapshot["npc_whereabouts"] = where
        audience_set = set(audience)
        source_audience = [key for key in source_audience if key in audience_set]
    else:
        audience = scene_audience(snapshot)
    cutaway_fields = {
        "clock_minutes_delta",
        "npc_whereabouts",
        "location_states",
        "weather",
        "consequence_threads",
        "npc_plans",
        "object_operations",
    }
    if cutaway:
        deltas = {key: value for key, value in deltas.items() if key in cutaway_fields}
    primary_id = character_id or (getattr(owner, "character_ids", [None]) or [None])[0]
    primary_actor = catalog.get("characters", {}).get(primary_id) if primary_id else None
    primary_not_witnessed = (
        source_message is not None
        and primary_id is not None
        and f"character:{primary_id}" not in source_audience
        and "public" not in source_audience
    )
    if primary_id and (primary_actor is None or not _eligible_actor(primary_actor) or primary_not_witnessed):
        for field in (
            "character_mood",
            "character_expression",
            "character_outfit",
            "current_activity",
            "physical_condition",
            "relationship_status",
            "relationships_update",
            "affinity_delta",
            "character_skills_add",
            "new_memories",
        ):
            deltas.pop(field, None)
    if "persona" not in source_audience and "public" not in source_audience:
        deltas.pop("new_lore", None)
        deltas.pop("chronology_event", None)

    # A Statekeeper may describe elapsed time, but it cannot set the authoritative
    # clock. The reply path already charged ``elapsed_ticks``; only a larger,
    # gate-approved duration is advanced here. Meanwhile's interval is charged by
    # its writer, so the asynchronous extractor never spends it a second time.
    if type(elapsed_ticks) is int and elapsed_ticks >= 0:
        source_elapsed = elapsed_ticks
    elif cutaway:
        source_elapsed = 0
    else:
        from services.timeline_service import CHAT_TURN_BASELINE_TICKS, STORY_BEAT_BASELINE_TICKS

        is_prose = source_commit.kind == "prose_beat" or (
            isinstance(source_message, Message)
            and (source_message.kind == "prose" or (source_message.message_metadata or {}).get("entry_mode") == "prose")
        )
        source_elapsed = STORY_BEAT_BASELINE_TICKS if isinstance(owner, Story) or is_prose else CHAT_TURN_BASELINE_TICKS
    if type(deltas.get("clock_minutes_delta")) is int and not isinstance(deltas.get("clock_minutes_delta"), bool):
        reported_ticks = deltas["clock_minutes_delta"]
    else:
        reported_ticks = source_elapsed
    extra_ticks = 0 if cutaway else max(0, min(reported_ticks, 10080) - source_elapsed)
    for field in ("story_time", "clock_day_delta", "clock_tick", "chronology_event", "clock_minutes_delta"):
        deltas.pop(field, None)

    # A bound response cannot independently move the foreground, or write a
    # lossy inventory string over object custody. Those effects must have been
    # accepted by the reply reducer before this delayed extraction runs.
    proposed_location = deltas.pop("story_location", None)
    if not cutaway and isinstance(proposed_location, str) and proposed_location.strip():
        current_location = str((snapshot.get("world_clock") or {}).get("location") or "").strip()
        current_id = (snapshot.get("world_clock") or {}).get("location_id")
        proposed = _location_id(proposed_location, catalog)
        if proposed_location.strip().casefold() != current_location.casefold() and proposed != current_id:
            return None, {"applied": False, "reason": "needs_review", "world_disposition": "needs_review"}
    for field in ("inventory", "inventory_add", "inventory_remove"):
        deltas.pop(field, None)

    # The model's clock phase words are never movement. The caller's explicit
    # elapsed duration and this bounded numeric estimate are the only inputs to
    # the reducer.
    deltas["clock_minutes_delta"] = extra_ticks

    from services.scene_rules import activate_scene, emit

    snapshot = activate_scene(snapshot, catalog)
    schedules = _normalize_schedules(deltas.pop("npc_schedule_overrides", None), catalog, cutaway=cutaway)
    location_states = _normalize_location_states(
        deltas.pop("location_states", None),
        catalog,
        cutaway_location_id=cutaway_location_id,
        cutaway=cutaway,
    )
    if cutaway and deltas.get("weather"):
        if cutaway_location_id:
            location = catalog["locations"][cutaway_location_id]
            old = location_states.get(location.name)
            prior = old if isinstance(old, dict) else {}
            location_states[location.name] = {
                "status": prior.get("status") or "Weather conditions",
                "summary": (
                    str(prior.get("summary") or "")
                    + (" · " if prior.get("summary") else "")
                    + f"Weather: {str(deltas['weather']).strip()[:180]}"
                )[:240],
            }
        deltas.pop("weather", None)
    world_flags = deltas.pop("world_flags", None)
    if isinstance(world_flags, list) and not cutaway:
        world_flags = [
            {**row, "scope": "timeline"}
            for row in world_flags
            if isinstance(row, dict) and str(row.get("key") or row.get("summary") or "").strip()
        ]
    else:
        world_flags = None
    living = {
        key: value
        for key, value in {
            "npc_schedule_overrides": schedules,
            "world_flags": world_flags,
            "scene_extras": None if cutaway else deltas.pop("scene_extras", None),
            "lens_state": None if cutaway else deltas.pop("lens_state", None),
            "factions": None if cutaway else deltas.pop("factions", None),
        }.items()
        if value
    }
    clock = snapshot.get("world_clock") or {}
    snapshot = merge_state_deltas(
        snapshot,
        living,
        day=clock.get("day") if type(clock.get("day")) is int else 1,
        phase=clock.get("time_of_day") if isinstance(clock.get("time_of_day"), str) else None,
    )

    # Known, explicit physical operations are the only way a delayed extraction
    # may alter custody or confirmed presence. Names are resolved uniquely to
    # IDs before the reducer sees them.
    try:
        operations = _normalize_operations(
            deltas.pop("object_operations", None), catalog, snapshot, cutaway_ids=cutaway_ids, cutaway=cutaway
        )
        operations.extend(
            _plan_operations(deltas.pop("npc_plans", None), catalog, cutaway_ids=cutaway_ids, cutaway=cutaway)
        )
        operation_actor = next(iter(cutaway_ids), None) if cutaway else "persona"
        for location_name, state in location_states.items():
            location_id = _location_id(location_name, catalog)
            if location_id is None or operation_actor is None:
                continue
            value = (
                {"status": state.strip()[:80], "summary": ""}
                if isinstance(state, str)
                else {
                    "status": str(state.get("status") or "Changed")[:80],
                    "summary": str(state.get("summary") or "")[:240],
                }
            )
            operations.append(
                {"action": "change_place", "actor_id": operation_actor, "location_id": location_id, "value": value}
            )
        if "scene_character_ids" in deltas:
            operations.extend(
                _presence_operations(deltas.pop("scene_character_ids"), snapshot, catalog, cutaway=cutaway)
            )
        actor_id = next(iter(cutaway_ids), None) if cutaway else "persona"
        operations.extend(
            _thread_operations(
                deltas.pop("consequence_threads", None), snapshot, catalog, actor_id=actor_id, cutaway=cutaway
            )
        )
    except (ValidationError, PydanticValidationError, WorldConflict):
        return None, {"applied": False, "reason": "needs_review", "world_disposition": "needs_review"}
    from core.pipeline_limits import WORLD_DECISION_MAX_OPERATIONS

    if len(operations) > WORLD_DECISION_MAX_OPERATIONS:
        return None, {"applied": False, "reason": "needs_review", "world_disposition": "needs_review"}

    relationships = _validate_relationships(deltas.get("relationships_update"), catalog, cutaway=cutaway)
    if "relationships_update" in deltas:
        deltas["relationships_update"] = relationships
    if not relationships:
        deltas.pop("relationships_update", None)

    # Never let a cutaway alter a main-scene description, mood, inventory,
    # skills, shared lore, the persona's relationships, or its foreground weather.
    if cutaway:
        for field in (
            "character_mood",
            "character_expression",
            "emotional_tone",
            "relationship_status",
            "relationships_update",
            "affinity_delta",
            "character_outfit",
            "physical_condition",
            "inventory",
            "inventory_add",
            "inventory_remove",
            "user_skills_add",
            "character_skills_add",
            "new_memories",
            "new_lore",
            "quests_and_goals",
            "social_status",
            "scene_summary",
            "current_activity",
            "story_location",
            "story_time",
            "chronology_event",
            "scene_character_ids",
            "npc_schedule_overrides",
            "scene_extras",
            "world_flags",
            "lens_state",
            "factions",
        ):
            deltas.pop(field, None)

    # Use the same pure reducer as actions and plans. A conflict invalidates this
    # generated passage's effects; it is not repaired by dropping just the bad
    # operation and accepting a contradictory summary or memory.
    try:
        from services.turn_store import advance_bound

        snapshot, events = advance_bound(
            session,
            timeline,
            snapshot,
            elapsed_ticks=extra_ticks,
            operations=operations,
            decisions={"author": True, "defer_attempts": True},
        )
    except (ValidationError, WorldConflict):
        return None, {"applied": False, "reason": "needs_review", "world_disposition": "needs_review"}

    # Validate reported whereabouts against the snapshot *after* the validated
    # operations: a passage may arrive a character and report their new place
    # in the same extraction.
    try:
        whereabouts = _normalize_whereabouts(
            deltas.pop("npc_whereabouts", None),
            catalog,
            snapshot,
            cutaway_ids=cutaway_ids,
            cutaway=cutaway,
        )
    except (ValidationError, WorldConflict):
        return None, {"applied": False, "reason": "needs_review", "world_disposition": "needs_review"}
    if whereabouts:
        clock = snapshot.get("world_clock") or {}
        snapshot = merge_state_deltas(
            snapshot,
            {"npc_whereabouts": whereabouts},
            day=clock.get("day") if type(clock.get("day")) is int else 1,
            phase=clock.get("time_of_day") if isinstance(clock.get("time_of_day"), str) else None,
        )

    # A weather observation in Meanwhile is attached to its selected adopted
    # place, not copied into the player's current foreground weather.
    for key, value in whereabouts.items():
        actor = _lookup(catalog["characters"], key)
        if actor is None:
            continue
        prior = (resolved_snapshot.get("npc_whereabouts") or {}).get(key)
        if prior != value:
            emit(
                events,
                snapshot,
                "movement",
                f"{actor.name} was seen at {value['location']}.",
                actor=actor.id,
                location=value.get("location_id"),
                changes=[
                    {
                        "field": "npc_whereabouts",
                        "entity_id": actor.id,
                        "before": copy.deepcopy(prior),
                        "after": copy.deepcopy(value),
                    }
                ],
                audience=audience if cutaway else [f"character:{actor.id}"],
            )
    if cutaway:
        allowed_audience = set(audience)
        for event in events:
            event["audience"] = [key for key in event.get("audience", []) if key in allowed_audience]
        # The event log is authoritative for private prose; it is never a
        # substitute for an unscoped commit or scene summary.
        deltas.pop("scene_summary", None)
        deltas.pop("chronology_event", None)
    # Scalar echoes from the same passage are no-ops, not a new claimed play.
    for field in (
        "character_mood",
        "character_expression",
        "emotional_tone",
        "relationship_status",
        "character_outfit",
        "current_activity",
        "physical_condition",
        "weather",
        "social_status",
        "scene_summary",
    ):
        value = deltas.get(field)
        if isinstance(value, str) and value.strip() == str(snapshot.get(field) or "").strip():
            deltas.pop(field, None)
    if type(deltas.get("affinity_delta")) is int and deltas["affinity_delta"] == 0:
        deltas.pop("affinity_delta", None)

    # Canonical operations already applied these values through the reducer.
    # Keep only Statekeeper-owned scalar/memory/lore deltas for the legacy
    # updater body, and remove the internal interval marker from its input.
    deltas.pop("clock_minutes_delta", None)
    return (
        PreparedStatekeeper(
            timeline=timeline,
            commit=source_commit,
            origin=copy.deepcopy(play_origin),
            branch_id=play_origin.get("branch_id"),
            snapshot=snapshot,
            initial_snapshot=initial_snapshot,
            deltas=deltas,
            events=events,
            catalog=catalog,
            cutaway=cutaway,
            cutaway_character_ids=cutaway_ids,
            cutaway_location_id=cutaway_location_id,
            audience=audience,
            extra_ticks=extra_ticks,
            dropped_keys=dropped_keys,
            source_audience=source_audience,
            source_message=source_message,
            source_beat=source_beat,
        ),
        None,
    )


def seal_superseded_commit(session, commit_id: str | None, timeline_id: str | None) -> None:
    """Close an abandoned open commit without replacing its captured snapshot."""
    if not commit_id:
        return
    commit = session.get(TimelineCommit, commit_id)
    if commit is None or commit.timeline_id != timeline_id or commit.sealed_at is not None:
        return
    commit.sealed_at = datetime.now(timezone.utc)
    session.add(commit)
    session.flush()


def mark_needs_review(session, prepared_source: TimelineCommit | None, *, message=None, beat=None) -> None:
    """Keep contradicted prose visible to the Director but out of Play and prompts."""
    if message is None and prepared_source is not None and prepared_source.message_id:
        message = session.get(Message, prepared_source.message_id)
    if message is not None:
        metadata = message.message_metadata if isinstance(message.message_metadata, dict) else {}
        message.message_metadata = {**metadata, "needs_review": True}
        session.add(message)
    if beat is None and prepared_source is not None and prepared_source.beat_id:
        beat = session.get(StoryBeat, prepared_source.beat_id)
    if beat is not None:
        beat.extra = {**(beat.extra or {}), "needs_review": True}
        session.add(beat)
    session.flush()


def mark_needs_review_for_bound(session, owner: Chat | Story, commit_id: str | None) -> None:
    if not commit_id:
        return
    commit = session.get(TimelineCommit, commit_id)
    if commit is not None and commit.timeline_id == getattr(owner, "timeline_id", None):
        mark_needs_review(session, commit)
