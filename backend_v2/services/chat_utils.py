"""
Shared chat utility functions.

Centralizes helpers that were previously duplicated between
world_integration_service.py and api/routes/world_vault/chats.py.
"""

import logging
import random
import re
from datetime import datetime, timezone

from sqlalchemy import and_, or_
from sqlmodel import Session, select

from core.entities import Chat, Message, MessageRole, TimelineCommit

logger = logging.getLogger("chat_utils")


# ---------------------------------------------------------------------------
# Context token resolution
# ---------------------------------------------------------------------------

_DEFAULT_CONTEXT_TOKENS = 4096


def resolve_context_tokens(chat, session=None, kind: str = "chat_reply") -> int:
    """Return the effective max context tokens for a chat.

    With a `session`, the budget comes from `llm_config.effective_limits`:
    per-chat override > provider explicit > the model's known context window
    > global `ai.maxContextTokens` > 4096. Without one (scripts, imports)
    today's per-chat > global > 4096 chain is preserved.

    Previously two divergent copies existed — one in world_integration_service
    (missing the global config lookup) and one in chats.py (correct).
    This is the single canonical implementation.
    """
    if session is not None:
        try:
            from services.llm_config import effective_limits

            pin = None
            if getattr(chat, "llm_model", None):
                pin = {
                    "model_id": chat.llm_model,
                    "provider_id": getattr(chat, "llm_provider_id", None),
                    "fallbacks": getattr(chat, "llm_fallback_targets", None) or [],
                }
            entity = {}
            if getattr(chat, "max_context_tokens", None):
                entity["max_context_tokens"] = chat.max_context_tokens
            return int(effective_limits(session, kind, pin=pin, entity_samplers=entity)["context_budget"])
        except Exception as exc:
            logger.warning("effective_context_tokens_failed", error=str(exc))
    if getattr(chat, "max_context_tokens", None) and chat.max_context_tokens > 0:
        return chat.max_context_tokens
    try:
        from config import get_config

        cfg = get_config() or {}
        ai_cfg = cfg.get("ai", {})
        val = ai_cfg.get("maxContextTokens") or ai_cfg.get("max_context_tokens")
        if val and int(val) > 0:
            return int(val)
    except Exception as exc:
        logger.warning("max_context_tokens_config_parse_failed", error=str(exc))
    return _DEFAULT_CONTEXT_TOKENS


def history_row_limit(budget: int) -> int:
    """How many messages to load for a token budget.

    A 200-row window holds roughly 30k tokens; a 1M-context model is served
    nothing by it. Above 32k the loader may read a much deeper window and
    `prune_context` remains the token enforcer.
    """
    try:
        return 200 if int(budget) <= 32768 else 5000
    except (TypeError, ValueError, OverflowError):
        return 200


# ---------------------------------------------------------------------------
# SillyTavern template variable substitution
# ---------------------------------------------------------------------------

# Macro bodies are scanned by hand (rather than a flat regex) so that macros
# nest the way SillyTavern's engine does: {{random::{{char}}}} resolves the
# inner macro first, and an unknown macro keeps its literal braces while any
# nested macro inside it still expands.
_MAX_MACRO_DEPTH = 4
# Longest run of characters scanned while looking for a macro's closing "}}".
_MAX_MACRO_SCAN = 2000
# Bounds on argument-driven output so a hostile card cannot inflate a prompt.
_MAX_ROLL_DICE = 100
_MAX_NEWLINES = 10

# droll syntax: [N]dM, optionally followed by a +/- modifier.
_ROLL_DICE_PATTERN = re.compile(r"^(\d{1,3})?\s*[dD]\s*(\d{1,4})$")
_ROLL_BARE_PATTERN = re.compile(r"^\+?(\d{1,4})$")
_ROLL_MODIFIER_PATTERN = re.compile(r"^(.*?)\s*([+-])\s*(\d{1,4})$")

# Macros whose value is fixed for the current call; they take no arguments, so
# "{{time::UTC+8}}" and friends stay untouched rather than half-expanding.
_FIXED_MACROS = ("char", "user", "persona", "original", "time", "date")


# Every macro name the expander understands (see substitute_tavern_vars).
# Exported so UI-side scanners (macro chips) classify tokens against the
# same list instead of a hand-kept copy that drifts.
KNOWN_MACROS = frozenset(_FIXED_MACROS) | {"random", "pick", "roll", "newline"}


def _split_macro(raw: str) -> tuple[str, list[str]]:
    """Split a macro body into ``(name, args)``.

    SillyTavern argument syntax in precedence order: ``::`` separators, a
    single ``:`` (legacy, still used by ST cards), then a plain space for
    single-argument macros. The name is trimmed and lowercased — ST macro
    names are case-insensitive.
    """
    if "::" in raw:
        parts = [p.strip() for p in raw.split("::")]
        return parts[0].lower(), parts[1:]
    if ":" in raw:
        name, _, rest = raw.partition(":")
        return name.strip().lower(), [rest.strip()]
    head, sep, rest = raw.strip().partition(" ")
    return head.lower(), [rest.strip()] if sep else []


def _roll_dice(expr: str) -> str | None:
    """Evaluate a droll expression, e.g. ``2d20``, ``d6``, ``20``, ``2d6+3``.

    Returns the expanded form (``"3 + 4 = 7"``; a lone number for a single
    unmodified die) or ``None`` when the expression is unparseable or exceeds
    the safety bounds, in which case the token is left intact.
    """
    expr = expr.strip()
    if not expr:
        return None

    modifier = 0
    mod_match = _ROLL_MODIFIER_PATTERN.match(expr)
    if mod_match:
        expr = mod_match.group(1).strip()
        modifier = int(mod_match.group(3))
        if mod_match.group(2) == "-":
            modifier = -modifier

    dice_match = _ROLL_DICE_PATTERN.match(expr)
    if dice_match:
        count = int(dice_match.group(1) or 1)
        sides = int(dice_match.group(2))
    elif not expr and modifier:
        # A bare "+3" / "-3" is a constant roll.
        return str(modifier)
    else:
        bare_match = _ROLL_BARE_PATTERN.match(expr)
        if not bare_match:
            return None
        count, sides = 1, int(bare_match.group(1))

    if count < 1 or count > _MAX_ROLL_DICE or sides < 1:
        return None

    rolls = [random.randint(1, sides) for _ in range(count)]
    total = sum(rolls) + modifier
    if len(rolls) == 1 and modifier == 0:
        return str(rolls[0])
    terms = [str(r) for r in rolls]
    if modifier:
        terms.append(f"{modifier:+d}")
    return f"{' + '.join(terms)} = {total}"


def _resolve_macro(
    raw: str,
    *,
    char: str,
    user: str,
    persona_description: str,
    original: str,
    now: datetime,
) -> str | None:
    """Return the expansion for one macro body, or ``None`` when unknown.

    ``None`` means "no substitution available" — the caller keeps the token
    verbatim, which is how unknown macros behave in SillyTavern.
    """
    name, args = _split_macro(raw)

    if name in _FIXED_MACROS:
        # {{persona}} and {{original}} stay intact when the caller has no
        # value for them, matching the pre-existing unknown-macro behaviour
        # instead of silently deleting the token's content.
        if args:
            return None
        if name == "char":
            return char
        if name == "user":
            return user
        if name == "persona":
            return persona_description or None
        if name == "original":
            return original or None
        if name == "time":
            return now.strftime("%H:%M")
        return now.strftime("%Y-%m-%d")

    if name == "newline":
        if not args:
            return "\n"
        try:
            count = int(args[0])
        except ValueError:
            return None
        if count < 1:
            return None
        return "\n" * min(count, _MAX_NEWLINES)

    if name in ("random", "pick"):
        options = [a for a in args if a]
        # {{random}} re-rolls per expansion and {{pick}} is ST's sticky
        # per-chat variant; without persisted pick state both are plain
        # random choices here.
        return random.choice(options) if options else None

    if name == "roll":
        return _roll_dice(args[0]) if args else None

    return None


def _find_macro_end(text: str, start: int) -> int | None:
    """Index of the ``}}`` closing the ``{{`` opened before ``start``.

    Nested ``{{`` / ``}}`` pairs are counted so a macro argument may itself
    contain a macro. The scan is bounded both by the next ``}}`` in the string
    and by ``_MAX_MACRO_SCAN`` characters, so pathological input (thousands of
    unbalanced ``{{``) cannot turn a prompt build into quadratic work. Returns
    ``None`` when the token is unterminated.
    """
    close = text.find("}}", start)
    if close == -1 or close + 2 > start + _MAX_MACRO_SCAN:
        # No "}}" anywhere near the opener: treat as unterminated rather than
        # scanning the rest of a long prompt for every stray "{{".
        return None
    depth = 1
    i = start
    n = min(start + _MAX_MACRO_SCAN, len(text))
    while i < n:
        if text.startswith("{{", i):
            depth += 1
            i += 2
        elif text.startswith("}}", i):
            depth -= 1
            if depth == 0:
                return i
            i += 2
        else:
            i += 1
    return None


def _expand_macros(text: str, depth: int, ctx: dict) -> str:
    """Walk ``text`` once, expanding every macro token it can resolve."""
    if depth > _MAX_MACRO_DEPTH:
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    # Computed once so the unterminated-token retry path below stays O(1)
    # instead of rescanning the tail for every stray "{{".
    has_closing_brace = "}}" in text
    while i < n:
        if text[i] != "{":
            out.append(text[i])
            i += 1
            continue

        if text.startswith("{{", i):
            end = _find_macro_end(text, i + 2)
            if end is not None:
                body = _expand_macros(text[i + 2 : end], depth + 1, ctx)
                resolved = _resolve_macro(body, **ctx)
                if resolved is not None:
                    out.append(resolved)
                else:
                    # Unknown/unresolvable macro: keep the token (with any
                    # nested macro already expanded inside it).
                    out.append("{{" + body + "}}")
                i = end + 2
                continue
            if has_closing_brace:
                # Unterminated "{{": keep both braces and continue after them,
                # so no text is lost and nothing is half-expanded.
                out.append("{{")
                i += 2
                continue
            # Nothing closable remains — copy the tail verbatim.
            out.append(text[i:])
            break

        end = text.find("}", i + 1)
        if end != -1:
            body = text[i + 1 : end]
            if "{" not in body:
                resolved = _resolve_macro(_expand_macros(body, depth + 1, ctx), **ctx)
                if resolved is not None:
                    out.append(resolved)
                    i = end + 1
                    continue
        out.append("{")
        i += 1
    return "".join(out)


def substitute_tavern_vars(
    text: str,
    *,
    char: str = "",
    user: str = "User",
    persona_description: str = "",
    original: str = "",
    now: datetime | None = None,
) -> str:
    """Apply SillyTavern-compatible template variable substitution.

    Handles both brace forms: ``{{char}}`` and the legacy single-brace
    ``{char}`` variant. Supported macros:

    ==================== =====================================================
    ``{{char}}``         character name
    ``{{user}}``         user / persona name
    ``{{persona}}``      user persona description
    ``{{original}}``     original character prompt (what a prompt override replaces)
    ``{{time}}``         current UTC time, ``HH:MM``
    ``{{date}}``         current UTC date, ``YYYY-MM-DD``
    ``{{random::a::b}}`` random pick of the ``::``-separated options
    ``{{pick::a::b}}``   same as ``random`` (ST keeps it sticky per chat)
    ``{{roll::2d20}}``   dice roll, droll syntax, rendered ``"3 + 4 = 7"``
    ``{{newline}}``      a literal newline (optionally ``{{newline::3}}``)
    ==================== =====================================================

    Macro names are case-insensitive, arguments may be separated by ``::``
    (preferred), a legacy single ``:``, or a space, and macros nest. Unknown
    macros are left untouched.

    ``now`` is injectable for deterministic tests.
    """
    if not text:
        return text

    ctx = {
        "char": char,
        "user": user,
        "persona_description": persona_description,
        "original": original,
        "now": now or datetime.now(timezone.utc),
    }
    return _expand_macros(text, 0, ctx)


def render_agent_template(
    template: str,
    *,
    character_name: str = "Character",
    user_name: str = "User",
    story_location: str = "",
    story_time: str = "",
) -> str:
    """Render an ``AgentProfile.system_prompt_template`` with scene placeholders.

    Supports both the seeded SillyTavern-style ``{{char}}``/``{{user}}`` macros
    and the explicit ``{character_name}``/``{user_name}``/``{story_location}``/
    ``{story_time}`` placeholders used by custom agents.
    """
    if not template:
        return ""
    rendered = substitute_tavern_vars(str(template), char=character_name, user=user_name)
    return (
        rendered.replace("{character_name}", character_name)
        .replace("{user_name}", user_name)
        .replace("{story_location}", story_location or "")
        .replace("{story_time}", story_time or "")
    )


# ---------------------------------------------------------------------------
# Character → chat link resolution
# ---------------------------------------------------------------------------


def link_embedded_lorebook(active_lorebook_ids: list[str] | None, character) -> list[str]:
    """Merge a character's embedded lorebook into a chat's active lorebooks.

    SillyTavern card "character_book" lorebooks are stored as a Lorebook owned
    by the character and are active in every chat with that character. Read
    defensively via ``getattr`` so this stays a no-op until the
    ``Character.embedded_lorebook_id`` column exists.

    Order is preserved (requested ids first, embedded appended) and duplicates
    are dropped, so re-running this is idempotent.
    """
    merged = [lid for lid in (active_lorebook_ids or []) if lid]
    embedded_id = getattr(character, "embedded_lorebook_id", None)
    if embedded_id and embedded_id not in merged:
        merged.append(embedded_id)
    return merged


def insert_world_state_marker(
    session: Session, chat_id: str, changed: dict, *, branch_id: str | None = None, commit: bool = True
) -> None:
    """Insert a UI-only world-state divider marker message after a time/location change.

    Supports 'time', 'location', 'expression', and 'expression_avatar' keys.
    If none of the recognized fields are present, no marker is inserted.
    """
    parts = []
    if changed.get("location"):
        parts.append(f"Location: {changed['location']}")
    if changed.get("time"):
        parts.append(f"Time: {changed['time']}")
    if changed.get("location_id") and not changed.get("location"):
        parts.append("Location linked")
    if changed.get("expression"):
        parts.append(f"Expression: {changed['expression']}")
    if not parts:
        return
    marker = Message(
        chat_id=chat_id,
        role=MessageRole.SYSTEM,
        content="\n".join(parts),
        branch_id=branch_id,
        message_metadata={"source": "world_state", **changed, "audience": ["persona"]},
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    session.add(marker)
    if commit:
        session.commit()


# ---------------------------------------------------------------------------
# LLM output extraction
# ---------------------------------------------------------------------------


def extract_persistable_text(job_data: dict) -> str | None:
    """`extract_first_text`, but None when there is nothing worth persisting.

    A whitespace-only turn is not prose. The plain extractor returns it as-is
    because `"   \n "` is truthy, and every downstream guard is `if not content`
    — so a model that emits nothing but blank lines alongside a tool call gets a
    message written for it, and on the story side a beat whose `content` is
    whitespace renders as a bare separator in the chapter text.

    `.strip()` on the value AND the empty case are separate: `""` and `"\n"` both
    mean "no turn", and a returned `None` is what the existing guards already
    test for.
    """
    text = extract_first_text(job_data)
    if text is None:
        return None
    return text if text.strip() else None


def strip_reasoning_leak(text: str | None) -> str | None:
    """Strip `<think>`/`<reasoning>` tags and obvious untagged meta-planning preambles."""
    if not text or not isinstance(text, str):
        return text
    cleaned = re.sub(r"<(think|thinking|reasoning|analysis)>.*?</\1>", "", text, flags=re.DOTALL | re.IGNORECASE)
    # Handle orphan closing </think> (models like DeepSeek that omit the opening tag and stream reasoning first).
    if re.search(r"</(think|thinking|reasoning|analysis)>", cleaned, flags=re.IGNORECASE):
        _after_close = re.split(r"</(?:think|thinking|reasoning|analysis)>", cleaned, flags=re.IGNORECASE)[-1]
        if _after_close.strip():
            cleaned = _after_close
    # Handle unclosed leading <think> block by dropping up to the last closing tag or keeping post-preamble
    if re.match(r"^\s*<(think|thinking|reasoning)>", cleaned, flags=re.IGNORECASE):
        cleaned = re.sub(
            r"^\s*<(think|thinking|reasoning)>[\s\S]*?(?:\n\s*\n|$)", "", cleaned, count=1, flags=re.IGNORECASE
        )
    # Strip classic untagged reasoning preamble (e.g., "Let me continue the narrative from where we are...")
    paragraphs = re.split(r"\n\s*\n", cleaned.strip())
    if len(paragraphs) > 1:
        _meta_re = re.compile(
            r"^\s*(?:let me (?:continue|write|draft|think|check|review|re-read)|"
            r"wait\s*[—\-:,]|okay,\s*(?:so|let me)|alright,\s*(?:so|let me)|"
            r"now we(?:'re| are) at |the player(?:'s| )(?:character|persona) )",
            re.IGNORECASE,
        )
        drop_idx = 0
        while drop_idx < len(paragraphs) - 1 and _meta_re.match(paragraphs[drop_idx]):
            drop_idx += 1
        if drop_idx > 0:
            cleaned = "\n\n".join(paragraphs[drop_idx:])
    return cleaned.strip() if cleaned.strip() else text.strip()


def filter_messages_for_timeline_head(messages: list[Message]) -> list[Message]:
    """Exclude messages from erased future spans after any `timeline_rewind` marker.

    When a user rewinds from commit #5 back to #1, the DB keeps commits #2..#5
    and messages #2..#5 non-destructively (so they stay reachable as the tip),
    and appends a `timeline_rewind` system marker. Without this filter the LLM
    reads the erased future turns verbatim and hallucinates being at the old
    location/time.
    """
    if not messages:
        return []
    # Work in chronological order (oldest -> newest)
    is_reversed = False
    if len(messages) >= 2:
        t0 = getattr(messages[0], "created_at", None)
        t1 = getattr(messages[-1], "created_at", None)
        if t0 is not None and t1 is not None and t0 > t1:
            is_reversed = True
    ordered = list(reversed(messages)) if is_reversed else list(messages)

    erased_ids: set[str] = set()
    for idx, msg in enumerate(ordered):
        meta = getattr(msg, "message_metadata", None)
        rw = meta.get("timeline_rewind") if isinstance(meta, dict) else None
        if not isinstance(rw, dict):
            continue
        target_mid = rw.get("target_message_id")
        target_ts_raw = rw.get("target_created_at")
        target_dt = None
        if isinstance(target_ts_raw, str) and target_ts_raw.strip():
            try:
                target_dt = datetime.fromisoformat(target_ts_raw.replace("Z", "+00:00"))
            except ValueError:
                target_dt = None
        # Erase messages strictly after the rewind target and before this rewind marker
        found_target = False
        for j in range(idx):
            cand = ordered[j]
            cand_id = getattr(cand, "id", None)
            if cand_id and cand_id in erased_ids:
                continue
            cand_meta = getattr(cand, "message_metadata", None)
            if isinstance(cand_meta, dict) and cand_meta.get("timeline_rewind"):
                continue
            if target_mid:
                if cand_id == target_mid:
                    found_target = True
                    continue
                if found_target and cand_id:
                    erased_ids.add(cand_id)
            elif target_dt is not None:
                cand_dt = getattr(cand, "created_at", None)
                if cand_dt is not None:
                    # Normalize naive vs aware safely
                    c_cmp = cand_dt if cand_dt.tzinfo else cand_dt.replace(tzinfo=timezone.utc)
                    t_cmp = target_dt if target_dt.tzinfo else target_dt.replace(tzinfo=timezone.utc)
                    if c_cmp > t_cmp and cand_id:
                        erased_ids.add(cand_id)

    if not erased_ids:
        return messages
    kept = [m for m in ordered if getattr(m, "id", None) not in erased_ids]
    return list(reversed(kept)) if is_reversed else kept


_HISTORY_KEYSET_CHUNK = 256


def _history_datetime(value: datetime) -> datetime:
    """Normalize SQLite's naive datetimes and PostgreSQL's aware ones for ordering."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _history_bound_clause(bound: tuple[datetime, str | None] | None):
    if bound is None:
        return None
    timestamp, message_id = bound
    if message_id is None:
        return Message.created_at <= timestamp
    return or_(Message.created_at < timestamp, and_(Message.created_at == timestamp, Message.id <= message_id))


def _history_after_clause(cursor: tuple[datetime, str], *, newest_first: bool):
    timestamp, message_id = cursor
    comparison = Message.created_at < timestamp if newest_first else Message.created_at > timestamp
    tie = Message.id < message_id if newest_first else Message.id > message_id
    return or_(comparison, and_(Message.created_at == timestamp, tie))


def _history_position(message: Message) -> tuple[datetime, str]:
    return _history_datetime(message.created_at), message.id


def _history_commit_path(session: Session, timeline, anchor: TimelineCommit | None) -> list[TimelineCommit]:
    """Follow first parents without loading unrelated commits from abandoned futures."""
    if timeline is None or anchor is None or anchor.timeline_id != timeline.id:
        return []
    path = []
    seen: set[str] = set()
    current = anchor
    while current is not None and current.id not in seen and current.timeline_id == timeline.id:
        seen.add(current.id)
        path.append(current)
        parents = current.parent_commit_ids or []
        current = session.get(TimelineCommit, parents[0]) if parents else None
    path.reverse()
    return path


def _history_rewind_spans(
    session: Session, chat: Chat, thread, bound
) -> list[tuple[datetime, str | None, tuple[datetime, str]]]:
    """Read rewind metadata across the whole bounded thread before paging content."""
    spans = []
    cursor: tuple[datetime, str] | None = None
    while True:
        stmt = select(Message.id, Message.created_at, Message.message_metadata).where(
            Message.chat_id == chat.id,
            thread,
        )
        bound_clause = _history_bound_clause(bound)
        if bound_clause is not None:
            stmt = stmt.where(bound_clause)
        if cursor is not None:
            stmt = stmt.where(_history_after_clause(cursor, newest_first=False))
        rows = session.exec(stmt.order_by(Message.created_at, Message.id).limit(_HISTORY_KEYSET_CHUNK)).all()
        if not rows:
            break
        for message_id, created_at, metadata in rows:
            cursor = (_history_datetime(created_at), message_id)
            rewind = metadata.get("timeline_rewind") if isinstance(metadata, dict) else None
            if not isinstance(rewind, dict):
                continue

            target_id = rewind.get("target_message_id")
            target_time = None
            if isinstance(target_id, str) and target_id:
                target_row = session.exec(
                    select(Message.created_at).where(
                        Message.chat_id == chat.id,
                        Message.id == target_id,
                        thread,
                    )
                ).first()
                if target_row is not None:
                    target_time = _history_datetime(target_row)
                    lower_id = target_id
                else:
                    lower_id = None
            else:
                lower_id = None

            if target_time is None:
                raw_time = rewind.get("target_created_at")
                if isinstance(raw_time, str) and raw_time.strip():
                    try:
                        target_time = _history_datetime(datetime.fromisoformat(raw_time.replace("Z", "+00:00")))
                    except ValueError:
                        target_time = None
            if target_time is not None:
                spans.append((target_time, lower_id, (_history_datetime(created_at), message_id)))
    return spans


def _history_genesis_opening(session: Session, chat: Chat, thread):
    """Find the selected opening for a genesis whose commit lacks its message pointer."""
    cursor: tuple[datetime, str] | None = None
    while True:
        stmt = select(Message.id, Message.created_at, Message.message_metadata).where(
            Message.chat_id == chat.id,
            thread,
        )
        if cursor is not None:
            stmt = stmt.where(_history_after_clause(cursor, newest_first=False))
        rows = session.exec(stmt.order_by(Message.created_at, Message.id).limit(_HISTORY_KEYSET_CHUNK)).all()
        if not rows:
            return None
        for message_id, created_at, metadata in rows:
            cursor = (_history_datetime(created_at), message_id)
            if isinstance(metadata, dict) and metadata.get("opening") is True:
                return message_id, cursor
        if len(rows) < _HISTORY_KEYSET_CHUNK:
            return None


def _history_is_erased(message: Message, spans) -> bool:
    metadata = message.message_metadata if isinstance(message.message_metadata, dict) else {}
    if isinstance(metadata.get("timeline_rewind"), dict):
        return False
    position = _history_position(message)
    timestamp = position[0]
    for target_time, target_id, marker_position in spans:
        if position >= marker_position:
            continue
        if target_id is not None:
            if position > (target_time, target_id):
                return True
        elif timestamp > target_time:
            return True
    return False


def _history_anchor(session: Session, chat: Chat, timeline, at, thread):
    """Return (commit, inclusive message/time bound, explicitly included message id)."""
    from services import timeline_service

    anchor_commit = None
    anchor_message = None
    explicit_message = None
    bound = None

    if isinstance(at, tuple) and len(at) == 2 and isinstance(at[0], TimelineCommit):
        anchor_commit, anchor_message = at
        if anchor_message is not None:
            if anchor_message.chat_id != chat.id:
                return None, None, None
            explicit_message = anchor_message.id
    elif isinstance(at, TimelineCommit):
        anchor_commit = at
    elif isinstance(at, Message):
        if at.chat_id != chat.id:
            return None, None, None
        anchor_message = at
        explicit_message = at.id
        if timeline is not None:
            if at.role != MessageRole.USER:
                anchor_commit = session.exec(
                    select(TimelineCommit)
                    .where(TimelineCommit.timeline_id == timeline.id, TimelineCommit.message_id == at.id)
                    .order_by(TimelineCommit.seq.desc())
                    .limit(1)
                ).first()
                if anchor_commit is None:
                    anchor_commit = timeline_service.head_commit(session, timeline)
            else:
                reply_commit = session.exec(
                    select(TimelineCommit)
                    .join(Message, TimelineCommit.message_id == Message.id)
                    .where(TimelineCommit.timeline_id == timeline.id, Message.parent_id == at.id, thread)
                    .order_by(TimelineCommit.seq.asc())
                    .limit(1)
                ).first()
                parent_ids = reply_commit.parent_commit_ids if reply_commit is not None else []
                anchor_commit = session.get(TimelineCommit, parent_ids[0]) if parent_ids else None
                if anchor_commit is None:
                    anchor_commit = timeline_service.head_commit(session, timeline)
    elif isinstance(at, datetime):
        bound = (_history_datetime(at), None)
    elif at is not None:
        return None, None, None
    else:
        anchor_commit = timeline_service.head_commit(session, timeline) if timeline is not None else None

    if anchor_message is not None:
        bound = _history_position(anchor_message)
    if anchor_commit is not None:
        if timeline is None or anchor_commit.timeline_id != timeline.id:
            return None, None, None
        if anchor_message is None and anchor_commit.message_id:
            candidate = session.get(Message, anchor_commit.message_id)
            if candidate is not None and candidate.chat_id == chat.id:
                anchor_message = candidate
        if anchor_message is not None:
            bound = _history_position(anchor_message)
        else:
            bound = (_history_datetime(anchor_commit.created_at), None)
    elif bound is None and at is None:
        # Without a commit anchor, the latest row on this thread is its head.
        latest = session.exec(
            select(Message.created_at, Message.id)
            .where(Message.chat_id == chat.id, thread)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        ).first()
        if latest is not None:
            bound = (_history_datetime(latest[0]), latest[1])

    return anchor_commit, bound, explicit_message


def history_at_head(
    session: Session,
    chat: Chat,
    *,
    branch_id: str | None,
    viewer: str,
    limit: int,
    offset: int = 0,
    tail: bool = True,
    q: str | None = None,
    at: TimelineCommit | Message | datetime | tuple[TimelineCommit, Message | None] | None = None,
) -> list[Message]:
    """Return a bounded, chronological view of one branch at a lived anchor.

    ``branch_id=None`` follows the chat's active branch. ``at`` may select a
    commit, message, timestamp, or ``(commit, message)`` for the pre-reply
    message anchor used by forks. ``tail=True`` skips ``offset`` visible/search
    matches from the end; either direction returns oldest-to-newest rows.
    Audience and discarded-future filtering happen before q and pagination.
    """
    if limit <= 0 or offset < 0:
        return []

    from infrastructure.repositories.message_repo import resolve_effective_branch, thread_scope
    from services import timeline_service
    from services.world_knowledge import allows, message_audience

    timeline = timeline_service.timeline_for_chat(session, chat)
    effective_branch = resolve_effective_branch(session, chat.id, branch_id)
    thread = thread_scope(effective_branch)
    anchor_message = at[1] if isinstance(at, tuple) and len(at) == 2 else at if isinstance(at, Message) else None
    if anchor_message is not None and anchor_message.branch_id != effective_branch:
        return []
    anchor_commit, bound, explicit_message_id = _history_anchor(session, chat, timeline, at, thread)
    if at is not None and anchor_commit is None and bound is None:
        return []
    if anchor_commit is not None and (timeline is None or anchor_commit.timeline_id != timeline.id):
        return []

    if at is None and timeline is not None:
        live_head = timeline_service.head_commit(session, timeline)
        live_tip = timeline_service.tip_commit(session, timeline)
        if live_head is None or live_tip is None or live_head.id == live_tip.id:
            latest = session.exec(
                select(Message.created_at, Message.id)
                .where(Message.chat_id == chat.id, thread)
                .order_by(Message.created_at.desc(), Message.id.desc())
                .limit(1)
            ).first()
            if latest is not None:
                bound = (_history_datetime(latest[0]), latest[1])

    path = _history_commit_path(session, timeline, anchor_commit)
    reachable_commit_ids = {commit.id for commit in path}
    reachable_message_ids = {commit.message_id for commit in path if commit.message_id}
    reachable_parent_ids: set[str] = set()
    reachable_bound: tuple[datetime, str] | None = None
    source_ids = list(reachable_message_ids)
    for start in range(0, len(source_ids), _HISTORY_KEYSET_CHUNK):
        batch = source_ids[start : start + _HISTORY_KEYSET_CHUNK]
        source_rows = session.exec(
            select(Message.id, Message.parent_id, Message.created_at).where(
                Message.chat_id == chat.id, thread, Message.id.in_(batch)
            )
        ).all()
        for message_id, parent_id, created_at in source_rows:
            position = (_history_datetime(created_at), message_id)
            if reachable_bound is None or position > reachable_bound:
                reachable_bound = position
            if parent_id:
                reachable_parent_ids.add(parent_id)

    parent_ids = list(reachable_parent_ids)
    for start in range(0, len(parent_ids), _HISTORY_KEYSET_CHUNK):
        batch = parent_ids[start : start + _HISTORY_KEYSET_CHUNK]
        for message_id, created_at in session.exec(
            select(Message.id, Message.created_at).where(Message.chat_id == chat.id, thread, Message.id.in_(batch))
        ).all():
            position = (_history_datetime(created_at), message_id)
            if reachable_bound is None or position > reachable_bound:
                reachable_bound = position

    opening_id = None
    opening_position = None
    if (
        anchor_commit is not None
        and anchor_commit.seq == 1
        and not (anchor_commit.parent_commit_ids or [])
        and not anchor_commit.message_id
    ):
        opening = _history_genesis_opening(session, chat, thread)
        if opening is not None:
            opening_id, opening_position = opening

    query_bound = bound
    for position in (reachable_bound, opening_position):
        if position is not None and (query_bound is None or position > query_bound):
            query_bound = position
    spans = _history_rewind_spans(session, chat, thread, bound)
    search = q.casefold() if isinstance(q, str) and q else None
    newest_first = bool(tail)
    cursor: tuple[datetime, str] | None = None
    results: list[Message] = []
    skipped = 0

    while len(results) < limit:
        stmt = select(Message).where(Message.chat_id == chat.id, thread)
        bound_clause = _history_bound_clause(query_bound)
        if bound_clause is not None:
            stmt = stmt.where(bound_clause)
        if cursor is not None:
            stmt = stmt.where(_history_after_clause(cursor, newest_first=newest_first))
        ordering = (Message.created_at.desc(), Message.id.desc()) if newest_first else (Message.created_at, Message.id)
        batch = session.exec(stmt.order_by(*ordering).limit(_HISTORY_KEYSET_CHUNK)).all()
        if not batch:
            break

        message_ids = [message.id for message in batch]
        recorded_ids: set[str] = set()
        if path and message_ids:
            recorded_ids.update(
                session.exec(
                    select(TimelineCommit.message_id).where(
                        TimelineCommit.timeline_id == timeline.id,
                        TimelineCommit.message_id.in_(message_ids),
                    )
                ).all()
            )

        for message in batch:
            cursor = _history_position(message)
            metadata = message.message_metadata if isinstance(message.message_metadata, dict) else {}
            is_path_message = (
                message.id in reachable_message_ids or message.id in reachable_parent_ids or message.id == opening_id
            )
            is_explicit_message = message.id == explicit_message_id
            in_anchor = bound is None or cursor <= bound
            if not in_anchor and not is_path_message and not is_explicit_message:
                continue
            if _history_is_erased(message, spans) and not is_path_message and not is_explicit_message:
                continue
            jump = metadata.get("timeline_time_jump")
            rewind = metadata.get("timeline_rewind")
            linked_id = jump.get("commit_id") if isinstance(jump, dict) else None
            if linked_id is None and isinstance(rewind, dict):
                linked_id = rewind.get("to_commit_id")
            if isinstance(linked_id, str) and linked_id not in reachable_commit_ids:
                continue
            if path and not is_path_message and not is_explicit_message and message.id in recorded_ids:
                continue
            if viewer != "director" and not allows(message_audience(message), viewer):
                continue
            if search is not None and search not in (message.content or "").casefold():
                continue
            if skipped < offset:
                skipped += 1
                continue
            results.append(message)
            if len(results) >= limit:
                break

        if len(batch) < _HISTORY_KEYSET_CHUNK:
            break

    if newest_first:
        results.reverse()
    return results


def extract_first_text(job_data: dict) -> str | None:
    """Extract reply text from a completion payload.

    LLM job outputs are ``[{'role': 'assistant', 'content': ...}]`` — the text
    lives under ``content``, not ``text``. Fall back to the event_extra fields
    (some branches complete with ``outputs=[]`` and carry text top-level).

    Previously duplicated in world_integration_service.py (_first_text) and
    three inline copies in job_processing.py.
    """
    if not isinstance(job_data, dict):
        return None
    outputs = job_data.get("outputs") or []
    if outputs and isinstance(outputs[0], dict):
        v = outputs[0].get("content") or outputs[0].get("text")
        if v:
            return strip_reasoning_leak(v)
    raw = job_data.get("content") or job_data.get("prompt")
    return strip_reasoning_leak(raw) if isinstance(raw, str) else raw


# ---------------------------------------------------------------------------
# TTS voice resolution
# ---------------------------------------------------------------------------


def resolve_voice_for_character(session: Session, char) -> tuple:
    """Resolve the TTS voice for a character.

    Priority: attached ``VoiceModel`` (voice_profile or name + language) →
    legacy ``voice_profile`` string field.

    Returns ``(voice_profile, voice_model_id, language)``, all ``None`` when
    ``char`` is falsy or has no voice configured. Previously duplicated in
    ``chats.py`` (narrate_message) and ``stories.py`` (narrate_chapter).
    """
    if not char:
        return None, None, None
    voice_profile = None
    voice_model_id = getattr(char, "voice_model_id", None)
    language = None
    if voice_model_id:
        from core.entities import VoiceModel

        vm = session.get(VoiceModel, voice_model_id)
        if vm:
            voice_profile = vm.voice_preset or vm.voice_profile or vm.name
            language = vm.language
    if not voice_profile:
        voice_profile = getattr(char, "voice_profile", None)
    return voice_profile, voice_model_id, language


def resolve_scenario_defaults(session: Session, entity) -> tuple[str | None, str | None]:
    """Resolve ``(default_checkpoint, default_voice_profile)`` from an entity's Scenario.

    Checks ``entity.scenario_id`` first, then falls back to the owning World's
    scenario via :func:`services.world_ownership.world_scenario`.
    """
    if not entity or session is None:
        return None, None
    from core.entities import Scenario
    from services.world_ownership import world_scenario

    scenario = None
    scenario_id = getattr(entity, "scenario_id", None)
    if scenario_id:
        scenario = session.get(Scenario, scenario_id)
    if scenario is None:
        world_id = getattr(entity, "world_id", None)
        if world_id:
            scenario = world_scenario(session, world_id)
    if scenario is None:
        return None, None
    return (
        (scenario.default_checkpoint or "").strip() or None,
        (scenario.default_voice_profile or "").strip() or None,
    )


# ---------------------------------------------------------------------------
# Living World v2 helpers: Persona placeholder guard, entity helpers & lenses
# ---------------------------------------------------------------------------

PLACEHOLDER_PERSONA_NAMES: frozenset[str] = frozenset(
    {
        "protagonist / companion",
        "protagonist/companion",
        "protagonist",
        "companion",
        "{{user}}",
        "<user>",
        "user",
        "player",
        "unnamed",
    }
)


def is_placeholder_persona_name(value: str | None) -> bool:
    """True when `value` is empty or a generic onboarding placeholder that must not leak into prose."""
    cleaned = str(value or "").strip().lower()
    if not cleaned:
        return True
    return cleaned in PLACEHOLDER_PERSONA_NAMES


def sanitize_persona_name(value: str | None, fallback: str = "Traveler") -> str:
    """Return a clean user persona name, replacing generic placeholders like 'Protagonist / Companion'."""
    cleaned = str(value or "").strip()
    if not cleaned or cleaned.lower() in PLACEHOLDER_PERSONA_NAMES:
        return fallback
    return cleaned


def is_setting_presence(presence_kind: str | None) -> bool:
    return (presence_kind or "").strip().lower() in ("place", "setting")


def is_interface_or_object_presence(presence_kind: str | None) -> bool:
    return (presence_kind or "").strip().lower() in ("entity", "interface", "object")


def effective_cast_tier(character) -> str:
    """Return 'role' for Tier 1 one-job NPCs, or 'main' for Tier 2 full cast."""
    raw = str(getattr(character, "cast_tier", None) or "").strip().lower()
    if raw == "role":
        return "role"
    return "main"


def effective_binding_scope(character) -> str:
    """Return 'user' | 'location' | 'world' for where an entity is bound."""
    raw = str(getattr(character, "binding_scope", None) or "").strip().lower()
    if raw in ("user", "location", "world"):
        return raw
    if effective_cast_tier(character) == "role":
        return "location"
    return "world"


def infer_world_simulation_lenses(world, characters: list | None = None) -> list[str]:
    """Return the World's active Simulation Lenses, auto-inferring sensible defaults when unset."""
    explicit = getattr(world, "simulation_lenses", None)
    valid = {"dating_affinity", "ttrpg_mechanics", "interface_sandbox"}
    if isinstance(explicit, list) and explicit:
        cleaned = [str(x).strip().lower() for x in explicit if str(x).strip().lower() in valid]
        if cleaned:
            return cleaned

    chars = list(characters or [])
    lenses: list[str] = []

    has_interface = any(is_interface_or_object_presence(getattr(c, "presence_kind", None)) for c in chars)
    has_living_main = any(
        not is_interface_or_object_presence(getattr(c, "presence_kind", None))
        and not is_setting_presence(getattr(c, "presence_kind", None))
        and effective_cast_tier(c) != "role"
        for c in chars
    )
    if has_interface:
        lenses.append("interface_sandbox")

    blob_parts = [str(getattr(world, "name", "") or ""), str(getattr(world, "description", "") or "")]
    for c in chars[:10]:
        blob_parts.append(str(getattr(c, "name", "") or ""))
        blob_parts.append(str(getattr(c, "description", "") or "")[:400])
        blob_parts.append(" ".join(str(t) for t in (getattr(c, "tags", None) or [])))
    blob = "\n".join(blob_parts).lower()

    interface_markers = (
        "non-sentient system",
        "command line",
        "status window",
        "system interface",
        "terminal",
        "artifact interface",
    )
    if "interface_sandbox" not in lenses and any(m in blob for m in interface_markers):
        lenses.append("interface_sandbox")

    anti_fantasy = any(
        phrase in blob
        for phrase in ("nothing here is fantasy", "no magic", "no fantasy", "mundane modern", "ordinary modern")
    )
    ttrpg_markers = (
        "rank",
        "guild",
        "dungeon",
        "magic",
        "sword",
        "quest",
        "isekai",
        "combat",
        "monster",
        "knight",
        "adventurer",
        "skill",
        "fantasy",
        "survival",
        "expedition",
        "collapse",
        "tether",
        "hazard",
        "salvage",
        "pilgrimage",
    )
    dating_markers = (
        "romance",
        "girlfriend",
        "boyfriend",
        "love",
        "flirty",
        "tsundere",
        "yandere",
        "crush",
        "roommate",
        "neighbor",
        "school",
        "college",
        "bully",
        "dating",
        "wholesome",
        "cute",
        "companion",
    )

    if not anti_fantasy and (
        any(m in blob for m in ttrpg_markers) or ("system" in blob and "interface_sandbox" not in lenses)
    ):
        lenses.append("ttrpg_mechanics")
    # Never default Dating & Affinity ON for solo system / no-main-cast worlds.
    can_default_dating = has_living_main or (not chars and not has_interface)
    if can_default_dating and (any(m in blob for m in dating_markers) or not lenses):
        if "dating_affinity" not in lenses:
            lenses.append("dating_affinity")
    if not lenses:
        lenses.append("interface_sandbox" if has_interface else "ttrpg_mechanics")

    return lenses
