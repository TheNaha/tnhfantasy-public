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

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel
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
from core.exceptions import NotFoundError, ValidationError
from services import timeline_service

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


class RewindRequest(BaseModel):
    commit_id: str


@router.post("/timelines/{timeline_id}/rewind")
def rewind_timeline(timeline_id: str, data: RewindRequest, session: Session = Depends(get_session)):
    """Move HEAD to `commit_id` and restore that point's snapshot.

    Rewind is recorded, never destructive: the abandoned future keeps its
    commits (and stays reachable as the timeline's tip); sending from a
    rewound HEAD auto-forks instead of overwriting it. A system marker
    message records the rewind in the chat transcript.
    """
    timeline = session.get(Timeline, timeline_id)
    if not timeline:
        raise NotFoundError("Timeline", timeline_id)
    target = session.get(TimelineCommit, data.commit_id)
    if not target or target.timeline_id != timeline.id:
        raise NotFoundError("TimelineCommit", data.commit_id)

    snapshot, _ = timeline_service.snapshot_at(session, target)
    approximate = snapshot is None

    chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    if chat is not None and snapshot is not None:
        chat.state_snapshot = copy.deepcopy(snapshot)
        chat.updated_at = datetime.now(timezone.utc)
        session.add(chat)

    from_seq = None
    head = timeline_service.head_commit(session, timeline)
    if head is not None:
        from_seq = head.seq
    timeline.head_commit_id = target.id
    timeline.updated_at = datetime.now(timezone.utc)
    session.add(timeline)

    if chat is not None:
        session.add(
            Message(
                chat_id=chat.id,
                role=MessageRole.SYSTEM,
                kind=MessageKind.SYSTEM,
                content=f"— rewound to {target.kind} #{target.seq} —"
                if not approximate
                else "— rewound (state approximate) —",
                message_metadata={
                    "timeline_rewind": {
                        "from_commit_id": head.id if head else None,
                        "from_seq": from_seq,
                        "to_commit_id": target.id,
                        "to_seq": target.seq,
                        "at_seq": target.seq,
                        "snapshot_approximate": approximate,
                    }
                },
            )
        )
    session.commit()
    return {
        "timeline_id": timeline.id,
        "head_commit_id": target.id,
        "snapshot_approximate": approximate,
    }


class TimeJumpRequest(BaseModel):
    day: int
    tick: int | None = None
    phase: str | None = None
    location_label: str | None = None
    location_id: str | None = None
    summary: str | None = None


@router.post("/timelines/{timeline_id}/time-jump")
def time_jump(timeline_id: str, data: TimeJumpRequest, session: Session = Depends(get_session)):
    """Set the timeline's clock to an explicit (day, tick/phase).

    In-fiction time travel/skip: appends a sealed `time_jump` commit and
    rewrites the chat's live clock to match. Any direction is allowed
    (backwards past the tip included); a rewound timeline is refused —
    see `timeline_service.append_time_jump`. A system marker records the
    jump in a chat transcript.
    """
    from datetime import datetime as _dt

    timeline = session.get(Timeline, timeline_id)
    if not timeline:
        raise NotFoundError("Timeline", timeline_id)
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
    chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    if chat is not None:
        session.add(
            Message(
                chat_id=chat.id,
                role=MessageRole.SYSTEM,
                kind=MessageKind.SYSTEM,
                content=f"— time jump: {commit.summary or commit.kind} —",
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
    timeline.updated_at = _dt.now(timezone.utc)
    session.add(timeline)
    session.commit()
    return {
        "timeline_id": timeline.id,
        "commit_id": commit.id,
        "seq": commit.seq,
        "kind": commit.kind,
        "clock_day": commit.clock_day,
        "clock_phase": commit.clock_phase,
        "clock_tick": commit.clock_tick,
        "summary": commit.summary,
    }


class CreateStoryBranchRequest(BaseModel):
    beat_id: str
    branch_name: str | None = None


def fork_story_at_beat(session: Session, story: Story, anchor_beat: StoryBeat, branch_name: str | None = None) -> dict:
    """Mint the forked story + timeline continuing from `anchor_beat`.

    Chapters and beats up to the anchor are copied (new ids, same positions);
    the fork's timeline carries one story_beat commit per copied beat and
    points back at the anchor commit. Caller owns the transaction.
    Returns {"story", "timeline", "chapter_map", "snapshot_approximate"}.
    """
    anchor_chapter = session.get(StoryChapter, anchor_beat.chapter_id)
    if not anchor_chapter or anchor_chapter.story_id != story.id:
        raise NotFoundError("StoryBeat", anchor_beat.id)
    source_timeline = timeline_service.timeline_for_story(session, story)
    if source_timeline is None:
        raise NotFoundError("Timeline", story.id)
    anchor_commit = session.exec(
        select(TimelineCommit).where(
            TimelineCommit.timeline_id == source_timeline.id,
            TimelineCommit.beat_id == anchor_beat.id,
        )
    ).first()
    if anchor_commit is None:
        raise ValidationError(
            message="Anchor beat has no timeline commit; branch from a committed beat.", field="beat_id"
        )

    branch_name = branch_name or f"Branch {datetime.now(timezone.utc).strftime('%H:%M')}"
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
        memory=story.memory,
        is_archived=False,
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

    chapters = session.exec(
        select(StoryChapter).where(StoryChapter.story_id == story.id).order_by(StoryChapter.chapter_number)
    ).all()
    copied_beats: list[StoryBeat] = []
    chapter_map: dict[str, StoryChapter] = {}
    for chapter in chapters:
        if chapter.chapter_number > anchor_chapter.chapter_number:
            break
        new_chapter = StoryChapter(
            story_id=fork_story.id,
            chapter_number=chapter.chapter_number,
            title=chapter.title,
            content="",
            beats=[],
            image_paths=copy.deepcopy(chapter.image_paths or []),
        )
        session.add(new_chapter)
        session.flush()
        chapter_map[chapter.id] = new_chapter
        beats = session.exec(
            select(StoryBeat).where(StoryBeat.chapter_id == chapter.id).order_by(StoryBeat.position, StoryBeat.id)
        ).all()
        for beat in beats:
            if chapter.chapter_number == anchor_chapter.chapter_number and beat.position > anchor_beat.position:
                continue
            new_beat = StoryBeat(
                chapter_id=new_chapter.id,
                position=beat.position,
                parent_beat_id=beat.parent_beat_id,
                role=beat.role,
                content=beat.content,
                audio_path=beat.audio_path,
                extra=copy.deepcopy(beat.extra or {}),
                alternates=copy.deepcopy(beat.alternates or []),
                active_index=beat.active_index,
            )
            session.add(new_beat)
            copied_beats.append(new_beat)
        session.flush()

    fork_timeline = timeline_service.fork_timeline(
        session,
        source_timeline,
        at_commit=anchor_commit,
        new_name=fork_story.title,
        story_id=fork_story.id,
    )
    _anchor_snap, _anchor_src = timeline_service.snapshot_at(session, anchor_commit)
    _lived_state: dict = {}
    if isinstance(_anchor_snap, dict) and isinstance(_anchor_snap.get("state_snapshot"), dict):
        _lived_state = copy.deepcopy(_anchor_snap["state_snapshot"])
    for i, beat in enumerate(copied_beats):
        is_anchor = i == len(copied_beats) - 1
        timeline_service.append_commit(
            session,
            fork_timeline,
            kind="story_beat",
            beat_id=beat.id,
            snapshot_after={"memory": fork_story.memory, "beat_id": beat.id, "state_snapshot": _lived_state}
            if is_anchor
            else None,
            summary=(beat.content or "")[:120] or None,
            sealed=True,
        )
    session.flush()
    return {
        "story": fork_story,
        "timeline": fork_timeline,
        "chapter_map": chapter_map,
        "snapshot_approximate": _anchor_snap is None,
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

    result = fork_story_at_beat(session, story, anchor_beat, branch_name=data.branch_name)
    session.commit()
    return {
        "branch_name": result["story"].title.rsplit(" — ", 1)[-1],
        "anchor_beat_id": anchor_beat.id,
        "story_id": result["story"].id,
        "timeline_id": result["timeline"].id,
        "snapshot_approximate": result["snapshot_approximate"],
    }


class TravelRequest(BaseModel):
    destination_location_id: str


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
        )

    if idempotency_key and idempotency_key.strip():
        import asyncio

        dedup_key = make_key("travel_timeline", timeline_id, req.destination_location_id, idempotency_key.strip())
        return asyncio.run(deduplicated(dedup_key, lambda: asyncio.to_thread(_travel)))
    return _travel()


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
