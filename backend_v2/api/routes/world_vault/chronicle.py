"""Unified Chronicle routes — Prose authoring/continuation, Cutaways, Revisions,
Chapter Dividers, Book View, Novelization, Public Reader, and Legacy Story Upgrade.
"""

from __future__ import annotations

import asyncio
import secrets
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends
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
from core.exceptions import NotFoundError, ValidationError
from services.chat_utils import history_row_limit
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
    message_repo: MessageRepository = Depends(get_message_repo),
):
    """Author a literary prose passage and/or enqueue an AI prose continuation on the same timeline."""
    from api.routes.world_vault.chats import _model_for_kind, _resolve_context_tokens, submit_llm_job
    from services import timeline_service as _ts
    from services.chat_utils import filter_messages_for_timeline_head

    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    authored_text = (req.content or "").strip()
    if req.mode == "author" and not authored_text:
        raise ValidationError("Prose content is required when mode='author'")

    cutaway_loc_label, cutaway_char_names = _resolve_cutaway_labels(
        session,
        location_id=req.cutaway_location_id,
        location_label=req.cutaway_location_label,
        character_ids=req.cutaway_character_ids,
    )

    prose_meta_base: dict[str, Any] = {
        "entry_mode": "prose",
        "prose_pov": req.prose_pov,
        "is_cutaway": bool(req.is_cutaway),
        "visibility": "offscreen_cutaway" if req.is_cutaway else "on_scene",
        "skip_state_update": bool(req.skip_state_update),
    }
    if req.cutaway_location_id:
        prose_meta_base["cutaway_location_id"] = req.cutaway_location_id
    if cutaway_loc_label:
        prose_meta_base["cutaway_location_label"] = cutaway_loc_label
    if req.cutaway_character_ids:
        prose_meta_base["cutaway_character_ids"] = list(req.cutaway_character_ids)
    if cutaway_char_names:
        prose_meta_base["cutaway_character_names"] = cutaway_char_names

    authored_msg: Message | None = None
    commit_id: str | None = None
    updater_job_id: str | None = None

    if authored_text and req.mode in ("author", "author_and_continue"):
        authored_msg = Message(
            chat_id=chat_id,
            branch_id=chat.active_branch_id,
            role=MessageRole.STORY,
            kind=MessageKind.PROSE,
            content=authored_text,
            message_metadata={**prose_meta_base, "authored_by": "user"},
        )
        session.add(authored_msg)
        if getattr(chat, "play_mode", "live") != "narrative":
            chat.play_mode = "narrative"
        chat.updated_at = datetime.now(timezone.utc)
        session.add(chat)
        session.flush()

        tl = _ts.timeline_for_chat(session, chat)
        if tl is not None:
            commit = _ts.append_commit(
                session,
                tl,
                kind="cutaway_beat" if req.is_cutaway else "prose_beat",
                message_id=authored_msg.id,
                snapshot_after=snapshot_copy(chat.state_snapshot),
                summary=authored_text[:140],
                sealed=bool(req.skip_state_update),
            )
            commit_id = commit.id
        session.commit()
        session.refresh(authored_msg)

        # Author-only prose still triggers Cutaway-aware Statekeeper unless skipped.
        if req.mode == "author" and not req.skip_state_update and chat.character_id:
            try:
                from services.job_service import JobService
                from services.updater_service import DirectorDecisionResult, enqueue_state_updater_if_needed

                decision = DirectorDecisionResult(should_run_updater=True, triggered_gates=[])
                job_service = JobService(session)
                updater_job_id = await enqueue_state_updater_if_needed(
                    session,
                    chat_id=chat_id,
                    character_id=chat.character_id,
                    decision=decision,
                    job_service=job_service,
                    force=True,
                    branch_id=chat.active_branch_id,
                    cutaway_mode=bool(req.is_cutaway),
                    cutaway_character_names=cutaway_char_names or None,
                    cutaway_location_label=cutaway_loc_label or None,
                )
            except Exception:
                # Non-fatal: authored prose is already persisted and committed.
                updater_job_id = None

        if req.mode == "author":
            return {
                "mode": "author",
                "chat_id": chat_id,
                "message": authored_msg.model_dump(),
                "commit_id": commit_id,
                "updater_job_id": updater_job_id,
            }

    # Mode is "continue" or "author_and_continue" → enqueue streaming literary prose job
    if getattr(chat, "play_mode", "live") != "narrative":
        chat.play_mode = "narrative"
        chat.updated_at = datetime.now(timezone.utc)
        session.add(chat)
        session.commit()
        session.refresh(chat)

    world = session.get(World, chat.world_id) if chat.world_id else None
    max_tokens = _resolve_context_tokens(chat, session=session, kind="chat_reply")
    history = message_repo.list_by_chat(
        chat_id,
        limit=history_row_limit(max_tokens),
        newest_first=True,
        branch_id=chat.active_branch_id,
    )
    history = filter_messages_for_timeline_head(history)

    prompt_blocks = app_config.get_system_prompt_blocks() or {}
    prose_instruction = build_prose_instruction(
        chat=chat,
        world=world,
        prose_pov=req.prose_pov,
        is_cutaway=bool(req.is_cutaway),
        cutaway_location_label=cutaway_loc_label,
        cutaway_character_names=cutaway_char_names,
        directive=req.directive,
        base_story_prompt=str(prompt_blocks.get("story_continue_default") or ""),
    )

    context_trace: dict[str, Any] = {}
    _sys_prompt, context_messages, _sections = await asyncio.to_thread(
        build_context,
        session,
        "chat",
        chat,
        history,
        trace_out=context_trace,
        include_roleplay_default=False,
        user_directive=prose_instruction,
    )

    if req.is_cutaway:
        _primary_name = None
        if chat.character_id:
            _pc = session.get(Character, chat.character_id)
            _primary_name = _pc.name if _pc else None
        _cast_label = ", ".join(cutaway_char_names) if cutaway_char_names else "the off-screen cast"
        _loc_label = cutaway_loc_label or "the off-screen location"
        _avoid_clause = (
            f"Do NOT write {_primary_name}'s POV or return to {chat.story_location or 'the main scene'}. "
            if _primary_name
            else f"Do NOT return to {chat.story_location or 'the main scene'}. "
        )
        _override_body = (
            f"[HARD POV OVERRIDE — OFF-SCREEN CUTAWAY]\n"
            f"{_avoid_clause}"
            f"Continue ONLY the off-screen scene at {_loc_label} focusing on {_cast_label} "
            f"immediately after the cutaway passage above. Third-person literary prose, NO asterisks."
        )
        if req.directive and req.directive.strip():
            _override_body += f"\nAuthor direction: {req.directive.strip()}"
        context_messages = list(context_messages) + [{"role": "user", "content": _override_body}]

    workflow, metadata = build_chat_llm_workflow(
        messages=context_messages,
        chat_id=chat_id,
        character_id=chat.character_id,
        model=_model_for_kind("chat_reply", req.model, session, chat=chat),
        samplers=sampler_overrides(chat),
        session=session,
        pin_provider_id=chat.llm_provider_id,
        pin_fallbacks=chat.llm_fallback_targets,
        extra_metadata={
            "branch_id": chat.active_branch_id,
            **prose_meta_base,
            "skip_director_triage": True,
        },
    )
    if context_trace:
        metadata["context_trace"] = context_trace

    job = await submit_llm_job(session, workflow, metadata)
    await asyncio.to_thread(session.commit)
    return {
        "mode": req.mode,
        "job_id": job.id,
        "chat_id": chat_id,
        "authored_message_id": authored_msg.id if authored_msg else None,
        "entry_mode": "prose",
        "is_cutaway": bool(req.is_cutaway),
    }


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

    messages = message_repo.list_by_chat(chat_id, limit=2000, branch_id=chat.active_branch_id)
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
    messages = message_repo.list_by_chat(chat_id, limit=2000, branch_id=chat.active_branch_id)
    return build_chronicle_book(session, chat, messages)


@router.get("/chats/{chat_id}/recap")
def get_chronicle_recap(
    chat_id: str,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    message_repo: MessageRepository = Depends(get_message_repo),
):
    """Return a compact zero-LLM 'Previously on…' re-entry recap for a Chronicle."""
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    messages = message_repo.list_by_chat(chat_id, limit=2000, branch_id=chat.active_branch_id)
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
    messages = message_repo.list_by_chat(chat_id, limit=2000, branch_id=chat.active_branch_id)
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


@router.get("/public/chronicles/{token}")
def get_public_chronicle(
    token: str,
    session: Session = Depends(get_session),
    message_repo: MessageRepository = Depends(get_message_repo),
):
    """Unauthenticated read-only Book View payload for a published Chronicle."""
    chat = session.exec(
        select(Chat).where(Chat.share_token == token).order_by(Chat.created_at.asc()).limit(1)
    ).first()
    if not chat:
        raise NotFoundError("PublishedChronicle", token)
    messages = message_repo.list_by_chat(chat.id, limit=2000, branch_id=chat.active_branch_id)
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
    chat = session.exec(
        select(Chat).where(Chat.share_token == token).order_by(Chat.created_at.asc()).limit(1)
    ).first()
    if not chat:
        raise NotFoundError("PublishedChronicle", token)
    messages = message_repo.list_by_chat(chat.id, limit=2000, branch_id=chat.active_branch_id)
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
