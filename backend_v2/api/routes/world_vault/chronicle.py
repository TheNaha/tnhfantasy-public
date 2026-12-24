"""Unified Chronicle routes — Prose authoring/continuation, Cutaways, Revisions,
Chapter Dividers, Book View, Novelization, Public Reader, and Legacy Story Upgrade.
"""

from __future__ import annotations

import asyncio
import secrets
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Header
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlmodel import Session, select

import config as app_config
from api.deps import get_chat_repo, get_message_repo, get_session
from core.entities import (
    Character,
    Chat,
    Location,
    Message,
    MessageKind,
    MessageRole,
    Story,
    World,
)
from core.exceptions import NotFoundError, ValidationError, WorldConflict
from services.chat_utils import history_at_head, history_row_limit
from infrastructure.repositories.chat_repo import ChatRepository
from infrastructure.repositories.message_repo import MessageRepository
from services.chronicle_service import (
    build_chronicle_book,
    build_chronicle_recap,
    build_prose_instruction,
    chapter_source_transcript,
    render_book_epub,
    restore_message_revision,
    save_message_revision,
    upgrade_story_to_chronicle,
)
from services.context_builder import build_context
from services.llm_workflow import build_chat_llm_workflow, build_llm_workflow, sampler_overrides
from services.updater_service import snapshot_copy

router = APIRouter()


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class ChronicleProseRequest(BaseModel):
    play_version: int | None = Field(default=None, ge=0)
    elapsed_ticks: int | None = Field(default=None, ge=0, le=10080)
    mode: Literal["author", "continue", "author_and_continue"] = "continue"
    content: str = ""
    directive: str = ""
    prose_pov: Literal["third_person", "second_person"] = "third_person"
    is_cutaway: bool = False
    cutaway_location_id: str | None = None
    cutaway_location_label: str | None = None
    cutaway_character_ids: list[str] = Field(default_factory=list)
    skip_state_update: bool = False
    model: str | None = None


class UpdateProseMessageRequest(BaseModel):
    content: str
    note: str = "edit"


class ProseActionRequest(BaseModel):
    action: Literal["rewrite", "expand", "summarize"]
    directive: str = ""
    model: str | None = None


class RestoreRevisionRequest(BaseModel):
    revision_index: int = Field(..., ge=0)


class CreateChapterDividerRequest(BaseModel):
    chapter_title: str = Field(..., min_length=1, max_length=200)
    chapter_subtitle: str = ""


class UpdateChapterDividerRequest(BaseModel):
    chapter_title: str | None = None
    chapter_subtitle: str | None = None
    novelized_prose: str | None = None
    novelized_source_hash: str | None = None


class NovelizeChapterRequest(BaseModel):
    model: str | None = None
    directive: str = ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve_cutaway_labels(
    session: Session,
    *,
    location_id: str | None,
    location_label: str | None,
    character_ids: list[str],
) -> tuple[str | None, list[str]]:
    loc_label = (location_label or "").strip() or None
    if not loc_label and location_id:
        loc_row = session.get(Location, location_id)
        if loc_row:
            loc_label = loc_row.name
    char_names: list[str] = []
    for cid in character_ids:
        if not cid:
            continue
        c = session.get(Character, cid)
        if c and c.name:
            char_names.append(c.name)
    return loc_label, char_names


# ---------------------------------------------------------------------------
# 1. Unified Prose Authoring & AI Continuation (On-Scene + Off-Screen Cutaway)
# ---------------------------------------------------------------------------


@router.post("/chats/{chat_id}/prose")
async def create_chronicle_prose(
    chat_id: str,
    req: ChronicleProseRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    from infrastructure.request_dedup import deduplicated, make_key

    async def execute():
        from services import timeline_service as ts
        from services.world_simulation import resolve_turn

        chat = await asyncio.to_thread(chat_repo.get, chat_id)
        if not chat:
            raise NotFoundError("Chat", chat_id)
        authored = req.mode != "continue"
        if authored and not req.content.strip():
            raise ValidationError("Write a passage first.", field="content")
        if req.skip_state_update and req.mode != "author":
            raise ValidationError("Book-only prose cannot request a live continuation.", field="mode")
        timeline = ts.timeline_for_chat(session, chat)
        if timeline is None:
            if not req.skip_state_update:
                raise ValidationError("Open this legacy Chat in a Chronicle before advancing it.", field="timeline_id")
            timeline = ts.create_timeline(
                session,
                world_id=chat.world_id,
                chat_id=chat.id,
                name=chat.name,
                kind="chat",
                initial_snapshot=snapshot_copy(chat.state_snapshot),
                start_location_id=chat.location_id,
                start_location_label=chat.story_location,
            )
        label, names = _resolve_cutaway_labels(
            session,
            location_id=req.cutaway_location_id,
            location_label=req.cutaway_location_label,
            character_ids=req.cutaway_character_ids,
        )
        prose = {
            "entry_mode": "prose",
            "prose_pov": req.prose_pov,
            "is_cutaway": req.is_cutaway,
            "visibility": "offscreen_cutaway" if req.is_cutaway else "on_scene",
            "skip_state_update": req.skip_state_update,
        }
        if req.is_cutaway:
            prose.update(
                cutaway_location_id=req.cutaway_location_id,
                cutaway_location_label=label,
                cutaway_character_ids=req.cutaway_character_ids,
                cutaway_character_names=names,
            )
        result = await resolve_turn(
            session, timeline, request={**req.model_dump(), "kind": "prose", "prose_meta": prose}, viewer="director"
        )
        result.update(
            mode=req.mode,
            entry_mode="prose",
            is_cutaway=req.is_cutaway,
            authored_message_id=result["message_id"],
            updater_job_id=None,
        )
        if req.mode == "author":
            return result
        chat = await asyncio.to_thread(session.get, Chat, result["chat_id"])
        elapsed = (
            req.elapsed_ticks
            if req.elapsed_ticks is not None
            else (0 if req.is_cutaway else ts.STORY_BEAT_BASELINE_TICKS)
        )
        prose.update(audience=result["audience"], elapsed_ticks=0 if authored else elapsed)
        try:
            result["job_id"] = await _continue_passage(session, chat, req, prose, result)
        except Exception:
            if not authored:
                raise
            # The author commit is durable: never invite a second submission of the same text.
            session.rollback()
            result["continuation_error"] = "Passage saved. Retry just the continuation."
        return result

    if idempotency_key and idempotency_key.strip():
        return await deduplicated(make_key("prose", chat_id, req.model_dump_json(), idempotency_key.strip()), execute)
    return await execute()


async def _continue_passage(session, chat, req, prose, result):
    from api.routes.world_vault.chats import _model_for_kind, _resolve_context_tokens, submit_llm_job
    from services.play_guard import require_origin
    from services.world_knowledge import visible_messages

    origin = {
        "timeline_id": result["timeline_id"],
        "head_commit_id": result["commit_id"],
        "branch_id": chat.active_branch_id,
        "play_version": result["play_version"],
    }
    require_origin(session, origin)
    world = session.get(World, chat.world_id)
    limit = _resolve_context_tokens(chat, session=session, kind="chat_reply")
    audience = prose["audience"]
    viewer = audience[0] if audience else "character:unidentified"
    history = history_at_head(
        session, chat, viewer=viewer, branch_id=chat.active_branch_id, limit=history_row_limit(limit)
    )
    if req.is_cutaway:
        for participant in audience[1:]:
            history = visible_messages(history, viewer=participant)
    instruction = build_prose_instruction(
        chat=chat,
        world=world,
        prose_pov=req.prose_pov,
        is_cutaway=req.is_cutaway,
        cutaway_location_label=prose.get("cutaway_location_label"),
        cutaway_character_names=prose.get("cutaway_character_names"),
        directive=req.directive,
        base_story_prompt=str((app_config.get_system_prompt_blocks() or {}).get("story_continue_default") or ""),
    )
    trace = {}
    _, context, _ = await asyncio.to_thread(
        build_context,
        session,
        "chat",
        chat,
        history,
        trace_out=trace,
        include_roleplay_default=False,
        user_directive=instruction,
        viewer="persona",
        active_character_id=None,
        **(
            {"cutaway_character_ids": req.cutaway_character_ids, "cutaway_location_id": req.cutaway_location_id}
            if req.is_cutaway
            else {}
        ),
    )
    workflow, metadata = build_chat_llm_workflow(
        messages=context,
        chat_id=chat.id,
        character_id=None if req.is_cutaway else chat.character_id,
        model=_model_for_kind("chat_reply", req.model, session, chat=chat),
        samplers=sampler_overrides(chat),
        session=session,
        pin_provider_id=chat.llm_provider_id,
        pin_fallbacks=chat.llm_fallback_targets,
        extra_metadata={
            "branch_id": chat.active_branch_id,
            **prose,
            "skip_director_triage": True,
            "play_origin": origin,
        },
    )
    if trace:
        metadata["context_trace"] = trace
    require_origin(session, origin)
    job = await submit_llm_job(session, workflow, metadata)
    await asyncio.to_thread(session.commit)
    return job.id


def _prose_is_editable(msg) -> bool:
    meta = msg.message_metadata or {}
    return bool(meta.get("book_only") or meta.get("skip_state_update"))


def _check_prose_revision(msg, content):
    import re

    if _prose_is_editable(msg):
        return
    if re.findall(r"\w+", content.casefold()) != re.findall(r"\w+", msg.content.casefold()):
        reason = "Start an alternative path before this passage to change what happened."
        raise WorldConflict(reason, field="draft", details={"conflicts": [{"field": "content", "reason": reason}]})


# ---------------------------------------------------------------------------
# 2. Inline Prose Focus Edit, Revisions & AI Actions (Rewrite / Expand / Summarize)
# ---------------------------------------------------------------------------


@router.put("/chats/{chat_id}/messages/{message_id}/prose")
def update_prose_message(
    chat_id: str,
    message_id: str,
    req: UpdateProseMessageRequest,
    session: Session = Depends(get_session),
):
    """Save edits to a prose message while preserving prior text in `revisions`."""
    msg = session.get(Message, message_id)
    if not msg or msg.chat_id != chat_id:
        raise NotFoundError("Message", message_id)
    _check_prose_revision(msg, req.content)
    save_message_revision(msg, req.content, note=req.note or "edit")
    session.add(msg)
    session.commit()
    session.refresh(msg)
    return msg.model_dump()


@router.post("/chats/{chat_id}/messages/{message_id}/restore-revision")
def restore_prose_revision(
    chat_id: str,
    message_id: str,
    req: RestoreRevisionRequest,
    session: Session = Depends(get_session),
):
    """Restore a prior revision from a prose message's revision history."""
    msg = session.get(Message, message_id)
    if not msg or msg.chat_id != chat_id:
        raise NotFoundError("Message", message_id)
    try:
        restore_message_revision(msg, req.revision_index)
    except IndexError as exc:
        raise ValidationError("Invalid revision index") from exc
    session.add(msg)
    session.commit()
    session.refresh(msg)
    return msg.model_dump()


@router.post("/chats/{chat_id}/messages/{message_id}/prose-action")
async def run_prose_ai_action(
    chat_id: str,
    message_id: str,
    req: ProseActionRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Enqueue an async LLM rewrite / expand / summarize job for a Chronicle prose passage."""
    from api.routes.world_vault.chats import _model_for_kind, submit_llm_job

    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    msg = session.get(Message, message_id)
    if not msg or msg.chat_id != chat_id:
        raise NotFoundError("Message", message_id)
    if not _prose_is_editable(msg):
        # The result would be rejected by the prose PUT; refuse before paying
        # for the LLM job.
        reason = "Start an alternative path before this passage to change what happened."
        raise WorldConflict(reason, field="draft", details={"conflicts": [{"field": "content", "reason": reason}]})

    prompt_blocks = app_config.get_system_prompt_blocks() or {}
    action_key = f"story_action_{req.action}"
    default_prompts = {
        "rewrite": "Rewrite this literary passage according to the directive while preserving voice, POV, and plot facts. Output ONLY the rewritten passage.",
        "expand": "Expand this literary passage in place with deeper sensory ground and interiority without inventing new plot twists. Output ONLY the expanded passage.",
        "summarize": "Compress this literary passage into a faithful synopsis of at most 150 words. Output ONLY the summary.",
    }
    sys_prompt = str(prompt_blocks.get(action_key) or default_prompts[req.action]).strip()
    user_body = (
        f"Directive: {req.directive.strip()}\n\nPassage:\n{msg.content or ''}"
        if req.directive.strip()
        else f"Passage:\n{msg.content or ''}"
    )

    workflow, metadata = build_llm_workflow(
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_body},
        ],
        type_="story_action",
        chat_id=chat_id,
        character_id=chat.character_id,
        workspace="chat",
        source=f"chronicle_{req.action}",
        model=_model_for_kind("chat_reply", req.model, session, chat=chat),
        samplers=sampler_overrides(chat),
        session=session,
        extra_metadata={"message_id": message_id, "prose_action": req.action},
    )
    job = await submit_llm_job(session, workflow, metadata)
    await asyncio.to_thread(session.commit)
    return {
        "job_id": job.id,
        "chat_id": chat_id,
        "message_id": message_id,
        "action": req.action,
    }


# ---------------------------------------------------------------------------
# 3. Optional Chapter Dividers & Per-Chapter Novelization
# ---------------------------------------------------------------------------


@router.post("/chats/{chat_id}/chapters")
def create_chapter_divider(
    chat_id: str,
    req: CreateChapterDividerRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Drop an optional Chapter Divider onto the Chronicle timeline."""
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    existing_dividers = list(
        session.exec(
            select(Message).where(
                Message.chat_id == chat_id,
                Message.kind == MessageKind.CHAPTER_DIVIDER,
            )
        ).all()
    )
    chapter_num = len(existing_dividers) + 1
    title = req.chapter_title.strip()
    divider = Message(
        chat_id=chat_id,
        branch_id=chat.active_branch_id,
        role=MessageRole.SYSTEM,
        kind=MessageKind.CHAPTER_DIVIDER,
        content=title,
        message_metadata={
            "chapter_title": title,
            "chapter_subtitle": (req.chapter_subtitle or "").strip(),
            "chapter_number": chapter_num,
        },
    )
    session.add(divider)
    session.commit()
    session.refresh(divider)
    return divider.model_dump()


@router.patch("/chats/{chat_id}/chapters/{divider_id}")
def update_chapter_divider(
    chat_id: str,
    divider_id: str,
    req: UpdateChapterDividerRequest,
    session: Session = Depends(get_session),
):
    """Rename a Chapter Divider or persist a compiled `novelized_prose` edition onto it."""
    divider = session.get(Message, divider_id)
    if not divider or divider.chat_id != chat_id or divider.kind != MessageKind.CHAPTER_DIVIDER:
        raise NotFoundError("ChapterDivider", divider_id)

    meta = dict(divider.message_metadata or {})
    if req.chapter_title is not None and req.chapter_title.strip():
        divider.content = req.chapter_title.strip()
        meta["chapter_title"] = req.chapter_title.strip()
    if req.chapter_subtitle is not None:
        meta["chapter_subtitle"] = req.chapter_subtitle.strip()
    if req.novelized_prose is not None:
        meta["novelized_prose"] = req.novelized_prose.strip() or None
        meta["novelized_at"] = datetime.now(timezone.utc).isoformat() if meta["novelized_prose"] else None
    if req.novelized_source_hash is not None:
        meta["novelized_source_hash"] = req.novelized_source_hash
    divider.message_metadata = meta
    divider.updated_at = datetime.now(timezone.utc)
    session.add(divider)
    session.commit()
    session.refresh(divider)
    return divider.model_dump()


@router.delete("/chats/{chat_id}/chapters/{divider_id}")
def delete_chapter_divider(
    chat_id: str,
    divider_id: str,
    session: Session = Depends(get_session),
):
    """Remove a Chapter Divider marker without deleting any prose or dialogue entries."""
    divider = session.get(Message, divider_id)
    if not divider or divider.chat_id != chat_id or divider.kind != MessageKind.CHAPTER_DIVIDER:
        raise NotFoundError("ChapterDivider", divider_id)
    session.delete(divider)
    session.commit()
    return {"deleted": True, "divider_id": divider_id}


@router.post("/chats/{chat_id}/chapters/{divider_id}/novelize")
async def novelize_chronicle_chapter(
    chat_id: str,
    divider_id: str,
    req: NovelizeChapterRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    message_repo: MessageRepository = Depends(get_message_repo),
):
    """Compile a Chapter's Dialogue + Prose into literary novel prose without mutating the timeline."""
    from api.routes.world_vault.chats import _model_for_kind, submit_llm_job

    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    divider = session.get(Message, divider_id)
    if not divider or divider.chat_id != chat_id or divider.kind != MessageKind.CHAPTER_DIVIDER:
        raise NotFoundError("ChapterDivider", divider_id)

    messages = history_at_head(
        session, chat, viewer="director", branch_id=chat.active_branch_id, limit=2000, tail=False
    )
    book = build_chronicle_book(session, chat, messages)
    target_ch = next((c for c in book["chapters"] if c["divider_id"] == divider_id), None)
    if not target_ch or not target_ch["entries"]:
        raise ValidationError("Chapter has no entries to novelize")

    transcript, source_hash = chapter_source_transcript(target_ch)
    prompt_blocks = app_config.get_system_prompt_blocks() or {}
    sys_prompt = str(prompt_blocks.get("story_compile") or "").strip() or (
        "Novelize this stretch of mixed roleplay dialogue and prose into one cohesive literary chapter. "
        "Keep every beat, consequence, and line that matters intact; convert asterisked actions into seamless prose. "
        "Output ONLY the literary chapter prose."
    )
    user_body = f"Chapter Title: {target_ch['title']}\n"
    if req.directive.strip():
        user_body += f"Author Directive: {req.directive.strip()}\n"
    user_body += f"\nTranscript:\n{transcript}"

    workflow, metadata = build_llm_workflow(
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_body},
        ],
        type_="story_compile",
        chat_id=chat_id,
        character_id=chat.character_id,
        workspace="chat",
        source="chronicle_novelize",
        model=_model_for_kind("chat_reply", req.model, session, chat=chat),
        samplers=sampler_overrides(chat),
        session=session,
        extra_metadata={"divider_id": divider_id, "source_hash": source_hash},
    )
    job = await submit_llm_job(session, workflow, metadata)
    await asyncio.to_thread(session.commit)
    return {
        "job_id": job.id,
        "chat_id": chat_id,
        "divider_id": divider_id,
        "source_hash": source_hash,
    }


# ---------------------------------------------------------------------------
# 4. Instant Book View & Public Read-Only Chronicle Publishing
# ---------------------------------------------------------------------------


@router.get("/chats/{chat_id}/book")
def get_chronicle_book(
    chat_id: str,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    message_repo: MessageRepository = Depends(get_message_repo),
):
    """Return the Chronicle structured as an instant zero-LLM Book View + Markdown export."""
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    messages = history_at_head(
        session, chat, viewer="director", branch_id=chat.active_branch_id, limit=2000, tail=False
    )
    return build_chronicle_book(session, chat, messages)


@router.get("/chats/{chat_id}/recap")
def get_chronicle_recap(
    chat_id: str,
    view: Literal["play", "director"] = "play",
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    message_repo: MessageRepository = Depends(get_message_repo),
):
    """Filter before counting beats, rendering summaries or naming chapters."""
    from services.owner_moments import resolved_owner
    from services.world_architect.additions import scene_catalog
    from services.world_knowledge import visible_snapshot

    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    chat = resolved_owner(session, chat)
    viewer = "director" if view == "director" else "persona"
    messages = history_at_head(session, chat, viewer=viewer, branch_id=chat.active_branch_id, limit=2000)
    if view == "play":
        catalog = scene_catalog(session, chat.world_id, chat.state_snapshot or {})
        snap = visible_snapshot(chat.state_snapshot, viewer=viewer, catalog=catalog)
        if not snap.get("scene_summary"):
            snap["scene_summary"] = next(
                (m.content for m in reversed(messages) if m.role in (MessageRole.USER, MessageRole.CHAR)), None
            )
        chat = chat.model_copy(update={"state_snapshot": snap})
        messages = [
            m for m in messages if m.kind != MessageKind.CHAPTER_DIVIDER or (m.message_metadata or {}).get("audience")
        ]
    return build_chronicle_recap(session, chat, messages)


@router.get("/chats/{chat_id}/book/epub")
def download_chronicle_epub(
    chat_id: str,
    prefer_novelized: bool = True,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    message_repo: MessageRepository = Depends(get_message_repo),
):
    """Export the Chronicle as a spec-compliant EPUB 3 ebook."""
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    messages = history_at_head(
        session, chat, viewer="director", branch_id=chat.active_branch_id, limit=2000, tail=False
    )
    book = build_chronicle_book(session, chat, messages)
    epub_bytes = render_book_epub(book, prefer_novelized=prefer_novelized)
    slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in (chat.name or "chronicle")).strip("_") or "chronicle"
    return Response(
        content=epub_bytes,
        media_type="application/epub+zip",
        headers={"Content-Disposition": f'attachment; filename="{slug}.epub"'},
    )


@router.post("/chats/{chat_id}/publish")
def publish_chronicle(
    chat_id: str,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Generate (or return existing) public read-only share token for Book View."""
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    if not chat.share_token:
        chat.share_token = secrets.token_urlsafe(16)
        chat.updated_at = datetime.now(timezone.utc)
        session.add(chat)
        session.commit()
        session.refresh(chat)
    return {
        "chat_id": chat.id,
        "share_token": chat.share_token,
        "reader_path": f"/read/chronicle/{chat.share_token}",
    }


@router.delete("/chats/{chat_id}/publish")
def unpublish_chronicle(
    chat_id: str,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Revoke the public read-only share token for a Chronicle."""
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    chat.share_token = None
    chat.updated_at = datetime.now(timezone.utc)
    session.add(chat)
    session.commit()
    return {"chat_id": chat.id, "unpublished": True}


def _chronicle_reader_messages(session: Session, chat: Chat) -> list[Message]:
    """Reader-facing transcript for a published Chronicle.

    Persona-visible rows plus authored prose passages (which are excluded from
    play, hence absent from the audience model). Private, cutaway and rejected
    material never reaches a public share link.
    """
    from services.world_knowledge import allows, message_audience

    rows = history_at_head(session, chat, viewer="director", branch_id=chat.active_branch_id, limit=2000, tail=False)
    kept = []
    for message in rows:
        meta = message.message_metadata or {}
        if meta.get("needs_review") or meta.get("rejected"):
            continue
        if meta.get("world_disposition") in ("superseded", "needs_review"):
            continue
        if meta.get("book_only") or meta.get("skip_state_update"):
            kept.append(message)
        elif allows(message_audience(message), "persona"):
            kept.append(message)
    return kept


@router.get("/public/chronicles/{token}")
def get_public_chronicle(
    token: str,
    session: Session = Depends(get_session),
    message_repo: MessageRepository = Depends(get_message_repo),
):
    """Unauthenticated read-only Book View payload for a published Chronicle."""
    chat = session.exec(select(Chat).where(Chat.share_token == token).order_by(Chat.created_at.asc()).limit(1)).first()
    if not chat:
        raise NotFoundError("PublishedChronicle", token)
    messages = _chronicle_reader_messages(session, chat)
    book = build_chronicle_book(session, chat, messages)
    book.pop("chat_id", None)
    return book


@router.get("/public/chronicles/{token}/epub")
def download_public_chronicle_epub(
    token: str,
    prefer_novelized: bool = True,
    session: Session = Depends(get_session),
    message_repo: MessageRepository = Depends(get_message_repo),
):
    """Unauthenticated EPUB 3 download for a published Chronicle."""
    chat = session.exec(select(Chat).where(Chat.share_token == token).order_by(Chat.created_at.asc()).limit(1)).first()
    if not chat:
        raise NotFoundError("PublishedChronicle", token)
    messages = _chronicle_reader_messages(session, chat)
    book = build_chronicle_book(session, chat, messages)
    epub_bytes = render_book_epub(book, prefer_novelized=prefer_novelized)
    slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in (chat.name or "chronicle")).strip("_") or "chronicle"
    return Response(
        content=epub_bytes,
        media_type="application/epub+zip",
        headers={"Content-Disposition": f'attachment; filename="{slug}.epub"'},
    )


# ---------------------------------------------------------------------------
# 5. Non-Destructive 1-Click Legacy Story -> Unified Chronicle Upgrade
# ---------------------------------------------------------------------------


@router.post("/stories/{story_id}/upgrade-to-chronicle")
def upgrade_legacy_story(
    story_id: str,
    session: Session = Depends(get_session),
):
    """Import a legacy standalone Story into a new Unified Chronicle without deleting the original."""
    story = session.get(Story, story_id)
    if not story:
        raise NotFoundError("Story", story_id)
    return upgrade_story_to_chronicle(session, story)
