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

from sqlalchemy import func
from sqlmodel import Session, select

from core.entities import Chat, Location, Story, Timeline, TimelineCommit, World
from core.exceptions import ValidationError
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
) -> Timeline:
    """Create a Timeline (+ genesis commit) and stamp the owner's mirror column.

    Exactly one of `chat_id`/`story_id` must be set, matching `kind`. The
    owner row must already exist (it is re-fetched and its `timeline_id`
    stamped); callers create the Chat/Story first, in the same transaction.
    """
    if kind == "chat" and not chat_id:
        raise ValidationError("chat timeline requires chat_id")
    if kind == "story" and not story_id:
        raise ValidationError("story timeline requires story_id")
    if kind not in ("chat", "story"):
        raise ValidationError(f"unknown timeline kind: {kind!r}")

    _world = session.get(World, world_id)
    _cal = resolve_calendar(_world)
    if isinstance(start_tick, int):
        if not 0 <= start_tick < _cal["ticks_per_day"]:
            raise ValidationError(
                f"start_tick {start_tick} is outside this world's day ({_cal['ticks_per_day']} ticks)"
            )
        _resolved_tick = start_tick
        _resolved_phase = phase_at_tick(_cal, start_tick)
    else:
        _resolved_phase = validate_phase(_world, start_phase or DEFAULT_START_PHASE)
        _resolved_tick = tick_of_phase(_cal, _resolved_phase)
    timeline = Timeline(
        world_id=world_id,
        kind=kind,
        chat_id=chat_id,
        story_id=story_id,
        name=name or "",
        forked_from_timeline_id=forked_from_timeline_id,
        forked_from_commit_id=forked_from_commit_id,
        # Bounded to the PG INTEGER range: an unbounded start_day overflows
        # on insert against Postgres (SQLite masks it).
        start_day=start_day if isinstance(start_day, int) and 1 <= start_day <= 2_147_483_647 else 1,
        start_phase=_resolved_phase or DEFAULT_START_PHASE,
        start_tick=_resolved_tick,
        start_location_id=start_location_id,
        start_location_label=resolve_start_location_label(
            session,
            start_location_id=start_location_id,
            start_location_label=start_location_label,
        ),
    )
    session.add(timeline)
    session.flush()

    owner = session.get(Chat, chat_id) if chat_id else session.get(Story, story_id)
    if owner is not None:
        owner.timeline_id = timeline.id
        session.add(owner)

    import copy as _copy

    genesis = TimelineCommit(
        timeline_id=timeline.id,
        seq=1,
        parent_commit_ids=[],
        kind="system",
        summary=GENESIS_SUMMARY,
        snapshot_after=_copy.deepcopy(initial_snapshot)
        if isinstance(initial_snapshot, dict) and initial_snapshot
        else None,
        clock_day=timeline.start_day,
        clock_phase=timeline.start_phase,
        clock_tick=timeline.start_tick,
        clock_location_id=timeline.start_location_id,
        clock_location_label=timeline.start_location_label,
        sealed_at=datetime.now(timezone.utc),
    )
    session.add(genesis)
    session.flush()

    timeline.head_commit_id = genesis.id
    session.add(timeline)
    session.flush()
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
) -> TimelineCommit:
    """Append a commit after the current head and advance HEAD to it.

    `seq` is head.seq + 1 (genesis is 1); parents default to `[head]` — the
    list shape leaves room for a future merge commit. Chat-turn commits are
    appended open (`sealed=False`) and stamped by the statekeeper via
    `seal_commit`; story commits pass `sealed=True` / `snapshot_after` inline.
    """
    head = _head_commit(session, timeline)
    _world = session.get(World, timeline.world_id)
    try:
        _clock_day = max(1, int(clock_day)) if clock_day is not None else None
    except (TypeError, ValueError, OverflowError) as exc:
        # Tolerant by contract (B-32) — but a garbage clock_day here means a
        # caller bug; say so instead of silently storing None.
        logger.debug("append_commit_bad_clock_day", clock_day=repr(clock_day), error=str(exc))
        _clock_day = None
    if _clock_day is not None and _clock_day > 2_147_483_647:
        _clock_day = 2_147_483_647
    _clock_phase = snap_phase(_world, clock_phase) if clock_phase is not None else None
    _clock_tick = clock_tick if isinstance(clock_tick, int) else None
    if _clock_tick is not None:
        # Tick authoritative: the stored phase label derives from it.
        _clock_phase = phase_at_tick(resolve_calendar(_world), _clock_tick)
    elif _clock_phase is not None:
        _clock_tick = tick_of_phase(resolve_calendar(_world), _clock_phase)
    from sqlalchemy import func

    max_seq = int(
        session.exec(
            select(func.coalesce(func.max(TimelineCommit.seq), 0)).where(
                TimelineCommit.timeline_id == timeline.id
            )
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
        snapshot_after=snapshot_after,
        clock_day=_clock_day,
        clock_phase=_clock_phase,
        clock_tick=_clock_tick,
        clock_location_id=clock_location_id,
        clock_location_label=clock_location_label,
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
    """Stamp an open commit's post-turn state. No-op if already sealed.

    Returns the commit when stamped, `None` when it was already sealed (the
    statekeeper's seal call is best-effort; a double-seal is not an error).
    Only fields passed as non-None overwrite, so a partial seal keeps what
    `append_commit` recorded.
    """
    if commit.sealed_at is not None:
        return None
    if snapshot_after is not None:
        # Preserve the append-time (entry) snapshot: it is the state this turn
        # STARTED from, and the only record of it once the seal overwrites
        # `snapshot_after` with the post-turn state. It belongs on the parent
        # commit when the parent has none yet (turn 1: the genesis commit
        # becomes "state at timeline start", so branching from the first user
        # message resolves to the initial state instead of HEAD).
        if commit.snapshot_after and commit.parent_commit_ids:
            parent = session.get(TimelineCommit, commit.parent_commit_ids[0])
            if parent is not None and not parent.snapshot_after:
                parent.snapshot_after = commit.snapshot_after
                session.add(parent)
        commit.snapshot_after = snapshot_after
    _seal_world = None
    if clock_phase is not None or clock_tick is not None:
        _seal_tl = session.get(Timeline, commit.timeline_id)
        _seal_world = session.get(World, _seal_tl.world_id) if _seal_tl is not None else None
    if clock_day is not None:
        try:
            _sealed_day = max(1, int(clock_day))
        except (TypeError, ValueError, OverflowError) as exc:
            logger.debug("seal_commit_bad_clock_day", clock_day=repr(clock_day), error=str(exc))
            _sealed_day = None
        if _sealed_day is not None:
            commit.clock_day = min(_sealed_day, 2_147_483_647)
    if isinstance(clock_tick, int):
        # Tick authoritative: phase label derives from it.
        commit.clock_tick = clock_tick
        commit.clock_phase = phase_at_tick(resolve_calendar(_seal_world), clock_tick)
    elif clock_phase is not None:
        commit.clock_phase = snap_phase(_seal_world, clock_phase)
        commit.clock_tick = tick_of_phase(resolve_calendar(_seal_world), commit.clock_phase)
    if clock_location_id is not None:
        commit.clock_location_id = clock_location_id
    if clock_location_label is not None:
        commit.clock_location_label = clock_location_label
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
    """Keep linked Chat and Story owners aligned on a shared Timeline.

    When a single `Timeline` row backs both a Live Chat and a Narrative Story
    mode, sealing a commit on either side mirrors the authoritative lived
    `state_snapshot`, clock, and location onto the sibling owner so switching
    modes never shows stale state.
    """
    import copy as _copy

    timeline = session.get(Timeline, commit.timeline_id)
    if timeline is None or not (timeline.chat_id and timeline.story_id):
        return
    # Never mirror a non-HEAD commit onto the live chat/story owners: a late
    # post-turn updater sealing an older commit would otherwise roll back the
    # live clock and wipe consequence_threads written by newer pulses/beats.
    live_head = head_commit(session, timeline)
    if live_head is not None and live_head.id != commit.id and (commit.seq or 0) < (live_head.seq or 0):
        return
    snap = commit.snapshot_after
    if not isinstance(snap, dict):
        return
    lived = snap["state_snapshot"] if isinstance(snap.get("state_snapshot"), dict) else snap
    if not isinstance(lived, dict) or not lived:
        return
    now = datetime.now(timezone.utc)
    wc = lived.get("world_clock") if isinstance(lived.get("world_clock"), dict) else {}
    cand_day = wc.get("day") if isinstance(wc.get("day"), int) else None
    cand_tick = wc.get("tick") if isinstance(wc.get("tick"), int) else None

    def _merge_forward(existing_snap: dict | None, incoming: dict) -> dict:
        out = _copy.deepcopy(incoming)
        if not isinstance(existing_snap, dict):
            return out
        ewc = existing_snap.get("world_clock") if isinstance(existing_snap.get("world_clock"), dict) else {}
        e_day = ewc.get("day") if isinstance(ewc.get("day"), int) else 0
        e_tick = ewc.get("tick") if isinstance(ewc.get("tick"), int) else 0
        if cand_day is not None and (cand_day, cand_tick or 0) < (e_day, e_tick):
            out["world_clock"] = _copy.deepcopy(ewc)
        if not out.get("consequence_threads") and existing_snap.get("consequence_threads"):
            out["consequence_threads"] = _copy.deepcopy(existing_snap["consequence_threads"])
        if not out.get("world_flags") and existing_snap.get("world_flags"):
            out["world_flags"] = _copy.deepcopy(existing_snap["world_flags"])
        return out

    chat = session.get(Chat, timeline.chat_id)
    if chat is not None:
        chat.state_snapshot = _merge_forward(chat.state_snapshot, lived)
        if commit.clock_location_id:
            chat.location_id = commit.clock_location_id
        if commit.clock_location_label:
            chat.story_location = commit.clock_location_label
        eff_phase = (chat.state_snapshot.get("world_clock") or {}).get("time_of_day") or commit.clock_phase
        if eff_phase:
            chat.story_time = eff_phase
        chat.updated_at = now
        session.add(chat)
    story = session.get(Story, timeline.story_id)
    if story is not None:
        story.state_snapshot = _merge_forward(story.state_snapshot, lived)
        story.updated_at = now
        session.add(story)
    session.flush()


def snapshot_at(session: Session, commit: TimelineCommit | None) -> tuple[dict | None, TimelineCommit | None]:
    """Nearest ancestor (incl. self) carrying a snapshot, walking first parents.

    Returns `(snapshot, snapshot_commit)`; `(None, None)` when no ancestor has
    one (a story timeline, or a chat timeline whose backfilled/initial commits
    predate snapshot capture — callers mark that result approximate).
    """
    seen: set[str] = set()
    current: TimelineCommit | None = commit
    while current is not None and current.id not in seen:
        seen.add(current.id)
        if current.snapshot_after:
            return current.snapshot_after, current
        parents = current.parent_commit_ids or []
        if not parents:
            return None, None
        current = session.get(TimelineCommit, parents[0])
    return None, None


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
    """Create the forked Timeline row pointing at the anchor commit.

    The caller creates the new Chat/Story row first and passes its id. Start
    fields default to the anchor commit's clock, then the source timeline's
    start — a fork begins where it diverged, not at the original Day 1.

    Cross-kind lineage is first-class: a chat started from a story (or a story
    compiled from a chat) forks ACROSS kinds, so the new timeline's `kind`
    follows the new owner, not the source.
    """
    kind = "chat" if chat_id else ("story" if story_id else source.kind)
    resolved_tick = (
        start_tick
        if start_tick is not None
        else (at_commit.clock_tick if at_commit.clock_tick is not None else source.start_tick)
    )
    return create_timeline(
        session,
        world_id=source.world_id,
        kind=kind,
        name=new_name,
        chat_id=chat_id,
        story_id=story_id,
        start_day=start_day if start_day is not None else (at_commit.clock_day or source.start_day),
        start_phase=start_phase or at_commit.clock_phase or source.start_phase,
        start_tick=resolved_tick,
        start_location_id=start_location_id or at_commit.clock_location_id or source.start_location_id,
        start_location_label=(start_location_label or at_commit.clock_location_label or source.start_location_label),
        forked_from_timeline_id=source.id,
        forked_from_commit_id=at_commit.id,
        initial_snapshot=initial_snapshot,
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
    from sqlalchemy import and_, or_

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
    """Append a `time_jump` commit: the clock is SET, not advanced.

    Time travel / time skip in-fiction: the story clock jumps to an
    explicit (day, tick) — any direction, including backwards past the
    tip's clock. This is not a rewind: HEAD stays at the tip, nothing is
    restored or abandoned, and the jump is itself a commit the spine can
    fork/rewind from. A rewound timeline (HEAD behind tip) is refused —
    jumping would rewrite the abandoned future's clock lineage; rewind
    forward (or fork) first.

    `tick` wins over `phase` (phase derived from tick); neither given
    keeps the current tick-of-day. The owner's live snapshot clock is
    rewritten to the jump target so HUD and prompt agree with the commit.
    Caller owns the transaction.
    """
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
        if not isinstance(tick, int) or not 0 <= tick < cal["ticks_per_day"]:
            raise ValidationError(f"tick {tick!r} is outside this world's day (0..{cal['ticks_per_day'] - 1})")
        new_tick = tick
        new_phase = phase_at_tick(cal, new_tick)
    elif phase is not None:
        new_phase = validate_phase(world, phase)
        new_tick = tick_of_phase(cal, new_phase)
    else:
        new_tick = head.clock_tick if head is not None and head.clock_tick is not None else 0
        new_phase = phase_at_tick(cal, new_tick)
    # PG INTEGER ceiling (B-6): a huge jump day would overflow clock_day
    # on insert and put an arbitrary-precision int in the snapshot.
    # Restored 2026-12-14 (audit B-9: overhaul commit dropped the clamp).
    new_day = min(int(day), 2_147_483_647) if isinstance(day, int) and day >= 1 else 1

    owner = (
        session.get(Chat, timeline.chat_id)
        if timeline.chat_id
        else (session.get(Story, timeline.story_id) if timeline.story_id else None)
    )
    snapshot_after = None
    if owner is not None and timeline.kind == "chat":
        snap = _copy.deepcopy(getattr(owner, "state_snapshot", None) or {})
        clock = snap.get("world_clock") if isinstance(snap.get("world_clock"), dict) else {}
        clock["day"] = new_day
        clock["tick"] = new_tick
        clock["time_of_day"] = new_phase
        if location_label:
            clock["location"] = location_label
        snap["world_clock"] = clock
        owner.state_snapshot = snap
        owner.story_time = format_clock_tick(world, new_day, new_tick)
        if location_label:
            owner.story_location = location_label
        session.add(owner)
        snapshot_after = _copy.deepcopy(snap)

    return append_commit(
        session,
        timeline,
        kind="time_jump",
        snapshot_after=snapshot_after,
        clock_day=new_day,
        clock_phase=new_phase,
        clock_tick=new_tick,
        clock_location_id=location_id,
        clock_location_label=location_label,
        summary=summary or f"Time jump to {format_clock_tick(world, new_day, new_tick)}",
        sealed=True,
    )


def _extract_lived_state(snapshot: dict | None) -> dict:
    """Normalize chat (flat) and story (nested `state_snapshot`) snapshots into one dict."""
    import copy as _copy

    if not isinstance(snapshot, dict):
        return {}
    nested = snapshot.get("state_snapshot")
    if isinstance(nested, dict):
        return _copy.deepcopy(nested)
    return _copy.deepcopy(snapshot)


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

    t_owner = (
        session.get(Chat, target_timeline.chat_id)
        if target_timeline.chat_id
        else (session.get(Story, target_timeline.story_id) if target_timeline.story_id else None)
    )
    s_owner = (
        session.get(Chat, source_timeline.chat_id)
        if source_timeline.chat_id
        else (session.get(Story, source_timeline.story_id) if source_timeline.story_id else None)
    )

    t_commit_snap, _ = snapshot_at(session, target_head)
    s_commit_snap, _ = snapshot_at(session, src_commit)

    t_state = _extract_lived_state(t_commit_snap or getattr(t_owner, "state_snapshot", None))
    s_state = _extract_lived_state(s_commit_snap or getattr(s_owner, "state_snapshot", None))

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
    """Execute a two-parent merge commit into `target_timeline` and update live state."""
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
    merged_state = preview["merged_snapshot"]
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
            "location": wc.get("location", head.clock_location_label),
            "event": merge_summary,
            "timestamp": now.isoformat(),
        }
    )
    wc["chronology_log"] = chrono[-50:]
    merged_state["world_clock"] = wc

    # Optional Canon Chronicle entry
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
            # The merge still proceeds without the canon journal entry; say
            # so (B-7) instead of silently reporting a journal-less merge.
            # Restored 2026-12-14 (audit B-9).
            logger.warning("merge_canon_entry_failed", error=str(exc))
            journal_entry_id = None

    owner_chat = session.get(Chat, target_timeline.chat_id) if target_timeline.chat_id else None
    owner_story = session.get(Story, target_timeline.story_id) if target_timeline.story_id else None
    if owner_chat is not None:
        owner_chat.state_snapshot = _copy.deepcopy(merged_state)
        if wc.get("location"):
            owner_chat.story_location = wc["location"]
        if isinstance(wc.get("day"), int) and isinstance(wc.get("tick"), int):
            owner_chat.story_time = format_clock_tick(world, wc["day"], wc["tick"])
        owner_chat.updated_at = now
        session.add(owner_chat)
        try:
            from services.chat_utils import insert_world_state_marker

            insert_world_state_marker(
                session,
                owner_chat.id,
                {"summary": merge_summary, "location": owner_chat.story_location, "time": owner_chat.story_time},
            )
        except Exception as exc:
            logger.warning("merge_world_state_marker_failed", chat_id=owner_chat.id, error=str(exc))
    elif owner_story is not None:
        owner_story.state_snapshot = _copy.deepcopy(merged_state)
        owner_story.updated_at = now
        session.add(owner_story)

    commit_snapshot = (
        _copy.deepcopy(merged_state)
        if owner_chat is not None
        else {"memory": getattr(owner_story, "memory", None), "state_snapshot": _copy.deepcopy(merged_state)}
    )
    merge_commit = append_commit(
        session,
        target_timeline,
        kind="merge",
        parent_commit_ids=[preview["target_head_commit_id"], preview["source_commit_id"]],
        snapshot_after=commit_snapshot,
        clock_day=wc.get("day") if isinstance(wc.get("day"), int) else head.clock_day,
        clock_phase=wc.get("time_of_day") or head.clock_phase,
        clock_tick=wc.get("tick") if isinstance(wc.get("tick"), int) else head.clock_tick,
        clock_location_id=head.clock_location_id,
        clock_location_label=wc.get("location") or head.clock_location_label,
        summary=merge_summary,
        journal_entry_id=journal_entry_id,
        sealed=True,
    )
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
