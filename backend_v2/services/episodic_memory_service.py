"""Rolling Episodic Memory Compressor for long-running roleplay chats.

Automatically compresses older turns every `EPISODE_TURN_INTERVAL` (12) turns
while keeping the most recent `KEEP_RECENT_TURNS` (10) raw turns verbatim.
Each compressed `TimelineEpisode` is embedded into the active & fallback
`EmbeddingSpace`s so `context_builder.py` can retrieve relevant past episodes
via Hybrid RRF + CPU Cross-Encoder reranking without bloating the prompt.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, select

import config as app_config
from core.entities import Chat, Message, MessageRole, TimelineEpisode, World
from infrastructure.logging import get_logger
from services.rag_spaces_service import embed_entity_into_active_spaces

logger = get_logger("episodic_memory_service")

from core.pipeline_limits import EPISODIC_COMPRESS_KEEP_RECENT, EPISODIC_COMPRESS_MIN_TURNS

EPISODE_TURN_INTERVAL = EPISODIC_COMPRESS_MIN_TURNS
KEEP_RECENT_TURNS = EPISODIC_COMPRESS_KEEP_RECENT


async def compress_chat_episodes_if_needed(
    session: Session,
    chat_id: str,
    *,
    force: bool = False,
    interval: int = EPISODE_TURN_INTERVAL,
    keep_recent: int = KEEP_RECENT_TURNS,
) -> dict[str, Any]:
    """Compress the oldest unsummarized turn slice into a `TimelineEpisode` when threshold is met."""
    chat = session.get(Chat, chat_id)
    if chat is None:
        return {"created": False, "reason": "chat_not_found"}

    # Bounded reads (audit A-4/S-B2): COUNT for the total + the newest
    # episode's turn_end, and only the slice being compressed is ever
    # materialized. The old load-all re-read the whole chat every turn
    # past threshold.
    from sqlalchemy import func as _func

    _base = (
        select(Message)
        .where(
            Message.chat_id == chat_id,
            Message.role.in_([MessageRole.USER, MessageRole.CHAR]),
        )
        .order_by(Message.created_at.asc())
    )
    total_turns = int(session.exec(select(_func.count()).select_from(_base.subquery())).one() or 0)
    _latest_ep = session.exec(
        select(TimelineEpisode)
        .where(TimelineEpisode.chat_id == chat_id)
        .order_by(TimelineEpisode.turn_end.desc())
        .limit(1)
    ).first()
    covered_until = _latest_ep.turn_end if _latest_ep else 0

    # Eligible older turns are everything between `covered_until` and `total_turns - keep_recent`
    eligible_end = max(0, total_turns - (4 if force else keep_recent))
    pending_count = eligible_end - covered_until
    min_needed = 4 if force else interval
    if pending_count < min_needed:
        return {
            "created": False,
            "reason": "below_threshold",
            "total_turns": total_turns,
            "covered_until": covered_until,
            "pending_count": max(0, pending_count),
        }

    slice_end = min(eligible_end, covered_until + interval)
    chunk = list(session.exec(_base.offset(covered_until).limit(slice_end - covered_until)).all())
    transcript_lines = []
    for idx, m in enumerate(chunk, covered_until + 1):
        speaker = "User" if m.role == MessageRole.USER else "Character"
        body = (m.content or "").strip()[:420]
        if body:
            transcript_lines.append(f"[Turn {idx}] {speaker}: {body}")

    if not transcript_lines:
        return {"created": False, "reason": "empty_slice"}

    world = session.get(World, chat.world_id) if chat.world_id else None
    sys_prompt = (
        app_config.get_config().get("system_prompts", {}).get("episodic_compress")
        or app_config.DEFAULT_CONFIG["system_prompts"]["episodic_compress"]
    )
    user_msg = f"World: {world.name if world else chat.name}\nTurns {covered_until + 1} to {slice_end}:\n" + "\n".join(
        transcript_lines
    )

    from services.world_onboarding_service import _run_field_text

    summary = await _run_field_text(session, system_prompt=sys_prompt, user_content=user_msg, floor=280)
    summary = (summary or "").strip()[:900]
    if len(summary) < 20:
        return {"created": False, "reason": "llm_empty_summary"}

    from services.timeline_service import current_head_seq

    now = datetime.now(timezone.utc)
    ep = TimelineEpisode(
        timeline_id=chat.timeline_id,
        chat_id=chat.id,
        world_id=chat.world_id,
        commit_seq=current_head_seq(session, chat.timeline_id),
        turn_start=covered_until + 1,
        turn_end=slice_end,
        summary=summary,
        created_at=now,
    )
    session.add(ep)
    session.commit()
    session.refresh(ep)

    embed_entity_into_active_spaces(
        session,
        entity_type="timeline_episode",
        entity_id=ep.id,
        text=ep.summary,
    )
    return {
        "created": True,
        "episode_id": ep.id,
        "turn_start": ep.turn_start,
        "turn_end": ep.turn_end,
        "summary": ep.summary,
    }
