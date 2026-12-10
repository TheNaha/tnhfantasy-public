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
        count = len(DEFAULT_CALENDAR_PHASES)
        phases = [
            {"name": name, "start_tick": (i * ticks_per_day) // count} for i, name in enumerate(DEFAULT_CALENDAR_PHASES)
        ]

    phases.sort(key=lambda band: band["start_tick"])
    return {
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

    genesis = TimelineCommit(
        timeline_id=timeline.id,
        seq=1,
        parent_commit_ids=[],
        kind="system",
        summary=GENESIS_SUMMARY,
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
    commit = TimelineCommit(
        timeline_id=timeline.id,
        seq=(head.seq + 1) if head else 1,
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
    return commit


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
    start_location_id: str | None = None,
    start_location_label: str | None = None,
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
    return create_timeline(
        session,
        world_id=source.world_id,
        kind=kind,
        name=new_name,
        chat_id=chat_id,
        story_id=story_id,
        start_day=start_day if start_day is not None else (at_commit.clock_day or source.start_day),
        start_phase=start_phase or at_commit.clock_phase or source.start_phase,
        start_location_id=start_location_id or at_commit.clock_location_id or source.start_location_id,
        start_location_label=(start_location_label or at_commit.clock_location_label or source.start_location_label),
        forked_from_timeline_id=source.id,
        forked_from_commit_id=at_commit.id,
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


def commit_count(session: Session, timeline: Timeline) -> int:
    """Total commits on the timeline (COUNT query — no row materialization)."""
    return int(
        session.exec(
            select(func.count(TimelineCommit.id)).where(TimelineCommit.timeline_id == timeline.id)
        ).one()
        or 0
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
