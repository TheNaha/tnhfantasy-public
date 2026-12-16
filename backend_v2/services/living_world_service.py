"""Living World Service — NPC daily schedules, location graph travel, and presence resolution.

Turns a World from a static folder into a spatial, time-aware simulation:
- `resolve_present_characters`: determines which characters are currently at a
  given location at a given `(tick / phase)` based on their `Character.schedule`
  and any explicit `state_snapshot["npc_whereabouts"]` overrides.
- `compute_travel_path`: Dijkstra shortest-path across `WorldEdge(relation_type="connects_to")`
  edges using `edge_metadata["travel_ticks"]` (defaulting to 30 ticks when unset).
- `execute_world_travel`: moves a Timeline (Chat or Story) to a destination
  Location, advances `world_clock` by the route's travel ticks, appends a sealed
  `travel` TimelineCommit (plus any phase-crossing `world_tick` commits), and
  returns the updated clock + characters present at the destination.
"""

from __future__ import annotations

import copy
import heapq
from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, select

from core.entities import Character, Chat, Location, Story, Timeline, World, WorldEdge
from core.exceptions import NotFoundError, ValidationError
from services import timeline_service
from services.updater_service import snapshot_copy

DEFAULT_TRAVEL_TICKS = 30
CONNECTS_TO_RELATION = "connects_to"


def _tick_in_schedule_entry(entry: dict[str, Any], tick: int, phase_name: str, cal: dict[str, Any]) -> bool:
    """True when `tick` (or `phase_name`) falls inside a schedule slot."""
    if not isinstance(entry, dict):
        return False
    slot_phase = entry.get("phase")
    if isinstance(slot_phase, str) and slot_phase.strip():
        if slot_phase.strip().lower() == phase_name.strip().lower():
            return True

    start_tick = entry.get("start_tick")
    end_tick = entry.get("end_tick")
    if isinstance(start_tick, int) and isinstance(end_tick, int):
        ticks_per_day = max(1, int(cal.get("ticks_per_day") or 1440))
        t = tick % ticks_per_day
        s = start_tick % ticks_per_day
        e = end_tick % ticks_per_day
        if s == e:
            return True
        if s < e:
            return s <= t < e
        # Overnight wrap (e.g. 1200 -> 360)
        return t >= s or t < e
    return False


def _match_location_for_slot(
    entry: dict[str, Any],
    loc_by_id: dict[str, Location],
    loc_by_name: dict[str, Location],
) -> Location | None:
    loc_id = entry.get("location_id")
    if isinstance(loc_id, str) and loc_id in loc_by_id:
        return loc_by_id[loc_id]
    loc_name = entry.get("location_name") or entry.get("location")
    if isinstance(loc_name, str) and loc_name.strip():
        found = loc_by_name.get(loc_name.strip().lower())
        if found is not None:
            return found
    return None


def resolve_world_presence(
    session: Session,
    world_id: str,
    *,
    tick: int | None = None,
    phase: str | None = None,
    state_snapshot: dict[str, Any] | None = None,
    characters: list[Character] | None = None,
    locations: list[Location] | None = None,
) -> dict[str, Any]:
    """Resolve where every character in `world_id` is at the given time."""
    world = session.get(World, world_id)
    if not world:
        raise NotFoundError("World", world_id)
    cal = timeline_service.resolve_calendar(world)
    if tick is not None:
        resolved_tick = max(0, min(int(tick), cal["ticks_per_day"] - 1))
        resolved_phase = timeline_service.phase_at_tick(cal, resolved_tick)
    elif phase:
        resolved_phase = timeline_service.snap_phase(world, phase)
        resolved_tick = timeline_service.tick_of_phase(cal, resolved_phase)
    else:
        resolved_phase = timeline_service.phase_names(cal)[0]
        resolved_tick = timeline_service.tick_of_phase(cal, resolved_phase)

    # Preload params (AK-6): the dashboard already loaded both lists for the
    # same world; re-querying them here (and again in the overlay) tripled
    # the request's row materialisation.
    locations = list(locations) if locations is not None else list(
        session.exec(select(Location).where(Location.world_id == world_id)).all()
    )
    characters = list(characters) if characters is not None else list(
        session.exec(select(Character).where(Character.world_id == world_id)).all()
    )

    loc_by_id = {loc.id: loc for loc in locations}
    loc_by_name = {loc.name.strip().lower(): loc for loc in locations if loc.name}
    from services.timeline_state import effective_character_schedule, extract_whereabouts_map

    overrides = extract_whereabouts_map(state_snapshot)

    by_location: dict[str, list[dict[str, Any]]] = {loc.id: [] for loc in locations}
    roaming: list[dict[str, Any]] = []

    for char in characters:
        matched_loc: Location | None = None
        activity: str = ""
        source = "default"

        # 1. Explicit live state_snapshot whereabouts override wins (supports both str and dict shapes)
        ov = overrides.get((char.name or "").strip().lower())
        if ov:
            ov_loc = str(ov.get("location") or ov.get("station") or "").strip()
            if ov_loc:
                matched_loc = loc_by_name.get(ov_loc.lower())
                activity = str(ov.get("activity") or "Present (live scene)").strip()
                source = "override"

        # 2. Schedule match for the requested tick/phase (with per-timeline routine overrides)
        if matched_loc is None:
            eff_sched, has_sched_override = effective_character_schedule(
                char.name or "", getattr(char, "schedule", None), state_snapshot
            )
            for slot in eff_sched:
                if _tick_in_schedule_entry(slot, resolved_tick, resolved_phase, cal):
                    matched_loc = _match_location_for_slot(slot, loc_by_id, loc_by_name)
                    activity = str(slot.get("activity") or "").strip()
                    source = "schedule_override" if (has_sched_override and slot.get("overridden")) else "schedule"
                    if matched_loc is not None:
                        break

        # 3. Fallback to Character.default_location
        if matched_loc is None and char.default_location:
            matched_loc = loc_by_name.get(char.default_location.strip().lower())
            source = "default_location"

        card = {
            "character_id": char.id,
            "name": char.name,
            "avatar_path": char.avatar_path,
            "presence_kind": getattr(char, "presence_kind", "person") or "person",
            "activity": activity or f"At {matched_loc.name}" if matched_loc else "Roaming",
            "source": source,
            "location_id": matched_loc.id if matched_loc else None,
            "location_name": matched_loc.name if matched_loc else (char.default_location or None),
        }
        if matched_loc is not None:
            by_location[matched_loc.id].append(card)
        else:
            roaming.append(card)

    return {
        "world_id": world_id,
        "tick": resolved_tick,
        "phase": resolved_phase,
        "by_location": by_location,
        "roaming": roaming,
    }


def resolve_present_characters(
    session: Session,
    world_id: str,
    location_id: str | None,
    *,
    tick: int | None = None,
    phase: str | None = None,
    state_snapshot: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return characters currently present at `location_id` at `(tick / phase)`."""
    if not world_id or not location_id:
        return []
    presence = resolve_world_presence(
        session,
        world_id,
        tick=tick,
        phase=phase,
        state_snapshot=state_snapshot,
    )
    return presence["by_location"].get(location_id, [])


def compute_travel_path(
    session: Session,
    world_id: str,
    from_location_id: str,
    to_location_id: str,
) -> dict[str, Any]:
    """Shortest travel path between two locations in `world_id` via Dijkstra.

    Reads `WorldEdge(relation_type="connects_to")` edges bidirectionally unless
    `edge_metadata["one_way"]` is True. Returns `{reachable, path, travel_ticks, hops}`.
    """
    if from_location_id == to_location_id:
        loc = session.get(Location, to_location_id)
        return {
            "reachable": True,
            "path": [{"location_id": to_location_id, "name": loc.name if loc else to_location_id}],
            "travel_ticks": 0,
            "hops": 0,
        }

    locations = list(session.exec(select(Location).where(Location.world_id == world_id)).all())
    loc_map = {loc.id: loc for loc in locations}
    if from_location_id not in loc_map:
        raise NotFoundError("Location", from_location_id)
    if to_location_id not in loc_map:
        raise NotFoundError("Location", to_location_id)

    edges = list(
        session.exec(
            select(WorldEdge).where(
                WorldEdge.source_entity_type == "location",
                WorldEdge.target_entity_type == "location",
                WorldEdge.relation_type == CONNECTS_TO_RELATION,
            )
        ).all()
    )

    adj: dict[str, list[tuple[str, int, str]]] = {lid: [] for lid in loc_map}
    for edge in edges:
        src = edge.source_entity_id
        dst = edge.target_entity_id
        if src not in loc_map or dst not in loc_map:
            continue
        meta = edge.edge_metadata if isinstance(edge.edge_metadata, dict) else {}
        try:
            cost = max(1, int(meta.get("travel_ticks") or DEFAULT_TRAVEL_TICKS))
        except (TypeError, ValueError, OverflowError):
            cost = DEFAULT_TRAVEL_TICKS
        label = edge.label or meta.get("terrain") or "path"
        adj[src].append((dst, cost, label))
        if not meta.get("one_way"):
            adj[dst].append((src, cost, label))

    dist: dict[str, int] = {from_location_id: 0}
    prev: dict[str, tuple[str, int, str]] = {}
    heap: list[tuple[int, str]] = [(0, from_location_id)]

    while heap:
        cur_cost, u = heapq.heappop(heap)
        if cur_cost > dist.get(u, 10**9):
            continue
        if u == to_location_id:
            break
        for v, w, label in adj.get(u, []):
            nc = cur_cost + w
            if nc < dist.get(v, 10**9):
                dist[v] = nc
                prev[v] = (u, w, label)
                heapq.heappush(heap, (nc, v))

    if to_location_id not in dist:
        # Unconnected fallback: direct travel costs a flat 45 ticks so players
        # are never soft-locked when a world lacks explicit road edges.
        return {
            "reachable": False,
            "path": [
                {"location_id": from_location_id, "name": loc_map[from_location_id].name},
                {"location_id": to_location_id, "name": loc_map[to_location_id].name, "ticks": 45, "via": "direct"},
            ],
            "travel_ticks": 45,
            "hops": 1,
        }

    chain: list[dict[str, Any]] = []
    cur = to_location_id
    while cur != from_location_id:
        p_id, w, label = prev[cur]
        chain.append({"location_id": cur, "name": loc_map[cur].name, "ticks": w, "via": label})
        cur = p_id
    chain.append({"location_id": from_location_id, "name": loc_map[from_location_id].name, "ticks": 0})
    chain.reverse()

    return {
        "reachable": True,
        "path": chain,
        "travel_ticks": dist[to_location_id],
        "hops": len(chain) - 1,
    }


def execute_world_travel(
    session: Session,
    timeline: Timeline,
    *,
    destination_location_id: str,
) -> dict[str, Any]:
    """Travel along the location graph, advancing the timeline's world_clock & commits.

    Idempotent at the tip: travelling to the location the timeline already
    sits at (HEAD == tip) returns the existing state — no new commit, no
    clock advance, no chronology entry. A double POST, a retried request,
    or a click on the already-active location must not manufacture a
    second travel. The route also honours `Idempotency-Key` via the shared
    request_dedup window, but that window is seconds long and per-process;
    this semantic check is the durable guard.
    """
    world = session.get(World, timeline.world_id)
    if not world:
        raise NotFoundError("World", timeline.world_id)
    dest = session.get(Location, destination_location_id)
    if not dest:
        raise NotFoundError("Location", destination_location_id)
    if dest.world_id and dest.world_id != timeline.world_id:
        raise ValidationError("Destination location belongs to a different world.")

    head = timeline_service.head_commit(session, timeline)
    tip = timeline_service.tip_commit(session, timeline)
    if head is not None and tip is not None and head.id != tip.id:
        raise ValidationError("Timeline is rewound (HEAD is behind tip); rewind to tip or fork before traveling.")

    owner_chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    owner_story = session.get(Story, timeline.story_id) if timeline.story_id else None
    owner = owner_chat or owner_story

    raw_snap = getattr(owner, "state_snapshot", None) if owner else None
    snap = snapshot_copy(raw_snap)
    clock = snap.get("world_clock") if isinstance(snap.get("world_clock"), dict) else {}

    cal = timeline_service.resolve_calendar(world)
    # coerce_int, not int(): clock["day"] comes from a client-writable
    # snapshot, so int(inf)/int("x") must not abort travel (audit B-5).
    from services.updater_service import coerce_int

    cur_day = coerce_int(clock.get("day") or (head.clock_day if head else None) or timeline.start_day or 1, 1)
    if isinstance(clock.get("tick"), int):
        cur_tick = clock["tick"]
    elif head and isinstance(head.clock_tick, int):
        cur_tick = head.clock_tick
    elif isinstance(timeline.start_tick, int):
        cur_tick = timeline.start_tick
    else:
        cur_tick = timeline_service.tick_of_phase(cal, clock.get("time_of_day") or timeline.start_phase)
    prev_phase = timeline_service.phase_at_tick(cal, cur_tick)

    from_loc_id = (
        (owner_chat.location_id if owner_chat else None)
        or (head.clock_location_id if head else None)
        or timeline.start_location_id
    )
    if from_loc_id == destination_location_id:
        present = resolve_present_characters(
            session,
            timeline.world_id,
            dest.id,
            tick=cur_tick,
            phase=prev_phase,
            state_snapshot=snap,
        )
        return {
            "timeline_id": timeline.id,
            "commit_id": head.id if head else None,
            "already_there": True,
            "destination": {"id": dest.id, "name": dest.name, "image_path": dest.image_path},
            "route": {
                "reachable": True,
                "path": [{"location_id": dest.id, "name": dest.name}],
                "travel_ticks": 0,
                "hops": 0,
            },
            "clock": {
                "day": cur_day,
                "tick": cur_tick,
                "phase": prev_phase,
                "formatted": timeline_service.format_clock_tick(world, cur_day, cur_tick),
            },
            "present_characters": present,
        }

    if from_loc_id and session.get(Location, from_loc_id) is not None:
        route = compute_travel_path(session, timeline.world_id, from_loc_id, destination_location_id)
    else:
        route = {
            "reachable": True,
            "path": [{"location_id": dest.id, "name": dest.name, "ticks": DEFAULT_TRAVEL_TICKS}],
            "travel_ticks": DEFAULT_TRAVEL_TICKS,
            "hops": 1,
        }
    travel_ticks = int(route["travel_ticks"])
    new_day, new_tick = timeline_service.advance_ticks(world, day=cur_day, tick=cur_tick, minutes=travel_ticks)
    new_phase = timeline_service.phase_at_tick(cal, new_tick)
    formatted_clock = timeline_service.format_clock_tick(world, new_day, new_tick)

    now = datetime.now(timezone.utc)
    clock["day"] = new_day
    clock["tick"] = new_tick
    clock["time_of_day"] = new_phase
    clock["location"] = dest.name
    chrono = list(clock.get("chronology_log") or [])
    chrono.append(
        {
            "day": new_day,
            "tick": new_tick,
            "time": new_phase,
            "location": dest.name,
            "event": f"Traveled to {dest.name} ({travel_ticks} ticks).",
            "timestamp": now.isoformat(),
        }
    )
    clock["chronology_log"] = chrono[-50:]
    snap["world_clock"] = clock

    if owner_chat is not None:
        owner_chat.location_id = dest.id
        owner_chat.story_location = dest.name
        owner_chat.story_time = formatted_clock
        owner_chat.state_snapshot = snap
        owner_chat.updated_at = now
        session.add(owner_chat)
    elif owner_story is not None:
        owner_story.state_snapshot = snap
        existing_locs = list(owner_story.location_ids or [])
        if dest.id not in existing_locs:
            owner_story.location_ids = [dest.id] + existing_locs
        owner_story.updated_at = now
        session.add(owner_story)

    commit_snap = (
        copy.deepcopy(snap)
        if owner_chat is not None
        else {"memory": getattr(owner_story, "memory", None), "state_snapshot": copy.deepcopy(snap)}
    )
    travel_commit = timeline_service.append_commit(
        session,
        timeline,
        kind="travel",
        snapshot_after=commit_snap,
        clock_day=new_day,
        clock_phase=new_phase,
        clock_tick=new_tick,
        clock_location_id=dest.id,
        clock_location_label=dest.name,
        summary=f"Traveled to {dest.name} ({travel_ticks}m)",
        sealed=True,
    )

    # Emit a world_tick commit if travel crossed into a configured tick_phase
    crossed_tick_phase = new_phase != prev_phase and new_phase in timeline_service.tick_phases_for(world)
    if crossed_tick_phase:
        timeline_service.append_commit(
            session,
            timeline,
            kind="world_tick",
            snapshot_after=copy.deepcopy(commit_snap),
            clock_day=new_day,
            clock_phase=new_phase,
            clock_tick=new_tick,
            clock_location_id=dest.id,
            clock_location_label=dest.name,
            summary=f"Phase crossing during travel: {new_phase}",
            sealed=True,
        )

    session.commit()

    # Auto-schedule lightweight off-screen NPC simulation when travel crosses a
    # configured tick phase (respects `ai.autoWorldTicks`, tracked background task).
    auto_tick_scheduled = False
    if crossed_tick_phase:
        auto_tick_scheduled = schedule_auto_world_tick(
            world_id=timeline.world_id,
            timeline_id=timeline.id,
            active_chat_id=owner_chat.id if owner_chat is not None else None,
            time_advance_label=f"Travel to {dest.name} ({new_phase})",
        )

    present = resolve_present_characters(
        session,
        timeline.world_id,
        dest.id,
        tick=new_tick,
        phase=new_phase,
        state_snapshot=snap,
    )
    return {
        "timeline_id": timeline.id,
        "commit_id": travel_commit.id,
        "destination": {"id": dest.id, "name": dest.name, "image_path": dest.image_path},
        "route": route,
        "clock": {
            "day": new_day,
            "tick": new_tick,
            "phase": new_phase,
            "formatted": formatted_clock,
        },
        "present_characters": present,
        "crossed_tick_phase": crossed_tick_phase,
        "auto_tick_scheduled": auto_tick_scheduled,
    }


def schedule_auto_world_tick(
    *,
    world_id: str,
    timeline_id: str | None = None,
    active_chat_id: str | None = None,
    time_advance_label: str = "+1 Phase",
) -> bool:
    """Schedule a tracked async off-screen world tick if an event loop is running and auto ticks are enabled."""
    import asyncio
    import config as app_config

    try:
        ai_cfg = (app_config.get_config() or {}).get("ai") or {}
        if not bool(ai_cfg.get("autoWorldTicks", True)):
            return False
    except Exception:
        return False

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # Sync caller / unit test without an event loop — skip background dispatch cleanly.
        return False

    from infrastructure.background_tasks import start_background_task

    async def _run_tick() -> None:
        from infrastructure.database import get_session_sync
        from services.world_onboarding_service import run_world_tick

        with get_session_sync() as bg_session:
            await run_world_tick(
                bg_session,
                world_id=world_id,
                time_advance_label=time_advance_label,
                active_chat_id=active_chat_id,
                timeline_id=timeline_id,
            )

    start_background_task(
        _run_tick(),
        task_name=f"auto_world_tick:{world_id[:8]}:{timeline_id[:8] if timeline_id else 'world'}",
        timeout=90.0,
    )
    return True
