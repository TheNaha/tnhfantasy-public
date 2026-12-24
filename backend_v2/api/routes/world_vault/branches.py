from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import Select, func
from sqlmodel import Session, select

from api.deps import get_session, get_chat_repo
from api.routes.world_vault.pagination import set_pagination_headers
from infrastructure.repositories.chat_repo import ChatRepository
from core.entities import Chat, Message, MessageRole, Timeline, TimelineCommit, World
from core.exceptions import NotFoundError, ValidationError

router = APIRouter()

# Row caps for the branch endpoints. Both used to operate on the whole chat:
# the read handed the client every message with its full `content` and
# `alternates` array, and the write copied all of them in one transaction. A
# long roleplay chat reaches thousands of messages, so both are bounded now.
#
# The numbers are sized for what the UI renders — a branch tree for a single
# conversation. 500 rows is a few hundred KB worst case and covers almost every
# chat (chat history itself is hard-capped at 5000 by CHAT_HISTORY_HARD_CAP in
# services/chats.py), and 2000 is the ceiling a client can explicitly ask for.
BRANCH_PAGE_DEFAULT_LIMIT = 500
BRANCH_PAGE_MAX_LIMIT = 2000
# Same ceiling as the read: create_branch refuses rather than silently copying
# a prefix, so its worst case is one 2000-row insert in a single transaction.
BRANCH_COPY_MAX_MESSAGES = 2000


@router.get("/{chat_id}/branches")
def list_branches(
    chat_id: str,
    response: Response,
    limit: int = Query(default=BRANCH_PAGE_DEFAULT_LIMIT, ge=1, le=BRANCH_PAGE_MAX_LIMIT),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Return branch roots and their alternates for a chat, newest page first.

    A "branch root" is a message that has children (alternates or replies in
    a different branch). The response groups messages by branch_id.

    Pagination is message-level, so a branch can straddle a page boundary and
    appear in more than one page. `limit` defaults to
    BRANCH_PAGE_DEFAULT_LIMIT and is capped at BRANCH_PAGE_MAX_LIMIT; the
    response headers X-Total-Count / X-Has-More / X-Limit / X-Offset say
    whether the page is the whole chat.
    """
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    total = session.exec(select(func.count()).select_from(Message).where(Message.chat_id == chat_id)).one()

    messages = session.exec(
        select(Message)
        .where(Message.chat_id == chat_id)
        .order_by(Message.created_at, Message.id)  # id tie-breaks equal timestamps so pages do not overlap
        .offset(offset)
        .limit(limit)
    ).all()

    set_pagination_headers(response, total=total, limit=limit, offset=offset)

    branches: dict[str, list] = {}
    branch_order = []
    for msg in messages:
        bid = msg.branch_id or msg.id
        if bid not in branches:
            branches[bid] = []
            branch_order.append(bid)
        branches[bid].append(
            {
                "id": msg.id,
                "content": msg.content,
                "role": msg.role.value,
                "branch_name": msg.branch_name or "Original",
                "parent_id": msg.parent_id,
                "created_at": msg.created_at.isoformat() if msg.created_at else None,
                "alternates": msg.message_metadata.get("alternates") if msg.message_metadata else None,
            }
        )

    return [{"branch_id": bid, "messages": branches[bid]} for bid in branch_order]


from pydantic import BaseModel


class CreateBranchRequest(BaseModel):
    message_id: str
    branch_name: str | None = None


def _copy_candidates(
    session: Session,
    chat: Chat,
    anchor: Message | None,
    *,
    at: TimelineCommit | tuple[TimelineCommit, Message | None],
) -> tuple[list[Message], Select[tuple[int]]]:
    """Fetch the bounded, reachable transcript prefix for a fork."""
    from infrastructure.repositories.message_repo import resolve_effective_branch, thread_scope
    from services.chat_utils import history_at_head

    anchor_message = at[1] if isinstance(at, tuple) and len(at) == 2 else None
    if anchor_message is None and isinstance(at, TimelineCommit) and at.message_id:
        anchor_message = session.get(Message, at.message_id)
    branch_source = anchor or anchor_message
    branch_id = branch_source.branch_id if branch_source is not None else None
    effective_branch = resolve_effective_branch(session, chat.id, branch_id)
    thread = thread_scope(effective_branch)

    count = select(func.count()).select_from(Message).where(Message.chat_id == chat.id, thread)
    if anchor_message is not None:
        count = count.where(
            (Message.created_at < anchor_message.created_at)
            | ((Message.created_at == anchor_message.created_at) & (Message.id <= anchor_message.id))
        )
    elif isinstance(at, TimelineCommit):
        count = count.where(Message.created_at <= at.created_at)

    copied = history_at_head(
        session,
        chat,
        branch_id=branch_id,
        viewer="director",
        limit=BRANCH_COPY_MAX_MESSAGES + 1,
        tail=False,
        at=at,
    )
    return copied, count


def _ensure_chat_timeline(session: Session, chat):
    """The chat's timeline, backfilled on the fly if the chat predates them.

    Genesis + one sealed commit per existing message, snapshot on the final
    commit — the same shape migration 123 produces, so every path below it is
    uniform. A chat with no messages still gets its genesis commit.
    """
    import copy as _copy

    from sqlmodel import select as _select

    from services import timeline_service

    timeline = timeline_service.timeline_for_chat(session, chat)
    if timeline is not None:
        return timeline
    timeline = timeline_service.create_timeline(
        session,
        world_id=chat.world_id,
        kind="chat",
        chat_id=chat.id,
        name=chat.name,
    )
    # Id-only projection (I-7): the backfill appends one commit per
    # message and never reads content/alternates, so materializing full
    # Message rows for a thousand-turn chat was pure waste. Restored
    # 2026-12-14 (audit B-17).
    existing_ids = session.exec(
        _select(Message.id).where(Message.chat_id == chat.id).order_by(Message.created_at, Message.id)
    ).all()
    existing = [type("MsgRef", (), {"id": mid}) for mid in existing_ids]
    for i, m in enumerate(existing):
        is_final = i == len(existing) - 1
        timeline_service.append_commit(
            session,
            timeline,
            kind="chat_turn",
            message_id=m.id,
            snapshot_after=_copy.deepcopy(chat.state_snapshot or {}) if is_final and chat.state_snapshot else None,
            sealed=True,
        )
    session.flush()
    return timeline


def _reachable_commits(session: Session, timeline: Timeline, end_commit):
    """Return the first-parent ancestry ending at `end_commit`, oldest first."""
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
        parent = by_id.get(parents[0])
        if parent is None:
            candidate = session.get(TimelineCommit, parents[0])
            parent = candidate if candidate is not None and candidate.timeline_id == timeline.id else None
        current = parent
    chain.reverse()
    return chain


def _anchor_moment(session: Session, timeline, commit):
    from services import timeline_service

    moment = timeline_service.resolve_moment(session, timeline, at=commit)
    snapshot = moment.get("snapshot") if isinstance(moment, dict) else None
    lived = timeline_service._extract_lived_state(snapshot)
    return moment, snapshot, lived if isinstance(lived, dict) else {}


def _anchor_start(session: Session, timeline, commit, lived: dict) -> dict:
    from services import timeline_service

    world = session.get(World, timeline.world_id)
    calendar = timeline_service.resolve_calendar(world)
    clock = lived.get("world_clock") if isinstance(lived.get("world_clock"), dict) else {}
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
    }


def _resolve_anchor_commit(session: Session, chat, timeline, anchor: Message):
    """Resolve a reply exactly and a user message to its pre-reply moment."""
    exact = (
        session.exec(
            select(TimelineCommit)
            .where(TimelineCommit.timeline_id == timeline.id, TimelineCommit.message_id == anchor.id)
            .order_by(TimelineCommit.seq.desc())
            .limit(1)
        ).first()
        if anchor.role != MessageRole.USER
        else None
    )
    if exact is not None:
        commit = exact
    else:
        prior_message = session.exec(
            select(TimelineCommit)
            .join(Message, TimelineCommit.message_id == Message.id)
            .where(
                TimelineCommit.timeline_id == timeline.id,
                Message.chat_id == chat.id,
                (Message.created_at < anchor.created_at)
                | ((Message.created_at == anchor.created_at) & (Message.id < anchor.id)),
            )
            .order_by(Message.created_at.desc(), Message.id.desc(), TimelineCommit.seq.desc())
            .limit(1)
        ).first()
        prior_marker = session.exec(
            select(TimelineCommit)
            .where(
                TimelineCommit.timeline_id == timeline.id,
                TimelineCommit.message_id.is_(None),
                TimelineCommit.created_at <= anchor.created_at,
            )
            .order_by(TimelineCommit.seq.desc())
            .limit(1)
        ).first()
        candidates = [candidate for candidate in (prior_message, prior_marker) if candidate is not None]
        commit = (
            max(candidates, key=lambda candidate: candidate.seq)
            if candidates
            else session.exec(
                select(TimelineCommit)
                .where(TimelineCommit.timeline_id == timeline.id)
                .order_by(TimelineCommit.seq.asc())
                .limit(1)
            ).first()
        )
    if commit is None:
        return None, None, True
    moment, snapshot, _lived = _anchor_moment(session, timeline, commit)
    return commit, snapshot, bool(moment.get("approximate"))


def fork_chat_at(session: Session, chat, *, anchor_message=None, anchor_commit=None, branch_name: str | None = None):
    """Stage a new Chat/Timeline at a resolved message or commit anchor.

    Each copied transcript row receives its own historical snapshot. If the
    selected moment is a later message-less event, it is appended after the
    copied prefix instead of overwriting its last reply. The caller owns the
    transaction and any play-version claim.
    """
    import copy as _copy

    from core.entities import Chat as _Chat
    from services import timeline_service

    if (anchor_message is None) == (anchor_commit is None):
        raise ValidationError(message="fork_chat_at requires exactly one anchor", field="anchor")

    requested_anchor_message = anchor_message
    source_timeline = _ensure_chat_timeline(session, chat)
    if anchor_message is not None and anchor_message.chat_id != chat.id:
        raise NotFoundError("Message", anchor_message.id)
    if anchor_commit is not None and anchor_commit.timeline_id != source_timeline.id:
        raise NotFoundError("TimelineCommit", anchor_commit.id)

    if anchor_commit is not None:
        resolved_commit = anchor_commit
        chain = _reachable_commits(session, source_timeline, resolved_commit)
        if anchor_message is None:
            for ancestor in reversed(chain):
                if not ancestor.message_id:
                    continue
                candidate = session.get(Message, ancestor.message_id)
                if candidate is not None and candidate.chat_id == chat.id:
                    anchor_message = candidate
                    break
    else:
        resolved_commit, _anchor_snapshot, _approximate = _resolve_anchor_commit(
            session, chat, source_timeline, anchor_message
        )
        if resolved_commit is None:
            raise ValidationError(message="The selected message has no reachable timeline anchor", field="message_id")
        chain = _reachable_commits(session, source_timeline, resolved_commit)

    copy_at = (resolved_commit, requested_anchor_message) if requested_anchor_message is not None else resolved_commit
    branch_msgs, copy_count = _copy_candidates(session, chat, anchor_message, at=copy_at)

    if len(branch_msgs) > BRANCH_COPY_MAX_MESSAGES:
        total = session.exec(copy_count).one() if copy_count is not None else len(branch_msgs)
        raise ValidationError(
            message=(
                f"Branching from this message would copy {total} messages, over the "
                f"{BRANCH_COPY_MAX_MESSAGES}-message limit. Branch from a later message, "
                "or start a new chat."
            ),
            field="message_id",
        )

    moment, _raw_snapshot, fork_snapshot = _anchor_moment(session, source_timeline, resolved_commit)
    start = _anchor_start(session, source_timeline, resolved_commit, fork_snapshot)
    approximate = bool(moment.get("approximate"))
    branch_name = branch_name or f"Branch {datetime.now(timezone.utc).strftime('%H:%M')}"
    new_branch_id = str(uuid4())

    excluded = {
        "id",
        "created_at",
        "updated_at",
        "timeline_id",
        "state_snapshot",
        "idle_sim_enabled",
        "messages",
        "character",
        "name",
        "active_branch_id",
        "share_token",
        "story_id",
    }
    fork_fields = {
        field_name: _copy.deepcopy(getattr(chat, field_name))
        for field_name in _Chat.model_fields
        if field_name not in excluded and hasattr(chat, field_name)
    }
    fork_fields.update(
        location_id=start["location_id"],
        story_location=start["location_label"],
        story_time=timeline_service.format_clock_tick(start["world"], start["day"], start["tick"]),
    )
    fork_chat = _Chat(
        **fork_fields,
        name=f"{chat.name} — {branch_name}",
        state_snapshot=_copy.deepcopy(fork_snapshot),
        timeline_id=None,
        active_branch_id=new_branch_id,
        idle_sim_enabled=False,
    )
    session.add(fork_chat)
    session.flush()

    reachable_by_id = {commit.id: commit for commit in chain}
    reachable_by_message = {commit.message_id: commit for commit in chain if commit.message_id}
    chain_position = {commit.id: index for index, commit in enumerate(chain)}
    response_commit_by_parent = {}
    for source_message in branch_msgs:
        response_commit = reachable_by_message.get(source_message.id)
        if response_commit is not None and source_message.parent_id:
            response_commit_by_parent[source_message.parent_id] = response_commit
    source_message_times: dict[str, datetime] = {}
    source_message_ids = list(reachable_by_message)
    for offset in range(0, len(source_message_ids), 500):
        batch = source_message_ids[offset : offset + 500]
        for message_id, created_at in session.exec(
            select(Message.id, Message.created_at).where(Message.chat_id == chat.id, Message.id.in_(batch))
        ).all():
            source_message_times[message_id] = created_at
    old_to_new: dict[str, str] = {}
    previous_new_id: str | None = None
    copied_rows: list[tuple[Message, Message, TimelineCommit | None, TimelineCommit | None]] = []

    def _source_for_message(message: Message) -> tuple[TimelineCommit | None, TimelineCommit | None]:
        metadata = message.message_metadata if isinstance(message.message_metadata, dict) else {}
        jump = metadata.get("timeline_time_jump")
        rewind = metadata.get("timeline_rewind")
        linked_id = jump.get("commit_id") if isinstance(jump, dict) else None
        if linked_id is None and isinstance(rewind, dict):
            linked_id = rewind.get("to_commit_id")
        exact = reachable_by_id.get(linked_id) if isinstance(linked_id, str) else None
        if message.role != MessageRole.USER:
            exact = exact or reachable_by_message.get(message.id)
        if exact is not None:
            return exact, exact
        if message.role == MessageRole.USER:
            reply_commit = response_commit_by_parent.get(message.id)
            if reply_commit is not None:
                reply_index = chain_position[reply_commit.id]
                return None, chain[max(0, reply_index - 1)]
            if anchor_message is not None and message.id == anchor_message.id:
                return None, resolved_commit
        prior = None
        for candidate in chain:
            source_created_at = source_message_times.get(candidate.message_id) if candidate.message_id else None
            if source_created_at is not None and (
                source_created_at < message.created_at
                or (source_created_at == message.created_at and candidate.message_id <= message.id)
            ):
                prior = candidate
            elif source_created_at is None and not candidate.message_id and candidate.created_at <= message.created_at:
                prior = candidate
        return None, prior or (chain[0] if chain else None)

    for source_message in branch_msgs:
        new_id = str(uuid4())
        old_to_new[source_message.id] = new_id
        parent_new_id = (
            old_to_new.get(source_message.parent_id) if source_message.parent_id else None
        ) or previous_new_id
        new_message = Message(
            id=new_id,
            chat_id=fork_chat.id,
            role=source_message.role,
            kind=source_message.kind,
            character_id=source_message.character_id,
            content=source_message.content,
            image_path=source_message.image_path,
            tool_calls=_copy.deepcopy(source_message.tool_calls) if source_message.tool_calls else None,
            message_metadata=_copy.deepcopy(source_message.message_metadata)
            if source_message.message_metadata
            else None,
            pinned=source_message.pinned,
            parent_id=parent_new_id,
            branch_id=new_branch_id,
            branch_name=branch_name,
            created_at=source_message.created_at,
            updated_at=datetime.now(timezone.utc),
        )
        session.add(new_message)
        exact_source, state_source = _source_for_message(source_message)
        copied_rows.append((source_message, new_message, exact_source, state_source))
        previous_new_id = new_id
    session.flush()

    fork_timeline = timeline_service.fork_timeline(
        session,
        source_timeline,
        at_commit=resolved_commit,
        new_name=fork_chat.name,
        chat_id=fork_chat.id,
        start_day=start["day"],
        start_phase=start["phase"],
        start_tick=start["tick"],
        start_location_id=start["location_id"],
        start_location_label=start["location_label"],
        initial_snapshot=_copy.deepcopy(fork_snapshot),
    )
    # Keep explicitly unlinked places unlinked if an older fork helper used
    # truthy fallbacks to the source timeline's start location.
    fork_timeline.start_location_id = start["location_id"]
    fork_timeline.start_location_label = start["location_label"]
    genesis = timeline_service.head_commit(session, fork_timeline)
    if genesis is not None:
        genesis.clock_location_id = start["location_id"]
        genesis.clock_location_label = start["location_label"]
        genesis.summary = f"Forked from {source_timeline.name or chat.name} at seq {resolved_commit.seq}"
        session.add(genesis)

    moment_cache: dict[str, dict] = {}

    def _state_at(source_commit: TimelineCommit) -> tuple[dict, dict]:
        source_moment = moment_cache.get(source_commit.id)
        if source_moment is None:
            source_moment = timeline_service.resolve_moment(session, source_timeline, at=source_commit)
            moment_cache[source_commit.id] = source_moment
        raw = source_moment.get("snapshot") if isinstance(source_moment, dict) else None
        lived = timeline_service._extract_lived_state(raw)
        lived = lived if isinstance(lived, dict) else {}
        clock = lived.get("world_clock") if isinstance(lived.get("world_clock"), dict) else {}
        return lived, clock

    calendar = timeline_service.resolve_calendar(start["world"])
    represented_commit_ids: set[str] = set()
    for source_message, new_message, exact_source, state_source in copied_rows:
        state_commit = state_source or resolved_commit
        lived, clock = _state_at(state_commit)
        copy_day = clock.get("day") if isinstance(clock.get("day"), int) else state_commit.clock_day
        if not isinstance(copy_day, int):
            copy_day = start["day"]
        copy_tick = clock.get("tick") if isinstance(clock.get("tick"), int) else state_commit.clock_tick
        if not isinstance(copy_tick, int):
            copy_tick = start["tick"]
        copy_phase = clock.get("time_of_day") if isinstance(clock.get("time_of_day"), str) else None
        if isinstance(copy_tick, int):
            copy_phase = timeline_service.phase_at_tick(calendar, copy_tick)
        elif not copy_phase:
            copy_phase = state_commit.clock_phase or start["phase"]
        copy_location_id = clock.get("location_id") if "location_id" in clock else state_commit.clock_location_id
        copy_location_label = clock.get("location") if "location" in clock else state_commit.clock_location_label
        copied_commit = timeline_service.append_commit(
            session,
            fork_timeline,
            kind=exact_source.kind if exact_source is not None else "chat_turn",
            message_id=new_message.id,
            snapshot_after=_copy.deepcopy(lived),
            clock_day=copy_day,
            clock_phase=copy_phase,
            clock_tick=copy_tick,
            clock_location_id=copy_location_id,
            clock_location_label=copy_location_label,
            summary=(exact_source.summary if exact_source is not None else None)
            or ((source_message.content or "")[:120] or None),
            journal_entry_id=exact_source.journal_entry_id if exact_source is not None else None,
            sealed=True,
            project=False,
        )
        if exact_source is not None:
            copied_commit.world_events = _copy.deepcopy(exact_source.world_events or [])
            represented_commit_ids.add(exact_source.id)
        session.add(copied_commit)

    # A later message-less event (or an event-only empty fork) remains the
    # final sealed point without rewriting any copied historical snapshot.
    is_genesis_anchor = resolved_commit.seq == 1 and not (resolved_commit.parent_commit_ids or [])
    if resolved_commit.id not in represented_commit_ids and not is_genesis_anchor:
        final_anchor = timeline_service.append_commit(
            session,
            fork_timeline,
            kind=resolved_commit.kind,
            snapshot_after=_copy.deepcopy(fork_snapshot),
            clock_day=start["day"],
            clock_phase=start["phase"],
            clock_tick=start["tick"],
            clock_location_id=start["location_id"],
            clock_location_label=start["location_label"],
            summary=resolved_commit.summary,
            journal_entry_id=resolved_commit.journal_entry_id,
            sealed=True,
            project=False,
        )
        final_anchor.world_events = _copy.deepcopy(resolved_commit.world_events or [])
        session.add(final_anchor)

    session.flush()
    final_commit = timeline_service.head_commit(session, fork_timeline)
    if final_commit is not None:
        timeline_service.sync_timeline_owners(session, final_commit)
    session.flush()
    return {
        "chat": fork_chat,
        "timeline": fork_timeline,
        "branch_id": new_branch_id,
        "branch_name": branch_name,
        "old_to_new": old_to_new,
        "snapshot_approximate": approximate,
        "anchor_message_id": anchor_message.id if anchor_message else None,
    }


def ensure_playable_chat(session: Session, chat):
    """Return the playable Chat, staging a fork when HEAD is behind the tip.

    Callers validate and claim the original moment first. This helper flushes
    the fork only; it never commits or advances a play version itself.
    """
    from services import timeline_service

    timeline = timeline_service.timeline_for_chat(session, chat)
    if timeline is None:
        return chat
    head = timeline_service.head_commit(session, timeline)
    tip = timeline_service.tip_commit(session, timeline)
    if head is None or tip is None or head.id == tip.id:
        return chat
    return fork_chat_at(session, chat, anchor_commit=head, branch_name="After rewind")["chat"]


@router.post("/{chat_id}/branches")
def create_branch(
    chat_id: str,
    data: CreateBranchRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Fork a chat: mint a NEW chat row + timeline that continue from `message_id`.

    A fork is a parallel universe, not an in-chat branch switch: the new chat
    owns its own Timeline (pointing back at the anchor commit), its own copy of
    the messages up to the anchor, and the state snapshot AS OF the anchor,
    resolved via `timeline_service.snapshot_at`. Bounded by
    BRANCH_COPY_MAX_MESSAGES — exceeding it is a 400, never a truncation.
    """
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    anchor = session.get(Message, data.message_id)
    if not anchor or anchor.chat_id != chat_id:
        raise NotFoundError("Message", data.message_id)

    action_at = datetime.now(timezone.utc)
    result = fork_chat_at(session, chat, anchor_message=anchor, branch_name=data.branch_name)
    from services import timeline_service

    timeline_service.stamp_play(result["timeline"], at=action_at)
    session.add(result["timeline"])
    session.commit()
    old_to_new = result["old_to_new"]
    return {
        "branch_id": result["branch_id"],
        "branch_name": result["branch_name"],
        "anchor_message_id": anchor.id,
        "new_first_message_id": list(old_to_new.values())[0] if old_to_new else None,
        "new_anchor_message_id": list(old_to_new.values())[-1] if old_to_new else None,
        "chat_id": result["chat"].id,
        "timeline_id": result["timeline"].id,
        "snapshot_approximate": result["snapshot_approximate"],
    }


@router.get("/{chat_id}/messages/{message_id}/alternates")
def get_alternates(
    chat_id: str,
    message_id: str,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Get all alternate replies for a character message (the swipe alternates)."""
    msg = session.get(Message, message_id)
    if not msg or msg.chat_id != chat_id:
        raise NotFoundError("Message", message_id)

    meta = msg.message_metadata or {}
    alternates = meta.get("alternates")
    active = meta.get("active_index", 0)

    return {
        "message_id": msg.id,
        "alternates": alternates or [],
        "active_index": active,
        "content": msg.content,
    }
