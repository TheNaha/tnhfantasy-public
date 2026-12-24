"""Timeline endpoints: rewind, reads, and the story fork twin.

Distinct from `timeline.py` (the /timeline Activity feed aggregating events
across entities). These routes serve the first-class Timeline rows: HEAD
movement (rewind), the spine reads the UI renders, and story branching.

Router registration lives in `__init__.py` with prefix `/timelines`; the
chat/story-scoped reads hang off `/chats` and `/stories` paths here so all
timeline reads sit in one module.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlmodel import Session, select
from sqlalchemy import func
from api.deps import get_session
from core.entities import (
    Chat,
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
from core.exceptions import NotFoundError, ValidationError, WorldConflict
from infrastructure.logging import get_logger
from services import timeline_service
from services.updater_service import coerce_int

logger = get_logger("timelines")

router = APIRouter()

# Spine payload cap. A chat timeline gains one commit per turn forever;
# shipping the whole history on every read grows without bound. The UI
# renders from the head/tip (recent activity + rewind targets), so the
# newest commits are what matter — `total_commits`/`truncated` tell the
# client when the list is partial. Full pagination is a frontend-adopted
# follow-up (additive query params then); the cap keeps the payload sane
# meanwhile.
SPINE_COMMIT_LIMIT = 500


def _timeline_payload(session: Session, timeline: Timeline, *, before_seq: int | None = None) -> dict:
    # Bounded at the SQL level (2026-12-10 I-10 merged with backward paging):
    # the payload used to load EVERY commit and slice the newest 500 in
    # Python. `before_seq` windows to the SPINE_COMMIT_LIMIT commits strictly
    # older than that seq so the spine can page back; the default (no
    # cursor) is the newest window. Both fetches are SQL-bounded.
    total_commits = timeline_service.commit_count(session, timeline)
    if before_seq is not None:
        window_total = int(
            session.exec(
                select(func.count(TimelineCommit.id)).where(
                    TimelineCommit.timeline_id == timeline.id,
                    TimelineCommit.seq < before_seq,
                )
            ).one()
            or 0
        )
        commits = timeline_service.commits_before(session, timeline, before_seq, SPINE_COMMIT_LIMIT)
    else:
        window_total = total_commits
        commits = timeline_service.latest_commits(session, timeline, SPINE_COMMIT_LIMIT)
    truncated = total_commits > SPINE_COMMIT_LIMIT
    has_older = window_total > len(commits)
    # The head's seq when HEAD is rewound far back on a long timeline it
    # falls outside the capped window, and the spine header renders
    # "rewound to #<seq>" — a missing head rendered literally "#undefined".
    # One indexed lookup instead of scanning the full history.
    head_seq = None
    if timeline.head_commit_id:
        head_commit = session.get(TimelineCommit, timeline.head_commit_id)
        head_seq = head_commit.seq if head_commit is not None else None
    # Tip describes the whole timeline, not the window: an older page's last
    # commit is not the tip, and `isRewound` compares head against tip.
    tip = (
        timeline_service.tip_commit(session, timeline) if before_seq is not None else (commits[-1] if commits else None)
    )
    forks = session.exec(select(Timeline).where(Timeline.forked_from_timeline_id == timeline.id)).all()
    # One batched branch lookup for all forks instead of a get per fork.
    fork_chat_ids = [f.chat_id for f in forks if f.chat_id]
    branch_by_chat: dict[str, str | None] = {}
    if fork_chat_ids:
        branch_by_chat = {
            c.id: c.active_branch_id for c in session.exec(select(Chat).where(Chat.id.in_(fork_chat_ids))).all()
        }
    world = session.get(World, timeline.world_id) if timeline.world_id else None
    cal = timeline_service.resolve_calendar(world)
    return {
        "timeline": {
            "id": timeline.id,
            "kind": timeline.kind,
            "chat_id": timeline.chat_id,
            "story_id": timeline.story_id,
            "name": timeline.name,
            "status": timeline.status,
            "world_id": timeline.world_id,
            "forked_from_timeline_id": timeline.forked_from_timeline_id,
            "forked_from_commit_id": timeline.forked_from_commit_id,
            "head_commit_id": timeline.head_commit_id,
            "play_version": timeline.play_version,
            "start_day": timeline.start_day,
            "start_phase": timeline.start_phase,
            "start_location_id": timeline.start_location_id,
            "start_location_label": timeline.start_location_label,
            "start_tick": timeline.start_tick,
            "day_noun": cal["day_noun"],
            "era_name": cal["era_name"],
            "epoch_year": cal["epoch_year"],
            "epoch_day_index": cal["epoch_day_index"],
            "days_per_year": cal["days_per_year"],
            "hours_per_day": cal["hours_per_day"],
            "minutes_per_hour": cal["minutes_per_hour"],
            "ticks_per_day": cal["ticks_per_day"],
            "phases": cal["phases"],
        },
        "commits": [
            {
                "id": c.id,
                "seq": c.seq,
                "kind": c.kind,
                "parent_commit_ids": c.parent_commit_ids or [],
                "message_id": c.message_id,
                "beat_id": c.beat_id,
                "clock_day": c.clock_day,
                "clock_phase": c.clock_phase,
                "clock_tick": c.clock_tick,
                "clock_location_id": c.clock_location_id,
                "clock_location_label": c.clock_location_label,
                "summary": c.summary,
                "journal_entry_id": c.journal_entry_id,
                "sealed": c.sealed_at is not None,
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in commits
        ],
        "forks": [
            {
                "timeline_id": f.id,
                "chat_id": f.chat_id,
                "story_id": f.story_id,
                "kind": f.kind,
                "name": f.name,
                "forked_from_commit_id": f.forked_from_commit_id,
                "branch_id": branch_by_chat.get(f.chat_id) if f.chat_id else None,
            }
            for f in forks
        ],
        "head_commit_id": timeline.head_commit_id,
        "head_seq": head_seq,
        "tip_commit_id": tip.id if tip else None,
        "total_commits": total_commits,
        "truncated": truncated,
        "has_older": has_older,
        "oldest_seq": commits[0].seq if commits else None,
    }


@router.get("/chats/{chat_id}/timeline")
def get_chat_timeline(chat_id: str, before_seq: int | None = None, session: Session = Depends(get_session)):
    chat = session.get(Chat, chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    timeline = timeline_service.timeline_for_chat(session, chat)
    if timeline is None:
        raise NotFoundError("Timeline", chat_id)
    return _timeline_payload(session, timeline, before_seq=before_seq)


@router.get("/stories/{story_id}/timeline")
def get_story_timeline(story_id: str, before_seq: int | None = None, session: Session = Depends(get_session)):
    story = session.get(Story, story_id)
    if not story:
        raise NotFoundError("Story", story_id)
    timeline = timeline_service.timeline_for_story(session, story)
    if timeline is None:
        raise NotFoundError("Timeline", story_id)
    return _timeline_payload(session, timeline, before_seq=before_seq)


def _moment_values(session: Session, timeline: Timeline, commit: TimelineCommit, moment: dict) -> dict:
    """Clock and place projection supplied by the canonical moment resolver."""
    lived = timeline_service._extract_lived_state(moment.get("snapshot") if isinstance(moment, dict) else None)
    lived = lived if isinstance(lived, dict) else {}
    clock = lived.get("world_clock") if isinstance(lived.get("world_clock"), dict) else {}
    world = session.get(World, timeline.world_id) if timeline.world_id else None
    calendar = timeline_service.resolve_calendar(world)
    day = clock.get("day") if isinstance(clock.get("day"), int) else None
    if day is None:
        day = commit.clock_day if isinstance(commit.clock_day, int) else timeline.start_day
    tick = clock.get("tick") if isinstance(clock.get("tick"), int) else None
    if tick is None:
        tick = commit.clock_tick if isinstance(commit.clock_tick, int) else timeline.start_tick
    phase = clock.get("time_of_day") if isinstance(clock.get("time_of_day"), str) else None
    if isinstance(tick, int):
        phase = timeline_service.phase_at_tick(calendar, tick)
    elif not phase:
        phase = commit.clock_phase or timeline.start_phase
        tick = timeline_service.tick_of_phase(calendar, phase)
    location_id = clock.get("location_id") if "location_id" in clock else commit.clock_location_id
    if "location_id" not in clock and location_id is None and commit.seq == 1:
        location_id = timeline.start_location_id
    location_label = clock.get("location") if "location" in clock else commit.clock_location_label
    if not isinstance(location_label, str) or not location_label.strip():
        location_label = timeline.start_location_label if commit.seq == 1 else "Approximate scene"
    return {
        "day": max(1, int(day or 1)),
        "tick": tick,
        "phase": phase,
        "location_id": location_id,
        "location_label": location_label,
        "world": world,
        "lived": lived,
    }


def _snapshot_with_lived_state(
    snapshot: dict | None, lived: dict, *, story: Story | None = None, tip: bool = False
) -> dict:
    """Replace lived state while retaining the Story snapshot wrapper."""
    if isinstance(snapshot, dict) and isinstance(snapshot.get("state_snapshot"), dict):
        wrapped = copy.deepcopy(snapshot)
        wrapped["state_snapshot"] = copy.deepcopy(lived)
        return wrapped
    wrapper = {
        key: copy.deepcopy(snapshot[key])
        for key in ("memory", "chapter_id", "beat_id")
        if isinstance(snapshot, dict) and key in snapshot
    }
    if story is not None and tip and "memory" not in wrapper:
        wrapper["memory"] = story.memory
    wrapper["state_snapshot"] = copy.deepcopy(lived)
    return wrapper


def _first_parent_commits(session: Session, timeline: Timeline, end_commit: TimelineCommit) -> list[TimelineCommit]:
    rows = session.exec(
        select(TimelineCommit).where(
            TimelineCommit.timeline_id == timeline.id,
            TimelineCommit.seq <= end_commit.seq,
        )
    ).all()
    by_id = {row.id: row for row in rows}
    chain = []
    seen: set[str] = set()
    current = end_commit
    while current is not None and current.id not in seen:
        seen.add(current.id)
        chain.append(current)
        parents = current.parent_commit_ids or []
        if not parents:
            break
        current = by_id.get(parents[0])
    chain.reverse()
    return chain


def _path_messages(
    session: Session, chat: Chat | None, timeline: Timeline, commit: TimelineCommit | None, limit: int
) -> list[Message]:
    """Read a small transcript tail bound to the commit's reachable path."""
    if chat is None or commit is None or limit <= 0:
        return []
    chain = _first_parent_commits(session, timeline, commit)
    source_ids = [row.message_id for row in reversed(chain) if row.message_id][: limit * 2]
    if not source_ids:
        return []
    messages = list(session.exec(select(Message).where(Message.chat_id == chat.id, Message.id.in_(source_ids))).all())
    parents = {row.parent_id for row in messages if row.parent_id}
    if parents:
        messages.extend(session.exec(select(Message).where(Message.chat_id == chat.id, Message.id.in_(parents))).all())
    unique = {message.id: message for message in messages}
    rows = sorted(unique.values(), key=lambda message: (message.created_at, message.id))
    from services.chat_utils import filter_messages_for_timeline_head
    from services.world_knowledge import visible_messages

    return visible_messages(filter_messages_for_timeline_head(rows), viewer="persona")[-limit:]


def _set_world_clock(lived: dict, *, day: int, tick: int, phase: str, location_id, location_label):
    result = copy.deepcopy(lived) if isinstance(lived, dict) else {}
    clock = copy.deepcopy(result.get("world_clock")) if isinstance(result.get("world_clock"), dict) else {}
    clock.update(day=day, tick=tick, time_of_day=phase)
    clock["location_id"] = location_id
    clock["location"] = location_label
    result["world_clock"] = clock
    return result


class RewindRequest(BaseModel):
    commit_id: str
    play_version: int | None = Field(default=None, ge=0)
    mode: str = "standard"  # "standard" | "time_loop"
    retain_inventory: bool = False
    # Stored verbatim into the snapshot and re-injected into later prompts.
    loop_note: str | None = Field(default=None, max_length=2000)


@router.post("/timelines/{timeline_id}/rewind")
def rewind_timeline(timeline_id: str, data: RewindRequest, session: Session = Depends(get_session)):
    """Move HEAD and restore every linked owner from the selected moment."""
    if data.mode not in ("standard", "time_loop"):
        raise ValidationError("mode must be 'standard' or 'time_loop'", field="mode")

    timeline = session.get(Timeline, timeline_id)
    if not timeline:
        raise NotFoundError("Timeline", timeline_id)
    target = session.get(TimelineCommit, data.commit_id)
    if not target or target.timeline_id != timeline.id:
        raise NotFoundError("TimelineCommit", data.commit_id)

    head = timeline_service.head_commit(session, timeline)
    from_seq = head.seq if head is not None else None
    chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    story = session.get(Story, timeline.story_id) if timeline.story_id else None
    current_moment = timeline_service.resolve_moment(session, timeline)
    target_moment = timeline_service.resolve_moment(session, timeline, at=target)
    current_snapshot = timeline_service._extract_lived_state(current_moment.get("snapshot"))
    restored_snapshot = timeline_service._extract_lived_state(target_moment.get("snapshot"))
    current_snapshot = current_snapshot if isinstance(current_snapshot, dict) else {}
    restored_snapshot = restored_snapshot if isinstance(restored_snapshot, dict) else {}
    approximate = bool(target_moment.get("approximate"))
    current_loop = current_snapshot.get("time_loop") if isinstance(current_snapshot.get("time_loop"), dict) else {}
    has_target_loop_overlay = coerce_int(current_loop.get("to_seq"), -1) == target.seq
    is_noop = data.mode == "standard" and head is not None and head.id == target.id and not has_target_loop_overlay
    expected_version = data.play_version if data.play_version is not None else timeline.play_version
    if is_noop:
        if expected_version != timeline.play_version:
            raise WorldConflict(
                "The timeline changed since it was loaded; reload before rewinding.",
                field="play_version",
                details={"play_version": timeline.play_version, "head_commit_id": timeline.head_commit_id},
            )
        return {
            "timeline_id": timeline.id,
            "head_commit_id": target.id,
            "mode": data.mode,
            "loop_count": None,
            "snapshot_approximate": approximate,
            "play_version": timeline.play_version,
        }

    if has_target_loop_overlay:
        # Time-loop carryover exists only on the owner. A normal rewind to the
        # same commit discards it by reading the immutable commit snapshot.
        raw_target, _ = timeline_service.snapshot_at(session, target)
        raw_lived = timeline_service._extract_lived_state(raw_target)
        if isinstance(raw_lived, dict) and any(key not in {"memory", "chapter_id", "beat_id"} for key in raw_lived):
            restored_snapshot = raw_lived
        else:
            restored_snapshot = copy.deepcopy(restored_snapshot)
            for key in ("time_loop", "user_skills", "inventory"):
                restored_snapshot.pop(key, None)

    now = datetime.now(timezone.utc)
    loop_count = 0
    if data.mode == "time_loop":
        base_snapshot = copy.deepcopy(restored_snapshot)
        loop_count = coerce_int(current_loop.get("loop_count"), 0) + 1
        retained_skills = list(base_snapshot.get("user_skills") or [])
        seen_skills = {str(skill).strip().casefold() for skill in retained_skills}
        for skill in current_snapshot.get("user_skills") or []:
            key = str(skill).strip().casefold()
            if key and key not in seen_skills:
                retained_skills.append(skill)
                seen_skills.add(key)
        if retained_skills:
            base_snapshot["user_skills"] = retained_skills

        if data.retain_inventory and isinstance(current_snapshot.get("inventory"), list):
            retained_inventory = list(base_snapshot.get("inventory") or [])
            seen_inventory = {str(item).strip().casefold() for item in retained_inventory}
            for item in current_snapshot["inventory"]:
                key = str(item).strip().casefold()
                if key and key not in seen_inventory:
                    retained_inventory.append(item)
                    seen_inventory.add(key)
            base_snapshot["inventory"] = retained_inventory
            # Reconcile retained instances by ID. A key the persona took in the future
            # cannot remain on the table as a second, independently usable key.
            retained = {o["id"]: o for o in base_snapshot.get("objects") or [] if isinstance(o, dict) and o.get("id")}
            for obj in current_snapshot.get("objects") or []:
                if isinstance(obj, dict) and obj.get("id") and obj.get("holder") == "persona":
                    retained[obj["id"]] = copy.deepcopy(obj)
            if retained:
                base_snapshot["objects"] = list(retained.values())

        retained_memories = list(current_loop.get("retained_memories") or [])
        world_clock = (
            current_snapshot.get("world_clock") if isinstance(current_snapshot.get("world_clock"), dict) else {}
        )
        for event in (world_clock.get("chronology_log") or [])[-5:]:
            if (
                isinstance(event, dict)
                and event.get("event")
                and ("audience" not in event or "persona" in event["audience"] or "public" in event["audience"])
            ):
                memory = f"Day {event.get('day', '?')}: {event['event']}"
                if memory not in retained_memories:
                    retained_memories.append(memory)
        base_snapshot["time_loop"] = {
            "loop_count": loop_count,
            "from_seq": from_seq,
            "to_seq": target.seq,
            "retained_inventory": bool(data.retain_inventory),
            "retained_memories": retained_memories,
            "note": (data.loop_note or "").strip() or None,
            "triggered_at": now.isoformat(),
        }
        restored_snapshot = base_snapshot

    try:
        timeline_service.claim_moment(
            session,
            timeline,
            play_version=expected_version,
            head_commit_id=head.id if head is not None else None,
        )
        timeline.head_commit_id = target.id
        timeline.updated_at = now
        session.add(timeline)
        session.flush()
        # The same projection writes Chat-only, Story-only, and shared owners;
        # the selected commit itself remains immutable.
        timeline_service.sync_timeline_owners(session, target)

        if data.mode == "time_loop" or has_target_loop_overlay:
            for owner in (chat, story):
                if owner is not None:
                    owner.state_snapshot = copy.deepcopy(restored_snapshot)
                    owner.updated_at = now
                    session.add(owner)

        timeline_service.stamp_play(timeline, at=now)
        session.add(timeline)
        if chat is not None:
            if data.mode == "time_loop":
                marker_text = (
                    f"— time loop #{loop_count}: returned to {target.kind} #{target.seq} "
                    "(persona retains future memories) —"
                )
            else:
                marker_text = (
                    f"— rewound to {target.kind} #{target.seq} —"
                    if not approximate
                    else "— rewound (state approximate) —"
                )
            session.add(
                Message(
                    chat_id=chat.id,
                    role=MessageRole.SYSTEM,
                    kind=MessageKind.SYSTEM,
                    content=marker_text,
                    created_at=now,
                    message_metadata={
                        "timeline_rewind": {
                            "mode": data.mode,
                            "loop_count": loop_count if data.mode == "time_loop" else None,
                            "retain_inventory": bool(data.retain_inventory),
                            "from_commit_id": head.id if head else None,
                            "from_seq": from_seq,
                            "to_commit_id": target.id,
                            "to_seq": target.seq,
                            "at_seq": target.seq,
                            "target_message_id": target.message_id,
                            "target_created_at": target.created_at.isoformat() if target.created_at else None,
                            "snapshot_approximate": approximate,
                        }
                    },
                )
            )
        session.commit()
    except Exception:
        session.rollback()
        raise

    return {
        "timeline_id": timeline.id,
        "head_commit_id": target.id,
        "mode": data.mode,
        "loop_count": loop_count if data.mode == "time_loop" else None,
        "snapshot_approximate": approximate,
        "play_version": timeline.play_version,
    }


class IntroduceRequest(BaseModel):
    play_version: int = Field(ge=0)
    world_revision: int = Field(ge=0)


@router.post("/timelines/{timeline_id}/introduce")
def introduce_world_changes(timeline_id: str, data: IntroduceRequest, session: Session = Depends(get_session)):
    from services.world_architect.additions import introduce

    timeline = session.get(Timeline, timeline_id)
    if timeline is None:
        raise NotFoundError("Timeline", timeline_id)
    return introduce(session, timeline, **data.model_dump())


class ForkHereRequest(BaseModel):
    play_version: int = Field(ge=0)


@router.post("/timelines/{timeline_id}/fork-here")
def fork_timeline_here(timeline_id: str, data: ForkHereRequest, session: Session = Depends(get_session)):
    """Continue from a rewound Chat moment without replacing its future."""
    timeline = session.get(Timeline, timeline_id)
    if timeline is None:
        raise NotFoundError("Timeline", timeline_id)
    head = timeline_service.head_commit(session, timeline)
    tip = timeline_service.tip_commit(session, timeline)
    if timeline.chat_id is None or session.get(Chat, timeline.chat_id) is None:
        raise WorldConflict(
            "This timeline has no Chat to continue on a new path.",
            field="action",
            details={"timeline_id": timeline.id},
        )
    if head is None or tip is None or head.id == tip.id:
        raise WorldConflict(
            "This timeline is not rewound; there is no abandoned future to continue from.",
            field="action",
            details={"head_commit_id": head.id if head else None, "tip_commit_id": tip.id if tip else None},
        )

    chat = session.get(Chat, timeline.chat_id)
    now = datetime.now(timezone.utc)
    try:
        timeline_service.claim_moment(
            session,
            timeline,
            play_version=data.play_version,
            head_commit_id=head.id,
        )
        from api.routes.world_vault.branches import fork_chat_at

        forked = fork_chat_at(session, chat, anchor_commit=head, branch_name="After rewind")
        timeline_service.stamp_play(forked["timeline"], at=now)
        session.add(forked["timeline"])
        session.commit()
    except Exception:
        session.rollback()
        raise
    return {"chat_id": forked["chat"].id, "timeline_id": forked["timeline"].id}


class TimeJumpRequest(BaseModel):
    # Bounded: `day` lands in the snapshot + PG INTEGER clock_day column;
    # an unbounded value overflowed at commit (audit B-6/B-9).
    day: int = Field(ge=1, le=2_147_483_647)
    play_version: int | None = Field(default=None, ge=0)
    tick: int | None = Field(default=None, ge=0)
    phase: str | None = None
    location_label: str | None = None
    location_id: str | None = None
    summary: str | None = None


@router.post("/timelines/{timeline_id}/time-jump")
def time_jump(timeline_id: str, data: TimeJumpRequest, session: Session = Depends(get_session)):
    """Set the clock at a version-checked moment and project every linked owner."""
    timeline = session.get(Timeline, timeline_id)
    if not timeline:
        raise NotFoundError("Timeline", timeline_id)
    head = timeline_service.head_commit(session, timeline)
    expected_version = data.play_version if data.play_version is not None else timeline.play_version
    chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    story = session.get(Story, timeline.story_id) if timeline.story_id else None
    before_moment = timeline_service.resolve_moment(session, timeline)
    before_values = _moment_values(session, timeline, head or TimelineCommit(timeline_id=timeline.id), before_moment)
    before_lived = before_values["lived"]
    before_raw = head.snapshot_after if head else None
    now = datetime.now(timezone.utc)
    calendar = timeline_service.resolve_calendar(before_values["world"])
    if data.tick is not None:
        if not 0 <= data.tick < calendar["ticks_per_day"]:
            raise ValidationError(
                f"tick {data.tick!r} is outside this world's day (0..{calendar['ticks_per_day'] - 1})",
                field="tick",
            )
        requested_tick = data.tick
    elif data.phase is not None:
        requested_tick = timeline_service.tick_of_phase(
            calendar, timeline_service.validate_phase(before_values["world"], data.phase)
        )
    else:
        requested_tick = before_values["tick"]
    if data.location_id is not None:
        from core.entities import Location
        from services.world_ownership import assert_world_compatible

        _jump_loc = session.get(Location, data.location_id)
        if _jump_loc is None:
            raise NotFoundError("Location", data.location_id)
        assert_world_compatible(session, _jump_loc, timeline.world_id, kind="Location")
    requested_location_id = data.location_id if data.location_id is not None else before_values["location_id"]
    requested_location_label = (
        data.location_label.strip()
        if data.location_label and data.location_label.strip()
        else before_values["location_label"]
    )
    requested_summary = data.summary.strip() if data.summary and data.summary.strip() else None
    requested_day = min(data.day, 2_147_483_647)
    if (
        head is not None
        and requested_summary is None
        and requested_day == before_values["day"]
        and requested_tick == before_values["tick"]
        and requested_location_id == before_values["location_id"]
        and requested_location_label == before_values["location_label"]
    ):
        expected_version = data.play_version if data.play_version is not None else timeline.play_version
        if expected_version != timeline.play_version:
            raise WorldConflict(
                "The timeline changed since it was loaded; reload before changing time.",
                field="play_version",
                details={"play_version": timeline.play_version, "head_commit_id": timeline.head_commit_id},
            )
        tip = timeline_service.tip_commit(session, timeline)
        if tip is not None and head.id != tip.id:
            raise ValidationError(
                "Timeline is rewound (HEAD is behind the tip); move HEAD to the tip or fork before a time jump."
            )
        return {
            "timeline_id": timeline.id,
            "commit_id": head.id,
            "seq": head.seq,
            "kind": head.kind,
            "clock_day": head.clock_day,
            "clock_phase": head.clock_phase,
            "clock_tick": head.clock_tick,
            "summary": head.summary,
            "play_version": timeline.play_version,
            "changed": False,
        }
    try:
        timeline_service.claim_moment(
            session,
            timeline,
            play_version=expected_version,
            head_commit_id=head.id if head is not None else None,
        )
        # Give the legacy writer the resolved state rather than an owner cache;
        # the complete canonical snapshot is installed on the new commit below.
        if chat is not None:
            chat.state_snapshot = copy.deepcopy(before_lived)
            chat.location_id = before_values["location_id"]
            chat.story_location = before_values["location_label"]
            chat.story_time = timeline_service.format_clock_tick(
                before_values["world"], before_values["day"], before_values["tick"]
            )
            session.add(chat)
        if story is not None:
            story.state_snapshot = copy.deepcopy(before_lived)
            session.add(story)

        commit = timeline_service.append_time_jump(
            session,
            timeline,
            day=data.day,
            tick=data.tick,
            phase=data.phase,
            location_label=data.location_label.strip() if data.location_label else None,
            location_id=data.location_id,
            summary=data.summary.strip() if data.summary and data.summary.strip() else None,
        )
        jump_day = commit.clock_day if commit.clock_day is not None else data.day
        jump_tick = commit.clock_tick if commit.clock_tick is not None else before_values["tick"]
        jump_phase = commit.clock_phase or before_values["phase"]
        jump_location_id = commit.clock_location_id
        jump_location_label = commit.clock_location_label or (
            data.location_label.strip()
            if data.location_label and data.location_label.strip()
            else before_values["location_label"]
        )
        jump_lived = _set_world_clock(
            before_lived,
            day=jump_day,
            tick=jump_tick,
            phase=jump_phase,
            location_id=jump_location_id,
            location_label=jump_location_label,
        )
        is_story_timeline = story is not None
        commit.snapshot_after = (
            _snapshot_with_lived_state(before_raw, jump_lived, story=story, tip=True)
            if is_story_timeline
            else copy.deepcopy(jump_lived)
        )
        commit.clock_day = jump_day
        commit.clock_tick = jump_tick
        commit.clock_phase = jump_phase
        commit.clock_location_id = jump_location_id
        commit.clock_location_label = jump_location_label
        session.add(commit)
        if chat is not None:
            chat.state_snapshot = copy.deepcopy(jump_lived)
            chat.location_id = jump_location_id
            chat.story_location = jump_location_label
            chat.story_time = timeline_service.format_clock_tick(before_values["world"], jump_day, jump_tick)
            chat.updated_at = now
            session.add(chat)
        if story is not None:
            story.state_snapshot = copy.deepcopy(jump_lived)
            story.updated_at = now
            session.add(story)
        timeline_service.sync_timeline_owners(session, commit)

        if chat is not None:
            summary = str(commit.summary or commit.kind or "Time jump").strip()
            marker = f"— {summary} —" if summary.lower().startswith("time jump") else f"— time jump: {summary} —"
            session.add(
                Message(
                    chat_id=chat.id,
                    role=MessageRole.SYSTEM,
                    kind=MessageKind.SYSTEM,
                    content=marker,
                    created_at=now,
                    message_metadata={
                        "timeline_time_jump": {
                            "commit_id": commit.id,
                            "seq": commit.seq,
                            "clock_day": commit.clock_day,
                            "clock_tick": commit.clock_tick,
                            "clock_phase": commit.clock_phase,
                        }
                    },
                )
            )
        timeline_service.stamp_play(timeline, at=now)
        timeline.updated_at = now
        session.add(timeline)
        session.commit()
    except Exception:
        session.rollback()
        raise

    return {
        "timeline_id": timeline.id,
        "commit_id": commit.id,
        "seq": commit.seq,
        "kind": commit.kind,
        "clock_day": commit.clock_day,
        "clock_phase": commit.clock_phase,
        "clock_tick": commit.clock_tick,
        "summary": commit.summary,
        "play_version": timeline.play_version,
        "changed": True,
    }


class CreateStoryBranchRequest(BaseModel):
    beat_id: str
    branch_name: str | None = None


def fork_story_at_beat(session: Session, story: Story, anchor_beat: StoryBeat, branch_name: str | None = None) -> dict:
    """Fork a Story at the exact committed beat, preserving each prior moment."""
    anchor_chapter = session.get(StoryChapter, anchor_beat.chapter_id)
    if not anchor_chapter or anchor_chapter.story_id != story.id:
        raise NotFoundError("StoryBeat", anchor_beat.id)
    source_timeline = timeline_service.timeline_for_story(session, story)
    if source_timeline is None:
        raise NotFoundError("Timeline", story.id)
    candidates = session.exec(
        select(TimelineCommit)
        .where(TimelineCommit.timeline_id == source_timeline.id, TimelineCommit.beat_id == anchor_beat.id)
        .order_by(TimelineCommit.seq.desc())
    ).all()
    anchor_commit = candidates[0] if candidates else None
    if anchor_commit is None:
        raise ValidationError(
            message="Anchor beat has no timeline commit; branch from a committed beat.", field="beat_id"
        )

    chain = _first_parent_commits(session, source_timeline, anchor_commit)
    commit_by_beat = {commit.beat_id: commit for commit in chain if commit.beat_id}
    if anchor_beat.id not in commit_by_beat:
        raise ValidationError(message="Anchor beat is not reachable from its timeline path.", field="beat_id")
    moment = timeline_service.resolve_moment(session, source_timeline, at=anchor_commit)
    # resolve_moment returns flat lived facts. Pointers and author memory
    # belong to the corresponding commit wrapper, not to today's Story.
    anchor_lived = moment["snapshot"]
    start = _moment_values(session, source_timeline, anchor_commit, moment)
    source_tip = timeline_service.tip_commit(session, source_timeline)
    anchor_wrapper = _snapshot_with_lived_state(
        anchor_commit.snapshot_after,
        anchor_lived,
        story=story,
        tip=bool(source_tip and source_tip.id == anchor_commit.id),
    )

    branch_name = branch_name or f"Branch {datetime.now(timezone.utc).strftime('%H:%M')}"
    chapters = session.exec(
        select(StoryChapter).where(StoryChapter.story_id == story.id).order_by(StoryChapter.chapter_number)
    ).all()
    fork_story = Story(
        title=f"{story.title} — {branch_name}",
        description=story.description,
        genre=story.genre,
        character_ids=copy.deepcopy(story.character_ids or []),
        lorebook_ids=copy.deepcopy(story.lorebook_ids or []),
        location_ids=copy.deepcopy(story.location_ids or []),
        scenario_id=story.scenario_id,
        world_id=story.world_id,
        llm_model=story.llm_model,
        llm_provider_id=story.llm_provider_id,
        llm_fallback_targets=copy.deepcopy(story.llm_fallback_targets or []),
        memory=anchor_wrapper.get("memory") if isinstance(anchor_wrapper.get("memory"), str) else None,
        persona_id=story.persona_id,
        persona_name=story.persona_name,
        persona_description=story.persona_description,
        state_snapshot=copy.deepcopy(anchor_lived),
        is_archived=False,
        statekeeper_enabled=story.statekeeper_enabled,
        max_agentic_depth=story.max_agentic_depth,
        max_agentic_images=story.max_agentic_images,
        temperature=story.temperature,
        top_p=story.top_p,
        max_output_tokens=story.max_output_tokens,
        frequency_penalty=story.frequency_penalty,
        presence_penalty=story.presence_penalty,
        word_count_goal=story.word_count_goal,
        pov=story.pov,
        chat_id=story.chat_id,
    )
    session.add(fork_story)
    session.flush()

    chapter_map: dict[str, StoryChapter] = {}
    beat_map: dict[str, StoryBeat] = {}
    copied_beats: list[tuple[StoryBeat, StoryBeat, TimelineCommit]] = []
    for chapter in chapters:
        if chapter.chapter_number > anchor_chapter.chapter_number:
            break
        fork_chapter = StoryChapter(
            story_id=fork_story.id,
            chapter_number=chapter.chapter_number,
            title=chapter.title,
            content="",
            beats=[],
            image_paths=copy.deepcopy(chapter.image_paths or []),
        )
        session.add(fork_chapter)
        session.flush()
        chapter_map[chapter.id] = fork_chapter
        source_beats = session.exec(
            select(StoryBeat).where(StoryBeat.chapter_id == chapter.id).order_by(StoryBeat.position, StoryBeat.id)
        ).all()
        for source_beat in source_beats:
            if chapter.id == anchor_chapter.id and source_beat.position > anchor_beat.position:
                continue
            source_commit = commit_by_beat.get(source_beat.id)
            if source_commit is None:
                continue
            fork_beat = StoryBeat(
                chapter_id=fork_chapter.id,
                position=source_beat.position,
                parent_beat_id=beat_map[source_beat.parent_beat_id].id
                if source_beat.parent_beat_id in beat_map
                else None,
                role=source_beat.role,
                content=source_beat.content,
                audio_path=source_beat.audio_path,
                extra=copy.deepcopy(source_beat.extra or {}),
                alternates=copy.deepcopy(source_beat.alternates or []),
                active_index=source_beat.active_index,
            )
            session.add(fork_beat)
            session.flush()
            beat_map[source_beat.id] = fork_beat
            copied_beats.append((source_beat, fork_beat, source_commit))

    def _remap_wrapper(raw_snapshot: dict | None, lived: dict, source_commit: TimelineCommit) -> dict:
        wrapper = _snapshot_with_lived_state(
            raw_snapshot,
            lived,
            story=story,
            tip=bool(source_tip and source_tip.id == source_commit.id),
        )
        old_chapter_id = wrapper.get("chapter_id")
        if old_chapter_id in chapter_map:
            wrapper["chapter_id"] = chapter_map[old_chapter_id].id
        old_beat_id = wrapper.get("beat_id")
        if old_beat_id in beat_map:
            wrapper["beat_id"] = beat_map[old_beat_id].id
        return wrapper

    if anchor_wrapper.get("chapter_id") in chapter_map:
        anchor_wrapper["chapter_id"] = chapter_map[anchor_wrapper["chapter_id"]].id
    if anchor_wrapper.get("beat_id") in beat_map:
        anchor_wrapper["beat_id"] = beat_map[anchor_wrapper["beat_id"]].id
    fork_story.memory = anchor_wrapper.get("memory") if isinstance(anchor_wrapper.get("memory"), str) else None
    session.add(fork_story)

    fork_timeline = timeline_service.fork_timeline(
        session,
        source_timeline,
        at_commit=anchor_commit,
        new_name=fork_story.title,
        story_id=fork_story.id,
        start_day=start["day"],
        start_phase=start["phase"],
        start_tick=start["tick"],
        start_location_id=start["location_id"],
        start_location_label=start["location_label"],
        initial_snapshot=copy.deepcopy(anchor_wrapper),
    )
    fork_timeline.start_location_id = start["location_id"]
    fork_timeline.start_location_label = start["location_label"]
    genesis = timeline_service.head_commit(session, fork_timeline)
    if genesis is not None:
        genesis.clock_location_id = start["location_id"]
        genesis.clock_location_label = start["location_label"]
        session.add(genesis)

    represented: set[str] = set()
    for source_beat, fork_beat, source_commit in copied_beats:
        source_moment = timeline_service.resolve_moment(session, source_timeline, at=source_commit)
        snapshot_after = _remap_wrapper(source_commit.snapshot_after, source_moment["snapshot"], source_commit)
        values = _moment_values(session, source_timeline, source_commit, source_moment)
        copied_commit = timeline_service.append_commit(
            session,
            fork_timeline,
            kind=source_commit.kind,
            beat_id=fork_beat.id,
            snapshot_after=copy.deepcopy(snapshot_after),
            clock_day=values["day"],
            clock_phase=values["phase"],
            clock_tick=values["tick"],
            clock_location_id=values["location_id"],
            clock_location_label=values["location_label"],
            summary=source_commit.summary or (fork_beat.content or "")[:120] or None,
            journal_entry_id=source_commit.journal_entry_id,
            sealed=True,
            project=False,
        )
        copied_commit.world_events = copy.deepcopy(source_commit.world_events or [])
        session.add(copied_commit)
        represented.add(source_commit.id)

    is_genesis_anchor = anchor_commit.seq == 1 and not (anchor_commit.parent_commit_ids or [])
    if anchor_commit.id not in represented and not is_genesis_anchor:
        final_anchor = timeline_service.append_commit(
            session,
            fork_timeline,
            kind=anchor_commit.kind,
            beat_id=beat_map[anchor_beat.id].id if anchor_beat.id in beat_map else None,
            snapshot_after=copy.deepcopy(anchor_wrapper),
            clock_day=start["day"],
            clock_phase=start["phase"],
            clock_tick=start["tick"],
            clock_location_id=start["location_id"],
            clock_location_label=start["location_label"],
            summary=anchor_commit.summary,
            journal_entry_id=anchor_commit.journal_entry_id,
            sealed=True,
            project=False,
        )
        final_anchor.world_events = copy.deepcopy(anchor_commit.world_events or [])
        session.add(final_anchor)

    session.flush()
    final_commit = timeline_service.head_commit(session, fork_timeline)
    if final_commit is not None:
        timeline_service.sync_timeline_owners(session, final_commit)
    session.flush()
    return {
        "story": fork_story,
        "timeline": fork_timeline,
        "chapter_map": chapter_map,
        "beat_map": beat_map,
        "snapshot_approximate": bool(moment.get("approximate")),
    }


@router.post("/stories/{story_id}/branches")
def create_story_branch(story_id: str, data: CreateStoryBranchRequest, session: Session = Depends(get_session)):
    """Fork a story: a NEW Story row continuing from `beat_id`."""
    story = session.get(Story, story_id)
    if not story:
        raise NotFoundError("Story", story_id)
    anchor_beat = session.get(StoryBeat, data.beat_id)
    if not anchor_beat:
        raise NotFoundError("StoryBeat", data.beat_id)

    action_at = datetime.now(timezone.utc)
    result = fork_story_at_beat(session, story, anchor_beat, branch_name=data.branch_name)
    timeline_service.stamp_play(result["timeline"], at=action_at)
    session.add(result["timeline"])
    session.commit()
    return {
        "branch_name": result["story"].title.rsplit(" — ", 1)[-1],
        "anchor_beat_id": anchor_beat.id,
        "story_id": result["story"].id,
        "timeline_id": result["timeline"].id,
        "snapshot_approximate": result["snapshot_approximate"],
    }


class TravelRequest(BaseModel):
    play_version: int | None = Field(default=None, ge=0)
    destination_location_id: str
    accompany_character_ids: list[str] = Field(default_factory=list)


@router.post("/timelines/{timeline_id}/travel")
def travel_timeline(
    timeline_id: str,
    req: TravelRequest,
    session: Session = Depends(get_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """Travel along the world's location graph, advancing the timeline's clock and returning present NPCs.

    `Idempotency-Key` is opt-in, matching `POST /api/jobs` and
    `POST /chats/{chat_id}/messages`: concurrent retries collapse onto one
    execution inside the short dedup window. The durable guard is semantic —
    `execute_world_travel` no-ops when the timeline is already at the
    destination at the tip — so a retry long after the window closed still
    appends neither a commit nor a clock advance.
    """
    from infrastructure.request_dedup import deduplicated, make_key
    from services.living_world_service import execute_world_travel

    def _travel() -> dict:
        timeline = session.get(Timeline, timeline_id)
        if not timeline:
            raise NotFoundError("Timeline", timeline_id)
        return execute_world_travel(
            session,
            timeline,
            destination_location_id=req.destination_location_id,
            accompany_character_ids=req.accompany_character_ids or None,
            play_version=req.play_version,
            strict=True,
        )

    if idempotency_key and idempotency_key.strip():
        import asyncio

        dedup_key = make_key("travel_timeline", timeline_id, req.model_dump_json(), idempotency_key.strip())
        return asyncio.run(deduplicated(dedup_key, lambda: asyncio.to_thread(_travel)))
    return _travel()


@router.get("/timelines/{timeline_id}/scene")
def get_scene(
    timeline_id: str,
    view: Literal["play", "director"] = "play",
    before_seq: int | None = None,
    session: Session = Depends(get_session),
):
    from services.world_scene import scene_for

    timeline = session.get(Timeline, timeline_id)
    if not timeline:
        raise NotFoundError("Timeline", timeline_id)
    return scene_for(session, timeline, viewer="director" if view == "director" else "persona", before_seq=before_seq)


class ActRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    play_version: int = Field(ge=0)
    text: str | None = Field(default=None, max_length=12000)
    action: Literal["inspect", "take", "drop", "give", "break", "repair", "tell"] | None = None
    object_id: str | None = None
    target_id: str | None = None
    thread_id: str | None = None

    @model_validator(mode="after")
    def one_intent(self):
        if bool(self.text) == bool(self.action) or self.text and (self.object_id or self.target_id or self.thread_id):
            raise ValueError("Choose an action or describe an attempt, not both.")
        return self


class SceneChange(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    kind: Literal["link_place", "presence", "custody", "condition", "disclose"]
    id: str = Field(min_length=1)
    value: str | bool


class ManualPassage(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    content: str = Field(min_length=1)
    is_cutaway: bool = False
    cutaway_location_id: str | None = None
    cutaway_character_ids: list[str] = Field(default_factory=list)


class CorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    play_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=600)
    changes: list[SceneChange] = Field(max_length=64)
    passage: ManualPassage | None = None


async def _turn(session, timeline_id, req, kind, key):
    from infrastructure.db_executor import run_db
    from infrastructure.request_dedup import deduplicated, make_key
    from services.world_simulation import resolve_turn

    async def execute():
        timeline = await run_db(session.get, Timeline, timeline_id)
        if not timeline:
            raise NotFoundError("Timeline", timeline_id)
        return await resolve_turn(
            session,
            timeline,
            request={"kind": kind, **req.model_dump()},
            viewer="director" if kind == "correct" else "persona",
        )

    if key and key.strip():
        return await deduplicated(make_key(kind, timeline_id, req.model_dump_json(), key.strip()), execute)
    return await execute()


@router.post("/timelines/{timeline_id}/act")
async def act(
    timeline_id: str,
    req: ActRequest,
    session: Session = Depends(get_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    return await _turn(session, timeline_id, req, "act", idempotency_key)


@router.post("/timelines/{timeline_id}/correct")
async def correct(
    timeline_id: str,
    req: CorrectionRequest,
    session: Session = Depends(get_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if not req.changes and not req.passage:
        raise ValidationError("Select changes or a passage to record.", field="changes")
    return await _turn(session, timeline_id, req, "correct", idempotency_key)


class WorldPulseRequest(BaseModel):
    play_version: int | None = Field(default=None, ge=0)
    minutes_elapsed: int = Field(default=60, ge=0, le=10080)
    target_phase: str | None = None
    reason: str = "Time passes"
    use_llm: bool = True


@router.post("/timelines/{timeline_id}/pulse")
async def pulse_timeline(
    timeline_id: str,
    req: WorldPulseRequest,
    session: Session = Depends(get_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """Wait by a world-calendar interval, or until a phase's next occurrence."""
    return await _turn(session, timeline_id, req, "wait", idempotency_key)


class MergeTimelineRequest(BaseModel):
    source_timeline_id: str
    source_commit_id: str | None = None
    strategy: str = "target_wins"
    summary: str | None = None
    record_canon: bool = True


@router.post("/timelines/{timeline_id}/merge/preview")
def preview_merge_timeline(
    timeline_id: str,
    req: MergeTimelineRequest,
    session: Session = Depends(get_session),
):
    """Preview state diff and conflicts before merging `source_timeline_id` into `timeline_id`."""
    target = session.get(Timeline, timeline_id)
    if not target:
        raise NotFoundError("Timeline", timeline_id)
    source = session.get(Timeline, req.source_timeline_id)
    if not source:
        raise NotFoundError("Timeline", req.source_timeline_id)
    src_commit = session.get(TimelineCommit, req.source_commit_id) if req.source_commit_id else None
    if req.source_commit_id and (src_commit is None or src_commit.timeline_id != source.id):
        raise NotFoundError("TimelineCommit", req.source_commit_id)
    return timeline_service.preview_timeline_merge(
        session,
        target,
        source_timeline=source,
        source_commit=src_commit,
        strategy=req.strategy,
    )


@router.post("/timelines/{timeline_id}/merge")
def merge_timeline(
    timeline_id: str,
    req: MergeTimelineRequest,
    session: Session = Depends(get_session),
):
    """Create a two-parent merge commit bringing `source_timeline_id` into `timeline_id`."""
    target = session.get(Timeline, timeline_id)
    if not target:
        raise NotFoundError("Timeline", timeline_id)
    source = session.get(Timeline, req.source_timeline_id)
    if not source:
        raise NotFoundError("Timeline", req.source_timeline_id)
    src_commit = session.get(TimelineCommit, req.source_commit_id) if req.source_commit_id else None
    if req.source_commit_id and (src_commit is None or src_commit.timeline_id != source.id):
        raise NotFoundError("TimelineCommit", req.source_commit_id)
    return timeline_service.execute_timeline_merge(
        session,
        target,
        source_timeline=source,
        source_commit=src_commit,
        strategy=req.strategy,
        summary=req.summary,
        record_canon=req.record_canon,
    )


class CreateTransferScenarioRequest(BaseModel):
    """Mint a reusable Transfer / Timeline Scenario at a commit (optionally launching immediately)."""

    commit_id: str | None = None
    name: str | None = None
    description: str | None = None
    # Client-supplied handoff is embedded verbatim into the scenario prompt;
    # the LLM-brief branch already caps at 900. Match it at the edge.
    handoff_summary: str | None = Field(default=None, max_length=2000)
    launch_mode: str | None = None  # None | "chat" | "story"
    persona_id: str | None = None


@router.post("/timelines/{timeline_id}/transfer-scenario")
async def create_transfer_scenario(
    timeline_id: str,
    req: CreateTransferScenarioRequest | None = None,
    session: Session = Depends(get_session),
):
    """Create a Transfer / Timeline Scenario checkpoint from a timeline commit.

    Captures the exact commit lineage, live state snapshot, clock, location,
    active cast, lorebooks, persona, and a 'Previously on...' handoff summary.
    If `launch_mode` ('chat' | 'story') is provided, immediately launches a new
    linked Chat or Story timeline from this Transfer Scenario.
    """
    action_at = datetime.now(timezone.utc)
    from core.entities import Scenario
    from services.scenario_launch import LaunchScenarioRequest, launch_scenario_bundle

    data = req or CreateTransferScenarioRequest()
    if data.launch_mode is not None and data.launch_mode not in ("chat", "story"):
        raise ValidationError("launch_mode must be 'chat' or 'story'", field="launch_mode")

    timeline = session.get(Timeline, timeline_id)
    if not timeline:
        raise NotFoundError("Timeline", timeline_id)

    commit = (
        session.get(TimelineCommit, data.commit_id)
        if data.commit_id
        else timeline_service.head_commit(session, timeline)
    )
    if commit is None or commit.timeline_id != timeline.id:
        raise NotFoundError("TimelineCommit", data.commit_id or "head")

    chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    story = session.get(Story, timeline.story_id) if timeline.story_id else None
    world = session.get(World, timeline.world_id) if timeline.world_id else None
    cal = timeline_service.resolve_calendar(world)

    # The resolver is the anchor boundary: an older checkpoint must not borrow
    # the current owner's state or its first saved location.
    moment = timeline_service.resolve_moment(session, timeline, at=commit)
    lived_state = timeline_service._extract_lived_state(moment.get("snapshot"))
    lived_state = lived_state if isinstance(lived_state, dict) else {}
    values = _moment_values(session, timeline, commit, moment)
    day, tick, phase = values["day"], values["tick"], values["phase"]
    loc_id, loc_label = values["location_id"], values["location_label"]

    cast_ids: list[str] = []
    lorebook_ids: list[str] = []
    focal_character_id = None
    suggested_persona_id = data.persona_id
    present_ids = lived_state.get("scene_character_ids")
    present_cast = (
        list(
            dict.fromkeys(
                character_id for character_id in present_ids if isinstance(character_id, str) and character_id
            )
        )
        if isinstance(present_ids, list)
        else None
    )
    if chat is not None:
        focal_character_id = chat.character_id
        if present_cast is not None:
            cast_ids = present_cast
        else:
            if chat.character_id:
                cast_ids.append(chat.character_id)
            for character_id in chat.additional_character_ids or []:
                if character_id and character_id not in cast_ids:
                    cast_ids.append(character_id)
        lorebook_ids = list(chat.active_lorebook_ids or [])
        if not suggested_persona_id:
            suggested_persona_id = chat.persona_id
    elif story is not None:
        focal_character_id = (story.character_ids or [None])[0]
        cast_ids = present_cast if present_cast is not None else list(story.character_ids or [])
        lorebook_ids = list(story.lorebook_ids or [])
        if not suggested_persona_id:
            suggested_persona_id = story.persona_id
    if focal_character_id not in cast_ids:
        focal_character_id = cast_ids[0] if cast_ids else None

    # Build a clean 'Previously on...' summary if not explicitly supplied
    handoff_summary = (data.handoff_summary or "").strip()
    if not handoff_summary:
        snippets: list[str] = []
        if chat is not None:
            recent_msgs = [
                message
                for message in _path_messages(session, chat, timeline, commit, limit=8)
                if message.role != MessageRole.SYSTEM
            ][-4:]
            for m in recent_msgs:
                speaker = chat.persona_name or "You" if m.role == MessageRole.USER else "Narrator"
                text_snip = " ".join((m.content or "").split())[:220]
                if text_snip:
                    snippets.append(f"{speaker}: {text_snip}")
        elif story is not None:
            beat_texts = []
            for source_commit in _first_parent_commits(session, timeline, commit):
                if not source_commit.beat_id:
                    continue
                beat = session.get(StoryBeat, source_commit.beat_id)
                if beat is not None and (beat.content or "").strip():
                    beat_texts.append(" ".join(beat.content.split())[-500:])
            snippets.extend(beat_texts[-3:])
        raw_transcript = (
            "\n".join(snippets) if snippets else f"Continued from {timeline.name or 'timeline'} at {loc_label}."
        )
        # Use the off-path Chronicler Agent to write a crisp 'Previously on...' brief
        # (falls back cleanly to the raw snippet if LLM is unavailable).
        handoff_summary = raw_transcript
        if snippets:
            try:
                import config as _app_config
                from core.entities import AgentProfile
                from services.world_onboarding_service import _run_llm_text

                chronicler = session.exec(select(AgentProfile).where(AgentProfile.slug == "chronicler")).first()
                _blocks = _app_config.get_system_prompt_blocks()
                chron_sys = (
                    _blocks.get("chronicler_handoff")
                    or (chronicler.system_prompt_template if chronicler and chronicler.system_prompt_template else None)
                    or _app_config.DEFAULT_CONFIG["system_prompts"]["chronicler_handoff"]
                )
                chron_user = (
                    f"World: {world.name if world else 'Unknown'}\n"
                    f"Location: {loc_label} | Time: Day {day} ({phase or 'Unknown'})\n"
                    f"Recent events:\n{raw_transcript}"
                )
                brief, _ = await _run_llm_text(
                    session,
                    kind="world_onboarding",
                    system_prompt=chron_sys,
                    user_content=chron_user,
                    max_output_tokens=300,
                    temperature=0.3,
                    timeout=30.0,
                )
                if brief and len(brief.strip()) >= 20:
                    handoff_summary = brief.strip()[:900]
            except Exception as _brief_exc:
                logger.warning("transfer_scenario_brief_failed", error=str(_brief_exc))

    clock_str = (
        timeline_service.format_clock_tick(world, day, tick)
        if tick is not None
        else f"{cal['day_noun']} {day} · {phase or ''}".strip(" ·")
    )
    scenario_name = (data.name or "").strip() or f"{timeline.name or 'Timeline'} — {clock_str} ({loc_label})"
    now = action_at

    scenario = Scenario(
        name=scenario_name[:120],
        description=(data.description or "").strip()
        or f"Timeline checkpoint from '{timeline.name or 'timeline'}' (#{commit.seq}) at {loc_label}.",
        prompt_template=f"Continue seamlessly from the timeline checkpoint at {loc_label} ({clock_str}).\n\nPreviously:\n{handoff_summary}",
        world_id=timeline.world_id,
        character_id=focal_character_id,
        scenario_kind="transfer",
        character_ids=cast_ids,
        location_id=loc_id,
        start_day=day,
        start_tick=tick,
        start_phase=phase,
        lorebook_ids=lorebook_ids,
        suggested_persona_id=suggested_persona_id,
        initial_state_snapshot=lived_state,
        source_timeline_id=timeline.id,
        source_commit_id=commit.id,
        handoff_summary=handoff_summary,
        created_at=now,
        updated_at=now,
    )
    session.add(scenario)
    session.commit()
    session.refresh(scenario)

    result: dict = {"scenario": scenario.model_dump(mode="json")}
    if data.launch_mode in ("chat", "story"):
        launched = launch_scenario_bundle(
            session,
            scenario,
            LaunchScenarioRequest(mode=data.launch_mode, persona_id=suggested_persona_id),
        )
        result["launched"] = launched
        launched_timeline_id = launched.get("timeline_id") if isinstance(launched, dict) else None
        launched_timeline = session.get(Timeline, launched_timeline_id) if launched_timeline_id else None
        if launched_timeline is not None:
            timeline_service.stamp_play(launched_timeline, at=action_at)
            session.add(launched_timeline)
            session.commit()
    return result


class PromoteToCanonRequest(BaseModel):
    commit_id: str | None = None
    update_primary_scenario: bool = True
    update_character_defaults: bool = True


@router.get("/timelines/{timeline_id}/promote-to-canon/preview")
def preview_promote_timeline_to_canon(
    timeline_id: str,
    commit_id: str | None = None,
    session: Session = Depends(get_session),
):
    """Return a structured before/after diff of what `promote-to-canon` would update."""
    from core.entities import Character, Location, Scenario
    from services.timeline_state import (
        extract_whereabouts_map,
        normalize_location_states,
    )

    timeline = session.get(Timeline, timeline_id)
    if not timeline:
        raise NotFoundError("Timeline", timeline_id)
    commit = session.get(TimelineCommit, commit_id) if commit_id else timeline_service.head_commit(session, timeline)
    if commit is None or commit.timeline_id != timeline.id:
        raise NotFoundError("TimelineCommit", commit_id or "head")
    world = session.get(World, timeline.world_id)
    if not world:
        raise NotFoundError("World", timeline.world_id)

    cal = timeline_service.resolve_calendar(world)
    chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    story = session.get(Story, timeline.story_id) if timeline.story_id else None
    snap, _ = timeline_service.snapshot_at(session, commit)
    lived_state: dict = {}
    if isinstance(snap, dict):
        lived_state = copy.deepcopy(snap["state_snapshot"] if isinstance(snap.get("state_snapshot"), dict) else snap)
    elif chat is not None and isinstance(chat.state_snapshot, dict):
        lived_state = copy.deepcopy(chat.state_snapshot)
    elif story is not None and isinstance(story.state_snapshot, dict):
        lived_state = copy.deepcopy(story.state_snapshot)

    wc = lived_state.get("world_clock") if isinstance(lived_state.get("world_clock"), dict) else {}
    day = commit.clock_day or (wc.get("day") if isinstance(wc.get("day"), int) else timeline.start_day or 1)
    tick = (
        commit.clock_tick
        if commit.clock_tick is not None
        else (wc.get("tick") if isinstance(wc.get("tick"), int) else timeline.start_tick)
    )
    phase = commit.clock_phase or wc.get("time_of_day") or timeline.start_phase
    if tick is not None:
        phase = timeline_service.phase_at_tick(cal, tick)
    loc_label = commit.clock_location_label or wc.get("location") or timeline.start_location_label

    primary_scen = session.exec(
        select(Scenario)
        .where(Scenario.world_id == world.id, Scenario.scenario_kind == "opening")
        .order_by(Scenario.is_primary.desc(), Scenario.variant_index.asc())
        .limit(1)
    ).first()
    world_chars = list(session.exec(select(Character).where(Character.world_id == world.id)).all())
    world_locs = list(session.exec(select(Location).where(Location.world_id == world.id)).all())
    loc_names = {l.name.strip().lower(): l.name for l in world_locs if l.name}
    wb_map = extract_whereabouts_map(lived_state)
    char_diffs = []
    for ch in world_chars:
        wb = wb_map.get((ch.name or "").strip().lower())
        new_loc = str(wb.get("location") or wb.get("station") or "").strip() if wb else ""
        resolved_loc = (
            loc_names.get(new_loc.lower(), new_loc)
            if new_loc
            else (
                loc_label
                if (chat and ch.id in ([chat.character_id] + list(chat.additional_character_ids or [])))
                else ch.default_location
            )
        )
        if resolved_loc != ch.default_location or (phase and phase != ch.default_time):
            char_diffs.append(
                {
                    "id": ch.id,
                    "name": ch.name,
                    "location_before": ch.default_location,
                    "location_after": resolved_loc,
                    "time_before": ch.default_time,
                    "time_after": phase or ch.default_time,
                }
            )
    loc_states = normalize_location_states(lived_state)
    loc_diffs = []
    for loc_row in world_locs:
        st = loc_states.get((loc_row.name or "").strip().lower())
        if st:
            after_note = (f"{st['status']}: {st['summary']}" if st.get("summary") else st["status"])[:250]
            if after_note != loc_row.atmosphere:
                loc_diffs.append(
                    {
                        "id": loc_row.id,
                        "name": loc_row.name,
                        "atmosphere_before": loc_row.atmosphere,
                        "atmosphere_after": after_note,
                    }
                )
    return {
        "world_id": world.id,
        "timeline_id": timeline.id,
        "commit_id": commit.id,
        "commit_seq": commit.seq,
        "clock_after": {
            "day": day,
            "tick": tick,
            "phase": phase,
            "label": timeline_service.format_clock_tick(world, day, tick)
            if tick is not None
            else f"{cal['day_noun']} {day}",
        },
        "scenario": {
            "id": primary_scen.id if primary_scen else None,
            "name": primary_scen.name if primary_scen else None,
            "day_before": primary_scen.start_day if primary_scen else None,
            "phase_before": primary_scen.start_phase if primary_scen else None,
        }
        if primary_scen
        else None,
        "character_changes": char_diffs,
        "location_changes": loc_diffs,
    }


@router.post("/timelines/{timeline_id}/promote-to-canon")
def promote_timeline_to_canon(
    timeline_id: str,
    req: PromoteToCanonRequest | None = None,
    session: Session = Depends(get_session),
):
    """Promote a timeline's lived state into the base World as new canon defaults.

    Per-timeline universes keep the base World clean by default; this endpoint
    is the explicit opt-in bridge that writes a timeline's head snapshot (clock,
    location, NPC whereabouts) back onto the World's primary opening Scenario
    and Character default locations/times.
    """
    from core.entities import Character, Location, Scenario

    data = req or PromoteToCanonRequest()
    timeline = session.get(Timeline, timeline_id)
    if not timeline:
        raise NotFoundError("Timeline", timeline_id)

    commit = (
        session.get(TimelineCommit, data.commit_id)
        if data.commit_id
        else timeline_service.head_commit(session, timeline)
    )
    if commit is None or commit.timeline_id != timeline.id:
        raise NotFoundError("TimelineCommit", data.commit_id or "head")

    world = session.get(World, timeline.world_id)
    if not world:
        raise NotFoundError("World", timeline.world_id)
    cal = timeline_service.resolve_calendar(world)

    chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    story = session.get(Story, timeline.story_id) if timeline.story_id else None

    snap, _ = timeline_service.snapshot_at(session, commit)
    lived_state: dict = {}
    if isinstance(snap, dict):
        lived_state = copy.deepcopy(snap["state_snapshot"] if isinstance(snap.get("state_snapshot"), dict) else snap)
    elif chat is not None and isinstance(chat.state_snapshot, dict):
        lived_state = copy.deepcopy(chat.state_snapshot)
    elif story is not None and isinstance(story.state_snapshot, dict):
        lived_state = copy.deepcopy(story.state_snapshot)

    wc = lived_state.get("world_clock") if isinstance(lived_state.get("world_clock"), dict) else {}
    day = commit.clock_day or (wc.get("day") if isinstance(wc.get("day"), int) else timeline.start_day or 1)
    tick = (
        commit.clock_tick
        if commit.clock_tick is not None
        else (wc.get("tick") if isinstance(wc.get("tick"), int) else timeline.start_tick)
    )
    phase = commit.clock_phase or wc.get("time_of_day") or timeline.start_phase
    if tick is not None:
        phase = timeline_service.phase_at_tick(cal, tick)
    elif phase:
        tick = timeline_service.tick_of_phase(cal, phase)

    loc_id = commit.clock_location_id or (chat.location_id if chat else timeline.start_location_id)
    loc_label = commit.clock_location_label or wc.get("location") or timeline.start_location_label
    now = datetime.now(timezone.utc)

    updated_scenario_id: str | None = None
    if data.update_primary_scenario:
        primary_scen = session.exec(
            select(Scenario)
            .where(Scenario.world_id == world.id, Scenario.scenario_kind == "opening")
            .order_by(Scenario.is_primary.desc(), Scenario.variant_index.asc())
            .limit(1)
        ).first()
        if primary_scen is not None:
            primary_scen.start_day = day
            primary_scen.start_tick = tick
            primary_scen.start_phase = phase
            if loc_id:
                primary_scen.location_id = loc_id
            primary_scen.initial_state_snapshot = copy.deepcopy(lived_state)
            primary_scen.updated_at = now
            session.add(primary_scen)
            updated_scenario_id = primary_scen.id

    updated_characters: list[str] = []
    updated_locations: list[str] = []
    if data.update_character_defaults:
        from services.timeline_state import (
            effective_character_schedule,
            extract_whereabouts_map,
            normalize_location_states,
        )

        world_chars = list(session.exec(select(Character).where(Character.world_id == world.id)).all())
        world_loc_rows = list(session.exec(select(Location).where(Location.world_id == world.id)).all())
        world_locs = {l.name.strip().lower(): l.name for l in world_loc_rows if l.name}
        whereabouts_map = extract_whereabouts_map(lived_state)
        for char in world_chars:
            changed = False
            wb_entry = whereabouts_map.get((char.name or "").strip().lower())
            new_loc = str(wb_entry.get("location") or wb_entry.get("station") or "").strip() if wb_entry else ""
            if new_loc:
                char.default_location = world_locs.get(new_loc.lower(), new_loc)
                changed = True
            elif (
                loc_label
                and chat is not None
                and char.id in ([chat.character_id] + list(chat.additional_character_ids or []))
            ):
                char.default_location = loc_label
                changed = True
            if phase:
                char.default_time = phase
                changed = True
            eff_sched, has_sched_override = effective_character_schedule(
                char.name or "", getattr(char, "schedule", None), lived_state
            )
            if has_sched_override and eff_sched:
                # Strip ephemeral 'overridden' marker when promoting to Canon schedule
                char.schedule = [{k: v for k, v in s.items() if k != "overridden"} for s in eff_sched]
                changed = True
            if changed:
                char.updated_at = now
                session.add(char)
                updated_characters.append(char.id)

        loc_states = normalize_location_states(lived_state)
        if loc_states:
            for loc_row in world_loc_rows:
                st = loc_states.get((loc_row.name or "").strip().lower())
                if st:
                    note = f"{st['status']}: {st['summary']}" if st.get("summary") else st["status"]
                    loc_row.atmosphere = note[:250]
                    loc_row.updated_at = now
                    session.add(loc_row)
                    updated_locations.append(loc_row.id)

    world.updated_at = now
    session.add(world)
    session.commit()

    return {
        "world_id": world.id,
        "timeline_id": timeline.id,
        "promoted_commit_id": commit.id,
        "clock": {
            "day": day,
            "tick": tick,
            "phase": phase,
            "label": timeline_service.format_clock_tick(world, day, tick)
            if tick is not None
            else f"{cal['day_noun']} {day}",
        },
        "updated_scenario_id": updated_scenario_id,
        "updated_characters": updated_characters,
        "updated_locations": updated_locations,
    }


@router.post("/timelines/{timeline_id}/open-story")
def open_story_on_timeline(
    timeline_id: str,
    session: Session = Depends(get_session),
):
    """Open (or lazily create) the Narrative Story mode sharing this exact Timeline.

    Unlike fork/branch, this keeps ONE shared `Timeline` row linked to both
    `timeline.chat_id` and `timeline.story_id`, so advancing time or events in
    Story immediately updates the Live Chat timeline head (and vice versa).
    """
    from core.entities import StoryChapter

    timeline = session.get(Timeline, timeline_id)
    if not timeline:
        raise NotFoundError("Timeline", timeline_id)

    if timeline.story_id:
        existing_story = session.get(Story, timeline.story_id)
        if existing_story is not None:
            first_ch = session.exec(
                select(StoryChapter)
                .where(StoryChapter.story_id == existing_story.id)
                .order_by(StoryChapter.chapter_number.desc())
                .limit(1)
            ).first()
            return {
                "shared": True,
                "created": False,
                "timeline_id": timeline.id,
                "story_id": existing_story.id,
                "chapter_id": first_ch.id if first_ch else None,
            }

    chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    head = timeline_service.head_commit(session, timeline)
    moment = timeline_service.resolve_moment(session, timeline)
    lived_state = timeline_service._extract_lived_state(moment.get("snapshot"))
    lived_state = lived_state if isinstance(lived_state, dict) else {}
    anchor = head or TimelineCommit(
        timeline_id=timeline.id,
        seq=1,
        clock_day=timeline.start_day,
        clock_phase=timeline.start_phase,
        clock_tick=timeline.start_tick,
        clock_location_id=timeline.start_location_id,
        clock_location_label=timeline.start_location_label,
    )
    values = _moment_values(session, timeline, anchor, moment)

    now = datetime.now(timezone.utc)
    char_ids: list[str] = []
    if chat is not None:
        if chat.character_id:
            char_ids.append(chat.character_id)
        for cid in chat.additional_character_ids or []:
            if cid and cid not in char_ids:
                char_ids.append(cid)

    story_title = (chat.name if chat else timeline.name) or "Shared Chronicle"
    story = Story(
        title=story_title,
        description=f"Narrative mode sharing timeline '{timeline.name or story_title}'.",
        world_id=timeline.world_id,
        timeline_id=timeline.id,
        chat_id=chat.id if chat else None,
        character_ids=char_ids,
        lorebook_ids=list(chat.active_lorebook_ids or []) if chat else [],
        location_ids=[values["location_id"]] if values["location_id"] else [],
        scenario_id=chat.scenario_id if chat else None,
        llm_model=chat.llm_model if chat else None,
        persona_id=chat.persona_id if chat else None,
        persona_name=chat.persona_name if chat else None,
        persona_description=chat.persona_description if chat else None,
        state_snapshot=lived_state,
        created_at=now,
        updated_at=now,
    )
    session.add(story)
    session.flush()

    loc_label = values["location_label"]
    # Auto-seed a crisp "Previously on..." opening card from the live chat state & recent turns
    from services.world_architect.additions import scene_catalog
    from services.world_knowledge import visible_snapshot

    lived_state = visible_snapshot(
        lived_state, viewer="persona", catalog=scene_catalog(session, timeline.world_id, lived_state)
    )
    _wc_seed = lived_state.get("world_clock") if isinstance(lived_state.get("world_clock"), dict) else {}
    _seed_lines = [f"**Previously — {loc_label}** ({_wc_seed.get('time_of_day') or timeline.start_phase or 'Now'})"]
    if lived_state.get("scene_summary"):
        _seed_lines.append(str(lived_state["scene_summary"]).strip())
    elif lived_state.get("character_mood"):
        _seed_lines.append(f"Mood: {lived_state['character_mood']}")
    _seed_threads = [
        t
        for t in (lived_state.get("consequence_threads") or [])
        if isinstance(t, dict) and t.get("status") != "resolved"
    ]
    if _seed_threads:

        def _clip_seed(txt: str, limit: int = 120) -> str:
            s = " ".join(str(txt or "").split())
            if len(s) <= limit:
                return s
            cut = s[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-—.")
            return f"{cut}…" if cut else s[:limit]

        _seed_lines.append(
            "Active threads: " + " · ".join(_clip_seed(t.get("summary") or "", 120) for t in _seed_threads[:3])
        )
    if chat is not None:
        _recent = _path_messages(session, chat, timeline, head, limit=2)
        for _rm in _recent:
            _body = (_rm.content or "").strip()
            if _body and not _body.startswith("!["):
                if len(_body) <= 500:
                    _seed_lines.append(_body)
                else:
                    _cut = _body[:500].rsplit(" ", 1)[0].rstrip(" ,;:-—.")
                    _seed_lines.append(f"{_cut}…" if _cut else _body[:500])
    chapter = StoryChapter(
        story_id=story.id,
        chapter_number=1,
        title=f"Chapter 1: {loc_label}",
        content="\n\n".join(_seed_lines),
    )
    session.add(chapter)
    session.flush()

    timeline.story_id = story.id
    timeline.updated_at = now
    session.add(timeline)
    if chat is not None:
        chat.story_id = story.id
        chat.updated_at = now
        session.add(chat)
    session.flush()
    if head is not None:
        timeline_service.sync_timeline_owners(session, head)
    session.add(timeline)
    session.commit()
    session.refresh(story)
    session.refresh(chapter)
    return {
        "shared": True,
        "created": True,
        "timeline_id": timeline.id,
        "story_id": story.id,
        "chapter_id": chapter.id,
    }


@router.post("/timelines/{timeline_id}/open-chat")
def open_chat_on_timeline(
    timeline_id: str,
    session: Session = Depends(get_session),
):
    """Open (or lazily create) the Live Chat mode sharing this exact Timeline."""
    timeline = session.get(Timeline, timeline_id)
    if not timeline:
        raise NotFoundError("Timeline", timeline_id)

    if timeline.chat_id:
        existing_chat = session.get(Chat, timeline.chat_id)
        if existing_chat is not None:
            return {
                "shared": True,
                "created": False,
                "timeline_id": timeline.id,
                "chat_id": existing_chat.id,
            }

    story = session.get(Story, timeline.story_id) if timeline.story_id else None
    head = timeline_service.head_commit(session, timeline)
    moment = timeline_service.resolve_moment(session, timeline)
    lived_state = timeline_service._extract_lived_state(moment.get("snapshot"))
    lived_state = lived_state if isinstance(lived_state, dict) else {}
    anchor = head or TimelineCommit(
        timeline_id=timeline.id,
        seq=1,
        clock_day=timeline.start_day,
        clock_phase=timeline.start_phase,
        clock_tick=timeline.start_tick,
        clock_location_id=timeline.start_location_id,
        clock_location_label=timeline.start_location_label,
    )
    values = _moment_values(session, timeline, anchor, moment)
    char_ids = list(story.character_ids or []) if story else []
    now = datetime.now(timezone.utc)
    chat = Chat(
        name=(story.title if story else timeline.name) or "Shared Run",
        world_id=timeline.world_id,
        timeline_id=timeline.id,
        story_id=story.id if story else None,
        character_id=char_ids[0] if char_ids else None,
        additional_character_ids=char_ids[1:],
        active_lorebook_ids=list(story.lorebook_ids or []) if story else [],
        location_id=values["location_id"],
        story_location=values["location_label"],
        story_time=timeline_service.format_clock_tick(values["world"], values["day"], values["tick"]),
        scenario_id=story.scenario_id if story else None,
        llm_model=story.llm_model if story else None,
        persona_id=story.persona_id if story else None,
        persona_name=story.persona_name if story else None,
        persona_description=story.persona_description if story else None,
        state_snapshot=lived_state,
        created_at=now,
        updated_at=now,
    )
    session.add(chat)
    session.flush()

    timeline.chat_id = chat.id
    timeline.updated_at = now
    session.add(timeline)
    if story is not None:
        story.chat_id = chat.id
        story.updated_at = now
        session.add(story)
    session.flush()
    if head is not None:
        timeline_service.sync_timeline_owners(session, head)
    session.add(timeline)
    session.commit()
    session.refresh(chat)
    return {
        "shared": True,
        "created": True,
        "timeline_id": timeline.id,
        "chat_id": chat.id,
    }


class CommitStoryChapterRequest(BaseModel):
    chapter_id: str | None = None
    summary: str | None = None


@router.post("/timelines/{timeline_id}/commit-story-chapter")
async def commit_story_chapter_to_timeline(
    timeline_id: str,
    req: CommitStoryChapterRequest | None = None,
    session: Session = Depends(get_session),
):
    """Extract state deltas from a Story chapter and seal them onto the shared Timeline.

    When Story advances time, moves locations, or creates consequences, calling
    this commits the new lived state onto the Timeline head and mirrors it to
    the linked Live Chat automatically via `sync_timeline_owners`.
    """
    from core.entities import StoryChapter
    from services.world_onboarding_service import _run_llm_completion
    from services.updater_service import _apply_story_updater_result, snapshot_copy

    data = req or CommitStoryChapterRequest()
    timeline = session.get(Timeline, timeline_id)
    if not timeline:
        raise NotFoundError("Timeline", timeline_id)
    story = session.get(Story, timeline.story_id) if timeline.story_id else None
    if not story:
        raise NotFoundError("Story", timeline.story_id or timeline_id)

    chapter = (
        session.get(StoryChapter, data.chapter_id)
        if data.chapter_id
        else session.exec(
            select(StoryChapter)
            .where(StoryChapter.story_id == story.id)
            .order_by(StoryChapter.chapter_number.desc())
            .limit(1)
        ).first()
    )
    if not chapter or chapter.story_id != story.id:
        raise NotFoundError("StoryChapter", data.chapter_id or story.id)
    prose = (chapter.content or "").strip()
    if len(prose) < 20:
        raise ValidationError("Chapter has too little text to sync to the timeline")

    cur_snap = snapshot_copy(story.state_snapshot)
    wc = cur_snap.get("world_clock") if isinstance(cur_snap.get("world_clock"), dict) else {}
    sys_prompt = (
        "Extract ONLY grounded factual deltas from this story chapter as a single JSON object. "
        "Keys (omit unchanged): story_location, story_time, clock_day_delta, clock_minutes_delta, weather, "
        "character_mood, current_activity, relationship_status, scene_summary, physical_condition, "
        "inventory_add, inventory_remove, quests_and_goals, consequence_threads (list of {id, summary, scope, location, witnesses, status}), "
        "factions (list of {name, standing_delta, heat_delta, note}). Use real names, NEVER {{user}} or {{char}}."
    )
    user_msg = (
        f"Current state: day={wc.get('day', 1)}, time={wc.get('time_of_day', '')}, location={wc.get('location', '')}\n\n"
        f"Chapter ({chapter.title}):\n{prose[-8000:]}"
    )
    raw_json, _eng = await _run_llm_completion(
        session,
        kind="world_onboarding",
        system_prompt=sys_prompt,
        user_content=user_msg,
        max_output_tokens=1600,
        temperature=0.15,
        timeout=90.0,
    )
    if not raw_json:
        raise ValidationError("Could not extract chapter deltas from LLM right now")

    new_commit = timeline_service.append_commit(
        session,
        timeline,
        kind="story_beat",
        snapshot_after={
            "memory": story.memory,
            "chapter_id": chapter.id,
            "state_snapshot": copy.deepcopy(story.state_snapshot or {}),
        },
        clock_day=wc.get("day") if isinstance(wc.get("day"), int) else None,
        clock_phase=wc.get("time_of_day") if isinstance(wc.get("time_of_day"), str) else None,
        clock_tick=wc.get("tick") if isinstance(wc.get("tick"), int) else None,
        clock_location_label=wc.get("location") if isinstance(wc.get("location"), str) else None,
        summary=(data.summary or f"Story chapter: {chapter.title}")[:160],
    )
    session.flush()
    res = _apply_story_updater_result(
        session,
        story_id=story.id,
        raw_text=raw_json,
        commit_id=new_commit.id,
    )
    session.refresh(story)
    session.refresh(new_commit)
    # Mirror updated state onto the sibling Chat even if the updater returned early
    if not new_commit.snapshot_after or not isinstance(new_commit.snapshot_after, dict):
        new_commit.snapshot_after = {
            "memory": story.memory,
            "chapter_id": chapter.id,
            "state_snapshot": copy.deepcopy(story.state_snapshot or {}),
        }
    timeline_service.sync_timeline_owners(session, new_commit)
    session.commit()
    return {
        "timeline_id": timeline.id,
        "commit_id": new_commit.id,
        "story_id": story.id,
        "chapter_id": chapter.id,
        "applied": res,
        "world_clock": (story.state_snapshot or {}).get("world_clock"),
    }
