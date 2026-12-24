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

import heapq
from typing import Any

from sqlmodel import Session, select

from core.entities import Character, Chat, Location, Timeline, World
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

    if state_snapshot is not None and (characters is None or locations is None):
        from services.world_architect.additions import catalog_at, revision_of

        catalog = catalog_at(session, world_id, revision_of(state_snapshot), kinds=("character", "location"))
        characters = catalog["characters"].values()
        locations = catalog["locations"].values()

    # Preload params (AK-6): the dashboard already loaded both lists for the
    # same world; re-querying them here (and again in the overlay) tripled
    # the request's row materialisation.
    locations = (
        list(locations)
        if locations is not None
        else list(session.exec(select(Location).where(Location.world_id == world_id)).all())
    )
    characters = (
        list(characters)
        if characters is not None
        else list(session.exec(select(Character).where(Character.world_id == world_id)).all())
    )

    loc_by_id = {loc.id: loc for loc in locations}
    from collections import Counter

    location_counts = Counter(loc.name.strip().lower() for loc in locations if loc.name)
    character_counts = Counter(c.name.strip().lower() for c in characters if c.name)
    loc_by_name = {
        loc.name.strip().lower(): loc
        for loc in locations
        if loc.name and location_counts[loc.name.strip().lower()] == 1
    }
    from services.chat_utils import (
        effective_binding_scope,
        effective_cast_tier,
        is_interface_or_object_presence,
        is_setting_presence,
    )
    from services.timeline_state import effective_character_schedule, extract_whereabouts_map

    overrides = extract_whereabouts_map(state_snapshot)
    scene = state_snapshot or {}
    wc = scene.get("world_clock") or {}
    confirmed = set(scene.get("scene_character_ids") or [])
    travelling = {
        p["actor_id"]
        for p in scene.get("npc_plans", [])
        if isinstance(p, dict) and p.get("in_transit") and p.get("actor_id")
    }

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

        # A confirmed companion or a journey outranks a schedule/default; an
        # unlinked scene must not present the last known café as their location.
        actor_name = (char.name or "").strip().lower()
        ov = overrides.get(char.id.lower())
        if not ov and character_counts[actor_name] == 1:
            ov = overrides.get(actor_name)
        if char.id in travelling:
            activity, source = "Travelling", "in_transit"
        elif char.id in confirmed and pk in ("person", "entity"):
            matched_loc = loc_by_id.get(wc.get("location_id"))
            activity, source = "With you", "scene"
        elif ov:
            ov_loc = str(ov.get("location") or ov.get("station") or "").strip()
            if ov_loc or ov.get("location_id"):
                matched_loc = loc_by_id.get(ov.get("location_id")) or loc_by_name.get(ov_loc.lower())
                activity = str(ov.get("activity") or "Present (live scene)").strip()
                source = "override"

        # 2. Schedule match for the requested tick/phase (Tier 1 role NPCs stay pinned unless overridden)
        if source == "default" and tier != "role" and scope != "location":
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
        if matched_loc is None and source not in ("scene", "in_transit", "override") and char.default_location:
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
                or (
                    f"At {matched_loc.name}"
                    if matched_loc
                    else "Stationary"
                    if _is_non_living
                    else "Unknown"
                    if state_snapshot is not None
                    else "Roaming"
                )
            ),
            "source": source,
            "location_id": matched_loc.id if matched_loc else None,
            "location_name": matched_loc.name if matched_loc else (wc.get("location") if source == "scene" else None),
            "confirmed": source in ("scene", "override", "pinned_role"),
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
    from services.world_architect.additions import catalog_at

    catalog = catalog_at(session, world_id, None, kinds=("location", "edge"))
    return route_in_catalog(catalog, from_location_id, to_location_id)


def route_in_catalog(catalog: dict, from_id: str, to_id: str) -> dict:
    """Dijkstra over only the adopted, available roads. Fallbacks are not reachable routes."""
    from_location_id, to_location_id = from_id, to_id
    loc_map = catalog["locations"]
    for lid in (from_id, to_id):
        if lid not in loc_map:
            raise NotFoundError("Location", lid)
    if from_id == to_id:
        return {
            "reachable": True,
            "path": [{"location_id": to_id, "name": loc_map[to_id].name}],
            "travel_ticks": 0,
            "hops": 0,
        }
    closed = catalog.get("closed", ())
    edges = catalog["edges"].values()

    adj: dict[str, list[tuple[str, int, str]]] = {lid: [] for lid in loc_map}
    for edge in edges:
        src = edge.source_entity_id
        dst = edge.target_entity_id
        if (
            edge.relation_type != CONNECTS_TO_RELATION
            or src not in loc_map
            or dst not in loc_map
            or edge.source_entity_type != "location"
            or edge.target_entity_type != "location"
        ):
            continue
        meta = edge.edge_metadata if isinstance(edge.edge_metadata, dict) else {}
        if meta.get("closed") or meta.get("available") is False:
            continue
        try:
            cost = max(1, int(meta.get("travel_ticks") or DEFAULT_TRAVEL_TICKS))
        except (TypeError, ValueError, OverflowError):
            cost = DEFAULT_TRAVEL_TICKS
        label = edge.label or meta.get("terrain") or "path"
        if dst not in closed:
            adj[src].append((dst, cost, label))
        if src not in closed and not meta.get("one_way") and meta.get("bidirectional", True):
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
    play_version: int | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """One physical journey. The unconnected flat hop belongs only to the legacy no-graph service."""
    from core.exceptions import WorldConflict
    from services.play_guard import claim_player
    from services.scene_rules import activate_scene, closed_ids
    from services.turn_store import response_for, stage_moment
    from services.world_architect.additions import scene_catalog
    from services.world_simulation import advance_scene

    moment = timeline_service.resolve_moment(session, timeline)
    if moment["rewound"]:
        raise ValidationError("Continue on a new path before travelling.")
    if play_version is not None and play_version != moment["play_version"]:
        raise WorldConflict("Reload the scene before travelling.", field="play_version")
    world = session.get(World, timeline.world_id)
    if world is None:
        raise NotFoundError("World", timeline.world_id)
    cal = timeline_service.resolve_calendar(world)
    catalog = scene_catalog(session, world.id, moment["snapshot"])
    dest = catalog["locations"].get(destination_location_id)
    if not dest:
        raise NotFoundError("Location", destination_location_id)
    snap = activate_scene(moment["snapshot"], catalog)
    wc = snap["world_clock"]
    origin = wc.get("location_id")
    if origin not in catalog["locations"]:
        raise ValidationError("Link the current place in Director before travelling.", field="location_id")
    closed = closed_ids(snap, catalog)
    if dest.id in closed and origin != dest.id:
        raise WorldConflict("That place is closed to visitors.", field="action")
    route = route_in_catalog({**catalog, "closed": closed}, origin, dest.id)
    if not route["reachable"] and (
        strict or any(e.relation_type == CONNECTS_TO_RELATION for e in catalog["edges"].values())
    ):
        raise WorldConflict("No open route leads there.", field="action")
    roster = snap["scene_character_ids"]
    chosen = list(dict.fromkeys(accompany_character_ids or []))
    if not strict and "scene_character_ids" not in moment["snapshot"] and timeline.chat_id:
        # Legacy internal caller specified a primary escort before explicit rosters existed.
        primary = session.get(Chat, timeline.chat_id).character_id
        if primary in chosen and primary not in roster and primary in catalog["characters"]:
            roster.append(primary)
    for cid in chosen:
        if cid not in roster:
            raise WorldConflict("Only a companion who is here can accompany you.", field="action")
        actor = catalog["characters"][cid]
        if actor.binding_scope == "location" or actor.cast_tier == "role":
            raise WorldConflict("This person is staying at their post.", field="action")
    crossing = False
    commit = None
    if origin != dest.id:
        stay = [cid for cid in roster if cid not in chosen]
        elapsed = route["travel_ticks"]
        snap, events = advance_scene(
            snap,
            catalog=catalog,
            calendar=cal,
            elapsed_ticks=elapsed,
            operations=[],
            decisions={"travel": {"destination": dest.id, "from_id": origin, "stay": stay}},
        )
        old_phase = wc["time_of_day"]
        wc = snap["world_clock"]
        summary = f"Traveled to {dest.name} ({elapsed}m)"
        wc["chronology_log"] = [
            *(wc.get("chronology_log") or [])[-49:],
            {
                "day": wc["day"],
                "tick": wc["tick"],
                "time": wc["time_of_day"],
                "location": dest.name,
                "event": summary,
            },
        ]
        timeline = claim_player(session, timeline, moment, play_version=play_version, allow_fork=False)
        timeline_service.stamp_play(timeline)
        commit = stage_moment(session, timeline, snap, events, kind="travel", summary=summary)
        crossing = wc["time_of_day"] != old_phase and wc["time_of_day"] in timeline_service.tick_phases_for(world)
        if crossing:
            stage_moment(
                session,
                timeline,
                snap,
                [],
                kind="world_tick",
                summary=f"Phase crossing during travel: {wc['time_of_day']}",
            )
    presence = resolve_world_presence(
        session,
        world.id,
        tick=wc["tick"],
        state_snapshot=snap,
        characters=catalog["characters"].values(),
        locations=catalog["locations"].values(),
    )
    response = {
        **response_for(timeline, commit, changed=commit is not None),
        "already_there": origin == dest.id,
        "destination": {"id": dest.id, "name": dest.name, "image_path": dest.image_path},
        "route": route,
        "clock": {
            "day": wc["day"],
            "tick": wc["tick"],
            "phase": wc["time_of_day"],
            "formatted": timeline_service.format_clock_tick(world, wc["day"], wc["tick"]),
        },
        "present_characters": presence["by_location"].get(dest.id, []),
        "accompanied_characters": [{"id": cid, "name": catalog["characters"][cid].name} for cid in chosen],
        "crossed_tick_phase": crossing,
        "auto_tick_scheduled": False,
    }
    if commit:
        session.commit()
    return response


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
    play_version: int | None = None,
) -> dict[str, Any]:
    """Interactive wait. No generation pass when only deterministic boundaries are due."""
    from services.world_simulation import resolve_turn

    return await resolve_turn(
        session,
        timeline,
        viewer="persona",
        request={
            "kind": "wait",
            "minutes_elapsed": minutes_elapsed,
            "target_phase": target_phase,
            "reason": reason,
            "use_llm": use_llm,
            "play_version": play_version,
        },
    )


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
    """A marker for an interval already charged by its parent writer. Never run a second clock."""
    from core.entities import Message, MessageKind, MessageRole
    from services.world_architect.additions import scene_catalog
    from services.world_knowledge import scene_audience, visible_events
    from services.world_simulation import advance_scene
    from services.turn_store import stage_moment

    world = session.get(World, timeline.world_id)
    cal = timeline_service.resolve_calendar(world)
    catalog = scene_catalog(session, timeline.world_id, snapshot)
    source = snapshot_copy(snapshot)
    wc = source.setdefault("world_clock", {})
    wc.update(day=next_day, tick=next_tick, time_of_day=next_phase)
    wc.setdefault("location_id", chat.location_id)
    wc.setdefault("location", location_label or chat.story_location)
    result, events = advance_scene(
        source,
        catalog=catalog,
        calendar=cal,
        elapsed_ticks=0,
        operations=[],
        decisions={"phase_marker": True, "defer_attempts": True},
    )
    present = set(result.get("scene_character_ids") or [])
    if "scene_character_ids" not in snapshot and chat.character_id:
        present.add(chat.character_id)
    moved_lines = []
    if prev_phase and prev_phase != next_phase:
        from services.scene_rules import at_location

        for cid, actor in catalog["characters"].items():
            if cid in present or actor.cast_tier == "role":
                continue
            old = at_location(result, catalog, cid, calendar=cal, tick=timeline_service.tick_of_phase(cal, prev_phase))
            new = at_location(result, catalog, cid, calendar=cal, tick=next_tick)
            if old and new and old != new:
                moved_lines.append(f"{actor.name} moved to {catalog['locations'][new].name}")
    visible = visible_events(events, viewer="persona")
    chronicle = "\n".join([f"**{next_phase}** settles over the world.", *(e["summary"] for e in visible)])
    msg = Message(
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
            "audience": scene_audience(result),
            "formatted_clock": timeline_service.format_clock_tick(world, next_day, next_tick),
        },
    )
    session.add(msg)
    session.flush()
    commit = stage_moment(session, timeline, result, events, kind="world_pulse", message=msg, summary=chronicle[:160])
    return {
        "commit_id": commit.id,
        "message_id": msg.id,
        "moved_npcs": moved_lines,
        "escalated_count": sum(e["kind"] == "deadline" for e in events),
        "chronicle": chronicle,
    }
