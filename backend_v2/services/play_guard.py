"""Guard prepared work against the exact position it was prepared for, including rewind-and-return."""

from __future__ import annotations

from sqlmodel import Session, select

from core.entities import Chat, Story, Timeline
from core.exceptions import WorldConflict
from services import timeline_service as ts


def play_origin(timeline: Timeline | None, branch_id: str | None = None) -> dict | None:
    if timeline is None:
        return None
    return {
        "timeline_id": timeline.id,
        "head_commit_id": timeline.head_commit_id,
        "play_version": timeline.play_version,
        "branch_id": branch_id,
    }


def capture_origin(session: Session, owner: Chat | Story, branch_id: str | None = None) -> dict | None:
    if not getattr(owner, "timeline_id", None):
        return None
    return play_origin(session.get(Timeline, owner.timeline_id), branch_id or getattr(owner, "active_branch_id", None))


def matches_origin(session: Session, origin: dict | None) -> bool:
    """An absent token identifies a pre-versioning output; never trust a partial token."""
    if origin is None:
        return True
    if not origin.get("timeline_id") or "play_version" not in origin or "head_commit_id" not in origin:
        return False
    query = select(Timeline.id).where(
        Timeline.id == origin["timeline_id"],
        Timeline.play_version == origin["play_version"],
        Timeline.head_commit_id == origin["head_commit_id"],
    )
    if origin.get("branch_id"):
        query = query.join(Chat, Chat.id == Timeline.chat_id).where(Chat.active_branch_id == origin["branch_id"])
    return session.exec(query).first() is not None


def require_origin(session: Session, origin: dict | None) -> None:
    if not matches_origin(session, origin):
        raise WorldConflict(
            "This life changed while the turn was being prepared. Reload the scene.", field="play_version"
        )


def origin_is_current(session, origin) -> bool:
    """True when the token is absent (pre-versioning) or still owns the timeline."""
    if origin is None:
        return True
    if session is None or not isinstance(origin, dict):
        return False
    return matches_origin(session, origin)


def claim_output(session: Session, timeline: Timeline, origin: dict | None) -> None:
    """Guard the transaction that is about to flush a paid output, never the request that awaits it."""
    if origin is None:
        tip = ts.tip_commit(session, timeline)
        if tip and tip.id != timeline.head_commit_id:
            raise WorldConflict("This result belongs to an earlier path.", field="play_version")
        origin = play_origin(timeline)
    elif origin.get("timeline_id") != timeline.id:
        raise WorldConflict("This result belongs to another life.", field="play_version")
    require_origin(session, origin)
    ts.claim_moment(session, timeline, play_version=origin["play_version"], head_commit_id=origin["head_commit_id"])


def claim_player(
    session: Session, timeline: Timeline, moment: dict, *, play_version: int | None, allow_fork: bool = True
) -> Timeline:
    """Caller has validated the command and its effects; no further decisions across a transaction."""
    if moment["rewound"] and not (allow_fork and timeline.chat_id):
        raise WorldConflict("Continue on a new path first.", field="action")
    ts.claim_moment(
        session,
        timeline,
        head_commit_id=moment["head_commit_id"],
        play_version=moment["play_version"] if play_version is None else play_version,
    )
    if moment["rewound"]:
        from api.routes.world_vault.branches import ensure_playable_chat

        chat = ensure_playable_chat(session, session.get(Chat, timeline.chat_id))
        timeline = ts.timeline_for_chat(session, chat)
        ts.claim_moment(session, timeline, play_version=timeline.play_version, head_commit_id=timeline.head_commit_id)
    return timeline
