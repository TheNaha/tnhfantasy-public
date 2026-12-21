from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import Select, func
from sqlmodel import Session, select

from api.deps import get_session, get_chat_repo
from api.routes.world_vault.pagination import set_pagination_headers
from infrastructure.repositories.chat_repo import ChatRepository
from core.entities import Message, TimelineCommit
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
    session: Session, chat_id: str, anchor: Message, anchor_branch: str
) -> tuple[list[Message], Select[tuple[int]]]:
    """Messages create_branch would copy, at most BRANCH_COPY_MAX_MESSAGES + 1.

    The +1 is the overflow probe: fetching one row past the cap is what lets the
    caller refuse an over-long branch without first materialising all of it.
    The second element is the matching COUNT, used only to report the real
    number when the cap is exceeded.
    """
    count = (
        select(func.count())
        .select_from(Message)
        .where(Message.chat_id == chat_id)
        .where(Message.branch_id == anchor_branch)  # type: ignore
        .where(Message.created_at <= anchor.created_at)
    )
    rows = session.exec(
        select(Message)
        .where(Message.chat_id == chat_id)
        .where(Message.branch_id == anchor_branch)  # type: ignore
        .where(Message.created_at <= anchor.created_at)
        .order_by(Message.created_at, Message.id)
        .limit(BRANCH_COPY_MAX_MESSAGES + 1)
    ).all()
    if rows:
        return list(rows), count

    # The original thread carries no branch_id on its rows, so fall back to the
    # original thread's messages up to the anchor.
    #
    # The `branch_id IS NULL` predicate is load-bearing, not redundant. Branch
    # copies share their originals' `chat_id` AND `created_at`, so an unfiltered
    # "everything in the chat up to the anchor" also matched every message of
    # every PREVIOUSLY created branch. Branching from the main thread therefore
    # silently merged every other branch into the new one, retagged with the new
    # branch_id, and corrupted the tree — with no error anywhere.
    #
    # It also has to be `IS NULL` and not `!= anchor.id`, which is the same
    # convention `_branch_scope` in `chats.py` uses, so "the original thread"
    # means one thing across the module.
    original_thread = Message.branch_id.is_(None)
    count = (
        select(func.count())
        .select_from(Message)
        .where(Message.chat_id == chat_id)
        .where(original_thread)
        .where(Message.created_at <= anchor.created_at)
    )
    fallback = session.exec(
        select(Message)
        .where(Message.chat_id == chat_id)
        .where(original_thread)
        .where(Message.created_at <= anchor.created_at)
        .order_by(Message.created_at, Message.id)
        .limit(BRANCH_COPY_MAX_MESSAGES + 1)
    ).all()
    return list(fallback), count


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


def _resolve_anchor_commit(session: Session, chat, timeline, anchor: Message):
    """(commit, snapshot, approximate) for branching from `anchor` message.

    Exact commit match first (anchors on assistant replies). A user/system
    message has no commit of its own — live commits reference the reply that
    completed the turn — so resolve to the last commit whose message sorts
    strictly before the anchor: the state the anchor was written against.
    Before the first reply that is genesis, whose snapshot (preserved at the
    first seal) is the initial state; legacy timelines without one resolve
    approximate and the caller falls back to the chat's current snapshot.
    """
    from sqlmodel import select as _select

    from services import timeline_service

    commit = session.exec(
        _select(timeline_service.TimelineCommit).where(
            timeline_service.TimelineCommit.timeline_id == timeline.id,
            timeline_service.TimelineCommit.message_id == anchor.id,
        )
    ).first()
    if commit is None:
        # Bounded predecessor lookup (I-7): the newest commit on this
        # timeline whose message sorts strictly before the anchor,
        # resolved in SQL instead of loading every commit + every
        # message of the chat. Falls back to the genesis commit (the
        # first by seq) when no predecessor exists — same semantics as
        # the old load-all scan. Restored 2026-12-14 (audit B-17).
        TC = timeline_service.TimelineCommit
        commit = session.exec(
            _select(TC)
            .join(Message, TC.message_id == Message.id)
            .where(
                TC.timeline_id == timeline.id,
                TC.message_id.is_not(None),
                (Message.created_at < anchor.created_at)
                | ((Message.created_at == anchor.created_at) & (Message.id < anchor.id)),
            )
            # seq DESC tiebreak: two commits can reference one message
            # (sealed + genesis-shadow); the newest commit on that
            # message is the live one (2026-12-11 review).
            .order_by(Message.created_at.desc(), Message.id.desc(), TC.seq.desc())
            .limit(1)
        ).first()
        if commit is None:
            commit = session.exec(
                _select(TC).where(TC.timeline_id == timeline.id).order_by(TC.seq.asc()).limit(1)
            ).first()
    if commit is None:
        return None, None, True
    snapshot, _ = timeline_service.snapshot_at(session, commit)
    return commit, snapshot, snapshot is None


def fork_chat_at(session: Session, chat, *, anchor_message=None, anchor_commit=None, branch_name: str | None = None):
    """Mint the forked chat + timeline. Caller owns the transaction (commits).

    Exactly one anchor is required: a message (branch endpoint) or a commit
    (send-after-rewind auto-fork). Returns a dict with the fork chat, its
    timeline, the new branch id/name, the old->new message id map, and whether
    the carried snapshot is approximate. Raises ValidationError over the copy
    cap — before any write beyond a flushed timeline backfill.
    """
    import copy as _copy

    from core.entities import Chat as _Chat

    from services import timeline_service

    if (anchor_message is None) == (anchor_commit is None):
        raise ValidationError(message="fork_chat_at requires exactly one anchor", field="anchor")

    source_timeline = _ensure_chat_timeline(session, chat)
    if anchor_commit is not None:
        # Commit-anchored (auto-fork after rewind/tick): the prefix ends at
        # the anchor's message. Commits without a message (genesis,
        # world_tick, phase-crossing markers) resolve to the nearest
        # ANCESTOR commit carrying one — walking parent_commit_ids[0] — so
        # rewind-to-tick forks the full lived prefix, not an empty one.
        # Only a chain with no message commit at all (true genesis) forks
        # empty, at the message before the first turn if one exists.
        if anchor_commit.message_id:
            anchor_message = session.get(Message, anchor_commit.message_id)
        _snap_commit = anchor_commit
        if anchor_message is None:
            _ancestor = anchor_commit
            _seen: set[str] = set()
            while _ancestor is not None and not _ancestor.message_id and _ancestor.id not in _seen:
                _seen.add(_ancestor.id)
                _parents = _ancestor.parent_commit_ids or []
                _ancestor = session.get(TimelineCommit, _parents[0]) if _parents else None
            if _ancestor is not None and _ancestor.message_id:
                anchor_message = session.get(Message, _ancestor.message_id)
        if anchor_message is None:
            commits = timeline_service.commits_of(session, source_timeline)
            first_turn_msg = next((c.message_id for c in commits if c.message_id), None)
            if first_turn_msg:
                _fm = session.get(Message, first_turn_msg)
                if _fm is not None:
                    _before = session.exec(
                        select(Message)
                        .where(Message.chat_id == chat.id, Message.created_at < _fm.created_at)
                        .order_by(Message.created_at.desc(), Message.id.desc())
                        .limit(1)
                    ).first()
                    anchor_message = _before
        if anchor_message is None:
            # Nothing precedes the anchor: an empty fork at genesis.
            resolved_commit, anchor_snapshot, approximate = anchor_commit, None, True
            branch_msgs, copy_count = [], None
        else:
            # Lineage points at the anchor the user actually picked; the
            # snapshot is the one as of the nearest message commit (the
            # tick commits between carry their own snapshots, walked by
            # snapshot_at from the anchor itself).
            resolved_commit = anchor_commit
            _snap, _ = timeline_service.snapshot_at(session, _snap_commit)
            anchor_snapshot, approximate = _snap, _snap is None
            branch_msgs, copy_count = None, None  # resolved below via _copy_candidates
    else:
        resolved_commit, anchor_snapshot, approximate = _resolve_anchor_commit(
            session, chat, source_timeline, anchor_message
        )
        branch_msgs, copy_count = None, None

    branch_name = branch_name or f"Branch {datetime.now(timezone.utc).strftime('%H:%M')}"
    new_branch_id = str(uuid4())
    fork_snapshot = anchor_snapshot if anchor_snapshot is not None else _copy.deepcopy(chat.state_snapshot or {})

    if branch_msgs is None:
        anchor_branch = anchor_message.branch_id or anchor_message.id
        branch_msgs, copy_count = _copy_candidates(session, chat.id, anchor_message, anchor_branch)
        if len(branch_msgs) > BRANCH_COPY_MAX_MESSAGES:
            total = session.exec(copy_count).one()
            raise ValidationError(
                message=(
                    f"Branching from this message would copy {total} messages, over the "
                    f"{BRANCH_COPY_MAX_MESSAGES}-message limit. Branch from a later message, "
                    "or start a new chat."
                ),
                field="message_id",
            )

    _EXCLUDE = {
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
    }
    fork_fields = {
        name: _copy.deepcopy(getattr(chat, name))
        for name in _Chat.model_fields
        if name not in _EXCLUDE and hasattr(chat, name)
    }
    fork_chat = _Chat(
        **fork_fields,
        name=f"{chat.name} — {branch_name}",
        state_snapshot=fork_snapshot,
        timeline_id=None,
        active_branch_id=new_branch_id,
        idle_sim_enabled=False,
    )
    session.add(fork_chat)
    session.flush()

    old_to_new: dict[str, str] = {}
    previous_new_id: str | None = None
    new_messages: list[Message] = []
    for msg in branch_msgs:
        new_id = str(uuid4())
        old_to_new[msg.id] = new_id
        parent_new_id = (old_to_new.get(msg.parent_id) if msg.parent_id else None) or previous_new_id
        new_msg = Message(
            id=new_id,
            chat_id=fork_chat.id,
            role=msg.role,
            kind=msg.kind,
            character_id=msg.character_id,
            content=msg.content,
            image_path=msg.image_path,
            tool_calls=_copy.deepcopy(msg.tool_calls) if msg.tool_calls else None,
            message_metadata=_copy.deepcopy(msg.message_metadata) if msg.message_metadata else None,
            pinned=msg.pinned,
            parent_id=parent_new_id,
            branch_id=new_branch_id,
            branch_name=branch_name,
            created_at=msg.created_at,
            updated_at=datetime.now(timezone.utc),
        )
        session.add(new_msg)
        new_messages.append(new_msg)
        previous_new_id = new_id
    session.flush()

    fork_timeline = timeline_service.fork_timeline(
        session,
        source_timeline,
        at_commit=resolved_commit,
        new_name=fork_chat.name,
        chat_id=fork_chat.id,
    )
    _genesis = timeline_service.head_commit(session, fork_timeline)
    if _genesis is not None:
        _genesis.summary = f"Forked from {source_timeline.name or chat.name} at seq {resolved_commit.seq}"
        session.add(_genesis)
    for idx, new_msg in enumerate(new_messages):
        is_anchor_copy = anchor_message is not None and new_msg.id == old_to_new.get(anchor_message.id)
        timeline_service.append_commit(
            session,
            fork_timeline,
            kind="chat_turn",
            message_id=new_msg.id,
            snapshot_after=fork_snapshot if is_anchor_copy else None,
            summary=branch_msgs[idx].content[:120] if branch_msgs[idx].content else None,
            # Sealed, like the `_ensure_chat_timeline` backfill above: these
            # are complete copied history, not open turns awaiting a
            # Statekeeper. Leaving the pre-anchor copies open meant they
            # stayed sealed_at=null forever (only the anchor copy sealed).
            sealed=True,
        )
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

    result = fork_chat_at(session, chat, anchor_message=anchor, branch_name=data.branch_name)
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
