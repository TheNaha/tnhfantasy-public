"""Physical scene operations shared by the player, authored passages and NPC intentions.

Functions here operate only on a turn-local copy. Event IDs starting with @ are local
links substituted after the commit is flushed; model output never chooses those IDs.
"""

from __future__ import annotations

from copy import deepcopy

from pydantic import ValidationError as InvalidRecord

from core.exceptions import ValidationError, WorldConflict
from services import timeline_service as ts
from services.timeline_state import (
    NpcPlan,
    effective_character_schedule,
    extract_whereabouts_map,
    merge_state_deltas,
    normalize_consequence_threads,
    normalize_location_states,
    normalize_relationship_arcs,
    normalize_timeline_state,
)
from services.world_knowledge import allows, scene_audience, thread_audience


def unique_name(mapping, name):
    key = str(name or "").strip().casefold()
    if not key:
        return None
    found = [row.id for row in mapping.values() if row.name.strip().casefold() == key]
    return found[0] if len(found) == 1 else None


def _warning(snap, message):
    warnings = snap.setdefault("placement_warnings", [])
    if message not in warnings:
        warnings.append(message)


def at_location(snap, catalog, actor_id, *, calendar=None, tick=None):
    """Confirmed evidence first. An expected place may originate a journey, not witness it."""
    clock = snap["world_clock"]
    if actor_id == "persona":
        return clock.get("location_id")
    actors, locations = catalog["characters"], catalog["locations"]
    actor = actors.get(actor_id)
    if not actor or actor.presence_kind not in ("person", "entity", None):
        return None
    if any(p["actor_id"] == actor_id and p.get("in_transit") for p in snap.get("npc_plans") or []):
        return None
    if actor_id in (snap.get("scene_character_ids") or []):
        return clock.get("location_id")
    overrides = extract_whereabouts_map(snap)
    entry = overrides.get(actor_id.lower())
    if not entry and unique_name(actors, actor.name) == actor_id:
        entry = overrides.get(actor.name.strip().lower())
    if entry:
        return (
            entry.get("location_id")
            if entry.get("location_id") in locations
            else unique_name(locations, entry.get("location"))
        )
    if calendar is None:
        return None
    if actor.cast_tier != "role" and actor.binding_scope != "location":
        from services.living_world_service import _tick_in_schedule_entry

        time = clock["tick"] if tick is None else tick
        phase = ts.phase_at_tick(calendar, time)
        for slot in effective_character_schedule(actor.name, actor.schedule, snap)[0]:
            if _tick_in_schedule_entry(slot, time, phase, calendar):
                if slot.get("location_id") in locations:
                    return slot["location_id"]
                return unique_name(locations, slot.get("location_name") or slot.get("location"))
    return unique_name(locations, actor.default_location)


def closed_ids(snap, catalog):
    states = normalize_location_states(snap)
    return {
        loc.id
        for loc in catalog["locations"].values()
        if states.get(loc.name.strip().lower(), {}).get("status", "").casefold() == "closed"
    }


def audience_at(snap, catalog, location_id, actor=None):
    if location_id and location_id == snap["world_clock"].get("location_id") or actor == "persona":
        audience = scene_audience(snap)
    else:
        audience = []
    if actor and actor != "persona" and actor in catalog["characters"] and f"character:{actor}" not in audience:
        audience.append(f"character:{actor}")
    return audience


def place_actor(snap, catalog, actor_id, location_id, *, present=False, activity="Present"):
    actor = catalog["characters"][actor_id]
    roster = snap.setdefault("scene_character_ids", [])
    if present and actor_id not in roster:
        roster.append(actor_id)
    if not present and actor_id in roster:
        roster.remove(actor_id)
    clock = snap["world_clock"]
    key = actor.name if unique_name(catalog["characters"], actor.name) == actor_id else actor.id
    wb = snap.setdefault("npc_whereabouts", {})
    if key != actor.id:
        wb.pop(actor_id, None)
    loc = catalog["locations"].get(location_id)
    wb[key] = {
        "location": loc.name if loc else "Unknown",
        "location_id": location_id,
        "activity": activity,
        "tick": clock["tick"],
        "day": clock["day"],
        "phase": clock["time_of_day"],
    }


def update_inventory(snap):
    snap["inventory"] = [obj["name"] for obj in snap["objects"] if obj["holder"] == "persona"]


def infer_legacy_company(session, timeline, head, snapshot):
    """Only observed company counts. A default room or a group roster is not a witness list."""
    from sqlmodel import select

    from core.entities import Chat, MessageRole, TimelineCommit
    from services.chat_utils import history_at_head
    from services.world_architect.additions import catalog_at, revision_of

    if "scene_character_ids" in snapshot:
        return
    places = extract_whereabouts_map(snapshot)
    speaker = None
    moves = ("travel", "world_travel", "time_jump", "world_tick", "world_pulse")
    if timeline.chat_id and head and head.kind not in moves:
        chat = session.get(Chat, timeline.chat_id)
        if chat and chat.timeline_id == timeline.id:
            recent = history_at_head(
                session, chat, at=head, viewer="persona", branch_id=chat.active_branch_id, limit=32
            )
            utterance = next((m for m in reversed(recent) if m.role == MessageRole.CHAR and m.character_id), None)
            if utterance:
                moved = session.exec(
                    select(TimelineCommit.id)
                    .where(
                        TimelineCommit.timeline_id == timeline.id,
                        TimelineCommit.seq <= head.seq,
                        TimelineCommit.created_at > utterance.created_at,
                        TimelineCommit.kind.in_(moves),
                    )
                    .limit(1)
                ).first()
                if not moved:
                    speaker = utterance.character_id
    if not places and not speaker:
        return
    catalog = catalog_at(session, timeline.world_id, revision_of(snapshot), kinds=("character", "location"))
    actors = catalog["characters"]
    here = snapshot["world_clock"].get("location_id")
    with_player = [cid for cid in actors if places and here and at_location(snapshot, catalog, cid) == here]
    actor = actors.get(speaker)
    if actor and actor.presence_kind in (None, "person", "entity"):
        named = (actor.name or "").strip().lower()
        assigned = speaker.lower() in places or named in places
        in_transit = any(p.get("actor_id") == speaker and p.get("in_transit") for p in snapshot.get("npc_plans") or [])
        if not assigned and not in_transit:
            with_player.append(speaker)
    if with_player:
        snapshot["scene_character_ids"] = with_player


def activate_scene(snapshot, catalog):
    """Prepare old snapshots without writing them on a GET. Preserve ordered duplicate instances."""
    snap = normalize_timeline_state(snapshot)
    actors, places = catalog["characters"], catalog["locations"]
    loc = snap["world_clock"].get("location_id")
    if "scene_character_ids" not in snap:
        snap["scene_character_ids"] = [cid for cid in actors if loc and at_location(snap, catalog, cid) == loc]
    snap["scene_character_ids"] = [
        cid
        for cid in snap["scene_character_ids"]
        if cid in actors and actors[cid].presence_kind in (None, "person", "entity")
    ]
    objects = []
    for item in snap.get("objects", []):
        kind, _, target = item["holder"].partition(":")
        if (
            (kind == "location" and target not in places)
            or (kind == "character" and target not in actors)
            or item.get("character_id")
            and item["character_id"] not in actors
        ):
            _warning(snap, "An object has no valid holder or binding.")
            continue
        objects.append(item)
    snap["objects"] = objects
    accounted = set()
    ids = {o["id"] for o in objects}
    inventory = snap.get("inventory") or []
    if not isinstance(inventory, list):
        _warning(snap, "Review the legacy inventory in Director.")
        inventory = []
    for i, raw in enumerate(inventory):
        name = raw.strip() if isinstance(raw, str) else ""
        if not name:
            continue
        matches = [o for o in objects if o["name"].casefold() == name.casefold() and o["id"] not in accounted]
        held = next((o for o in matches if o["holder"] == "persona"), None)
        if held:
            accounted.add(held["id"])
        elif matches:
            # Custody stored on a specific instance beats a stale, lossy string projection.
            _warning(snap, f"Link {name} to a specific item before changing custody.")
        else:
            key = f"inventory:{i}"
            while key in ids:
                key += ":new"
            objects.append({"id": key, "name": name, "holder": "persona", "portable": True, "condition": "intact"})
            ids.add(key)
            accounted.add(key)
    update_inventory(snap)
    snap["consequence_threads"] = normalize_consequence_threads(snap)
    valid = []
    for plan in snap.get("npc_plans") or []:
        actor = actors.get(plan["actor_id"])
        if (
            not actor
            or actor.presence_kind not in ("person", "entity", None)
            or plan["location_id"] not in places
            or (plan.get("target_id") and plan["target_id"] not in actors)
        ):
            _warning(snap, "An obligation has an unknown participant or location.")
            continue
        valid.append(plan)
    snap["npc_plans"] = valid
    return snap


def diff(field, identity, before, after):
    return {"field": field, "entity_id": identity, "before": deepcopy(before), "after": deepcopy(after)}


def emit(events, snap, kind, summary, *, actor=None, location=None, changes=(), cause=None, audience=()):
    wc = snap["world_clock"]
    event_id = f"@{len(events)}"
    events.append(
        {
            "id": event_id,
            "kind": kind,
            "day": wc["day"],
            "tick": wc["tick"],
            "location_id": location,
            "actor_id": actor,
            "summary": summary,
            "changes": [c for c in changes if c["before"] != c["after"]],
            "cause_event_id": cause,
            "audience": list(dict.fromkeys(audience)),
        }
    )
    return event_id


def conflict(message, field="action"):
    raise WorldConflict(message, field="action", details={"conflicts": [{"field": field, "reason": message}]})


def _owner_label(holder, catalog):
    kind, _, cid = holder.partition(":")
    row = catalog.get("characters" if kind == "character" else "locations", {}).get(cid)
    return row.name if row else "the persona"


def change_place(snap, catalog, lid, value):
    loc = catalog["locations"][lid]
    if unique_name(catalog["locations"], loc.name) != lid:
        conflict("This place has an ambiguous name. Link it first.", "location_id")
    states = snap.setdefault("location_states", {})
    old = states.get(loc.name)
    data = {**(old if isinstance(old, dict) else {}), **value, "updated_day": snap["world_clock"]["day"]}
    if old == data:
        return None
    states[loc.name] = data
    return diff("location_states", lid, old, data)


def _fixture(snap, catalog, lid, item):
    # Replace only this object's observation; keep the place's other conditions intact.
    name = catalog["locations"][lid].name
    old = normalize_location_states(snap).get(name.strip().lower(), {})
    prefix = f"{item['name']}: "
    summary = [line for line in old.get("summary", "").split(" · ") if line and not line.startswith(prefix)]
    summary.append(prefix + item["condition"])
    return change_place(snap, catalog, lid, {"status": old.get("status", "Changed"), "summary": " · ".join(summary)})


def apply_operation(snap, op, catalog, calendar, events, *, audience=None, cause=None, author=False, plan=False):
    """Apply a single validated physical effect or raise. Caller discards the entire working copy on conflict."""
    actors = catalog["characters"]
    action, actor = op["action"], op["actor_id"]
    target, lid = op.get("target_id"), op.get("location_id")
    if actor != "persona" and (actor not in actors or actors[actor].presence_kind not in ("person", "entity", None)):
        raise ValidationError("Choose a participant in this world.", field="actor_id")
    if target and target not in actors:
        raise ValidationError("Choose a local recipient.", field="target_id")
    if lid and lid not in catalog["locations"]:
        raise ValidationError("Choose an available place.", field="location_id")
    wc = snap["world_clock"]
    viewer = "persona" if actor == "persona" else f"character:{actor}"
    who = "You" if actor == "persona" else actors[actor].name
    here = at_location(snap, catalog, actor, calendar=calendar if author or plan else None)
    scope = audience_at(snap, catalog, here, actor) if audience is None else audience
    changes, kind = [], "action"
    if action in ("give", "tell"):
        if not target or target == actor or actors[target].presence_kind not in ("person", "entity", None):
            raise ValidationError("Select someone else to receive this.", field="target_id")
        if actor == "persona":
            present = target in snap["scene_character_ids"]
        else:
            present = here and at_location(snap, catalog, target, calendar=calendar if plan or author else None) == here
        if not present:
            conflict("The recipient is not here.", "target_id")
        scope = list(dict.fromkeys([*scope, f"character:{target}"]))
    if action in ("inspect", "take", "drop", "give", "break", "repair"):
        item = next((o for o in snap["objects"] if o["id"] == op.get("object_id")), None)
        if not item:
            raise ValidationError("Choose an accessible object.", field="object_id")
        here_holder = f"location:{here}" if here else None
        holder = item["holder"]
        if holder not in (viewer, here_holder):
            if author or plan:
                conflict(f"{item['name']} is held by {_owner_label(holder, catalog)}, not {who}.", "holder")
            conflict("That item is no longer accessible.", "holder")
        if action == "inspect":
            return f"{item['name']} is {item['condition']}."
        if action in ("give", "take", "drop"):
            if not item["portable"]:
                conflict("This fixture cannot be moved.", "portable")
            new_holder = viewer if action == "take" else here_holder if action == "drop" else f"character:{target}"
            if holder == new_holder:
                return None
            if action != "take" and holder != viewer:
                conflict(f"{who} must be holding {item['name']} first.", "holder")
            if not new_holder:
                conflict("Link the current place before leaving objects here.", "location_id")
            item["holder"] = new_holder
            changes.append(diff("holder", item["id"], holder, new_holder))
            update_inventory(snap)
        else:
            condition = "broken" if action == "break" else "intact"
            if item["condition"] == condition:
                return None
            changes.append(diff("condition", item["id"], item["condition"], condition))
            item["condition"] = condition
            if not item["portable"] and holder == here_holder and (place := _fixture(snap, catalog, here, item)):
                changes.append(place)
        verb = action if actor == "persona" else action + "s"
        summary = f"{who} {verb} {item['name']}" + (f" to {actors[target].name}." if action == "give" else ".")
    elif action in ("tell", "resolve_thread"):
        thread = next((t for t in snap["consequence_threads"] if t["id"] == op.get("thread_id")), None)
        if not thread or not allows(thread_audience(thread, catalog), viewer):
            raise ValidationError("Choose a known fact.", field="thread_id")
        cause = thread.get("cause_event_id") or cause
        if action == "tell":
            key = f"character:{target}"
            if allows(thread_audience(thread, catalog), key):
                return None
            before = thread.get("known_by", [])
            thread["known_by"] = [*before, key]
            changes.append(diff("known_by", thread["id"], before, thread["known_by"]))
            kind, scope = "knowledge", [viewer, key]
            summary = f"{who} {'tell' if actor == 'persona' else 'tells'} {actors[target].name}: {thread['summary']}"
        else:
            if thread["status"] == "resolved":
                return None
            changes.append(diff("status", thread["id"], thread["status"], "resolved"))
            thread["status"] = "resolved"
            scope = thread_audience(thread, catalog)
            summary = "Resolved: " + thread["summary"]
    elif action in ("leave", "arrive"):
        if actor == "persona" or not lid:
            conflict("Travel explicitly to move the persona.", "location_id")
        if here != lid:
            conflict(f"{who} is not at this location.", "location_id")
        joined = action == "arrive" and wc.get("location_id") == lid
        if action == "arrive" and actor in snap["scene_character_ids"]:
            return None
        before = actor in snap["scene_character_ids"]
        place_actor(snap, catalog, actor, lid if action == "arrive" else None, present=joined)
        changes.append(diff("presence", actor, before, joined))
        if action == "leave":
            changes.append(diff("location_id", actor, here, None))
        kind, summary = "movement", f"{who} {'arrives' if action == 'arrive' else 'leaves'}."
    elif action == "change_place":
        if not lid or lid != here:
            conflict("A place cannot be changed from here.", "location_id")
        place = change_place(snap, catalog, lid, op["value"])
        if not place:
            return None
        changes.append(place)
        kind, summary = "place", op["value"]["summary"] or op["value"]["status"]
    elif action == "open_thread":
        new = normalize_consequence_threads({"consequence_threads": [op["value"]]})
        if not new:
            raise ValidationError("An obligation needs a summary.", field="value")
        row = new[0]
        if any(t["id"] == row["id"] for t in snap["consequence_threads"]):
            conflict("That obligation already exists.", "thread_id")
        row.update(
            audience=scope,
            witnesses=scope,
            known_by=scope,
            cause_event_id=f"@{len(events)}",
            status="active",
            location_id=here,
            updated_day=wc["day"],
            updated_phase=wc["time_of_day"],
        )
        snap["consequence_threads"] = merge_state_deltas(snap, {"consequence_threads": [row]})["consequence_threads"]
        summary = row["summary"]
        changes.append(diff("consequence_threads", row["id"], None, row))
    elif action == "set_relationship":
        if not target:
            raise ValidationError("Choose a relationship.", field="target_id")
        row = normalize_relationship_arcs({"relationships": [{**op["value"], "name": actors[target].name}]})[0]
        row.update(target_id=target, audience=scope)
        arcs = snap.setdefault("relationships", [])
        old = next((a for a in arcs if a.get("target_id") == target or a.get("name") == actors[target].name), None)
        if old == row:
            return None
        if old:
            arcs.remove(old)
        arcs.append(row)
        changes.append(diff("relationships", target, old, row))
        kind, summary = "relationship", f"{row['name']}: {row['stage']}"
    elif action == "plan":
        try:
            proposal = NpcPlan.model_validate(op["value"])
        except InvalidRecord as exc:
            raise ValidationError("Invalid intention.", field="value") from exc
        if (
            proposal.actor_id != actor
            or actor == "persona"
            or proposal.location_id not in catalog["locations"]
            or proposal.target_id
            and proposal.target_id not in actors
            or proposal.object_id
            and not any(i["id"] == proposal.object_id for i in snap["objects"])
            or proposal.thread_id
            and not any(
                t["id"] == proposal.thread_id and allows(thread_audience(t, catalog), viewer)
                for t in snap["consequence_threads"]
            )
            or proposal.due_tick >= calendar["ticks_per_day"]
            or (proposal.due_day, proposal.due_tick) <= (wc["day"], wc["tick"])
            or proposal.status != "pending"
            or proposal.cause_event_id
            or proposal.in_transit
        ):
            conflict("The plan has an invalid actor, dependency or deadline.", "npc_plans")
        old = next((p for p in snap["npc_plans"] if p["id"] == proposal.id), None)
        if old and (old["actor_id"] != actor or old["status"] != "pending" or old.get("in_transit")):
            conflict("This obligation cannot be replaced.", "npc_plans")
        row = proposal.model_dump(exclude_none=True)
        row["cause_event_id"] = (old or {}).get("cause_event_id") or f"@{len(events)}"
        if old == row:
            return None
        if old:
            snap["npc_plans"].remove(old)
        snap["npc_plans"].append(row)
        changes.append(diff("npc_plans", row["id"], old, row))
        kind, scope, summary = "plan", [viewer], proposal.goal
    else:
        raise ValidationError("Choose an available action.", field="action")
    emit(events, snap, kind, summary, actor=actor, location=here, changes=changes, cause=cause, audience=scope)
    return summary
