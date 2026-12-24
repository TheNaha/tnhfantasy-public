"""Timeline writes: the one home for creating timelines and appending commits.

A Timeline is one lived trajectory through a World (see `core/entities.py`).
This module owns every write to `timelines` / `timeline_commits` rows and the
denormalized `Chat.timeline_id` / `Story.timeline_id` mirrors, mirroring the
role `world_ownership.py` plays for `world_id`. Callers must not construct
Timeline/TimelineCommit rows directly.

Conventions (same as the rest of the backend):

- Services take a request-scoped `Session`; nothing here commits — the caller
  owns the transaction, and `create_timeline` only `flush()`es so the genesis
  commit's id and the owner's `timeline_id` are visible in the same unit of
  work.
- Start time is enforced here: `start_day`/`start_phase`/`start_location_label`
  are resolved to non-null values at creation (explicit → world/scene defaults
  → the long-standing seed vocabulary: day 1, "Evening", "Starting Scene").
- Commits are append-only and monotonic in `seq` per timeline. Rewinds move
  `head_commit_id` (see the rewind endpoint); nothing here deletes commits.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import and_, func, or_, update
from sqlmodel import Session, select

from core.entities import (
    Chat,
    Location,
    Message,
    MessageKind,
    MessageRole,
    Story,
    StoryBeat,
    StoryChapter,
    Timeline,
    TimelineCommit,
    World,
)
from core.exceptions import ValidationError, WorldConflict
from infrastructure.logging import get_logger

logger = get_logger("timeline_service")

DEFAULT_START_PHASE = "Evening"
DEFAULT_START_LOCATION_LABEL = "Starting Scene"
GENESIS_SUMMARY = "Timeline begins"
DEFAULT_CALENDAR_PHASES = ["Dawn", "Morning", "Midday", "Afternoon", "Evening", "Night"]
DEFAULT_CALENDAR_PHASE_STARTS = [300, 480, 720, 840, 1080, 1260]  # 05:00, 08:00, 12:00, 14:00, 18:00, 21:00
DEFAULT_DAY_NOUN = "Day"


def calendar_phases(world) -> list[str]:
    """The world's ordered phase labels, or the default vocabulary when unset."""
    return phase_names(resolve_calendar(world))


def _coerce_positive_int(value, default: int, *, minimum: int = 1, maximum: int | None = None) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: int(float("inf")) — "nan" is ValueError, "inf" is not.
        # `World.calendar` is client-writable JSON and this resolver
        # promises never to raise.
        return default
    if number < minimum:
        return default
    if maximum is not None and number > maximum:
        return maximum
    return number


def resolve_calendar(world) -> dict:
    """The world's normalized tick calendar. Never raises.

    World.calendar is free-form JSON written by older shapes (string phases,
    missing numerics, outright junk from hand-edited config). Resolution is
    the ONE place those shapes become comparable: every clock consumer —
    backend formatter, payload builders, snapshot seeder — reads the
    resolved dict, and ticks are derived from the same bands everywhere.

    Returned keys: day_noun, era_name, epoch_year, epoch_day_index,
    days_per_year, hours_per_day, minutes_per_hour, ticks_per_day,
    phases ([{name, start_tick}] sorted by start_tick, ticks clamped into
    [0, ticks_per_day) and deduplicated by name).
    """
    cal = getattr(world, "calendar", None) if world is not None else None
    if not isinstance(cal, dict):
        cal = {}

    day_noun_raw = cal.get("day_noun")
    day_noun = day_noun_raw.strip() if isinstance(day_noun_raw, str) and day_noun_raw.strip() else DEFAULT_DAY_NOUN

    era_raw = cal.get("era_name")
    era_name = era_raw.strip() if isinstance(era_raw, str) and era_raw.strip() else None

    hours_per_day = _coerce_positive_int(cal.get("hours_per_day"), 24, minimum=1, maximum=72)
    minutes_per_hour = _coerce_positive_int(cal.get("minutes_per_hour"), 60, minimum=1, maximum=240)
    ticks_per_day = hours_per_day * minutes_per_hour
    days_per_year = _coerce_positive_int(cal.get("days_per_year"), 360, minimum=1, maximum=3660)
    epoch_day_index = _coerce_positive_int(cal.get("epoch_day_index"), 0, minimum=0)
    try:
        epoch_year = int(cal.get("epoch_year"))
    except (TypeError, ValueError, OverflowError):
        epoch_year = 1

    phases: list[dict] = []
    seen_names: set[str] = set()
    raw_phases = cal.get("phases")
    if isinstance(raw_phases, (list, tuple)):
        # Legacy bare-string phases spread evenly over the day; band dicts
        # (the current shape) keep their declared start_tick.
        band_index = 0
        for entry in raw_phases:
            if isinstance(entry, str):
                name = entry.strip()
                if not name or name in seen_names:
                    continue
                start = (band_index * ticks_per_day) // max(1, len(raw_phases))
                band_index += 1
            elif isinstance(entry, dict):
                name = entry.get("name")
                if not isinstance(name, str) or not name.strip() or name.strip() in seen_names:
                    continue
                name = name.strip()
                try:
                    start = int(entry.get("start_tick"))
                except (TypeError, ValueError, OverflowError):
                    continue
                start = max(0, min(start, ticks_per_day - 1))
            else:
                continue
            seen_names.add(name)
            phases.append({"name": name, "start_tick": start})

    if not phases:
        phases = [
            {"name": name, "start_tick": (start * ticks_per_day) // 1440}
            for name, start in zip(DEFAULT_CALENDAR_PHASES, DEFAULT_CALENDAR_PHASE_STARTS)
        ]

    phases.sort(key=lambda band: band["start_tick"])
    resolved = {
        "day_noun": day_noun,
        "era_name": era_name,
        "epoch_year": epoch_year,
        "epoch_day_index": epoch_day_index,
        "days_per_year": days_per_year,
        "hours_per_day": hours_per_day,
        "minutes_per_hour": minutes_per_hour,
        "ticks_per_day": ticks_per_day,
        "phases": phases,
    }
    if isinstance(cal.get("events"), list) and cal["events"]:
        resolved["events"] = [dict(e) for e in cal["events"] if isinstance(e, dict) and e.get("name")][:12]
    return resolved


def phase_at_tick(cal: dict, tick: int) -> str:
    """The phase band containing `tick` (ticks before the first band wrap
    to the last phase — the day-cycle is a ring, bands tile it fully)."""
    bands = cal["phases"]
    if not bands:
        return DEFAULT_CALENDAR_PHASES[0]
    current = bands[-1]["name"]
    for band in bands:
        if band["start_tick"] <= tick:
            current = band["name"]
        else:
            break
    # Ticks before the first band's start belong to the last band; the loop
    # above already yields that because `current` starts at the last band
    # and only advances once a band start is passed — except when tick is
    # below every start, where the last band is correct.
    if tick < bands[0]["start_tick"]:
        return bands[-1]["name"]
    return current


def tick_of_phase(cal: dict, phase: str | None) -> int:
    """Band-start tick for a phase label; unknown labels snap to the first band."""
    bands = cal["phases"]
    if not bands:
        return 0
    if isinstance(phase, str):
        cleaned = _phase_candidate(phase)
        for band in bands:
            if band["name"] == cleaned:
                return band["start_tick"]
    return bands[0]["start_tick"]


def phase_names(cal: dict) -> list[str]:
    return [band["name"] for band in cal["phases"]]


def advance_ticks(world, *, day: int, tick: int, minutes: int) -> tuple[int, int]:
    """Advance `minutes` ticks from (day, tick); wraps across days exactly."""
    cal = resolve_calendar(world)
    try:
        cur_day = max(1, int(day))
    except (TypeError, ValueError, OverflowError):
        cur_day = 1
    try:
        cur_tick = int(tick)
    except (TypeError, ValueError, OverflowError):
        cur_tick = 0
    cur_tick = max(0, min(cur_tick, cal["ticks_per_day"] - 1))
    try:
        delta = int(minutes)
    except (TypeError, ValueError, OverflowError):
        delta = 0
    total = cur_tick + delta
    wraps, new_tick = divmod(total, cal["ticks_per_day"])
    new_day = cur_day + wraps
    if new_day < 1:
        return 1, 0
    return new_day, new_tick


def _ordinal(n: int) -> str:
    n = abs(n)
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def format_clock_tick(world, day: int, tick: int) -> str:
    """Canonical display clock (`86th day of United Federation Year 390 · 09:14 · Morning Watch`).

    Tick is the source of truth; the phase word is derived from the
    resolved bands. Era-less worlds read `"{DayNoun} {day} · {HH}:{MM} · {phase}"`.
    """
    cal = resolve_calendar(world)
    try:
        cur_day = max(1, int(day))
    except (TypeError, ValueError, OverflowError):
        cur_day = 1
    try:
        cur_tick = int(tick)
    except (TypeError, ValueError, OverflowError):
        cur_tick = 0
    cur_tick = max(0, min(cur_tick, cal["ticks_per_day"] - 1))

    hours = cur_tick // cal["minutes_per_hour"]
    minutes = cur_tick % cal["minutes_per_hour"]
    time_str = f"{hours:02d}:{minutes:02d}"
    phase = phase_at_tick(cal, cur_tick)

    if cal["era_name"]:
        abs_day = cal["epoch_day_index"] + (cur_day - 1)
        year = cal["epoch_year"] + abs_day // cal["days_per_year"]
        day_of_year = abs_day % cal["days_per_year"] + 1
        unit = cal["day_noun"].lower()
        return f"{_ordinal(day_of_year)} {unit} of {cal['era_name']} Year {year} · {time_str} · {phase}"
    return f"{cal['day_noun']} {cur_day} · {time_str} · {phase}"


def _phase_candidate(phase: str) -> str:
    # Legacy clock strings are composite ("Day 1 · Evening", "Day 4, Morning")
    # while calendar phases are bare labels ("Evening"). Validate/snap on the
    # trailing segment so both shapes resolve to the bare phase; a bare
    # unknown phase still fails validation.
    cleaned = phase.strip()
    for sep in (",", "·"):
        if sep in cleaned:
            cleaned = cleaned.rsplit(sep, 1)[-1].strip()
    return cleaned


def validate_phase(world, phase: str | None) -> str:
    """Return the bare phase when it belongs to the world's calendar, else raise."""
    if phase is None:
        return ""
    if not isinstance(phase, str):
        phase = str(phase)
    cleaned = _phase_candidate(phase)
    if not cleaned:
        return ""
    phases = calendar_phases(world)
    if cleaned not in phases:
        raise ValidationError(f"phase {phase!r} is not in this world's calendar {phases!r}")
    return cleaned


def snap_phase(world, phase) -> str:
    """The bare phase if valid, else the world's first phase. Never raises."""
    phases = calendar_phases(world)
    if isinstance(phase, str):
        cleaned = _phase_candidate(phase)
        if cleaned in phases:
            return cleaned
    return phases[0]


CHAT_TURN_BASELINE_TICKS = 5
STORY_BEAT_BASELINE_TICKS = 15


def advance_clock_ticks(
    world,
    *,
    day: int | None,
    tick: int | None,
    phase: str | None = None,
    delta_ticks: int = CHAT_TURN_BASELINE_TICKS,
) -> tuple[int, int, str]:
    """Advance (day, tick, phase) monotonically by `delta_ticks` under `world.calendar`.

    Wraps cleanly across `ticks_per_day`, incrementing `day` whenever the
    clock rolls past the end of the world's day.
    """
    cal = resolve_calendar(world)
    ticks_per_day = max(1, int(cal.get("ticks_per_day") or 1440))
    cur_day = max(1, int(day)) if isinstance(day, int) and day >= 1 else 1
    if isinstance(tick, int):
        cur_tick = max(0, tick % ticks_per_day)
    elif phase:
        cur_tick = tick_of_phase(cal, snap_phase(world, phase))
    else:
        cur_tick = int((cal.get("phases") or [{}])[0].get("start_tick") or 0)

    total = cur_tick + max(0, int(delta_ticks))
    day_bump, new_tick = divmod(total, ticks_per_day)
    new_day = min(cur_day + day_bump, 2_147_483_647)
    new_phase = phase_at_tick(cal, new_tick)
    return new_day, new_tick, new_phase


def advance_clock(world, *, day: int, phase: str, steps: int = 1) -> tuple[int, str]:
    """Advance `steps` phases from (day, phase), wrapping into subsequent days.

    Legacy adapter over the tick model: one step traverses to the same
    tick-in-band in the next band, so phase-only callers keep their exact
    old behavior while ticks stay authoritative underneath.
    """
    try:
        steps = int(steps)
    except (TypeError, ValueError, OverflowError):
        steps = 1
    if steps < 0:
        raise ValidationError("steps must be >= 0")
    cal = resolve_calendar(world)
    bands = cal["phases"]
    try:
        cur_day = max(1, int(day))
    except (TypeError, ValueError, OverflowError):
        cur_day = 1
    cleaned = _phase_candidate(phase) if isinstance(phase, str) else ""
    idx = next((i for i, b in enumerate(bands) if b["name"] == cleaned), 0)
    wraps, new_idx = divmod(idx + steps, len(bands))
    return cur_day + wraps, bands[new_idx]["name"]


def format_clock(world, day: int, phase: str) -> str:
    """The display clock string (`Chat.story_time` shape) for a day/phase.

    Legacy adapter: resolves the phase to its band-start tick and renders
    through `format_clock_tick`, so old string clocks and new tick clocks
    can never disagree about what a moment is called.
    """
    cal = resolve_calendar(world)
    return format_clock_tick(world, day, tick_of_phase(cal, phase))


def tick_phases_for(world) -> set[str]:
    """Phases (from optional `calendar.tick_phases`) that fire a phase-crossing tick."""
    cal = getattr(world, "calendar", None) if world is not None else None
    if not isinstance(cal, dict):
        return set()
    raw = cal.get("tick_phases")
    if not isinstance(raw, (list, tuple, set)):
        return set()
    phases = set(calendar_phases(world))
    return {p for p in raw if isinstance(p, str) and p in phases}


def resolve_start_location_label(
    session: Session,
    *,
    start_location_id: str | None = None,
    start_location_label: str | None = None,
) -> str:
    """The timeline's starting place as a label: explicit → location row → default.

    A label passed as the literal id of a Location row is also resolved, so
    callers that pass `story_location` free text and callers that pass an id
    both land on a human label.
    """
    if start_location_label:
        location = session.get(Location, start_location_label)
        if location is not None:
            return location.name
        return start_location_label
    if start_location_id:
        location = session.get(Location, start_location_id)
        if location is not None:
            return location.name
    return DEFAULT_START_LOCATION_LABEL


_LIVED_WRAPPER_FIELDS = frozenset({"memory", "chapter_id", "beat_id"})


def _has_lived_state(snapshot: dict | None) -> bool:
    """Whether a stored snapshot contains lived facts, not just Story pointers."""
    if not isinstance(snapshot, dict):
        return False
    nested = snapshot.get("state_snapshot")
    candidate = nested if isinstance(nested, dict) else snapshot
    return any(key not in _LIVED_WRAPPER_FIELDS for key in candidate)


def _snapshot_copy(current):
    """Use the shared deep-copy boundary for mutable ORM JSON values."""
    from services.updater_service import snapshot_copy

    return snapshot_copy(current)


def _wrapper_fields(snapshot: dict | None) -> dict:
    if not isinstance(snapshot, dict):
        return {}
    if not isinstance(snapshot.get("state_snapshot"), dict) and not any(
        key in snapshot for key in _LIVED_WRAPPER_FIELDS
    ):
        return {}
    import copy as _copy

    return {key: _copy.deepcopy(snapshot[key]) for key in _LIVED_WRAPPER_FIELDS if key in snapshot}


def _normalise_lived_state(snapshot: dict | None) -> dict:
    """Detach and run the canonical timeline-state normalizers."""
    from services.timeline_state import merge_state_deltas, normalize_timeline_state

    flat = normalize_timeline_state(_extract_lived_state(snapshot))
    return merge_state_deltas(flat, {})


def _inherit_missing_clock(state: dict, previous: dict | None) -> None:
    """Fill omitted clock anchors while treating an explicit location omission as cleared."""
    import copy as _copy

    old_clock = previous.get("world_clock") if isinstance(previous, dict) else None
    old_clock = old_clock if isinstance(old_clock, dict) else {}
    incoming = state.get("world_clock")
    if not isinstance(incoming, dict):
        state["world_clock"] = _copy.deepcopy(old_clock)
        return
    clock = _copy.deepcopy(incoming)
    for key in ("day", "tick", "time_of_day"):
        if key not in clock and key in old_clock:
            clock[key] = _copy.deepcopy(old_clock[key])
    state["world_clock"] = clock


def _location_catalog(
    session: Session,
    timeline: Timeline,
    snapshot: dict,
    cache: dict[tuple[str, int], dict] | None = None,
) -> dict:
    """Return the world locations visible at this snapshot's pinned revision."""
    from services.world_architect.additions import catalog_at, revision_of

    key = (timeline.world_id, revision_of(snapshot))
    if cache is not None and key in cache:
        return cache[key]
    locations = catalog_at(session, key[0], key[1], kinds=("location",)).get("locations", {})
    if cache is not None:
        cache[key] = locations
    return locations


def _location_by_label(label: str | None, locations: dict) -> Location | None:
    cleaned = str(label or "").strip().casefold()
    if not cleaned:
        return None
    matches = [row for row in locations.values() if str(getattr(row, "name", "") or "").strip().casefold() == cleaned]
    return matches[0] if len(matches) == 1 else None


def _resolve_place_pair(location_id, label, locations: dict) -> tuple[str | None, str | None]:
    """Resolve an ID/label pair without fuzzy matching or hiding a conflict."""

    raw_id = str(location_id).strip() if location_id is not None else ""
    raw_label = str(label).strip() if label is not None else ""
    row = locations.get(raw_id) if raw_id else None
    if row is not None:
        row_name = str(getattr(row, "name", "") or "").strip()
        if raw_label and raw_label.casefold() != row_name.casefold():
            return None, raw_label
        return raw_id, raw_label or row_name
    if raw_label:
        matched = _location_by_label(raw_label, locations)
        if matched is not None:
            return str(matched.id), str(matched.name)
        return None, raw_label
    return None, None


def _place_pair_conflicts(location_id, label, locations: dict) -> bool:
    row = locations.get(str(location_id or "").strip())
    row_name = str(getattr(row, "name", "") or "").strip() if row is not None else ""
    scene = str(label or "").strip()
    return bool(row is not None and scene and scene.casefold() != row_name.casefold())


def _anchor_value(anchor, key: str):
    if isinstance(anchor, dict):
        return anchor.get(key)
    return getattr(anchor, key, None) if anchor is not None else None


def _valid_day(value) -> int | None:
    if type(value) is int and 1 <= value <= 2_147_483_647:
        return value
    return None


def _valid_tick(value, cal: dict) -> int | None:
    if type(value) is int and 0 <= value < cal["ticks_per_day"]:
        return value
    return None


def _canonicalize_moment_snapshot(
    session: Session,
    timeline: Timeline,
    world: World | None,
    snapshot: dict | None,
    *,
    anchor=None,
    state_is_current: bool,
    genesis: bool = False,
    owner_place: tuple[str | None, str | None] | None = None,
    locations: dict | None = None,
) -> dict:
    """Return a detached lived state with clock and world-local place reconciled."""
    import copy as _copy

    from services.timeline_state import merge_state_deltas

    state = _normalise_lived_state(snapshot)
    # merge_state_deltas is the common mutable-state merge boundary; an empty
    # delta normalizes detached legacy rows without inheriting owner-only keys.
    state = merge_state_deltas(state, {})
    cal = resolve_calendar(world)
    raw_clock = state.get("world_clock")
    clock = _copy.deepcopy(raw_clock) if isinstance(raw_clock, dict) else {}

    snap_day = _valid_day(clock.get("day"))
    snap_tick = _valid_tick(clock.get("tick"), cal)
    anchor_day = _valid_day(_anchor_value(anchor, "clock_day"))
    anchor_tick = _valid_tick(_anchor_value(anchor, "clock_tick"), cal)
    snap_phase = clock.get("time_of_day") if isinstance(clock.get("time_of_day"), str) else None
    anchor_phase = _anchor_value(anchor, "clock_phase")
    anchor_phase = anchor_phase if isinstance(anchor_phase, str) else None

    if state_is_current:
        day = snap_day or anchor_day or _valid_day(timeline.start_day) or 1
        tick = snap_tick if snap_tick is not None else anchor_tick
        if tick is None:
            phase = snap_phase or anchor_phase or timeline.start_phase
            tick = tick_of_phase(cal, snap_phase if snap_phase else phase)
    else:
        day = anchor_day or snap_day or _valid_day(timeline.start_day) or 1
        tick = anchor_tick if anchor_tick is not None else snap_tick
        if tick is None:
            phase = anchor_phase or snap_phase or timeline.start_phase
            tick = tick_of_phase(cal, phase)
    if tick is None:
        tick = _valid_tick(timeline.start_tick, cal)
    if tick is None:
        tick = tick_of_phase(cal, timeline.start_phase)
    phase = phase_at_tick(cal, tick)
    clock["day"] = day
    clock["tick"] = tick
    clock["time_of_day"] = phase

    snapshot_id = clock.get("location_id")
    snapshot_label = clock.get("location")
    snapshot_sub = clock.get("sub_location")
    scalar_id = _anchor_value(anchor, "clock_location_id")
    scalar_label = _anchor_value(anchor, "clock_location_label")
    if owner_place is not None:
        scalar_id = scalar_id or owner_place[0]
        scalar_label = scalar_label or owner_place[1]
    local_locations = locations if locations is not None else _location_catalog(session, timeline, state, {})

    has_snapshot_place = bool(str(snapshot_id or "").strip() or str(snapshot_label or "").strip())
    place_needs_linking = clock.get("location_needs_linking") is True
    snapshot_id_is_local = str(snapshot_id or "").strip() in local_locations
    place_conflict = False
    if state_is_current and has_snapshot_place:
        place_conflict = _place_pair_conflicts(snapshot_id, snapshot_label, local_locations)
        if place_needs_linking and not snapshot_id_is_local:
            place_id, place_label = None, str(snapshot_label or "").strip() or None
        else:
            place_id, place_label = _resolve_place_pair(snapshot_id, snapshot_label, local_locations)
        sub_location = snapshot_sub
    elif not state_is_current and (scalar_id or scalar_label):
        place_conflict = _place_pair_conflicts(scalar_id, scalar_label, local_locations)
        place_id, place_label = _resolve_place_pair(scalar_id, scalar_label, local_locations)
        sub_location = None
    elif has_snapshot_place:
        place_conflict = _place_pair_conflicts(snapshot_id, snapshot_label, local_locations)
        if place_needs_linking:
            place_id, place_label = None, str(snapshot_label or "").strip() or None
        else:
            place_id, place_label = _resolve_place_pair(snapshot_id, snapshot_label, local_locations)
        sub_location = snapshot_sub
    elif scalar_id or scalar_label:
        place_conflict = _place_pair_conflicts(scalar_id, scalar_label, local_locations)
        place_id, place_label = _resolve_place_pair(scalar_id, scalar_label, local_locations)
        sub_location = None
    elif genesis:
        start_label = timeline.start_location_label
        place_conflict = _place_pair_conflicts(timeline.start_location_id, start_label, local_locations)
        place_id, place_label = _resolve_place_pair(timeline.start_location_id, start_label, local_locations)
        sub_location = None
    else:
        place_id, place_label, place_conflict = None, None, False
        sub_location = None
    if place_id is None and place_label is None and genesis:
        place_label = str(timeline.start_location_label or "").strip() or DEFAULT_START_LOCATION_LABEL

    clock["location_id"] = place_id
    if place_label:
        clock["location"] = place_label
    else:
        clock.pop("location", None)
    if place_id:
        clock.pop("location_needs_linking", None)
    elif place_label and (place_conflict or place_needs_linking):
        clock["location_needs_linking"] = True
    else:
        clock.pop("location_needs_linking", None)
    if place_id and isinstance(sub_location, str) and sub_location.strip():
        clock["sub_location"] = sub_location.strip()
    else:
        clock.pop("sub_location", None)
    state["world_clock"] = clock
    return state


def _time_loop_overlay(snapshot: dict, owner_snapshot: dict | None, anchor: TimelineCommit | None) -> dict:
    """Apply only the persona's rewind carryover at the exact rewound HEAD."""
    import copy as _copy

    if anchor is None or not isinstance(owner_snapshot, dict):
        return snapshot
    loop_state = _extract_lived_state(owner_snapshot)
    loop = loop_state.get("time_loop") if isinstance(loop_state, dict) else None
    if not isinstance(loop, dict) or type(loop.get("to_seq")) is not int or loop["to_seq"] != anchor.seq:
        return snapshot
    out = _copy.deepcopy(snapshot)
    for key in ("user_skills",):
        if isinstance(loop_state.get(key), list):
            out[key] = _copy.deepcopy(loop_state[key])
    if loop.get("retained_inventory") and isinstance(loop_state.get("inventory"), list):
        out["inventory"] = _copy.deepcopy(loop_state["inventory"])
    out["time_loop"] = _copy.deepcopy(loop)
    return out


def _story_snapshot_for_write(
    session: Session,
    timeline: Timeline,
    lived_state: dict,
    *,
    raw_snapshot: dict | None = None,
    owner: Story | None = None,
) -> dict:
    """Wrap a Story's flat lived state while preserving its pointer metadata."""
    import copy as _copy

    if timeline.kind != "story":
        return _copy.deepcopy(lived_state)
    fields = _wrapper_fields(raw_snapshot)
    if not fields:
        head = _head_commit(session, timeline)
        if head is not None:
            fields = _wrapper_fields(head.snapshot_after)
    if owner is None and timeline.story_id:
        owner = session.get(Story, timeline.story_id)
    if owner is not None and "memory" not in fields:
        fields["memory"] = owner.memory
    fields["state_snapshot"] = _copy.deepcopy(lived_state)
    return fields


def create_timeline(
    session: Session,
    *,
    world_id: str,
    kind: str,
    name: str = "",
    chat_id: str | None = None,
    story_id: str | None = None,
    start_day: int | None = None,
    start_phase: str | None = None,
    start_tick: int | None = None,
    start_location_id: str | None = None,
    start_location_label: str | None = None,
    forked_from_timeline_id: str | None = None,
    forked_from_commit_id: str | None = None,
    initial_snapshot: dict | None = None,
    project: bool = True,
) -> Timeline:
    """Create a Timeline and a complete, version-pinned genesis snapshot."""
    if kind == "chat" and not chat_id:
        raise ValidationError("chat timeline requires chat_id")
    if kind == "story" and not story_id:
        raise ValidationError("story timeline requires story_id")
    if kind not in ("chat", "story"):
        raise ValidationError(f"unknown timeline kind: {kind!r}")

    world = session.get(World, world_id)
    cal = resolve_calendar(world)
    if type(start_tick) is int:
        if not 0 <= start_tick < cal["ticks_per_day"]:
            raise ValidationError(f"start_tick {start_tick} is outside this world's day ({cal['ticks_per_day']} ticks)")
        resolved_tick = start_tick
        resolved_phase = phase_at_tick(cal, start_tick)
    else:
        resolved_phase = validate_phase(world, start_phase or DEFAULT_START_PHASE)
        resolved_tick = tick_of_phase(cal, resolved_phase)
    timeline = Timeline(
        world_id=world_id,
        kind=kind,
        chat_id=chat_id,
        story_id=story_id,
        name=name or "",
        forked_from_timeline_id=forked_from_timeline_id,
        forked_from_commit_id=forked_from_commit_id,
        start_day=start_day if type(start_day) is int and 1 <= start_day <= 2_147_483_647 else 1,
        start_phase=resolved_phase or DEFAULT_START_PHASE,
        start_tick=resolved_tick,
        start_location_id=start_location_id,
        start_location_label=resolve_start_location_label(
            session,
            start_location_id=start_location_id,
            start_location_label=start_location_label,
        ),
    )
    session.add(timeline)
    session.flush()

    chat = session.get(Chat, chat_id) if chat_id else None
    story = session.get(Story, story_id) if story_id else None
    for owner in (chat, story):
        if owner is not None:
            owner.timeline_id = timeline.id
            session.add(owner)

    raw_snapshot = initial_snapshot
    is_new_life = not (forked_from_timeline_id or forked_from_commit_id)
    if raw_snapshot is None and is_new_life:
        owner = chat if kind == "chat" else story
        owner_state = getattr(owner, "state_snapshot", None) if owner is not None else None
        if _has_lived_state(owner_state):
            raw_snapshot = _snapshot_copy(owner_state)
    state = _normalise_lived_state(raw_snapshot)
    clock = state.get("world_clock") if isinstance(state.get("world_clock"), dict) else {}
    import copy as _copy

    clock = _copy.deepcopy(clock)
    day = _valid_day(clock.get("day")) or timeline.start_day
    tick = _valid_tick(clock.get("tick"), cal)
    if tick is None:
        tick = resolved_tick
    clock["day"] = day
    clock["tick"] = tick
    clock["time_of_day"] = phase_at_tick(cal, tick)
    if not str(clock.get("location_id") or "").strip() and start_location_id:
        clock["location_id"] = start_location_id
    if not str(clock.get("location") or "").strip() and timeline.start_location_label:
        clock["location"] = timeline.start_location_label
    state["world_clock"] = clock

    if is_new_life:
        from services.world_architect.additions import seed_genesis

        seed_genesis(session, world_id, state, cal)

    state = _canonicalize_moment_snapshot(
        session,
        timeline,
        world,
        state,
        anchor={
            "clock_day": timeline.start_day,
            "clock_phase": timeline.start_phase,
            "clock_tick": timeline.start_tick,
            "clock_location_id": timeline.start_location_id,
            "clock_location_label": timeline.start_location_label,
        },
        state_is_current=True,
        genesis=True,
    )
    clock = state["world_clock"]
    timeline.start_day = clock["day"]
    timeline.start_tick = clock["tick"]
    timeline.start_phase = clock["time_of_day"]
    timeline.start_location_id = clock.get("location_id")
    timeline.start_location_label = clock.get("location") or DEFAULT_START_LOCATION_LABEL
    session.add(timeline)

    genesis = TimelineCommit(
        timeline_id=timeline.id,
        seq=1,
        parent_commit_ids=[],
        kind="system",
        summary=GENESIS_SUMMARY,
        snapshot_after=_story_snapshot_for_write(session, timeline, state, raw_snapshot=initial_snapshot, owner=story),
        clock_day=clock["day"],
        clock_phase=clock["time_of_day"],
        clock_tick=clock["tick"],
        clock_location_id=clock.get("location_id"),
        clock_location_label=clock.get("location"),
        sealed_at=datetime.now(timezone.utc),
    )
    session.add(genesis)
    session.flush()

    timeline.head_commit_id = genesis.id
    session.add(timeline)
    session.flush()
    if project:
        sync_timeline_owners(session, genesis)
    return timeline


def _head_commit(session: Session, timeline: Timeline) -> TimelineCommit | None:
    if timeline.head_commit_id:
        commit = session.get(TimelineCommit, timeline.head_commit_id)
        if commit is not None:
            return commit
    return session.exec(
        select(TimelineCommit)
        .where(TimelineCommit.timeline_id == timeline.id)
        .order_by(TimelineCommit.seq.desc())
        .limit(1)
    ).first()


def head_commit(session: Session, timeline: Timeline) -> TimelineCommit | None:
    """The timeline's current HEAD commit."""
    return _head_commit(session, timeline)


def append_commit(
    session: Session,
    timeline: Timeline,
    *,
    kind: str,
    message_id: str | None = None,
    beat_id: str | None = None,
    snapshot_after: dict | None = None,
    clock_day: int | None = None,
    clock_phase: str | None = None,
    clock_tick: int | None = None,
    clock_location_id: str | None = None,
    clock_location_label: str | None = None,
    summary: str | None = None,
    journal_entry_id: str | None = None,
    parent_commit_ids: list[str] | None = None,
    sealed: bool = False,
    project: bool = True,
) -> TimelineCommit:
    """Append a complete lived moment and advance HEAD to it."""
    import copy as _copy

    head = _head_commit(session, timeline)
    world = session.get(World, timeline.world_id)
    prior = resolve_moment(session, timeline)
    pointer_only_story = (
        timeline.kind == "story" and snapshot_after is not None and not _has_lived_state(snapshot_after)
    )
    if snapshot_after is None or pointer_only_story:
        state = _snapshot_copy(prior["snapshot"])
        raw_wrapper = snapshot_after if pointer_only_story else None
        clock = state.get("world_clock") if isinstance(state.get("world_clock"), dict) else {}
        clock = _copy.deepcopy(clock)
        if clock_day is not None:
            clock["day"] = clock_day
        if clock_tick is not None:
            clock["tick"] = clock_tick
        elif clock_phase is not None:
            clock["time_of_day"] = clock_phase
            clock["tick"] = None
        if clock_location_id is not None:
            if clock_location_id != clock.get("location_id"):
                clock.pop("location", None)
                clock.pop("sub_location", None)
            clock["location_id"] = clock_location_id
        if clock_location_label is not None:
            old_label = str(clock.get("location") or "").strip()
            if clock_location_label.strip().casefold() != old_label.casefold():
                if clock_location_id is None:
                    clock.pop("location_id", None)
                clock.pop("sub_location", None)
            clock["location"] = clock_location_label
        if clock_location_id is not None or clock_location_label is not None:
            clock.pop("location_needs_linking", None)
        state["world_clock"] = clock
    else:
        state = _extract_lived_state(snapshot_after)
        raw_wrapper = snapshot_after

    from services.world_architect.additions import revision_of

    if kind == "world_introduction":
        if "world_revision" not in state:
            state["world_revision"] = revision_of(prior["snapshot"])
    elif project or "world_revision" not in state:
        state["world_revision"] = revision_of(prior["snapshot"])
    _inherit_missing_clock(state, prior["snapshot"])

    state = _canonicalize_moment_snapshot(
        session,
        timeline,
        world,
        state,
        anchor={
            "clock_day": clock_day,
            "clock_phase": clock_phase,
            "clock_tick": clock_tick,
            "clock_location_id": clock_location_id,
            "clock_location_label": clock_location_label,
        },
        state_is_current=True,
    )
    clock = state["world_clock"]
    commit_snapshot = _story_snapshot_for_write(session, timeline, state, raw_snapshot=raw_wrapper)
    max_seq = int(
        session.exec(
            select(func.coalesce(func.max(TimelineCommit.seq), 0)).where(TimelineCommit.timeline_id == timeline.id)
        ).one()
        or 0
    )
    commit = TimelineCommit(
        timeline_id=timeline.id,
        seq=max_seq + 1,
        parent_commit_ids=(list(parent_commit_ids) if parent_commit_ids is not None else ([head.id] if head else [])),
        kind=kind,
        message_id=message_id,
        beat_id=beat_id,
        snapshot_after=commit_snapshot,
        clock_day=clock["day"],
        clock_phase=clock["time_of_day"],
        clock_tick=clock["tick"],
        clock_location_id=clock.get("location_id"),
        clock_location_label=clock.get("location"),
        summary=summary,
        journal_entry_id=journal_entry_id,
        sealed_at=datetime.now(timezone.utc) if sealed else None,
    )
    session.add(commit)
    session.flush()
    timeline.head_commit_id = commit.id
    timeline.updated_at = datetime.now(timezone.utc)
    session.add(timeline)
    session.flush()
    if project:
        sync_timeline_owners(session, commit)
    return commit


def seal_commit(
    session: Session,
    commit: TimelineCommit,
    *,
    snapshot_after: dict | None = None,
    clock_day: int | None = None,
    clock_phase: str | None = None,
    clock_tick: int | None = None,
    clock_location_id: str | None = None,
    clock_location_label: str | None = None,
    summary: str | None = None,
    journal_entry_id: str | None = None,
) -> TimelineCommit | None:
    """Seal an open commit with its own complete post-turn snapshot."""

    if commit.sealed_at is not None:
        return None
    timeline = session.get(Timeline, commit.timeline_id)
    if timeline is None:
        return None
    world = session.get(World, timeline.world_id)
    head_is_commit = timeline.head_commit_id == commit.id
    base_moment = resolve_moment(session, timeline, at=commit)
    raw_wrapper = snapshot_after if snapshot_after is not None else commit.snapshot_after
    pointer_only_story = (
        timeline.kind == "story" and snapshot_after is not None and not _has_lived_state(snapshot_after)
    )
    if pointer_only_story:
        state = _snapshot_copy(resolve_moment(session, timeline, at=commit)["snapshot"])
    elif snapshot_after is not None:
        state = _extract_lived_state(snapshot_after)
    elif head_is_commit:
        owner = session.get(Chat, timeline.chat_id) if timeline.kind == "chat" and timeline.chat_id else None
        if owner is None and timeline.story_id:
            owner = session.get(Story, timeline.story_id)
        owner_state = getattr(owner, "state_snapshot", None) if owner is not None else None
        state = (
            _snapshot_copy(owner_state)
            if _has_lived_state(owner_state)
            else _extract_lived_state(commit.snapshot_after)
        )
    else:
        state = _extract_lived_state(commit.snapshot_after)
        if not _has_lived_state(commit.snapshot_after):
            state = resolve_moment(session, timeline, at=commit)["snapshot"]
    if not isinstance(state, dict):
        state = {}

    from services.world_architect.additions import revision_of

    base_state = base_moment["snapshot"]
    base_revision = revision_of(base_state)
    _inherit_missing_clock(state, base_state)
    if commit.kind != "world_introduction" or "world_revision" not in state:
        state["world_revision"] = base_revision

    anchor = {
        "clock_day": clock_day if clock_day is not None else commit.clock_day,
        "clock_phase": clock_phase if clock_phase is not None else commit.clock_phase,
        "clock_tick": clock_tick if clock_tick is not None else commit.clock_tick,
        "clock_location_id": (clock_location_id if clock_location_id is not None else commit.clock_location_id),
        "clock_location_label": (
            clock_location_label if clock_location_label is not None else commit.clock_location_label
        ),
    }
    state = _canonicalize_moment_snapshot(
        session,
        timeline,
        world,
        state,
        anchor=anchor,
        state_is_current=_has_lived_state(state),
    )
    clock = state["world_clock"]
    commit.snapshot_after = _story_snapshot_for_write(
        session,
        timeline,
        state,
        raw_snapshot=raw_wrapper,
        owner=session.get(Story, timeline.story_id) if timeline.story_id else None,
    )
    commit.clock_day = clock["day"]
    commit.clock_phase = clock["time_of_day"]
    commit.clock_tick = clock["tick"]
    commit.clock_location_id = clock.get("location_id")
    commit.clock_location_label = clock.get("location")
    if summary is not None:
        commit.summary = summary
    if journal_entry_id is not None:
        commit.journal_entry_id = journal_entry_id
    commit.sealed_at = datetime.now(timezone.utc)
    session.add(commit)
    session.flush()
    sync_timeline_owners(session, commit)
    return commit


def sync_timeline_owners(session: Session, commit: TimelineCommit) -> None:
    """Project the exact HEAD moment onto every linked Chat and Story owner."""
    timeline = session.get(Timeline, commit.timeline_id)
    if timeline is None or timeline.head_commit_id != commit.id:
        return

    moment = resolve_moment(session, timeline, at=commit)
    state = moment["snapshot"]
    world = session.get(World, timeline.world_id)
    clock = state.get("world_clock") if isinstance(state.get("world_clock"), dict) else {}
    day = clock.get("day") if type(clock.get("day")) is int else timeline.start_day
    tick = clock.get("tick") if type(clock.get("tick")) is int else timeline.start_tick
    label = clock.get("location")
    location_id = clock.get("location_id")
    now = datetime.now(timezone.utc)

    chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    if chat is not None:
        chat.state_snapshot = _snapshot_copy(state)
        chat.location_id = location_id
        chat.story_location = label
        chat.story_time = format_clock_tick(world, day, tick)
        chat.updated_at = now
        session.add(chat)

    story = session.get(Story, timeline.story_id) if timeline.story_id else None
    if story is not None:
        story.state_snapshot = _snapshot_copy(state)
        locations = _location_catalog(session, timeline, state, {})
        current_refs = [str(item) for item in (story.location_ids or []) if str(item) in locations]
        if location_id:
            story.location_ids = [location_id] + [item for item in current_refs if item != location_id]
        else:
            story.location_ids = current_refs
        story.updated_at = now
        session.add(story)
    session.flush()


def claim_moment(
    session: Session,
    timeline: Timeline,
    *,
    play_version: int,
    head_commit_id: str | None,
) -> None:
    """Claim one observed moment with a compare-and-swap update."""
    statement = (
        update(Timeline)
        .where(
            Timeline.id == timeline.id,
            Timeline.play_version == play_version,
            Timeline.head_commit_id == head_commit_id,
        )
        .values(play_version=Timeline.play_version + 1)
    )
    result = session.execute(statement)
    if result.rowcount != 1:
        session.rollback()
        current = session.get(Timeline, timeline.id)
        raise WorldConflict(
            "The timeline changed since this moment was read; reload before continuing.",
            field="play_version",
            details={
                "play_version": current.play_version if current is not None else None,
                "head_commit_id": current.head_commit_id if current is not None else None,
            },
        )
    session.refresh(timeline)


def stamp_play(timeline: Timeline, *, at: datetime | None = None) -> None:
    """Record an accepted interactive action without creating a commit."""
    played_at = at or datetime.now(timezone.utc)
    if played_at.tzinfo is None:
        played_at = played_at.replace(tzinfo=timezone.utc)
    else:
        played_at = played_at.astimezone(timezone.utc)
    timeline.last_played_at = played_at


def resolve_moment(
    session: Session,
    timeline: Timeline,
    *,
    at: TimelineCommit | None = None,
) -> dict:
    """Resolve one branch-consistent lived moment without mutating its owners."""
    if at is not None and at.timeline_id != timeline.id:
        raise ValidationError("Commit does not belong to this timeline.", field="commit_id")
    current_head = _head_commit(session, timeline)
    if at is None:
        anchor = current_head
    else:
        anchor = session.get(TimelineCommit, at.id)
        if anchor is None or anchor.timeline_id != timeline.id:
            raise ValidationError("Commit does not belong to this timeline.", field="commit_id")
    tip = tip_commit(session, timeline)
    raw_snapshot, state_commit = snapshot_at(session, anchor) if anchor is not None else (None, None)
    exact_state = bool(anchor is not None and state_commit is not None and state_commit.id == anchor.id)
    approximate = not exact_state

    chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    story = session.get(Story, timeline.story_id) if timeline.story_id else None
    owner = (chat or story) if timeline.kind == "chat" else (story or chat)
    owner_snapshot = getattr(owner, "state_snapshot", None) if owner is not None else None
    owner_place: tuple[str | None, str | None] | None = None
    if isinstance(owner, Chat):
        owner_place = (owner.location_id, owner.story_location)
    elif isinstance(owner, Story):
        refs = owner.location_ids if isinstance(owner.location_ids, list) else []
        owner_place = (str(refs[0]) if refs else None, None)

    live_tip = current_head is not None and tip is not None and current_head.id == tip.id
    no_commits = current_head is None and tip is None
    can_use_owner = (anchor is not None and current_head is not None and anchor.id == current_head.id and live_tip) or (
        anchor is None and no_commits
    )
    state_is_current = exact_state
    if raw_snapshot is None and can_use_owner and _has_lived_state(owner_snapshot):
        raw_snapshot = _snapshot_copy(owner_snapshot)
        state_is_current = True
    state = _extract_lived_state(raw_snapshot) if _has_lived_state(raw_snapshot) else {}
    world = session.get(World, timeline.world_id)
    state = _canonicalize_moment_snapshot(
        session,
        timeline,
        world,
        state,
        anchor=anchor,
        state_is_current=state_is_current,
        genesis=bool(anchor is not None and not (anchor.parent_commit_ids or [])),
        owner_place=owner_place if can_use_owner else None,
    )
    if anchor is not None and current_head is not None and anchor.id == current_head.id:
        state = _time_loop_overlay(state, owner_snapshot, anchor)

    if "scene_character_ids" not in state:
        from services.scene_rules import infer_legacy_company

        infer_legacy_company(session, timeline, anchor, state)

    return {
        "snapshot": state,
        "head_commit_id": anchor.id if anchor is not None else None,
        "play_version": int(timeline.play_version or 0),
        "approximate": approximate,
        "rewound": bool(current_head is not None and tip is not None and current_head.id != tip.id),
    }


def snapshot_at(session: Session, commit: TimelineCommit | None) -> tuple[dict | None, TimelineCommit | None]:
    """Nearest ancestor carrying a lived snapshot, walking first parents.

    Returns `(snapshot, snapshot_commit)`; `(None, None)` when no ancestor has
    one (a story timeline, or a chat timeline whose backfilled/initial commits
    predate snapshot capture — callers mark that result approximate).
    """
    seen: set[str] = set()
    current: TimelineCommit | None = commit
    while current is not None and current.id not in seen:
        seen.add(current.id)
        if _has_lived_state(current.snapshot_after):
            return _snapshot_copy(current.snapshot_after), current
        parents = current.parent_commit_ids or []
        if not parents:
            return None, None
        current = session.get(TimelineCommit, parents[0])
    return None, None


def _batch_snapshot_at(
    session: Session,
    heads: dict[str, TimelineCommit | None],
) -> dict[str, tuple[dict | None, TimelineCommit | None]]:
    """Resolve many first-parent snapshot chains with batched ancestor reads."""
    resolved: dict[str, tuple[dict | None, TimelineCommit | None]] = {}
    pending = {timeline_id: commit for timeline_id, commit in heads.items() if commit is not None}
    visited: dict[str, set[str]] = {timeline_id: set() for timeline_id in pending}
    while pending:
        parent_refs: dict[str, str] = {}
        missing: set[str] = set()
        for timeline_id, current in pending.items():
            if current is None or current.id in visited[timeline_id]:
                resolved[timeline_id] = (None, None)
                continue
            visited[timeline_id].add(current.id)
            if _has_lived_state(current.snapshot_after):
                resolved[timeline_id] = (_snapshot_copy(current.snapshot_after), current)
                continue
            parents = current.parent_commit_ids or []
            if not parents:
                resolved[timeline_id] = (None, None)
                continue
            parent_id = parents[0]
            parent_refs[timeline_id] = parent_id
            missing.add(parent_id)
        if not parent_refs:
            break
        rows = list(session.exec(select(TimelineCommit).where(TimelineCommit.id.in_(missing))).all())
        by_id = {row.id: row for row in rows}
        next_pending: dict[str, TimelineCommit | None] = {}
        for timeline_id, parent_id in parent_refs.items():
            next_pending[timeline_id] = by_id.get(parent_id)
        pending = next_pending
    for timeline_id in heads:
        resolved.setdefault(timeline_id, (None, None))
    return resolved


def fork_timeline(
    session: Session,
    source: Timeline,
    *,
    at_commit: TimelineCommit,
    new_name: str,
    chat_id: str | None = None,
    story_id: str | None = None,
    start_day: int | None = None,
    start_phase: str | None = None,
    start_tick: int | None = None,
    start_location_id: str | None = None,
    start_location_label: str | None = None,
    initial_snapshot: dict | None = None,
) -> Timeline:
    """Create a fork from the resolved state and exact clock of its anchor."""
    if at_commit.timeline_id != source.id:
        raise ValidationError("Commit does not belong to the source timeline.", field="commit_id")
    anchor = session.get(TimelineCommit, at_commit.id)
    if anchor is None or anchor.timeline_id != source.id:
        raise ValidationError("Commit does not belong to the source timeline.", field="commit_id")

    moment = resolve_moment(session, source, at=anchor)
    resolved_snapshot = _snapshot_copy(moment["snapshot"])
    raw_anchor_snapshot, _ = snapshot_at(session, anchor)
    if not raw_anchor_snapshot and not (anchor.parent_commit_ids or []):
        # A legacy empty genesis is a neutral start, not permission to copy the
        # current owner's later inventory into a child branch.
        resolved_snapshot = _canonicalize_moment_snapshot(
            session,
            source,
            session.get(World, source.world_id),
            {},
            anchor=anchor,
            state_is_current=False,
            genesis=True,
        )

    kind = "chat" if chat_id else ("story" if story_id else source.kind)
    clock = resolved_snapshot.get("world_clock") or {}
    target_day = start_day if start_day is not None else clock.get("day", source.start_day)
    target_tick = start_tick if start_tick is not None else clock.get("tick", source.start_tick)
    target_phase = start_phase or clock.get("time_of_day") or source.start_phase
    target_location_id = start_location_id if start_location_id is not None else clock.get("location_id")
    target_location_label = start_location_label if start_location_label is not None else clock.get("location")

    if initial_snapshot is not None and kind == "story":
        wrapper = _wrapper_fields(initial_snapshot)
    else:
        wrapper = _wrapper_fields(anchor.snapshot_after)
        if not wrapper and raw_anchor_snapshot is not None:
            wrapper = _wrapper_fields(raw_anchor_snapshot)
    fork_snapshot = {**wrapper, "state_snapshot": resolved_snapshot} if kind == "story" else resolved_snapshot
    return create_timeline(
        session,
        world_id=source.world_id,
        kind=kind,
        name=new_name,
        chat_id=chat_id,
        story_id=story_id,
        start_day=target_day,
        start_phase=target_phase,
        start_tick=target_tick,
        start_location_id=target_location_id,
        start_location_label=target_location_label,
        forked_from_timeline_id=source.id,
        forked_from_commit_id=anchor.id,
        initial_snapshot=fork_snapshot,
    )


def tip_commit(session: Session, timeline: Timeline) -> TimelineCommit | None:
    """The highest-seq commit — the un-rewound end of the timeline."""
    return session.exec(
        select(TimelineCommit)
        .where(TimelineCommit.timeline_id == timeline.id)
        .order_by(TimelineCommit.seq.desc())
        .limit(1)
    ).first()


def commits_of(session: Session, timeline: Timeline) -> list[TimelineCommit]:
    """All commits in seq order (the spine's data)."""
    return list(
        session.exec(
            select(TimelineCommit).where(TimelineCommit.timeline_id == timeline.id).order_by(TimelineCommit.seq.asc())
        ).all()
    )


def latest_commit(
    session: Session,
    timeline: Timeline,
    *,
    kind: str | None = None,
    open_only: bool = False,
) -> TimelineCommit | None:
    """The newest (highest-seq) commit matching `kind`/`open_only`, or None.

    The Statekeeper seal fallback: HEAD is the wrong row once a newer turn
    has appended (or a world_tick landed after the turn), so the seal step
    resolves its target by kind + sealed state instead of by HEAD. Bounded
    to one row.
    """
    stmt = select(TimelineCommit).where(TimelineCommit.timeline_id == timeline.id)
    if kind is not None:
        stmt = stmt.where(TimelineCommit.kind == kind)
    if open_only:
        stmt = stmt.where(TimelineCommit.sealed_at.is_(None))
    return session.exec(stmt.order_by(TimelineCommit.seq.desc()).limit(1)).first()


def commit_count(session: Session, timeline: Timeline) -> int:
    """Total commits on the timeline (COUNT query — no row materialization)."""
    return int(
        session.exec(select(func.count(TimelineCommit.id)).where(TimelineCommit.timeline_id == timeline.id)).one() or 0
    )


def latest_commits(session: Session, timeline: Timeline, limit: int) -> list[TimelineCommit]:
    """The newest `limit` commits in seq order, fetched with a bounded query.

    The spine renders from the head/tip, so capping at the SQL level (instead
    of loading every commit and slicing in Python) keeps a years-long chat's
    read O(limit) rather than O(history).
    """
    rows = list(
        session.exec(
            select(TimelineCommit)
            .where(TimelineCommit.timeline_id == timeline.id)
            .order_by(TimelineCommit.seq.desc())
            .limit(limit)
        ).all()
    )
    rows.reverse()
    return rows


def commits_before(session: Session, timeline: Timeline, before_seq: int, limit: int) -> list[TimelineCommit]:
    """The newest `limit` commits strictly older than `before_seq`, in seq order.

    Bounded twin of `latest_commits` for the spine's backward paging: the
    "Load earlier commits" window is fetched with `seq < before_seq` at the
    SQL level instead of materializing the whole history and slicing it.
    """
    rows = list(
        session.exec(
            select(TimelineCommit)
            .where(
                TimelineCommit.timeline_id == timeline.id,
                TimelineCommit.seq < before_seq,
            )
            .order_by(TimelineCommit.seq.desc())
            .limit(limit)
        ).all()
    )
    rows.reverse()
    return rows


def timeline_for_chat(session: Session, chat: Chat) -> Timeline | None:
    if chat.timeline_id:
        timeline = session.get(Timeline, chat.timeline_id)
        if timeline is not None:
            return timeline
    return session.exec(select(Timeline).where(Timeline.chat_id == chat.id)).first()


def timeline_for_story(session: Session, story: Story) -> Timeline | None:
    if story.timeline_id:
        timeline = session.get(Timeline, story.timeline_id)
        if timeline is not None:
            return timeline
    return session.exec(select(Timeline).where(Timeline.story_id == story.id)).first()


def resume_by_world(session: Session, world_ids: list[str]) -> dict[str, dict]:
    """Choose and project each world's last intentionally played live owner."""
    requested = list(dict.fromkeys(str(world_id) for world_id in world_ids if world_id))
    if not requested:
        return {}

    joined = session.exec(
        select(Timeline, TimelineCommit, Chat, Story)
        .select_from(Timeline)
        .outerjoin(
            TimelineCommit,
            and_(TimelineCommit.id == Timeline.head_commit_id, TimelineCommit.timeline_id == Timeline.id),
        )
        .outerjoin(
            Chat,
            and_(Chat.id == Timeline.chat_id, Chat.world_id == Timeline.world_id),
        )
        .outerjoin(
            Story,
            and_(Story.id == Timeline.story_id, Story.world_id == Timeline.world_id),
        )
        .where(Timeline.world_id.in_(requested), Timeline.status == "active")
    ).all()

    candidates: dict[str, dict] = {}
    for timeline, head, chat, story in joined:
        if timeline.kind == "chat" and chat is None:
            continue
        if timeline.kind == "story" and (story is None or story.is_archived):
            continue
        if timeline.kind not in ("chat", "story"):
            continue
        candidates[timeline.id] = {
            "timeline": timeline,
            "head": head,
            "chat": chat,
            "story": story,
        }
    if not candidates:
        return {}

    timeline_ids = list(candidates)
    latest_seq = (
        select(
            TimelineCommit.timeline_id.label("timeline_id"),
            func.max(TimelineCommit.seq).label("max_seq"),
        )
        .where(TimelineCommit.timeline_id.in_(timeline_ids))
        .group_by(TimelineCommit.timeline_id)
        .subquery()
    )
    tip_rows = list(
        session.exec(
            select(TimelineCommit).join(
                latest_seq,
                and_(
                    TimelineCommit.timeline_id == latest_seq.c.timeline_id,
                    TimelineCommit.seq == latest_seq.c.max_seq,
                ),
            )
        ).all()
    )
    tips = {commit.timeline_id: commit for commit in tip_rows}
    for timeline_id, item in candidates.items():
        if item["head"] is None:
            item["head"] = tips.get(timeline_id)
        item["tip"] = tips.get(timeline_id)

    snapshot_pairs = _batch_snapshot_at(
        session,
        {timeline_id: item["head"] for timeline_id, item in candidates.items()},
    )

    def as_utc(value):
        if not isinstance(value, datetime):
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    stamped: dict[str, list[tuple[datetime, str]]] = {}
    legacy_worlds: set[str] = set()
    for timeline_id, item in candidates.items():
        timeline = item["timeline"]
        played = as_utc(timeline.last_played_at)
        if played is not None:
            stamped.setdefault(timeline.world_id, []).append((played, timeline_id))
        else:
            legacy_worlds.add(timeline.world_id)

    chosen: dict[str, tuple[dict, datetime | None, bool]] = {}
    for world_id, rows in stamped.items():
        _played, timeline_id = max(rows, key=lambda row: (row[0], row[1]))
        chosen[world_id] = (candidates[timeline_id], _played, False)

    legacy_candidates = [
        item
        for item in candidates.values()
        if item["timeline"].world_id in legacy_worlds and item["timeline"].last_played_at is None
    ]
    activity_by_chat: dict[str, datetime] = {}
    chat_ids = list({item["chat"].id for item in legacy_candidates if item["chat"] is not None})
    if chat_ids:
        authored_prose = and_(
            Message.role == MessageRole.STORY,
            Message.kind == MessageKind.PROSE,
            Message.message_metadata["authored_by"].as_string() == "user",
            Message.message_metadata["skip_state_update"].as_boolean().is_not(True),
        )
        activity_rows = session.exec(
            select(Message.chat_id, func.max(Message.created_at))
            .where(Message.chat_id.in_(chat_ids), or_(Message.role == MessageRole.USER, authored_prose))
            .group_by(Message.chat_id)
        ).all()
        activity_by_chat = {
            owner_id: as_utc(at) for owner_id, at in activity_rows if owner_id and as_utc(at) is not None
        }

    activity_by_story: dict[str, datetime] = {}
    story_ids = list({item["story"].id for item in legacy_candidates if item["story"] is not None})
    if story_ids:
        activity_rows = session.exec(
            select(StoryChapter.story_id, func.max(StoryBeat.created_at))
            .join(StoryBeat, StoryBeat.chapter_id == StoryChapter.id)
            .where(StoryChapter.story_id.in_(story_ids), StoryBeat.role == "user")
            .group_by(StoryChapter.story_id)
        ).all()
        activity_by_story = {
            owner_id: as_utc(at) for owner_id, at in activity_rows if owner_id and as_utc(at) is not None
        }

    activity_by_timeline: dict[str, datetime] = {}
    created_by_timeline: dict[str, datetime | None] = {}
    provisioned: dict[str, bool] = {}
    for timeline_id, item in candidates.items():
        timeline = item["timeline"]
        chat, story = item["chat"], item["story"]
        activity = activity_by_chat.get(chat.id) if chat is not None else None
        if story is not None:
            story_activity = activity_by_story.get(story.id)
            if story_activity is not None and (activity is None or story_activity > activity):
                activity = story_activity
        if activity is not None:
            activity_by_timeline[timeline_id] = activity
        owner = chat if timeline.kind == "chat" else story
        created_by_timeline[timeline_id] = as_utc(getattr(owner, "created_at", None)) or as_utc(timeline.created_at)
        raw_snapshot, _source = snapshot_pairs[timeline_id]
        if raw_snapshot is None:
            owner_snapshot = getattr(owner, "state_snapshot", None) if owner is not None else None
            lived = _extract_lived_state(owner_snapshot)
            provisioned[timeline_id] = bool(
                isinstance(owner_snapshot, dict)
                and owner_snapshot.get("provisioned") is True
                or lived.get("provisioned") is True
            )
        else:
            lived = _extract_lived_state(raw_snapshot)
            provisioned[timeline_id] = bool(raw_snapshot.get("provisioned") is True or lived.get("provisioned") is True)

    for world_id in legacy_worlds:
        if world_id in chosen:
            continue
        played_ids = [
            timeline_id
            for timeline_id, item in candidates.items()
            if item["timeline"].world_id == world_id and timeline_id in activity_by_timeline
        ]
        if played_ids:
            timeline_id = max(
                played_ids,
                key=lambda item_id: (activity_by_timeline[item_id], item_id),
            )
            chosen[world_id] = (candidates[timeline_id], activity_by_timeline[timeline_id], True)
            continue
        created_ids = [
            timeline_id
            for timeline_id, item in candidates.items()
            if item["timeline"].world_id == world_id and not provisioned.get(timeline_id, False)
        ]
        if created_ids:
            timeline_id = max(
                created_ids,
                key=lambda item_id: (
                    created_by_timeline[item_id] or datetime.min.replace(tzinfo=timezone.utc),
                    item_id,
                ),
            )
            chosen[world_id] = (candidates[timeline_id], created_by_timeline[timeline_id], True)

    if not chosen:
        return {}
    worlds = {world.id: world for world in session.exec(select(World).where(World.id.in_(list(chosen)))).all()}
    location_cache: dict[tuple[str, int], dict] = {}
    result: dict[str, dict] = {}
    for world_id, (item, played_at, fallback) in chosen.items():
        timeline = item["timeline"]
        head = item["head"]
        tip = item["tip"]
        chat, story = item["chat"], item["story"]
        owner = chat if timeline.kind == "chat" else story
        raw_snapshot, state_commit = snapshot_pairs[timeline.id]
        exact_state = bool(head is not None and state_commit is not None and state_commit.id == head.id)
        owner_snapshot = getattr(owner, "state_snapshot", None) if owner is not None else None
        live_tip = head is not None and tip is not None and head.id == tip.id
        no_commits = head is None and tip is None
        can_use_owner = live_tip or no_commits
        state_current = exact_state
        owner_place = None
        if isinstance(owner, Chat):
            owner_place = (owner.location_id, owner.story_location)
        elif isinstance(owner, Story):
            refs = owner.location_ids if isinstance(owner.location_ids, list) else []
            owner_place = (str(refs[0]) if refs else None, None)
        if raw_snapshot is None and can_use_owner and _has_lived_state(owner_snapshot):
            raw_snapshot = _snapshot_copy(owner_snapshot)
            state_current = True
        state = _extract_lived_state(raw_snapshot) if _has_lived_state(raw_snapshot) else {}
        world = worlds.get(world_id)
        locations = _location_catalog(session, timeline, state, location_cache)
        state = _canonicalize_moment_snapshot(
            session,
            timeline,
            world,
            state,
            anchor=head,
            state_is_current=state_current,
            genesis=bool(head is not None and not (head.parent_commit_ids or [])),
            owner_place=owner_place if can_use_owner else None,
            locations=locations,
        )
        clock = state.get("world_clock") if isinstance(state.get("world_clock"), dict) else {}
        stamp = as_utc(played_at)
        owner_name = getattr(owner, "name", None) or getattr(owner, "title", None) or ""
        result[world_id] = {
            "timeline_id": timeline.id,
            "chat_id": timeline.chat_id,
            "story_id": timeline.story_id,
            "name": timeline.name or owner_name,
            "persona_name": getattr(owner, "persona_name", None),
            "day": clock.get("day"),
            "tick": clock.get("tick"),
            "phase": clock.get("time_of_day"),
            "location": clock.get("location"),
            "played_at": stamp.isoformat() if stamp is not None else None,
            "approximate": bool(fallback or not exact_state),
        }
    return result


def current_head_seq(session: Session, timeline_id: str | None) -> int | None:
    """Return the integer `seq` of the timeline's current HEAD commit, or None."""
    if not timeline_id:
        return None
    tl = session.get(Timeline, timeline_id)
    if tl is None:
        return None
    head = head_commit(session, tl)
    return int(head.seq) if head is not None else None


def timeline_ancestry_ceilings(session: Session, timeline_id: str | None) -> dict[str, int | None]:
    """Return `{reachable_timeline_id: max_visible_seq}` for a timeline and its fork ancestors.

    - Active timeline ceiling is its current `head_commit.seq` (None means 0 commits yet,
      so only `commit_seq IS NULL` rows from that timeline remain visible).
    - Each ancestor timeline's ceiling is the `seq` of the commit this branch forked from,
      preventing post-fork future events on a parent branch from leaking into a child.
    """
    if not timeline_id:
        return {}
    ceilings: dict[str, int | None] = {}
    visited: set[str] = set()
    cur_id: str | None = timeline_id
    pending_ceiling: int | None = None
    use_head = True
    while cur_id and cur_id not in visited:
        visited.add(cur_id)
        tl = session.get(Timeline, cur_id)
        if tl is None:
            break
        if use_head:
            head = head_commit(session, tl)
            ceilings[cur_id] = int(head.seq) if head is not None else 0
            use_head = False
        else:
            ceilings[cur_id] = pending_ceiling if pending_ceiling is not None else 0
        parent_tl_id = tl.forked_from_timeline_id
        if parent_tl_id and tl.forked_from_commit_id:
            fork_commit = session.get(TimelineCommit, tl.forked_from_commit_id)
            pending_ceiling = int(fork_commit.seq) if fork_commit is not None else 0
        else:
            pending_ceiling = None
        cur_id = parent_tl_id
    return ceilings


def timeline_visibility_clause(model, ceilings: dict[str, int | None] | None):
    """Build a SQLAlchemy predicate restricting commit-scoped rows to visible ancestry.

    Canon/legacy rows (`timeline_id IS NULL`) are always visible. When `ceilings`
    is empty (no active timeline), only Canon/legacy rows are returned so unattached
    reads never pull private memories from an unrelated timeline run.
    """
    clauses = [model.timeline_id.is_(None)]
    if ceilings:
        for tl_id, max_seq in ceilings.items():
            if max_seq is None:
                clauses.append(and_(model.timeline_id == tl_id, model.commit_seq.is_(None)))
            else:
                clauses.append(
                    and_(
                        model.timeline_id == tl_id,
                        or_(model.commit_seq.is_(None), model.commit_seq <= int(max_seq)),
                    )
                )
    return or_(*clauses)


def append_time_jump(
    session: Session,
    timeline: Timeline,
    *,
    day: int,
    tick: int | None = None,
    phase: str | None = None,
    location_label: str | None = None,
    location_id: str | None = None,
    summary: str | None = None,
) -> TimelineCommit:
    """Append a time_jump whose full Chat or Story state matches its clock."""
    import copy as _copy

    head = _head_commit(session, timeline)
    tip = tip_commit(session, timeline)
    if head is not None and tip is not None and head.id != tip.id:
        raise ValidationError(
            "Timeline is rewound (HEAD is behind the tip); move HEAD to the tip or fork before a time jump."
        )
    world = session.get(World, timeline.world_id)
    cal = resolve_calendar(world)
    if tick is not None:
        if type(tick) is not int or not 0 <= tick < cal["ticks_per_day"]:
            raise ValidationError(f"tick {tick!r} is outside this world's day (0..{cal['ticks_per_day'] - 1})")
        new_tick = tick
    elif phase is not None:
        new_tick = tick_of_phase(cal, validate_phase(world, phase))
    else:
        current = resolve_moment(session, timeline)["snapshot"].get("world_clock", {})
        current_tick = current.get("tick") if isinstance(current, dict) else None
        new_tick = _valid_tick(current_tick, cal)
        if new_tick is None:
            new_tick = timeline.start_tick
    new_phase = phase_at_tick(cal, new_tick)
    new_day = min(int(day), 2_147_483_647) if type(day) is int and day >= 1 else 1

    state = _snapshot_copy(resolve_moment(session, timeline)["snapshot"])
    clock = state.get("world_clock") if isinstance(state.get("world_clock"), dict) else {}
    clock = _copy.deepcopy(clock)
    clock["day"] = new_day
    clock["tick"] = new_tick
    clock["time_of_day"] = new_phase
    if location_id is not None:
        if location_id != clock.get("location_id") and location_label is None:
            clock.pop("location", None)
            clock.pop("sub_location", None)
        clock["location_id"] = location_id
    if location_label is not None:
        if location_label.strip().casefold() != str(clock.get("location") or "").strip().casefold():
            if location_id is None:
                clock.pop("location_id", None)
            clock.pop("sub_location", None)
        clock["location"] = location_label
    if location_id is not None or location_label is not None:
        clock.pop("location_needs_linking", None)
    state["world_clock"] = clock
    state = _canonicalize_moment_snapshot(
        session,
        timeline,
        world,
        state,
        anchor={
            "clock_day": new_day,
            "clock_tick": new_tick,
            "clock_phase": new_phase,
            "clock_location_id": location_id,
            "clock_location_label": location_label,
        },
        state_is_current=True,
    )
    clock = state["world_clock"]
    return append_commit(
        session,
        timeline,
        kind="time_jump",
        snapshot_after=state,
        clock_day=clock["day"],
        clock_phase=clock["time_of_day"],
        clock_tick=clock["tick"],
        clock_location_id=clock.get("location_id"),
        clock_location_label=clock.get("location"),
        summary=summary or f"Time jump to {format_clock_tick(world, clock['day'], clock['tick'])}",
        sealed=True,
    )


def _extract_lived_state(snapshot: dict | None) -> dict:
    """Normalize chat (flat) and story (nested `state_snapshot`) snapshots into one dict."""

    if not _has_lived_state(snapshot):
        return {}
    nested = snapshot.get("state_snapshot")
    lived = nested if isinstance(nested, dict) else snapshot
    return _snapshot_copy(lived)


def build_world_timeline_graph(
    session: Session,
    world_id: str,
    *,
    commits_per_timeline: int = 120,
) -> dict:
    """Return the full Git-style commit DAG for every Timeline in `world_id`."""
    from core.exceptions import NotFoundError

    world = session.get(World, world_id)
    if world is None:
        raise NotFoundError("World", world_id)
    cal = resolve_calendar(world)

    timelines = list(
        session.exec(
            select(Timeline)
            .where(Timeline.world_id == world_id)
            .order_by(Timeline.created_at.asc(), Timeline.id.asc())
            .limit(100)
        ).all()
    )

    # Bounded per-timeline reads (I-1, the I-10 pattern): the old code
    # materialized every commit of every timeline (incl. snapshot_after,
    # never serialized) and windowed in Python. The newest
    # `commits_per_timeline` rows per timeline plus a COUNT and a single
    # head lookup produce the identical payload. Restored 2026-12-14
    # (audit B-9: the overhaul commit reverted this to load-all).
    edges: list[dict] = []
    lane_payloads: list[dict] = []
    for t in timelines:
        window = latest_commits(session, t, commits_per_timeline)
        total = commit_count(session, t)
        head_seq = None
        if t.head_commit_id:
            head_row = session.get(TimelineCommit, t.head_commit_id)
            head_seq = head_row.seq if head_row is not None else None
        tip = window[-1] if window else None

        if t.forked_from_commit_id and window:
            edges.append(
                {
                    "kind": "fork",
                    "from_commit_id": t.forked_from_commit_id,
                    "from_timeline_id": t.forked_from_timeline_id,
                    "to_commit_id": window[0].id,
                    "to_timeline_id": t.id,
                }
            )

        serialized_commits = []
        for c in window:
            parents = list(c.parent_commit_ids or [])
            if len(parents) >= 2:
                edges.append(
                    {
                        "kind": "merge",
                        "from_commit_id": parents[1],
                        "to_commit_id": c.id,
                        "to_timeline_id": t.id,
                    }
                )
            serialized_commits.append(
                {
                    "id": c.id,
                    "timeline_id": t.id,
                    "seq": c.seq,
                    "kind": c.kind,
                    "parent_commit_ids": parents,
                    "message_id": c.message_id,
                    "beat_id": c.beat_id,
                    "clock_day": c.clock_day,
                    "clock_phase": c.clock_phase,
                    "clock_tick": c.clock_tick,
                    "clock_location_id": c.clock_location_id,
                    "clock_location_label": c.clock_location_label,
                    "summary": c.summary,
                    "journal_entry_id": c.journal_entry_id,
                    "is_head": c.id == t.head_commit_id,
                    "is_abandoned_future": head_seq is not None and c.seq > head_seq,
                    "created_at": c.created_at.isoformat() if c.created_at else None,
                }
            )

        lane_payloads.append(
            {
                "id": t.id,
                "kind": t.kind,
                "chat_id": t.chat_id,
                "story_id": t.story_id,
                "name": t.name or ("Untitled Story" if t.kind == "story" else "Untitled Chat"),
                "status": t.status,
                "world_id": t.world_id,
                "start_day": t.start_day,
                "start_tick": t.start_tick,
                "start_phase": t.start_phase,
                "start_location_label": t.start_location_label,
                "forked_from_timeline_id": t.forked_from_timeline_id,
                "forked_from_commit_id": t.forked_from_commit_id,
                "head_commit_id": t.head_commit_id,
                "head_seq": head_seq,
                "tip_commit_id": tip.id if tip else None,
                "commit_count": total,
                "commits": serialized_commits,
            }
        )

    return {
        "world_id": world.id,
        "world_name": world.name,
        "calendar": cal,
        "timelines": lane_payloads,
        "edges": edges,
    }


_MERGE_SCALAR_KEYS = (
    "character_mood",
    "current_activity",
    "character_outfit",
    "relationship_status",
    "emotional_tone",
    "physical_condition",
    "weather",
    "social_status",
)


def _check_merge_cross_world(session: Session, target: Timeline, source: Timeline) -> bool:
    if target.world_id == source.world_id:
        return False
    from services.world_ownership import crossover_grant

    if (
        crossover_grant(session, source.world_id, target.world_id) is None
        and crossover_grant(session, target.world_id, source.world_id) is None
    ):
        raise ValidationError("Cross-world merge requires an active crossover grant between the two worlds.")
    return True


def _reconcile_snapshots(
    target_snap: dict, source_snap: dict, *, strategy: str = "target_wins"
) -> tuple[dict, dict, list[dict]]:
    import copy as _copy

    merged = _copy.deepcopy(target_snap)
    diff: dict = {"added_inventory": [], "added_quests": [], "updated_fields": {}, "merged_relationships": []}
    conflicts: list[dict] = []

    # 1. Union inventory & quests
    t_inv = list(merged.get("inventory") or [])
    t_inv_low = {str(x).strip().lower() for x in t_inv}
    for item in source_snap.get("inventory") or []:
        s = str(item).strip()
        if s and s.lower() not in t_inv_low:
            t_inv.append(item)
            t_inv_low.add(s.lower())
            diff["added_inventory"].append(s)
    merged["inventory"] = t_inv

    t_q = list(merged.get("quests_and_goals") or [])
    t_q_low = {str(x).strip().lower() for x in t_q}
    for q in source_snap.get("quests_and_goals") or []:
        s = str(q).strip()
        if s and s.lower() not in t_q_low:
            t_q.append(s)
            t_q_low.add(s.lower())
            diff["added_quests"].append(s)
    merged["quests_and_goals"] = t_q

    # 2. Relationships union/reconcile by target_name
    rel_map: dict[str, dict] = {}
    for r in merged.get("relationships") or []:
        if isinstance(r, dict) and r.get("target_name"):
            rel_map[str(r["target_name"]).strip().lower()] = _copy.deepcopy(r)
    for r in source_snap.get("relationships") or []:
        if not isinstance(r, dict) or not r.get("target_name"):
            continue
        k = str(r["target_name"]).strip().lower()
        if k not in rel_map:
            rel_map[k] = _copy.deepcopy(r)
            diff["merged_relationships"].append(r["target_name"])
        elif strategy == "source_wins":
            rel_map[k] = _copy.deepcopy(r)
            diff["merged_relationships"].append(r["target_name"])
    merged["relationships"] = list(rel_map.values())

    # 3. Scalar fields
    for key in _MERGE_SCALAR_KEYS:
        tv = target_snap.get(key)
        sv = source_snap.get(key)
        if sv and not tv:
            merged[key] = sv
            diff["updated_fields"][key] = {"from": None, "to": sv}
        elif sv and tv and str(sv).strip() != str(tv).strip():
            chosen = sv if strategy == "source_wins" else tv
            merged[key] = chosen
            conflicts.append({"field": key, "target_value": tv, "source_value": sv, "resolved": chosen})
            if chosen != tv:
                diff["updated_fields"][key] = {"from": tv, "to": chosen}

    # 4. World clock + chronology log union
    t_wc = _copy.deepcopy(target_snap.get("world_clock")) if isinstance(target_snap.get("world_clock"), dict) else {}
    s_wc = _copy.deepcopy(source_snap.get("world_clock")) if isinstance(source_snap.get("world_clock"), dict) else {}
    base_wc = s_wc if (strategy == "source_wins" and s_wc) else (t_wc or s_wc)
    chrono = list(t_wc.get("chronology_log") or [])
    seen_ev = {(e.get("day"), e.get("event")) for e in chrono if isinstance(e, dict)}
    for ev in s_wc.get("chronology_log") or []:
        if isinstance(ev, dict) and (ev.get("day"), ev.get("event")) not in seen_ev:
            chrono.append(ev)
            seen_ev.add((ev.get("day"), ev.get("event")))
    if base_wc:
        base_wc["chronology_log"] = chrono[-50:]
        merged["world_clock"] = base_wc

    return merged, diff, conflicts


def preview_timeline_merge(
    session: Session,
    target_timeline: Timeline,
    *,
    source_timeline: Timeline,
    source_commit: TimelineCommit | None = None,
    strategy: str = "target_wins",
) -> dict:
    """Preview a two-parent Git-style merge of `source_timeline` into `target_timeline`."""
    if target_timeline.id == source_timeline.id:
        raise ValidationError("Cannot merge a timeline into itself.")
    if strategy not in ("target_wins", "source_wins"):
        raise ValidationError("strategy must be 'target_wins' or 'source_wins'")
    cross_world = _check_merge_cross_world(session, target_timeline, source_timeline)

    target_head = _head_commit(session, target_timeline)
    src_commit = source_commit or _head_commit(session, source_timeline)
    if target_head is None or src_commit is None:
        raise ValidationError("Both source and target timelines must have at least one commit.")

    t_state = resolve_moment(session, target_timeline, at=target_head)["snapshot"]
    s_state = resolve_moment(session, source_timeline, at=src_commit)["snapshot"]

    merged, diff, conflicts = _reconcile_snapshots(t_state, s_state, strategy=strategy)
    suggested_summary = (
        f"Merged '{source_timeline.name or 'branch'}' (#{src_commit.seq}) into '{target_timeline.name or 'timeline'}'"
    )

    return {
        "target_timeline_id": target_timeline.id,
        "target_head_commit_id": target_head.id,
        "source_timeline_id": source_timeline.id,
        "source_commit_id": src_commit.id,
        "cross_world": cross_world,
        "strategy": strategy,
        "merged_snapshot": merged,
        "diff": diff,
        "conflicts": conflicts,
        "suggested_summary": suggested_summary,
    }


def execute_timeline_merge(
    session: Session,
    target_timeline: Timeline,
    *,
    source_timeline: Timeline,
    source_commit: TimelineCommit | None = None,
    strategy: str = "target_wins",
    summary: str | None = None,
    record_canon: bool = True,
) -> dict:
    """Execute a two-parent merge and project its resolved lived snapshot."""
    import copy as _copy

    head = _head_commit(session, target_timeline)
    tip = tip_commit(session, target_timeline)
    if head is not None and tip is not None and head.id != tip.id:
        raise ValidationError("Target timeline is rewound (HEAD is behind tip); rewind to tip or fork before merging.")

    preview = preview_timeline_merge(
        session,
        target_timeline,
        source_timeline=source_timeline,
        source_commit=source_commit,
        strategy=strategy,
    )
    merged_state = _copy.deepcopy(preview["merged_snapshot"])
    merge_summary = (summary or "").strip() or preview["suggested_summary"]
    world = session.get(World, target_timeline.world_id)
    wc = merged_state.get("world_clock") if isinstance(merged_state.get("world_clock"), dict) else {}
    now = datetime.now(timezone.utc)
    chrono = list(wc.get("chronology_log") or [])
    chrono.append(
        {
            "day": wc.get("day", head.clock_day or 1),
            "tick": wc.get("tick", head.clock_tick),
            "time": wc.get("time_of_day", head.clock_phase),
            "location": wc.get("location"),
            "event": merge_summary,
            "timestamp": now.isoformat(),
        }
    )
    wc["chronology_log"] = chrono[-50:]
    merged_state["world_clock"] = wc

    journal_entry_id: str | None = None
    if record_canon and world is not None:
        try:
            from core.entities import LorebookEntry
            from services.world_onboarding_service import ensure_canon_book

            canon_book = ensure_canon_book(session, world)
            entry = LorebookEntry(
                lorebook_id=canon_book.id,
                keys=[target_timeline.name or "timeline", source_timeline.name or "branch", "merge"],
                content=f"[Timeline Convergence]\n{merge_summary}",
                category="canon",
                tags=["timeline-merge"],
                enabled=True,
                constant=False,
                created_at=now,
                updated_at=now,
            )
            session.add(entry)
            session.flush()
            journal_entry_id = entry.id
        except Exception as exc:
            logger.warning("merge_canon_entry_failed", error=str(exc))
            journal_entry_id = None

    merge_commit = append_commit(
        session,
        target_timeline,
        kind="merge",
        parent_commit_ids=[preview["target_head_commit_id"], preview["source_commit_id"]],
        snapshot_after=merged_state,
        clock_day=wc.get("day") if type(wc.get("day")) is int else head.clock_day,
        clock_phase=wc.get("time_of_day") or head.clock_phase,
        clock_tick=wc.get("tick") if type(wc.get("tick")) is int else head.clock_tick,
        clock_location_id=wc.get("location_id"),
        clock_location_label=wc.get("location"),
        summary=merge_summary,
        journal_entry_id=journal_entry_id,
        sealed=True,
    )
    owner_chat = session.get(Chat, target_timeline.chat_id) if target_timeline.chat_id else None
    if owner_chat is not None:
        try:
            from services.chat_utils import insert_world_state_marker

            insert_world_state_marker(
                session,
                owner_chat.id,
                {"summary": merge_summary, "location": owner_chat.story_location, "time": owner_chat.story_time},
            )
        except Exception as exc:
            logger.warning("merge_world_state_marker_failed", chat_id=owner_chat.id, error=str(exc))
    session.commit()
    return {
        "commit_id": merge_commit.id,
        "seq": merge_commit.seq,
        "parent_commit_ids": merge_commit.parent_commit_ids,
        "summary": merge_commit.summary,
        "journal_entry_id": journal_entry_id,
        "cross_world": preview["cross_world"],
        "diff": preview["diff"],
        "conflicts": preview["conflicts"],
    }
