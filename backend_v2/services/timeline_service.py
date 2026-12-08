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

from sqlmodel import Session, select

from core.entities import Chat, Location, Story, Timeline, TimelineCommit, World
from core.exceptions import ValidationError

DEFAULT_START_PHASE = "Evening"
DEFAULT_START_LOCATION_LABEL = "Starting Scene"
GENESIS_SUMMARY = "Timeline begins"
DEFAULT_CALENDAR_PHASES = ["Dawn", "Morning", "Midday", "Afternoon", "Evening", "Night"]
DEFAULT_DAY_NOUN = "Day"


def calendar_phases(world) -> list[str]:
    """The world's ordered phase labels, or the default vocabulary when unset."""
    cal = getattr(world, "calendar", None) if world is not None else None
    if not isinstance(cal, dict):
        return list(DEFAULT_CALENDAR_PHASES)
    phases = cal.get("phases")
    if not isinstance(phases, (list, tuple)):
        return list(DEFAULT_CALENDAR_PHASES)
    cleaned = [p for p in phases if isinstance(p, str) and p.strip()]
    return cleaned or list(DEFAULT_CALENDAR_PHASES)


def calendar_day_noun(world) -> str:
    """The world's word for a day, or the default when unset."""
    cal = getattr(world, "calendar", None) if world is not None else None
    if isinstance(cal, dict):
        noun = cal.get("day_noun")
        if isinstance(noun, str) and noun.strip():
            return noun
    return DEFAULT_DAY_NOUN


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
    """Advance `steps` phases from (day, phase), wrapping into subsequent days."""
    if steps < 0:
        raise ValidationError("steps must be >= 0")
    phases = calendar_phases(world)
    try:
        cur_day = int(day)
    except (TypeError, ValueError):
        cur_day = 1
    cur_day = max(1, cur_day)
    idx = phases.index(snap_phase(world, phase))
    wraps, new_idx = divmod(idx + steps, len(phases))
    return cur_day + wraps, phases[new_idx]


def format_clock(world, day: int, phase: str) -> str:
    """The display clock string (`Chat.story_time` shape) for a day/phase."""
    try:
        cur_day = int(day)
    except (TypeError, ValueError):
        cur_day = 1
    return f"{calendar_day_noun(world)} {max(1, cur_day)}, {snap_phase(world, phase)}"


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
    _resolved_phase = validate_phase(_world, start_phase or DEFAULT_START_PHASE)
    timeline = Timeline(
        world_id=world_id,
        kind=kind,
        chat_id=chat_id,
        story_id=story_id,
        name=name or "",
        forked_from_timeline_id=forked_from_timeline_id,
        forked_from_commit_id=forked_from_commit_id,
        start_day=start_day if isinstance(start_day, int) and start_day >= 1 else 1,
        start_phase=_resolved_phase or DEFAULT_START_PHASE,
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
        select(TimelineCommit).where(TimelineCommit.timeline_id == timeline.id).order_by(TimelineCommit.seq.desc())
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
    _clock_day = max(1, int(clock_day)) if clock_day is not None else None
    _clock_phase = snap_phase(_world, clock_phase) if clock_phase is not None else None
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
    if clock_phase is not None:
        _seal_tl = session.get(Timeline, commit.timeline_id)
        _seal_world = session.get(World, _seal_tl.world_id) if _seal_tl is not None else None
    if clock_day is not None:
        commit.clock_day = max(1, int(clock_day))
    if clock_phase is not None:
        commit.clock_phase = snap_phase(_seal_world, clock_phase)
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
        select(TimelineCommit).where(TimelineCommit.timeline_id == timeline.id).order_by(TimelineCommit.seq.desc())
    ).first()


def commits_of(session: Session, timeline: Timeline) -> list[TimelineCommit]:
    """All commits in seq order (the spine's data)."""
    return list(
        session.exec(
            select(TimelineCommit).where(TimelineCommit.timeline_id == timeline.id).order_by(TimelineCommit.seq.asc())
        ).all()
    )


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
