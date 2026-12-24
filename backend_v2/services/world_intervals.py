"""Resolve due boundaries, not individual minutes. No ORM writes, timers, or inference."""

from __future__ import annotations

from collections import defaultdict
from heapq import heappop, heappush
from types import SimpleNamespace

from core.exceptions import ValidationError, WorldConflict
from services import timeline_service as ts
from services.scene_rules import apply_operation, at_location, audience_at, closed_ids, diff, emit, place_actor
from services.timeline_state import thread_deadline_status
from services.world_knowledge import thread_audience


def absolute(clock, calendar):
    return (clock["day"] - 1) * calendar["ticks_per_day"] + clock["tick"]


def attempts_due(snapshot, calendar, elapsed_ticks):
    if elapsed_ticks <= 0:
        return []
    end = absolute(snapshot["world_clock"], calendar) + elapsed_ticks
    return [
        p
        for p in snapshot.get("npc_plans") or []
        if p["action"] == "attempt"
        and p["status"] == "pending"
        and (p["due_day"] - 1) * calendar["ticks_per_day"] + p["due_tick"] <= end
    ]


def _escalate(thread, snap, events, catalog, cause=None):
    if not thread or thread["status"] != "active":
        return
    previous = thread["scope"]
    thread.update(
        status="escalating",
        scope={"local": "faction", "faction": "world"}.get(previous, previous),
        updated_day=snap["world_clock"]["day"],
        updated_phase=snap["world_clock"]["time_of_day"],
    )
    emit(
        events,
        snap,
        "deadline",
        "Overdue: " + (thread.get("deadline_label") or thread["summary"]),
        location=thread.get("location_id"),
        audience=thread_audience(thread, catalog),
        changes=[
            diff("status", thread["id"], "active", "escalating"),
            diff("scope", thread["id"], previous, thread["scope"]),
        ],
        cause=thread.get("cause_event_id") or cause,
    )


def _finish_plan(snap, catalog, calendar, events, proposal, result, reason, decisions):
    actor, dest = proposal["actor_id"], proposal["location_id"]
    action = proposal["action"]
    cause = proposal.get("cause_event_id")
    if not result and action == "attempt":
        result = decisions.get("plan_results", {}).get(proposal["id"])
        if not result:
            if decisions.get("defer_attempts"):
                return False
            result, reason = "blocked", "No decision was available."
    if not result and action == "meet":
        if at_location(snap, catalog, proposal["target_id"], calendar=calendar) != dest:
            result, reason = "missed", "The other party was absent."
    if not result and action in ("repair", "give", "tell"):
        try:
            # The physical effect is its own observation, separate from the private motive.
            effect = apply_operation(snap, proposal, catalog, calendar, events, plan=True, cause=cause)
            if not effect:
                result, reason = "blocked", "The required change was no longer possible."
        except (ValidationError, WorldConflict) as exc:
            result, reason = "blocked", str(exc)
    result = result or "completed"
    proposal["status"] = result
    event_id = emit(
        events,
        snap,
        "plan",
        f"{proposal['goal']}: {result}. {reason}".strip(),
        actor=actor,
        location=dest,
        audience=[f"character:{actor}"],
        cause=cause,
        changes=[diff("status", proposal["id"], "pending", result)],
    )
    thread = next((t for t in snap["consequence_threads"] if t["id"] == proposal.get("thread_id")), None)
    if thread and result == "completed" and thread["status"] != "resolved":
        prior = thread["status"]
        thread["status"] = "resolved"
        emit(
            events,
            snap,
            "deadline",
            "Resolved: " + thread["summary"],
            location=dest,
            changes=[diff("status", thread["id"], prior, "resolved")],
            audience=thread_audience(thread, catalog),
            cause=thread.get("cause_event_id") or event_id,
        )
    elif result != "completed":
        _escalate(thread, snap, events, catalog, event_id)
    return True


def _calendar_boundaries(calendar, start, end):
    # Last occurrence of each repeated observance in (start, end].
    for i, entry in enumerate(calendar.get("events") or []):
        period = entry.get("day_interval") or 1
        if type(period) is not int or period <= 0:
            continue
        spacing = period * calendar["ticks_per_day"]
        offset = ts.tick_of_phase(calendar, entry.get("phase"))
        occurrence = ((end - offset) // spacing) * spacing + offset
        if start < occurrence <= end:
            yield occurrence, str(entry.get("id") or i), entry


def advance_interval(snap, catalog, calendar, elapsed_ticks, events, decisions):
    from services.living_world_service import route_in_catalog

    if type(elapsed_ticks) is not int or elapsed_ticks < 0:
        raise ValidationError("Elapsed time must be a nonnegative number of ticks.", field="elapsed_ticks")
    wc = snap["world_clock"]
    tpd = calendar["ticks_per_day"]
    start = absolute(wc, calendar)
    end = start + elapsed_ticks
    final_day, final_tick = ts.advance_ticks(
        SimpleNamespace(calendar=calendar), day=wc["day"], tick=wc["tick"], minutes=elapsed_ticks
    )
    if final_day > 2147483647:
        raise ValidationError("This would exceed the last calendar day.", field="elapsed_ticks")
    if elapsed_ticks == 0 and not decisions.get("phase_marker"):
        return
    original_phase = wc["time_of_day"]
    closed = closed_ids(snap, catalog)
    roads = {**catalog, "closed": closed}
    queue = []
    reservations = defaultdict(list)
    travel = decisions.get("travel")
    if travel:
        # During the journey the old room cannot witness activity at the destination.
        wc["location_id"] = None
        for cid in travel["stay"]:
            place_actor(snap, catalog, cid, travel["from_id"])
        heappush(queue, (end, 0, "", "travel", travel))

    def due(plan):
        return (plan["due_day"] - 1) * tpd + plan["due_tick"]

    for plan in sorted(snap.get("npc_plans", []), key=lambda p: (due(p), p["id"]), reverse=True):
        if plan["status"] == "pending" and plan["due_tick"] < tpd:
            reservations[plan["actor_id"]].append(plan)

    def reserve(actor_id, available):
        if not reservations[actor_id]:
            return
        plan = reservations[actor_id].pop()
        deadline, key = due(plan), plan["id"]
        actor = catalog["characters"][actor_id]
        dest = plan["location_id"]
        transit = plan.get("in_transit")
        status, reason = None, ""
        origin = at_location(snap, catalog, actor_id, calendar=calendar)
        if dest in closed:
            status, reason = "blocked", "The destination is closed."
        elif transit:
            heappush(queue, (max(available, transit["arrive_at"]), 0, key, "arrive", plan))
        elif origin != dest:
            if not origin or actor.binding_scope == "location" or actor.cast_tier == "role":
                status, reason = "blocked", "No available journey from the current post."
            else:
                route = route_in_catalog(roads, origin, dest)
                depart = deadline - route["travel_ticks"]
                if not route["reachable"]:
                    status, reason = "blocked", "There is no open route."
                elif depart < available:
                    status, reason = "missed", "There was not enough time to travel."
                else:
                    heappush(queue, (depart, 0, key, "depart", plan))
                    heappush(queue, (deadline, 0, key, "arrive", plan))
        elif deadline < available and plan["action"] != "attempt":
            status, reason = "missed", "The deadline has passed."
        heappush(queue, (max(deadline, available), 1, key, "plan", (plan, status, reason)))

    for actor_id in reservations:
        reserve(actor_id, start)
    for thread in snap["consequence_threads"]:
        status = thread_deadline_status(thread, current_day=final_day, current_tick=final_tick, ticks_per_day=tpd)
        if status and status["overdue"] and thread["status"] == "active":
            heappush(queue, (max(start, end + status["remaining_minutes"]), 2, thread["id"], "deadline", thread))
    for occurrence, key, entry in _calendar_boundaries(calendar, start, end):
        heappush(queue, (occurrence, 3, key, "calendar", entry))
    # Schedule changes are expectations, not invitations to witness other people's secrets.
    # Fold recurring movement into a single report per actor, never move a confirmed escort.
    for cid, actor in catalog["characters"].items():
        if cid in reservations or cid in snap["scene_character_ids"] or not actor.schedule:
            continue
        old = at_location(snap, catalog, cid, calendar=calendar)
        new = at_location(snap, catalog, cid, calendar=calendar, tick=final_tick)
        if old and new and old != new and new not in closed:
            heappush(queue, (end, 0, cid, "schedule", (cid, old, new)))

    def move_clock(to):
        day_index, tick = divmod(to, tpd)
        wc.update(day=day_index + 1, tick=tick, time_of_day=ts.phase_at_tick(calendar, tick))

    while queue and queue[0][0] <= end:
        tick, _, _, event, data = heappop(queue)
        move_clock(tick)
        if event == "deadline":
            _escalate(data, snap, events, catalog)
        elif event == "calendar":
            emit(events, snap, "place", data["name"], audience=["public"])
        elif event == "schedule":
            cid, old, new = data
            emit(
                events,
                snap,
                "movement",
                f"{catalog['characters'][cid].name} is expected at {catalog['locations'][new].name}.",
                actor=cid,
                location=new,
                changes=[diff("scheduled_place", cid, old, new)],
                audience=[f"character:{cid}"],
            )
        elif event == "plan":
            plan, status, reason = data
            if status and plan.pop("in_transit", None):
                place_actor(snap, catalog, plan["actor_id"], None)
            if _finish_plan(snap, catalog, calendar, events, plan, status, reason, decisions):
                reserve(plan["actor_id"], tick)
        elif event == "travel":
            dest = catalog["locations"][data["destination"]]
            wc.update(location_id=dest.id, location=dest.name)
            wc.pop("sub_location", None)
            for cid in list(snap["scene_character_ids"]):
                place_actor(snap, catalog, cid, dest.id, present=True, activity="Accompanying")
            changes = [diff("location_id", "persona", data["from_id"], dest.id)]
            changes.extend(diff("presence", cid, True, False) for cid in data["stay"])
            emit(
                events,
                snap,
                "movement",
                f"You arrive at {dest.name}.",
                actor="persona",
                location=dest.id,
                changes=changes,
                audience=audience_at(snap, catalog, dest.id, "persona"),
            )
            for obj in snap["objects"]:
                if obj["holder"] == f"location:{dest.id}" and obj["condition"] != "intact":
                    emit(
                        events,
                        snap,
                        "knowledge",
                        f"{obj['name']} is {obj['condition']}.",
                        actor="persona",
                        location=dest.id,
                        audience=audience_at(snap, catalog, dest.id, "persona"),
                    )
        else:
            cid, dest = data["actor_id"], data["location_id"]
            who = catalog["characters"][cid].name
            if event == "depart":
                origin = at_location(snap, catalog, cid, calendar=calendar)
                audience = audience_at(snap, catalog, origin, cid)
                data["in_transit"] = {"depart_at": tick, "arrive_at": due(data)}
                place_actor(snap, catalog, cid, None, activity="Travelling")
                emit(
                    events,
                    snap,
                    "movement",
                    f"{who} leaves.",
                    actor=cid,
                    location=origin,
                    audience=audience,
                    changes=[diff("location_id", cid, origin, None)],
                    cause=data.get("cause_event_id"),
                )
            else:
                data.pop("in_transit", None)
                place_actor(snap, catalog, cid, dest, present=wc.get("location_id") == dest)
                emit(
                    events,
                    snap,
                    "movement",
                    f"{who} arrives.",
                    actor=cid,
                    location=dest,
                    audience=audience_at(snap, catalog, dest, cid),
                    changes=[diff("location_id", cid, None, dest)],
                    cause=data.get("cause_event_id"),
                )
    move_clock(end)
    if original_phase != wc["time_of_day"] or start // tpd != end // tpd or decisions.get("phase_marker"):
        snap["scene_extras"] = []
