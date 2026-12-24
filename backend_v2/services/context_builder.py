"""
Context Builder Service
Assembles the final prompt context for LLM inference,
handling lorebook injection, character system prompts, and context pruning.
"""

import logging
import re
from functools import lru_cache
from typing import Any

import tiktoken
from cachetools import TTLCache
from core.entities import (
    Character,
    Chat,
    Lorebook,
    Location,
    LorebookEntry,
    MessageKind,
    MessageRole,
    Persona,
    Scenario,
    Story,
    World,
)
from sqlmodel import Session, select

from services.chat_utils import sanitize_persona_name

logger = logging.getLogger("context_builder")

DEFAULT_MAX_TOKENS = 4096


#: Headroom kept below the model's own context window for the reply. The window
#: covers prompt + output, so spending all of it on history is a request the
#: provider rejects as too long — and `provider_client` then has no headroom to
#: prune into.
CONTEXT_OUTPUT_HEADROOM = 2048


def default_context_budget(kind: str = "chat_reply", session=None, *, target=None) -> int:
    """The token budget for this context, using its resolved model when available."""
    if session is not None:
        try:
            from services.llm_config import ResolvedLLMTarget, effective_limits, resolve_llm_target

            entity_limits = {}
            effective_target = target
            if target is not None and not isinstance(target, ResolvedLLMTarget):
                model_id = getattr(target, "llm_model", None)
                provider_id = getattr(target, "llm_provider_id", None)
                fallbacks = getattr(target, "llm_fallback_targets", None) or []
                pin = (
                    {"model_id": model_id, "provider_id": provider_id, "fallbacks": fallbacks}
                    if isinstance(model_id, str) and model_id.strip()
                    else None
                )
                effective_target = resolve_llm_target(kind, session, pin=pin)
                max_context_tokens = getattr(target, "max_context_tokens", None)
                if isinstance(max_context_tokens, int) and max_context_tokens > 0:
                    entity_limits["max_context_tokens"] = max_context_tokens
            return effective_limits(
                session,
                kind,
                target=effective_target,
                entity_samplers=entity_limits,
            )["context_budget"]
        except Exception as exc:
            logger.warning("resolver_context_budget_failed kind=%s error=%s", kind, str(exc))
            return DEFAULT_MAX_TOKENS
    try:
        from services.llm_router import get_router

        router = get_router()
        primary = router.primary_for_kind(kind)
        ctx = int(getattr(primary, "ctx", 0) or 0)
        if ctx > 0:
            return max(ctx - CONTEXT_OUTPUT_HEADROOM, 1024)
    except Exception as exc:
        logger.warning("default_context_budget_failed kind=%s error=%s", kind, str(exc))
    return DEFAULT_MAX_TOKENS


# keeping the stamp to a few KB.
TRACE_TURN_LIMIT = 60
TRACE_SECTION_LIMIT = 24
TRACE_CONTENT_PREVIEW = 48

# Floor for the *system* portion of the budget.
#
# `prune_context` only ever removed conversation messages, and only while more
# than two unpinned ones remained. So a prompt where the system block alone
# exceeds the budget came back as the system prompt and NOTHING else: a paid
# LLM call with no conversation in it. Worse, the system prompt itself was never
# shortened, so a large character card or lorebook could exceed any budget on its
# own and no amount of message pruning would have helped.
#
# The system block is now capped too, and the conversation is guaranteed at least
# this share of the budget when there is anything to guarantee it for. The
# system text is kept whole up to this cap because truncating mid-card produces
# a prompt that reads as broken; beyond it, the tail is dropped, which at least
# keeps the identity block and the instruction header.
#
# Raised 512 -> 1536 with the living-world prompt modernization: the
# `roleplay_default` charter alone is ~650 tokens, and at the old floor a
# normal card + charter + lorebook head was truncated mid-instruction on the
# default 4096 budget. 1536 keeps charter + card whole and still leaves the
# majority of a 4096 budget to the conversation.
SYSTEM_TOKEN_FLOOR = 1536

# Minimum number of conversation messages that survive pruning, regardless of how
# much they exceed the budget. Two is enough for a user turn and the reply to it;
# below that the model has nothing to continue.
MIN_UNPINNED_MESSAGES = 2

# How much of a message contributes to the lorebook relevance query.
#
# The query is not the prompt — it is the text used to rank world-info entries by
# embedding similarity. Short turns contribute all of themselves. A long one is
# truncated from the END, not the start, because the end is what a continuation
# has to react to: a story chapter's opening is the setup that was already
# resolved, and `story_illustrate_system_prompt` in `stories.py` already slices
# the same way with `[-2000:]`. Taking `[:200]` for a 30,000-word chapter
# therefore threw away the entire scene the user had just written and searched
# on its preamble instead.
LOREBOOK_QUERY_CHARS = 500

# Section sources whose content mutates on every turn (RAG lorebook hits,
# live world_clock/state_snapshot, living-world NPC presence, character memories,
# Laya per-turn overlay). Keeping these out of the leading system message and
# injecting them right before the latest user message preserves a byte-identical
# static prefix across turns for automatic provider KV caching (DeepSeek, OpenAI,
# Gemini, Anthropic, llama.cpp).
_DYNAMIC_TAIL_SOURCES: frozenset[str] = frozenset(
    {
        "lorebook",
        "world_state",
        "living_world",
        "character_memories",
        "agent_variant",
    }
)


def _msg_field(message: Any, field: str, default: Any = None) -> Any:
    """Read `field` off a message that may be a dict OR a SQLModel row.

    `build_chat_context` has two kinds of caller and they disagree on the type
    they pass. The chat paths (`chats.py`, `agent_simulation.py`,
    `world_integration_service.py`) pass ORM `Message` rows. Both story paths
    pass a list of **dicts** — `stories.py` builds
    `[{"role": "user", "content": chapter.content}]`, because a story chapter is
    not a chat message and has no `Message` row to point at.

    Reading those dicts with `getattr(m, 'role', None)` returns `None`, because a
    dict has no attribute `role`. That is not a loud failure: `None` is simply
    not in the role set, the list comes back empty, and the caller proceeds with
    whatever it has. That is exactly what happened — the story paths' lorebook
    query was always empty, so `search_lorebook_entries` skipped semantic search
    and returned `entries[:limit]`, i.e. the five newest (or, on the constant
    path, the five oldest) entries per lorebook. Story continuation got
    recency-ordered world info and the 30,000 words the user had just written
    never selected any.

    The message-list normalization lower down in this function already
    branches on `isinstance(msg, dict)`, so the two representations are a known
    part of the contract here rather than a surprise. This is the same branch,
    factored out, so the query and the list cannot disagree about what a message
    is.

    `MessageRole` is a `str` enum, so a dict's `"user"` compares equal to
    `MessageRole.USER` and no normalisation is needed on either side.
    """
    if isinstance(message, dict):
        return message.get(field, default)
    return getattr(message, field, default)


def _lorebook_query_text(message: Any) -> str:
    """The slice of one message that should feed the lorebook relevance query."""
    content = _msg_field(message, "content", "") or ""
    if not isinstance(content, str) or not content:
        return ""
    if len(content) <= LOREBOOK_QUERY_CHARS:
        return content
    return content[-LOREBOOK_QUERY_CHARS:]


# A message is only trimmed when it is at least this large AND alone over budget.
#
# `MIN_UNPINNED_MESSAGES` is authoritative for message COUNT, and it has been
# since it was introduced — the tests pin that a tight budget prunes the
# conversation down to the floor and then stops, rather than mangling what is
# left. Truncation must not quietly overturn that, so it is scoped to the case it
# exists for: a single turn so large that no provider would accept it. 8192 is
# below every real context window, so a message under it is sendable whatever
# `max_tokens` is configured to, and shrinking it would only lose content the
# caller asked for.
TRUNCATION_MIN_TOKENS = 8192

# How much of a message the escalation pass must be able to leave behind.
#
# `prune_context` guarantees a floor of `MIN_UNPINNED_MESSAGES` turns, and
# proportional trimming divides whatever budget is left between them. When the
# budget is smaller than this per message, the division produces one character
# plus a truncation marker per message — the request fits and the conversation is
# gone. A caller whose budget is that tight has a misconfiguration, not a
# request to shred, so the pass declines and says so.
MIN_RETAINED_TOKENS = 128

# Backstop on the trim loop. Each pass strictly shrinks the content, so two or
# three always converge; this only bounds the pathological case.
_TRIM_MAX_PASSES = 4


def _truncate_system_msgs(system_msgs: list[dict], budget_tokens: int) -> list[dict]:
    """Shorten the system block to `budget_tokens`, keeping its order.

    The first system message carries the instruction header and the character's
    identity, so it is trimmed from the END of the combined text: whatever is
    dropped is the tail of the last block (a lorebook dump, an appended author's
    note), not the part that tells the model who it is.
    """
    if not system_msgs or budget_tokens <= 0:
        return system_msgs

    keep_chars = max(1, int(budget_tokens * CHARS_PER_TOKEN))
    out: list[dict] = []
    remaining = keep_chars
    for msg in system_msgs:
        if remaining <= 0:
            break
        content = msg.get("content", "") or ""
        if len(content) <= remaining:
            out.append(msg)
            remaining -= len(content)
            continue
        out.append({**msg, "content": content[:remaining] + "\n\n[...truncated to fit the context budget]"})
        remaining = 0
    return out


# Approximate tokens-per-character ratio varies by language/content.
# English text averages ~1 token per 4 chars; code/special tokens are denser.
# We use a conservative 3.5 chars-per-token as default for mixed content.
CHARS_PER_TOKEN = 3.5

# Bounds for the lorebook *fallback* path — the one used when semantic search
# itself is unavailable. It has no ranking to lean on, so it takes the oldest
# entries in insertion order, which is why it needs both a per-lorebook scan cap
# and a total entry cap. Without them, a world book of a few thousand entries
# went into the system prompt whole.
LOREBOOK_SCAN_CAP = 200
LOREBOOK_FALLBACK_ENTRIES = 50

# How many lorebook entries reach the system prompt, per turn.
#
# Not a "nice" number — a budget. Every one of them is injected verbatim into a
# paid system prompt on every single turn, so this is the one knob that decides
# how much of a month's inference bill the World Vault spends. It was a bare `5`
# written at each call site, twice, in the same function, so the two paths could
# not be re-budgeted together and neither could be measured.
#
# The semantic path now appends always-on entries *within* this budget
# (`search_lorebook_entries` calls `_append_keyless`), so the ceiling holds
# across both sources rather than being a per-source allowance.
LOREBOOK_ENTRY_BUDGET = 5
# Token ceiling for per-turn RAG lorebook injection (~2,000 tokens across top-5
# reranked entries) so encyclopedia lorebooks stay fast and KV-cache friendly.
LOREBOOK_TOKEN_BUDGET = 2000


_TOKEN_CACHE = TTLCache(maxsize=2048, ttl=300)

# Text longer than this is tokenised without being cached. See `_estimate_cached`.
# 64 KiB is well past any single chat message and comfortably inside one
# context window, so nothing that is re-read per turn loses its cache.
TOKEN_CACHE_MAX_CHARS = 64 * 1024


@lru_cache(maxsize=4)
def _load_encoding(name: str):
    """Load and cache a tiktoken encoding by name (e.g. 'cl100k_base')."""
    return tiktoken.get_encoding(name)


def get_tokenizer():
    """Cache the tiktoken encoder to avoid reloading it."""
    return _load_encoding("cl100k_base")


def estimate_tokens(text: str) -> int:
    """Estimate token count from text using tiktoken.

    Uses cl100k_base (standard for GPT-3.5/4/Llama-3/Mistral compatible contexts).
    Falls back to a chars-per-token heuristic if tokenization fails.
    """
    if not text:
        return 0
    try:
        return len(get_tokenizer().encode(text, disallowed_special=()))
    except Exception as e:
        logger.warning(f"tiktoken failed, using heuristic: {e}")
        word_count = len(re.findall(r"\S+", text))
        char_estimate = len(text) / CHARS_PER_TOKEN
        return max(int(char_estimate), word_count)


def _estimate_cached(text: str) -> int:
    """Token estimate with a 5-minute TTL cache (cachetools TTLCache).

    The plain lru_cache on full message text can grow unbounded across long
    campaigns, pinning large strings in memory. The TTL cache evicts entries
    after 5 minutes, bounding memory usage in long-running chats/stories.

    The bound is in **characters, not entries**. `TTLCache(maxsize=2048)` is 2048
    *values*, and the key here is the whole message text: 2048 short prompts is
    nothing, 2048 chapter-sized messages is hundreds of megabytes pinned for
    five minutes. One bound has to be in the dimension that actually grows, so
    long text skips the cache entirely rather than evicting everything else to
    make room for it.
    """
    if len(text) > TOKEN_CACHE_MAX_CHARS:
        return estimate_tokens(text)
    cached = _TOKEN_CACHE.get(text)
    if cached is not None:
        return cached
    result = estimate_tokens(text)
    _TOKEN_CACHE[text] = result
    return result


def build_character_system_prompt(character) -> str:
    """Build a SillyTavern-compatible system prompt from character fields.

    Note: mes_example is intentionally excluded here — it is injected as
    real user/assistant message pairs at the start of the chat context by
    build_chat_context so it is more "sticky" for instruction-following
    models than when placed in the system prompt.
    """
    parts = []
    if character.name:
        parts.append(f"You are {character.name}.")
    if character.description:
        parts.append(f"\n{character.description}")
    if character.personality:
        parts.append(f"\nPersonality: {character.personality}")
    if character.scenario:
        parts.append(f"\nScenario: {character.scenario}")
    if parts:
        # The card is canon; this one sentence ties it to the lived timeline
        # the charter (`roleplay_default`) governs. Field assembly above is
        # unchanged so card text stays byte-stable for existing chats.
        parts.append(
            "\nLive inside this card at the scene's calendar time and place. "
            "The card's facts are canon until the story contradicts them; "
            "what happens next is yours to consequences, never to retcon."
        )
    return "\n".join(parts)


def parse_mes_example(mes_example: str, char_name: str = "Character", user_name: str = "User") -> list[dict[str, str]]:
    """Parse a SillyTavern mes_example block into alternating user/assistant messages.

    Handles both the classic <START> delimiter format and plain alternating lines.

    Example input:
        <START>
        {{user}}: Hello there.
        {{char}}: Why hello yourself.
        <START>
        {{user}}: How are you?
        {{char}}: Splendid, thanks!

    Returns a flat list of {"role": "user"|"assistant", "content": "..."} dicts.
    """
    if not mes_example or not mes_example.strip():
        return []

    messages: list[dict[str, str]] = []

    # Split on <START> separators (case-insensitive)
    blocks = re.split(r"<START>", mes_example, flags=re.IGNORECASE)

    for block in blocks:
        block = block.strip()
        if not block:
            continue

        block_start = len(messages)
        for line in block.splitlines():
            line = line.strip()
            if not line:
                continue

            # Match "{{user}}: ..." or "User: ..." or "{{char}}: ..." or "Char: ..."
            user_match = re.match(r"^\{\{user\}\}\s*:\s*(.+)$", line, re.IGNORECASE)
            char_match = re.match(r"^\{\{char\}\}\s*:\s*(.+)$", line, re.IGNORECASE)
            named_user_match = re.match(rf"^{re.escape(user_name)}\s*:\s*(.+)$", line, re.IGNORECASE)
            named_char_match = re.match(rf"^{re.escape(char_name)}\s*:\s*(.+)$", line, re.IGNORECASE)

            if user_match:
                messages.append({"role": "user", "content": user_match.group(1).strip()})
            elif char_match:
                messages.append({"role": "assistant", "content": char_match.group(1).strip()})
            elif named_user_match:
                messages.append({"role": "user", "content": named_user_match.group(1).strip()})
            elif named_char_match:
                messages.append({"role": "assistant", "content": named_char_match.group(1).strip()})
            # Lines that don't match any speaker pattern are skipped (e.g. stage directions)

        if len(messages) == block_start:
            # Narration-only block (no speaker labels anywhere): SillyTavern
            # injects the whole block as the character's voice sample, so
            # dropping it silences cards whose examples are pure prose
            # (measured: ava.png has 3 such blocks, 0 labelled turns).
            messages.append({"role": "assistant", "content": block})

    return messages


def prune_context(
    messages: list[dict[str, Any]],
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> list[dict[str, Any]]:
    """
    Prune context to fit within token budget.

    (The old `system_prompt`/`lorebook_entries` parameters were never
    read — the budget derives from the system messages in `messages`
    themselves — and every caller passed `""`/`[]`. Removed 2026-12-09.)

    Priority (never pruned):
    1. System prompt messages
    2. Pinned messages (message_metadata.pinned == True, tracked via _pinned key)
    3. Example dialogue injection markers and pairs

    Priority (pruned first):
    1. Oldest non-pinned conversation messages
    """

    # Exempt from pruning only *true* system messages (kind == "system", or
    # None which covers the assembled system prompt and example-dialogue
    # markers). Narrator / image / tool messages are stored with role="system"
    # for rendering but carry a distinct `kind`, so they must remain prunable
    # like normal conversation turns — otherwise they accumulate unchecked and
    # eventually evict the entire real conversation.
    def _is_exempt_system(m: dict) -> bool:
        if m.get("role") != "system":
            return False
        return m.get("_kind") in (None, "system")

    system_msgs = [m for m in messages if _is_exempt_system(m)]
    non_system_msgs = [m for m in messages if not _is_exempt_system(m)]

    system_tokens = sum(_estimate_cached(m.get("content", "")) for m in system_msgs)
    remaining_budget = max_tokens - system_tokens

    if remaining_budget <= 0:
        # The system block alone blew the budget. It used to `return
        # system_msgs` here — an untrimmed system prompt and no conversation at
        # all, so the caller's paid LLM request carried a character sheet and no
        # turn to answer. And because the system prompt itself was never
        # shortened, this was reachable on any large card or lorebook, not an
        # edge case.
        #
        # Reserve `SYSTEM_TOKEN_FLOOR` for it, truncate the system text to that
        # floor if it is still over, and carry on with whatever budget is left
        # for the conversation. The caller is not told, so this must not raise.
        system_budget = min(system_tokens, SYSTEM_TOKEN_FLOOR)
        remaining_budget = max(0, max_tokens - system_budget)
        if system_tokens > system_budget:
            logger.warning(
                "system_prompt_truncated: system=%d budget=%d max=%d",
                system_tokens,
                system_budget,
                max_tokens,
            )
            system_msgs = _truncate_system_msgs(system_msgs, system_budget)

    # Separate pinned from unpinned so we never drop pinned messages
    pinned_msgs = [m for m in non_system_msgs if m.get("_pinned")]
    unpinned_msgs = [m for m in non_system_msgs if not m.get("_pinned")]

    pinned_tokens = sum(_estimate_cached(m.get("content", "")) for m in pinned_msgs)
    remaining_budget -= pinned_tokens

    total_tokens = sum(_estimate_cached(m.get("content", "")) for m in unpinned_msgs)

    # The loop used to be `while ... and len(unpinned_msgs) > 2`, so a history of
    # one or two messages was never pruned no matter how large. A story
    # continuation is exactly that shape — a single message carrying a
    # 30,000-word chapter — and it went to the provider whole against a 4096
    # budget. The floor is now a named constant rather than a magic 2.
    while total_tokens > remaining_budget and len(unpinned_msgs) > MIN_UNPINNED_MESSAGES:
        removed = unpinned_msgs.pop(0)
        total_tokens -= _estimate_cached(removed.get("content", ""))

    # Still over budget once the floor is reached: the remaining turns are
    # themselves enormous. The story-continuation shape — one message carrying a
    # whole chapter — and a freshly-imported SillyTavern chat both land here.
    # Neither dropping them (nothing left to continue) nor handing the provider a
    # prompt it will refuse is acceptable, so the oversized messages are trimmed
    # from the end, keeping their beginnings, which is where the instruction and
    # the scene setup live.
    #
    # This runs AFTER the ordering rebuild. Doing it before meant substituting a
    # new dict, and the merge keys surviving messages by `id()`, so a substituted
    # object was no longer found in the original list.
    over_budget = total_tokens > remaining_budget
    # ...but only actionable while there is budget left to trim into. Pinned
    # messages are subtracted first, so a pinned block larger than the whole
    # budget drives `remaining_budget` to zero or below and no amount of
    # trimming the unpinned remainder can fix it. That case used to be silent.
    trimmable = over_budget and remaining_budget > 0
    if over_budget and not trimmable:
        logger.warning(
            "conversation_over_budget_untrimmable: total=%d budget=%d pinned=%d "
            "pinned_tokens=%d — pinned messages alone exceed the budget",
            total_tokens,
            max_tokens,
            len(pinned_msgs),
            pinned_tokens,
        )

    # Reconstruct in original order: system → unpinned (oldest first) → pinned at end
    # Actually preserve original relative order for pinned messages
    result = []
    result.extend(system_msgs)

    # Merge back preserving original order using a collision-resistant key.
    # Prefer the message's `_id` (a UUID propagated from the DB or dict) so that
    # two messages with identical role+content-prefix never silently merge.
    # Fallback includes the message's original list position as a tiebreaker.
    def _msg_key(m: dict, idx: int = 0) -> tuple:
        mid = m.get("_id")
        if mid is not None:
            return ("_id", mid)
        return (m.get("role"), m.get("content", "")[:200], idx)

    msg_index = {id(m): i for i, m in enumerate(messages)}
    pinned_keys = {_msg_key(m, msg_index[id(m)]) for m in pinned_msgs}
    unpinned_keys = {_msg_key(m, msg_index[id(m)]) for m in unpinned_msgs}
    for i, m in enumerate(messages):
        if _is_exempt_system(m):
            continue
        key = _msg_key(m, i)
        if key in unpinned_keys or key in pinned_keys:
            result.append(m)

    if trimmable:
        # Scale every remaining conversation message by the same ratio, rather
        # than spending the whole budget on the largest one and leaving the rest
        # to overflow. Per-message trimming does not compose: filling the budget
        # with message A leaves nothing for message B, so a two-message history
        # of 40,000 tokens each still went out at 47,180.
        marker = "\n\n[...truncated to fit the context budget]"
        marker_tokens = _estimate_cached(marker)

        def _truncation_candidates(seq: list[dict], only_individually_oversized: bool) -> list[int]:
            """Indices of messages this pass is allowed to shorten.

            `only_individually_oversized` is the conservative gate: a message
            qualifies only if it is at or above `TRUNCATION_MIN_TOKENS` *and* on
            its own larger than the whole remaining budget. The escalation pass
            drops both conditions — the total is over budget, and proportional
            trimming is the only arithmetic that composes — but it still leaves
            system and pinned messages alone.
            """
            out = []
            for i, m in enumerate(seq):
                if _is_exempt_system(m) or m.get("_pinned"):
                    continue
                tokens = _estimate_cached(m.get("content", ""))
                if only_individually_oversized and not (tokens >= TRUNCATION_MIN_TOKENS and tokens > remaining_budget):
                    continue
                out.append(i)
            return out

        # Two gates, and the second one is the point.
        #
        # The conservative gate keeps the documented behaviour: only a message
        # that is individually unsendable is shortened, so an ordinary turn the
        # caller asked for survives whole. But "individually unsendable" is not
        # the same condition as "the request fits". Two mid-size turns of ~5.2k
        # tokens each are both perfectly sendable, and their SUM is 10,503 tokens
        # against a 4,096 budget — measured, and it shipped, silently, with no
        # `conversation_truncated` line, because the candidate list came back
        # empty and the loop gave up. The budget is both what the caller
        # configured and what the provider refuses to exceed, so a total overflow
        # has to be resolved even when no single message is at fault.
        #
        # The escalation gate is therefore "every unpinned turn, no size floor".
        for only_individually_oversized in (True, False):
            indices = _truncation_candidates(result, only_individually_oversized)
            if not indices:
                continue

            # Share the budget proportionally across the candidates. Repeating
            # until it fits matters: `_estimate_cached` splits on whitespace, so
            # cutting at a raw character offset can change the word count in
            # either direction and a single pass left the result 12 tokens over a
            # 4096 budget — which is a failure the existing tests correctly
            # reject. Each pass strictly shrinks the content, so this converges;
            # the iteration cap is a backstop, not the mechanism.
            def _body(i: int) -> str:
                """Message content with any marker from a previous pass removed.

                Without this the loop appends a second marker on top of the first,
                so the content grows on every pass and the estimate drifts
                upward — which is how the repeat-to-converge version ended up
                stacking `\\n\\n[\\n\\n[\\n\\n[…` and finishing 20 tokens OVER.
                """
                content = result[i].get("content", "") or ""
                return content[: -len(marker)] if content.endswith(marker) else content

            for _ in range(_TRIM_MAX_PASSES):
                bodies = {i: _body(i) for i in indices}
                current = sum(_estimate_cached(b) for b in bodies.values())
                if current <= 0:
                    break
                usable = max(0, remaining_budget - marker_tokens * len(indices))
                if not only_individually_oversized and usable < MIN_RETAINED_TOKENS * len(indices):
                    logger.warning(
                        "conversation_over_budget_budget_too_small: budget=%d "
                        "needed_for_markers_and_content=%d messages=%d",
                        remaining_budget,
                        MIN_RETAINED_TOKENS * len(indices),
                        len(indices),
                    )
                    break
                ratio = usable / current
                for i, body in bodies.items():
                    keep = max(1, int(len(body) * ratio))
                    if keep < len(body):
                        result[i] = {**result[i], "content": body[:keep] + marker}
                landed = sum(_estimate_cached(_body(i)) + marker_tokens for i in indices)
                if landed <= remaining_budget:
                    break

            logger.warning(
                "conversation_truncated: tokens=%d budget=%d messages=%d escalated=%s",
                current,
                remaining_budget,
                len(indices),
                not only_individually_oversized,
            )
    return result


def _load_constant_lorebook_entries(
    session: Session,
    lorebook_ids: list[str],
    limit: int = 5,
) -> list[LorebookEntry]:
    """Load keyless ("constant") lorebook entries, which are always active.

    SillyTavern world-book entries without keys need no keyword match to fire,
    and that is exactly what a ``character_book`` imported with a character card
    produces. Semantic search already prefers them, but it yields nothing when
    RAG is disabled or the query matches nothing, so this is the fallback that
    keeps imported lorebook context in the prompt.
    """
    entries: list[LorebookEntry] = []
    try:
        from services.rag_pipeline import entry_is_always_on, entry_is_enabled

        for lb_id in lorebook_ids:
            rows = session.exec(
                select(LorebookEntry)
                .where(LorebookEntry.lorebook_id == lb_id)
                .order_by(LorebookEntry.created_at)
                .limit(limit * 2)
            ).all()
            entries.extend(e for e in rows if entry_is_always_on(e) and entry_is_enabled(e))
            if len(entries) >= limit:
                break
    except Exception as exc:  # pragma: no cover - defensive, never breaks a chat
        logger.warning("lorebook_constant_fallback_failed: %s", str(exc))
        return []
    return entries[:limit]


def build_system_prompt_sections(
    session: Session,
    character=None,
    characters: list = None,
    lorebook_ids: list[str] = None,
    persona_name: str | None = None,
    persona_description: str | None = None,
    world_role: str | None = None,
    world_id: str | None = None,
    story_time: str | None = None,
    story_location: str | None = None,
    location_id: str | None = None,
    system_prompt_override: str | None = None,
    append_system_prompt: str | None = None,
    agent_variant_prompt: str | None = None,
    include_roleplay_default: bool = True,
    # Author's note is a message-level injection (build_chat_context) — accepted
    # here so chat_context_kwargs can feed both builders uniformly; unused.
    authors_note: str | None = None,
    authors_note_depth: int | None = None,
    _lorebook_query: str | None = None,
    story_genre: str | None = None,
    story_memory: str | None = None,
    story_pov: str | None = None,
    story_scenario: str | None = None,
    story_character_ids: list[str] | None = None,
    active_character_id: str | None = None,
    character_id: str | None = None,
    _memory_query: str | None = None,
    location_ids: list[str] | None = None,
    world_name: str | None = None,
    world_description: str | None = None,
    state_snapshot: dict[str, Any] | None = None,
    director_directive: str | None = None,
    user_directive: str | None = None,
    skip_reranker: bool = False,
    active_timeline_id: str | None = None,
    viewer: str | None = None,
    catalog: dict | None = None,
    public_cast: list[dict[str, Any]] | None = None,
    cutaway_character_ids: list[str] | None = None,
    cutaway_location_id: str | None = None,
) -> list[dict[str, Any]]:
    """
    Build the ordered list of system-prompt sections that make up a chat context.

    Priority / assembly order
    ─────────────────────────
    1. If ``system_prompt_override`` is set it REPLACES everything character-related
       (char card + char.append_system_prompt) but the remaining blocks (lorebook,
       world-state, roleplay_default) still apply unless also overridden.

    2. Otherwise the character block is assembled in order:
         a. character.system_prompt  (or auto-built from char fields)
         b. character.append_system_prompt  (per-character extra instructions)

    3. Per-chat append (``append_system_prompt`` arg — comes from chat.append_system_prompt)
       is injected after the character block.

    3a. The agent variant overlay (``agent_variant_prompt`` arg) is injected
       immediately after the character block, before the per-chat append.

       This is the prompt Laya chose: the character agent's sub-variant for
       this beat ("the moment is tense", "keep it playful"). It is an
       OVERLAY, not a replacement — the character card is still the card, and
       the overlay sits on top of it. The seeded character variants say "You
       are roleplaying as {{char}}. The moment is tense…", which is a mood
       directive; replacing the card with it would throw away the character.

    4. Global ``roleplay_default`` config block.

    5. Lorebook entries (world information).

    6. World-state (time / location).

    7. Story-specific blocks (genre, memory, characters) when provided.

    Each section dict: {"key", "label", "content", "source"}
    source ∈ "override" | "character" | "char_append" | "chat_append" | "config" | "lorebook" | "world_state" | "story_genre" | "story_memory" | "story_scenario" | "story_characters"

    `world_name` / `world_description` carry the owning World. The World
    entity is the one grouping in this system that used to reach none of this:
    `Chat.world_id` and `Story.world_id` were written and maintained by
    `world_ownership.py` and read by nothing, so filing a cast under a World
    changed nothing about what the model was told. Its membership is merged into
    `lorebook_ids` / `location_ids` / `story_scenario` by the *caller*
    (`chat_context_kwargs`), which is where the ids are resolved; the World only
    contributes its own prose here, so a World with an empty description still
    behaves exactly as before.
    """
    sections: list[dict[str, Any]] = []
    source_snapshot = state_snapshot if isinstance(state_snapshot, dict) else {}
    catalog = _context_catalog(session, world_id, source_snapshot, active_timeline_id, catalog)
    explicit_viewer = viewer is not None
    if viewer is None:
        if active_character_id:
            viewer = f"character:{active_character_id}"
        elif character_id:
            viewer = f"character:{character_id}"
        elif character is not None and not characters and not active_timeline_id:
            viewer = f"character:{getattr(character, 'id', '')}"
        else:
            viewer = "persona"
    if viewer not in ("persona", "director") and not (
        isinstance(viewer, str) and viewer.startswith("character:") and viewer.removeprefix("character:")
    ):
        from core.exceptions import ValidationError

        raise ValidationError("Unknown world-knowledge viewer.", field="viewer")
    if cutaway_character_ids is not None:
        viewer = "persona"
        state_snapshot = _context_snapshot(
            session,
            source_snapshot,
            viewer=viewer,
            catalog=catalog,
            world_id=world_id,
            timeline_id=active_timeline_id,
            cutaway_character_ids=cutaway_character_ids,
            cutaway_location_id=cutaway_location_id,
        )
    else:
        state_snapshot = _context_snapshot(
            session,
            source_snapshot,
            viewer=viewer,
            catalog=catalog,
            world_id=world_id,
            timeline_id=active_timeline_id,
        )

    if active_timeline_id:
        catalog_locations = catalog.get("locations") if isinstance(catalog, dict) else None
        if not isinstance(catalog_locations, dict):
            location_ids = [
                value
                for value in (location_ids or [])
                if _context_location_allowed(session, value, catalog, world_id, active_timeline_id)
            ]
            if not _context_location_allowed(session, location_id, catalog, world_id, active_timeline_id):
                location_id = None
        else:
            location_ids = [
                value
                for value in (location_ids or [])
                if _context_location_allowed(session, value, catalog, world_id, active_timeline_id)
            ]
            if not _context_location_allowed(session, location_id, catalog, world_id, active_timeline_id):
                location_id = None
        if lorebook_ids is not None:
            lorebook_ids = _filter_context_lorebooks(session, lorebook_ids, catalog, world_id, active_timeline_id)
    raw_characters = list(characters or [])
    if character is not None and all(
        getattr(row, "id", None) != getattr(character, "id", None) for row in raw_characters
    ):
        raw_characters.insert(0, character)
    if not raw_characters and story_character_ids and session is not None:
        ids_to_load = [cid for cid in story_character_ids if cid]
        raw_characters = (
            list(session.exec(select(Character).where(Character.id.in_(ids_to_load))).all()) if ids_to_load else []
        )
    if active_timeline_id:
        raw_characters = [
            row
            for row in raw_characters
            if _context_character_allowed(session, row, catalog, world_id, active_timeline_id)
        ]
        catalog_characters = catalog.get("characters") if isinstance(catalog, dict) else None
        if isinstance(catalog_characters, dict):
            raw_characters = [catalog_characters.get(getattr(row, "id", None), row) for row in raw_characters]
    raw_by_id = {getattr(row, "id", None): row for row in raw_characters if getattr(row, "id", None)}
    if active_timeline_id and public_cast is not None:
        catalog_character_ids = (
            set(catalog.get("characters", {})) if isinstance(catalog.get("characters"), dict) else set()
        )
        allowed_cast = []
        for row in public_cast:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            actor_id = row["id"]
            actor = raw_by_id.get(actor_id) or (session.get(Character, actor_id) if session is not None else None)
            if (
                actor_id in raw_by_id
                or actor_id in catalog_character_ids
                or (
                    actor is not None
                    and _context_character_allowed(session, actor, catalog, world_id, active_timeline_id)
                )
            ):
                allowed_cast.append(row)
        public_cast = allowed_cast
    public_cast_ids = {row.get("id") for row in (public_cast or []) if isinstance(row, dict) and row.get("id")}
    if cutaway_character_ids is not None and any(
        cid not in raw_by_id and cid not in public_cast_ids for cid in cutaway_character_ids
    ):
        from core.exceptions import ValidationError

        raise ValidationError("Cutaway cast is unavailable in this life.", field="action")
    selected_id = None
    if cutaway_character_ids is not None:
        chars_to_process = []
        primary_char = None
        if public_cast is None:
            public_cast = [
                _public_cast_entry(raw_by_id[cid])
                for cid in dict.fromkeys(cutaway_character_ids)
                if cid in raw_by_id
                and _context_character_allowed(session, raw_by_id[cid], catalog, world_id, active_timeline_id)
            ]
    elif viewer == "director":
        if active_character_id:
            selected_id = _select_context_actor(
                session,
                owner=None,
                workspace="chat",
                characters=raw_characters,
                snapshot=source_snapshot,
                catalog=catalog,
                world_id=world_id,
                timeline_id=active_timeline_id,
                active_character_id=active_character_id,
                viewer=viewer,
                cutaway_character_ids=None,
            )
        chars_to_process = [
            _context_copy_character(
                row, strip_opening=bool(active_timeline_id or source_snapshot.get("opening_context"))
            )
            for row in raw_characters
        ]
        primary_char = chars_to_process[0] if chars_to_process else None
    elif active_character_id or viewer.startswith("character:"):
        selected_id = _select_context_actor(
            session,
            owner=None,
            workspace="chat",
            characters=raw_characters,
            snapshot=source_snapshot,
            catalog=catalog,
            world_id=world_id,
            timeline_id=active_timeline_id,
            active_character_id=active_character_id,
            viewer=viewer,
            cutaway_character_ids=None,
        )
        selected = raw_by_id.get(selected_id)
        if selected is None and selected_id and session is not None:
            selected = session.get(Character, selected_id)
        if selected is None:
            _reject_absent_speaker()
        active_character_id = selected_id
        chars_to_process = [
            _context_copy_character(
                selected, strip_opening=bool(active_timeline_id or source_snapshot.get("opening_context"))
            )
        ]
        primary_char = chars_to_process[0]
        if public_cast is None:
            present_ids = source_snapshot.get("scene_character_ids") or []
            public_cast = [
                _public_cast_entry(raw_by_id[cid])
                for cid in dict.fromkeys(present_ids)
                if cid in raw_by_id and cid != selected_id
            ]
    elif not explicit_viewer and not active_timeline_id:
        chars_to_process = raw_characters
        primary_char = chars_to_process[0] if chars_to_process else None
    elif viewer == "persona":
        chars_to_process = []
        primary_char = None
        if public_cast is None:
            present_ids = source_snapshot.get("scene_character_ids") or []
            public_cast = [_public_cast_entry(raw_by_id[cid]) for cid in dict.fromkeys(present_ids) if cid in raw_by_id]
    else:
        chars_to_process = raw_characters
        primary_char = chars_to_process[0] if chars_to_process else None

    active_char = (
        next((row for row in chars_to_process if getattr(row, "id", None) == selected_id), None)
        if selected_id
        else None
    )

    if active_char:
        _speaker_name = active_char.name or active_char.id
        _other_names = [c.name for c in chars_to_process if c is not active_char and getattr(c, "name", None)]
        _no_bleed = (
            f" Do NOT speak as, prefix with, or mimic the first-person voice of {', '.join(_other_names)}."
            if _other_names
            else ""
        )
        sections.append(
            {
                "key": "active_character",
                "label": f"Speaking as — {_speaker_name}",
                "content": (
                    f"[SPEAKER LOCK: For this turn you are replying strictly as {_speaker_name}. "
                    f"Stay in {_speaker_name}'s own voice, body, knowledge, and perspective — even if "
                    f"prior turns were written in another character's first-person voice.{_no_bleed}]"
                ),
                "source": "active_character",
            }
        )

    if world_name or world_description:
        world_parts = [f"[Setting: {world_name}]" if world_name else "[Setting]"]
        if world_description:
            world_parts.append(world_description.strip())
        sections.append(
            {
                "key": "world",
                "label": f"World — {world_name or 'setting'}",
                "content": "\n".join(world_parts),
                "source": "world",
            }
        )

    # Character ids already emitted as a `character_<id>` card. `story_characters`
    # re-renders name/description/personality/scenario for the same characters,
    # so on a chat with a primary card both fired and the same prose was paid
    # for twice on every single turn.
    emitted_character_ids: set[str] = set()

    for char in chars_to_process:
        if system_prompt_override and system_prompt_override.strip():
            # Override replaces the character card + append blocks entirely
            # (see priority note in the docstring above).
            break
        char_prompt = char.system_prompt or build_character_system_prompt(char)
        if char_prompt:
            sections.append(
                {
                    "key": f"character_{char.id}",
                    "label": f"Character — {char.name or char.id}",
                    "content": char_prompt,
                    "source": "character",
                }
            )
            emitted_character_ids.add(char.id)
        if char.append_system_prompt:
            sections.append(
                {
                    "key": f"char_append_{char.id}",
                    "label": f"Character Append — {char.name or char.id}",
                    "content": char.append_system_prompt,
                    "source": "char_append",
                }
            )

    if public_cast:
        cast_lines = []
        for row in public_cast[:12]:
            if not isinstance(row, dict) or not row.get("name"):
                continue
            description = " ".join(str(row.get("summary") or row.get("description") or "").split())
            role = str(row.get("role_function") or "").strip()
            detail = description[:400].rstrip()
            if role:
                detail = f"{detail} ({role})" if detail else role
            cast_lines.append(f"- {row['name']}: {detail}" if detail else f"- {row['name']}")
        if cast_lines:
            sections.append(
                {
                    "key": "public_present_cast",
                    "label": "Public descriptions of present company",
                    "content": "[Present Company — Public Details]\n" + "\n".join(cast_lines),
                    "source": "world_state",
                }
            )

    if cutaway_character_ids is not None:
        cutaway_location = (catalog.get("locations") or {}).get(cutaway_location_id)
        cast_names = [row.get("name") for row in (public_cast or []) if isinstance(row, dict) and row.get("name")]
        location_label = getattr(cutaway_location, "name", None)
        lines = ["[Meanwhile — Separate Scene]", f"Location: {location_label or 'Unlinked location'}"]
        lines.append("Present participants: " + (", ".join(cast_names) if cast_names else "none confirmed"))
        lines.append(
            "Use only facts and history shared by all present participants. This scene is not witnessed by the persona "
            "unless a later visible event discloses it; it does not relocate the persona or replace the foreground scene."
        )
        sections.append(
            {
                "key": "cutaway_scope",
                "label": "Meanwhile — common knowledge",
                "content": "\n".join(lines),
                "source": "world_state",
            }
        )
    # The agent variant overlay — the sub-variant Laya selected for this beat.
    #
    # It sits directly after the character block because it is a character
    # directive: it says HOW to play the character right now, and the card
    # says WHO the character is. Both are needed.
    if agent_variant_prompt and agent_variant_prompt.strip():
        sections.append(
            {
                "key": "agent_variant",
                "label": "Agent variant",
                "content": agent_variant_prompt.strip(),
                "source": "agent_variant",
            }
        )

    if system_prompt_override and system_prompt_override.strip():
        sections.append(
            {
                "key": "chat_prompt",
                "label": "Chat System Prompt",
                "content": system_prompt_override.strip(),
                "source": "override",
            }
        )

    # Per-chat append (legacy / extra instructions for this chat only)
    if append_system_prompt and append_system_prompt.strip():
        sections.append(
            {
                "key": "chat_append",
                "label": "Per-chat extra instructions",
                "content": append_system_prompt.strip(),
                "source": "chat_append",
            }
        )

    # User persona description + optional per-World Role / Identity layer
    if (persona_description and persona_description.strip()) or (world_role and world_role.strip()):
        from services.chat_utils import sanitize_persona_name as _sanitize_persona

        user_label = _sanitize_persona(persona_name, fallback="User") if persona_name else "User"
        persona_parts: list[str] = [f"[About {user_label}]"]
        if persona_description and persona_description.strip():
            persona_parts.append(persona_description.strip())
        if world_role and world_role.strip():
            persona_parts.append(f"Role in this world: {world_role.strip()}")
        sections.append(
            {
                "key": "persona",
                "label": f"User persona — {user_label}",
                "content": "\n".join(persona_parts),
                "source": "persona",
            }
        )

    if include_roleplay_default:
        from config import get_system_prompt_blocks
        from services.chat_utils import is_interface_or_object_presence

        blocks = get_system_prompt_blocks() or {}
        primary_is_interface = character is not None and is_interface_or_object_presence(
            getattr(character, "presence_kind", None)
        )
        if primary_is_interface and blocks.get("interface_actor"):
            sections.append(
                {
                    "key": "interface_actor",
                    "label": "Non-living interface / artifact instructions",
                    "content": blocks["interface_actor"],
                    "source": "config",
                }
            )
        else:
            roleplay_default = blocks.get("roleplay_default", "")
            if roleplay_default:
                sections.append(
                    {
                        "key": "roleplay_default",
                        "label": "Roleplay instructions (global)",
                        "content": roleplay_default,
                        "source": "config",
                    }
                )

    # The one embedding for this turn, shared by the lorebook retrieval and
    # the character-memory retrieval.
    #
    # It is computed inside the `if lorebook_ids:` block below, but it is READ
    # by the character-memory block further down, which runs whenever the chat
    # has a character - and a chat with a character and no lorebook is the
    # default case. So the name used to be unbound there, the `NameError` was
    # swallowed by the `except Exception` around the memory block, and the
    # entire long-term-memory feature was dead for every ordinary chat.
    _q_vec = None

    if lorebook_ids:
        # Build a query string from the most recent context for semantic matching.
        # We use this to find the most relevant lorebook entries rather than
        # dumping every entry from every active lorebook.
        _query_text = _lorebook_query or ""
        if not _query_text:
            if persona_name:
                _query_text += f"{persona_name} "
            if story_time:
                _query_text += f"{story_time} "
            if story_location:
                _query_text += f"{story_location} "

        # One embedding for the whole turn.
        #
        # Lorebook retrieval and memory retrieval query the SAME string, and
        # each used to run its own `_try_embedding` — two MiniLM forward passes,
        # serially, on the critical path of every chat turn. MiniLM is small but
        # it is a GPU/CPU forward on ~3 KB of text, and it was paid twice for
        # identical input.
        #
        # Computed once here and handed to both. `search_lorebook_entries` now
        # takes the same precomputed-vector parameter `search_memories` already
        # had, so the two retrieval paths are symmetric.
        from services.rag_pipeline import (
            _is_postgres,
            _try_embedding,
            rag_enabled,
        )

        _q_vec = _try_embedding(_query_text) if (rag_enabled() and _query_text and _is_postgres(session)) else None

        _lorebook_retrieval_failed = False
        try:
            from services.rag_pipeline import search_lorebook_entries

            entries = search_lorebook_entries(
                session,
                lorebook_ids,
                _query_text,
                limit=LOREBOOK_ENTRY_BUDGET,
                q_vec=_q_vec,
                q_vec_computed=True,
                skip_reranker=skip_reranker,
                timeline_id=active_timeline_id,
                **({"viewer": viewer, "catalog": catalog} if active_timeline_id else {}),
            )
        except Exception as _lb_err:
            _lorebook_retrieval_failed = True
            logger.warning("lorebook_injection_failed: %s", str(_lb_err))
            # Absolute fallback: search the lorebooks directly, when the
            # semantic search itself is what broke.
            #
            # This used to load EVERY entry of EVERY lorebook with no `LIMIT`
            # and paste them all into the system prompt. It is the one path in
            # this file with *less* bounding than the two paths around it:
            # `search_lorebook_entries` scans `max(limit, 50)` rows and
            # `_load_constant_lorebook_entries` takes `limit * 2` per lorebook
            # and stops early. A SillyTavern world book with a few thousand
            # entries went wholesale into the prompt, which is both an
            # unbounded token bill and a prompt the model cannot use.
            entries = []
            for lb_id in lorebook_ids:
                lb_entries = session.exec(
                    select(LorebookEntry)
                    .where(LorebookEntry.lorebook_id == lb_id)
                    .order_by(LorebookEntry.created_at)
                    .limit(LOREBOOK_SCAN_CAP)
                ).all()
                entries.extend(lb_entries)
                if len(entries) >= LOREBOOK_FALLBACK_ENTRIES:
                    break
            entries = entries[:LOREBOOK_FALLBACK_ENTRIES]

        if not entries:
            # Semantic search returns nothing when RAG is off or nothing
            # matched; constant (keyless) entries are still always-on lore.
            entries = _load_constant_lorebook_entries(session, lorebook_ids, limit=LOREBOOK_ENTRY_BUDGET)

        if entries:
            # Timeline isolation: entries tagged `timeline:<id>` or `scope:timeline`
            # belong exclusively to their originating timeline so separate runs in
            # the same world never bleed run-specific events into each other.
            _filtered_entries = []
            for e in entries:
                etags = [str(t or "").strip().lower() for t in (getattr(e, "tags", None) or [])]
                tl_tags = [t.split(":", 1)[1] for t in etags if t.startswith("timeline:") and len(t) > 9]
                if tl_tags:
                    if not active_timeline_id or active_timeline_id.lower() not in tl_tags:
                        continue
                elif "scope:timeline" in etags and not active_timeline_id:
                    continue
                _filtered_entries.append(e)
            entries = _filtered_entries

        if active_timeline_id:
            allowed_books = set(lorebook_ids)
            canonical_entries = catalog.get("lorebook_entries") if isinstance(catalog, dict) else None
            if not isinstance(canonical_entries, dict):
                entries = []
            else:
                from services.timeline_service import timeline_ancestry_ceilings

                visible_timelines = set(timeline_ancestry_ceilings(session, active_timeline_id))
                entries = [
                    entry
                    for entry in entries
                    if getattr(entry, "lorebook_id", None) in allowed_books
                    and (
                        getattr(entry, "timeline_id", None) is None
                        and getattr(entry, "id", None) in canonical_entries
                        or getattr(entry, "timeline_id", None) in visible_timelines
                    )
                ]
            if cutaway_character_ids is not None or _lorebook_retrieval_failed:
                entries = [
                    entry
                    for entry in entries
                    if getattr(entry, "timeline_id", None) is None and getattr(entry, "id", None) in canonical_entries
                ]

        if entries:
            capped_lines: list[str] = []
            used_tokens = 0
            for e in entries:
                entry_text = (e.content or "").strip()
                if not entry_text:
                    continue
                entry_tokens = estimate_tokens(entry_text)
                if capped_lines and used_tokens + entry_tokens > LOREBOOK_TOKEN_BUDGET:
                    break
                if not capped_lines and entry_tokens > LOREBOOK_TOKEN_BUDGET:
                    entry_text = entry_text[: LOREBOOK_TOKEN_BUDGET * 4].rstrip() + "…"
                    entry_tokens = estimate_tokens(entry_text)
                capped_lines.append(f"- {entry_text}")
                used_tokens += entry_tokens
            if capped_lines:
                lore_block = "\n".join(capped_lines)
                sections.append(
                    {
                        "key": "lorebook",
                        "label": f"World information ({len(capped_lines)} entries)",
                        "content": (
                            "[World Information — Passive Background Reference]\n"
                            "(Treat these facts, lore, and character details as passive background truth. "
                            "Only draw on them when organically relevant to the current moment; never force "
                            "unrelated hobbies, trivia, or lore into dialogue or narration.)\n"
                            f"{lore_block}"
                        ),
                        "source": "lorebook",
                    }
                )

    if story_time or story_location:
        world_state_parts = []
        if story_time:
            world_state_parts.append(f"Current Story Time: {story_time}")
        if story_location:
            world_state_parts.append(f"Current Location: {story_location}")
        sections.append(
            {
                "key": "world_state",
                "label": "World state",
                "content": "\n".join(world_state_parts),
                "source": "world_state",
            }
        )

    # Time Loop Awareness (Persona only): injected when the user triggered a
    # Time Loop Rewind so {{user}} retains future knowledge while NPCs do not.
    if isinstance(state_snapshot, dict) and isinstance(state_snapshot.get("time_loop"), dict):
        tl_info = state_snapshot["time_loop"]
        loop_num = tl_info.get("loop_count") or 1
        retained_mems = [str(m) for m in (tl_info.get("retained_memories") or []) if m][:5]
        loop_lines = [
            f"[Time Loop Awareness — Loop #{loop_num}]",
            "The user's persona ({{user}}) has looped back in time from a later point on this timeline.",
            "ONLY {{user}} remembers the erased future. Other characters have ZERO memory of the prior loop and must react naturally (confusion, suspicion, or surprise) if {{user}} acts on knowledge they should not yet possess.",
        ]
        if tl_info.get("note"):
            loop_lines.append(f"Loop context: {tl_info['note']}")
        if retained_mems:
            loop_lines.append("Events {{user}} remembers from the prior loop:\n- " + "\n- ".join(retained_mems))
        sections.append(
            {
                "key": "time_loop",
                "label": f"Time loop #{loop_num}",
                "content": "\n".join(loop_lines),
                "source": "world_state",
            }
        )

    # Living World 2-Axis Presence: Main Cast, Tier 1 Role Fixtures,
    # User-Bound Interfaces (e.g. Command Line), and Tier 0 Transient Scene Extras.
    _active_loc_id = location_id
    _resolved_world_id = world_id
    if session is not None and not _active_loc_id:
        _loc_hint = None
        if isinstance(state_snapshot, dict) and isinstance(state_snapshot.get("world_clock"), dict):
            _loc_hint = state_snapshot["world_clock"].get("location")
        _loc_hint = str(_loc_hint or story_location or "").strip()
        if _loc_hint and _resolved_world_id:
            _matched_loc = session.exec(select(Location).where(Location.world_id == _resolved_world_id)).all()
            _loc_hint_low = _loc_hint.lower()
            if active_timeline_id:
                _catalog_locations = catalog.get("locations") if isinstance(catalog, dict) else None
                _matched_loc = [
                    row for row in _matched_loc if isinstance(_catalog_locations, dict) and row.id in _catalog_locations
                ]
            for _cand in _matched_loc:
                if _cand.name and _cand.name.strip().lower() == _loc_hint_low:
                    _active_loc_id = _cand.id
                    break
        if not _active_loc_id and not active_timeline_id and isinstance(location_ids, list) and location_ids:
            _active_loc_id = location_ids[0]
    if session is not None and (_active_loc_id or _resolved_world_id):
        try:
            _loc_row = session.get(Location, _active_loc_id) if _active_loc_id else None
            _eff_wid = (_loc_row.world_id if _loc_row is not None else None) or _resolved_world_id
            if _eff_wid:
                from services.living_world_service import resolve_world_presence

                _wc = (
                    state_snapshot.get("world_clock")
                    if isinstance(state_snapshot, dict) and isinstance(state_snapshot.get("world_clock"), dict)
                    else {}
                )
                _presence_characters = catalog.get("characters") if isinstance(catalog, dict) else None
                _presence_locations = catalog.get("locations") if isinstance(catalog, dict) else None
                _world_pres = resolve_world_presence(
                    session,
                    _eff_wid,
                    tick=_wc.get("tick") if isinstance(_wc.get("tick"), int) else None,
                    phase=_wc.get("time_of_day") or story_time,
                    state_snapshot=state_snapshot if isinstance(state_snapshot, dict) else None,
                    characters=list(_presence_characters.values())
                    if isinstance(_presence_characters, dict)
                    else ([] if active_timeline_id else None),
                    locations=list(_presence_locations.values())
                    if isinstance(_presence_locations, dict)
                    else ([] if active_timeline_id else None),
                )
                _phase_lbl = _wc.get("time_of_day") or story_time or "Now"
                _present = _world_pres.get("by_location", {}).get(_loc_row.id, []) if _loc_row is not None else []
                if viewer != "director" and (active_timeline_id or "scene_character_ids" in state_snapshot):
                    confirmed_ids = set(state_snapshot.get("scene_character_ids") or [])
                    catalog_characters = catalog.get("characters") if isinstance(catalog, dict) else None
                    _present = [
                        card
                        for card in _present
                        if card.get("character_id") in confirmed_ids
                        and (
                            not active_timeline_id
                            or isinstance(catalog_characters, dict)
                            and card.get("character_id") in catalog_characters
                        )
                    ]
                _main_here = [p for p in _present if p.get("cast_tier") != "role"]
                _role_here = [p for p in _present if p.get("cast_tier") == "role"]
                _bound_ifaces = (
                    _world_pres.get("user_bound_interfaces") or []
                    if viewer in ("persona", "director") and cutaway_character_ids is None
                    else []
                )
                if active_timeline_id and viewer != "director":
                    _bound_ifaces = [
                        card
                        for card in _bound_ifaces
                        if isinstance(catalog.get("characters"), dict)
                        and card.get("character_id") in catalog["characters"]
                    ]

                _pres_blocks: list[str] = []
                if _loc_row is not None and _main_here:
                    _lines = [
                        f"- {p['name']}: {p['activity']}" if p.get("activity") else f"- {p['name']}"
                        for p in _main_here[:8]
                    ]
                    _pres_blocks.append(
                        f"[Present at {_loc_row.name} ({_phase_lbl})]\n"
                        + "\n".join(_lines)
                        + "\nOff-Screen Continuity: When greeting or acknowledging the player, naturally reflect what each character was just doing above."
                    )
                if _loc_row is not None and _role_here:
                    _rlines = [
                        f"- {p['name']} ({p.get('role_function') or p.get('activity') or 'Local fixture'})"
                        for p in _role_here[:6]
                    ]
                    _pres_blocks.append(f"[Local Role Fixtures at {_loc_row.name}]\n" + "\n".join(_rlines))
                if _bound_ifaces:
                    _ilines = [
                        f"- {p['name']} (non-living interface bound to {{{{user}}}}): {p.get('role_function') or p.get('activity') or ''}"
                        for p in _bound_ifaces[:4]
                    ]
                    _pres_blocks.append("[Bound Interfaces / Active Mechanics]\n" + "\n".join(_ilines))

                if _pres_blocks:
                    sections.append(
                        {
                            "key": "world_presence",
                            "label": f"Living World Presence ({_phase_lbl})",
                            "content": "\n\n".join(_pres_blocks),
                            "source": "living_world",
                        }
                    )

                # Active Simulation Lenses guidance for this World
                from core.entities import World as _WorldEntity
                from services.chat_utils import infer_world_simulation_lenses

                _w_row = session.get(_WorldEntity, _eff_wid)
                if _w_row is not None and not _w_row.is_shared_bucket:
                    _lenses = infer_world_simulation_lenses(_w_row, characters or ([character] if character else []))
                    _tone = (
                        (_w_row.art_prompts or {}).get("world_tone")
                        if isinstance(getattr(_w_row, "art_prompts", None), dict)
                        else None
                    )
                    if isinstance(_tone, dict) and any(
                        _tone.get(k) for k in ("register", "humor_level", "style_note", "forbidden_anachronisms")
                    ):
                        _tone_lines = []
                        if _tone.get("register"):
                            _tone_lines.append(f"Register: {_tone['register']}")
                        if _tone.get("humor_level"):
                            _tone_lines.append(f"Humor: {_tone['humor_level']}")
                        if _tone.get("style_note"):
                            _tone_lines.append(f"Tone guidance: {_tone['style_note']}")
                        if _tone.get("forbidden_anachronisms"):
                            _fa = _tone["forbidden_anachronisms"]
                            _fa_str = ", ".join(str(x) for x in _fa) if isinstance(_fa, list) else str(_fa)
                            _tone_lines.append(f"Avoid anachronisms/drift: {_fa_str}")
                        sections.append(
                            {
                                "key": "world_tone",
                                "label": "World Tone & Register",
                                "content": "[World Tone & Register]\n" + "\n".join(_tone_lines),
                                "source": "world_state",
                            }
                        )
                    if _lenses:
                        _lens_desc = {
                            "dating_affinity": "Dating/Affinity: honor emotional subtext, trust, vulnerability, and relationship shifts organically.",
                            "ttrpg_mechanics": "TTRPG Mechanics: honor danger, ranks, skills, resource costs, and grounded consequences.",
                            "interface_sandbox": "Interface/Sandbox: honor bound system/artifact rules, commands, and observable world-state changes.",
                        }
                        _lens_lines = [f"- {_lens_desc[l]}" for l in _lenses if l in _lens_desc]
                        if _lens_lines:
                            sections.append(
                                {
                                    "key": "simulation_lenses",
                                    "label": "Active World Simulation Lenses",
                                    "content": "[Active World Lenses]\n" + "\n".join(_lens_lines),
                                    "source": "living_world",
                                }
                            )
        except Exception as _pres_exc:
            logger.warning(
                "living_world_presence_prompt_skipped world_id=%s timeline_id=%s error=%s",
                _resolved_world_id,
                active_timeline_id,
                str(_pres_exc),
            )
            sections.append(
                {
                    "key": "living_world_warning",
                    "label": "Living World Warning",
                    "content": "",
                    "source": "diagnostic_warning",
                    "warning": f"Living world presence/lens context failed: {_pres_exc}",
                }
            )

    if state_snapshot and isinstance(state_snapshot, dict):
        snap_lines: list[str] = []
        clock = state_snapshot.get("world_clock")
        if isinstance(clock, dict):
            day_num = clock.get("day", 1)
            tod = clock.get("time_of_day") or story_time or "Unspecified"
            snap_lines.append(f"World Clock: Day {day_num} · {tod}")
            chrono = clock.get("chronology_log")
            if isinstance(chrono, list) and chrono:
                recent_events = [
                    f"Day {c.get('day', 1)} ({c.get('time', '')}): {c.get('event', '')}"
                    for c in chrono[-3:]
                    if isinstance(c, dict) and c.get("event")
                ]
                if recent_events:
                    snap_lines.append("Recent Canon Timeline: " + " -> ".join(recent_events))
        if state_snapshot.get("character_mood"):
            snap_lines.append(f"Character Mood: {state_snapshot['character_mood']}")
        if state_snapshot.get("current_activity"):
            snap_lines.append(f"Current Activity: {state_snapshot['current_activity']}")
        if state_snapshot.get("character_outfit"):
            snap_lines.append(f"Current Attire/Outfit: {state_snapshot['character_outfit']}")
        if state_snapshot.get("relationship_status"):
            snap_lines.append(f"Relationship Dynamic: {state_snapshot['relationship_status']}")
        rels = state_snapshot.get("relationships")
        if isinstance(rels, list) and rels:
            rel_formatted = []
            for r in rels:
                if isinstance(r, dict) and r.get("target_name") and r.get("status"):
                    aff = f" (affinity {r['affinity']}%)" if isinstance(r.get("affinity"), (int, float)) else ""
                    rel_formatted.append(f"{r['target_name']}: {r['status']}{aff}")
            if rel_formatted:
                snap_lines.append("Relationship Network: " + " | ".join(rel_formatted))
        char_skills = state_snapshot.get("character_skills")
        if isinstance(char_skills, list) and char_skills:
            snap_lines.append(f"Character Skillset: {', '.join(str(s) for s in char_skills)}")
        user_skills = state_snapshot.get("user_skills")
        if isinstance(user_skills, list) and user_skills:
            snap_lines.append(f"Player/User Skillset: {', '.join(str(s) for s in user_skills)}")
        inv = state_snapshot.get("inventory")
        if isinstance(inv, list) and inv:
            snap_lines.append(f"Held Items / Inventory: {', '.join(str(x) for x in inv)}")
        cw_journal = state_snapshot.get("cross_world_journal")
        if isinstance(cw_journal, list) and cw_journal:
            snap_lines.append(
                "Player Cross-World Journal (prior worlds visited by this persona): "
                + " | ".join(str(x)[:160] for x in cw_journal[-3:] if x)
            )
        if state_snapshot.get("scene_summary"):
            snap_lines.append(f"Scene Summary: {state_snapshot['scene_summary']}")
        # Off-screen whereabouts, live location conditions, and active world consequences
        # via the canonical TimelineState helpers (handles both legacy string and dict shapes).
        from services.timeline_state import (
            extract_whereabouts_map,
            normalize_consequence_threads,
            normalize_factions,
            normalize_location_states,
            normalize_scene_extras,
            normalize_world_flags,
            shared_world_flags,
        )

        whereabouts_map = extract_whereabouts_map(state_snapshot)
        if whereabouts_map:
            wb_parts = []
            for info in whereabouts_map.values():
                actor = info.get("actor") or ""
                place = info.get("location") or info.get("station")
                if actor and place:
                    wb_parts.append(f"{actor}@{place}")
            if wb_parts:
                snap_lines.append("Off-screen whereabouts: " + ", ".join(wb_parts[:8]))

        loc_states = normalize_location_states(state_snapshot)
        if loc_states:
            cur_loc_key = (
                str(story_location or (clock.get("location") if isinstance(clock, dict) else "") or "").strip().lower()
            )
            loc_notes = []
            for key, st in loc_states.items():
                if key == cur_loc_key or len(loc_notes) < 3:
                    desc = f"{st['location']}: {st['status']}" + (f" ({st['summary']})" if st.get("summary") else "")
                    loc_notes.append(desc)
            if loc_notes:
                snap_lines.append("Changed Locations: " + " | ".join(loc_notes[:4]))

        world_flags = normalize_world_flags(state_snapshot)
        if world_flags:
            flag_lines = [
                f.get("summary") or f.get("key") for f in world_flags[-5:] if f.get("summary") or f.get("key")
            ]
            if flag_lines:
                snap_lines.append("Active World Consequences: " + " ; ".join(flag_lines))

        # Soft World memory: include explicitly promoted `scope="world"` flags
        # from sibling runs in the same world without leaking timeline-local events.
        if world_id:
            _existing_flag_keys = {str(f.get("key") or "").lower() for f in world_flags}
            _shared = [
                f
                for f in shared_world_flags(session, world_id, exclude_timeline_id=active_timeline_id)
                if str(f.get("key") or "").lower() not in _existing_flag_keys
            ]
            if _shared:
                snap_lines.append(
                    "Shared World Canon Flags: "
                    + " ; ".join(str(f.get("summary") or f.get("key")) for f in _shared[:5])
                )

        threads = [t for t in normalize_consequence_threads(state_snapshot) if t.get("status") != "resolved"]
        if threads:
            thread_lines = [f"[{t['scope']}/{t['status']}] {t['summary']}" for t in threads[-6:]]
            snap_lines.append("Active Consequence Threads (visible to this viewer): " + " | ".join(thread_lines))

        # Narrative POV & present-witness guard: prevents newly arrived NPCs
        # from referencing whispered/pre-arrival secrets and stops 3rd->1st POV drift.
        snap_lines.append(
            "POV & Knowledge Contract: Maintain the same grammatical point of view (e.g. 3rd-person vs 1st-person) "
            "as the preceding assistant turns. Characters who enter mid-scene or were absent when a line was whispered "
            "do NOT know what was said or shown before their arrival unless it is spoken aloud in their presence. "
            "Physical Continuity: Strictly honor permanent traits, injuries, disabilities, or inanimate object status "
            "stated in character cards (e.g. one-armed, blind, relic — never contradict them)."
        )

        factions = normalize_factions(state_snapshot)
        if factions:
            _f_lines = [
                f"{f['name']}: {f['status']} (standing {f['standing']:+d}, heat {f['heat']})"
                + (f" — {f['note']}" if f.get("note") else "")
                for f in factions[:6]
            ]
            snap_lines.append("Faction Standing & Heat: " + " | ".join(_f_lines))

        extras = normalize_scene_extras(state_snapshot)
        if extras:
            extra_lines = [
                f"{e['name']} ({e['role']})" + (f" — {e['vibe']}" if e.get("vibe") else "") for e in extras[:6]
            ]
            snap_lines.append("Transient Scene Extras (ephemeral to this scene): " + ", ".join(extra_lines))

        lens_state = state_snapshot.get("lens_state")
        if isinstance(lens_state, dict) and lens_state:
            iface_state = lens_state.get("interface_sandbox")
            if isinstance(iface_state, dict) and iface_state:
                snap_lines.append(f"Active Interface State: {iface_state}")
            dating_state = lens_state.get("dating_affinity")
            if isinstance(dating_state, dict) and dating_state:
                _parts = [f"{k}: {v}" for k, v in dating_state.items() if v not in (None, "", [], {})]
                if _parts:
                    snap_lines.append("Relationship / Dating Vibe: " + " | ".join(_parts[:4]))
            ttrpg_state = lens_state.get("ttrpg_mechanics")
            if isinstance(ttrpg_state, dict) and ttrpg_state:
                _parts = [f"{k}: {v}" for k, v in ttrpg_state.items() if v not in (None, "", [], {})]
                if _parts:
                    snap_lines.append("TTRPG / Mechanics State: " + " | ".join(_parts[:4]))
        if state_snapshot.get("emotional_tone"):
            snap_lines.append(f"Emotional Tone: {state_snapshot['emotional_tone']}")
        if state_snapshot.get("scene_tension") is not None:
            snap_lines.append(f"Scene Tension: {state_snapshot['scene_tension']}/5")
        if snap_lines:
            sections.append(
                {
                    "key": "state_snapshot",
                    "label": "Live State Snapshot (Statekeeper)",
                    "content": "[Live Scene & Character State]\n" + "\n".join(snap_lines),
                    "source": "world_state",
                }
            )

        crossover_ctx = state_snapshot.get("crossover_context")
        if isinstance(crossover_ctx, str) and crossover_ctx.strip():
            sections.append(
                {
                    "key": "crossover_context",
                    "label": "World Crossover Context",
                    "content": f"[World Crossover & Transmigration Rules]\n{crossover_ctx.strip()}",
                    "source": "world_state",
                }
            )

        fate_enabled = bool(state_snapshot.get("fate_check_enabled", False))
        fate_override = str(state_snapshot.get("fate_outcome_override") or "auto").strip().lower()
        fate_directive = state_snapshot.get("last_fate_directive")
        if (fate_enabled or fate_override != "auto") and isinstance(fate_directive, str) and fate_directive.strip():
            sections.append(
                {
                    "key": "fate_check",
                    "label": "Director Fate / Skill Check",
                    "content": (
                        "[Director Fate / Skill Check Outcome]\n"
                        f"{fate_directive.strip()}\n"
                        "Weave this outcome naturally into the narrative without mentioning dice rolls or game mechanics."
                    ),
                    "source": "world_state",
                }
            )

    if director_directive and director_directive.strip():
        sections.append(
            {
                "key": "director_directive",
                "label": "Director Pacing Directive (System 1)",
                "content": f"[Director Pacing Directive]\n{director_directive.strip()}",
                "source": "world_state",
            }
        )

    if user_directive and user_directive.strip():
        sections.append(
            {
                "key": "user_directive",
                "label": "Player Turn Directive",
                "content": (
                    "[Player Turn Directive]\n"
                    f"{user_directive.strip()}\n"
                    "Incorporate this guidance into the upcoming response, dialogue, or actions naturally in-character."
                ),
                "source": "world_state",
            }
        )

    # Inject the linked Location entity's description into the system prompt
    # so the LLM has rich sensory details about the setting.
    if location_id:
        location_map = catalog.get("locations") if isinstance(catalog, dict) else None
        if active_timeline_id and isinstance(location_map, dict):
            location = location_map.get(location_id)
            if location is None and _context_location_allowed(
                session, location_id, catalog, world_id, active_timeline_id
            ):
                location = session.get(Location, location_id)
        elif active_timeline_id:
            location = None
        else:
            location = session.get(Location, location_id)
        if location:
            loc_parts = [f"[Location: {location.name}]"]
            if location.description:
                loc_parts.append(location.description)
            if location.atmosphere:
                loc_parts.append(f"Atmosphere: {location.atmosphere}")
            if location.tags:
                loc_parts.append(f"Tags: {', '.join(location.tags)}")
            sections.append(
                {
                    "key": "location_detail",
                    "label": f"Location — {location.name}",
                    "content": "\n".join(loc_parts),
                    "source": "lorebook",  # treated as world information
                }
            )

    # Inject multiple Location entities (for story continuation context)
    if location_ids:
        # `chat_context_kwargs` sets BOTH `location_id` and `location_ids` from
        # the single `Chat.location_id` column, so a chat with a linked location
        # rendered the same description twice — once as `[Location: X]` and again
        # inside `[Active Locations]` — on every turn, for every message. The
        # single-id block above is the richer one, so the list block is the
        # right place to drop the overlap.
        extra_ids = [lid for lid in location_ids if lid != location_id]
        if extra_ids:
            if active_timeline_id:
                location_map = catalog.get("locations") if isinstance(catalog, dict) else None
                if isinstance(location_map, dict):
                    locations = [location_map[lid] for lid in extra_ids if lid in location_map]
                else:
                    locations = []
            else:
                locations = session.exec(select(Location).where(Location.id.in_(extra_ids))).all()
            if locations:
                # Compact 1-line atlas index for non-active locations so we don't dump
                # 6,000+ tokens of other locations' full essays into the dynamic tail.
                loc_parts = ["[World Atlas — Other Known Locations]"]
                for loc in locations[:12]:
                    summary = ""
                    if loc.atmosphere:
                        summary = loc.atmosphere.strip()
                    elif loc.description:
                        first_sent = loc.description.strip().split("\n")[0].strip()
                        summary = first_sent[:160].rstrip() + ("…" if len(first_sent) > 160 else "")
                    loc_parts.append(f"- {loc.name}: {summary}" if summary else f"- {loc.name}")
                sections.append(
                    {
                        "key": "story_locations",
                        "label": f"World atlas ({len(locations[:12])} locations)",
                        "content": "\n".join(loc_parts),
                        "source": "world",  # static world atlas belongs in KV-cached prefix
                    }
                )

    if story_genre:
        sections.append(
            {
                "key": "story_genre",
                "label": "Story genre",
                "content": f"Genre: {story_genre}",
                "source": "story_genre",
            }
        )

    if story_pov:
        sections.append(
            {
                "key": "story_pov",
                "label": "Narration perspective",
                "content": f"Narration perspective: write in {story_pov} person. Maintain this perspective consistently.",
                "source": "story_pov",
            }
        )

    if active_timeline_id and viewer != "director":
        story_memory = None
    if story_memory:
        sections.append(
            {
                "key": "story_memory",
                "label": "Global story memory",
                "content": f"[Author's Note / Global Memory]\n{story_memory}",
                "source": "story_memory",
            }
        )

    if story_scenario:
        sections.append(
            {
                "key": "story_scenario",
                "label": "Story scenario",
                "content": f"[Scenario Directive]\n{story_scenario}",
                "source": "story_scenario",
            }
        )

    if story_character_ids:
        characters_content = []
        chars = (
            session.exec(select(Character).where(Character.id.in_(story_character_ids))).all()
            if session is not None
            else []
        )
        if active_timeline_id:
            chars = [
                row for row in chars if _context_character_allowed(session, row, catalog, world_id, active_timeline_id)
            ]
        if active_timeline_id and isinstance(catalog.get("characters"), dict):
            chars = [catalog["characters"].get(row.id, row) for row in chars]
        char_map = {
            row.id: _context_copy_character(
                row,
                public=viewer != "director" and row.id != active_character_id,
                strip_opening=bool(active_timeline_id),
            )
            for row in chars
        }
        for char_id in story_character_ids:
            char = char_map.get(char_id)
            # Skip anyone already emitted as a full card above. This block
            # re-renders the same four fields, so on any chat with a primary
            # character it was duplicating that character's prose in the paid
            # system prompt. The card is the richer rendering (it honours
            # `system_prompt`), so it wins.
            if not char or char.id in emitted_character_ids:
                continue
            char_text = f"Character: {char.name}\n"
            if char.description:
                char_text += f"Description: {char.description}\n"
            if char.personality:
                char_text += f"Personality: {char.personality}\n"
            if char.scenario:
                char_text += f"Scenario: {char.scenario}\n"
            characters_content.append(char_text)
        if characters_content:
            sections.append(
                {
                    "key": "story_characters",
                    "label": f"Story characters ({len(characters_content)})",
                    "content": "\n\n".join(characters_content),
                    "source": "story_characters",
                }
            )

    # Character long-term memories are private to their identified actor.
    if character_id and (viewer == "director" or viewer == f"character:{character_id}"):
        try:
            from services.rag_pipeline import search_memories

            _mem_query = _memory_query or _lorebook_query or ""
            _mem_top_k = 10

            _memories = search_memories(
                session,
                character_id,
                _mem_query,
                limit=_mem_top_k,
                q_vec=_q_vec if _mem_query == _lorebook_query else None,
                q_vec_computed=_mem_query == _lorebook_query,
                timeline_id=active_timeline_id,
                **({"viewer": viewer, "catalog": catalog} if active_timeline_id else {}),
            )
            if viewer not in ("director", f"character:{character_id}"):
                _memories = []
            if _memories:
                mem_block = "\n".join(f"- {m.content}" for m in _memories)
                sections.append(
                    {
                        "key": "character_memories",
                        "label": f"Character memories ({len(_memories)} retrieved)",
                        "content": f"[Relevant Memories]\n{mem_block}",
                        "source": "character_memories",
                    }
                )
        except Exception as _mem_err:
            logger.warning("character_memory_injection_failed: %s", str(_mem_err))

    # Template substitution runs LAST, over every section. It used to run right
    # after the character/override blocks — before the lorebook, world-state,
    # location, scenario and character sections were appended — and to be limited
    # to a five-`source` allowlist. So twelve of the seventeen sections, and in
    # particular `story_scenario` (the one template that is *written* with
    # `{{user}}`), reached the model with its macros unexpanded.
    if sections:
        from services.chat_utils import substitute_tavern_vars

        # {{original}} is ST's "prompt an override would replace" macro, so it
        # resolves to the primary character's assembled prompt.
        original_prompt = ""
        if primary_char is not None:
            original_prompt = primary_char.system_prompt or build_character_system_prompt(primary_char) or ""

        for section in sections:
            section["content"] = substitute_tavern_vars(
                section["content"],
                char=(primary_char.name if primary_char else "") or "",
                user=persona_name or "User",
                persona_description=persona_description or "",
                original=original_prompt,
            )

    return sections


def speaker_context(messages: list, session=None) -> tuple[dict[str, str], int]:
    """Who is speaking in this transcript, as `(id -> name, distinct speakers)`.

    Both answers come from the messages themselves rather than from the chat's
    character list, because that is what actually determines whether an
    `assistant` turn is ambiguous: a group chat stores `character_id` per
    message, and a CHAR row for a character that is not the chat's primary is
    indistinguishable from one that is unless the name is sent with it.

    Derived from the data rather than passed in, so every caller gets it for
    free — the four copies of the turn mapping this replaces each had the
    messages in hand and none of them used them.

    One extra query, and only when there is more than one distinct speaker,
    which is the only case the result is needed for.
    """
    ids: set[str] = set()
    for msg in messages or []:
        if isinstance(msg, dict):
            value = msg.get("character_id")
        else:
            value = getattr(msg, "character_id", None)
        if value:
            ids.add(value)

    names: dict[str, str] = {}
    if len(ids) > 1 and session is not None:
        from core.entities import Character

        rows = session.exec(select(Character).where(Character.id.in_(list(ids)))).all()
        for row in rows:
            if row.name:
                names[row.id] = row.name
    return names, len(ids)


def context_trace_digest(
    *,
    system_prompt: str,
    sections: list[dict[str, Any]],
    turns: list[dict[str, Any]],
    input_messages: list,
    speaker_names: dict[str, str] | None,
    speaker_total: int,
    roleplay_config: dict | None,
    max_context_tokens: int,
) -> dict[str, Any]:
    """A compact record of what a context build actually produced.

    Size counts and labels, never the text itself. A digest rather than a full
    copy of the payload is deliberate — this is stamped onto a message row, and
    a chapter of prose per turn would multiply every reply's storage by the
    length of the conversation. What the inspector needs to answer "why did it
    reply like that?" is WHICH turns were present, WHICH were dropped, and what
    each one WAS — and none of that needs the words.

    Caps on the lists keep a pathological chat from writing an unbounded blob
    onto one row. A truncated trace says so rather than pretending to be
    complete, which is the whole point of it existing.
    """
    from config import get_roleplay_context_config

    if roleplay_config is None:
        roleplay_config = get_roleplay_context_config()

    # Which stored messages became turns at all, and which were skipped, is a
    # per-input record rather than something recoverable from the output: a
    # skipped turn leaves no row to count.
    dropped: list[str] = []
    seen_ids = {t.get("_id") for t in turns}
    for msg in input_messages or []:
        msg_id = msg.get("id") if isinstance(msg, dict) else getattr(msg, "id", None)
        if not msg_id or msg_id in seen_ids:
            continue
        meta = (
            msg.get("message_metadata", {}) if isinstance(msg, dict) else (getattr(msg, "message_metadata", None) or {})
        )
        # `world_state` is derived state, rebuilt from the world on every build,
        # so its absence from the turns is correct and reporting it would make
        # every trace claim something was dropped. Anything else disappearing is
        # worth showing.
        if meta.get("source") == "world_state":
            continue
        dropped.append(meta.get("source") or "unknown")

    capped_turns = turns[-TRACE_TURN_LIMIT:]
    capped_sections = sections[:TRACE_SECTION_LIMIT]

    section_digests = []
    for sec in capped_sections:
        c = sec.get("content") or ""
        section_digests.append(
            {
                "key": sec.get("key"),
                "label": sec.get("label"),
                "source": sec.get("source"),
                "chars": len(c),
                "tokens": _estimate_cached(c) if c else 0,
            }
        )

    turn_digests = []
    for t in capped_turns:
        c = t.get("content") or ""
        turn_digests.append(
            {
                "role": t.get("role"),
                "label": (((c).strip())[:TRACE_CONTENT_PREVIEW] if c.strip() else None),
                "kind": t.get("_kind"),
                "pinned": bool(t.get("_pinned")),
                "chars": len(c),
                "tokens": _estimate_cached(c) if c else 0,
            }
        )

    sys_tok = _estimate_cached(system_prompt or "") if system_prompt else 0
    turns_tok = sum(t["tokens"] for t in turn_digests)

    # Compute breakdown sums by functional category
    tok_char = sum(
        s["tokens"]
        for s in section_digests
        if s.get("source") in ("character", "char_append", "chat_append", "persona")
        or s.get("key") in ("character", "persona", "scenario")
    )
    tok_lore = sum(
        s["tokens"]
        for s in section_digests
        if "lorebook" in str(s.get("source", "")).lower()
        or "lorebook" in str(s.get("key", "")).lower()
        or "location" in str(s.get("key", "")).lower()
    )
    tok_state = sum(
        s["tokens"]
        for s in section_digests
        if s.get("source") == "world_state"
        or s.get("key")
        in ("state_snapshot", "director_directive", "user_directive", "world_state", "location_state", "fate_check")
    )
    tok_system_base = max(0, sys_tok - (tok_char + tok_lore + tok_state))

    trace: dict[str, Any] = {
        "v": 1,
        "config": {
            "label_speakers": bool(roleplay_config.get("label_speakers", True)),
            "narrator_prefix": roleplay_config.get("narrator_prefix", "[Narration]"),
            "image_prefix": roleplay_config.get("image_prefix", "[Scene]"),
        },
        "speakers": {
            "count": max(speaker_total, 1),
            "named": sorted({n for n in (speaker_names or {}).values() if n}),
        },
        "sections": section_digests,
        "turns": turn_digests,
        "tokens_breakdown": {
            "system": tok_system_base,
            "character": tok_char,
            "lorebooks": tok_lore,
            "state": tok_state,
            "turns": turns_tok,
        },
        "total_input_tokens": sys_tok + turns_tok,
        "dropped": dropped,
        "budget_tokens": max_context_tokens,
        "static_prefix_tokens": estimate_tokens(
            "\n\n".join(s["content"] for s in sections if s.get("source") not in _DYNAMIC_TAIL_SOURCES)
        ),
        "dynamic_tail_tokens": estimate_tokens(
            "\n\n".join(s["content"] for s in sections if s.get("source") in _DYNAMIC_TAIL_SOURCES)
        ),
        "system_prompt_chars": len(system_prompt or ""),
        "system_prompt_tokens": sys_tok,
        "truncated": len(turns) > TRACE_TURN_LIMIT or len(sections) > TRACE_SECTION_LIMIT,
    }
    return trace


def llm_turn_for(
    msg,
    *,
    speaker_names: dict[str, str] | None = None,
    participants: int = 1,
    roleplay_config: dict | None = None,
    as_user: bool = False,
) -> dict[str, Any] | None:
    """The LLM-payload turn for one stored message, or None to skip it.

    One implementation, and the reason it is a function is that it used to be
    four copies of the same if/elif — `build_chat_context_with_sections` at 1144,
    `chats.py`'s suggest assembly at 2075, its import path at 1929, and
    `orchestrator_service.py`'s follow-up rebuild at 529. They had already
    drifted: one mapped narrator to `system`, one dropped it, one wrapped system
    messages in brackets, and NONE of them carried the speaker. So a group chat
    reached the model as a wall of anonymous `assistant` turns, and the
    `MessageKind` refinement — the thing that fixed the pruning exemption — was
    computed, used for pruning, and then stripped before the payload went out.

    The rules, in order:

    * `kind` decides the channel, not `role`. A narrator turn and an image turn
      are stored as `role=SYSTEM` for rendering, and sending them as
      `role: "system"` is the bug: on the Google path, `translate_messages_google`
      concatenates EVERY system message into the system prompt and drops it from
      the conversation, so a narration is torn out of its chronological place
      and appended to the end of the instructions, unmarked. Both are now
      `assistant` turns with a label, which keeps their position and tells the
      model what they are.
    * The speaker's name prefixes their turn whenever a chat has more than one
      participant. In a single-character chat the character's name is the whole
      subject of the system prompt, so labelling every turn is noise.
    * `world_state` markers are dropped — they are derived state, rebuilt from
      the world on every context build, and re-sending them makes the model
      treat its own summary as history.

    `as_user` mirrors the two speaking channels instead of mapping them
    straight. The suggest-reply and impersonate paths ask the model to write as
    the USER, so from its perspective a prior user message is `assistant` and a
    character message is the `user` it is replying to. That is the same rule with
    two labels swapped, so it is a parameter here rather than a fourth copy of
    the if/elif — which is what it was, and the copies had already drifted on
    how they treated narrator turns.

    `participants` is a COUNT, not a list, so a caller that only knows how many
    characters are in play can call this without loading them.
    """
    import config as app_config

    if roleplay_config is None:
        roleplay_config = app_config.get_roleplay_context_config()

    if isinstance(msg, dict):
        role = msg.get("role")
        content = msg.get("content", "")
        meta = msg.get("message_metadata", {}) or {}
        kind = msg.get("kind")
        character_id = msg.get("character_id")
    else:
        role = getattr(msg, "role", None)
        content = getattr(msg, "content", "") or ""
        meta = getattr(msg, "message_metadata", None) or {}
        kind = getattr(msg, "kind", None)
        character_id = getattr(msg, "character_id", None)

    role_value = getattr(role, "value", role)
    kind_value = getattr(kind, "value", kind)

    if meta.get("source") == "world_state":
        return None

    if kind_value == MessageKind.CHAPTER_DIVIDER.value:
        return None

    if role_value == MessageRole.STORY.value or kind_value == MessageKind.PROSE.value:
        if not content:
            return None
        is_cutaway = bool(meta.get("is_cutaway")) or meta.get("visibility") == "offscreen_cutaway"
        if is_cutaway:
            loc_label = str(meta.get("cutaway_location_label") or "Off-screen").strip()
            cast_labels = meta.get("cutaway_character_names") or []
            cast_str = f", Cast: {', '.join(str(c) for c in cast_labels if c)}" if cast_labels else ""
            return {
                "role": "assistant",
                "content": (
                    f"[OFF-SCREEN CUTAWAY — DRAMATIC IRONY (Location: {loc_label}{cast_str}): "
                    "Neither {{user}} nor on-scene characters who were absent witnessed this. "
                    "Use ONLY for off-screen world continuity; do NOT treat {{user}} or absent cast "
                    f"as knowing these events unless they witness or hear rumors of them.]\n{content}"
                ),
            }
        return {"role": "assistant", "content": f"[NARRATIVE SCENE]\n{content}"}

    label_speakers = bool(roleplay_config.get("label_speakers", True))

    if role_value == MessageRole.USER.value:
        if not content:
            return None
        # Mirrored only when the model is the one speaking as the user.
        return {"role": "assistant" if as_user else "user", "content": content}

    if role_value == MessageRole.CHAR.value:
        if not content:
            return None
        if as_user:
            return {"role": "user", "content": content}
        if label_speakers and participants > 1:
            name = (speaker_names or {}).get(character_id) if character_id else None
            if name:
                return {"role": "assistant", "content": f"{name}: {content}"}
        return {"role": "assistant", "content": content}

    if role_value == MessageRole.SYSTEM.value:
        if not content:
            return None
        if kind_value == MessageKind.NARRATOR.value:
            prefix = roleplay_config.get("narrator_prefix", "[Narration]")
            # An empty prefix means "send it bare", which is what a caller who
            # has taught the model the convention wants.
            return {
                "role": "assistant",
                "content": f"{prefix} {content}" if prefix else content,
            }
        if kind_value == MessageKind.IMAGE.value:
            prefix = roleplay_config.get("image_prefix", "[Scene]")
            return {
                "role": "assistant",
                "content": f"{prefix} {content}" if prefix else content,
            }
        if meta.get("source") == "narrator":
            # A narrator row written before `kind` existed. Same treatment, so
            # an old transcript does not silently keep the hoisting bug.
            prefix = roleplay_config.get("narrator_prefix", "[Narration]")
            return {
                "role": "assistant",
                "content": f"{prefix} {content}" if prefix else content,
            }
        # A plain system turn (an injected note, an imported marker) is the one
        # case that really is an instruction.
        return {"role": "system", "content": content}

    return None


def build_chat_context(
    session: Session,
    messages: list,
    **kwargs: Any,
) -> tuple[str, list[dict[str, Any]]]:
    """
    Build the complete chat context.
    Returns: (system_prompt, messages_list)

    Args:
        system_prompt_override: Replaces the character card entirely.
        append_system_prompt:   Extra instructions injected after the character
                                block (sourced from chat.append_system_prompt).
        persona_description:    Description of the user's persona — who they are
                                in this roleplay (sourced from chat.persona_description).
        max_context_tokens: Maximum token budget for the full context window.
    """
    system_prompt, all_msgs, _sections = build_chat_context_with_sections(session, messages, **kwargs)
    return system_prompt, all_msgs


def build_chat_context_with_sections(
    session: Session,
    messages: list,
    characters: list = None,
    lorebook_ids: list[str] = None,
    max_context_tokens: int | None = None,
    persona_name: str | None = None,
    persona_description: str | None = None,
    world_role: str | None = None,
    world_id: str | None = None,
    story_time: str | None = None,
    story_location: str | None = None,
    location_id: str | None = None,
    system_prompt_override: str | None = None,
    append_system_prompt: str | None = None,
    agent_variant_prompt: str | None = None,
    authors_note: str | None = None,
    authors_note_depth: int | None = None,
    story_genre: str | None = None,
    story_memory: str | None = None,
    story_pov: str | None = None,
    story_scenario: str | None = None,
    story_character_ids: list[str] | None = None,
    active_character_id: str | None = None,
    character_id: str | None = None,
    location_ids: list[str] | None = None,
    world_name: str | None = None,
    world_description: str | None = None,
    include_roleplay_default: bool = True,
    trace_out: dict[str, Any] | None = None,
    state_snapshot: dict[str, Any] | None = None,
    director_directive: str | None = None,
    user_directive: str | None = None,
    skip_reranker: bool = False,
    active_timeline_id: str | None = None,
    viewer: str | None = None,
    catalog: dict | None = None,
    public_cast: list[dict[str, Any]] | None = None,
    cutaway_character_ids: list[str] | None = None,
    cutaway_location_id: str | None = None,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Build the complete chat context AND the sections it was assembled from.

    ``trace_out`` is an out-param, not a return value. Pass a dict and it is
    filled with a digest of exactly what was assembled — which sections, which
    turns, what was dropped and why, and which speaker each one is — taken
    BEFORE the internal ``_pinned`` / ``_kind`` / ``_id`` keys are stripped, so
    it is the only place that information still exists. An out-param rather
    than a fourth return element because this function has two async wrappers
    and a dozen callers, and a reply inspector is not a reason to touch all of
    them.

    Same function as :func:`build_chat_context`, returning a third element: the
    per-section breakdown. It exists because a caller that wanted both used to
    pay for two assemblies — `build_system_prompt_sections` runs an embedding
    forward pass and two pgvector queries, and `build_chat_context` runs it again
    internally. `GET /chats/{id}/system-prompt` did exactly that, and the
    breakdown it returned was the one built WITHOUT `messages` (so with a
    lorebook query that had no conversation in it) and was then discarded, while
    the prompt beside it came from the second pass. One pass, one answer.
    """
    raw_messages = list(messages or [])
    explicit_viewer = viewer is not None
    legacy_direct_prompt = (
        not explicit_viewer
        and not active_timeline_id
        and active_character_id is None
        and character_id is None
        and bool(characters)
        and cutaway_character_ids is None
    )
    viewer = viewer or (
        f"character:{active_character_id}"
        if active_character_id
        else f"character:{character_id}"
        if character_id
        else "persona"
    )
    if cutaway_character_ids is not None:
        viewer = "persona"
    if viewer not in ("persona", "director") and not (
        isinstance(viewer, str) and viewer.startswith("character:") and viewer.removeprefix("character:")
    ):
        from core.exceptions import ValidationError

        raise ValidationError("Unknown world-knowledge viewer.", field="viewer")
    catalog = _context_catalog(session, world_id, state_snapshot, active_timeline_id, catalog)
    if cutaway_character_ids is None:
        target = active_character_id or (viewer.removeprefix("character:") if viewer.startswith("character:") else None)
        if target:
            _select_context_actor(
                session,
                owner=None,
                workspace="chat",
                characters=list(characters or []),
                snapshot=state_snapshot if isinstance(state_snapshot, dict) else {},
                catalog=catalog,
                world_id=world_id,
                timeline_id=active_timeline_id,
                active_character_id=target,
                viewer=viewer,
                cutaway_character_ids=None,
            )
            active_character_id = target
            if viewer == f"character:{target}":
                character_id = target
    messages = _visible_prompt_messages(
        raw_messages,
        viewer=viewer,
        cutaway_character_ids=cutaway_character_ids,
    )
    # Resolve the budget from the model that will answer, unless the caller
    # pinned one. This is what makes a 32k model actually receive 30k of
    # history instead of the old global 4096.
    if max_context_tokens is None:
        max_context_tokens = max_context_tokens or default_context_budget("chat_reply", session=session)
    # Build a lorebook query string from recent conversation for semantic matching
    _lorebook_query = ""
    if persona_name:
        _lorebook_query += f"{persona_name} "
    if story_location:
        _lorebook_query += f"{story_location} "
    if story_time:
        _lorebook_query += f"{story_time} "
    # Add the last few message contents for richer context.
    #
    # Reads through `_msg_field` so the two story paths, which pass dicts, are
    # included. This single `getattr` was the whole bug: for a dict it returned
    # None, `recent` was always empty, and the query stayed "" — see
    # `_msg_field`. The tail-biased slice is `_lorebook_query_text`.
    if messages:
        recent = [m for m in messages[-6:] if _msg_field(m, "role") in (MessageRole.USER, MessageRole.CHAR)]
        # Newest FIRST, joined with a separator the embedding model actually
        # tokenises. This looks like a cosmetic change and is not: the six
        # message tails total ~3 KB, `EmbeddingService` calls `model.encode`
        # with no `max_seq_length`, and sentence-transformers silently truncates
        # to 512 tokens. Ordered oldest-first — as this was — the embedding was
        # of the *oldest* of the last six messages and never contained the
        # user's actual turn, so on a long chat lorebook activation keyed on
        # stale context.
        _lorebook_query += " ".join(text for text in (_lorebook_query_text(m) for m in reversed(recent)) if text)

    sections = build_system_prompt_sections(
        session,
        characters=characters,
        lorebook_ids=lorebook_ids,
        persona_name=persona_name,
        persona_description=persona_description,
        world_role=world_role,
        world_id=world_id,
        story_time=story_time,
        story_location=story_location,
        location_id=location_id,
        system_prompt_override=system_prompt_override,
        append_system_prompt=append_system_prompt,
        agent_variant_prompt=agent_variant_prompt,
        _lorebook_query=_lorebook_query or None,
        story_genre=story_genre,
        story_memory=story_memory,
        story_pov=story_pov,
        story_scenario=story_scenario,
        story_character_ids=story_character_ids,
        active_character_id=active_character_id,
        character_id=character_id,
        _memory_query=_lorebook_query or None,
        location_ids=location_ids,
        world_name=world_name,
        world_description=world_description,
        include_roleplay_default=include_roleplay_default,
        state_snapshot=state_snapshot,
        director_directive=director_directive,
        user_directive=user_directive,
        skip_reranker=skip_reranker,
        active_timeline_id=active_timeline_id,
        viewer=None if legacy_direct_prompt else viewer,
        catalog=catalog,
        public_cast=public_cast,
        cutaway_character_ids=cutaway_character_ids,
        cutaway_location_id=cutaway_location_id,
    )
    system_prompt = "\n\n".join(s["content"] for s in sections)

    # ── Example dialogue (mes_example) → injected as real message history ──
    # Placed at the very start of the conversation so models treat them as
    # demonstrations of the character's voice, not as system instructions.
    # Wrapped in a lightweight "example session" marker so the model knows
    # these are illustrative, not real prior turns.
    example_messages: list[dict[str, str]] = []
    primary_char = (characters or [None])[0]
    if primary_char and not system_prompt_override and getattr(primary_char, "mes_example", None):
        raw_examples = parse_mes_example(
            primary_char.mes_example,
            char_name=primary_char.name or "Character",
            user_name=persona_name or "User",
        )
        if raw_examples:
            # Wrap with a system marker so the model understands these are
            # demonstrations, not real history.
            example_messages.append(
                {
                    "role": "system",
                    "content": "[Example dialogue — the following exchanges demonstrate the character's voice and style. They are not part of the current conversation.]",
                }
            )
            example_messages.extend(raw_examples)
            example_messages.append(
                {
                    "role": "system",
                    "content": "[End of example dialogue. The actual conversation begins now.]",
                }
            )

    speaker_names, speaker_total = speaker_context(messages, session)

    # Read once per context build rather than per message: it is a config read
    # behind a `get_config()` merge, and the loop below touches it per turn.
    import config as app_config

    roleplay_config = app_config.get_roleplay_context_config()

    msg_list = []
    for msg in messages:
        if isinstance(msg, dict):
            role = msg.get("role")
            content = msg.get("content", "")
            meta = msg.get("message_metadata", {})
            if meta.get("source") == "world_state":
                continue
        else:
            meta = getattr(msg, "message_metadata", None) or {}
            if meta.get("source") == "world_state":
                continue
            turn = llm_turn_for(
                msg,
                speaker_names=speaker_names,
                participants=max(speaker_total, 1),
                roleplay_config=roleplay_config,
            )
            if turn is None:
                continue
            kind = getattr(msg, "kind", None)
            is_pinned = bool(getattr(msg, "pinned", False) or meta.get("pinned"))
            # Serialize `kind` so prune_context can treat narrator/image/tool
            # messages as prunable conversation turns instead of exempt
            # "system" messages. The turn's own `role` is what goes to the
            # provider; this is the pruning hint, and it is no longer derived
            # from the role — see `llm_turn_for`.
            msg_list.append(
                {
                    **turn,
                    "_pinned": is_pinned,
                    "_kind": kind.value if kind else None,
                    "_id": getattr(msg, "id", None),
                }
            )
            continue

        if meta.get("source") == "world_state":
            continue
        if role == "user" or role == "assistant" or role == "system":
            is_pinned = bool(meta.get("pinned"))
            msg_list.append({"role": role, "content": content, "_pinned": is_pinned, "_id": msg.get("id")})

    static_sections = [s for s in sections if s.get("source") not in _DYNAMIC_TAIL_SOURCES]
    dynamic_sections = [s for s in sections if s.get("source") in _DYNAMIC_TAIL_SOURCES]
    static_system_prompt = "\n\n".join(s["content"] for s in static_sections)
    dynamic_tail_prompt = "\n\n".join(s["content"] for s in dynamic_sections)

    if msg_list and static_system_prompt and dynamic_tail_prompt:
        all_msgs = [{"role": "system", "content": static_system_prompt}] + example_messages + msg_list
    elif system_prompt:
        all_msgs = [{"role": "system", "content": system_prompt}] + example_messages + msg_list
        dynamic_tail_prompt = ""
    else:
        all_msgs = example_messages + msg_list

    all_msgs = prune_context(all_msgs, max_context_tokens)

    # Dynamic Per-Turn Tail (RAG lorebook hits, live world_clock/state_snapshot,
    # living-world presence, character memories, Director directives): injected
    # right before the latest user message AFTER pruning so the static system
    # prefix + historical conversation stay byte-identical for provider KV caching.
    if dynamic_tail_prompt:
        tail_msg = {
            "role": "system",
            "content": f"[Live Scene Context — Current Turn]\n{dynamic_tail_prompt}",
        }
        last_user_idx = next(
            (i for i in range(len(all_msgs) - 1, -1, -1) if all_msgs[i].get("role") == "user"),
            None,
        )
        if last_user_idx is not None:
            all_msgs.insert(last_user_idx, tail_msg)
        else:
            all_msgs.append(tail_msg)

    # Author's Note — deliberately injected AFTER pruning so a note the user
    # wrote always survives, even in long chats. Depth N places it N messages
    # from the tail (SillyTavern convention); depth 0 pins it to the very end.
    if authors_note and authors_note.strip():
        depth = max(0, authors_note_depth if authors_note_depth is not None else 4)
        floor = 1 if all_msgs and all_msgs[0].get("role") == "system" else 0
        insert_at = max(floor, len(all_msgs) - min(depth, len(all_msgs)))
        all_msgs.insert(
            insert_at,
            {
                "role": "system",
                "content": f"[Author's Note]\n{authors_note.strip()}",
            },
        )

    if isinstance(trace_out, dict):
        trace_out.update(
            context_trace_digest(
                system_prompt=system_prompt,
                sections=sections,
                turns=all_msgs,
                input_messages=messages,
                speaker_names=speaker_names,
                speaker_total=speaker_total,
                roleplay_config=roleplay_config,
                max_context_tokens=max_context_tokens,
            )
        )

    # Strip the internal _pinned/_kind/_id helper keys before returning so
    # unknown fields never leak into provider-bound LLM payloads.
    for m in all_msgs:
        m.pop("_pinned", None)
        m.pop("_kind", None)
        m.pop("_id", None)

    return system_prompt, all_msgs, sections


async def build_chat_context_async(
    messages: list,
    **kwargs: Any,
) -> tuple[str, list[dict[str, Any]]]:
    """Run build_chat_context off the event loop with a dedicated session.

    The context build runs local SBERT embedding (CPU-bound) plus pgvector
    semantic queries; executing it on the event loop stalls every other
    request. A fresh session is opened inside the worker thread so no
    request-scoped session is ever touched from another thread — callers
    must NOT pass their own session here.
    """
    system_prompt, msg_list, _sections = await build_chat_context_with_sections_async(messages, **kwargs)
    return system_prompt, msg_list


async def build_chat_context_with_sections_async(
    messages: list,
    **kwargs: Any,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """`build_chat_context` off the event loop, plus its section breakdown.

    See :func:`build_chat_context_with_sections` for why the third element is
    worth a separate entrypoint rather than a flag on `build_chat_context_async`.
    """
    import asyncio

    from infrastructure.database import get_session_sync

    def _run() -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        with get_session_sync() as ctx_session:
            return build_chat_context_with_sections(ctx_session, messages, **kwargs)

    return await asyncio.to_thread(_run)


def _chat_story_character_ids(chat) -> list[str] | None:
    """Every character id a chat involves: the primary one plus any extras.

    Returns None when the chat has no character at all, which is what
    `build_chat_context` treats as "no story character block".
    """
    if chat is None:
        return None
    ids: list[str] = []
    primary = getattr(chat, "character_id", None)
    if primary:
        ids.append(primary)
    for extra in getattr(chat, "additional_character_ids", None) or []:
        if extra and extra not in ids:
            ids.append(extra)
    return ids or None


def _merge_ordered(*groups) -> list[str]:
    """Union of id lists, first occurrence wins, order preserved.

    Membership is additive everywhere it is merged — a chat's own picks, then
    its characters', then the World's — so a user who attached a lorebook
    explicitly always gets it first and nothing is ever silently reordered.
    """
    out: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for value in group or []:
            if value and value not in seen:
                seen.add(value)
                out.append(value)
    return out


def _character_lorebook_ids(characters, *, include_embedded: bool = False) -> list[str]:
    out: list[str] = []
    for character in characters or []:
        for lid in getattr(character, "lorebook_ids", None) or []:
            if lid and lid not in out:
                out.append(lid)
        if include_embedded:
            embedded_lid = getattr(character, "embedded_lorebook_id", None)
            if embedded_lid and embedded_lid not in out:
                out.append(embedded_lid)
    return out


def _resolve_world(chat, session):
    """The World that owns this chat, or `None`.

    Needs a session because the id lives on the row. Callers that cannot pass
    one (the impersonation path, historically) get the chat's own context
    unchanged rather than an error — a missing World must never be worse than
    the behaviour before Worlds existed.
    """
    world_id = getattr(chat, "world_id", None)
    if not world_id or session is None:
        return None
    from core.entities import World

    return session.get(World, world_id)


def _world_contribution(session, world, *, catalog=None, timeline_id=None) -> tuple[list[str], list[str], str | None]:
    """Resolve the world contribution at the life's adopted catalog revision."""
    if world is None:
        return [], [], None
    world_id = getattr(world, "id", None)
    if timeline_id:
        if not isinstance(catalog, dict):
            return [], [], None
        lorebooks = catalog.get("lorebooks") if isinstance(catalog.get("lorebooks"), dict) else {}
        locations = catalog.get("locations") if isinstance(catalog.get("locations"), dict) else {}
        scenarios = catalog.get("scenarios") if isinstance(catalog.get("scenarios"), dict) else {}
    elif isinstance(catalog, dict) and all(key in catalog for key in ("lorebooks", "locations", "scenarios")):
        lorebooks = catalog.get("lorebooks") or {}
        locations = catalog.get("locations") or {}
        scenarios = catalog.get("scenarios") or {}
    elif session is not None:
        from core.entities import Lorebook, Location
        from services.world_ownership import members_of, world_scenario

        lorebooks = {row.id: row for row in members_of(session, world_id, Lorebook)}
        locations = {row.id: row for row in members_of(session, world_id, Location)}
        scenario = world_scenario(session, world_id)
        scenarios = {scenario.id: scenario} if scenario is not None else {}
    else:
        return [], [], None

    world_lorebook_ids = list(lorebooks)
    world_location_ids = list(locations)
    ordered_scenarios = sorted(
        scenarios.values(),
        key=lambda row: (
            0 if getattr(row, "is_primary", False) else 1,
            getattr(row, "variant_index", None) or 0,
            str(getattr(row, "created_at", None) or ""),
            getattr(row, "id", ""),
        ),
    )
    scenario = ordered_scenarios[0] if ordered_scenarios else None
    world_scenario_text = getattr(scenario, "prompt_template", None) if scenario is not None else None
    return world_lorebook_ids, world_location_ids, world_scenario_text


def _filter_granted_lorebooks(session, lorebook_ids, scope_world_id):
    """Drop foreign books with no crossover grant into the scope world.

    The read-time half of the border: write-time gates refuse NEW attaches,
    but a grant revoked (or an ingredient re-homed) after the fact must stop
    injecting bytes into prompts without blanking the chat/story that
    references it. Same-world and bucket-ENTITY books pass (bucket books are
    deliberately worldless); dangling ids pass through untouched (the
    retrieval layer already tolerates them). Drops are logged, never silent.
    """
    if session is None or not lorebook_ids or not scope_world_id:
        return lorebook_ids
    from core.entities import Lorebook
    from services.world_ownership import crossover_grant, is_shared_bucket_world

    kept = []
    for book_id in lorebook_ids:
        book = session.get(Lorebook, book_id)
        if book is None:
            kept.append(book_id)
            continue
        bw = getattr(book, "world_id", None)
        if not bw or bw == scope_world_id or is_shared_bucket_world(session, bw):
            kept.append(book_id)
            continue
        if crossover_grant(session, bw, scope_world_id) is not None:
            kept.append(book_id)
            continue
        logger.info("lorebook_dropped_no_grant", lorebook_id=book_id, book_world_id=bw, scope_world_id=scope_world_id)
    return kept


def _filter_context_lorebooks(session, lorebook_ids, catalog, world_id, timeline_id):
    if not timeline_id:
        return list(lorebook_ids or [])
    books = catalog.get("lorebooks") if isinstance(catalog, dict) else None
    if not isinstance(books, dict):
        return []
    kept = []
    for book_id in lorebook_ids or []:
        if book_id in books:
            kept.append(book_id)
            continue
        book = session.get(Lorebook, book_id) if session is not None else None
        book_world = getattr(book, "world_id", None) if book is not None else None
        if not book_world or book_world == world_id or session is None:
            continue
        from services.world_ownership import crossover_grant, is_shared_bucket_world

        if is_shared_bucket_world(session, book_world) or crossover_grant(session, book_world, world_id):
            kept.append(book_id)
    return kept


_CONTEXT_CATALOG_KINDS = ("character", "location", "scenario", "persona", "lorebook", "lorebook_entry", "edge")


def _context_catalog(session, world_id, snapshot, timeline_id, supplied=None) -> dict:
    if isinstance(supplied, dict):
        return supplied
    if session is None or not world_id:
        return {}
    try:
        from services.world_architect.additions import catalog_at, revision_of

        revision = revision_of(snapshot) if timeline_id else None
        return catalog_at(session, world_id, revision, kinds=_CONTEXT_CATALOG_KINDS)
    except Exception as exc:
        logger.warning("context_catalog_failed world_id=%s timeline_id=%s error=%s", world_id, timeline_id, exc)
        if timeline_id:
            return {
                "world_id": world_id,
                "revision": None,
                "characters": {},
                "locations": {},
                "scenarios": {},
                "personas": {},
                "lorebooks": {},
                "lorebook_entries": {},
                "edges": {},
            }
        return {}


def _context_character_allowed(session, character, catalog, world_id, timeline_id) -> bool:
    if not timeline_id and not isinstance(catalog, dict):
        return True
    if not timeline_id and not catalog:
        return True
    if not isinstance(catalog, dict) or not isinstance(catalog.get("characters"), dict):
        return not timeline_id
    character_id = getattr(character, "id", None)
    if character_id in catalog["characters"]:
        return True
    foreign_world_id = getattr(character, "world_id", None)
    if not session or not world_id or not foreign_world_id or foreign_world_id == world_id:
        return False
    try:
        from services.world_ownership import crossover_grant, is_shared_bucket_world

        return (
            is_shared_bucket_world(session, foreign_world_id)
            or crossover_grant(session, foreign_world_id, world_id) is not None
        )
    except Exception:
        return False


def _context_location_allowed(session, location_id, catalog, world_id, timeline_id) -> bool:
    if not timeline_id:
        return True
    locations = catalog.get("locations") if isinstance(catalog, dict) else None
    if not isinstance(locations, dict):
        return False
    if location_id in locations:
        return True
    location = session.get(Location, location_id) if session is not None and location_id else None
    foreign_world_id = getattr(location, "world_id", None) if location is not None else None
    if not session or not world_id or not foreign_world_id or foreign_world_id == world_id:
        return False
    try:
        from services.world_ownership import crossover_grant, is_shared_bucket_world

        return (
            is_shared_bucket_world(session, foreign_world_id)
            or crossover_grant(session, foreign_world_id, world_id) is not None
        )
    except Exception:
        return False


def _context_location_by_label(catalog, label):
    if not isinstance(label, str) or not label.strip():
        return None
    locations = catalog.get("locations") if isinstance(catalog, dict) else None
    if not isinstance(locations, dict):
        return None
    key = label.strip().casefold()
    matches = [row for row in locations.values() if str(getattr(row, "name", "") or "").strip().casefold() == key]
    return matches[0] if len(matches) == 1 else None


def _context_copy_character(character, *, public=False, strip_opening=False):
    updates = {}
    if public:
        updates.update(
            personality=None,
            scenario=None,
            first_mes=None,
            alternate_greetings=[],
            mes_example=None,
            creator_notes=None,
            system_prompt=None,
            append_system_prompt=None,
            suggested_persona=None,
            lorebook_ids=[],
            embedded_lorebook_id=None,
            card_metadata=None,
            card_spec=None,
            card_spec_version=None,
            creator=None,
            character_version=None,
            group_greetings=None,
        )
    if strip_opening:
        updates.update(scenario=None, first_mes=None, alternate_greetings=[])
    if not updates:
        return character
    model_copy = getattr(character, "model_copy", None)
    if callable(model_copy):
        return model_copy(update=updates)
    from copy import copy

    clone = copy(character)
    for field, value in updates.items():
        try:
            setattr(clone, field, value)
        except Exception:
            pass
    return clone


def _public_cast_entry(character) -> dict[str, Any]:
    return {
        "id": getattr(character, "id", None),
        "name": getattr(character, "name", None),
        "description": getattr(character, "description", None),
        "summary": getattr(character, "summary", None),
        "visual_tags": list(getattr(character, "visual_tags", None) or []),
        "presence_kind": getattr(character, "presence_kind", None),
        "cast_tier": getattr(character, "cast_tier", None),
        "role_function": getattr(character, "role_function", None),
    }


def _owner_character_ids(owner, workspace: str) -> list[str]:
    if owner is None:
        return []
    if workspace == "chat":
        ids = [getattr(owner, "character_id", None), *(getattr(owner, "additional_character_ids", None) or [])]
    else:
        ids = list(getattr(owner, "character_ids", None) or [])
    return list(dict.fromkeys(value for value in ids if isinstance(value, str) and value))


def _load_context_characters(session, owner, workspace, supplied, extra_ids=()) -> list:
    owner_ids = _owner_character_ids(owner, workspace)
    requested_ids = list(dict.fromkeys([*owner_ids, *(value for value in extra_ids if value)]))
    rows = list(supplied or []) if supplied is not None else []
    by_id = {getattr(row, "id", None): row for row in rows if getattr(row, "id", None)}
    missing = [value for value in requested_ids if value not in by_id]
    if session is not None and missing:
        loaded = session.exec(select(Character).where(Character.id.in_(missing))).all()
        by_id.update({row.id: row for row in loaded})
    order = requested_ids or [getattr(row, "id", None) for row in rows]
    return [by_id[value] for value in order if value in by_id] + [
        row for row in rows if getattr(row, "id", None) not in set(order)
    ]


def _is_speakable_character(character, *, legacy_single=False) -> bool:
    presence = str(getattr(character, "presence_kind", None) or "person").strip().lower()
    if presence in ("place", "setting", "object"):
        return False
    if presence == "interface" and not legacy_single:
        return False
    return True


def _reject_absent_speaker() -> None:
    from core.exceptions import ValidationError

    raise ValidationError("Selected speaker is not present in the current scene.", field="active_character_id")


def _select_context_actor(
    session,
    *,
    owner,
    workspace: str,
    characters: list,
    snapshot: dict | None,
    catalog: dict,
    world_id: str | None,
    timeline_id: str | None,
    active_character_id: str | None,
    viewer: str | None,
    cutaway_character_ids: list[str] | None,
) -> str | None:
    if cutaway_character_ids is not None:
        return None
    owner_ids = _owner_character_ids(owner, workspace)
    rows_by_id = {getattr(row, "id", None): row for row in characters if getattr(row, "id", None)}
    viewer_target = (
        viewer.removeprefix("character:") if isinstance(viewer, str) and viewer.startswith("character:") else None
    )
    if active_character_id and viewer_target and active_character_id != viewer_target:
        _reject_absent_speaker()
    target = active_character_id or viewer_target
    primary_id = owner_ids[0] if owner_ids else (getattr(characters[0], "id", None) if len(characters) == 1 else None)
    present_field = isinstance(snapshot, dict) and "scene_character_ids" in snapshot
    present = set(snapshot.get("scene_character_ids") or []) if present_field else set()

    if target:
        character = rows_by_id.get(target)
        if character is None and session is not None:
            character = session.get(Character, target)
        if character is None or not _context_character_allowed(session, character, catalog, world_id, timeline_id):
            _reject_absent_speaker()
        if present_field:
            allowed = target in present and _is_speakable_character(character)
        elif timeline_id:
            allowed = False
        else:
            allowed = (target in owner_ids and _is_speakable_character(character, legacy_single=True)) or (
                not owner_ids
                and len(characters) == 1
                and target == getattr(characters[0], "id", None)
                and _is_speakable_character(character, legacy_single=True)
            )
        if not allowed:
            _reject_absent_speaker()
        return target

    if primary_id and present_field and primary_id in present:
        primary = rows_by_id.get(primary_id)
        if primary is not None and _is_speakable_character(primary):
            return primary_id
    if primary_id and not timeline_id and not present_field and len(owner_ids or [primary_id]) == 1:
        primary = rows_by_id.get(primary_id)
        if primary is not None and _is_speakable_character(primary, legacy_single=True):
            return primary_id
    return None


def _context_snapshot(
    session, snapshot, *, viewer, catalog, world_id, timeline_id, cutaway_character_ids=None, cutaway_location_id=None
) -> dict:
    from services.world_knowledge import visible_snapshot

    source = snapshot if isinstance(snapshot, dict) else {}
    catalog = catalog if isinstance(catalog, dict) else {}
    if cutaway_character_ids is not None:
        scoped = dict(source)
        source_clock = source.get("world_clock") if isinstance(source.get("world_clock"), dict) else {}
        clock = dict(source_clock)
        locations = catalog.get("locations") if isinstance(catalog.get("locations"), dict) else {}
        location = locations.get(cutaway_location_id) if cutaway_location_id else None
        if location is not None:
            clock.update(location_id=location.id, location=location.name)
        else:
            for key in ("location_id", "location", "sub_location"):
                clock.pop(key, None)
        scoped["world_clock"] = clock
        scoped["scene_character_ids"] = list(dict.fromkeys(cutaway_character_ids or []))
        viewers = [f"character:{cid}" for cid in scoped["scene_character_ids"]]
        if viewers:
            views = [visible_snapshot(scoped, viewer=key, catalog=catalog) for key in viewers]
            first = views[0]
            out = {
                key: first[key]
                for key in ("world_revision", "world_clock", "location_states", "simulation_lenses")
                if key in first
            }
            out["scene_character_ids"] = list(scoped["scene_character_ids"])
            if source_clock.get("location_id") == cutaway_location_id and "weather" in first:
                out["weather"] = first["weather"]

            def common_rows(field):
                rows = views[0].get(field) or []
                other_sets = [set(_freeze_context_value(row) for row in view.get(field) or []) for view in views[1:]]
                return [row for row in rows if all(_freeze_context_value(row) in values for values in other_sets)]

            out["objects"] = common_rows("objects")
            out["relationships"] = common_rows("relationships")
            out["consequence_threads"] = common_rows("consequence_threads")
            return out

        public = visible_snapshot(scoped, viewer="persona", catalog=catalog)
        out = {
            key: public[key]
            for key in ("world_revision", "world_clock", "location_states", "simulation_lenses")
            if key in public
        }
        out["scene_character_ids"] = []
        if source_clock.get("location_id") == cutaway_location_id and "weather" in public:
            out["weather"] = public["weather"]
        out["objects"] = [
            item for item in public.get("objects") or [] if str(item.get("holder") or "").startswith("location:")
        ]
        out["consequence_threads"] = []
        out["relationships"] = []
        return out

    projection_source = source
    if timeline_id:
        source_clock = source.get("world_clock") if isinstance(source.get("world_clock"), dict) else {}
        source_location_id = source_clock.get("location_id")
        source_location_label = source_clock.get("location")
        locations = catalog.get("locations") if isinstance(catalog, dict) else None
        linked_location = locations.get(source_location_id) if isinstance(locations, dict) else None
        if linked_location is not None:
            location_name = str(getattr(linked_location, "name", "") or "").strip()
            if source_location_label and str(source_location_label).strip().casefold() != location_name.casefold():
                projection_source = dict(source)
                scoped_clock = dict(source_clock)
                scoped_clock.pop("location_id", None)
                scoped_clock.pop("sub_location", None)
                projection_source["world_clock"] = scoped_clock
        else:
            matched_location = _context_location_by_label(catalog, source_location_label)
            if matched_location is not None:
                projection_source = dict(source)
                projection_source["world_clock"] = {
                    **source_clock,
                    "location_id": matched_location.id,
                    "location": matched_location.name,
                }
    projected = visible_snapshot(projection_source, viewer=viewer, catalog=catalog)
    if timeline_id:
        characters = catalog.get("characters") if isinstance(catalog.get("characters"), dict) else {}
        if "characters" not in catalog:
            projected["scene_character_ids"] = []
        elif isinstance(projected.get("scene_character_ids"), list):
            visible_ids = []
            for actor_id in projected["scene_character_ids"]:
                if actor_id in characters:
                    visible_ids.append(actor_id)
                else:
                    actor = session.get(Character, actor_id) if session is not None else None
                    if actor is not None and _context_character_allowed(session, actor, catalog, world_id, timeline_id):
                        visible_ids.append(actor_id)
            projected["scene_character_ids"] = visible_ids
        locations = catalog.get("locations") if isinstance(catalog.get("locations"), dict) else {}
        clock = projected.get("world_clock") or {}
        location_id = clock.get("location_id")
        if "locations" not in catalog or (
            location_id and not _context_location_allowed(session, location_id, catalog, world_id, timeline_id)
        ):
            clock.pop("location_id", None)
            clock.pop("sub_location", None)
            projected["world_clock"] = clock
    return projected


def _freeze_context_value(value):
    if isinstance(value, dict):
        return tuple(sorted((key, _freeze_context_value(item)) for key, item in value.items()))
    if isinstance(value, list):
        return tuple(_freeze_context_value(item) for item in value)
    if isinstance(value, set):
        return tuple(sorted(_freeze_context_value(item) for item in value))
    return value


def _message_proxy(message):
    if not isinstance(message, dict):
        return message
    from types import SimpleNamespace

    raw_metadata = message.get("message_metadata") or message.get("metadata") or {}
    metadata = dict(raw_metadata) if isinstance(raw_metadata, dict) else {}
    if "audience" in message and "audience" not in metadata:
        metadata["audience"] = message["audience"]
    for key in (
        "is_cutaway",
        "visibility",
        "book_only",
        "skip_state_update",
        "needs_review",
        "rejected",
        "world_disposition",
    ):
        if key in message and key not in metadata:
            metadata[key] = message[key]
    return SimpleNamespace(message_metadata=metadata, character_id=message.get("character_id"))


def _visible_prompt_messages(messages, *, viewer, cutaway_character_ids=None):
    from services.world_knowledge import allows, message_audience, visible_messages

    rows = list(messages or [])
    if cutaway_character_ids is None:
        proxies = [_message_proxy(row) for row in rows]
        allowed = {id(proxy) for proxy in visible_messages(proxies, viewer=viewer)}
        return [row for row, proxy in zip(rows, proxies) if id(proxy) in allowed]
    attendees = [f"character:{cid}" for cid in dict.fromkeys(cutaway_character_ids or []) if cid]
    required = attendees or ["public"]
    out = []
    for row in rows:
        audience = message_audience(_message_proxy(row))
        if all(allows(audience, attendee) for attendee in required):
            out.append(row)
    return out


def _history_at_owner_head(session, owner, workspace, *, viewer, limit, branch_id=None, at=None):
    if session is None or not getattr(owner, "timeline_id", None):
        return None
    if workspace == "chat" and not isinstance(owner, Chat):
        return None
    chat = owner if workspace == "chat" else None
    if workspace == "story":
        if not isinstance(owner, Story):
            return None
        try:
            from core.entities import Timeline

            timeline = session.get(Timeline, getattr(owner, "timeline_id", None))
            if timeline is None:
                from services.timeline_service import timeline_for_story

                timeline = timeline_for_story(session, owner)
            if timeline is not None and timeline.chat_id:
                chat = session.get(Chat, timeline.chat_id)
        except Exception as exc:
            logger.debug("shared_story_history_owner_unavailable: %s", exc)
            return []
    if chat is None:
        return []
    from services import chat_utils

    history_reader = getattr(chat_utils, "history_at_head", None)
    if not callable(history_reader):
        return None
    try:
        return history_reader(
            session,
            chat,
            branch_id=branch_id if branch_id is not None else getattr(chat, "active_branch_id", None),
            viewer=viewer,
            limit=limit,
            at=at,
        )
    except Exception as exc:
        logger.warning("active_context_history_failed chat_id=%s error=%s", getattr(chat, "id", None), exc)
        return []


def _last_user_message(messages):
    rows = list(messages or [])
    if not rows:
        return None
    message = rows[-1]
    if isinstance(message, dict):
        return None
    role = getattr(message, "role", None)
    return message if getattr(role, "value", role) == MessageRole.USER.value else None


def _has_private_context(messages, snapshot, *, timeline_id=None, viewer="persona"):
    from services.world_knowledge import allows, message_audience
    from services.timeline_state import normalize_consequence_threads

    for message in messages or []:
        proxy = _message_proxy(message)
        metadata = getattr(proxy, "message_metadata", None) or {}
        if metadata.get("is_cutaway") or metadata.get("visibility") == "offscreen_cutaway":
            return True
        if any(metadata.get(key) for key in ("book_only", "skip_state_update", "needs_review", "rejected")):
            return True
        audience = message_audience(proxy)
        if (
            not audience
            or any(key.startswith("character:") for key in audience)
            and "persona" not in audience
            and "public" not in audience
        ):
            return True
        if (
            viewer != "director"
            and any(key.startswith("character:") for key in audience)
            and not allows(audience, viewer)
        ):
            return True
    if isinstance(snapshot, dict):
        if snapshot.get("npc_plans") or snapshot.get("npc_whereabouts"):
            return True
        if snapshot.get("scene_summary_audience") not in (None, ["public"], ["persona"], ("public",), ("persona",)):
            if snapshot.get("scene_summary"):
                return True
        for thread in normalize_consequence_threads(snapshot):
            audience = thread.get("audience")
            if (
                thread.get("visibility") == "offscreen_cutaway"
                or audience is not None
                and (not isinstance(audience, (list, tuple)) or any(key.startswith("character:") for key in audience))
            ):
                return True
            if thread.get("known_by") or thread.get("witnesses"):
                return True
    return bool(timeline_id and not messages)


def _episode_visible(session, episode, *, timeline_id, viewer, catalog, private_material):
    from services.world_knowledge import allows

    if viewer == "director":
        return True
    audience = getattr(episode, "audience", None)
    if audience is not None:
        if not allows(audience, viewer):
            return False
        if isinstance(audience, (list, tuple)):
            character_ids = [
                str(key).removeprefix("character:")
                for key in audience
                if isinstance(key, str) and key.startswith("character:")
            ]
            catalog_characters = catalog.get("characters") if isinstance(catalog, dict) else None
            if character_ids and (
                not isinstance(catalog_characters, dict)
                or any(actor_id not in catalog_characters for actor_id in character_ids)
            ):
                return False
        return True
    if private_material:
        return False
    if not timeline_id or session is None:
        return True
    from core.entities import Timeline

    timeline = session.get(Timeline, timeline_id)
    return bool(timeline and not timeline.forked_from_timeline_id)


def chat_context_kwargs(chat, *, characters=None, session=None, **overrides) -> dict[str, Any]:
    """Build prompt inputs from the Chat's resolved, audience-scoped moment."""
    from services.owner_moments import resolved_owner

    chat = resolved_owner(session, chat)
    snapshot = overrides.get("state_snapshot", getattr(chat, "state_snapshot", None))
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    world_id = getattr(chat, "world_id", None)
    timeline_id = getattr(chat, "timeline_id", None)
    world = overrides.get("world") if "world" in overrides else _resolve_world(chat, session)
    catalog = _context_catalog(session, world_id, snapshot, timeline_id, overrides.get("catalog"))

    active_character_id = overrides.get("active_character_id")
    viewer = overrides.get("viewer")
    cutaway_ids = overrides.get("cutaway_character_ids")
    if (
        viewer is not None
        and viewer != "persona"
        and viewer != "director"
        and not (isinstance(viewer, str) and viewer.startswith("character:") and viewer.removeprefix("character:"))
    ):
        from core.exceptions import ValidationError

        raise ValidationError("Unknown world-knowledge viewer.", field="viewer")
    extra_ids = [active_character_id]
    if isinstance(viewer, str) and viewer.startswith("character:"):
        extra_ids.append(viewer.removeprefix("character:"))
    if cutaway_ids is not None:
        if not isinstance(cutaway_ids, (list, tuple)):
            from core.exceptions import ValidationError

            raise ValidationError("Cutaway cast must be a list of character ids.", field="action")
        cutaway_ids = list(dict.fromkeys(value for value in cutaway_ids if isinstance(value, str) and value))
        extra_ids.extend(cutaway_ids)
    rows = _load_context_characters(session, chat, "chat", characters, extra_ids)
    rows = [row for row in rows if _context_character_allowed(session, row, catalog, world_id, timeline_id)]
    if timeline_id and isinstance(catalog.get("characters"), dict):
        rows = [catalog["characters"].get(getattr(row, "id", None), row) for row in rows]
    rows_by_id = {getattr(row, "id", None): row for row in rows if getattr(row, "id", None)}
    if any(value not in rows_by_id for value in cutaway_ids or []):
        from core.exceptions import ValidationError

        raise ValidationError("Cutaway cast is unavailable in this life.", field="action")

    force_narrator = (
        "active_character_id" in overrides
        and active_character_id is None
        and not (isinstance(viewer, str) and viewer.startswith("character:"))
    )
    actor_id = (
        None
        if force_narrator
        else _select_context_actor(
            session,
            owner=chat,
            workspace="chat",
            characters=rows,
            snapshot=snapshot,
            catalog=catalog,
            world_id=world_id,
            timeline_id=timeline_id,
            active_character_id=active_character_id,
            viewer=viewer,
            cutaway_character_ids=cutaway_ids,
        )
    )
    if cutaway_ids is not None:
        viewer = "persona"
        prompt_characters = []
        public_cast = [_public_cast_entry(rows_by_id[cid]) for cid in cutaway_ids]
    elif viewer == "director":
        prompt_characters = [
            _context_copy_character(row, strip_opening=bool(timeline_id or snapshot.get("opening_context")))
            for row in rows
        ]
        public_cast = []
    else:
        viewer = viewer or (f"character:{actor_id}" if actor_id else "persona")
        prompt_characters = (
            [
                _context_copy_character(
                    rows_by_id[actor_id], strip_opening=bool(timeline_id or snapshot.get("opening_context"))
                )
            ]
            if actor_id in rows_by_id
            else []
        )
        present_ids = (
            snapshot.get("scene_character_ids") if isinstance(snapshot.get("scene_character_ids"), list) else []
        )
        if "scene_character_ids" not in snapshot and not timeline_id:
            present_ids = _owner_character_ids(chat, "chat")
        public_cast = [
            _public_cast_entry(rows_by_id[cid])
            for cid in dict.fromkeys(present_ids)
            if cid in rows_by_id and cid != actor_id
        ]

    persona_name = getattr(chat, "persona_name", None)
    persona_description = getattr(chat, "persona_description", None)
    persona_id = getattr(chat, "persona_id", None)
    if persona_id and session is not None:
        persona = session.get(Persona, persona_id)
        if persona:
            persona_name = persona_name or persona.name
            persona_description = persona_description or persona.description

    world_lorebook_ids, world_location_ids, world_scenario = _world_contribution(
        session, world, catalog=catalog, timeline_id=timeline_id
    )
    explicit_lorebooks = None if cutaway_ids is not None else overrides.get("lorebook_ids")
    lorebook_ids = explicit_lorebooks
    if lorebook_ids is None:
        lorebook_ids = None if cutaway_ids is not None else (getattr(chat, "active_lorebook_ids", None) or None)
    lore_characters = rows if viewer == "director" else ([rows_by_id[actor_id]] if actor_id in rows_by_id else [])
    if cutaway_ids is not None:
        lore_characters = []
    lorebook_ids = _merge_ordered(
        lorebook_ids,
        _character_lorebook_ids(lore_characters, include_embedded=True),
        world_lorebook_ids,
    )
    lorebook_ids = _filter_granted_lorebooks(session, lorebook_ids, world_id)
    lorebook_ids = _filter_context_lorebooks(session, lorebook_ids, catalog, world_id, timeline_id)

    world_location_ids = list(world_location_ids)
    location_id = getattr(chat, "location_id", None)
    if timeline_id:
        locations = catalog.get("locations") if isinstance(catalog.get("locations"), dict) else {}
        if not _context_location_allowed(session, location_id, catalog, world_id, timeline_id):
            location_id = None
        world_location_ids = [value for value in world_location_ids if value in locations]
    location_ids = _merge_ordered([location_id] if location_id else None, world_location_ids)

    story_scenario = None
    has_chat_scenario = False
    scenario_id = getattr(chat, "scenario_id", None)
    if scenario_id and session is not None:
        scenario_row = (
            catalog.get("scenarios", {}).get(scenario_id)
            if timeline_id and isinstance(catalog.get("scenarios"), dict)
            else session.get(Scenario, scenario_id)
        )
        if scenario_row and getattr(scenario_row, "prompt_template", None):
            has_chat_scenario = True
            template = scenario_row.prompt_template.strip()
            existing_append = getattr(chat, "append_system_prompt", None) or ""
            if template and template not in existing_append:
                story_scenario = template

    opening = snapshot.get("opening_context")
    if cutaway_ids is not None:
        opening = None
        story_scenario = None
        has_chat_scenario = True
    elif opening:
        story_scenario = opening
    elif overrides.get("story_scenario") is not None and not timeline_id:
        story_scenario = overrides["story_scenario"]
    elif story_scenario is None and world_scenario and not has_chat_scenario:
        story_scenario = world_scenario

    story_location = getattr(chat, "story_location", None)
    story_time = getattr(chat, "story_time", None)
    clock = snapshot.get("world_clock") if isinstance(snapshot.get("world_clock"), dict) else {}
    if timeline_id:
        locations = catalog.get("locations") if isinstance(catalog.get("locations"), dict) else {}
        clock_location_id = clock.get("location_id")
        clock_label = clock.get("location")
        display_label = clock_label or story_location
        if clock_location_id and _context_location_allowed(session, clock_location_id, catalog, world_id, timeline_id):
            location_row = locations.get(clock_location_id) or (
                session.get(Location, clock_location_id) if session is not None else None
            )
            location_name = str(getattr(location_row, "name", "") or "").strip()
            if clock_label and str(clock_label).strip().casefold() != location_name.casefold():
                location_id = None
                story_location = clock_label
            else:
                location_id = clock_location_id
                story_location = location_name or display_label
        elif display_label:
            location_row = _context_location_by_label(catalog, display_label)
            if location_row is not None:
                location_id = location_row.id
                story_location = location_row.name
            else:
                location_id = None
                story_location = display_label
        elif not clock_location_id and _context_location_allowed(session, location_id, catalog, world_id, timeline_id):
            location_row = locations.get(location_id) or (
                session.get(Location, location_id) if session is not None else None
            )
            story_location = getattr(location_row, "name", story_location)
        else:
            location_id = None
            story_location = None
        location_ids = _merge_ordered([location_id] if location_id else None, world_location_ids)
        story_time = clock.get("time_of_day") or story_time
    if cutaway_ids is not None:
        cutaway_location = (catalog.get("locations") or {}).get(overrides.get("cutaway_location_id"))
        location_id = cutaway_location.id if cutaway_location is not None else None
        location_ids = [location_id] if location_id else []
        story_location = cutaway_location.name if cutaway_location is not None else None
        persona_name = None
        persona_description = None

    is_bucket = bool(getattr(world, "is_shared_bucket", False)) if world is not None else False
    kwargs: dict[str, Any] = {
        "characters": prompt_characters,
        "public_cast": public_cast,
        "character_id": actor_id,
        "story_character_ids": None,
        "location_ids": location_ids or None,
        "lorebook_ids": lorebook_ids if (lorebook_ids or explicit_lorebooks is not None) else None,
        "persona_name": sanitize_persona_name(persona_name) if persona_name else None,
        "persona_description": persona_description,
        "world_role": None if cutaway_ids is not None else getattr(chat, "world_role", None),
        "world_id": getattr(world, "id", None) if world is not None else world_id,
        "active_timeline_id": timeline_id,
        "story_time": story_time,
        "story_location": story_location,
        "location_id": location_id,
        "world_name": getattr(world, "name", None) if world is not None and not is_bucket else None,
        "world_description": getattr(world, "description", None) if world is not None and not is_bucket else None,
        "system_prompt_override": overrides.get("system_prompt_override")
        if cutaway_ids is not None or "system_prompt_override" in overrides
        else getattr(chat, "system_prompt_override", None),
        "append_system_prompt": overrides.get("append_system_prompt")
        if cutaway_ids is not None
        else getattr(chat, "append_system_prompt", None),
        "agent_variant_prompt": overrides.get("agent_variant_prompt"),
        "authors_note": None if cutaway_ids is not None else getattr(chat, "authors_note", None),
        "authors_note_depth": getattr(chat, "authors_note_depth", None),
        "viewer": viewer,
        "catalog": catalog,
        "cutaway_character_ids": cutaway_ids,
        "cutaway_location_id": overrides.get("cutaway_location_id") if cutaway_ids is not None else None,
    }
    if story_scenario:
        kwargs["story_scenario"] = story_scenario
    if "max_context_tokens" in overrides:
        kwargs["max_context_tokens"] = overrides["max_context_tokens"]
    if "include_roleplay_default" in overrides:
        kwargs["include_roleplay_default"] = overrides["include_roleplay_default"]
    if actor_id:
        kwargs["active_character_id"] = actor_id
    if "trace_out" in overrides:
        kwargs["trace_out"] = overrides["trace_out"]
    if getattr(chat, "director_enabled", True) or viewer == "director" or cutaway_ids is not None:
        kwargs["state_snapshot"] = snapshot
    if cutaway_ids is None:
        if overrides.get("director_directive"):
            kwargs["director_directive"] = overrides["director_directive"]
        if overrides.get("user_directive"):
            kwargs["user_directive"] = overrides["user_directive"]
    elif overrides.get("user_directive"):
        kwargs["user_directive"] = overrides["user_directive"]
    return kwargs


def story_context_kwargs(
    story: Story | None,
    *,
    characters: list = None,
    session: Session = None,
    **overrides: Any,
) -> dict[str, Any]:
    """Build a viewpoint-scoped prompt from the Story's resolved timeline moment."""
    if story is None:
        story = Story()
    else:
        from services.owner_moments import resolved_owner

        story = resolved_owner(session, story)

    snapshot = overrides.get("state_snapshot", getattr(story, "state_snapshot", None))
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    world_id = getattr(story, "world_id", None)
    timeline_id = getattr(story, "timeline_id", None)
    world = (
        overrides.get("world")
        if "world" in overrides
        else (session.get(World, world_id) if session and world_id else None)
    )
    catalog = _context_catalog(session, world_id, snapshot, timeline_id, overrides.get("catalog"))
    viewer = overrides.get("viewer")
    active_character_id = overrides.get("active_character_id")
    cutaway_ids = overrides.get("cutaway_character_ids")
    if (
        viewer is not None
        and viewer != "persona"
        and viewer != "director"
        and not (isinstance(viewer, str) and viewer.startswith("character:") and viewer.removeprefix("character:"))
    ):
        from core.exceptions import ValidationError

        raise ValidationError("Unknown world-knowledge viewer.", field="viewer")

    extra_ids = [active_character_id]
    if isinstance(viewer, str) and viewer.startswith("character:"):
        extra_ids.append(viewer.removeprefix("character:"))
    if cutaway_ids is not None:
        if not isinstance(cutaway_ids, (list, tuple)):
            from core.exceptions import ValidationError

            raise ValidationError("Cutaway cast must be a list of character ids.", field="action")
        cutaway_ids = list(dict.fromkeys(value for value in cutaway_ids if isinstance(value, str) and value))
        extra_ids.extend(cutaway_ids)
    rows = _load_context_characters(session, story, "story", characters, extra_ids)
    rows = [row for row in rows if _context_character_allowed(session, row, catalog, world_id, timeline_id)]
    if timeline_id and isinstance(catalog.get("characters"), dict):
        rows = [catalog["characters"].get(getattr(row, "id", None), row) for row in rows]
    rows_by_id = {getattr(row, "id", None): row for row in rows if getattr(row, "id", None)}
    if any(value not in rows_by_id for value in cutaway_ids or []):
        from core.exceptions import ValidationError

        raise ValidationError("Cutaway cast is unavailable in this life.", field="action")
    force_narrator = (
        "active_character_id" in overrides
        and active_character_id is None
        and not (isinstance(viewer, str) and viewer.startswith("character:"))
    )
    actor_id = (
        None
        if force_narrator
        else _select_context_actor(
            session,
            owner=story,
            workspace="story",
            characters=rows,
            snapshot=snapshot,
            catalog=catalog,
            world_id=world_id,
            timeline_id=timeline_id,
            active_character_id=active_character_id,
            viewer=viewer,
            cutaway_character_ids=cutaway_ids,
        )
    )
    if cutaway_ids is not None:
        viewer = "persona"
        prompt_characters = []
        public_cast = [_public_cast_entry(rows_by_id[cid]) for cid in cutaway_ids]
    elif viewer == "director":
        prompt_characters = [
            _context_copy_character(row, strip_opening=bool(timeline_id or snapshot.get("opening_context")))
            for row in rows
        ]
        public_cast = []
    else:
        viewer = viewer or (f"character:{actor_id}" if actor_id else "persona")
        prompt_characters = (
            [
                _context_copy_character(
                    rows_by_id[actor_id], strip_opening=bool(timeline_id or snapshot.get("opening_context"))
                )
            ]
            if actor_id in rows_by_id
            else []
        )
        present_ids = (
            snapshot.get("scene_character_ids") if isinstance(snapshot.get("scene_character_ids"), list) else []
        )
        if "scene_character_ids" not in snapshot and not timeline_id:
            present_ids = _owner_character_ids(story, "story")
        public_cast = [
            _public_cast_entry(rows_by_id[cid])
            for cid in dict.fromkeys(present_ids)
            if cid in rows_by_id and cid != actor_id
        ]

    persona_name = getattr(story, "persona_name", None)
    persona_description = getattr(story, "persona_description", None)
    persona_id = getattr(story, "persona_id", None)
    if persona_id and session is not None:
        persona = session.get(Persona, persona_id)
        if persona:
            persona_name = persona_name or persona.name
            persona_description = persona_description or persona.description

    world_lorebook_ids, world_location_ids, world_scenario = _world_contribution(
        session, world, catalog=catalog, timeline_id=timeline_id
    )
    explicit_lorebooks = None if cutaway_ids is not None else overrides.get("lorebook_ids")
    lorebook_ids = (
        explicit_lorebooks
        if explicit_lorebooks is not None
        else (None if cutaway_ids is not None else (getattr(story, "lorebook_ids", None) or None))
    )
    lore_characters = rows if viewer == "director" else ([rows_by_id[actor_id]] if actor_id in rows_by_id else [])
    if cutaway_ids is not None:
        lore_characters = []
    lorebook_ids = _merge_ordered(
        lorebook_ids,
        _character_lorebook_ids(lore_characters, include_embedded=True),
        world_lorebook_ids,
    )
    lorebook_ids = _filter_granted_lorebooks(session, lorebook_ids, world_id)
    lorebook_ids = _filter_context_lorebooks(session, lorebook_ids, catalog, world_id, timeline_id)

    locations = catalog.get("locations") if isinstance(catalog.get("locations"), dict) else {}
    location_ids = _merge_ordered(getattr(story, "location_ids", None), world_location_ids)
    if timeline_id:
        if "locations" not in catalog:
            location_ids = []
        else:
            location_ids = [
                value
                for value in location_ids
                if _context_location_allowed(session, value, catalog, world_id, timeline_id)
            ]
    clock = snapshot.get("world_clock") if isinstance(snapshot.get("world_clock"), dict) else {}
    location_id = clock.get("location_id")
    story_location = overrides.get("story_location") or clock.get("location")
    if timeline_id:
        snapshot_label = clock.get("location")
        clock_label = snapshot_label or story_location
        if location_id and _context_location_allowed(session, location_id, catalog, world_id, timeline_id):
            location_row = locations.get(location_id) or (
                session.get(Location, location_id) if session is not None else None
            )
            location_name = str(getattr(location_row, "name", "") or "").strip()
            if snapshot_label and str(snapshot_label).strip().casefold() != location_name.casefold():
                location_id = None
                story_location = snapshot_label
            else:
                story_location = location_name or clock_label
                location_ids = _merge_ordered([location_id], location_ids)
        elif clock_label:
            location_row = _context_location_by_label(catalog, clock_label)
            if location_row is not None:
                location_id = location_row.id
                story_location = location_row.name
                location_ids = _merge_ordered([location_id], location_ids)
            else:
                location_id = None
                story_location = clock_label
        else:
            location_id = None
            story_location = None
    story_time = overrides.get("story_time") or clock.get("time_of_day")
    scenario_id = getattr(story, "scenario_id", None)
    scenario_row = None
    if scenario_id and session is not None:
        scenario_row = (
            catalog.get("scenarios", {}).get(scenario_id)
            if timeline_id and isinstance(catalog.get("scenarios"), dict)
            else session.get(Scenario, scenario_id)
        )
    story_scenario = getattr(scenario_row, "prompt_template", None) if scenario_row is not None else world_scenario
    if snapshot.get("opening_context"):
        story_scenario = snapshot["opening_context"]
    elif overrides.get("story_scenario") is not None and not timeline_id:
        story_scenario = overrides["story_scenario"]
    if cutaway_ids is not None:
        story_scenario = None
        location = locations.get(overrides.get("cutaway_location_id"))
        location_id = location.id if location is not None else None
        location_ids = [location_id] if location_id else []
        story_location = location.name if location is not None else None
        persona_name = None
        persona_description = None

    is_bucket = bool(getattr(world, "is_shared_bucket", False)) if world is not None else False
    explicit_prompt = overrides.get("system_prompt_override")
    if explicit_prompt is None and viewer == "director":
        explicit_prompt = getattr(story, "system_prompt_override", None)
    kwargs: dict[str, Any] = {
        "lorebook_ids": lorebook_ids if (lorebook_ids or explicit_lorebooks is not None) else None,
        "location_ids": location_ids or None,
        "persona_name": sanitize_persona_name(persona_name) if persona_name else None,
        "persona_description": persona_description,
        "world_id": getattr(world, "id", None) if world is not None else world_id,
        "active_timeline_id": timeline_id,
        "story_genre": getattr(story, "genre", None),
        "story_memory": getattr(story, "memory", None) if viewer == "director" else None,
        "story_pov": getattr(story, "pov", None),
        "story_scenario": story_scenario,
        "story_character_ids": None,
        "characters": prompt_characters,
        "public_cast": public_cast,
        "character_id": actor_id,
        "story_location": story_location,
        "story_time": story_time,
        "location_id": location_id,
        "state_snapshot": snapshot,
        "world_name": getattr(world, "name", None) if world is not None and not is_bucket else None,
        "world_description": getattr(world, "description", None) if world is not None and not is_bucket else None,
        "system_prompt_override": explicit_prompt,
        "append_system_prompt": overrides.get("append_system_prompt")
        or (getattr(story, "append_system_prompt", None) if viewer == "director" else None),
        "agent_variant_prompt": overrides.get("agent_variant_prompt"),
        "viewer": viewer,
        "catalog": catalog,
        "cutaway_character_ids": cutaway_ids,
        "cutaway_location_id": overrides.get("cutaway_location_id") if cutaway_ids is not None else None,
    }
    if actor_id:
        kwargs["active_character_id"] = actor_id
    if "max_context_tokens" in overrides:
        kwargs["max_context_tokens"] = overrides["max_context_tokens"]
    if "include_roleplay_default" in overrides:
        kwargs["include_roleplay_default"] = overrides["include_roleplay_default"]
    return kwargs


def build_context(
    session: Session,
    workspace: str,
    entity,
    messages: list = None,
    sections_only: bool = False,
    **overrides: Any,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Unified context assembly for chat and story workspaces.

    `workspace` is `"chat"` or `"story"`. `entity` is the owning Chat or Story
    row. `messages` is the optional input transcript — ORM Message rows for
    chat, beat/prior-chapter dicts for story.

    Builds the workspace-specific kwargs (chat_context_kwargs or
    story_context_kwargs), applies caller overrides, then runs a single pass
    through `build_chat_context_with_sections` for the system prompt, message
    list, and section breakdown.

    When `sections_only` is True, only the system-prompt sections are built
    (no message assembly, no pruning) and the joined section text is returned
    as the first element with an empty message list — for paths like
    `/suggest` and `/impersonate` that assemble their own message list.

    Returns: (system_prompt_or_sections_text, messages_list, sections)
    """
    if workspace == "chat":
        kwargs = chat_context_kwargs(
            entity,
            characters=overrides.pop("characters", None),
            session=session,
            **overrides,
        )
    elif workspace == "story":
        kwargs = story_context_kwargs(
            entity,
            characters=overrides.pop("characters", None),
            session=session,
            **overrides,
        )
    else:
        from core.exceptions import ValidationError

        raise ValidationError(f"Unknown workspace: {workspace!r}")

    raw_messages = list(messages or [])
    viewer = kwargs.get("viewer") or "persona"
    cutaway_ids = kwargs.get("cutaway_character_ids")
    scope_timeline_id = kwargs.get("active_timeline_id")
    scope_snapshot = kwargs.get("state_snapshot", getattr(entity, "state_snapshot", None))
    private_scope = scope_timeline_id or (getattr(entity, "id", None) if workspace == "chat" else None)
    private_material = _has_private_context(
        raw_messages,
        scope_snapshot,
        timeline_id=private_scope,
        viewer=viewer,
    )
    prompt_messages = raw_messages
    if not sections_only:
        from services.chat_utils import history_row_limit

        budget = kwargs.get("max_context_tokens") or default_context_budget(
            "story_continue" if workspace == "story" else "chat_reply",
            session=session,
            target=entity,
        )
        history_viewer = (
            (f"character:{cutaway_ids[0]}" if cutaway_ids else "persona") if cutaway_ids is not None else viewer
        )
        active_history = _history_at_owner_head(
            session,
            entity,
            workspace,
            viewer=history_viewer,
            limit=history_row_limit(budget),
            branch_id=overrides.get("branch_id"),
            at=None if cutaway_ids is not None else _last_user_message(raw_messages),
        )
        if active_history is not None:
            prompt_messages = list(active_history)
            private_material = _has_private_context(
                [*raw_messages, *prompt_messages],
                scope_snapshot,
                timeline_id=private_scope,
                viewer=history_viewer,
            )
        prompt_messages = _visible_prompt_messages(
            prompt_messages,
            viewer=viewer,
            cutaway_character_ids=cutaway_ids,
        )

    if sections_only:
        sections = build_system_prompt_sections(session, **kwargs)
        sections_text = "\n\n".join(s["content"] for s in sections)
        return sections_text, [], sections

    sys_prompt, ctx_msgs, sections = build_chat_context_with_sections(
        session,
        prompt_messages,
        **kwargs,
    )

    # Inject relevant compressed TimelineEpisodes for any timeline-backed chat or story
    _ep_timeline_id = getattr(entity, "timeline_id", None) if entity is not None else None
    if (
        (workspace == "chat" or _ep_timeline_id)
        and entity is not None
        and getattr(entity, "id", None)
        and not kwargs.get("skip_reranker")
        and kwargs.get("cutaway_character_ids") is None
    ):
        try:
            from services.rag_spaces_service import hybrid_rerank_episodes

            _ep_query = ""
            if prompt_messages:
                _ep_query = " ".join(
                    str(_msg_field(m, "content", "") or "")[:200] for m in prompt_messages[-3:]
                ).strip()
            _episodes = hybrid_rerank_episodes(
                session,
                chat_id=entity.id if workspace == "chat" else None,
                timeline_id=_ep_timeline_id,
                query=_ep_query or getattr(entity, "name", "") or "recent events",
                limit=3,
                **({"viewer": viewer, "catalog": kwargs.get("catalog")} if _ep_timeline_id else {}),
            )
            _episodes = [
                episode
                for episode in _episodes
                if _episode_visible(
                    session,
                    episode,
                    timeline_id=_ep_timeline_id,
                    viewer=viewer,
                    catalog=kwargs.get("catalog"),
                    private_material=private_material,
                )
            ]
            if _episodes:
                ep_lines = [f"- Turns {ep.turn_start}-{ep.turn_end}: {ep.summary}" for ep in _episodes]
                ep_block = "[Past Timeline Episodes — Compressed Story Continuity]\n" + "\n".join(ep_lines)
                sections.append(
                    {
                        "key": "timeline_episodes",
                        "label": f"Timeline episodes ({len(_episodes)})",
                        "content": ep_block,
                        "source": "timeline_episodes",
                    }
                )
                sys_prompt = f"{sys_prompt}\n\n{ep_block}" if sys_prompt else ep_block
                if ctx_msgs and ctx_msgs[0].get("role") == "system":
                    ctx_msgs[0] = {**ctx_msgs[0], "content": f"{ctx_msgs[0].get('content', '')}\n\n{ep_block}"}
        except Exception as _ep_exc:
            logger.debug("timeline_episodes_injection_skipped: %s", str(_ep_exc))

    return sys_prompt, ctx_msgs, sections
