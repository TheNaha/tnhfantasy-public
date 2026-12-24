import copy
import asyncio
import json
import math
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, Header, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import String, cast, delete, func, or_
from sqlmodel import Session, select

from api.routes.world_vault.crud_tails import delete_entity, get_or_404
from api.routes.world_vault.list_pagination import set_page_headers
from api.deps import (
    get_session,
    get_chat_repo,
    get_message_repo,
    get_character_repo,
    get_location_repo,
    get_story_repo,
    get_job_service,
)
from infrastructure.repositories.chat_repo import ChatRepository
from infrastructure.repositories.message_repo import MessageRepository, resolve_effective_branch, thread_scope
from infrastructure.repositories.character_repo import CharacterRepository
from infrastructure.repositories.location_repo import LocationRepository
from infrastructure.repositories.story_repo import StoryRepository
from core.entities import (
    ACTIVE_JOB_STATUSES,
    Chat,
    Character,
    Job,
    JobStatus,
    Lorebook,
    Location,
    Message,
    MessageKind,
    MessageRole,
    Persona,
    Scenario,
    Story,
    StoryChapter,
    Timeline,
    TimelineCommit,
    VoiceModel,
    World,
)
from core.exceptions import ComfyError, NotFoundError, ValidationError
from core.pipeline_limits import (
    AUTONOMY_CHAIN_THRESHOLDS,
    DIRECTOR_MODES,
    MAX_AGENTIC_OVERRIDE,
    MAX_AUTONOMOUS_TURNS,
    TRIAGE_TIMEOUT_SECONDS,
)
from core.sql_search import LIKE_ESCAPE_CHAR, like_contains
from core.upload_validation import (
    MAX_CARD_SIZE_MB,
    read_upload_bounded,
    require_declared_size,
)
from services.play_guard import capture_origin, require_origin
from services.chat_utils import (
    history_at_head,
    history_row_limit,
    insert_world_state_marker,
    link_embedded_lorebook,
    render_agent_template,
    resolve_scenario_defaults,
    resolve_voice_for_character,
    substitute_tavern_vars,
)
from services.context_builder import (
    speaker_context,
    build_context,
    llm_turn_for,
    prune_context,
)
from services.job_submission_service import submit_llm_job, submit_tts_job
from services.llm_workflow import build_chat_llm_workflow, sampler_overrides
from services.world_ownership import assert_world_compatible, link_to_world, require_world, resolve_world_or_bucket
from config import settings
from infrastructure.logging import get_logger

# Same convention as the sibling route modules (`lorebooks.py`, `memories.py`).
logger = get_logger("chats_route")

MAX_CONTEXT_MESSAGES = 200
# Hard cap for endpoints that stream an entire chat history into memory
# (rollback, regenerate, swipe). Bounds RAM on multi-year single-user campaigns
# without affecting normal context-window behavior.
CHAT_HISTORY_HARD_CAP = 5000
# Chat exports are JSON/JSONL text; 25 MB is far beyond any real campaign and
# keeps a hostile upload from exhausting memory during decode.
MAX_CHAT_IMPORT_BYTES = MAX_CARD_SIZE_MB * 1024 * 1024
# One chat row is small, but the list is unbounded by default if a caller asks
# for more than a page; `list_messages` allows 1000, so the chat list allows
# fewer — it is a navigation list, not a fetch.
MAX_CHAT_PAGE_SIZE = 200
# Ceiling on the chat-list `q` search term, in characters. An ILIKE against the
# chat table's title and character names; unbounded before, and the reader is
# unauthenticated.
from core.sql_search import MAX_SEARCH_LENGTH

# Distinguishes "no world_id in this PATCH" from "detach from the world".
_WORLD_ID_UNSET = object()

router = APIRouter()


def _branch_scope(anchor: Message) -> tuple:
    """Restrict a query to the branch the anchor message belongs to.

    Branch copies are written with the *same* `chat_id` and the *same*
    `created_at` as the messages they were copied from (see branches.py), so a
    predicate on `chat_id` + `created_at` alone matches every branch. Rollback
    and regenerate would then delete an unrelated branch the user spent real
    tokens building. `branch_id IS NULL` is the original thread, so the
    `is_(None)` arm is what keeps branch-free chats behaving exactly as before.
    """
    return (thread_scope(anchor.branch_id),)


def _load_characters_ordered(session: Session, primary_id: str | None, additional_ids: list[str]) -> list[Character]:
    ids: list[str] = []
    if primary_id:
        ids.append(primary_id)
    for cid in additional_ids:
        if cid not in ids:
            ids.append(cid)
    if not ids:
        return []
    chars = session.exec(select(Character).where(Character.id.in_(ids))).all()
    char_map = {c.id: c for c in chars}
    return [char_map[cid] for cid in ids if cid in char_map]


def _promote_primary_if_missing(
    character_id: str | None, additional_ids: list[str] | None
) -> tuple[str | None, list[str]]:
    """A chat with group members but no primary promotes the first member.

    Cast renders the primary card from `character_id` and the Scenes gate
    reads the same field, while group membership lives in
    `additional_character_ids`. A null primary with a non-empty roster made
    both surfaces claim no character was assigned to a chat that had one.
    """
    roster = [cid for cid in (additional_ids or []) if cid]
    if character_id or not roster:
        return character_id, roster
    return roster[0], roster[1:]


def _chat_context_prep_sync(
    session: Session, chat_repo: ChatRepository, chat_id: str
) -> tuple[Chat, list[Message], list]:
    """Load a chat, its context window and its characters.

    Synchronous on purpose: the routes that need it also await the context
    builder, so they cannot become plain `def` routes and these reads would
    otherwise run on the event loop. See `get_chat_system_prompt`.
    """
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    past_messages = history_at_head(
        session, chat, branch_id=chat.active_branch_id, viewer="persona", limit=MAX_CONTEXT_MESSAGES
    )

    characters = _load_characters_ordered(session, chat.character_id, chat.additional_character_ids or [])

    return chat, past_messages, characters


def _model_for_kind(kind: str, override: str | None, session, chat=None) -> str | None:
    """Resolve an explicit model pin for a job kind, or `None` for role-target resolution.

    Returning `None` when neither an explicit `override` nor a per-chat pin is
    present lets `build_llm_workflow` resolve the full `ResolvedLLMTarget`
    (preserving `provider_id`, fallbacks, and provider-level token caps).
    """
    if override:
        return override
    if chat is not None and getattr(chat, "llm_model", None):
        return chat.llm_model
    return None


def _trim_word_boundary(text: str, limit: int = 100) -> str:
    """Trim text to at most `limit` chars without slicing mid-word."""
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-—")
    return f"{cut}…" if cut else cleaned[:limit]


def _validate_autonomy_level(value: str | None) -> str | None:
    """Reject an autonomy level the pipeline does not know.

    The vocabulary is `core.pipeline_limits`' own — the keys of
    `AUTONOMY_CHAIN_THRESHOLDS`, which is the table the chain stage reads —
    so a new level is added in one place and this validator cannot drift
    away from it.
    """
    if value is None:
        return None
    if value not in AUTONOMY_CHAIN_THRESHOLDS:
        raise ValueError("director_autonomy_level must be one of: " + ", ".join(sorted(AUTONOMY_CHAIN_THRESHOLDS)))
    return value


def _validate_director_mode(value: str | None) -> str | None:
    """Reject a narrative mode the pipeline does not know."""
    if value is None:
        return None
    if value not in DIRECTOR_MODES:
        raise ValueError("director_mode must be one of: " + ", ".join(DIRECTOR_MODES))
    return value


class UpdateChatRequest(BaseModel):
    name: str | None = None
    # See `CreateChatRequest.world_id`. `None` here means "not supplied" (the
    # field is `exclude_unset`), so a chat is only detached through an explicit
    # empty string, which `update_chat` maps to `None`.
    world_id: str | None = None
    scenario_id: str | None = None
    character_id: str | None = None
    # The group-chat roster. This was missing, and pydantic's default
    # `extra='ignore'` dropped it silently: `ChatContextPanel` PATCHed it and
    # the mutation applied an optimistic cache update, so the add/remove buttons
    # looked like they worked right up until the next refetch, then the roster
    # vanished. Everything downstream read the permanently-`[]` column — the
    # message list, the prompt context builder, the idle simulator, the
    # SillyTavern `group_characters` export and the reference scrubber — so the
    # whole group-chat feature was inert.
    additional_character_ids: list[str] | None = None
    persona_name: str | None = None
    persona_description: str | None = None
    world_role: str | None = None
    play_mode: str | None = None
    story_time: str | None = None
    story_location: str | None = None
    location_id: str | None = None
    active_lorebook_ids: list[str] | None = None
    llm_model: str | None = None
    llm_provider_id: str | None = None
    llm_fallback_targets: list[dict] | None = None
    allow_image_generation: bool | None = None
    allow_narration: bool | None = None
    system_prompt_override: str | None = None
    append_system_prompt: str | None = None
    max_context_tokens: int | None = None
    max_agentic_depth: int | None = Field(default=None, ge=0, le=MAX_AGENTIC_OVERRIDE)
    # The per-exchange budget columns. Same failure as `additional_character_ids`
    # above, one entity over: the columns and migrations were in place
    # (`entities.py:1376,1381`), `budget_metadata_for` read them, and the
    # stories route whitelisted them, but `UpdateChatRequest` never declared
    # them — so `extra='ignore'` dropped them at the edge. `ChatContextPanel`
    # PATCHed exactly these two keys with an optimistic cache update, which
    # means the two budget sliders looked live and reverted on every refetch,
    # while the chat silently ran on the global `MAX_AGENTIC_*` defaults.
    max_agentic_images: int | None = Field(default=None, ge=0, le=MAX_AGENTIC_OVERRIDE)
    # Whether the Illustrator may author the scene's generation PARAMETERS
    # (sampler, resolution, steps, LoRA) as well as its prompt, and how much
    # scene authoring this chat may spend. Off by default: the prompt-text
    # path is what the system has always done, and it cannot fail in a way
    # that loses the illustration.
    scene_graph_enabled: bool | None = None
    scene_graph_budget: float | None = None
    temperature: float | None = None
    top_p: float | None = None
    # PG-int column: an unbounded value 500s at commit instead of 422ing here.
    max_output_tokens: int | None = Field(default=None, ge=1, le=2_147_483_647)
    frequency_penalty: float | None = None
    presence_penalty: float | None = None
    tts_voice_id: str | None = None
    idle_sim_enabled: bool | None = None
    persona_id: str | None = None
    authors_note: str | None = None
    authors_note_depth: int | None = None
    director_enabled: bool | None = None
    director_mode: str | None = None
    # The Director's autonomy level and its turn budget. The same failure as
    # `additional_character_ids` and the two budget columns above, one level
    # down: the COLUMNS existed (`core/entities.py:1434`), the pipeline read
    # them (`services/pipeline_stages.py:368`), the manifest quoted the
    # budget — and the UI PATCHed them
    # (`ChatContextPanel.jsx:1411`) — but `UpdateChatRequest` never declared
    # them, so pydantic's `extra='ignore'` dropped them at the edge and the
    # route answered 200. The Strict/Balanced/Cinematic selector was a no-op
    # and the "up to 4 turns" budget could not be configured.
    director_autonomy_level: str | None = None
    max_autonomous_turns: int | None = Field(default=None, ge=0, le=MAX_AUTONOMOUS_TURNS)
    state_snapshot: dict | None = None

    @field_validator("director_mode")
    @classmethod
    def _check_director_mode(cls, value: str | None) -> str | None:
        return _validate_director_mode(value)

    @field_validator("director_autonomy_level")
    @classmethod
    def _check_director_autonomy_level(cls, value: str | None) -> str | None:
        return _validate_autonomy_level(value)

    @field_validator("temperature", "top_p", "frequency_penalty", "presence_penalty", "scene_graph_budget")
    @classmethod
    def _check_finite_samplers(cls, value: float | None) -> float | None:
        # float fields accept inf/nan by default; sampler values flow
        # verbatim into the provider workflow, where inf serialises to
        # invalid strict JSON. Reject at the edge.
        if value is not None and not math.isfinite(value):
            raise ValueError("sampler values must be finite")
        return value


class NarrateRequest(BaseModel):
    """Optional per-message TTS voice override."""

    voice_id: str | None = None
    language: str | None = None


class CreateChatRequest(BaseModel):
    name: str = "New Chat"
    # Which World owns this chat. The column existed from the migration that
    # introduced the World entity and nothing ever wrote it, so a World could
    # not own a chat and the world page had no chats to show.
    world_id: str | None = None
    scenario_id: str | None = None
    character_id: str | None = None
    additional_character_ids: list[str] = []
    chat_type: str = "chat"
    persona_name: str | None = None
    world_role: str | None = None
    play_mode: str = "live"
    override_greeting: str | None = None
    story_time: str | None = None
    story_location: str | None = None
    location_id: str | None = None
    active_lorebook_ids: list[str] = []
    max_agentic_depth: int | None = Field(default=None, ge=0, le=MAX_AGENTIC_OVERRIDE)
    # See `UpdateChatRequest.max_agentic_images` — a chat that never set its
    # budget could not be given one later without a PUT, which is a worse way
    # to start than editing it.
    max_agentic_images: int | None = Field(default=None, ge=0, le=MAX_AGENTIC_OVERRIDE)
    idle_sim_enabled: bool = False
    persona_id: str | None = None
    director_enabled: bool = True
    director_mode: str | None = None
    # its autonomy could not be given one later without a PATCH, which is a
    # worse way to start than editing it.
    director_autonomy_level: str | None = None
    max_autonomous_turns: int | None = Field(default=None, ge=0, le=MAX_AUTONOMOUS_TURNS)
    state_snapshot: dict | None = None
    # Timeline start (Step 3 of the timeline plan): resolved into the chat's
    # Timeline at creation; either may be omitted (defaults Day 1 / the
    # snapshot's seeded phase). Labels are arbitrary per-world vocabulary.
    start_day: int | None = Field(default=None, ge=1, le=2_147_483_647)
    start_phase: str | None = None
    # Minute-of-day under the world's tick calendar; when set it wins over
    # start_phase (the phase is derived from it) and is range-checked
    # against the world's ticks_per_day before anything persists.
    start_tick: int | None = Field(default=None, ge=0)
    # Optional existing TimelineCommit to branch from (inherits snapshot,
    # clock, and location unless explicitly overridden).
    fork_from_commit_id: str | None = None
    # When True (and not forking), reject creation unless an explicit starting
    # day, time (tick or phase), and location are provided.
    require_anchor: bool = False

    @field_validator("director_autonomy_level")
    @classmethod
    def _check_director_autonomy_level(cls, value: str | None) -> str | None:
        return _validate_autonomy_level(value)


class SendMessageRequest(BaseModel):
    play_version: int | None = Field(default=None, ge=0)
    role: MessageRole
    content: str
    image_path: str | None = None
    lorebook_ids: list[str] | None = None
    agentic: bool = False
    generator_checkpoint: str | None = None
    no_reply: bool = False
    narrate: bool = False
    max_agentic_depth: int | None = None
    target_character_id: str | None = None
    fate_roll: dict | None = None
    # Which thread to continue. Omitted means the original thread, which is the
    # same `branch_id IS NULL` convention the message read and `create_branch`
    # use. Without this field a forked thread could be read but never continued:
    # `Message.branch_id` was written by nothing except `create_branch`, so every
    # user message landed in the original thread and the branch stayed frozen at
    # the moment it was cut. The frontend already sends the branch on reads
    # (`useMessages`), so only the write side was missing.
    branch_id: str | None = None
    # One-shot player steering directive to guide the character or scene for this turn
    directive: str | None = None

    @model_validator(mode="after")
    def _content_not_blank(self) -> "SendMessageRequest":
        # Blank content is a malformed body (422), not a semantic 400: the
        # composer already refuses an empty send (`ChatWorkspaceContext`
        # allows it only with an attachment or a no-args command), and the
        # backend must enforce the same rule before anything persists or a
        # paid reply job burns. An attached image is the one legitimate
        # blank-content send, so the check runs here where the whole
        # request is parsed. `_add_message_prep_sync` re-checks before the
        # write as defense in depth.
        if not (isinstance(self.content, str) and self.content.strip()) and not (
            isinstance(self.image_path, str) and self.image_path.strip()
        ):
            raise ValueError("Message content must not be blank")
        return self


@router.get("", response_model=list[Chat])
def list_chats(
    response: Response,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    limit: int = Query(50, ge=1, le=MAX_CHAT_PAGE_SIZE),
    offset: int = Query(0, ge=0),
    workspace: str | None = None,
    character_id: str | None = None,
    q: str | None = Query(None, max_length=MAX_SEARCH_LENGTH),
):
    # Capped because `list_messages` 380 lines below this one already is, in the
    # same file, with an explicit range check. A bare `limit: int = 50` meant
    # `?limit=100000` read the whole chat table, and a reader had no local signal
    # that the house style is the strict one.
    stmt = select(Chat).order_by(Chat.updated_at.desc())
    if workspace:
        stmt = stmt.where(Chat.chat_type == workspace)
    if character_id:
        # The character a chat belongs to, or one of its additional cast
        # members. A character could not be reached from its own chats
        # anywhere: the chat list had no character filter, so the only way
        # from a character to its conversations was to read every chat in
        # the vault and look.
        #
        # The cast is not incidental. `Chat.additional_character_ids` is a
        # JSON array, and SQLAlchemy's `.contains()` is NOT usable for
        # membership here: on PostgreSQL (where the column is `jsonb`) it
        # renders the `@>` operator, which is exact, and on SQLite (where it
        # is `json`) it renders `LIKE '%value%'` — a raw substring match. The
        # same query would have answered different questions on the two
        # dialects, and on SQLite a 32-character prefix of a stored id
        # matched the row.
        #
        # Casting the array to text and matching the QUOTED token is exact on
        # both: the closing quote is part of the pattern, so a prefix cannot
        # match, and the two dialects serialise an array of strings the same
        # way. One construct, one answer, no dialect branch.
        #
        # The pattern comes from `core.sql_search` like every other LIKE
        # pattern in the tree, so a `%` or `_` inside an id cannot act as a
        # wildcard.
        token = f'"{character_id}"'
        stmt = stmt.where(
            or_(
                Chat.character_id == character_id,
                cast(Chat.additional_character_ids, String).like(like_contains(token), escape=LIKE_ESCAPE_CHAR),
            )
        )
    if q and q.strip():
        stmt = stmt.where(Chat.name.ilike(like_contains(q.strip()), escape=LIKE_ESCAPE_CHAR))

    # The pagination is applied at the end, after every filter, so the count and
    # the page see the same predicate.
    count_stmt = select(func.count()).select_from(Chat)
    # `stmt.whereclause` is a single ClauseElement (or None), not a list — the
    # original form here iterated it and raised "Boolean value of this clause is
    # not defined" on the first filtered request.
    where = stmt.whereclause
    if where is not None:
        count_stmt = count_stmt.where(where)
    total = session.exec(count_stmt).one()

    rows = session.exec(stmt.offset(offset).limit(limit)).all()
    # This route has always paginated (limit=50 by default) and advertised
    # nothing. `X-Total-Count` is what lets a sidebar say "142 chats" instead of
    # counting what it happens to have loaded.
    set_page_headers(response, total=total, limit=limit, offset=offset, returned=len(rows))
    return rows


def _st_speaker_name(msg: Message, chat: Chat, char_names: dict[str, str]) -> str:
    if msg.role == MessageRole.USER:
        return chat.persona_name or "User"
    if msg.role == MessageRole.SYSTEM:
        return "System"
    if msg.kind == MessageKind.NARRATOR:
        return "Narrator"
    return char_names.get(msg.character_id or "") or char_names.get(chat.character_id or "") or "Assistant"


def _chat_to_sillytavern_jsonl(
    chat: Chat,
    messages: list[Message],
    character: Character | None,
    group_characters: list[Character],
) -> str:
    """Serialize a chat as SillyTavern-compatible JSONL.

    Line 1 is the ST metadata header; each following line is one message
    (``{name, is_user, is_system, send_date, mes}``). Non-text messages
    (world-state dividers, images) are skipped.
    """
    char_names = {c.id: c.name for c in ([character] if character else []) + group_characters}
    created = chat.created_at or datetime.now(timezone.utc)
    header = {
        "user_name": chat.persona_name or "User",
        "character_name": char_names.get(chat.character_id or "", "Assistant"),
        "create_date": created.strftime("%Y-%m-%d"),
        "chat_metadata": {},
    }
    lines = [json.dumps(header, ensure_ascii=False)]
    for msg in messages:
        meta = msg.message_metadata or {}
        if meta.get("source") == "world_state":
            continue
        if msg.kind == MessageKind.IMAGE:
            continue
        alternates = meta.get("alternates") or [msg.content]
        active_index = meta.get("active_index", 0)
        if not isinstance(active_index, int) or not 0 <= active_index < len(alternates):
            active_index = 0
        entry = {
            "name": _st_speaker_name(msg, chat, char_names),
            "is_user": msg.role == MessageRole.USER,
            "is_system": msg.role == MessageRole.SYSTEM,
            "send_date": msg.created_at.isoformat() if msg.created_at else created.isoformat(),
            "meta": {"tnh_kind": msg.kind.value if msg.kind else None},
            # `alternates` already contains the active text at `active_index` —
            # `swipe_message` appends the new text and sets the index to the end.
            # The old expression, `[msg.content] + [a for a in alternates if a !=
            # msg.content]`, rebuilt the list in a different order while leaving
            # `swipe_id` pointing at the old index, so the exported `swipe_id`
            # addressed a shifted list: ST would show a different reply than the
            # user was looking at. Emitting `alternates` verbatim and deriving
            # `mes` from the index keeps the two consistent.
            "swipes": list(alternates),
            "swipe_id": active_index,
            "mes": alternates[active_index],
            # Round-trips to `Message.pinned` on import. Without it a pinned
            # message came back unpinned, so context that the user had
            # deliberately protected from pruning was prunable after one export.
            "pinned": bool(msg.pinned),
            # `meta` is SillyTavern's own bag; our extras ride in `extra` so a
            # chat authored in ST keeps whatever it already had there.
            "extra": {k: v for k, v in meta.items() if k not in ("alternates", "active_index")},
        }
        lines.append(json.dumps(entry, ensure_ascii=False))
    return "\n".join(lines)


@router.get("/{chat_id}/export")
def export_chat(
    chat_id: str,
    format: str = "json",
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    character_repo: CharacterRepository = Depends(get_character_repo),
):
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    messages = session.exec(select(Message).where(Message.chat_id == chat_id).order_by(Message.created_at)).all()
    character = character_repo.get(chat.character_id) if chat.character_id else None

    def _serialize_message(msg: Message) -> dict:
        return {
            "id": msg.id,
            "role": msg.role.value,
            "kind": msg.kind.value if msg.kind else None,
            "character_id": msg.character_id,
            "content": msg.content,
            "created_at": msg.created_at.isoformat() if msg.created_at else None,
            "updated_at": msg.updated_at.isoformat() if msg.updated_at else None,
            "pinned": msg.pinned,
            "message_metadata": msg.message_metadata or {},
        }

    payload = {
        "chat": {
            "id": chat.id,
            "name": chat.name,
            "chat_type": chat.chat_type,
            "character_id": chat.character_id,
            "character_name": character.name if character else None,
            "persona_name": chat.persona_name,
            "persona_description": chat.persona_description,
            "story_time": chat.story_time,
            "story_location": chat.story_location,
            "active_lorebook_ids": chat.active_lorebook_ids or [],
            "created_at": chat.created_at.isoformat() if chat.created_at else None,
            "updated_at": chat.updated_at.isoformat() if chat.updated_at else None,
        },
        "messages": [_serialize_message(m) for m in messages],
        "meta": {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "message_count": len(messages),
        },
    }
    if format == "jsonl":
        group_characters = (
            session.exec(select(Character).where(Character.id.in_(chat.additional_character_ids or []))).all()
            if chat.additional_character_ids
            else []
        )
        text = _chat_to_sillytavern_jsonl(chat, messages, character, group_characters)
        safe_name = (
            "".join(c for c in (chat.name or "chat") if c.isalnum() or c in "-_ ").strip().replace(" ", "_")[:60]
            or chat.id
        )
        return Response(
            content=text,
            media_type="application/x-ndjson",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}.jsonl"'},
        )

    return payload


def _parse_message_timestamp(raw: object) -> datetime:
    """Best-effort parse of a SillyTavern send_date / app ISO timestamp."""
    if isinstance(raw, (int, float)) and raw > 0:
        try:
            return datetime.fromtimestamp(raw / 1000 if raw > 1e12 else raw, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            pass
    if isinstance(raw, str):
        candidate = raw.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(candidate)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


@router.post("/import", response_model=Chat)
async def import_chat(
    file: UploadFile = File(...),
    name: str | None = Form(None),
    character_id: str | None = Form(None),
    session: Session = Depends(get_session),
    character_repo: CharacterRepository = Depends(get_character_repo),
):
    """Import a chat from a SillyTavern JSONL export or this app's JSON export."""
    # Bounded read: a chat export is text, so a huge body is refused after the
    # first over-limit chunk instead of being decoded whole.
    require_declared_size(file, MAX_CHAT_IMPORT_BYTES)
    raw = await read_upload_bounded(file, MAX_CHAT_IMPORT_BYTES)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError("Chat file must be UTF-8 encoded") from exc

    if not text.strip():
        raise ValidationError("Chat file is empty")

    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ValidationError("Chat file is empty")
    try:
        first = json.loads(lines[0])
    except json.JSONDecodeError as exc:
        raise ValidationError(f"Invalid JSON on first line: {exc}") from exc

    st_format = (
        isinstance(first, dict)
        and "messages" not in first
        and ("chat_metadata" in first or "character_name" in first or "user_name" in first)
    )
    persona_name: str | None = None
    source_chat: dict = {}
    raw_messages: list[dict] = []
    if st_format:
        persona_name = (first.get("user_name") or "").strip() or None
        for i, ln in enumerate(lines[1:], start=2):
            try:
                obj = json.loads(ln)
            except json.JSONDecodeError as exc:
                raise ValidationError(f"Invalid JSON on line {i}: {exc}") from exc
            if isinstance(obj, dict):
                raw_messages.append(obj)
        if not raw_messages:
            raise ValidationError("No messages found in JSONL file")
    elif isinstance(first, dict) and isinstance(first.get("messages"), list):
        source_chat = first.get("chat") if isinstance(first.get("chat"), dict) else {}
        raw_messages = [m for m in first["messages"] if isinstance(m, dict)]
        if not raw_messages:
            raise ValidationError("No messages found in export file")
    else:
        raise ValidationError("Unrecognized chat file — expected SillyTavern JSONL or an exported chat JSON")

    # The whole persistence half runs in a worker thread: the upload read above
    # forces this route to stay `async def`, and everything below hits the
    # synchronous session.
    return await asyncio.to_thread(
        _import_chat_sync,
        session,
        character_repo,
        name,
        character_id,
        st_format,
        persona_name,
        source_chat,
        raw_messages,
    )


def _import_chat_sync(
    session: Session,
    character_repo: CharacterRepository,
    name: str | None,
    character_id: str | None,
    st_format: bool,
    persona_name: str | None,
    source_chat: dict,
    raw_messages: list[dict],
) -> Chat:
    """Persist a parsed chat export. Runs off the event loop (see `import_chat`)."""
    primary: Character | None = None
    if character_id:
        primary = character_repo.get(character_id)
        if not primary:
            raise ValidationError(f"Character '{character_id}' not found")
    if primary is None and source_chat.get("character_id"):
        primary = character_repo.get(source_chat["character_id"])

    # Only the speakers this import actually names. This used to load
    # every Character row (all columns, vault-sized) to build the map.
    speaker_names = {
        str(obj.get("name") or "").strip().lower() for obj in raw_messages if str(obj.get("name") or "").strip()
    }
    char_by_name = {}
    if primary is not None and primary.name:
        char_by_name[primary.name.strip().lower()] = primary
    if speaker_names:
        lowered = func.lower(func.trim(Character.name))
        for row in session.exec(select(Character).where(lowered.in_(speaker_names))).all():
            if row.name:
                char_by_name[row.name.strip().lower()] = row

    base_ts = datetime.now(timezone.utc) - timedelta(minutes=len(raw_messages))

    chat = Chat(
        name=name or source_chat.get("name") or (f"{primary.name} chat" if primary else "Imported Chat"),
        character_id=primary.id if primary else None,
        chat_type=source_chat.get("chat_type") or "chat",
        persona_name=persona_name or source_chat.get("persona_name"),
        story_time=source_chat.get("story_time"),
        story_location=source_chat.get("story_location"),
        # Keep the imported character's embedded lorebook active in the new chat.
        active_lorebook_ids=link_embedded_lorebook(source_chat.get("active_lorebook_ids"), primary),
    )
    session.add(chat)
    session.flush()

    created_messages: list[Message] = []
    for i, obj in enumerate(raw_messages):
        meta: dict = {}
        pinned = False
        if st_format:
            content = str(obj.get("mes") or "").strip()
            if not content:
                continue
            # SillyTavern keeps the full swipe list in `swipes` and the selected
            # index in `swipe_id`, with `mes` holding the active text. Only `mes`
            # used to be read, so importing a chat this app had exported dropped
            # every alternate and the active index — and since export wrote
            # `swipes` and `swipe_id`, the round trip was lossy in *our* format.
            #
            # `content` is taken from `swipes[swipe_id]` rather than trusting
            # `mes`, because the two can disagree after an edit (see
            # `edit_message`) and `active_index` is the authority in this app.
            # Deriving from the index is what makes the round trip stable.
            swipes = obj.get("swipes")
            if isinstance(swipes, list):
                stripped = [str(s).strip() for s in swipes if str(s).strip()]
                if stripped:
                    swipe_id = obj.get("swipe_id")
                    idx = swipe_id if isinstance(swipe_id, int) and 0 <= swipe_id < len(stripped) else 0
                    content = stripped[idx]
                    meta = {"alternates": stripped, "active_index": idx}
            pinned = bool(obj.get("pinned"))
            if obj.get("is_system"):
                role, kind = MessageRole.SYSTEM, MessageKind.SYSTEM
            elif obj.get("is_user"):
                role, kind = MessageRole.USER, MessageKind.USER
            else:
                role, kind = MessageRole.CHAR, MessageKind.CHAR
            speaker = str(obj.get("name") or "").strip()
            ts = _parse_message_timestamp(obj.get("send_date")) or (base_ts + timedelta(seconds=i))
            cid: str | None = None
            if role == MessageRole.CHAR:
                matched = char_by_name.get(speaker.lower())
                primary_id = primary.id if primary else None
                if matched and matched.id != primary_id:
                    cid = matched.id
                elif primary_id:
                    cid = primary_id
            # `extra` is SillyTavern's own metadata bag. Anything under
            # `tnh_kind` came from our exporter; the rest is preserved verbatim so
            # a chat authored in ST keeps whatever it carried.
            extra = obj.get("extra")
            if isinstance(extra, dict):
                for key, value in extra.items():
                    if key == "tnh_kind":
                        continue
                    meta.setdefault(key, value)
        else:
            content = str(obj.get("content") or "").strip()
            if not content or obj.get("kind") == MessageKind.IMAGE.value:
                continue
            try:
                role = MessageRole(obj.get("role") or MessageRole.CHAR.value)
            except ValueError:
                role = MessageRole.CHAR
            kind_str = obj.get("kind")
            try:
                kind = (
                    MessageKind(kind_str)
                    if kind_str
                    else (MessageKind.USER if role == MessageRole.USER else MessageKind.CHAR)
                )
            except ValueError:
                kind = MessageKind.CHAR
            cid = obj.get("character_id")
            ts = _parse_message_timestamp(obj.get("created_at")) or (base_ts + timedelta(seconds=i))
            # The JSON exporter writes `pinned` and `message_metadata` and the
            # JSON importer read neither, so a JSON round trip also lost the pin
            # state and every swipe. `message_metadata` is passed through rather
            # than re-derived, because it may hold alternates, an active index,
            # agentic flags or a world-state marker we do not want to rebuild.
            pinned = bool(obj.get("pinned"))
            raw_meta = obj.get("message_metadata")
            if isinstance(raw_meta, dict):
                meta = dict(raw_meta)
        created_messages.append(
            Message(
                chat_id=chat.id,
                role=role,
                kind=kind,
                content=content,
                character_id=cid,
                created_at=ts,
                updated_at=ts,
                pinned=pinned,
                message_metadata=meta or None,
            )
        )
    for msg in created_messages:
        session.add(msg)
    session.commit()
    session.refresh(chat)
    # Timeline (mandatory, never blocks the import): backfill-style commits
    # per imported message; snapshot carried only if the source export had one.
    try:
        from services import timeline_service as _ts
        from services.world_ownership import resolve_world_or_bucket as _resolve_wob

        _world_id = _resolve_wob(session, getattr(chat, "world_id", None))
        _tl = _ts.create_timeline(session, world_id=_world_id, kind="chat", chat_id=chat.id, name=chat.name)
        _src_snapshot = (
            source_chat.get("state_snapshot") if isinstance(source_chat.get("state_snapshot"), dict) else None
        )
        for _i, _m in enumerate(created_messages):
            _ts.append_commit(
                session,
                _tl,
                kind="chat_turn",
                message_id=_m.id,
                snapshot_after=_src_snapshot if (_i == len(created_messages) - 1 and _src_snapshot) else None,
                sealed=True,
            )
        session.commit()
        session.refresh(chat)
    except Exception as exc:
        # Never blocks the import (the chat is already committed above), but
        # must not be silent: a chat without a timeline quietly loses
        # fork/rewind, and "no timeline" reads as data corruption later.
        logger.warning("chat_import_timeline_backfill_failed", chat_id=chat.id, error=str(exc))
        session.rollback()
        try:
            session.refresh(chat)
        except Exception:
            pass
    return chat


@router.post("", response_model=Chat)
def create_chat(
    req: CreateChatRequest,
    session: Session = Depends(get_session),
    character_repo: CharacterRepository = Depends(get_character_repo),
):
    character = None
    persona = None
    scenario = None
    effective_character_id, effective_additional_ids = _promote_primary_if_missing(
        req.character_id, req.additional_character_ids or []
    )
    if effective_character_id:
        character = character_repo.get(effective_character_id)
        if not character:
            raise NotFoundError("Character", effective_character_id)
    if req.persona_id:
        persona = session.get(Persona, req.persona_id)
        if not persona:
            raise NotFoundError("Persona", req.persona_id)
    if req.scenario_id:
        scenario = session.get(Scenario, req.scenario_id)
        if not scenario:
            raise NotFoundError("Scenario", req.scenario_id)
    require_world(session, req.world_id)

    from services import timeline_service as _timeline_service
    from services.updater_service import seed_initial_state_snapshot, snapshot_copy

    anchor_commit: TimelineCommit | None = None
    source_timeline: Timeline | None = None
    inherited_snapshot: dict = {}
    if req.fork_from_commit_id:
        anchor_commit = session.get(TimelineCommit, req.fork_from_commit_id)
        if not anchor_commit:
            raise NotFoundError("TimelineCommit", req.fork_from_commit_id)
        source_timeline = session.get(Timeline, anchor_commit.timeline_id)
        if not source_timeline:
            raise NotFoundError("Timeline", anchor_commit.timeline_id)
        if req.world_id and req.world_id != source_timeline.world_id:
            raise ValidationError("Forked chat must belong to the source timeline's world.")
        inherited_snapshot = _timeline_service.resolve_moment(session, source_timeline, at=anchor_commit)["snapshot"]

    # Resolve the chat's world up front (source timeline when forking → explicit →
    # primary character's → shared bucket) so every attachment below is gated
    # against it and the location auto-match stays inside it.
    effective_world_id = resolve_world_or_bucket(
        session,
        (source_timeline.world_id if source_timeline else None)
        or req.world_id
        or (getattr(character, "world_id", None) if character else None),
    )
    if scenario:
        assert_world_compatible(session, scenario, effective_world_id, kind="Scenario")
    if persona:
        assert_world_compatible(session, persona, effective_world_id, kind="Persona")
    if character:
        assert_world_compatible(session, character, effective_world_id, kind="Character")

    active_lorebook_ids = link_embedded_lorebook(req.active_lorebook_ids, character if effective_character_id else None)
    for _book_id in active_lorebook_ids or []:
        _book = session.get(Lorebook, _book_id)
        if _book:
            assert_world_compatible(session, _book, effective_world_id, kind="Lorebook")
    for _extra in _load_characters_ordered(session, None, effective_additional_ids):
        assert_world_compatible(session, _extra, effective_world_id, kind="Character")

    _world_row = session.get(World, effective_world_id)
    _anchor_clock = (
        inherited_snapshot.get("world_clock") if isinstance(inherited_snapshot.get("world_clock"), dict) else {}
    )
    resolved_start_day = req.start_day if req.start_day is not None else _anchor_clock.get("day")
    resolved_start_tick = req.start_tick
    resolved_start_phase = (
        (req.start_phase or "").strip() or _anchor_clock.get("time_of_day") or getattr(scenario, "start_phase", None)
    )
    if resolved_start_tick is None and not req.start_phase:
        resolved_start_tick = _anchor_clock.get("tick", getattr(scenario, "start_tick", None))
    if resolved_start_tick is None and resolved_start_phase and _world_row is not None:
        _cal_init = _timeline_service.resolve_calendar(_world_row)
        _phase_tick = _timeline_service.tick_of_phase(_cal_init, resolved_start_phase)
        if _phase_tick is not None:
            resolved_start_tick = _phase_tick

    story_location = req.story_location or _anchor_clock.get("location")
    if not anchor_commit and not req.location_id:
        story_location = story_location or getattr(character, "default_location", None)
    location_id = req.location_id or _anchor_clock.get("location_id")
    if not anchor_commit and story_location and not location_id:
        loc_stmt = select(Location).where(func.lower(Location.name) == story_location.strip().lower())
        loc_stmt = loc_stmt.where(Location.world_id == effective_world_id)
        matched_loc = session.exec(loc_stmt).first()
        if matched_loc:
            location_id = matched_loc.id
    if location_id:
        _loc = session.get(Location, location_id)
        if _loc:
            assert_world_compatible(session, _loc, effective_world_id, kind="Location")
            if not story_location:
                story_location = _loc.name

    if req.require_anchor and not anchor_commit:
        has_time = resolved_start_tick is not None or bool(resolved_start_phase)
        has_place = bool(location_id) or bool(isinstance(story_location, str) and story_location.strip())
        if resolved_start_day is None or not has_time or not has_place:
            raise ValidationError(
                "A new world timeline requires a starting day, time (tick or phase), and location (or fork_from_commit_id)."
            )

    story_time = req.story_time
    if not story_time and resolved_start_day is not None and resolved_start_tick is not None:
        story_time = _timeline_service.format_clock_tick(_world_row, resolved_start_day, resolved_start_tick)
    elif not story_time:
        story_time = getattr(character, "default_time", None) if character else None

    additional_chars = _load_characters_ordered(session, None, effective_additional_ids)

    initial_snapshot = snapshot_copy(inherited_snapshot) if inherited_snapshot else {}
    if not anchor_commit and isinstance(req.state_snapshot, dict) and req.state_snapshot:
        initial_snapshot.update(snapshot_copy(req.state_snapshot))
    if anchor_commit:
        from services.world_architect.additions import require_adopted

        require_adopted(session, effective_world_id, inherited_snapshot, req.model_dump())
    from services.chat_utils import sanitize_persona_name as _sanitize_persona

    _raw_persona_name = req.persona_name or (persona.name if persona else None)
    _clean_persona_name = _sanitize_persona(_raw_persona_name) if _raw_persona_name else None
    if not anchor_commit and (
        character
        or scenario
        or req.override_greeting
        or req.state_snapshot
        or req.require_anchor
        or location_id
        or story_location
    ):
        initial_snapshot = seed_initial_state_snapshot(
            session=session,
            character=character,
            scenario=scenario,
            persona=persona,
            persona_name=_clean_persona_name,
            story_location=story_location,
            story_time=story_time,
            override_greeting=req.override_greeting,
            additional_characters=additional_chars,
            existing_snapshot=initial_snapshot,
            start_day=resolved_start_day,
            start_tick=resolved_start_tick,
        )

    if not anchor_commit and "scene_character_ids" in initial_snapshot:
        eligible = {c.id for c in [character, *additional_chars] if c and c.presence_kind in ("person", "entity")}
        confirmed = initial_snapshot.get("scene_character_ids")
        if not isinstance(confirmed, list) or any(not isinstance(cid, str) or cid not in eligible for cid in confirmed):
            raise ValidationError("Confirm only selected scene participants.", field="scene_character_ids")
        initial_snapshot["scene_character_ids"] = list(dict.fromkeys(confirmed))

    _clean_play_mode = req.play_mode if req.play_mode in ("live", "narrative") else "live"
    chat = Chat(
        name=req.name,
        character_id=effective_character_id,
        additional_character_ids=list(effective_additional_ids),
        chat_type=req.chat_type,
        persona_name=_clean_persona_name,
        persona_description=persona.description if persona and persona.description else None,
        world_role=(req.world_role or "").strip() or None,
        play_mode=_clean_play_mode,
        story_time=story_time,
        story_location=story_location,
        location_id=location_id,
        active_lorebook_ids=active_lorebook_ids,
        max_agentic_depth=req.max_agentic_depth,
        max_agentic_images=req.max_agentic_images,
        idle_sim_enabled=req.idle_sim_enabled,
        persona_id=req.persona_id,
        scenario_id=req.scenario_id,
        director_enabled=req.director_enabled,
        director_mode=req.director_mode or "steered",
        # Both columns are NOT NULL, so an unset value takes the entity's own
        # default rather than being written as null.
        director_autonomy_level=req.director_autonomy_level or "balanced",
        max_autonomous_turns=(req.max_autonomous_turns if req.max_autonomous_turns is not None else 0),
        state_snapshot=initial_snapshot,
    )
    chat.created_at = datetime.now(timezone.utc)
    chat.updated_at = chat.created_at
    # World resolved up front (mandatory, bucket fallback) — see above.
    link_to_world(session, chat, effective_world_id)
    session.add(chat)
    session.flush()
    # Timeline (mandatory): the chat's lived trajectory starts now, at the
    # resolved day/phase/location — never null (see timeline_service).
    # Validate BEFORE any commit: `story_time` is display text (card prose
    # like "Sunset" is not a calendar phase) and must not be rejected here;
    # the timeline phase comes from the explicit request phase or the
    # already-snapped seeded clock. Chat + timeline commit atomically below.
    _seeded_clock = initial_snapshot.get("world_clock") if isinstance(initial_snapshot.get("world_clock"), dict) else {}
    _explicit_phase = req.start_phase.strip() if isinstance(req.start_phase, str) and req.start_phase.strip() else None
    if _explicit_phase is not None:
        try:
            _timeline_service.validate_phase(_world_row, _explicit_phase)
        except Exception:
            session.rollback()
            raise
    if resolved_start_tick is not None:
        _cal = _timeline_service.resolve_calendar(_world_row)
        if not 0 <= resolved_start_tick < _cal["ticks_per_day"]:
            session.rollback()
            raise ValidationError(
                f"start_tick {resolved_start_tick} is outside this world's day ({_cal['ticks_per_day']} ticks)"
            )
    _seeded_phase = _seeded_clock.get("time_of_day")
    _effective_phase = _timeline_service.snap_phase(_world_row, _seeded_phase) if _seeded_phase else None
    if anchor_commit and source_timeline:
        _timeline_service.fork_timeline(
            session,
            source_timeline,
            at_commit=anchor_commit,
            new_name=chat.name,
            chat_id=chat.id,
            start_day=resolved_start_day,
            start_phase=_explicit_phase or resolved_start_phase or _effective_phase,
            start_tick=resolved_start_tick,
            start_location_id=location_id,
            start_location_label=story_location or _seeded_clock.get("location"),
            initial_snapshot=initial_snapshot,
        )
    else:
        _timeline_service.create_timeline(
            session,
            world_id=effective_world_id,
            kind="chat",
            chat_id=chat.id,
            name=chat.name,
            start_day=resolved_start_day
            or (_seeded_clock.get("day") if isinstance(_seeded_clock.get("day"), int) else None),
            start_phase=_explicit_phase or _effective_phase,
            start_tick=resolved_start_tick,
            start_location_id=location_id,
            start_location_label=story_location or _seeded_clock.get("location"),
            initial_snapshot=initial_snapshot,
        )
    _timeline_service.stamp_play(_timeline_service.timeline_for_chat(session, chat))
    session.commit()
    session.refresh(chat)

    # Inject the opening message: explicit override > scenario opening_message > character first_mes.
    _scen_opening = None
    if chat.scenario_id and not req.override_greeting and not anchor_commit:
        from core.entities import Scenario as _ScenarioModel

        _scen_row = session.get(_ScenarioModel, chat.scenario_id)
        if _scen_row and (_scen_row.opening_message or "").strip():
            _scen_opening = _scen_row.opening_message.strip()
    if req.override_greeting or (not anchor_commit and (chat.character_id or _scen_opening)):
        character = character_repo.get(chat.character_id) if chat.character_id else None
        raw_mes = req.override_greeting or _scen_opening or (character.first_mes if character else None)
        if raw_mes:
            first_mes = substitute_tavern_vars(
                raw_mes,
                char=(character.name if character else "") or "",
                user=chat.persona_name or "User",
                persona_description=chat.persona_description or "",
                original=(character.description if character else "") or "",
            )
            from services.world_knowledge import scene_audience

            speaker = (
                character
                if character and getattr(character, "presence_kind", None) in (None, "person", "entity")
                else None
            )
            audience = scene_audience(chat.state_snapshot or {})
            if speaker and "scene_character_ids" not in (chat.state_snapshot or {}):
                audience.append("character:" + speaker.id)
            opening = Message(
                chat_id=chat.id,
                role=MessageRole.CHAR if speaker else MessageRole.SYSTEM,
                kind=MessageKind.CHAR if speaker else MessageKind.NARRATOR,
                character_id=speaker.id if speaker else None,
                message_metadata={"audience": audience, "opening": True},
                content=first_mes,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
            session.add(opening)
            session.commit()
            session.refresh(chat)

    return chat


@router.get("/{chat_id}", response_model=Chat)
def get_chat(chat_id: str, session: Session = Depends(get_session), chat_repo: ChatRepository = Depends(get_chat_repo)):
    from services.owner_moments import resolved_owner

    return resolved_owner(session, get_or_404(chat_repo.get(chat_id), "Chat", chat_id))


@router.delete("/{chat_id}")
def delete_chat(
    chat_id: str, session: Session = Depends(get_session), chat_repo: ChatRepository = Depends(get_chat_repo)
):
    chat = get_or_404(chat_repo.get(chat_id), "Chat", chat_id)
    # Deletes the messages first, as a direct SQL DELETE plus a flush, so the
    # FK constraint is satisfied before the chat row goes: the ORM unit of work
    # can reorder `session.delete()` calls and issue the chat DELETE ahead of the
    # message DELETEs, which `messages_chat_id_fkey` then rejects. It also drops
    # the world-graph node, which the route's own copy of this never could.
    return delete_entity(session, chat, kind="chat", label="Chat")


@router.get("/{chat_id}/messages", response_model=list[Message])
def list_messages(
    chat_id: str,
    branch_id: str | None = None,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    q: str | None = Query(None, max_length=MAX_SEARCH_LENGTH),
    tail: bool = False,
    view: Literal["play", "director"] = "director",
):
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    if limit < 1 or limit > 1000:
        raise ValidationError("limit must be between 1 and 1000")
    if offset < 0:
        raise ValidationError("offset must be non-negative")
    rows = history_at_head(
        session,
        chat,
        branch_id=branch_id,
        viewer="director" if view == "director" else "persona",
        limit=limit,
        offset=offset,
        tail=tail,
        q=q,
    )
    if view == "director":
        return rows
    # Even a public reply can carry a private speaker prompt, tool traces and old revisions.
    allowed = {
        "entry_mode",
        "prose_pov",
        "visibility",
        "is_cutaway",
        "cutaway_location_label",
        "cutaway_character_names",
        "revisions",
        "opening",
        "source",
        "formatted_clock",
        "authored_by",
        "minutes_elapsed",
        "elapsed_ticks",
        "source_job_id",
        "continuation_of_job_id",
        "timeline_time_jump",
        "fate_roll",
        "chapter_title",
        "chapter_subtitle",
        "auto_phase_crossing",
        "crossed_phase",
    }
    return [
        row.model_copy(
            update={
                "message_metadata": {
                    key: value for key, value in (row.message_metadata or {}).items() if key in allowed
                },
                "tool_calls": None,
            }
        )
        for row in rows
    ]


@router.get("/{chat_id}/system-prompt")
async def get_chat_system_prompt(
    chat_id: str, session: Session = Depends(get_session), chat_repo: ChatRepository = Depends(get_chat_repo)
):
    """Return the assembled system prompt (with per-section breakdown) for this chat."""
    from services.context_builder import estimate_tokens

    # The context builders below are awaited, so this route cannot be a plain
    # `def` — but everything they need is read up front, in a worker thread.
    chat, past_messages, characters = await asyncio.to_thread(_chat_context_prep_sync, session, chat_repo, chat_id)

    # One assembly through the unified context builder (skip CPU reranker on
    # read-only system-prompt preview so it never contends with active turns).
    system_prompt, context, sections = await asyncio.to_thread(
        build_context,
        session,
        "chat",
        chat,
        past_messages,
        characters=characters,
        skip_reranker=True,
    )

    return {
        "chat_id": chat_id,
        "character_id": chat.character_id,
        "system_prompt": system_prompt or "",
        "has_override": bool(chat.system_prompt_override),
        "has_append": bool(chat.append_system_prompt),
        "message_count": len(context),
        "context_tokens": estimate_tokens("\n".join(m.get("content", "") for m in context)),
        "sections": sections,
    }


@router.get("/{chat_id}/episodes")
def list_chat_episodes(
    chat_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """List compressed rolling episodic summaries (`TimelineEpisode`) for this chat.

    Paginated (audit A-4): episodes grow ~1 per 12 turns forever, so the
    old unbounded dump scaled with chat age. Defaults return the first
    100; `total` lets callers page to the end.
    """
    from sqlalchemy import func

    from core.entities import TimelineEpisode

    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    total = int(
        session.exec(select(func.count(TimelineEpisode.id)).where(TimelineEpisode.chat_id == chat_id)).one() or 0
    )
    episodes = list(
        session.exec(
            select(TimelineEpisode)
            .where(TimelineEpisode.chat_id == chat_id)
            .order_by(TimelineEpisode.turn_start.asc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return {
        "chat_id": chat_id,
        "episodes": [ep.model_dump() for ep in episodes],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.post("/{chat_id}/compress-episodes")
async def compress_chat_episodes(
    chat_id: str,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Manually trigger Rolling Episodic Memory compression on the oldest unsummarized turns."""
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    from services.episodic_memory_service import compress_chat_episodes_if_needed

    return await compress_chat_episodes_if_needed(session, chat_id, force=True)


@router.patch("/{chat_id}", response_model=Chat)
def update_chat(
    chat_id: str,
    data: UpdateChatRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    location_repo: LocationRepository = Depends(get_location_repo),
):
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    update_fields = data.model_dump(exclude_unset=True)
    # NOT NULL columns accept an explicit null from a client that meant "leave
    # alone", and writing None raises an IntegrityError that leaves the session
    # poisoned. This used to name two columns by hand; the rest (`name`,
    # `allow_narration`, `allow_image_generation`, `idle_sim_enabled`,
    # `scene_graph_enabled`, `additional_character_ids`…) 500'd on the same
    # input. Derive the set from the table so a new NOT NULL column is covered.
    non_null_columns = {column.name for column in Chat.__table__.columns if not column.nullable}
    for _field in [field for field, value in update_fields.items() if value is None and field in non_null_columns]:
        update_fields.pop(_field, None)
    # Validate the group roster: every id must resolve, and the primary
    # character must not also sit in it. A dangling id here is not a rendering
    # problem, it silently drops that speaker from the prompt context, so the
    # failure would surface as "the character I added just never replies".
    if "additional_character_ids" in update_fields and update_fields["additional_character_ids"] is not None:
        roster = [cid for cid in update_fields["additional_character_ids"] if cid]
        for cid in roster:
            if not session.get(Character, cid):
                raise NotFoundError("Character", cid)
        effective_primary = update_fields.get("character_id", chat.character_id)
        promoted_primary, promoted_roster = _promote_primary_if_missing(effective_primary, roster)
        if not effective_primary and promoted_primary:
            for cid in promoted_roster:
                if not session.get(Character, cid):
                    raise NotFoundError("Character", cid)
            if promoted_primary in promoted_roster:
                raise ValidationError(
                    "The primary character is already the speaker; it does not need to be in the group roster"
                )
            update_fields["character_id"] = promoted_primary
            roster = promoted_roster
        elif effective_primary and effective_primary in roster:
            raise ValidationError(
                "The primary character is already the speaker; it does not need to be in the group roster"
            )
        update_fields["additional_character_ids"] = list(dict.fromkeys(roster))
    elif "character_id" in update_fields and not update_fields["character_id"]:
        # Standalone primary clear (Cast select sends `{character_id: null}`
        # alone): promote from the effective roster instead of recreating
        # the null-primary state the roster branch prevents.
        effective_roster = [
            cid for cid in (update_fields.get("additional_character_ids") or chat.additional_character_ids or []) if cid
        ]
        promoted_primary, promoted_roster = _promote_primary_if_missing(None, effective_roster)
        if promoted_primary:
            update_fields["character_id"] = promoted_primary
            update_fields["additional_character_ids"] = list(dict.fromkeys(promoted_roster))
    if "play_mode" in update_fields and update_fields["play_mode"] not in ("live", "narrative"):
        raise ValidationError("play_mode must be 'live' or 'narrative'")
    if "persona_name" in update_fields and update_fields["persona_name"] is not None:
        from services.chat_utils import is_placeholder_persona_name

        if is_placeholder_persona_name(update_fields["persona_name"]):
            update_fields["persona_name"] = "Traveler"
    # Validate location_id if provided
    if "location_id" in update_fields and update_fields["location_id"] is not None:
        location = location_repo.get(update_fields["location_id"])
        if not location:
            raise NotFoundError("Location", update_fields["location_id"])
    # Validate tts_voice_id if provided
    if "tts_voice_id" in update_fields and update_fields["tts_voice_id"] is not None:
        from core.entities import VoiceModel

        voice = session.get(VoiceModel, update_fields["tts_voice_id"])
        if not voice:
            raise NotFoundError("VoiceModel", update_fields["tts_voice_id"])
    # Validate persona_id if provided (null clears the library link)
    if "persona_id" in update_fields and update_fields["persona_id"] is not None:
        persona = session.get(Persona, update_fields["persona_id"])
        if not persona:
            raise NotFoundError("Persona", update_fields["persona_id"])
    if "scenario_id" in update_fields:
        scen_id = (update_fields["scenario_id"] or "").strip() or None
        if scen_id is not None and not session.get(Scenario, scen_id):
            raise NotFoundError("Scenario", scen_id)
        update_fields["scenario_id"] = scen_id
    # An explicit empty string detaches; an unknown id is a 404 rather than a
    # silent drop, so a typo is visible instead of leaving a chat that looks
    # owned and is not. `_UNSET` rather than `None` because `None` is also the
    # answer to "detach" — conflating the two would unlink every world's chat
    # on any unrelated PATCH.
    requested_world_id: str | None | object = _WORLD_ID_UNSET
    if "world_id" in update_fields:
        requested_world_id = (update_fields.pop("world_id") or "").strip() or None
        require_world(session, requested_world_id)
    # World is mandatory: an explicit null/empty now resolves to the shared
    # bucket instead of detaching to a null world.
    if requested_world_id is not _WORLD_ID_UNSET and not requested_world_id:
        requested_world_id = resolve_world_or_bucket(session, None)
    _effective_world_id = requested_world_id if requested_world_id is not _WORLD_ID_UNSET else chat.world_id
    if _effective_world_id:
        # Gate whatever this PATCH attaches, and — when the world itself is
        # changing — everything already attached.
        _world_changing = requested_world_id is not _WORLD_ID_UNSET and requested_world_id != chat.world_id
        _to_gate: list[tuple[object, str]] = []
        if _world_changing or "location_id" in update_fields:
            _loc_id = update_fields.get("location_id", chat.location_id)
            if _loc_id:
                _loc = location_repo.get(_loc_id)
                if _loc:
                    _to_gate.append((_loc, "Location"))
        if _world_changing or "scenario_id" in update_fields:
            _scen_id = update_fields.get("scenario_id", chat.scenario_id)
            if _scen_id:
                _scen = session.get(Scenario, _scen_id)
                if _scen:
                    _to_gate.append((_scen, "Scenario"))
        if _world_changing or "tts_voice_id" in update_fields:
            _voice_id = update_fields.get("tts_voice_id", chat.tts_voice_id)
            if _voice_id:
                from core.entities import VoiceModel as _VoiceModel

                _voice = session.get(_VoiceModel, _voice_id)
                if _voice:
                    _to_gate.append((_voice, "Voice"))
        if _world_changing or "persona_id" in update_fields:
            _persona_id = update_fields.get("persona_id", chat.persona_id)
            if _persona_id:
                _persona = session.get(Persona, _persona_id)
                if _persona:
                    _to_gate.append((_persona, "Persona"))
        if _world_changing or "character_id" in update_fields or "additional_character_ids" in update_fields:
            _char_ids = []
            _primary = update_fields.get("character_id", chat.character_id)
            if _primary:
                _char_ids.append(_primary)
            _char_ids.extend(update_fields.get("additional_character_ids") or chat.additional_character_ids or [])
            for _cid in _char_ids:
                _char = session.get(Character, _cid)
                if _char:
                    _to_gate.append((_char, "Character"))
        if _world_changing or "active_lorebook_ids" in update_fields:
            for _bid in update_fields.get("active_lorebook_ids", chat.active_lorebook_ids or []):
                _book = session.get(Lorebook, _bid)
                if _book:
                    _to_gate.append((_book, "Lorebook"))
        for _entity, _kind in _to_gate:
            assert_world_compatible(session, _entity, _effective_world_id, kind=_kind)
        if _to_gate and not _world_changing and chat.timeline_id:
            from services.world_architect.additions import require_adopted
            from services.owner_moments import resolved_owner

            require_adopted(session, chat.world_id, resolved_owner(session, chat).state_snapshot, update_fields)
    # Author's-note depth sanity: 0 pins the note to the very end
    if "authors_note_depth" in update_fields and update_fields["authors_note_depth"] is not None:
        if update_fields["authors_note_depth"] < 0 or update_fields["authors_note_depth"] > 100:
            raise ValidationError("authors_note_depth must be between 0 and 100")
    # A per-chat context budget is a *paid prompt size*. The global setting is
    # range-checked (config.py `_validate_config`, 1024–32768) but this per-chat
    # override bypassed that check entirely and was returned verbatim by
    # `resolve_context_tokens`, so one PATCH could set it to 10**7 and every
    # subsequent send would carry the full 200-message window plus the full
    # system block. Bounds differ by design: the global fallback feeds models
    # of unknown window, a per-chat override is pinned to a named model
    # (which may legitimately declare a 1M-token window).
    if "max_context_tokens" in update_fields and update_fields["max_context_tokens"] is not None:
        _tokens = update_fields["max_context_tokens"]
        if _tokens < 1024 or _tokens > 2000000:
            raise ValidationError("max_context_tokens must be between 1024 and 2000000")
    if "llm_provider_id" in update_fields or "llm_fallback_targets" in update_fields:
        from services.llm_config import normalize_fallback_targets, validate_llm_provider

        try:
            validate_llm_provider(session, update_fields.get("llm_provider_id", chat.llm_provider_id))
            for entry in update_fields.get("llm_fallback_targets") or []:
                validate_llm_provider(session, (entry or {}).get("provider_id"))
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        if "llm_fallback_targets" in update_fields:
            update_fields["llm_fallback_targets"] = normalize_fallback_targets(update_fields["llm_fallback_targets"])
    if "director_mode" in update_fields and update_fields["director_mode"]:
        # Mirror into the snapshot: the pipeline/updater read director_mode
        # from state_snapshot, so the column and the snapshot must not drift.
        # snapshot_copy, not dict(): a shallow copy shares nested dicts
        # (world_clock, …) with the ORM's loaded value, so the new dict
        # compares equal on flush and the write is silently lost. When the
        # client supplied its own state_snapshot in the same PATCH it is
        # the base (discarding it would lose client state); the mirror is
        # applied on top either way. Restored 2026-12-14 (audit B-1).
        from services.updater_service import snapshot_copy

        if isinstance(update_fields.get("state_snapshot"), dict):
            _snapshot = snapshot_copy(update_fields["state_snapshot"])
        else:
            _snapshot = snapshot_copy(chat.state_snapshot)
        _snapshot["director_mode"] = update_fields["director_mode"]
        update_fields["state_snapshot"] = _snapshot
    from services.owner_moments import stage_editor_change

    lived_updates = {key: val for key, val in update_fields.items() if key in data.model_fields_set}
    changed_state = {}
    if "story_time" in update_fields and update_fields["story_time"] != chat.story_time:
        changed_state["time"] = update_fields["story_time"]
        changed_state["old_time"] = chat.story_time
    if "story_location" in update_fields and update_fields["story_location"] != chat.story_location:
        changed_state["location"] = update_fields["story_location"]
        changed_state["old_location"] = chat.story_location
    if "location_id" in update_fields and update_fields["location_id"] != chat.location_id:
        changed_state["location_id"] = update_fields["location_id"]
        changed_state["old_location_id"] = chat.location_id
    for key, value in update_fields.items():
        setattr(chat, key, value)
    if requested_world_id is not _WORLD_ID_UNSET:
        link_to_world(session, chat, requested_world_id)
        # Keep the timeline's world mirror in step: timeline surfaces read
        # Timeline.world_id, so a host move that skipped it left the spine
        # rendering against the old world's calendar.
        from services import timeline_service as _ts

        _tl = _ts.timeline_for_chat(session, chat)
        if _tl is not None and _tl.world_id != requested_world_id:
            link_to_world(session, _tl, requested_world_id)
    chat.updated_at = datetime.now(timezone.utc)
    session.add(chat)
    stage_editor_change(session, chat, lived_updates)
    if changed_state:
        if changed_state.get("location_id") and chat.story_location:
            changed_state["location"] = chat.story_location
        insert_world_state_marker(session, chat_id, changed_state, branch_id=chat.active_branch_id, commit=False)
    session.commit()
    session.refresh(chat)
    return chat


# ---------------------------------------------------------------------------
# Model resolution.
#
# `_model_for_kind` calls `resolve_llm_target` directly, so a route file never
# names the resolver's internals.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Helper: resolve effective context window for a chat
# ---------------------------------------------------------------------------
from services.chat_utils import resolve_context_tokens as _resolve_context_tokens


def _delete_message_sync(session: Session, chat_id: str, message_id: str) -> None:
    """Delete one committed message row by id (send-failure compensation)."""
    session.execute(delete(Message).where(Message.id == message_id, Message.chat_id == chat_id))
    session.commit()


def _default_actor() -> dict[str, Any]:
    """Character-actor fallback matching `_resolve_actor_agent` defaults."""
    return {
        "slug": "character",
        "variant_slug": None,
        "resolved": None,
        "prompt": None,
        "is_character": True,
    }


def _fallback_context(messages: list[Message]) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Minimal context when `build_context` fails after the user commit."""
    context = [
        {"role": m.role.value if hasattr(m.role, "value") else str(m.role), "content": m.content} for m in messages
    ]
    return "", context, []


def _add_message_prep_sync(
    session: Session,
    chat_repo: ChatRepository,
    message_repo: MessageRepository,
    chat_id: str,
    request: SendMessageRequest,
) -> tuple[Message, str, Chat, list[Message], dict | None]:
    """Persist a user message and assemble the context its reply would use.

    Synchronous on purpose: the reply job is awaited, so the route cannot be a
    plain `def` and these writes would otherwise land on the event loop. The
    context is only assembled for a message that will actually get a reply,
    matching what the route used to fetch inline. The new id is returned
    separately because creating the reply job commits, which expires `message`.
    """
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    # The thread this send belongs to. An explicit request branch wins;
    # otherwise a forked chat continues on its copied prefix's thread
    # (`chat.active_branch_id`), so the new message, the context read and the
    # reply-job metadata all land on one thread instead of splitting the
    # fork between the NULL thread and the copies' branch.
    effective_branch = request.branch_id or getattr(chat, "active_branch_id", None)

    if (
        request.branch_id
        and not session.exec(
            select(Message.id).where(Message.chat_id == chat_id, Message.branch_id == request.branch_id).limit(1)
        ).first()
    ):
        # A branch id from another chat, or one that was never created, would
        # write the message into a thread no read path can reach and the reply it
        # triggers would never be shown. Refuse instead of orphaning it.
        raise NotFoundError("Message branch", request.branch_id)

    # Send-time lorebook override: same border as persisted attachments.
    # An unknown id is a 404 (checked, not silently skipped) and a foreign
    # book without a grant is refused before anything is persisted.
    for _book_id in request.lorebook_ids or []:
        _book = session.get(Lorebook, _book_id)
        if _book is None:
            raise NotFoundError("Lorebook", _book_id)
        assert_world_compatible(session, _book, chat.world_id, kind="Lorebook")

    if request.image_path:
        output_root = os.path.realpath(settings.output_dir)
        image_candidate = os.path.realpath(
            request.image_path
            if os.path.isabs(request.image_path)
            else os.path.join(output_root, request.image_path.lstrip("/\\"))
        )
        if os.path.commonpath([image_candidate, output_root]) != output_root:
            raise ValidationError("Image path is outside the output directory")

    # Validated BEFORE the write, not after it. This used to be checked in the
    # route, after `session.commit()` had already persisted the user message —
    # so asking for narration on a chat that has it disabled returned a failure
    # *and* left the message behind. The frontend reads the error as "send
    # failed" and the user sends it again.
    if request.narrate and request.role == MessageRole.USER and not request.no_reply:
        if not chat.allow_narration:
            raise ValidationError("Narration is disabled for this chat")

    # Persistence guard (defense in depth behind the model's 422 validator):
    # a blank send must never persist a user row or burn a reply job. An
    # attached image is the legitimate blank-content send.
    if not (isinstance(request.content, str) and request.content.strip()) and not (
        isinstance(request.image_path, str) and request.image_path.strip()
    ):
        raise ValidationError("Message content must not be blank", field="content")

    from services import timeline_service as ts
    from services.play_guard import claim_player, play_origin
    from services.scene_rules import activate_scene
    from services.world_architect.additions import catalog_at, revision_of
    from services.world_knowledge import scene_audience

    tl = ts.timeline_for_chat(session, chat)
    audience = ["persona"]
    if tl is not None:
        moment = ts.resolve_moment(session, tl)
        raw = moment["snapshot"]
        catalog = catalog_at(session, tl.world_id, revision_of(raw), kinds=("character", "location", "lorebook"))
        scene = activate_scene(raw, catalog)
        for book_id in request.lorebook_ids or []:
            if (
                book_id not in catalog["lorebooks"]
                and getattr(session.get(Lorebook, book_id), "world_id", None) == tl.world_id
            ):
                raise ValidationError("This book is not available in this life.", field="lorebook_ids")
        if request.target_character_id:
            target = catalog["characters"].get(request.target_character_id)
            if not target:
                raise NotFoundError("Character", request.target_character_id)
            if target.id not in scene["scene_character_ids"] and not (
                target.presence_kind == "interface" and target.binding_scope == "user"
            ):
                raise ValidationError("That person is not in the scene.", field="target_character_id")
        audience = scene_audience(scene)
        tl = claim_player(session, tl, moment, play_version=request.play_version)
        if tl.chat_id != chat_id:
            chat = session.get(Chat, tl.chat_id)
            chat_id, effective_branch = chat.id, chat.active_branch_id
        if request.role == MessageRole.USER:
            ts.stamp_play(tl)
    elif chat.character_id:
        audience.append(f"character:{chat.character_id}")
    origin = play_origin(tl, effective_branch)

    # Optional structured Fate / D20 skill check: server-recorded metadata +
    # automatic consequence_thread seeding & tension bump on failures.
    msg_meta: dict = {"audience": audience}
    eff_content = request.content
    if request.role == MessageRole.USER and isinstance(request.fate_roll, dict):
        import secrets as _secrets

        _skill = str(request.fate_roll.get("skill") or "Check").strip()[:40] or "Check"
        try:
            _dc = max(2, min(30, int(request.fate_roll.get("dc") or 13)))
        except (TypeError, ValueError):
            _dc = 13
        _raw_roll = request.fate_roll.get("roll")
        if isinstance(_raw_roll, int) and not isinstance(_raw_roll, bool) and 1 <= _raw_roll <= 20:
            _roll = _raw_roll
        else:
            _roll = _secrets.randbelow(20) + 1
        if _roll == 20:
            _outcome = "Critical Success!"
        elif _roll == 1:
            _outcome = "Critical Failure!"
        elif _roll >= _dc:
            _outcome = "Success!"
        else:
            _outcome = "Failure"
        msg_meta["fate_roll"] = {
            "skill": _skill,
            "roll": _roll,
            "dc": _dc,
            "outcome": _outcome,
        }
        _roll_tag = f"[Fate Check: {_skill} d20={_roll} vs DC {_dc} — {_outcome}]"
        if _roll_tag not in eff_content:
            eff_content = f"{_roll_tag}\n{eff_content}".strip() if eff_content.strip() else _roll_tag

        if _outcome in ("Failure", "Critical Failure!"):
            from services.timeline_state import merge_state_deltas
            from services.updater_service import snapshot_copy

            _snap = snapshot_copy(moment["snapshot"] if tl else chat.state_snapshot)
            _cur_tension = float(_snap.get("scene_tension") or 2.0)
            _bump = 1.2 if _outcome == "Critical Failure!" else 0.6
            _snap["scene_tension"] = round(min(5.0, _cur_tension + _bump), 1)
            _wc = _snap.get("world_clock") or {}
            _loc_label = _wc.get("location") or "current scene"
            _wits = audience
            _severity = "Critically failed" if _outcome == "Critical Failure!" else "Failed"
            _snap = merge_state_deltas(
                _snap,
                {
                    "consequence_threads": [
                        {
                            "id": f"fate_{_skill.lower().replace(' ', '_')[:20]}_d{_wc.get('day') or 1}_r{_roll}",
                            "summary": f"{_severity} {_skill} check (d20={_roll} vs DC {_dc}) at {_loc_label} raised stakes and drew unwanted attention.",
                            "scope": "local",
                            "location": _loc_label,
                            "witnesses": _wits,
                            "audience": audience,
                            "status": "escalating" if _outcome == "Critical Failure!" else "active",
                        }
                    ]
                },
                day=_wc.get("day") if isinstance(_wc.get("day"), int) else None,
                phase=_wc.get("time_of_day") if isinstance(_wc.get("time_of_day"), str) else None,
            )
            chat.state_snapshot = _snap
            chat.updated_at = datetime.now(timezone.utc)
            session.add(chat)

    message = Message(
        chat_id=chat_id,
        role=request.role,
        content=eff_content,
        image_path=request.image_path,
        branch_id=effective_branch,
        message_metadata=msg_meta,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )

    session.add(message)
    if tl and msg_meta.get("fate_roll", {}).get("outcome") in ("Failure", "Critical Failure!"):
        from services.turn_store import stage_moment
        from services.scene_rules import diff, emit

        session.flush()
        events = []
        thread = _snap["consequence_threads"][-1]
        thread["cause_event_id"] = emit(
            events,
            _snap,
            "action",
            thread["summary"],
            actor="persona",
            audience=audience,
            changes=[diff("consequence_threads", thread["id"], None, thread.copy())],
        )
        stage_moment(session, tl, _snap, events, kind="player_action", summary=_roll_tag, message=message)
        origin = play_origin(tl, effective_branch)
    session.commit()
    session.refresh(message)

    past_messages: list[Message] = []
    ctx_overrides: dict | None = None
    if message.role == MessageRole.USER and not request.no_reply:
        context_budget = _resolve_context_tokens(chat, session)
        speaker = request.target_character_id or chat.character_id
        viewer = f"character:{speaker}" if f"character:{speaker}" in audience and not request.narrate else "persona"
        past_messages = history_at_head(
            session,
            chat,
            limit=history_row_limit(context_budget),
            viewer=viewer,
            branch_id=message.branch_id,
            at=message,
        )

        characters = _load_characters_ordered(session, chat.character_id, chat.additional_character_ids or [])

        ctx_overrides = {
            "_play_origin": origin,
            "characters": characters,
            "lorebook_ids": request.lorebook_ids,
            "max_context_tokens": context_budget,
            **({"active_character_id": request.target_character_id} if request.target_character_id else {}),
        }
    return message, message.id, chat, past_messages, ctx_overrides


@router.post("/{chat_id}/messages")
async def add_message(
    chat_id: str,
    request: SendMessageRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    message_repo: MessageRepository = Depends(get_message_repo),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict:
    """Send a message and (unless `no_reply`) dispatch the reply job.

    `Idempotency-Key` is opt-in, matching `POST /api/jobs`. Without it a
    double submit is two user rows and two paid LLM jobs: the client guard
    only covers one tab, since network retries and a second tab both bypass it.
    """
    from infrastructure.request_dedup import deduplicated, make_key

    if idempotency_key and idempotency_key.strip():
        # Concurrent identical sends collapse onto one execution. Key includes
        # the chat and the client-supplied key; the request body is not hashed,
        # because a client that resends the same key means the same thought —
        # and a body-keyed guard would make a legitimately repeated message
        # (a "hello" twice) collapse instead of deduplicating a retry.
        dedup_key = make_key("send_message", chat_id, idempotency_key.strip())
        return await deduplicated(
            dedup_key,
            lambda: _send_message(session, chat_repo, message_repo, chat_id, request),
        )

    return await _send_message(session, chat_repo, message_repo, chat_id, request)


def _resolve_actor_agent(
    session: Session,
    *,
    chat,
    request,
    director_decision_dict: dict[str, Any] | None,
    characters: list | None,
) -> dict[str, Any]:
    """Resolve which agent speaks this turn, and which of its variants.

    Laya's job is to pick the best agent *and* the best prompt for the beat.
    The sub-variant system exists for exactly that — the character agent has
    a "tense" / "tender" / "playful" variant, the narrator has a "combat" /
    "quiet" / "travel" one — and Laya is asked which fits.

    The variant used to be resolved for the autonomous chain and dropped
    everywhere else. `resolve_agent` was called without `variant_slug`, and
    the character branch never resolved an agent profile at all, so six
    seeded variants existed and none of them could change a prompt a user
    would actually see.

    Returns a dict with:
      slug          — the agent profile slug that will speak
      variant_slug  — the variant Laya chose, if any
      resolved      — the `ResolvedAgent`, or None
      prompt        — the variant's prompt, rendered, or None
      is_character  — True when the character agent is speaking
    """
    from services.agent_variants import resolve_agent

    decision = director_decision_dict or {}
    chosen = (decision.get("selected_agent") or "character").strip() or "character"
    if request.narrate:
        chosen = "narrator"

    variant_slug = (decision.get("selected_variant") or "").strip() or None

    # The model scopes that apply to this agent, so a variant written for a
    # different model is not a candidate.
    model_scopes = None
    try:
        from services.llm_config import model_scopes_for_kind
        from services.pipeline_stages import _agent_model_scopes

        per_agent = _agent_model_scopes(session, chat)
        model_scopes = per_agent.get(chosen)
        if model_scopes is None:
            kind = "narrator" if chosen == "narrator" else "chat_reply"
            model_scopes = model_scopes_for_kind(kind, chat.llm_model, session)
    except Exception as exc:
        # The run path resolves these scopes without a guard, so swallowing
        # here printed a preview prompt that could differ from the one that
        # actually runs. Keep the preview working, but leave a trace.
        logger.warning(
            "agent_preview_model_scopes_failed",
            chat_id=getattr(chat, "id", None),
            error=str(exc),
        )
        model_scopes = None

    # A variant slug only applies to the agent it belongs to. When Laya
    # chose the character but the user forced a narration, the character's
    # variant is meaningless for the narrator, and `resolve_agent` falls back
    # to the narrator's active variant rather than misapplying it.
    resolved = resolve_agent(session, chosen, variant_slug=variant_slug, model_scopes=model_scopes)

    char_name = "Character"
    if characters:
        first = characters[0]
        char_name = getattr(first, "name", None) or "Character"

    prompt = None
    if resolved is not None and resolved.prompt_template:
        prompt = render_agent_template(
            resolved.prompt_template,
            character_name=char_name,
            user_name=chat.persona_name or "User",
            story_location=chat.story_location or "",
            story_time=chat.story_time or "",
        )

    return {
        "slug": chosen,
        "variant_slug": resolved.variant_slug if resolved is not None else variant_slug,
        "resolved": resolved,
        "prompt": prompt,
        # The character agent speaks as the character card, so its variant is
        # an OVERLAY on that card. The narrator and a custom agent speak with
        # their own voice, so their variant REPLACES their base prompt.
        "is_character": chosen in ("character", "secondary_character"),
    }


async def _send_message(
    session: Session,
    chat_repo: ChatRepository,
    message_repo: MessageRepository,
    chat_id: str,
    request: SendMessageRequest,
) -> dict:
    # Persisting the message and assembling its context are synchronous session
    # work; the reply job below is awaited, so the route stays `async def` and
    # the reads run in a worker thread.
    message, message_id, chat, past_messages, ctx_overrides = await asyncio.to_thread(
        _add_message_prep_sync, session, chat_repo, message_repo, chat_id, request
    )
    forked_chat_id = chat.id if chat.id != chat_id else None
    chat_id = chat.id

    origin = ctx_overrides.pop("_play_origin", None) if ctx_overrides else None
    job_id = None

    if message.role == MessageRole.USER and not request.no_reply:
        director_decision_dict: dict[str, Any] | None = None
        if getattr(chat, "director_enabled", True) and ctx_overrides is not None:
            try:
                from services.pipeline_runner import run_from

                triage_ctx = await asyncio.wait_for(
                    run_from(
                        "triage",
                        {
                            "session": session,
                            "chat": chat,
                            "chat_id": chat_id,
                            "play_origin": origin,
                            "ctx_overrides": ctx_overrides,
                            "past_messages": past_messages or [],
                            "request": request,
                        },
                    ),
                    timeout=TRIAGE_TIMEOUT_SECONDS,
                )
                director_decision_dict = triage_ctx.get("director_decision_dict")
            except TimeoutError:
                logger.warning("triage_timeout", chat_id=chat_id, timeout=TRIAGE_TIMEOUT_SECONDS)
            except asyncio.CancelledError:
                try:
                    await asyncio.to_thread(_delete_message_sync, session, chat_id, message_id)
                except Exception as cleanup_exc:
                    logger.warning(
                        "send_cancel_cleanup_failed",
                        chat_id=chat_id,
                        message_id=message_id,
                        error=str(cleanup_exc),
                    )
                raise
            except Exception as dir_exc:
                logger.warning("send_message_director_eval_skipped", chat_id=chat_id, error=str(dir_exc))

        try:
            require_origin(session, origin)
        except ComfyError:
            # The message was committed before the async director triage; a
            # stale origin must not leave it behind without a reply job.
            try:
                await asyncio.to_thread(_delete_message_sync, session, chat_id, message_id)
            except Exception as cleanup_exc:
                logger.warning(
                    "send_stale_origin_cleanup_failed",
                    chat_id=chat_id,
                    message_id=message_id,
                    error=str(cleanup_exc),
                )
            raise
        if request.directive and request.directive.strip():
            ctx_overrides["user_directive"] = request.directive.strip()

        # Resolve the voice and the knowledge boundary from the same occurrence.
        # A card on the roster is not necessarily present (a bound device is a
        # narrator interface, not an observer).
        speaker_id = ctx_overrides.get("active_character_id") or chat.character_id
        audience = (message.message_metadata or {}).get("audience") or []
        if origin and f"character:{speaker_id}" not in audience:
            speaker_id = None
            ctx_overrides["active_character_id"] = None
            ctx_overrides["viewer"] = "persona"
        elif speaker_id:
            ctx_overrides["characters"] = sorted(
                ctx_overrides.get("characters") or [], key=lambda c: c.id != speaker_id
            )
        # Resolve the agent and Laya's chosen variant BEFORE the context is
        # assembled: the character variant is an overlay on the character
        # card, so it has to be part of the context build rather than
        # patched onto the finished prompt.
        try:
            actor = _resolve_actor_agent(
                session,
                chat=chat,
                request=request,
                director_decision_dict=director_decision_dict,
                characters=ctx_overrides.get("characters"),
            )
        except asyncio.CancelledError:
            try:
                await asyncio.to_thread(_delete_message_sync, session, chat_id, message_id)
            except Exception as cleanup_exc:
                logger.warning(
                    "send_cancel_cleanup_failed",
                    chat_id=chat_id,
                    message_id=message_id,
                    error=str(cleanup_exc),
                )
            raise
        except Exception as actor_exc:
            logger.warning("send_actor_resolve_failed", chat_id=chat_id, error=str(actor_exc))
            actor = _default_actor()
        chosen_agent_slug = actor["slug"]
        resolved_agent = actor["resolved"]
        selected_variant = actor["variant_slug"]
        actor_prompt = actor["prompt"]
        if actor["is_character"] and actor_prompt:
            ctx_overrides["agent_variant_prompt"] = actor_prompt

        if request.narrate or chosen_agent_slug == "narrator":
            ctx_overrides["active_character_id"] = None
            ctx_overrides["viewer"] = "persona"
            speaker_id = None
            past_messages = await asyncio.to_thread(
                history_at_head,
                session,
                chat,
                branch_id=message.branch_id,
                viewer="persona",
                limit=MAX_CONTEXT_MESSAGES,
                at=message,
            )
        context_trace: dict[str, Any] = {}
        try:
            system_prompt, context, _sections = await asyncio.to_thread(
                build_context,
                session,
                "chat",
                chat,
                past_messages,
                trace_out=context_trace,
                **ctx_overrides,
            )
        except asyncio.CancelledError:
            try:
                await asyncio.to_thread(_delete_message_sync, session, chat_id, message_id)
            except Exception as cleanup_exc:
                logger.warning(
                    "send_cancel_cleanup_failed",
                    chat_id=chat_id,
                    message_id=message_id,
                    error=str(cleanup_exc),
                )
            raise
        except Exception as context_exc:
            logger.warning("send_context_build_failed", chat_id=chat_id, error=str(context_exc))
            system_prompt, context, _sections = _fallback_context(past_messages or [])
        if request.directive and request.directive.strip():
            context_trace["user_directive"] = request.directive.strip()
        if director_decision_dict is not None:
            context_trace["director_decision"] = director_decision_dict
            context_trace["selected_agent"] = director_decision_dict.get("selected_agent", "character")
        if selected_variant:
            context_trace["selected_variant"] = selected_variant

        try:
            if request.narrate or chosen_agent_slug == "narrator":
                from config import get_system_prompt_blocks
                from services.orchestrator_service import NARRATOR_SYSTEM_PROMPT

                # The narrator speaks in its own voice, so a variant REPLACES
                # the base prompt rather than overlaying it. The narrator
                # agent profile's variants are seeded ("You are the scene
                # narrator during a moment of action…") and Laya chooses
                # between them; the hardcoded block is only the fallback for
                # a deployment with no narrator profile.
                narrator_prompt = (
                    actor_prompt or (get_system_prompt_blocks() or {}).get("narrator") or NARRATOR_SYSTEM_PROMPT
                )

                workflow, metadata = build_chat_llm_workflow(
                    messages=[
                        {"role": "system", "content": narrator_prompt},
                        *context,
                    ],
                    chat_id=chat_id,
                    character_id=speaker_id,
                    # The character card is the first system message in `messages`.
                    model=_model_for_kind("narrator", None, session, chat=chat),
                    session=session,
                    pin_provider_id=chat.llm_provider_id,
                    pin_fallbacks=chat.llm_fallback_targets,
                    samplers=sampler_overrides(chat),
                    type_="narrator",
                    source="narrator",
                )
                metadata["selected_agent"] = "narrator"
                metadata["agent_slug"] = "narrator"
                metadata["agent_name"] = "Narrator"
                if selected_variant:
                    metadata["agent_variant_slug"] = selected_variant
                    metadata["selected_variant"] = selected_variant
            elif chosen_agent_slug not in ("character", "secondary_character", "user", None):
                # Custom registered agent profile (or an explicit
                # `variant:<slug>` override of one).
                #
                # `resolved_agent` was resolved with Laya's `selected_variant`
                # already applied, so the variant Laya chose is the one that
                # speaks.
                if resolved_agent:
                    custom_agent = resolved_agent.profile
                    custom_prompt = actor_prompt or custom_agent.system_prompt_template
                    workflow, metadata = build_chat_llm_workflow(
                        messages=[
                            {"role": "system", "content": custom_prompt},
                            *context,
                        ],
                        chat_id=chat_id,
                        character_id=speaker_id,
                        # The character card is the first system message in `messages`.
                        model=_model_for_kind(
                            custom_agent.model_target,
                            custom_agent.model_override,
                            session,
                            chat=chat,
                        ),
                        samplers={**sampler_overrides(chat), **resolved_agent.sampler_overrides()},
                        session=session,
                        pin_provider_id=chat.llm_provider_id,
                        pin_fallbacks=chat.llm_fallback_targets,
                        type_="chat_reply",
                        source=custom_agent.slug,
                    )
                    metadata["selected_agent"] = chosen_agent_slug
                    metadata["agent_slug"] = custom_agent.slug
                    metadata["agent_name"] = custom_agent.name
                    metadata["agent_variant_slug"] = resolved_agent.variant_slug
                else:
                    workflow, metadata = build_chat_llm_workflow(
                        messages=context,
                        chat_id=chat_id,
                        character_id=speaker_id,
                        # The character card is the first system message in `messages`.
                        model=_model_for_kind("chat_reply", None, session, chat=chat),
                        samplers=sampler_overrides(chat),
                        session=session,
                        pin_provider_id=chat.llm_provider_id,
                        pin_fallbacks=chat.llm_fallback_targets,
                    )
                    metadata["selected_agent"] = "character"
                    metadata["agent_slug"] = "character"
                    metadata["agent_name"] = "Character"
            else:
                # The character agent speaks as the character card, and Laya's
                # variant is an overlay on that card — so it was already
                # merged into the context by `build_context` above. The card
                # and the overlay are both in `context[0]`.
                workflow, metadata = build_chat_llm_workflow(
                    messages=context,
                    chat_id=chat_id,
                    character_id=speaker_id,
                    # The character card is the first system message in `messages`.
                    model=_model_for_kind("chat_reply", None, session, chat=chat),
                    samplers={
                        **sampler_overrides(chat),
                        **(resolved_agent.sampler_overrides() if resolved_agent else {}),
                    },
                    session=session,
                    pin_provider_id=chat.llm_provider_id,
                    pin_fallbacks=chat.llm_fallback_targets,
                )
                metadata["selected_agent"] = "character"
                metadata["agent_slug"] = "character"
                metadata["agent_name"] = "Character"
                if selected_variant:
                    metadata["agent_variant_slug"] = selected_variant
                    metadata["selected_variant"] = selected_variant

            metadata["play_origin"] = origin
            metadata["audience"] = (message.message_metadata or {}).get("audience", [])
            metadata["user_message_id"] = message_id
            metadata["autonomous_turn_count"] = 1
            _chat_max_auto = getattr(chat, "max_autonomous_turns", None)
            metadata["max_autonomous_turns"] = int(_chat_max_auto) if _chat_max_auto is not None else 0
            metadata["director_autonomy_level"] = getattr(chat, "director_autonomy_level", "balanced") or "balanced"

            # `request.agentic` is accepted for client compatibility but no longer
            # attaches tools: routing, narration, state and illustration are
            # driven by Laya's pipeline (see services/chat_pipeline.py), not by
            # the actor model calling tools.

            if request.generator_checkpoint:
                metadata["generator_checkpoint"] = request.generator_checkpoint

            # The exchange record travels on the job, so the handler that writes
            # the reply can put it on the message row. Kept as one blob rather
            # than spread over the metadata, so it has a single name to look for
            # and cannot be confused with a routing field.
            if context_trace:
                metadata["context_trace"] = context_trace

            if message.branch_id:
                # Carried so the reply lands on the thread the question was asked
                # on. `_handle_chat_reply` is the only writer of CHAR messages and
                # it has no other way to know which fork this answer belongs to —
                # without this the branch shows the question and the answer appears
                # in the original thread, so the fork is still not continuable.
                metadata["branch_id"] = message.branch_id

            require_origin(session, origin)
            job = await submit_llm_job(
                session,
                workflow,
                metadata,
            )
            job_id = job.id

        except asyncio.CancelledError:
            try:
                await asyncio.to_thread(_delete_message_sync, session, chat_id, message_id)
            except Exception as cleanup_exc:
                logger.warning(
                    "send_cancel_cleanup_failed",
                    chat_id=chat_id,
                    message_id=message_id,
                    error=str(cleanup_exc),
                )
            raise
        except ComfyError:
            try:
                await asyncio.to_thread(_delete_message_sync, session, chat_id, message_id)
            except Exception as cleanup_exc:
                logger.warning(
                    "send_compensation_failed",
                    chat_id=chat_id,
                    message_id=message_id,
                    error=str(cleanup_exc),
                )
            raise
        except Exception as e:
            try:
                await asyncio.to_thread(_delete_message_sync, session, chat_id, message_id)
            except Exception as cleanup_exc:
                logger.warning(
                    "send_compensation_failed",
                    chat_id=chat_id,
                    message_id=message_id,
                    error=str(cleanup_exc),
                )
            raise ComfyError(str(e))

    return {
        "user_message_id": message_id,
        "play_version": origin["play_version"] if origin else None,
        "job_id": job_id,
        "director_decision": director_decision_dict
        if (message.role == MessageRole.USER and not request.no_reply)
        else None,
        **({"chat_id": forked_chat_id, "timeline_id": chat.timeline_id} if forked_chat_id else {}),
        "context_trace": context_trace if (message.role == MessageRole.USER and not request.no_reply) else None,
    }


@router.delete("/{chat_id}/messages/{message_id}")
def delete_message(
    chat_id: str,
    message_id: str,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    message = session.get(Message, message_id)
    if not message or message.chat_id != chat_id:
        raise NotFoundError("Message", message_id)

    session.delete(message)
    session.commit()
    return {"message": "Message deleted"}


@router.get("/{chat_id}/jobs")
def list_chat_jobs(
    chat_id: str, session: Session = Depends(get_session), chat_repo: ChatRepository = Depends(get_chat_repo)
):
    """Recent jobs (LLM + image) assigned to this chat, newest first."""

    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    jobs = session.exec(
        select(Job)
        .where(
            # Every status except CANCELLED — the jobs a chat owns, including the
            # ones still moving. Built from the shared sets rather than listed
            # inline, which had already dropped RETRYING.
            Job.status.in_(
                [
                    JobStatus.PENDING,
                    *ACTIVE_JOB_STATUSES,
                    JobStatus.COMPLETED,
                    JobStatus.FAILED,
                ]
            ),
        )
        .where(Job.metadata_["chat_id"].as_string() == chat_id)
        .order_by(Job.created_at.desc())
        .limit(100)
    ).all()

    chat_jobs = []
    for job in jobs:
        meta = job.metadata_ or {}
        workflow = job.workflow or {}
        job_type = meta.get("type") or workflow.get("type") or meta.get("source") or job.task_type
        chat_jobs.append(
            {
                "id": job.id,
                "task_type": job.task_type,
                "type": job_type,
                "status": job.status.value,
                "progress": job.progress,
                "overall_progress": job.overall_progress,
                "message": job.message,
                "error": job.error,
                "provider_id": job.provider_id,
                "created_at": job.created_at.isoformat() if job.created_at else None,
                "completed_at": job.completed_at.isoformat() if job.completed_at else None,
                "agentic": bool(meta.get("agentic")),
                "depth": meta.get("orchestrator_depth"),
                "parent_job_id": meta.get("parent_job_id"),
            }
        )
    return chat_jobs


class EditMessageRequest(BaseModel):
    content: str


class SwipeRequest(BaseModel):
    direction: str  # "left" | "right" | "select"
    index: int | None = None  # used when direction == "select"


class GenerateSwipeRequest(BaseModel):
    directive: str | None = None


@router.post("/{chat_id}/messages/{message_id}/narrate", response_model=dict)
async def narrate_message(
    chat_id: str,
    message_id: str,
    data: NarrateRequest | None = None,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    character_repo: CharacterRepository = Depends(get_character_repo),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """Trigger a TTS job to narrate a specific message.

    `Idempotency-Key` is opt-in, matching `POST /{chat_id}/messages`. Without it
    a double click is two TTS jobs: there is no client-side guard on the
    narrator button, and `_handle_chat_tts` writes the same `audio_path` twice,
    so the second job's cost is invisible in the UI.
    """
    from infrastructure.request_dedup import deduplicated, make_key

    if idempotency_key and idempotency_key.strip():
        # Key includes the message, so narrating a different message is never
        # collapsed into the first, and a replayed request for the same message
        # returns the first job.
        dedup_key = make_key("narrate_message", chat_id, message_id, idempotency_key.strip())
        return await deduplicated(
            dedup_key,
            lambda: _narrate_message(session, chat_repo, character_repo, chat_id, message_id, data),
        )

    return await _narrate_message(session, chat_repo, character_repo, chat_id, message_id, data)


async def _narrate_message(
    session: Session,
    chat_repo: ChatRepository,
    character_repo: CharacterRepository,
    chat_id: str,
    message_id: str,
    data: NarrateRequest | None,
):
    # Voice resolution, the capability guard and the graph build are synchronous
    # session work; the job enqueue below is awaited, so they move to a worker
    # thread.
    message_id, workflow, metadata = await asyncio.to_thread(
        _narrate_message_prep_sync,
        session,
        chat_repo,
        character_repo,
        chat_id,
        message_id,
        data,
    )

    job = await submit_tts_job(
        session,
        workflow,
        metadata,
    )

    return {"message_id": message_id, "job_id": job.id}


def _narrate_message_prep_sync(
    session: Session,
    chat_repo: ChatRepository,
    character_repo: CharacterRepository,
    chat_id: str,
    message_id: str,
    data: NarrateRequest | None,
) -> tuple[str, dict, dict]:
    """Load the message and resolve its voice, then build the TTS workflow.

    Synchronous on purpose: the enqueue is awaited, so the route stays
    `async def` and these queries would otherwise run on the event loop.
    """
    from services.tts_workflow_builder import (
        _require_tts_capable,
        build_voice_speak_workflow,
    )

    # The same guard `voices.py` calls, first, before it reads anything or builds
    # a graph. It runs here rather than in the route body because this function
    # is already the route's off-loop prologue, and the guard is a session query.
    # Fail now with a 400 naming the missing capability, instead of accepting a
    # job that dies inside a container naming a node that is not installed.
    _require_tts_capable(session)

    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    message = session.get(Message, message_id)
    if not message or message.chat_id != chat_id:
        raise NotFoundError("Message", message_id)

    if not message.content:
        # 400, not 500: an empty message is client state reachable from the
        # narrate button, and `ComfyError` maps to 500 and logs at `error`.
        raise ValidationError("Message has no content to narrate")

    # Resolve voice profile: explicit voice_id → chat override → character voice → scenario default → default
    voice_profile = voice_model_id = language = None
    chosen_voice_id = (data.voice_id if data else None) or chat.tts_voice_id
    if chosen_voice_id:
        voice = session.get(VoiceModel, chosen_voice_id)
        if not voice:
            raise NotFoundError("VoiceModel", chosen_voice_id)
        voice_profile = voice.voice_preset or voice.voice_profile or voice.name
        voice_model_id = voice.id
        language = voice.language
    elif chat.character_id:
        char = character_repo.get(chat.character_id)
        voice_profile, voice_model_id, language = resolve_voice_for_character(session, char)
    if not voice_profile:
        _, scenario_voice = resolve_scenario_defaults(session, chat)
        if scenario_voice:
            voice_profile = scenario_voice
    if data and data.language:
        language = data.language

    # `build_tts_workflow` emitted `XTTS_v2` + `SaveAudio` node types that exist
    # in no provider image, and the job went out as `task_type="image"`, so it
    # was routed to a worker that could not build its graph. The dedicated TTS
    # worker is a separate provider capability; the graph comes from the builder
    # that targets it, and the metadata keys are unchanged so
    # `_handle_chat_tts` still selects on `source == "chat_tts"`.
    workflow, metadata = build_voice_speak_workflow(
        message.content,
        voice_profile=voice_profile,
        language=language,
        filename_prefix=f"chat_tts/{chat_id}/{message_id}",
        extra_metadata={
            "chat_id": chat_id,
            "character_id": chat.character_id,
            "voice_model_id": voice_model_id,
            "source": "chat_tts",
            "message_id": message_id,
            # `_handle_narrator` is the only writer of narrator messages; without
            # this a narration of a forked thread is written to the original one,
            # where the user reading the fork never sees it.
            "branch_id": message.branch_id,
        },
    )
    return message.id, workflow, metadata


@router.post("/{chat_id}/messages/{message_id}/swipe", response_model=Message)
def swipe_message(
    chat_id: str,
    message_id: str,
    data: SwipeRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Navigate between alternate replies for a character message.

    Alternates are stored in message_metadata:
      {"alternates": ["text0", "text1", ...], "active_index": 0}

    The message content is always kept in sync with the active alternate.
    Swiping right moves to the next alternate (or wraps), left moves back.
    Selecting by index picks a specific alternate directly.
    """
    message = session.get(Message, message_id)
    if not message or message.chat_id != chat_id:
        raise NotFoundError("Message", message_id)
    if message.role != MessageRole.CHAR:
        raise ValidationError("Only character messages support swipe")

    meta = message.message_metadata or {}
    alternates: list[str] = meta.get("alternates", [message.content])
    if message.content not in alternates:
        alternates.insert(0, message.content)
    active_index: int = meta.get("active_index", 0)
    n = len(alternates)

    if data.direction == "right":
        active_index = (active_index + 1) % n
    elif data.direction == "left":
        active_index = (active_index - 1) % n
    elif data.direction == "select":
        if data.index is None or data.index < 0 or data.index >= n:
            raise ValidationError(f"Invalid index {data.index} (0–{n - 1})")
        active_index = data.index
    else:
        raise ValidationError("direction must be left | right | select")

    message.content = alternates[active_index]
    message.message_metadata = {**meta, "alternates": alternates, "active_index": active_index}
    message.updated_at = datetime.now(timezone.utc)
    session.add(message)
    session.commit()
    session.refresh(message)
    return message


@router.post("/{chat_id}/messages/{message_id}/generate-swipe")
async def generate_swipe(
    chat_id: str,
    message_id: str,
    req: GenerateSwipeRequest | None = None,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
) -> dict:
    # Reading up to CHAT_HISTORY_HARD_CAP messages is synchronous session work
    # and the context build below is awaited, so the reads run in a thread.
    chat, remaining, prev_agentic, ctx_overrides = await asyncio.to_thread(
        _swipe_prep_sync, session, chat_repo, chat_id, message_id
    )

    if req and req.directive and req.directive.strip():
        ctx_overrides["user_directive"] = req.directive.strip()

    origin = capture_origin(session, chat)
    context_trace: dict[str, Any] = {}
    system_prompt, context, _sections = await asyncio.to_thread(
        build_context,
        session,
        "chat",
        chat,
        remaining,
        trace_out=context_trace,
        **ctx_overrides,
    )
    if req and req.directive and req.directive.strip():
        context_trace["user_directive"] = req.directive.strip()

    workflow, metadata = build_chat_llm_workflow(
        messages=context,
        chat_id=chat_id,
        character_id=chat.character_id,
        # The character card is the first system message in `messages`.
        model=_model_for_kind("chat_reply", None, session, chat=chat),
        samplers=sampler_overrides(chat),
        session=session,
        pin_provider_id=chat.llm_provider_id,
        pin_fallbacks=chat.llm_fallback_targets,
        extra_metadata={"is_swipe": True, "target_message_id": message_id},
    )

    # A swipe on a message that was itself agentic must be agentic too.
    #
    # The Laya refactor replaced the old orchestrator entry point with the
    # job-queue path, and in doing so dropped the stamping that told the
    # worker the job was allowed to call tools. The job still ran, and still
    # produced a reply — it just could not call `generate_image`, so a swipe
    # of an illustrated turn came back as text with the illustration silently
    # dropped, and nothing said so.
    #
    # The stamp is what the worker's tool loop keys off
    # (`job_processing.py`: `metadata.get("agentic")` and the depth cap), and
    # the tools themselves are what the model is offered.
    if prev_agentic:
        from services.orchestrator_service import (
            AGENTIC_TOOLS,
            budget_metadata_for,
            filter_agentic_tools,
        )

        workflow["tools"] = filter_agentic_tools(
            AGENTIC_TOOLS,
            allow_image=chat.allow_image_generation,
            allow_narration=chat.allow_narration,
        )
        metadata["agentic"] = True
        metadata["orchestrator_depth"] = 0
        metadata["original_messages"] = context
        metadata["max_agentic_depth"] = chat.max_agentic_depth or 3
        metadata.update(budget_metadata_for(chat))

    # This is a re-generation of a turn the user already has, not a new
    # conversational turn, so it must not trigger memory extraction.
    #
    # The extraction hook fires for every job classified `chat_reply`, and
    # this one is exactly that. `should_extract_memories` counts only USER
    # messages, so a swipe leaves the count unchanged and RE-OPENS the gate —
    # the extractor then runs over a near-identical 20-message window and
    # produces a second copy of the same memories. Deduplication catches the
    # identical case, but a regeneration deletes the messages the window was
    # built from, so the two windows differ and the same fact can come back
    # reworded and slip past an exact match.
    #
    # Suppressing it here is the actual fix; the dedup in
    # `memory_extraction` is the backstop for every other re-run path.
    metadata["suppress_memory_extraction"] = True

    if context_trace:
        metadata["context_trace"] = context_trace

    metadata.update(play_origin=origin, elapsed_ticks=0)
    require_origin(session, origin)
    job = await submit_llm_job(session, workflow, metadata)
    await asyncio.to_thread(session.commit)

    # Agentic chaining happens when the job completes with tool calls
    # (see job_processing.py) — this route only enqueues the job.

    return {"job_id": job.id}


def _swipe_prep_sync(
    session: Session, chat_repo: ChatRepository, chat_id: str, message_id: str
) -> tuple[Chat, list[Message], bool, dict]:
    """Load the swipe target, the history before it and the context kwargs.

    Synchronous on purpose: the context build and the job enqueue are awaited,
    so the route cannot be a plain `def` and these reads would otherwise run on
    the event loop.
    """
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    target_msg = session.get(Message, message_id)
    if not target_msg or target_msg.chat_id != chat_id:
        raise NotFoundError("Message", message_id)
    if target_msg.role != MessageRole.CHAR:
        raise ValidationError("Only character messages can generate swipes")

    # `_branch_scope(target_msg)`, so a swipe on a forked thread is answered from
    # that thread only. Without it this read matched every branch's copies —
    # they share the originals' `chat_id` and `created_at` — and the paid
    # regeneration was conditioned on the conversation duplicated and
    # interleaved. The message read route was already scoped this way; this is
    # the same data on the paid path.
    all_messages = session.exec(
        select(Message)
        .where(
            Message.chat_id == chat_id,
            *_branch_scope(target_msg),
        )
        .order_by(Message.created_at.desc())
        .limit(CHAT_HISTORY_HARD_CAP)
    ).all()
    all_messages.reverse()

    target_index = next((i for i, m in enumerate(all_messages) if m.id == target_msg.id), -1)
    if target_index < 0:
        raise NotFoundError("Message", message_id)

    remaining = all_messages[:target_index]

    characters = _load_characters_ordered(session, chat.character_id, chat.additional_character_ids or [])

    ctx_overrides = {
        "characters": characters,
        "max_context_tokens": _resolve_context_tokens(chat, session),
    }
    # Mirror agentic state
    prev_agentic = target_msg.tool_calls is not None or (target_msg.message_metadata or {}).get("agentic", False)
    return chat, remaining, prev_agentic, ctx_overrides


class PinMessageRequest(BaseModel):
    pinned: bool


@router.patch("/{chat_id}/messages/{message_id}/pin", response_model=Message)
def pin_message(
    chat_id: str,
    message_id: str,
    data: PinMessageRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Toggle the pinned state of a message. Pinned messages survive context pruning."""
    message = session.get(Message, message_id)
    if not message or message.chat_id != chat_id:
        raise NotFoundError("Message", message_id)
    message.pinned = data.pinned
    message.updated_at = datetime.now(timezone.utc)
    session.add(message)
    session.commit()
    session.refresh(message)
    return message


class RollbackRequest(BaseModel):
    message_id: str


class RegenerateRequest(BaseModel):
    message_id: str | None = None
    directive: str | None = None


@router.patch("/{chat_id}/messages/{message_id}", response_model=Message)
def edit_message(
    chat_id: str,
    message_id: str,
    data: EditMessageRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    message = session.get(Message, message_id)
    if not message or message.chat_id != chat_id:
        raise NotFoundError("Message", message_id)
    if message.role not in (MessageRole.USER, MessageRole.CHAR):
        raise ValidationError("Only user and character messages can be edited")
    # Keep the swipe list in step with the text the user can actually see.
    #
    # This assigned `content` and left `message_metadata` alone, so after an edit
    # the displayed text appeared nowhere in `alternates` while `active_index`
    # still pointed at the old entry. Two things then went wrong:
    #
    #   * the next `swipe_message` does `if content not in alternates:
    #     alternates.insert(0, content)` — so the edited text was pushed to the
    #     FRONT, shifting every stored index by one, and "swipe right" landed on
    #     a different reply than the UI implied;
    #   * the ST export wrote `swipe_id=active_index` against that same shifted
    #     list, so a re-import showed the wrong text as active.
    #
    # Editing IN PLACE is the small change: the user asked to change the message
    # they are looking at, and that is the slot `active_index` already names. It
    # also preserves the other alternates, which replacing the list would throw
    # away, and it makes the `content not in alternates` guard a no-op
    # afterwards, so the shift cannot happen.
    meta = dict(message.message_metadata or {})
    alternates: list[str] = list(meta.get("alternates") or [])
    if alternates:
        idx = meta.get("active_index", 0)
        if not isinstance(idx, int) or not 0 <= idx < len(alternates):
            idx = 0
        alternates[idx] = data.content
        message.message_metadata = {
            **meta,
            "alternates": alternates,
            "active_index": idx,
        }
    if message.kind == MessageKind.PROSE:
        from api.routes.world_vault.chronicle import _check_prose_revision

        _check_prose_revision(message, data.content)
    message.content = data.content
    message.updated_at = datetime.now(timezone.utc)
    session.add(message)
    session.commit()
    session.refresh(message)
    return message


def _inflight_chat_job_ids_sync(session: Session, chat_id: str) -> list[str]:
    """The ids of the LLM jobs still in flight for `chat_id`.

    Synchronous on purpose: the caller is `async def` and awaits the cancels
    below, so this query would otherwise run on the event loop.
    """
    from services.agent_simulation import IN_FLIGHT_JOB_STATUSES

    return list(
        session.exec(
            select(Job.id).where(
                Job.task_type == "llm",
                Job.status.in_(IN_FLIGHT_JOB_STATUSES),
                Job.metadata_["chat_id"].as_string() == chat_id,
            )
        ).all()
    )


async def _cancel_inflight_chat_jobs(session: Session, chat_id: str, *, reason: str) -> int:
    """Cancel every LLM job still in flight for `chat_id`. Returns how many.

    The existence check is the one already used by the idle simulator
    (`agent_simulation.py`): `select(Job.id)` with the status set, so it fetches
    ids rather than whole `Job` rows with their `workflow`, `metadata_` and
    `outputs` jsonb. Then the id list is handed to `job_processing.cancel_job`,
    which also signals the provider.

    A job that reached a terminal state between the read and the cancel raises
    `ValidationError` from `cancel_job`. That is the COMMON case for a rollback,
    not an edge case — the reply usually already landed, which is the situation
    the user is rolling back from — so it is swallowed per job. One job failing to
    cancel must not 500 the rollback and leave the conversation half-rewound.
    """
    from services.job_processing import cancel_job as cancel_job_processing
    from services.job_service import JobService

    # The read is off the loop: this is an `async def` and the cancels below
    # are awaited, so the query would otherwise block the event loop.
    in_flight = await asyncio.to_thread(_inflight_chat_job_ids_sync, session, chat_id)
    if not in_flight:
        return 0

    job_service = JobService(session)
    cancelled = 0
    for job_id in in_flight:
        try:
            await cancel_job_processing(job_service=job_service, job_id=job_id, reason=reason)
            cancelled += 1
        except ValidationError:
            # Finished between the read and the cancel. Nothing left to stop.
            continue
        except Exception as exc:
            logger.warning(
                "chat_rollback_job_cancel_failed",
                job_id=job_id,
                chat_id=chat_id,
                error=str(exc),
            )
    if cancelled:
        logger.info("chat_rollback_jobs_cancelled", chat_id=chat_id, cancelled=cancelled)
    return cancelled


def _rollback_prep_sync(session: Session, chat_repo: ChatRepository, chat_id: str, message_id: str | None):
    """Resolve the anchor and delete from it onward. Returns the deleted count.

    Synchronous on purpose, and for the same reason `_regenerate_prep_sync` is:
    the route has to stay `async def` because it awaits
    `_cancel_inflight_chat_jobs`, and every one of these reads is a synchronous
    SQLModel call. Left inline they run on the event loop, and this route issues
    a bulk DELETE against up to CHAT_HISTORY_HARD_CAP (5000) messages plus a
    commit — the single largest blocking span of any route in this file.
    """
    from sqlalchemy import delete

    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    anchor = session.get(Message, message_id)
    if not anchor or anchor.chat_id != chat_id:
        raise NotFoundError("Message", message_id)

    # Clear TimelineCommit.message_id references before deleting messages so
    # PostgreSQL's timeline_commits_message_id_fkey never fails rollback.
    from core.entities import TimelineCommit as _TCModel
    from sqlalchemy import update as _sql_update

    _rb_ids = select(Message.id).where(
        Message.chat_id == chat_id,
        Message.created_at >= anchor.created_at,
        *_branch_scope(anchor),
    )
    session.execute(_sql_update(_TCModel).where(_TCModel.message_id.in_(_rb_ids)).values(message_id=None))

    # Delete at the SQL level — never loads the full chat history into Python.
    result = session.execute(
        delete(Message).where(
            Message.chat_id == chat_id,
            Message.created_at >= anchor.created_at,
            *_branch_scope(anchor),
        )
    )
    deleted = result.rowcount
    session.commit()
    return deleted


@router.post("/{chat_id}/rollback")
async def rollback_chat(
    chat_id: str,
    req: RollbackRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Delete the target message and everything after it (undo mistakes)."""
    # Everything synchronous — the anchor read, the DELETE and the commit — runs
    # in a worker thread, so only the job cancellation below is on the loop.
    deleted = await asyncio.to_thread(_rollback_prep_sync, session, chat_repo, chat_id, req.message_id)

    # Stop any reply that is still in flight AFTER deleting the messages it is
    # replying to.
    #
    # Neither this nor `regenerate_reply` looked at the job table at all. The
    # user hits undo, the messages are deleted, and twenty seconds later the
    # already-paid job completes and `_handle_chat_reply` appends its reply at
    # the tail — content the user just undid, reappearing with nothing to tell
    # it apart from a new reply. For `regenerate_reply` it is worse: two jobs
    # race, and the loser appends a duplicate.
    #
    # Uses `job_processing.cancel_job` rather than `JobService.cancel_job` so
    # the provider is signalled too. An LLM job mid-generation is
    # mid-generation; cancelling only the local record leaves the token spend
    # running on the provider.
    #
    # Ordered AFTER the delete deliberately: cancelling first would leave a
    # window where the in-flight job's handler re-reads the messages it is about
    # to have removed and appends against a tail that still exists. The delete is
    # committed before the cancel is issued, so a reply that lands between the
    # two finds nothing to append to.
    await _cancel_inflight_chat_jobs(session, chat_id, reason="chat rollback")

    def _kept_count() -> int:
        return session.exec(select(func.count(Message.id)).where(Message.chat_id == chat_id)).one()

    kept = await asyncio.to_thread(_kept_count)
    return {"deleted": deleted, "kept": kept}


@router.post("/{chat_id}/regenerate")
async def regenerate_reply(
    chat_id: str,
    req: RegenerateRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
) -> dict:
    """
    Re-run the last user message: delete every message after it, then dispatch
    a fresh reply job mirroring the previous job's agentic settings.

    Context building (embedding + CPU CrossEncoder reranking, ~5s warm) runs
    BEFORE opening the write transaction that nulls `TimelineCommit.message_id`
    and deletes trailing messages, so row locks are held for ~15ms instead of
    seconds and a context-build error never deletes user history.
    """
    (
        chat,
        anchor_key,
        anchor_character_id,
        anchor_branch_id,
        prev_agentic,
        prev_checkpoint,
        remaining,
        ctx_overrides,
    ) = await asyncio.to_thread(_regenerate_prep_sync, session, chat_repo, chat_id, req.message_id)

    if req.directive and req.directive.strip():
        ctx_overrides["user_directive"] = req.directive.strip()

    origin = capture_origin(session, chat)
    context_trace: dict[str, Any] = {}
    system_prompt, context, _sections = await asyncio.to_thread(
        build_context,
        session,
        "chat",
        chat,
        remaining,
        trace_out=context_trace,
        **ctx_overrides,
    )
    if req.directive and req.directive.strip():
        context_trace["user_directive"] = req.directive.strip()

    workflow, metadata = build_chat_llm_workflow(
        messages=context,
        chat_id=chat_id,
        character_id=anchor_character_id or chat.character_id,
        # The character card is the first system message in `messages`.
        model=_model_for_kind("chat_reply", None, session, chat=chat),
        samplers=sampler_overrides(chat),
        session=session,
        pin_provider_id=chat.llm_provider_id,
        pin_fallbacks=chat.llm_fallback_targets,
        extra_metadata={
            "regenerated": True,
            # Same reason as the send path: `_handle_chat_reply` has no other way
            # to know which fork the regenerated answer belongs to.
            "branch_id": anchor_branch_id,
        },
    )
    # This is a re-generation of a turn the user already has, not a new
    # conversational turn, so it must not trigger memory extraction.
    #
    # The extraction hook fires for every job classified `chat_reply`, and
    # this one is exactly that. `should_extract_memories` counts only USER
    # messages, so a swipe leaves the count unchanged and RE-OPENS the gate —
    # the extractor then runs over a near-identical 20-message window and
    # produces a second copy of the same memories. Deduplication catches the
    # identical case, but a regeneration deletes the messages the window was
    # built from, so the two windows differ and the same fact can come back
    # reworded and slip past an exact match.
    #
    # Suppressing it here is the actual fix; the dedup in
    # `memory_extraction` is the backstop for every other re-run path.
    metadata["suppress_memory_extraction"] = True
    if prev_checkpoint:
        metadata["generator_checkpoint"] = prev_checkpoint

    if context_trace:
        metadata["context_trace"] = context_trace

    try:
        require_origin(session, origin)
        if origin:
            from services.play_guard import claim_output
            from services.timeline_service import timeline_for_chat

            tl = timeline_for_chat(session, chat)
            claim_output(session, tl, origin)
            origin = capture_origin(session, chat)
        deleted = await asyncio.to_thread(
            _regenerate_delete_tail_sync,
            session,
            chat_id,
            anchor_key,
            anchor_branch_id,
        )
        # Before the new job is created, or it would cancel itself. Any job
        # answering the now-deleted tail must stop before we append a replacement.
        await _cancel_inflight_chat_jobs(session, chat_id, reason="chat regenerate")
        await asyncio.to_thread(session.commit)
        metadata.update(play_origin=origin, elapsed_ticks=0)
        require_origin(session, origin)
        job = await submit_llm_job(session, workflow, metadata)
    except ComfyError:
        await asyncio.to_thread(session.rollback)
        raise
    except Exception as e:
        await asyncio.to_thread(session.rollback)
        raise ComfyError(str(e))

    return {"job_id": job.id, "removed_messages": deleted}


def _regenerate_delete_tail_sync(
    session: Session,
    chat_id: str,
    anchor_key: tuple[Any, str],
    anchor_branch_id: str | None,
) -> int:
    """Clear TimelineCommit FK pointers and delete trailing messages after `anchor_key`."""
    from core.entities import TimelineCommit as _TCModel
    from sqlalchemy import tuple_, update as _sql_update

    branch_clause = (
        Message.branch_id == anchor_branch_id if anchor_branch_id is not None else Message.branch_id.is_(None)
    )
    _del_ids = select(Message.id).where(
        Message.chat_id == chat_id,
        tuple_(Message.created_at, Message.id) > anchor_key,
        branch_clause,
    )
    session.execute(_sql_update(_TCModel).where(_TCModel.message_id.in_(_del_ids)).values(message_id=None))
    delete_result = session.execute(
        delete(Message).where(
            Message.chat_id == chat_id,
            tuple_(Message.created_at, Message.id) > anchor_key,
            branch_clause,
        )
    )
    return delete_result.rowcount


def _regenerate_prep_sync(
    session: Session, chat_repo: ChatRepository, chat_id: str, message_id: str | None
) -> tuple[Chat, tuple[Any, str], str | None, str | None, bool, object, list[Message], dict]:
    """Read-only prologue for regenerate: resolve anchor, history window, and overrides.

    Kept free of UPDATE/DELETE statements so row locks are never held across
    `build_context`'s embedding and CPU reranker calls.
    """
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    anchor = None
    if message_id:
        anchor = session.get(Message, message_id)
        if not anchor or anchor.chat_id != chat_id:
            raise NotFoundError("Message", message_id)
        if anchor.role != MessageRole.USER:
            # Regenerate on a trailing char/image message (the UI offers it on
            # the last message of any role): re-anchor on the latest USER
            # message at-or-before it in the same branch, so the rebuilt
            # context ends with a user turn instead of an assistant/system
            # tail the provider rejects ("last message must have role=user").
            user_anchor = session.exec(
                select(Message)
                .where(
                    Message.chat_id == chat_id,
                    Message.role == MessageRole.USER,
                    Message.created_at <= anchor.created_at,
                    *_branch_scope(anchor),
                )
                .order_by(Message.created_at.desc(), Message.id.desc())
                .limit(1)
            ).first()
            if user_anchor:
                anchor = user_anchor
    else:
        # Find the most recent user message without scanning full history.
        # `branch_id IS NULL` for the same reason every other read in this file
        # scopes by branch: without it a branch's copy of a user message — same
        # `chat_id`, same `created_at` — can be chosen as the anchor, and the
        # regeneration would then delete the ORIGINAL thread's tail. The request
        # carries no branch, so "the conversation" means the original thread.
        anchor = session.exec(
            select(Message)
            .where(
                Message.chat_id == chat_id,
                Message.role == MessageRole.USER,
                thread_scope(resolve_effective_branch(session, chat_id, None)),
            )
            .order_by(Message.created_at.desc())
            .limit(1)
        ).first()

    if not anchor:
        raise ValidationError("No user message to regenerate")

    from sqlalchemy import tuple_

    anchor_key = (anchor.created_at, anchor.id)

    # Mirror the previous chat_reply job's agentic settings if available.
    prev_agentic = False
    prev_checkpoint = None
    recent_jobs = session.exec(
        select(Job)
        .where(Job.task_type == "llm")
        .where(Job.metadata_["chat_id"].as_string() == chat_id)
        .order_by(Job.created_at.desc())
        .limit(20)
    ).all()
    for job in recent_jobs:
        meta = job.metadata_ or {}
        wf = job.workflow or {}
        if (wf.get("type") or meta.get("type")) == "chat_reply":
            prev_agentic = bool(meta.get("agentic"))
            prev_checkpoint = meta.get("generator_checkpoint")
            break

    # Load only the recent context window (context builder caps to MAX_CONTEXT_MESSAGES).
    recent = session.exec(
        select(Message)
        .where(
            Message.chat_id == chat_id,
            tuple_(Message.created_at, Message.id) <= anchor_key,
            *_branch_scope(anchor),
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(CHAT_HISTORY_HARD_CAP)
    ).all()
    remaining = list(reversed(recent))
    characters = _load_characters_ordered(session, chat.character_id, chat.additional_character_ids or [])

    ctx_overrides = {
        "characters": characters,
        "max_context_tokens": _resolve_context_tokens(chat, session),
    }
    return (
        chat,
        anchor_key,
        getattr(anchor, "character_id", None),
        getattr(anchor, "branch_id", None),
        prev_agentic,
        prev_checkpoint,
        remaining,
        ctx_overrides,
    )


class ImpersonateRequest(BaseModel):
    hint: str = ""  # Optional direction for the impersonation


@router.post("/{chat_id}/impersonate")
async def impersonate(
    chat_id: str,
    req: ImpersonateRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    character_repo: CharacterRepository = Depends(get_character_repo),
) -> dict:
    """Generate a user-voice message and insert it as a USER turn, then trigger the char reply.

    Unlike /suggest (which streams text into the input box), impersonation inserts
    a completed user message directly and immediately fires the character's response.
    The LLM writes *as the user*, not as the character.
    """
    # The prologue (history, character, world-state kwargs) is synchronous
    # session work and the world-state sections below are awaited, so it runs in
    # a worker thread.
    chat, user_name, char_name, ctx_overrides, past_messages = await asyncio.to_thread(
        _impersonate_prep_sync, session, chat_repo, character_repo, chat_id
    )

    # Build world-state context without character identity (same approach as suggest)
    world_context_str = await asyncio.to_thread(
        build_context,
        session,
        "chat",
        chat,
        None,
        sections_only=True,
        **ctx_overrides,
    )

    hint_clause = f" Specifically: {req.hint.strip()}." if req.hint.strip() else ""
    from config import get_system_prompt_blocks

    blocks = get_system_prompt_blocks() or {}
    imp_template = blocks.get("chat_impersonate") or (
        "You are {user}, living inside this world at the current day and place, not an author drafting a protagonist. "
        "Write the ONE message or action {user} would realistically produce next, honoring the persona, the clock, "
        "injuries, debts, and promises already in play.{hint_clause} "
        "Output ONLY the raw message text, no labels, no quotation marks around the whole reply, no narration of anyone else."
    )
    if "{user}" in imp_template or "{char}" in imp_template:
        imp_base = imp_template.format(user=user_name, char=char_name, hint_clause=hint_clause)
    else:
        imp_base = f"{imp_template} (User: {user_name}, Character: {char_name}.{hint_clause})"
    imp_system = imp_base + (f"\n\n{world_context_str}" if world_context_str else "")

    # Swap roles for the impersonation LLM call: char→user, user→assistant
    msg_list = []
    # Mirrored, for the same reason as `suggest_reply`: the model writes as
    # the USER, so a prior user message is `assistant` from its seat and a
    # character message is the `user` it answers.
    speaker_names, speaker_total = speaker_context(past_messages, session)
    for msg in past_messages:
        turn = llm_turn_for(
            msg,
            speaker_names=speaker_names,
            participants=max(speaker_total, 1),
            as_user=True,
        )
        if turn is None:
            continue
        if turn["role"] == "system":
            msg_list.append({"role": "user", "content": f"[{turn['content']}]"})
        else:
            msg_list.append(turn)

    all_msgs = [{"role": "system", "content": imp_system}] + msg_list
    all_msgs = prune_context(all_msgs, _resolve_context_tokens(chat, session))

    try:
        workflow, metadata = build_chat_llm_workflow(
            messages=all_msgs,
            chat_id=chat_id,
            character_id=chat.character_id,
            model=_model_for_kind("suggest_reply", None, session, chat=chat),
            samplers=sampler_overrides(chat),
            session=session,
            pin_provider_id=chat.llm_provider_id,
            pin_fallbacks=chat.llm_fallback_targets,
            type_="suggest_reply",
            source="suggest_reply",
            extra_metadata={
                "hint": req.hint,
                "is_impersonation": True,
                "max_agentic_depth": chat.max_agentic_depth,
            }
            if req.hint
            else {
                "is_impersonation": True,
                "max_agentic_depth": chat.max_agentic_depth,
            },
        )

        imp_job = await submit_llm_job(
            session,
            workflow,
            metadata,
        )
        return {"job_id": imp_job.id}
    except ComfyError:
        raise
    except Exception as e:
        raise ComfyError(str(e))


def _impersonate_prep_sync(
    session: Session,
    chat_repo: ChatRepository,
    character_repo: CharacterRepository,
    chat_id: str,
) -> tuple[Chat, str, str, dict, list[Message]]:
    """Load everything the impersonation prompt is assembled from.

    Synchronous on purpose: the world-state sections and the job enqueue are
    awaited, so the route stays `async def` and these reads would otherwise run
    on the event loop.
    """
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    past_messages = history_at_head(
        session, chat, branch_id=chat.active_branch_id, viewer="persona", limit=MAX_CONTEXT_MESSAGES
    )

    character = character_repo.get(chat.character_id) if chat.character_id else None

    ctx_overrides = {
        "character": None,
        "viewer": "persona",
        "include_roleplay_default": False,
    }
    return (
        chat,
        chat.persona_name or "User",
        character.name if character else "the AI",
        ctx_overrides,
        past_messages,
    )


class SuggestReplyRequest(BaseModel):
    draft: str | None = None


@router.post("/{chat_id}/suggest")
async def suggest_reply(
    chat_id: str,
    req: SuggestReplyRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    character_repo: CharacterRepository = Depends(get_character_repo),
) -> dict:

    # The prologue (history, character, world-state kwargs) is synchronous
    # session work and the world-state sections below are awaited, so it runs in
    # a worker thread.
    chat, user_name, char_name, original, ctx_overrides, past_messages = await asyncio.to_thread(
        _suggest_prep_sync, session, chat_repo, character_repo, chat_id
    )

    from config import get_system_prompt_blocks

    world_context_str = await asyncio.to_thread(
        build_context,
        session,
        "chat",
        chat,
        None,
        sections_only=True,
        **ctx_overrides,
    )

    # Macro inputs shared by both suggest instructions: SillyTavern config
    # prompts may reference {{persona}} / {{original}} as well as {{user}}.
    macro_ctx = {
        "char": char_name,
        "user": user_name,
        "persona_description": chat.persona_description or "",
        "original": original,
    }

    if req.draft and req.draft.strip():
        # Draft provided: Refine the user's draft
        suggest_instruction = (
            "CRITICAL: You are writing as {user}, the human persona living inside this world. "
            "You have written a rough draft of your next message; refine it in place: keep the intent and "
            "every fact the draft commits to, fix the voice so it sounds like {user} in this scene at this hour, "
            "and make it playable. Never long-winded, never narrate anyone else. "
            "Write only the raw text of the final response, no labels, no quotes around the whole reply, no meta-commentary."
        )
        suggest_instruction = substitute_tavern_vars(suggest_instruction, **macro_ctx)
        suggest_system = (
            f"You are {user_name}, the human participant in the following roleplay conversation "
            f"with {char_name}. Your job is to rewrite and improve {user_name}'s rough draft of the next message.\n\n"
            + (f"{world_context_str}\n\n" if world_context_str else "")
            + suggest_instruction
        )
    else:
        # No draft: Auto-suggest from scratch
        suggest_instruction = (get_system_prompt_blocks() or {}).get("suggest_instruction") or (
            "CRITICAL: You are writing as {{user}}, the human persona living inside this world, not an assistant "
            "suggesting lines. Write the ONE next thing {{user}} would most plausibly say or do: short, in-character, "
            "and consequential. Never narrate the scene, never describe anyone else's feelings. "
            "Write only the raw text, no labels, no quotes around the whole reply, no meta-commentary."
        )
        suggest_instruction = substitute_tavern_vars(suggest_instruction, **macro_ctx)
        suggest_system = (
            f"You are {user_name}, the human participant in the following roleplay conversation "
            f"with {char_name}. Your job is to suggest what {user_name} might say or do next.\n\n"
            + (f"{world_context_str}\n\n" if world_context_str else "")
            + suggest_instruction
        )

    # The same turn mapping as the reply path (`llm_turn_for`), mirrored: this
    # job writes as the USER, so a prior user message is `assistant` from the
    # model's seat and a character message is the `user` it answers. This was a
    # fourth copy of the if/elif, and it was the one that had already drifted —
    # it dropped narrator turns entirely while the reply path sent them as
    # `system`.
    msg_list = []
    speaker_names, speaker_total = speaker_context(past_messages, session)
    for msg in past_messages:
        turn = llm_turn_for(
            msg,
            speaker_names=speaker_names,
            participants=max(speaker_total, 1),
            as_user=True,
        )
        if turn is None:
            continue
        # A plain system turn is an instruction, and from the user's seat it
        # belongs on the `user` channel, bracketed, as before.
        if turn["role"] == "system":
            msg_list.append({"role": "user", "content": f"[{turn['content']}]"})
        else:
            msg_list.append(turn)

    # Prune to stay within context budget
    all_msgs = [{"role": "system", "content": suggest_system}] + msg_list

    if req.draft and req.draft.strip():
        all_msgs.append({"role": "user", "content": f"[User's rough draft to refine]:\n{req.draft}"})

    all_msgs = prune_context(all_msgs, _resolve_context_tokens(chat, session))

    try:
        workflow, metadata = build_chat_llm_workflow(
            messages=all_msgs,
            chat_id=chat_id,
            character_id=chat.character_id,
            model=_model_for_kind("suggest_reply", None, session, chat=chat),
            samplers=sampler_overrides(chat),
            session=session,
            pin_provider_id=chat.llm_provider_id,
            pin_fallbacks=chat.llm_fallback_targets,
            type_="suggest_reply",
            extra_metadata={"is_suggestion": True, "max_agentic_depth": chat.max_agentic_depth},
        )

        job = await submit_llm_job(
            session,
            workflow,
            metadata,
        )
        return {"job_id": job.id}

    except ComfyError:
        raise
    except Exception as e:
        raise ComfyError(str(e))


def _suggest_prep_sync(
    session: Session,
    chat_repo: ChatRepository,
    character_repo: CharacterRepository,
    chat_id: str,
) -> tuple[Chat, str, str, str, dict, list[Message]]:
    """Load everything the /suggest prompt is assembled from.

    Synchronous on purpose: the world-state sections and the job enqueue are
    awaited, so the route stays `async def` and these reads would otherwise run
    on the event loop.
    """
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    past_messages = history_at_head(
        session, chat, branch_id=chat.active_branch_id, viewer="persona", limit=MAX_CONTEXT_MESSAGES
    )

    character = None
    if chat.character_id:
        character = character_repo.get(chat.character_id)

    ctx_overrides = {
        "character": None,
        "viewer": "persona",
        "include_roleplay_default": False,
    }
    return (
        chat,
        chat.persona_name or "User",
        character.name if character else "the AI",
        (character.description if character else "") or "",
        ctx_overrides,
        past_messages,
    )


@router.post("/{chat_id}/scene")
async def generate_scene(
    chat_id: str,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    character_repo: CharacterRepository = Depends(get_character_repo),
    message_repo: MessageRepository = Depends(get_message_repo),
):
    # History, character and checkpoint resolution are synchronous session
    # work; only the job enqueue below is awaited, so they run in a thread.
    chat, workflow, metadata = await asyncio.to_thread(
        _scene_job_prep_sync, session, chat_repo, character_repo, message_repo, chat_id
    )

    prompt_job = await submit_llm_job(session, workflow, metadata)

    # The scene LLM job is agentic: it calls the generate_image tool (or, when
    # the model cannot call tools, its plain-text output is chained into an
    # image job by the scene_prompt finalize branch in job_processing.py).
    return {"job_id": prompt_job.id, "status": "queued", "message": "Scene generation started"}


def _scene_job_prep_sync(
    session: Session,
    chat_repo: ChatRepository,
    character_repo: CharacterRepository,
    message_repo: MessageRepository,
    chat_id: str,
) -> tuple[Chat, dict, dict]:
    """Validate the chat and build the scene-prompt job.

    Synchronous on purpose: only the job creation and enqueue are awaited, so
    the route stays `async def` and these reads would otherwise run on the event
    loop.
    """
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    if not chat.allow_image_generation:
        raise ValidationError("Image generation is disabled for this chat")

    # Only the last 10 turns are used, so ask the database for the last 10 rather
    # than loading the whole transcript and slicing it. This was an unbounded
    # `list_by_chat(chat_id)` on a long roleplay.
    past_messages = history_at_head(session, chat, viewer="persona", branch_id=chat.active_branch_id, limit=10)
    if not past_messages:
        raise ValidationError("No messages in chat to base scene on")

    context_text = "\n".join([f"{m.role.value}: {m.content}" for m in past_messages[-10:] if m.content])

    # Resolve checkpoint: character > scenario default > configured default > any installed model
    checkpoint = None
    if chat.character_id:
        character = character_repo.get(chat.character_id)
        if character and character.checkpoint:
            checkpoint = character.checkpoint
    if not checkpoint:
        scenario_ckpt, _ = resolve_scenario_defaults(session, chat)
        checkpoint = scenario_ckpt
    if not checkpoint:
        from services.model_availability_service import ModelAvailabilityService

        checkpoint = ModelAvailabilityService(session).resolve_checkpoint()

    from config import get_system_prompt_blocks

    blocks = get_system_prompt_blocks() or {}
    system_prompt = blocks.get("chat_scene_illustrate") or (
        "You are a visual director translating a roleplay scene into an image prompt. Choose the single most "
        "depictable moment. Compose in order: subjects (appearance, attire, distinguishing features), action and "
        "pose mid-gesture, setting with time of day and weather, light and camera, medium and mood. Write "
        "renderable descriptions, not quality-word stuffing. Output ONLY the prompt text."
    )

    workflow, metadata = build_chat_llm_workflow(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Context:\n{context_text}"},
        ],
        chat_id=chat_id,
        character_id=chat.character_id,
        model=_model_for_kind("chat_reply", None, session, chat=chat),
        samplers=sampler_overrides(chat),
        session=session,
        pin_provider_id=chat.llm_provider_id,
        pin_fallbacks=chat.llm_fallback_targets,
        type_="chat_reply",
        workspace="roleplay",
        source="scene_prompt",
        extra_metadata={
            "scene_checkpoint": checkpoint,
            "generator_checkpoint": checkpoint,
            # Carried through to the image job it spawns so it is filed on the
            # same thread the scene was asked for, not the original one.
            "branch_id": past_messages[0].branch_id if past_messages else None,
        },
    )

    # The scene job is agentic: it is offered the `generate_image` tool, and
    # the worker runs the tool loop when the model calls it.
    #
    # The route's own comment claimed this ("it calls the generate_image
    # tool"), but the stamp that says so and the tools themselves were never
    # attached — the Laya refactor replaced the old orchestrator entry point
    # and took the agentic stamping with it. So the model was never offered
    # the tool, could only answer with a plain-text prompt, and the image
    # job it spawned came from the fallback path. The comment described
    # intent the code did not implement.
    #
    # `metadata.get("agentic")` is what the worker's tool loop keys off
    # (`job_processing.py`).
    from services.orchestrator_service import (
        AGENTIC_TOOLS,
        budget_metadata_for,
        filter_agentic_tools,
    )

    workflow["tools"] = filter_agentic_tools(
        AGENTIC_TOOLS,
        allow_image=chat.allow_image_generation,
        allow_narration=chat.allow_narration,
    )
    metadata["agentic"] = True
    metadata["orchestrator_depth"] = 0
    metadata["max_agentic_depth"] = chat.max_agentic_depth or 3
    metadata.update(budget_metadata_for(chat))

    return chat, workflow, metadata


class ChatIllustrateRequest(BaseModel):
    image_prompt: str = ""
    # The thread the illustration belongs to. A branch's copies share their
    # originals' `chat_id` and `created_at`, so an image message written without
    # it lands in the original thread and the fork the user is reading never
    # shows it. Mirrors `ChatMessageRequest.branch_id`.
    branch_id: str | None = None


def _reject_duplicate_illustration(session: Session, chat_id: str, branch_id: str | None) -> None:
    """Refuse overlapping illustrations for the same chat thread.

    The per-message Illustrate button had no in-flight state, so a click
    during generation queued a second paid image job for the same moment.
    An illustration counts as in flight from enqueue (the scene-prompt LLM
    job, source `scene_prompt`) until its image completes or fails; the
    chained image job carries sources `scene_illustrate`/`chat_image` with
    the chat id in metadata. Scoped to chat + branch, so illustrating
    another thread stays allowed. The active set is small, so the metadata
    match runs in Python rather than a JSON query that differs per dialect.
    """
    rows = session.exec(
        select(Job)
        .where(
            Job.status.in_([JobStatus.PENDING, *ACTIVE_JOB_STATUSES]),
            Job.source.in_(["scene_prompt", "scene_illustrate", "chat_image"]),
        )
        .limit(50)
    ).all()
    for row in rows:
        meta = row.metadata_ or {}
        if meta.get("chat_id") != chat_id:
            continue
        if (meta.get("branch_id") or None) != (branch_id or None):
            continue
        raise ValidationError("An illustration is already in progress for this chat")


@router.post("/{chat_id}/illustrate")
async def illustrate_chat(
    chat_id: str,
    request: ChatIllustrateRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    character_repo: CharacterRepository = Depends(get_character_repo),
    message_repo: MessageRepository = Depends(get_message_repo),
):
    """Illustrate the current chat moment.

    Two paths, by what the caller supplied:

    * An explicit `image_prompt` goes straight to the image model — the
      caller already wrote a prompt.
    * No prompt (the per-message Illustrate button): enqueue the scene-prompt
      LLM job, which synthesises a structured ComfyUI prompt from the recent
      exchange (the `chat_scene_illustrate` block / Illustrator agent) and
      chains it into an image job. Feeding the raw reply prose to the image
      model instead produced comic-page grids with gibberish captions: the
      model rendered the paragraph, stage directions and all.

    Either way the image lands in the chat as a kind=IMAGE message via the
    chat_image event (world_integration_service) and in the roleplay
    workspace.
    """
    if (request.image_prompt or "").strip():
        from services.image_submission import submit_image_job

        character_id, image_prompt, checkpoint, lora_name, branch_id = await asyncio.to_thread(
            _illustrate_prep_sync, session, chat_repo, character_repo, chat_id, request
        )
        _reject_duplicate_illustration(session, chat_id, branch_id)
        job = await submit_image_job(
            session,
            prompt=image_prompt,
            checkpoint=checkpoint,
            lora=lora_name,
            filename_prefix="ChatIllustrate",
            source="chat_image",
            workspace="chat",
            chat_id=chat_id,
            character_id=character_id,
            branch_id=branch_id,
            extra_metadata={"image_context": image_prompt},
        )
        return {"job_id": job.id, "status": "queued", "message": "Illustration started"}

    # Synthesised path: the same scene-prompt job the autonomous director
    # spawns. `_scene_job_prep_sync` validates the chat, resolves the
    # checkpoint, and builds the Illustrator-agent workflow; its completion
    # chains into the image job (scene_prompt finalize branch).
    from services.job_submission_service import submit_llm_job

    _chat, workflow, metadata = await asyncio.to_thread(
        _scene_job_prep_sync, session, chat_repo, character_repo, message_repo, chat_id
    )
    if request.branch_id:
        metadata["branch_id"] = request.branch_id
    _reject_duplicate_illustration(session, chat_id, request.branch_id)
    prompt_job = await submit_llm_job(session, workflow, metadata)
    return {"job_id": prompt_job.id, "status": "queued", "message": "Illustration started"}


def _illustrate_prep_sync(
    session: Session,
    chat_repo: ChatRepository,
    character_repo: CharacterRepository,
    chat_id: str,
    request: ChatIllustrateRequest,
) -> tuple[str | None, str, str, str | None, str | None]:
    """Resolve the image prompt, checkpoint, LoRA and thread for an illustration.

    Synchronous on purpose: the image submission is awaited, so the route stays
    `async def` and these queries would otherwise run on the event loop.
    """
    from services.model_availability_service import ModelAvailabilityService

    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    if not chat.allow_image_generation:
        raise ValidationError("Image generation is disabled for this chat")

    prompt = (request.image_prompt or "").strip()
    last_char = None
    if not prompt:
        last_char = session.exec(
            select(Message)
            .where(
                Message.chat_id == chat_id,
                # Must use the enum, not the lowercase literals: on Postgres
                # messages.role is a native enum stored under its member NAMES
                # (CHAR/USER), so a string-literal IN ('char','user') predicate
                # matched zero rows and this endpoint could never find a
                # fallback prompt.
                Message.role.in_([MessageRole.CHAR, MessageRole.USER]),
                Message.content.is_not(None),
            )
            .order_by(Message.created_at.desc())
            # .first() applies no LIMIT: psycopg2 buffers the whole result set
            # into the process, so this used to transfer and ORM-instantiate
            # every message in the chat, `content` TEXT included, and discard all
            # but the first.
            .limit(1)
        ).first()
        if last_char and last_char.content.strip():
            prompt = last_char.content.strip()
    if not prompt:
        raise ValidationError("No prompt and no character reply to illustrate")

    character = character_repo.get(chat.character_id) if chat.character_id else None

    checkpoint = character.checkpoint if character and character.checkpoint else None
    if not checkpoint:
        scenario_ckpt, _ = resolve_scenario_defaults(session, chat)
        checkpoint = scenario_ckpt
    if not checkpoint:
        checkpoint = ModelAvailabilityService(session).resolve_checkpoint()

    # Explicit branch wins; otherwise the thread the fallback prompt came from.
    # Without this an illustration of a branched message is filed into the
    # original thread.
    branch_id = request.branch_id or (last_char.branch_id if last_char else None)

    return (
        chat.character_id,
        prompt,
        checkpoint,
        character.lora if character and character.lora else None,
        branch_id,
    )


@router.get("/{chat_id}/images")
def list_chat_images(
    chat_id: str, session: Session = Depends(get_session), chat_repo: ChatRepository = Depends(get_chat_repo)
):
    """List all images attached to messages in this chat (workspace gallery)."""
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    rows = session.exec(
        select(Message)
        .where(Message.chat_id == chat_id, Message.image_path.is_not(None))
        .order_by(Message.created_at.desc())
    ).all()
    return [
        {"path": m.image_path, "created_at": m.created_at.isoformat() if m.created_at else None}
        for m in rows
        if m.image_path
    ]


@router.post("/{chat_id}/export-story")
def export_chat_to_story(
    chat_id: str,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    character_repo: CharacterRepository = Depends(get_character_repo),
    story_repo: StoryRepository = Depends(get_story_repo),
):
    """Convert an existing roleplay chat session into a full Story in World Vault."""
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    messages = history_at_head(
        session, chat, branch_id=chat.active_branch_id, viewer="persona", limit=CHAT_HISTORY_HARD_CAP, tail=False
    )

    character = character_repo.get(chat.character_id) if chat.character_id else None
    char_name = character.name if character else "Character"
    user_name = chat.persona_name or "User"

    # Assemble dialogue and narration into story prose
    prose_lines: list[str] = []
    for msg in messages:
        meta = msg.message_metadata or {}
        if meta.get("source") == "world_state":
            loc = meta.get("location")
            tim = meta.get("time")
            if loc or tim:
                prose_lines.append(f"\n*— {' · '.join(filter(None, [loc, tim]))} —*\n")
            continue

        role = msg.role.value if hasattr(msg.role, "value") else str(msg.role)
        content = (msg.content or "").strip()
        if not content:
            continue
        # Strip embedded SillyTavern external markdown image tags (e.g. ![](https://...))
        # so exported story prose stays clean literary text.
        import re as _re

        content = _re.sub(r"!\[[^\]]*\]\([^)]+\)\s*", "", content).strip()
        if not content:
            continue

        if role == "user":
            prose_lines.append(f'**{user_name}:** "{content}"\n')
        elif role == "char":
            speaker = char_name
            if msg.character_id and msg.character_id != chat.character_id:
                other_char = character_repo.get(msg.character_id)
                if other_char:
                    speaker = other_char.name
            prose_lines.append(f'**{speaker}:** "{content}"\n')
        else:
            prose_lines.append(f"*{content}*\n")

    chapter_content = "\n".join(prose_lines).strip()

    char_ids = [chat.character_id] if chat.character_id else []
    for cid in chat.additional_character_ids or []:
        if cid and cid not in char_ids:
            char_ids.append(cid)

    lore_ids = list(chat.active_lorebook_ids or [])
    loc_ids = [chat.location_id] if chat.location_id else []

    # Re-gate the copied references against the chat's world (same rule as
    # story→chat): revocation or a re-home since the chat was written must
    # not silently ride into the new story.
    for _cid in char_ids:
        _member = session.get(Character, _cid)
        if _member is not None:
            assert_world_compatible(session, _member, chat.world_id, kind="Character")
    for _bid in lore_ids:
        _book = session.get(Lorebook, _bid)
        if _book is not None:
            assert_world_compatible(session, _book, chat.world_id, kind="Lorebook")
    for _lid in loc_ids:
        _loc = session.get(Location, _lid)
        if _loc is not None:
            assert_world_compatible(session, _loc, chat.world_id, kind="Location")
    if chat.scenario_id:
        _scen = session.get(Scenario, chat.scenario_id)
        if _scen is not None:
            assert_world_compatible(session, _scen, chat.world_id, kind="Scenario")
    if chat.persona_id:
        _persona = session.get(Persona, chat.persona_id)
        if _persona is not None:
            assert_world_compatible(session, _persona, chat.world_id, kind="Persona")

    story_title = chat.name or f"Story of {char_name}"
    story = Story(
        title=story_title,
        description=f"Story adapted from roleplay chat '{story_title}' with {char_name}.",
        world_id=chat.world_id,
        character_ids=char_ids,
        lorebook_ids=lore_ids,
        location_ids=loc_ids,
        scenario_id=chat.scenario_id,
        llm_model=chat.llm_model,
        persona_id=chat.persona_id,
        persona_name=chat.persona_name,
        persona_description=chat.persona_description,
        state_snapshot=copy.deepcopy(chat.state_snapshot) if isinstance(chat.state_snapshot, dict) else {},
        statekeeper_enabled=True,
        # Provenance: this story came FROM this chat. The other direction
        # (`Chat.story_id`) is set when a chat is started from a story.
        chat_id=chat.id,
    )
    story.created_at = datetime.now(timezone.utc)
    story.updated_at = story.created_at
    link_to_world(session, story, chat.world_id)
    session.add(story)
    session.commit()
    session.refresh(story)

    # Initialise Chapter 1 with the converted prose
    chapter = StoryChapter(
        story_id=story.id,
        chapter_number=1,
        title="Chapter 1: The Encounter",
        content=chapter_content,
    )
    session.add(chapter)
    session.commit()
    session.refresh(story)

    from services.owner_moments import stage_conversion

    stage_conversion(session, chat, story, chapter_id=chapter.id)
    session.commit()
    session.refresh(story)

    return {
        "story_id": story.id,
        "title": story.title,
        "chapter_id": chapter.id,
    }


class TriggerDirectorRequest(BaseModel):
    run_updater: bool = False
    force_updater: bool = False


class PatchStateSnapshotRequest(BaseModel):
    state_snapshot: dict[str, Any] | None = None
    character_mood: str | None = None
    current_activity: str | None = None
    character_outfit: str | None = None
    relationship_status: str | None = None
    relationships: list[dict[str, Any]] | None = None
    character_skills: list[str] | None = None
    user_skills: list[str] | None = None
    wardrobe: list[dict[str, Any]] | None = None
    fate_check_enabled: bool | None = None
    fate_difficulty: str | None = None
    fate_outcome_override: str | None = None
    world_clock: dict[str, Any] | None = None
    crossover_context: str | None = None
    scene_summary: str | None = None
    inventory: list[str] | None = None
    scene_tension: float | None = None
    emotional_tone: str | None = None
    character_expression: str | None = None
    story_location: str | None = None
    story_time: str | None = None


def _director_prep_sync(session: Session, chat_repo: ChatRepository, chat_id: str):
    """Freeze the same scene and input window seen by the manual Director."""
    from services.owner_moments import resolved_owner
    from services.play_guard import capture_origin
    from services.world_architect.additions import scene_catalog
    from services.world_knowledge import visible_snapshot

    row = chat_repo.get(chat_id)
    if not row:
        raise NotFoundError("Chat", chat_id)
    chat = resolved_owner(session, row)
    origin = capture_origin(session, chat)
    catalog = scene_catalog(session, chat.world_id, chat.state_snapshot or {}) if chat.world_id else {"characters": {}}
    character = catalog["characters"].get(chat.character_id)
    recent = history_at_head(session, chat, branch_id=chat.active_branch_id, viewer="persona", limit=8)
    last = recent[-1] if recent else None
    speaker = "user"
    if last and last.kind == MessageKind.NARRATOR:
        speaker = "narrator"
    elif last and last.role == MessageRole.CHAR:
        speaker = "character"
    evidence = {
        "character_name": character.name if character else "Character",
        "user_name": chat.persona_name or "User",
        "story_location": chat.story_location,
        "story_time": chat.story_time,
        "state_snapshot": visible_snapshot(chat.state_snapshot or {}, viewer="persona", catalog=catalog),
        "recent_messages": [{"role": m.role.value, "content": m.content or ""} for m in recent],
        "last_speaker": speaker,
        "has_secondary_character": bool(
            set(chat.additional_character_ids or []) & set((chat.state_snapshot or {}).get("scene_character_ids") or [])
        ),
        "allow_image_generation": bool(chat.allow_image_generation),
        "allow_narration": bool(chat.allow_narration),
    }
    actor_id = chat.character_id
    session.rollback()
    return evidence, origin, actor_id


@router.post("/{chat_id}/director/evaluate")
async def evaluate_chat_director(
    chat_id: str,
    request: TriggerDirectorRequest | None = None,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    job_service: Any = Depends(get_job_service),
):
    """Evaluate the 13-question System 1 Director on this chat and optionally enqueue the Statekeeper."""
    from services.decision_service import DecisionService
    from services.updater_service import (
        enqueue_state_updater_if_needed,
        record_director_decision,
    )

    from services.play_guard import require_origin

    req = request or TriggerDirectorRequest()
    evidence, origin, actor_id = await asyncio.to_thread(_director_prep_sync, session, chat_repo, chat_id)
    decision = await DecisionService(session).evaluate_scene(**evidence)

    def record_if_current():
        if origin:
            # Serialize the telemetry write with player turns without advancing play_version.
            session.get(Timeline, origin["timeline_id"], with_for_update=True, populate_existing=True)
            require_origin(session, origin)
        return record_director_decision(session, chat_id, decision)

    updated_snapshot = await asyncio.to_thread(record_if_current)
    updater_job_id = None
    if req.run_updater or req.force_updater:
        updater_job_id = await enqueue_state_updater_if_needed(
            session,
            chat_id=chat_id,
            character_id=actor_id,
            play_origin=origin,
            commit_id=origin["head_commit_id"] if origin else None,
            decision=decision,
            job_service=job_service,
            force=req.force_updater,
        )

    return {
        "chat_id": chat_id,
        "decision": decision.to_dict(),
        "state_snapshot": updated_snapshot,
        "updater_job_id": updater_job_id,
    }


@router.patch("/{chat_id}/state-snapshot")
def patch_chat_state_snapshot(
    chat_id: str,
    request: PatchStateSnapshotRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Directly update fields inside `Chat.state_snapshot` from the UI Statekeeper panel."""
    from services.updater_service import snapshot_copy

    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    snapshot = snapshot_copy(chat.state_snapshot)
    updates = request.model_dump(exclude_unset=True)
    nested = updates.pop("state_snapshot", None)
    new_loc = updates.pop("story_location", None)
    new_time = updates.pop("story_time", None)
    if isinstance(nested, dict):
        for k, v in nested.items():
            snapshot[k] = v
    for k, v in updates.items():
        snapshot[k] = v
    if new_loc is not None:
        chat.story_location = new_loc
        wc = dict(snapshot.get("world_clock") or {})
        wc["location"] = new_loc
        snapshot["world_clock"] = wc
    if new_time is not None:
        chat.story_time = new_time
        wc = dict(snapshot.get("world_clock") or {})
        wc["time_of_day"] = new_time
        snapshot["world_clock"] = wc
    # Keep the column in sync when the panel writes director_mode into the
    # snapshot (Statekeeper Sensitivity control): `chats.director_mode` is
    # the header's source of truth, the snapshot key is the pipeline's.
    _mode = snapshot.get("director_mode")
    if isinstance(_mode, str) and _mode in DIRECTOR_MODES:
        chat.director_mode = _mode
    snapshot["statekeeper_updated_at"] = datetime.now(timezone.utc).isoformat()

    from services.owner_moments import stage_editor_change

    chat.state_snapshot = snapshot
    chat.updated_at = datetime.now(timezone.utc)
    session.add(chat)
    fields = request.model_dump(exclude_unset=True)
    stage_editor_change(session, chat, {**fields, "state_snapshot": {**(nested or {}), **updates}})
    session.commit()
    session.refresh(chat)
    return {
        "chat_id": chat_id,
        "story_location": chat.story_location,
        "story_time": chat.story_time,
        "state_snapshot": chat.state_snapshot,
    }


@router.get("/{chat_id}/director-traces")
def get_chat_director_traces(
    chat_id: str,
    limit: int = 50,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
):
    """Retrieve recorded Laya System 1 decision traces for a chat session."""
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    from core.entities import DirectorTrace

    stmt = (
        select(DirectorTrace)
        .where(DirectorTrace.chat_id == chat_id)
        .order_by(DirectorTrace.created_at.desc())
        .limit(max(1, min(limit, 200)))
    )
    rows = session.exec(stmt).all()
    return [
        {
            "id": r.id,
            "chat_id": r.chat_id,
            "message_id": r.message_id,
            "job_id": r.job_id,
            "stage": r.stage,
            "turn": r.turn,
            "selected_agent": r.selected_agent,
            "selected_variant": r.selected_variant,
            "decision": r.decision,
            "extra": r.extra,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


class NarrativeBeatRequest(BaseModel):
    play_version: int | None = Field(default=None, ge=0)
    prompt: str = ""
    minutes_advance: int = Field(default=0, ge=0, le=10080)
    target_phase: str | None = None
    run_pulse: bool = False


@router.post("/{chat_id}/narrative-beat")
async def create_narrative_beat(
    chat_id: str,
    req: NarrativeBeatRequest,
    session: Session = Depends(get_session),
    chat_repo: ChatRepository = Depends(get_chat_repo),
    message_repo: MessageRepository = Depends(get_message_repo),
):
    """Advance the SAME World Run timeline in Narrative Mode (literary prose / timeskip / chronicle).

    Optionally advances the world clock and runs a World Pulse first, persists any
    user narrative steering note, and enqueues an async `chat_reply` job rendered
    as a `narrative_beat` on the exact same timeline spine as Live dialogue turns.
    """
    chat = chat_repo.get(chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    from services import timeline_service as _ts
    from services.world_knowledge import scene_audience
    from services.play_guard import claim_player

    tl = _ts.timeline_for_chat(session, chat)
    pulse_result = None
    if tl is not None:
        if req.minutes_advance > 0 or (req.target_phase and req.target_phase.strip()) or req.run_pulse:
            from services.living_world_service import run_world_pulse

            pulse_result = await run_world_pulse(
                session,
                tl,
                minutes_elapsed=req.minutes_advance or (30 if req.run_pulse else 0),
                target_phase=req.target_phase,
                reason="Narrative timeskip",
                play_version=req.play_version,
            )
            chat_id = pulse_result["chat_id"]
            chat = session.get(Chat, chat_id)
        else:
            tl = claim_player(session, tl, _ts.resolve_moment(session, tl), play_version=req.play_version)
            chat_id = tl.chat_id
            chat = session.get(Chat, chat_id)
            _ts.stamp_play(tl)
            session.commit()
    origin = capture_origin(session, chat)
    audience = scene_audience(chat.state_snapshot or {})
    steer_text = (req.prompt or "").strip()
    steer_msg_id: str | None = None
    if steer_text:
        steer_msg = Message(
            chat_id=chat_id,
            branch_id=chat.active_branch_id,
            role=MessageRole.USER,
            kind=MessageKind.NARRATOR,
            content=steer_text,
            message_metadata={"entry_mode": "narrative_steer", "audience": audience},
        )
        session.add(steer_msg)
        session.commit()
        session.refresh(steer_msg)
        steer_msg_id = steer_msg.id

    # Mark run as narrative mode so UI remembers the user's mode
    if getattr(chat, "play_mode", "live") != "narrative":
        chat.play_mode = "narrative"
        chat.updated_at = datetime.now(timezone.utc)
        session.add(chat)
        session.commit()
        session.refresh(chat)

    max_tokens = _resolve_context_tokens(chat, session=session, kind="chat_reply")
    history = history_at_head(
        session, chat, branch_id=chat.active_branch_id, viewer="persona", limit=history_row_limit(max_tokens)
    )
    import config as app_config

    prompt_blocks = app_config.get_system_prompt_blocks() or {}
    narrative_instruction = str(prompt_blocks.get("narrative_beat") or "").strip() or (
        "Write the next stretch of this living timeline in rich narrative prose (Narrative Mode). "
        "Advance events, atmosphere, off-screen ripples, and character reactions on the SAME timeline "
        "that the Live dialogue shares. Honor the current clock, location, active Consequence Threads, "
        "and present cast (Main Cast, Role NPCs, and scene extras). Never invent choices for {{user}}; "
        "end on a playable threshold."
    )
    _snap = chat.state_snapshot if isinstance(chat.state_snapshot, dict) else {}
    _wc = _snap.get("world_clock") if isinstance(_snap.get("world_clock"), dict) else {}
    _clock_day = _wc.get("day") or 1
    _clock_phase = _wc.get("time_of_day") or chat.story_time or ""
    _clock_loc = chat.story_location or _wc.get("location") or ""
    _clock_tick = _wc.get("tick")
    _clock_hhmm = ""
    if isinstance(_clock_tick, int) and not isinstance(_clock_tick, bool) and _clock_tick >= 0:
        from services.chronicle_service import _clock_label

        _clock_hhmm = _clock_label(session.get(World, chat.world_id), _clock_tick)
    _clock_anchor = " · ".join(p for p in (f"Day {_clock_day}", _clock_hhmm, _clock_phase, _clock_loc) if p)
    if _clock_anchor:
        narrative_instruction = (
            f"{narrative_instruction}\n\n"
            f"[Authoritative Current World Clock — DO NOT contradict this time of day, lighting, or location]\n"
            f"Now: {_clock_anchor}."
        )
    if steer_text:
        narrative_instruction = f"{narrative_instruction}\n\n[Author Direction for this Narrative Beat]\n{steer_text}"

    context_trace: dict[str, Any] = {}
    _sys_prompt, context_messages, _sections = await asyncio.to_thread(
        build_context,
        session,
        "chat",
        chat,
        history,
        trace_out=context_trace,
        include_roleplay_default=False,
        user_directive=narrative_instruction,
        viewer="persona",
        active_character_id=None,
    )

    workflow, metadata = build_chat_llm_workflow(
        messages=context_messages,
        chat_id=chat_id,
        character_id=None,
        model=_model_for_kind("chat_reply", None, session, chat=chat),
        samplers=sampler_overrides(chat),
        session=session,
        pin_provider_id=chat.llm_provider_id,
        pin_fallbacks=chat.llm_fallback_targets,
        extra_metadata={
            "branch_id": chat.active_branch_id,
            "entry_mode": "narrative_beat",
            "speaker_override": "narrator",
            "play_origin": origin,
            "audience": audience,
            "elapsed_ticks": 0 if pulse_result else _ts.STORY_BEAT_BASELINE_TICKS,
            "skip_director_triage": True,
        },
    )
    if context_trace:
        metadata["context_trace"] = context_trace

    try:
        require_origin(session, origin)
    except ComfyError:
        if steer_msg_id:
            try:
                await asyncio.to_thread(_delete_message_sync, session, chat_id, steer_msg_id)
            except Exception as cleanup_exc:
                logger.warning(
                    "narrative_steer_stale_origin_cleanup_failed",
                    chat_id=chat_id,
                    message_id=steer_msg_id,
                    error=str(cleanup_exc),
                )
        raise
    job = await submit_llm_job(session, workflow, metadata)
    await asyncio.to_thread(session.commit)
    return {
        "job_id": job.id,
        "chat_id": chat_id,
        "timeline_id": chat.timeline_id,
        "steer_message_id": steer_msg_id,
        "entry_mode": "narrative_beat",
        "pulse": pulse_result,
    }


@router.get("/{chat_id}/suggested-actions")
def get_suggested_actions(
    chat_id: str,
    session: Session = Depends(get_session),
):
    """Return zero-LLM lens-aware action/choice chips for the chat composer."""
    from services.chat_utils import infer_world_simulation_lenses
    from services.timeline_state import normalize_consequence_threads
    from services.world_knowledge import visible_snapshot
    from services.owner_moments import resolved_owner
    from services.world_architect.additions import scene_catalog
    from services.world_scene import _nearby

    chat = session.get(Chat, chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)
    chat = resolved_owner(session, chat)
    world = session.get(World, chat.world_id)
    catalog = scene_catalog(session, chat.world_id, chat.state_snapshot or {})
    snap = visible_snapshot(chat.state_snapshot, viewer="persona", catalog=catalog)
    char = catalog["characters"].get(chat.character_id)
    if "scene_character_ids" in snap and chat.character_id not in snap["scene_character_ids"]:
        char = None
    world_chars = list(catalog["characters"].values())
    stored_lenses = list(getattr(world, "simulation_lenses", None) or []) if world else []
    lenses = stored_lenses or (infer_world_simulation_lenses(world, characters=world_chars) if world else [])
    cur_loc = str(chat.story_location or (snap.get("world_clock") or {}).get("location") or "").strip()
    char_name = (
        char.name
        if char is not None
        and (getattr(char, "presence_kind", None) or "").lower()
        not in ("entity", "interface", "object", "place", "setting")
        else None
    )

    chips: list[dict[str, str]] = []
    if "interface_sandbox" in lenses:
        chips.append(
            {
                "label": "Inspect interface",
                "prompt": "*I inspect the active interface carefully, checking its current entries and limits.*",
                "lens": "interface_sandbox",
            }
        )
    if "ttrpg_mechanics" in lenses:
        chips.append(
            {
                "label": "Investigate scene",
                "prompt": f"*I examine {cur_loc or 'my surroundings'} closely for clues, exits, or hidden details.*",
                "lens": "ttrpg_mechanics",
            }
        )
        threads = [t for t in normalize_consequence_threads(snap) if t.get("status") != "resolved"]
        if threads:
            chips.append(
                {
                    "label": "Follow lead",
                    "prompt": f"*I look into the matter regarding: {str(threads[-1].get('summary') or '')[:90]}*",
                    "lens": "ttrpg_mechanics",
                }
            )
    if "dating_affinity" in lenses and char_name:
        chips.append(
            {
                "label": f"Check in on {char_name}",
                "prompt": f'*I pause and catch {char_name}\'s eye gently.* "How are you holding up?"',
                "lens": "dating_affinity",
            }
        )
        chips.append(
            {
                "label": "Share a quiet moment",
                "prompt": f"*I settle in beside {char_name}, letting the quiet stretch comfortably between us.*",
                "lens": "dating_affinity",
            }
        )

    if len(chips) < 4 and cur_loc:
        chips.append(
            {
                "label": "Look around",
                "prompt": f"*I take a slow look around {cur_loc}, taking in the light, sounds, and who is nearby.*",
                "lens": "general",
            }
        )
    if len(chips) < 4 and world is not None:
        reachable = _nearby(snap, catalog) if snap.get("world_clock", {}).get("location_id") else []
        other_loc = next((catalog["locations"][opt["id"]] for opt in reachable if opt["available"]), None)
        if other_loc is not None:
            chips.append(
                {
                    "label": f"Head toward {other_loc.name}",
                    "prompt": f"*I make my way toward {other_loc.name}.*",
                    "lens": "travel",
                }
            )

    return {"chat_id": chat_id, "lenses": lenses, "chips": chips[:4]}
