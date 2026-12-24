from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlmodel import select

from api.routes.world_vault.branches import fork_chat_at
from core.entities import Chat, Message, MessageRole, TimelineCommit, World
from services import timeline_service
from services.chat_utils import history_at_head


def _chat_timeline(session, name="History"):
    world = World(name=name)
    session.add(world)
    session.flush()
    chat = Chat(name=name, world_id=world.id)
    session.add(chat)
    session.flush()
    timeline = timeline_service.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        name=name,
        initial_snapshot={"world_clock": {"day": 1, "tick": 0}},
    )
    session.flush()
    return chat, timeline


def _message(session, chat, role, content, at, *, parent_id=None, metadata=None):
    message = Message(
        chat_id=chat.id,
        role=role,
        content=content,
        parent_id=parent_id,
        message_metadata=metadata,
        created_at=at,
        updated_at=at,
    )
    session.add(message)
    session.flush()
    return message


def _commit(session, timeline, message, tick):
    commit = timeline_service.append_commit(
        session,
        timeline,
        kind="chat_turn",
        message_id=message.id,
        snapshot_after={"world_clock": {"day": 1, "tick": tick}},
        clock_day=1,
        clock_tick=tick,
        sealed=True,
    )
    session.flush()
    return commit


def test_audience_filter_precedes_search_and_pagination(session):
    chat, _timeline = _chat_timeline(session, "Visible pages")
    start = datetime(2026, 4, 1, tzinfo=timezone.utc)
    hidden = _message(
        session,
        chat,
        MessageRole.STORY,
        "ORCHID-17 in the author's book",
        start,
        metadata={"book_only": True, "audience": ["persona"]},
    )
    first = _message(session, chat, MessageRole.CHAR, "ORCHID-17 first visible", start + timedelta(seconds=1))
    second = _message(session, chat, MessageRole.CHAR, "ORCHID-17 second visible", start + timedelta(seconds=2))

    play_first = history_at_head(
        session, chat, branch_id=None, viewer="persona", limit=1, offset=0, tail=False, q="ORCHID-17"
    )
    play_second = history_at_head(
        session, chat, branch_id=None, viewer="persona", limit=1, offset=1, tail=False, q="ORCHID-17"
    )
    hidden_search = history_at_head(
        session, chat, branch_id=None, viewer="persona", limit=5, tail=False, q="author's book"
    )
    director_first = history_at_head(
        session, chat, branch_id=None, viewer="director", limit=1, offset=0, tail=False, q="ORCHID-17"
    )
    tail_newest = history_at_head(
        session, chat, branch_id=None, viewer="persona", limit=1, offset=0, tail=True, q="ORCHID-17"
    )
    tail_chronological = history_at_head(
        session, chat, branch_id=None, viewer="persona", limit=2, offset=0, tail=True, q="ORCHID-17"
    )
    tail_before = history_at_head(
        session, chat, branch_id=None, viewer="persona", limit=1, offset=1, tail=True, q="ORCHID-17"
    )

    assert [row.id for row in play_first] == [first.id]
    assert [row.id for row in play_second] == [second.id]
    assert hidden_search == []
    assert [row.id for row in director_first] == [hidden.id]
    assert [row.id for row in tail_newest] == [second.id]
    assert [row.id for row in tail_before] == [first.id]
    assert [row.id for row in tail_chronological] == [first.id, second.id]


def test_history_defaults_to_the_chat_active_branch(session):
    chat, timeline = _chat_timeline(session, "Active branch")
    branch = "active-branch-id"
    chat.active_branch_id = branch
    session.add(chat)
    start = datetime(2026, 4, 15, tzinfo=timezone.utc)
    _message(session, chat, MessageRole.CHAR, "Original thread text", start)
    active = _message(
        session,
        chat,
        MessageRole.CHAR,
        "Active branch text",
        start + timedelta(seconds=1),
        metadata={"audience": ["persona"]},
    )
    active.branch_id = branch
    session.add(active)
    _commit(session, timeline, active, 1)

    default_view = history_at_head(session, chat, branch_id=None, viewer="persona", limit=10, tail=False)
    explicit_view = history_at_head(session, chat, branch_id=branch, viewer="persona", limit=10, tail=False)

    assert [row.id for row in default_view] == [active.id]
    assert [row.id for row in explicit_view] == [active.id]


def test_live_tip_includes_opening_and_pending_rows_beyond_genesis(session):
    chat, timeline = _chat_timeline(session, "Delayed live rows")
    genesis = timeline_service.head_commit(session, timeline)
    start = genesis.created_at + timedelta(seconds=1)
    opening = _message(
        session,
        chat,
        MessageRole.STORY,
        "Opening written after genesis",
        start,
        metadata={"opening": True, "audience": ["persona"]},
    )
    pending = _message(session, chat, MessageRole.USER, "Pending player turn", start + timedelta(seconds=1))

    live = history_at_head(session, chat, branch_id=None, viewer="persona", limit=10, tail=False)
    at_genesis = history_at_head(session, chat, branch_id=None, viewer="persona", limit=10, tail=False, at=genesis)

    assert [row.id for row in live] == [opening.id, pending.id]
    assert [row.id for row in at_genesis] == [opening.id]


def test_rewind_span_is_checked_across_pages_before_tail_selection(session):
    chat, _timeline = _chat_timeline(session, "Paged rewind")
    start = datetime(2026, 5, 1, tzinfo=timezone.utc)
    rows = [
        _message(session, chat, MessageRole.CHAR, f"discarded future turn {index}", start + timedelta(seconds=index))
        for index in range(260)
    ]
    marker = _message(
        session,
        chat,
        MessageRole.SYSTEM,
        "— rewound —",
        start + timedelta(seconds=261),
        metadata={
            "timeline_rewind": {
                "target_message_id": rows[0].id,
                "target_created_at": rows[0].created_at.isoformat(),
            }
        },
    )

    page = history_at_head(session, chat, branch_id=None, viewer="director", limit=10, tail=False, at=marker)
    discarded_search = history_at_head(
        session,
        chat,
        branch_id=None,
        viewer="director",
        limit=5,
        tail=True,
        q="discarded future turn 100",
        at=marker,
    )

    assert [row.id for row in page] == [rows[0].id, marker.id]
    assert discarded_search == []


def test_restoring_an_old_tip_restores_its_transcript(session):
    chat, timeline = _chat_timeline(session, "Restored tip")
    start = datetime(2026, 6, 1, tzinfo=timezone.utc)
    messages = []
    commits = []
    for index in range(3):
        message = _message(
            session,
            chat,
            MessageRole.CHAR,
            f"future {index}",
            start + timedelta(seconds=index),
        )
        messages.append(message)
        commits.append(_commit(session, timeline, message, index))

    _message(
        session,
        chat,
        MessageRole.SYSTEM,
        "— rewound —",
        start + timedelta(seconds=10),
        metadata={
            "timeline_rewind": {
                "target_message_id": messages[0].id,
                "target_created_at": messages[0].created_at.isoformat(),
                "from_commit_id": commits[-1].id,
                "to_commit_id": commits[0].id,
            }
        },
    )
    timeline.head_commit_id = commits[0].id
    session.add(timeline)
    session.flush()

    current = history_at_head(session, chat, branch_id=None, viewer="director", limit=10, tail=False)
    restored = history_at_head(session, chat, branch_id=None, viewer="director", limit=10, tail=False, at=commits[-1])

    assert [row.content for row in current] == ["future 0"]
    assert [row.content for row in restored] == ["future 0", "future 1", "future 2"]


def test_message_less_anchor_uses_its_timestamp_not_the_later_owner_tip(session):
    chat, timeline = _chat_timeline(session, "Marker anchor")
    start = datetime(2026, 6, 15, tzinfo=timezone.utc)
    first = _message(session, chat, MessageRole.CHAR, "Before the marker", start)
    _commit(session, timeline, first, 1)
    second = _message(session, chat, MessageRole.CHAR, "Also before the marker", start + timedelta(seconds=1))
    _commit(session, timeline, second, 2)
    marker_time = start - timedelta(seconds=1)
    marker = timeline_service.append_commit(
        session,
        timeline,
        kind="world_tick",
        snapshot_after={"world_clock": {"day": 1, "tick": 10}},
        clock_day=1,
        clock_tick=10,
        sealed=True,
    )
    marker.created_at = marker_time
    session.add(marker)
    later = _message(session, chat, MessageRole.CHAR, "After the marker", start + timedelta(seconds=11))
    _commit(session, timeline, later, 11)

    at_marker = history_at_head(session, chat, branch_id=None, viewer="director", limit=10, tail=False, at=marker)

    assert [row.id for row in at_marker] == [first.id, second.id]


def test_genesis_history_includes_its_selected_opening_only(session):
    chat, timeline = _chat_timeline(session, "Opening")
    start = datetime(2026, 7, 1, tzinfo=timezone.utc)
    opening = _message(
        session,
        chat,
        MessageRole.STORY,
        "The selected opening",
        start,
        metadata={"opening": True, "audience": ["persona"]},
    )
    genesis = timeline_service.head_commit(session, timeline)
    genesis.message_id = opening.id
    session.add(genesis)
    later = _message(session, chat, MessageRole.CHAR, "A later life", start + timedelta(seconds=1))
    _commit(session, timeline, later, 1)

    opening_view = history_at_head(session, chat, branch_id=None, viewer="persona", limit=10, tail=False, at=genesis)

    assert [row.id for row in opening_view] == [opening.id]


def test_fork_copy_stops_at_exact_message_and_preserves_order_and_parent_links(session):
    chat, timeline = _chat_timeline(session, "Historical fork")
    start = datetime(2026, 8, 1, tzinfo=timezone.utc)
    user = _message(session, chat, MessageRole.USER, "At the beginning", start)
    _commit(session, timeline, user, 0)
    reply = _message(
        session, chat, MessageRole.CHAR, "The anchored reply", start + timedelta(seconds=1), parent_id=user.id
    )
    reply_commit = _commit(session, timeline, reply, 1)
    reply_commit.kind = "prose_beat"
    reply_commit.world_events = [{"id": "source-reply:0", "kind": "action", "summary": "A visible action"}]
    session.add(reply_commit)
    future = _message(
        session, chat, MessageRole.CHAR, "Must stay in the old future", start + timedelta(microseconds=500)
    )
    _commit(session, timeline, future, 2)

    forked = fork_chat_at(session, chat, anchor_message=reply, branch_name="At reply")
    copied = session.exec(
        select(Message).where(Message.branch_id == forked["branch_id"]).order_by(Message.created_at, Message.id)
    ).all()
    copied_commits = session.exec(
        select(TimelineCommit).where(TimelineCommit.timeline_id == forked["timeline"].id).order_by(TimelineCommit.seq)
    ).all()
    copied_by_source = forked["old_to_new"]

    assert [row.content for row in copied] == ["At the beginning", "The anchored reply"]
    assert list(copied_by_source) == [user.id, reply.id]
    assert [row.created_at for row in copied] == [user.created_at, reply.created_at]
    assert copied[1].parent_id == copied[0].id
    assert all(row.branch_id == forked["branch_id"] for row in copied)
    assert forked["chat"].active_branch_id == forked["branch_id"]
    copied_message_commits = [row for row in copied_commits if row.message_id]
    assert [row.message_id for row in copied_message_commits] == [
        copied_by_source[user.id],
        copied_by_source[reply.id],
    ]
    copied_reply_commit = copied_message_commits[-1]
    assert copied_reply_commit.kind == reply_commit.kind
    assert copied_reply_commit.world_events == reply_commit.world_events
    assert reply_commit.message_id == reply.id
