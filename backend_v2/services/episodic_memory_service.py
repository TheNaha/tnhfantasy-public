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
from core.entities import Chat, Message, MessageRole, Timeline, TimelineCommit, TimelineEpisode, World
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
    branch_id: str | None = None,
    viewer: str | None = None,
    catalog: dict | None = None,
) -> dict[str, Any]:
    """Compress a branch/head-bounded slice, retaining only its shared audience."""
    chat = session.get(Chat, chat_id)
    if chat is None:
        return {"created": False, "reason": "chat_not_found"}
    if catalog is not None and (not isinstance(catalog, dict) or "characters" not in catalog):
        return {"created": False, "reason": "invalid_catalog"}
    if viewer is not None and not isinstance(viewer, str):
        return {"created": False, "reason": "invalid_viewer"}
    branch_id = branch_id if branch_id is not None else chat.active_branch_id
    if chat.timeline_id is None and branch_id is not None:
        return {"created": False, "reason": "branch_unanchored"}
    from services.play_guard import capture_origin, matches_origin

    origin = capture_origin(session, chat, branch_id)
    if origin is not None and not matches_origin(session, origin):
        return {"created": False, "reason": "stale_origin"}

    from services.chat_utils import history_at_head
    from services.world_knowledge import allows, message_audience

    # Unlike a live chat view, an episode must not absorb pending input
    # following the last durable turn. Pin both passes to the same anchor.
    anchor = session.get(TimelineCommit, origin["head_commit_id"]) if origin and origin["head_commit_id"] else None
    page_size = 256

    def history_page(offset: int) -> list[Message]:
        return history_at_head(
            session,
            chat,
            branch_id=branch_id,
            viewer="director",
            limit=page_size,
            offset=offset,
            tail=False,
            at=anchor,
        )

    # The page reader is the authority for active-thread reachability and the
    # current timeline head. Counts and turn positions use only user/character
    # dialogue, matching the persisted turn_start/turn_end contract.
    total_turns = 0
    offset = 0
    history_head_message_id = None
    while True:
        page = history_page(offset)
        if not page:
            break
        total_turns += sum(m.role in (MessageRole.USER, MessageRole.CHAR) for m in page)
        history_head_message_id = page[-1].id
        offset += len(page)
        if len(page) < page_size:
            break

    if chat.timeline_id:
        from sqlalchemy import and_, func as _func, or_

        from services.timeline_service import timeline_ancestry_ceilings, timeline_visibility_clause

        ceilings = timeline_ancestry_ceilings(session, chat.timeline_id)
        visible_episode_scope = or_(
            TimelineEpisode.timeline_id.in_(list(ceilings)),
            and_(TimelineEpisode.timeline_id.is_(None), TimelineEpisode.chat_id == chat.id),
        )
        latest_turn = session.exec(
            select(_func.max(TimelineEpisode.turn_end)).where(
                timeline_visibility_clause(TimelineEpisode, ceilings),
                visible_episode_scope,
            )
        ).one()
    else:
        from sqlalchemy import func as _func

        latest_turn = session.exec(
            select(_func.max(TimelineEpisode.turn_end)).where(TimelineEpisode.chat_id == chat.id)
        ).one()
    covered_until = int(latest_turn or 0)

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

    if catalog is None and chat.timeline_id:
        from services.timeline_service import resolve_moment
        from services.world_architect.additions import catalog_at, revision_of

        timeline = session.get(Timeline, chat.timeline_id)
        if timeline is None:
            return {"created": False, "reason": "timeline_not_found"}
        snapshot = resolve_moment(session, timeline).get("snapshot")
        if not isinstance(snapshot, dict):
            return {"created": False, "reason": "scene_unavailable"}
        catalog = catalog_at(session, chat.world_id, revision_of(snapshot), kinds=("character",))
    slice_end = min(eligible_end, covered_until + interval)
    chunk: list[tuple[int, Message]] = []
    offset = 0
    turn = 0
    while turn < slice_end:
        page = history_page(offset)
        if not page:
            break
        offset += len(page)
        for message in page:
            if message.role not in (MessageRole.USER, MessageRole.CHAR):
                continue
            turn += 1
            if covered_until < turn <= slice_end:
                chunk.append((turn, message))
        if len(page) < page_size:
            break

    character_rows = (catalog or {}).get("characters")
    character_ids = (
        set(character_rows) if isinstance(character_rows, dict) else set() if character_rows is not None else None
    )
    if character_ids is not None and viewer and viewer.startswith("character:"):
        if viewer.removeprefix("character:") not in character_ids:
            return {"created": False, "reason": "viewer_not_in_catalog"}

    transcript_lines: list[str] = []
    source_audiences: list[list[str]] = []
    for idx, message in chunk:
        body = (message.content or "").strip()[:420]
        meta = message.message_metadata if isinstance(message.message_metadata, dict) else {}
        if (
            not body
            or meta.get("book_only")
            or meta.get("skip_state_update")
            or meta.get("needs_review")
            or meta.get("rejected")
            or meta.get("world_disposition") in ("book_only", "superseded", "needs_review")
        ):
            continue
        try:
            audience = message_audience(message)
        except (AttributeError, TypeError):
            continue
        if "public" in audience:
            audience = ["public"]
        if viewer and viewer != "director" and not allows(audience, viewer):
            continue
        if (
            catalog is not None
            and character_ids is not None
            and (
                message.character_id is not None
                and message.character_id not in character_ids
                or any(
                    key.startswith("character:") and key.removeprefix("character:") not in character_ids
                    for key in audience
                )
            )
        ):
            continue
        speaker = "User" if message.role == MessageRole.USER else "Character"
        if message.role == MessageRole.CHAR and message.character_id:
            actor = (catalog or {}).get("characters", {}).get(message.character_id)
            label = getattr(actor, "name", None)
            speaker = f"Character {label or message.character_id}"
        transcript_lines.append(f"[Turn {idx}] {speaker}: {body}")
        source_audiences.append(audience)

    if not transcript_lines:
        return {"created": False, "reason": "empty_slice"}
    audience = list(source_audiences[0])
    if "public" in audience:
        audience = ["public"]
    for source_audience in source_audiences[1:]:
        if "public" in source_audience:
            continue
        if "public" in audience:
            audience = list(source_audience)
        else:
            audience = [key for key in audience if key in source_audience]

    if origin is not None and not matches_origin(session, origin):
        return {"created": False, "reason": "stale_origin"}

    world = session.get(World, chat.world_id) if chat.world_id else None
    sys_prompt = (
        app_config.get_config().get("system_prompts", {}).get("episodic_compress")
        or app_config.DEFAULT_CONFIG["system_prompts"]["episodic_compress"]
    )
    sys_prompt = (
        f"{sys_prompt.strip()}\n\n"
        "Only summarize the supplied evidence. Do not add causes, private facts, or knowledge that no listed speaker has. "
        "Preserve speaker identity and keep the summary factual."
    )
    user_msg = f"World: {world.name if world else chat.name}\nTurns {covered_until + 1} to {slice_end}:\n" + "\n".join(
        transcript_lines
    )

    from services.world_onboarding_service import _run_field_text

    summary = await _run_field_text(session, system_prompt=sys_prompt, user_content=user_msg, floor=280)
    summary = (summary or "").strip()[:900]
    if len(summary) < 20:
        return {"created": False, "reason": "llm_empty_summary"}

    if origin is not None and not matches_origin(session, origin):
        return {"created": False, "reason": "stale_origin"}
    if origin is None:
        latest = history_at_head(
            session,
            chat,
            branch_id=branch_id,
            viewer="director",
            limit=1,
            tail=True,
        )
        if (latest[-1].id if latest else None) != history_head_message_id:
            return {"created": False, "reason": "stale_origin"}
    live_branch = session.exec(select(Chat.active_branch_id).where(Chat.id == chat.id)).first()
    if live_branch != branch_id:
        return {"created": False, "reason": "stale_origin"}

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
        audience=audience,
        created_at=now,
    )
    savepoint = session.begin_nested()
    try:
        session.add(ep)
        session.flush()
        if origin is not None and not matches_origin(session, origin):
            savepoint.rollback()
            return {"created": False, "reason": "stale_origin"}
        live_branch = session.exec(select(Chat.active_branch_id).where(Chat.id == chat.id)).first()
        if live_branch != branch_id:
            savepoint.rollback()
            return {"created": False, "reason": "stale_origin"}
        if origin is None:
            latest = history_at_head(
                session,
                chat,
                branch_id=branch_id,
                viewer="director",
                limit=1,
                tail=True,
            )
            if (latest[-1].id if latest else None) != history_head_message_id:
                savepoint.rollback()
                return {"created": False, "reason": "stale_origin"}
        savepoint.commit()
    except Exception:
        if savepoint.is_active:
            savepoint.rollback()
        raise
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
        "audience": ep.audience,
    }
