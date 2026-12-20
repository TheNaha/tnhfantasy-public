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
from infrastructure.logging import get_logger

logger = get_logger("living_world_service")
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
    from services.chat_utils import (
        effective_binding_scope,
        effective_cast_tier,
        is_interface_or_object_presence,
        is_setting_presence,
    )
    from services.timeline_state import effective_character_schedule, extract_whereabouts_map

    overrides = extract_whereabouts_map(state_snapshot)

    by_location: dict[str, list[dict[str, Any]]] = {loc.id: [] for loc in locations}
    roaming: list[dict[str, Any]] = []
    user_bound_interfaces: list[dict[str, Any]] = []

    for char in characters:
        pk = getattr(char, "presence_kind", None) or "person"
        tier = effective_cast_tier(char)
        scope = effective_binding_scope(char)
        role_fn = getattr(char, "role_function", None)

        # World-bible / setting cards are the Narrator's setting layer, never a person standing in a room.
        if is_setting_presence(pk):
            continue

        # User-bound interfaces/objects (e.g., Command Line) follow {{user}} everywhere.
        if is_interface_or_object_presence(pk) and scope == "user":
            user_bound_interfaces.append(
                {
                    "character_id": char.id,
                    "name": char.name,
                    "avatar_path": char.avatar_path,
                    "presence_kind": pk,
                    "cast_tier": tier,
                    "binding_scope": scope,
                    "role_function": role_fn or getattr(char, "summary", None),
                    "activity": role_fn or "Bound to your persona",
                    "source": "user_bound",
                }
            )
            continue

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

        # 2. Schedule match for the requested tick/phase (Tier 1 role NPCs stay pinned unless overridden)
        if matched_loc is None and tier != "role" and scope != "location":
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

        # 3. Fallback to Character.default_location (primary placement for Tier 1 Role NPCs)
        if matched_loc is None and char.default_location:
            matched_loc = loc_by_name.get(char.default_location.strip().lower())
            source = "pinned_role" if tier == "role" else "default_location"

        _is_non_living = pk in ("entity", "interface", "object", "place", "setting")
        card = {
            "character_id": char.id,
            "name": char.name,
            "avatar_path": char.avatar_path,
            "presence_kind": pk,
            "cast_tier": tier,
            "binding_scope": scope,
            "role_function": role_fn,
            "activity": (
                activity
                or role_fn
                or (f"At {matched_loc.name}" if matched_loc else ("Stationary" if _is_non_living else "Roaming"))
            ),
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
        "user_bound_interfaces": user_bound_interfaces,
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
    accompany_character_ids: list[str] | None = None,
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
    accompanied_characters: list[dict[str, str]] = []
    if accompany_character_ids:
        wb = dict(snap.get("npc_whereabouts") or {}) if isinstance(snap.get("npc_whereabouts"), dict) else {}
        seen_accompany: set[str] = set()
        for cid in accompany_character_ids:
            if not cid or cid in seen_accompany:
                continue
            seen_accompany.add(cid)
            comp = session.get(Character, cid)
            if comp is None or (comp.world_id and comp.world_id != timeline.world_id):
                continue
            _pk = (getattr(comp, "presence_kind", None) or "").strip().lower()
            if _pk in ("entity", "interface", "object", "place", "setting"):
                continue
            wb[comp.name] = {
                "location": dest.name,
                "activity": f"Traveling to {dest.name}",
                "day": new_day,
                "tick": new_tick,
            }
            accompanied_characters.append({"id": comp.id, "name": comp.name})
        if accompanied_characters:
            snap["npc_whereabouts"] = wb

    companion_suffix = (
        f" with {', '.join(c['name'] for c in accompanied_characters)}" if accompanied_characters else ""
    )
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
            "event": f"Traveled to {dest.name}{companion_suffix} ({travel_ticks} ticks).",
            "timestamp": now.isoformat(),
        }
    )
    clock["chronology_log"] = chrono[-50:]
    snap["world_clock"] = clock
    # Tier 0 transient extras belong to the previous scene and fade automatically on travel.
    if snap.get("scene_extras"):
        snap["scene_extras"] = []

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
        "accompanied_characters": accompanied_characters,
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


async def run_world_pulse(
    session: Session,
    timeline: Timeline,
    *,
    minutes_elapsed: int = 60,
    target_phase: str | None = None,
    reason: str = "Time passes",
    use_llm: bool = True,
) -> dict[str, Any]:
    """Advance time on a unified World Run and simulate off-screen life ("World Pulse").

    - Advances `world_clock` by `minutes_elapsed` (or jumps to `target_phase`).
    - Clears ephemeral Tier 0 `scene_extras` when a phase boundary is crossed.
    - Re-resolves NPC presence along daily schedules at the new tick/phase.
    - Evolves 1-2 active Consequence Threads (via fast `util` LLM pass when available,
      falling back deterministically) and emits a diegetic `"Meanwhile..."` chronicle
      message + sealed `world_pulse` TimelineCommit so the entire pulse is rewindable.
    """
    from core.entities import Message, MessageKind, MessageRole
    from services.timeline_state import merge_state_deltas, normalize_consequence_threads

    world = session.get(World, timeline.world_id)
    if not world:
        raise NotFoundError("World", timeline.world_id)
    cal = timeline_service.resolve_calendar(world)

    owner_chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    owner_story = session.get(Story, timeline.story_id) if timeline.story_id else None
    if owner_chat is None and owner_story is None:
        raise ValidationError("Timeline has no owning Chat or Story")

    if owner_chat is not None:
        snap = snapshot_copy(owner_chat.state_snapshot)
    else:
        snap = snapshot_copy(getattr(owner_story, "state_snapshot", None))

    clock = dict(snap.get("world_clock") or {})
    cur_day = max(1, int(clock.get("day") or timeline.start_day or 1))
    prev_phase = str(clock.get("time_of_day") or timeline.start_phase or timeline_service.phase_names(cal)[0])
    cur_tick = (
        int(clock["tick"])
        if isinstance(clock.get("tick"), int)
        else timeline_service.tick_of_phase(cal, prev_phase)
    )

    clean_mins = max(0, min(int(minutes_elapsed or 0), 1440 * 7))
    if target_phase and target_phase.strip():
        snapped = timeline_service.snap_phase(world, target_phase.strip())
        target_tick = timeline_service.tick_of_phase(cal, snapped)
        ticks_per_day = int(cal.get("ticks_per_day") or 1440)
        if target_tick <= cur_tick:
            clean_mins = (ticks_per_day - cur_tick) + target_tick
        else:
            clean_mins = target_tick - cur_tick

    if clean_mins > 0:
        new_day, new_tick = timeline_service.advance_ticks(world, day=cur_day, tick=cur_tick, minutes=clean_mins)
    else:
        new_day, new_tick = cur_day, cur_tick
    new_phase = timeline_service.phase_at_tick(cal, new_tick)
    formatted_clock = timeline_service.format_clock_tick(world, new_day, new_tick)
    crossed_phase = new_phase != prev_phase or new_day != cur_day

    now = datetime.now(timezone.utc)
    clock["day"] = new_day
    clock["tick"] = new_tick
    clock["time_of_day"] = new_phase
    cur_loc_name = (
        (owner_chat.story_location if owner_chat else None)
        or clock.get("location")
        or timeline.start_location_label
        or "Scene"
    )
    clock["location"] = cur_loc_name
    snap["world_clock"] = clock

    # Clear ephemeral Tier 0 scene extras on phase/day crossing
    if crossed_phase and snap.get("scene_extras"):
        snap["scene_extras"] = []

    presence = resolve_world_presence(
        session,
        timeline.world_id,
        tick=new_tick,
        phase=new_phase,
        state_snapshot=snap,
    )
    cur_loc_id = owner_chat.location_id if owner_chat else timeline.start_location_id
    present_here = presence["by_location"].get(cur_loc_id, []) if cur_loc_id else []

    from services.timeline_state import thread_deadline_status

    tpd = int(cal.get("ticks_per_day") or 1440)
    active_threads = [t for t in normalize_consequence_threads(snap) if t.get("status") != "resolved"]
    overdue_updates: list[dict[str, Any]] = []
    for t in active_threads:
        dl = thread_deadline_status(t, current_day=new_day, current_tick=new_tick, ticks_per_day=tpd)
        if dl and dl["overdue"] and t.get("status") == "active":
            next_scope = (
                "faction"
                if t.get("scope") == "local"
                else ("world" if t.get("scope") == "faction" else t.get("scope", "local"))
            )
            overdue_updates.append({**t, "status": "escalating", "scope": next_scope})
    if overdue_updates:
        snap = merge_state_deltas(
            snap,
            {"consequence_threads": overdue_updates},
            day=new_day,
            phase=new_phase,
        )
        active_threads = [t for t in normalize_consequence_threads(snap) if t.get("status") != "resolved"]

    chronicle_text = ""
    thread_updates: list[dict[str, Any]] = []

    if use_llm and (active_threads or crossed_phase):
        try:
            import config as app_config
            from pydantic import BaseModel, Field as PydField
            from services.structured_llm import run_structured_json

            class _PulseThreadUpdate(BaseModel):
                id: str = ""
                summary: str
                scope: str = "local"
                status: str = "active"
                due_day: int | None = None
                due_tick: int | None = None
                deadline_label: str | None = None

            class _PulseResult(BaseModel):
                meanwhile: str = ""
                thread_updates: list[_PulseThreadUpdate] = PydField(default_factory=list)

            prompt_blocks = app_config.get_system_prompt_blocks() or {}
            sys_prompt = str(prompt_blocks.get("world_pulse") or "").strip() or (
                "You are the World Pulse simulator for a persistent living world. "
                "Advance at most 1-2 off-screen developments grounded strictly in established facts "
                "and active Consequence Threads. Return JSON with `meanwhile` (1-2 vivid sentences in "
                "present tense) and `thread_updates`. Never speak or act for the player."
            )
            cast_lines = []
            for loc_id, cards in (presence.get("by_location") or {}).items():
                if cards:
                    loc_label = cards[0].get("location_name") or loc_id
                    names = ", ".join(f"{c['name']} ({c.get('activity', '')})" for c in cards[:4])
                    cast_lines.append(f"- {loc_label}: {names}")
            thread_lines = []
            for t in active_threads[:6]:
                dl = thread_deadline_status(t, current_day=new_day, current_tick=new_tick, ticks_per_day=tpd)
                dl_tag = ""
                if dl:
                    dl_tag = " [OVERDUE]" if dl["overdue"] else f" [due in {dl['remaining_minutes']}m]"
                thread_lines.append(f"- [{t['id']}] ({t['scope']}, {t['status']}){dl_tag} {t['summary']}")
            user_prompt = (
                f"World: {world.name}\n"
                f"Reason: {reason}\n"
                f"Elapsed: {clean_mins} minutes → {formatted_clock} (was Day {cur_day} {prev_phase})\n"
                f"Current player location: {cur_loc_name}\n"
                "Off-screen cast positions:\n" + ("\n".join(cast_lines[:8]) or "(none)") + "\n"
                "Active consequence threads:\n" + ("\n".join(thread_lines) or "(none)") + "\n"
                "Return strict JSON matching the schema."
            )
            parsed = await run_structured_json(
                session=session,
                schema_model=_PulseResult,
                system_prompt=sys_prompt,
                user_content=user_prompt,
                temperature=0.4,
                timeout=30.0,
            )
            if parsed is not None:
                chronicle_text = (parsed.meanwhile or "").strip()
                thread_updates = [u.model_dump(exclude_none=True) for u in (parsed.thread_updates or [])[:3]]
        except Exception as exc:
            logger.warning("world_pulse_llm_failed", timeline_id=timeline.id, error=str(exc))
            chronicle_text = ""

    if not chronicle_text:
        present_names = [
            c["name"]
            for c in present_here
            if str(c.get("presence_kind") or "").strip().lower()
            not in ("entity", "interface", "object", "place", "setting")
        ][:3]
        clean_reason = reason.rstrip(".… ").strip()
        parts = [f"{formatted_clock} — {clean_reason}."]
        if present_names:
            parts.append(f"At {cur_loc_name}: {', '.join(present_names)}.")
        # Never broadcast private witness-scoped secrets into narrator chat history,
        # and avoid copy-pasting the exact same unchanged summary on every pulse.
        public_threads = [
            t for t in active_threads
            if t.get("scope") == "world" or not (t.get("witnesses") or [])
        ]
        recent_pulse_texts = ""
        if owner_chat is not None:
            _recent_pms = session.exec(
                select(Message)
                .where(Message.chat_id == owner_chat.id, Message.kind == MessageKind.NARRATOR)
                .order_by(Message.created_at.desc())
                .limit(10)
            ).all()
            recent_pulse_texts = "\n".join(str(pm.content or "") for pm in _recent_pms)
        if overdue_updates:
            pub_overdue = [t for t in overdue_updates if t.get("scope") == "world" or not (t.get("witnesses") or [])]
            if pub_overdue:
                parts.append(f"Escalated: {pub_overdue[0]['summary']}")
        elif public_threads and public_threads[0]["summary"] not in recent_pulse_texts:
            parts.append(f"Ripples continue from: {public_threads[0]['summary']}")
        chronicle_text = " ".join(parts)

    if thread_updates:
        snap = merge_state_deltas(
            snap,
            {"consequence_threads": thread_updates},
            day=new_day,
            phase=new_phase,
        )

    def _trim_chrono(text: str, limit: int = 220) -> str:
        cleaned = " ".join((text or "").split())
        if len(cleaned) <= limit:
            return cleaned
        cut = cleaned[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-—.")
        return f"{cut}…" if cut else cleaned[:limit]

    # Calendar-driven recurring world events (market days, storms, inspections, festivals)
    triggered_events: list[dict[str, Any]] = []
    cal_events = (cal.get("events") if isinstance(cal, dict) else None) or (
        (world.calendar or {}).get("events") if isinstance(world.calendar, dict) else None
    )
    if isinstance(cal_events, list) and cal_events and (new_day != cur_day or crossed_phase):
        existing_threads = list(normalize_consequence_threads(snap))
        seen_tids = {str(t.get("id") or "").lower() for t in existing_threads}
        for ev in cal_events:
            if not isinstance(ev, dict) or not ev.get("name"):
                continue
            ev_interval = int(ev.get("day_interval") or 0) if str(ev.get("day_interval") or "").isdigit() else 0
            ev_phase = str(ev.get("phase") or "").strip().lower()
            day_match = ev_interval > 0 and (new_day % ev_interval == 0) and (new_day != cur_day or crossed_phase)
            phase_match = bool(ev_phase) and ev_phase == str(new_phase or "").strip().lower() and crossed_phase
            if not (day_match or (not ev_interval and phase_match)):
                continue
            if ev_phase and ev_phase != str(new_phase or "").strip().lower():
                continue
            tid = f"cal_{str(ev.get('id') or ev['name'])[:28].lower().replace(' ', '_')}_d{new_day}"
            if tid in seen_tids:
                continue
            seen_tids.add(tid)
            ev_rec = {
                "id": tid,
                "summary": f"{ev['name']}: {ev.get('summary') or 'Recurring world event underway.'}"[:220],
                "scope": str(ev.get("scope") or "world") if str(ev.get("scope") or "") in ("local", "faction", "world") else "world",
                "location": str(ev.get("location") or cur_loc_name or ""),
                "witnesses": [],
                "status": "active",
            }
            existing_threads.append(ev_rec)
            triggered_events.append(ev_rec)
        if triggered_events:
            snap["consequence_threads"] = existing_threads[-20:]

    # Off-screen NPC rumor propagation: witnesses sharing a location spread active threads
    rumor_spreads: list[str] = []
    if crossed_phase or clean_mins >= 30:
        cur_threads = list(normalize_consequence_threads(snap))
        def _clip_words(val: str, limit: int = 72) -> str:
            txt = " ".join(str(val or "").split())
            if len(txt) <= limit:
                return txt
            cut = txt[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-—.")
            return f"{cut}…" if cut else txt[:limit]

        by_loc_names: dict[str, list[str]] = {}
        for _loc_id, _occ_list in (presence.get("by_location") or {}).items():
            for _occ in _occ_list or []:
                _pk = str(_occ.get("presence_kind") or "").strip().lower()
                if _pk in ("entity", "interface", "object", "place", "setting"):
                    continue
                _lname = str(_occ.get("location_name") or "").strip().lower()
                _cname = str(_occ.get("name") or "").strip()
                if _lname and _cname:
                    by_loc_names.setdefault(_lname, []).append(_cname)
        _threads_dirty = False
        for th in cur_threads:
            if th.get("status") == "resolved":
                continue
            th_loc = str(th.get("location") or "").strip().lower()
            here_npcs = by_loc_names.get(th_loc) or []
            if not here_npcs:
                continue
            wits = list(th.get("witnesses") or [])
            wits_low = {str(w).strip().lower() for w in wits}
            summary_low = str(th.get("summary") or "").lower()
            # Skip non-living entities (filtered above) and skip NPCs already named as
            # the subject of the rumor (no "Orin heard about 'Orin...'").
            for npc_nm in here_npcs:
                if npc_nm.lower() in wits_low or npc_nm.lower() in summary_low:
                    continue
                if len(wits) < 8:
                    wits.append(npc_nm)
                    wits_low.add(npc_nm.lower())
                    rumor_spreads.append(f"{npc_nm} heard about '{_clip_words(th['summary'], 72)}'")
                    _threads_dirty = True
                    if not crossed_phase:
                        break
            th["witnesses"] = wits
        if _threads_dirty:
            snap["consequence_threads"] = cur_threads[-20:]

    chrono = list(clock.get("chronology_log") or [])
    chrono.append(
        {
            "day": new_day,
            "tick": new_tick,
            "time": new_phase,
            "location": cur_loc_name,
            "event": _trim_chrono(chronicle_text, 220),
            "timestamp": now.isoformat(),
        }
    )
    clock["chronology_log"] = chrono[-50:]
    snap["world_clock"] = clock

    pulse_message_id: str | None = None
    if owner_chat is not None:
        owner_chat.story_time = formatted_clock
        owner_chat.state_snapshot = snap
        owner_chat.updated_at = now
        session.add(owner_chat)

        pulse_msg = Message(
            chat_id=owner_chat.id,
            branch_id=owner_chat.active_branch_id,
            role=MessageRole.SYSTEM,
            kind=MessageKind.NARRATOR,
            content=chronicle_text,
            message_metadata={
                "entry_mode": "world_pulse",
                "reason": reason,
                "minutes_elapsed": clean_mins,
                "formatted_clock": formatted_clock,
                "crossed_phase": crossed_phase,
                "thread_updates": thread_updates,
            },
            created_at=now,
        )
        session.add(pulse_msg)
        session.flush()
        pulse_message_id = pulse_msg.id
    elif owner_story is not None:
        owner_story.state_snapshot = snap
        owner_story.updated_at = now
        session.add(owner_story)

    commit_snap = (
        copy.deepcopy(snap)
        if owner_chat is not None
        else {"memory": getattr(owner_story, "memory", None), "state_snapshot": copy.deepcopy(snap)}
    )
    pulse_commit = timeline_service.append_commit(
        session,
        timeline,
        kind="world_pulse",
        message_id=pulse_message_id,
        snapshot_after=commit_snap,
        clock_day=new_day,
        clock_phase=new_phase,
        clock_tick=new_tick,
        clock_location_id=cur_loc_id,
        clock_location_label=cur_loc_name,
        summary=f"World Pulse: {reason} (+{clean_mins}m)"[:160],
        sealed=True,
    )
    session.commit()

    return {
        "timeline_id": timeline.id,
        "commit_id": pulse_commit.id,
        "message_id": pulse_message_id,
        "chronicle": chronicle_text,
        "minutes_elapsed": clean_mins,
        "crossed_phase": crossed_phase,
        "clock": {
            "day": new_day,
            "tick": new_tick,
            "phase": new_phase,
            "formatted": formatted_clock,
        },
        "present_characters": present_here,
        "user_bound_interfaces": presence.get("user_bound_interfaces") or [],
        "thread_updates": thread_updates,
        "triggered_events": triggered_events,
        "rumor_spreads": rumor_spreads,
        "consequence_threads": normalize_consequence_threads(snap),
    }


def apply_automatic_phase_pulse(
    session: Session,
    *,
    chat: Chat,
    timeline: Timeline,
    prev_phase: str | None,
    next_phase: str,
    next_day: int,
    next_tick: int,
    snapshot: dict[str, Any],
    location_label: str | None = None,
) -> dict[str, Any]:
    """Deterministic zero-LLM off-screen pulse fired on phase/day crossings or overdue deadlines.

    Updates overdue `consequence_threads` to `escalating`, records NPC schedule
    positions, posts an inline diegetic `world_pulse` chronicle message, and
    appends a sealed `world_pulse` TimelineCommit so the entire event is rewindable.
    """
    from core.entities import Message, MessageKind, MessageRole
    from services.timeline_state import (
        merge_state_deltas,
        normalize_consequence_threads,
        thread_deadline_status,
    )

    world = session.get(World, chat.world_id) if chat.world_id else None
    cal = timeline_service.resolve_calendar(world)
    tpd = max(1, int(cal.get("ticks_per_day") or 1440))

    # 1. Escalate any newly overdue consequence threads
    active_threads = [t for t in normalize_consequence_threads(snapshot) if t.get("status") != "resolved"]
    escalated: list[dict[str, Any]] = []
    overdue_updates: list[dict[str, Any]] = []
    for t in active_threads:
        dl = thread_deadline_status(t, current_day=next_day, current_tick=next_tick, ticks_per_day=tpd)
        if dl and dl["overdue"] and t.get("status") != "escalating":
            escalated.append(t)
            next_scope = (
                "faction" if t.get("scope") == "local"
                else ("world" if t.get("scope") == "faction" else t.get("scope", "local"))
            )
            overdue_updates.append({**t, "status": "escalating", "scope": next_scope})

    updated_snap = snapshot_copy(snapshot)
    if overdue_updates:
        updated_snap = merge_state_deltas(
            updated_snap,
            {"consequence_threads": overdue_updates},
            day=next_day,
            phase=next_phase,
        )
        chat.state_snapshot = copy.deepcopy(updated_snap)
        session.add(chat)

    # 2. Resolve live presence shifts between previous and new phase.
    # Never report active scene companions (currently standing with the player)
    # as having wandered off on their daily schedule mid-scene.
    active_companion_ids = {
        cid for cid in (chat.character_id, *(chat.additional_character_ids or [])) if cid
    }
    moved_lines: list[str] = []
    if world is not None:
        try:
            prev_pres = (
                resolve_world_presence(session, world.id, phase=prev_phase, state_snapshot=snapshot)
                if prev_phase
                else None
            )
            next_pres = resolve_world_presence(session, world.id, tick=next_tick, state_snapshot=updated_snap)
            _loc_names = {
                l.id: l.name
                for l in session.exec(select(Location).where(Location.world_id == world.id)).all()
            }
            prev_loc_by_char: dict[str, str] = {}
            if prev_pres:
                for row in prev_pres.get("roaming") or []:
                    prev_loc_by_char[row.get("character_id") or row.get("id")] = ""
                for loc_id, loc_rows in (prev_pres.get("by_location") or {}).items():
                    for row in loc_rows:
                        prev_loc_by_char[row.get("character_id") or row.get("id")] = (
                            row.get("location_name") or _loc_names.get(loc_id) or ""
                        )
            for loc_id, loc_rows in (next_pres.get("by_location") or {}).items():
                for row in loc_rows:
                    if row.get("cast_tier") == "role":
                        continue
                    cid = row.get("character_id") or row.get("id")
                    if cid in active_companion_ids:
                        continue
                    old_loc = prev_loc_by_char.get(cid)
                    new_loc = row.get("location_name") or _loc_names.get(loc_id) or ""
                    if old_loc is not None and new_loc and old_loc != new_loc:
                        moved_lines.append(f"{row['name']} moved to {new_loc}")
        except Exception as exc:
            logger.warning("auto_phase_pulse_presence_failed", world_id=world.id, error=str(exc))

    # 3. Compose concise diegetic chronicle
    parts: list[str] = []
    if prev_phase and prev_phase != next_phase:
        parts.append(f"**{next_phase}** settles over the world (from {prev_phase}).")
    else:
        parts.append(f"**{next_phase}** (Day {next_day}) continues.")
    for line in moved_lines[:3]:
        parts.append(f"- {line}")
    for th in escalated[:3]:
        label = th.get("deadline_label") or th.get("summary") or "An obligation"
        parts.append(f"- **Overdue:** {label}")

    chronicle = "\n".join(parts)
    formatted_clock = (
        timeline_service.format_clock_tick(world, next_day, next_tick)
        if world is not None
        else f"Day {next_day} · {next_phase}"
    )

    now = datetime.now(timezone.utc)
    pulse_msg = Message(
        chat_id=chat.id,
        branch_id=chat.active_branch_id,
        role=MessageRole.SYSTEM,
        kind=MessageKind.NARRATOR,
        content=chronicle,
        message_metadata={
            "entry_mode": "world_pulse",
            "auto_phase_crossing": True,
            "prev_phase": prev_phase,
            "next_phase": next_phase,
            "formatted_clock": formatted_clock,
            "moved_npcs": moved_lines[:5],
            "escalated_threads": [t.get("id") for t in escalated if t.get("id")],
        },
        created_at=now,
    )
    session.add(pulse_msg)
    session.flush()

    commit = timeline_service.append_commit(
        session,
        timeline,
        kind="world_pulse",
        message_id=pulse_msg.id,
        snapshot_after=copy.deepcopy(updated_snap),
        clock_day=next_day,
        clock_phase=next_phase,
        clock_tick=next_tick,
        clock_location_id=chat.location_id,
        clock_location_label=location_label or chat.story_location,
        summary=f"Phase crossing: {prev_phase or '?'} → {next_phase}"[:160],
        sealed=True,
    )
    return {
        "commit_id": commit.id,
        "message_id": pulse_msg.id,
        "moved_npcs": moved_lines,
        "escalated_count": len(escalated),
        "chronicle": chronicle,
    }
