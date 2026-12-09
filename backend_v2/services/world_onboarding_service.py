"""World Architect & Onboarding Service (`services/world_onboarding_service.py`).

Powers:
1. SillyTavern Card (.png/.json/.charx) or Existing Character -> Full World Blueprint
   (Vision LLM portrait/outfit/backdrop extraction + Util LLM / heuristic world synthesis).
2. Story / PDF / Document (.pdf/.txt/.md/prose) -> Playable World Blueprint
   (Multi-character extraction, locations, lorebook entries, scenarios, and sandbox chapters).
3. World Crossover & Transmigration Studio ("Isekai / Portal Engine")
   (Merging traveler characters into a destination World with crossover physics & Turn-0 state).
4. Commit World Blueprint -> Atomic creation/merging of World, Characters, Locations,
   Lorebooks, Scenarios, Persona, WorldEdges, and optional Turn-0 Chat / Story.
5. Live World Vault & Statekeeper Operations:
   - Commit Chat to World Canon
   - Compile Chat to Story Chapter (Novelizer)
   - Living World Tick (Off-screen NPC autonomy)
   - Reverse Vision ("Image-to-State")
   - Fast-Travel Location Transition
   - 1-Click Inventory Item Visualizer
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import uuid
import copy as _copy_module
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlmodel import Session, select

import config as app_config
from core.character_cards import (
    CardParseError,
    lorebook_from_character_book,
    normalize_tags,
    parse_card_file,
)
from core.entities import (
    Chat,
    Character,
    Collection,
    Location,
    Lorebook,
    LorebookEntry,
    Message,
    MessageKind,
    MessageRole,
    Persona,
    Provider,
    Scenario,
    Story,
    StoryChapter,
    World,
    WorldEdge,
    Timeline,
)
from core.exceptions import NotFoundError, ValidationError
from infrastructure.logging import get_logger
from services.chat_utils import insert_world_state_marker, substitute_tavern_vars
from services.llm_config import resolve_default_provider
from services.updater_service import (
    _extract_skills_from_text,
    _infer_activity_from_text,
    _infer_location_from_text,
    _infer_mood_from_text,
    _infer_outfit_from_text,
    _infer_relationship_from_text,
    _infer_time_from_text,
    coerce_dict,
    coerce_dict_list,
    coerce_int,
    coerce_string_list,
    seed_initial_state_snapshot,
    snapshot_copy,
)
from services.world_ownership import link_to_world

logger = get_logger("world_onboarding_service")


# Fallback copy of the `world_onboarding` system prompt (config.DEFAULT_CONFIG),
# used only when the configured block is empty. Parity-pinned by
# tests/test_prompt_parity.py.
_WORLD_ONBOARDING_FALLBACK_PROMPT = """You are the World Architect for a living-world roleplay engine. A world here is not a backdrop: it has its own calendar (an arbitrary day-count and named phases of day), places, factions, and people whose lives continue off-screen. From the character card below, synthesize a cohesive World Blueprint as a single JSON object.

Read the card as evidence, in this order of trust: (1) facts the card states outright — names, places, factions, rules, the opening scene; (2) the embedded lorebook entries and their trigger keys; (3) the greeting(s), which show where the story actually opens; (4) your own invention, only to fill a gap the card leaves. Prefer the card's own names and terms over synonyms of your choosing. Never contradict the card. If the card states a starting place or time, use it verbatim; do not echo fragments of the card's title or author tags as places.

Two card shapes exist. A CHARACTER card describes one person in a setting: fill every key; character_mood, character_outfit and current_activity describe that person at Turn 0. A WORLD card describes a setting that impersonates its inhabitants (its description says so, or it has no person-shaped personality): there is no single outfit or mood, so set character_outfit to the scene's dominant dress or regalia if the opening implies one, else "" — and put the detail instead into world_description, extra_locations and secondary_npcs, naming the figures the opening or lorebook actually introduces.

Return exactly these keys:
{
  "world_name": "The world's own name if the card gives one (e.g. the named realm in its premise); otherwise an evocative setting name. Never a card-title fragment.",
  "world_description": "4-6 sentences: what this place is, its atmosphere and sensory texture, who holds power and wants what, the central tension that gives scenes stakes. State the world's operating rules (magic/tech/culture constraints) when the card states them. Longer is better than thin — spend the words.",
  "default_location": "Specific starting location name, taken from the opening greeting when it names one; a usable scene place, not a region or a title fragment.",
  "default_time": "Starting phase of the world's day-cycle: a plain time-of-day name (Dawn, Morning, Midday, Afternoon, Evening, Night). The owner sets the calendar; do not invent phases.",
  "character_mood": "Initial emotional state of the character (or, for a world card, the opening scene's prevailing mood).",
  "current_activity": "What the character is doing at Turn 0, mid-action, in present tense.",
  "character_outfit": "Detailed current outfit description a prompt writer could render; empty string only for a world card with no implied dress.",
  "relationship_status": "Initial stance toward {{user}}: welcome, suspicion, debt, rivalry — a playable dynamic, not a mood word.",
  "character_skills": ["Concrete abilities the card supports, 3-6 items; prefer named systems (a ranked skill, a profession) over generic traits"],
  "user_skills": ["Abilities the {{user}} figure plausibly brings, 2-4 items, drawn from the card's premise about them"],
  "inventory": ["Notable items the opening or card puts in play, 0-4 items; empty when nothing is named"],
  "secondary_npcs": [{"name": "Specific named figure from the card, its greetings, or its lorebook", "role": "Who they are and what they want in one clause", "relationship_status": "How they currently stand toward the scene/{{user}}", "affinity": "warm|neutral|hostile|wary"}],
  "extra_locations": [{"name": "Scene-usable place named by the card or its lorebook", "description": "2-3 sentences: what happens there, who holds it, one sensory detail", "atmosphere": "One short sensory sentence: light, sound, smell, texture", "tags": ["short lowercase tags"], "default_time": "Plain time-of-day name"}]
}

Rules:
- secondary_npcs: 0-5, only figures the card actually introduces (greetings, lorebook entries, description). Every NPC must want something; say what in "role". Invent a name only when the opening clearly needs a counterpart the card implies but does not name.
- extra_locations: 2-6 places the card names. Each must be usable as a scene: a place someone can stand, speak, and act — not an abstraction (a culture, a rank tier, a faction, an organization, a class of people), not a bare region or city name, and never a filler like "<Name>'s Domain" or "<Name>'s Sanctum". Lorebook entry names are candidates only when the entry describes a place; entries about people, ranks, rules or lore belong in world_description, not here.
- character_skills: name the card's own systems when it has them (its ranks, schools, professions) instead of generic fantasy abilities.
- Keep every string free of markdown and of {{char}}/{{user}} template syntax except relationship_status and user_skills where {{user}} is natural.
- Return valid JSON only, no commentary before or after."""


def _read_file_bytes(path: str | None) -> Optional[bytes]:
    """Read a file's bytes, or None when it is missing or unreadable.

    Blocking, so callers that run on the event loop hand it to
    `asyncio.to_thread`. The read is BOUNDED and refuses a non-regular file:
    `image_path` can arrive from a request body, and `open()` on a FIFO blocks
    forever while `/dev/zero` reads without end — either one pins the loop (or
    a worker thread and RAM) for the life of the process.
    """
    if not path:
        return None
    import stat as _stat

    from core.upload_validation import MAX_INPUT_SIZE_MB, MB

    try:
        if not _stat.S_ISREG(os.stat(path).st_mode):
            logger.warning("reverse_vision_path_not_regular_file", path=path)
            return None
        with open(path, "rb") as handle:
            data = handle.read(MAX_INPUT_SIZE_MB * MB + 1)
    except (OSError, ValueError):
        return None
    if len(data) > MAX_INPUT_SIZE_MB * MB:
        logger.warning("reverse_vision_image_too_large", path=path)
        return None
    return data


def _extract_json_object(raw_text: str) -> Optional[Dict[str, Any]]:
    """Extract a JSON object from an LLM response that may include markdown fences."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    snippet = cleaned[start : end + 1]
    try:
        parsed = json.loads(snippet)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


async def _run_llm_completion(
    session: Session,
    *,
    kind: str,
    system_prompt: str,
    user_content: Any,
    max_output_tokens: int,
    temperature: float,
    timeout: float,
) -> tuple[Optional[str], str]:
    """Execute one LLM request and return `(raw_text_or_None, engine_label)`.

    Resolves the control-plane target for `kind` once: the (provider, model)
    pair comes from `resolve_llm_target`, never legacy default provider +
    separately resolved model.
    """
    from services.llm_config import resolve_llm_target

    try:
        target = resolve_llm_target(kind, session)
    except Exception as exc:
        logger.debug("world_onboarding_target_resolve_failed", kind=kind, error=str(exc))
        return None, "heuristic"
    provider_id = target.provider_id
    if not provider_id:
        resolved = resolve_default_provider(session)
        if not resolved:
            return None, "heuristic"
        provider_id = resolved[0]
    provider = session.get(Provider, provider_id)
    if not provider or not provider.enabled:
        return None, "heuristic"

    try:
        from services.engines.engine_factory import get_engine

        engine = get_engine(provider.id, provider)
        if engine is None:
            return None, "heuristic"

        model_id = target.model_id
        workflow = {
            "type": kind,
            "model": model_id,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": temperature,
            "max_output_tokens": max_output_tokens,
        }
        full_text = ""
        async for event in engine.run_inference(workflow, timeout=timeout):
            if not isinstance(event, dict):
                continue
            event_kind = event.get("event")
            if event_kind == "delta":
                if event.get("text"):
                    full_text += str(event["text"])
            elif event_kind == "completed":
                outputs = event.get("outputs") or []
                first = outputs[0] if outputs and isinstance(outputs[0], dict) else {}
                content = first.get("content") or first.get("text")
                if content:
                    full_text = str(content)
            elif event_kind in ("failed", "error"):
                logger.debug(
                    "world_onboarding_llm_error_event",
                    kind=kind,
                    error=event.get("message") or event.get("error"),
                )
                return None, "heuristic"
            elif event_kind == "token" and event.get("text"):
                full_text += str(event["text"])
            elif event.get("status") == "success":
                output = event.get("output") or {}
                if isinstance(output, dict) and output.get("text"):
                    full_text = str(output["text"])
                elif event.get("text"):
                    full_text = str(event["text"])

        cleaned = full_text.strip()
        if cleaned:
            return cleaned, f"llm:{provider_id}:{model_id}"
    except Exception as exc:
        logger.debug("world_onboarding_llm_fallback", kind=kind, error=str(exc))

    return None, "heuristic"


async def _run_llm_json(
    session: Session,
    *,
    kind: str,
    system_prompt: str,
    user_content: Any,
    max_output_tokens: int = 1200,
    temperature: float = 0.2,
    timeout: float = 25.0,
) -> tuple[Optional[Dict[str, Any]], str]:
    """Run a structured JSON request against the active LLM provider for `kind`.

    Returns `(parsed_dict_or_None, engine_label)`. Never raises so callers can
    fall back cleanly to deterministic extraction when no provider is online.
    """
    raw_text, engine_label = await _run_llm_completion(
        session,
        kind=kind,
        system_prompt=system_prompt,
        user_content=user_content,
        max_output_tokens=max_output_tokens,
        temperature=temperature,
        timeout=timeout,
    )
    if raw_text is not None:
        parsed = _extract_json_object(raw_text)
        if parsed is not None:
            return parsed, engine_label
    return None, "heuristic"


async def _run_llm_text(
    session: Session,
    *,
    kind: str,
    system_prompt: str,
    user_content: Any,
    max_output_tokens: int = 1200,
    temperature: float = 0.4,
    timeout: float = 25.0,
) -> tuple[Optional[str], str]:
    """Run an LLM request returning raw text against the active LLM provider for `kind`.

    Returns `(text_or_None, engine_label)`. Never raises so callers fall back cleanly.
    """
    return await _run_llm_completion(
        session,
        kind=kind,
        system_prompt=system_prompt,
        user_content=user_content,
        max_output_tokens=max_output_tokens,
        temperature=temperature,
        timeout=timeout,
    )


async def _analyze_avatar_with_vision(
    session: Session,
    avatar_bytes: Optional[bytes],
    char_name: str,
    char_description: str,
    use_vision: bool = True,
) -> tuple[Dict[str, Any], bool]:
    """Analyze a character card's embedded portrait via Vision LLM if available."""
    if not avatar_bytes or not use_vision:
        return {}, False

    b64_img = base64.b64encode(avatar_bytes).decode("ascii")
    data_uri = f"data:image/png;base64,{b64_img}"
    blocks = app_config.get_system_prompt_blocks() or {}
    system_prompt = blocks.get("vision_avatar_analysis") or (
        "You are analyzing a character portrait for a living-world character record. Describe only what the image shows: "
        "appearance, hair, eyes, expression, clothing, accessories, setting and light behind them. Return ONLY valid JSON with keys:\n"
        "- visual_tags: array of 8-12 concise appearance tags a prompt writer can reuse (hair color/style, eye color, features, lighting)\n"
        "- outfit_description: concise description of the outfit worn in the image (max 80 chars)\n"
        '- wardrobe_presets: array of 2-3 objects `{"name": "...", "outfit": "...", "visual_tags": "..."}`\n'
        "- inferred_location: backdrop/setting visible in the image (max 60 chars)\n"
        "- inferred_time_of_day: lighting/time of day visible (e.g. 'Neon-lit Midnight', 'Golden Hour')\n"
        "- inferred_mood: facial expression/demeanor (max 40 chars)\n"
        "Do not invent features the image does not show."
    )
    user_content = [
        {
            "type": "text",
            "text": f"Character Name: {char_name}\nCard context: {(char_description or '')[:500]}",
        },
        {"type": "image_url", "image_url": {"url": data_uri}},
    ]
    parsed, engine_label = await _run_llm_json(
        session,
        kind="vision",
        system_prompt=system_prompt,
        user_content=user_content,
        max_output_tokens=500,
        timeout=20.0,
    )
    if parsed and engine_label != "heuristic":
        return parsed, True
    return {}, False


def _extract_visual_tags_heuristic(text: str, existing_tags: Optional[List[str]] = None) -> List[str]:
    """Extract appearance/visual tags from character description when Vision LLM is offline."""
    tags: List[str] = []
    for t in existing_tags or []:
        t_clean = str(t).strip()
        if t_clean and t_clean not in tags:
            tags.append(t_clean)

    patterns = [
        r"\b((?:silver|golden|blonde|black|crimson|red|blue|white|violet|purple|emerald|amber|pink|brown|dark|long|short|braided|twin-tail)\s+(?:hair|eyes|locks|braids))\b",
        r"\b(elf ears|pointed ears|horns|wings|halo|cybernetic\s+\w+|glowing\s+\w+|heterochromia|glasses|eyepatch|scar|freckles|pale skin|tan skin)\b",
    ]
    for pat in patterns:
        for match in re.finditer(pat, text or "", flags=re.IGNORECASE):
            val = match.group(1).strip().lower()
            if val and val not in [x.lower() for x in tags]:
                tags.append(val)
            if len(tags) >= 12:
                break
    if not tags:
        # Honest emptiness over invented specificity: filler tags like
        # "expressive eyes" read as analysis results and pollute image
        # prompts. One neutral tag says exactly what is known.
        tags = ["character portrait"]
    return tags[:12]


# --- Enrichment curation -------------------------------------------------
# The blueprint LLM is good at synthesis and careless at curation: lorebook
# ENTRY TITLES ("Idol Culture", "S-Class Heroes") arrive as "locations",
# heuristic extraction mints "<Name>'s Domain" filler rows, and raw card
# scenario text dumps into descriptions. These helpers are the quality
# gate between synthesis and commit. A location earns a row only if a
# scene can physically happen there.

_LOCATION_ABSTRACTION_HINTS = (
    " culture",
    " industry",
    " society",
    "religion",
    "organization",
    "organisation",
    "faction",
    "guild system",
    "rank system",
    "level system",
    "magic system",
    "politics",
    "history",
    "lore",
    "species",
    "identity",
    "heroes",
    "association",
    "neighborhood",
    "neighbourhood",
    "students",
    "citizens",
)

# Raw card-text dumps: ST scaffold keys and lorebook-entry headers that
# heuristic extraction copies verbatim into descriptions. Checked against
# the ORIGINAL text — `_detemplate_location_text` strips the brackets, so
# a post-clean check would never see them.
_LOCATION_RAW_DUMP_MARKERS = (
    "[genre",
    "[setting",
    "[scenario",
    "primary world setting surrounding",
    "key setting associated with",
)
_LOCATION_RAW_DUMP_RE = re.compile(r"\[\s*[A-Z][A-Z0-9 _-]{2,40}:")


def _is_raw_dump_description(description: str) -> bool:
    lowered = (description or "").lower()
    if any(marker in lowered for marker in _LOCATION_RAW_DUMP_MARKERS):
        return True
    return bool(_LOCATION_RAW_DUMP_RE.search(description or ""))


_LOCATION_PLACE_HINTS = (
    "plaza",
    "market",
    "square",
    "street",
    "alley",
    "road",
    "bridge",
    "tower",
    "castle",
    "keep",
    "temple",
    "shrine",
    "school",
    "academy",
    "university",
    "college",
    "library",
    "tavern",
    "inn",
    "cafe",
    "café",
    "restaurant",
    "shop",
    "store",
    "workshop",
    "forge",
    "office",
    "headquarters",
    "station",
    "port",
    "harbor",
    "harbour",
    "dock",
    "forest",
    "grove",
    "field",
    "garden",
    "park",
    "beach",
    "shore",
    "island",
    "mountain",
    "cave",
    "tunnel",
    "underpass",
    "apartment",
    "house",
    "home",
    "room",
    "bedroom",
    "hallway",
    "corridor",
    "stairwell",
    "courtyard",
    "palace",
    "throne",
    "vault",
    "ruin",
    "camp",
    "village",
    "town",
    "city",
    "kingdom",
    "realm",
    "district",
    "sector",
    "zone",
    "spire",
    "citadel",
    "sanctuary",
    "arena",
    "colosseum",
    "theater",
    "theatre",
    "church",
    "cathedral",
    "chapel",
    "monastery",
    "prison",
    "dungeon",
    "lab",
    "laboratory",
    "hospital",
    "clinic",
    "pharmacy",
    "bakery",
    "bar",
    "club",
    "gym",
    "dojang",
    "dojo",
    "shrine",
    "precinct",
    "base",
    "barracks",
    "outpost",
    "fort",
    "gate",
    "archway",
    "window",
    "windowsill",
    "door",
    "treeline",
    "crossing",
    "ford",
    "warrens",
    "slums",
    "undercity",
    "rooftop",
    "balcony",
    "terrace",
    "deck",
    "cabin",
    "lodge",
    "hut",
    "tent",
    "caravan",
    "train",
    "ship",
    "airship",
    "rig",
)


def _detemplate_location_text(value: str, char_name: str = "") -> str:
    """Expand card macros in authored location text back to plain prose.

    Location names/descriptions are world canon, not prompt templates:
    `{{user}}'s House` and `[Setting: ...]` dumps must never reach the
    vault. `{{char}}` resolves to the character name; `{{user}}` to a
    neutral "the visitor" only inside descriptions (names come from the
    card, so a macro in a NAME means the row is mislabeled anyway and the
    quality gate rejects it before this runs).
    """
    text = str(value or "")
    if char_name:
        text = re.sub(r"\{\{char\}\}", char_name, text, flags=re.IGNORECASE)
        text = re.sub(r"\{char\}", char_name, text)
    text = re.sub(r"\{\{user\}\}", "the visitor", text, flags=re.IGNORECASE)
    text = re.sub(r"\{user\}", "the visitor", text)
    text = re.sub(r"\{\{persona\}\}", "the visitor", text, flags=re.IGNORECASE)
    # Strip ST bracket scaffolding left by raw-dump descriptions.
    text = re.sub(r"\[\s*(?:Setting|Scenario|World)\s*:\s*", "", text, flags=re.IGNORECASE)
    text = text.replace("[", "").replace("]", "")
    return re.sub(r"\s+", " ", text).strip()


def _location_name_key(name: str) -> str:
    """Dedupe key tolerant of the Academy duplicates we actually saw:
    'Magic Schools / Magic Academy' vs 'The Magic Academy'."""
    key = re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower())
    words = [w for w in key.split() if w not in ("the", "a", "an") and len(w) > 2]
    return " ".join(sorted(set(words)))


def _location_quality(name: str, description: str, char_name: str) -> tuple[bool, str]:
    """(keep, reason) for one candidate location row.

    `description` must be the ORIGINAL (pre-de-template) text when the
    caller has it: raw-dump detection keys on ST scaffold (`[Setting:`,
    `[GENRE:`) that de-templating strips. `_curate_locations` passes the
    original; the commit-time mint passes "" (the name gate still runs).
    """
    clean_name = (name or "").strip()
    desc = (description or "").strip()
    if not clean_name or len(clean_name) < 3 or len(clean_name) > 75:
        return False, "name-length"
    if "{{" in clean_name or "{char}" in clean_name.lower() or "{user}" in clean_name.lower():
        return False, "macro-in-name"
    lowered_name = clean_name.lower().strip(" .,:;!?-")
    # ST scaffold prefixes copied from card text ("Setting: X's Domain",
    # "[Setting: ...]") — a description header, never a place name.
    if lowered_name.startswith(("setting:", "scenario:", "world:", "[", "(")):
        return False, "scaffold-prefix"
    if clean_name.endswith(":"):
        return False, "scaffold-suffix"
    if any(filler in lowered_name for filler in ("'s domain", "'s vault", "'s sanctum", "'s realm", "'s territory")):
        return False, "filler-possessive"
    # Temporal narrative suffixes are greeting prose, not place names
    # ("Adventurer's Guild just four days prior", "the forge three days ago").
    if re.search(
        r"\b(?:just|only)?\s*(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|a few|several)\s+"
        r"(?:seconds?|minutes?|hours?|days?|weeks?|months?|years?)\s+(?:ago|prior|earlier|before)\s*$",
        lowered_name,
    ) or re.search(r"\b(?:yesterday|tonight|last night|this morning)\s*$", lowered_name):
        return False, "temporal-suffix"
    if char_name and lowered_name == char_name.lower():
        return False, "character-name"
    if any(hint in f" {lowered_name} " for hint in _LOCATION_ABSTRACTION_HINTS) and not any(
        hint in lowered_name for hint in _LOCATION_PLACE_HINTS
    ):
        return False, "abstraction"
    # Fragment names: a lone city/region word ("Tokyo") or a title tail
    # with no place shape. Two-plus words with a capitalized word, or any
    # known place hint, reads as a scene-usable name.
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z'-]*", clean_name)]
    if len(words) <= 2 and not any(hint in lowered_name for hint in _LOCATION_PLACE_HINTS):
        if not (len(words) == 2 and words[1][0].isupper()):
            return False, "fragment-name"
    if _is_raw_dump_description(desc):
        return False, "raw-dump"
    if "{{" in desc:
        return False, "raw-dump"
    generic = (
        "primary world setting surrounding",
        "key setting associated with",
        "region in ",
    )
    if any(g in desc.lower() for g in generic) and len(desc) < 120:
        return False, "generic-description"
    return True, "ok"


def _curate_locations(
    raw_locations: List[Dict[str, Any]],
    *,
    char_name: str,
    primary_name: str = "",
    cap: int = 6,
) -> List[Dict[str, Any]]:
    """Quality gate + dedupe + cap over blueprint location candidates.

    The primary (opening) location is guaranteed a slot: it is prepended
    when the candidates lack a usable row for it — the timeline start
    label must resolve to a real Location, not free text.
    """
    cleaned: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()
    primary_clean = _detemplate_location_text(primary_name or "", char_name)
    for loc in raw_locations or []:
        if not isinstance(loc, dict):
            continue
        raw_name = str(loc.get("name") or "")
        raw_desc = str(loc.get("description") or "")
        name = _detemplate_location_text(raw_name, char_name)
        desc = _detemplate_location_text(raw_desc, char_name)
        # Gate on BOTH texts: the raw name/description carries the scaffold
        # markers de-templating strips; the cleaned text carries the
        # de-templated name the gate's name rules key on. A rejection from
        # either check is final.
        keep_raw, _ = _location_quality(name, raw_desc, char_name)
        keep_clean, _ = _location_quality(name, desc, char_name)
        if not (keep_raw and keep_clean):
            continue
        key = _location_name_key(name)
        if key in seen_keys:
            continue
        # Containment dedupe: "The Magic Academy" vs "Magic Schools /
        # Magic Academy" — sorted word sets differ but one contains the
        # other and they share a distinctive word. First name wins.
        key_words = set(key.split())
        distinctive = {w for w in key_words if len(w) >= 5}
        if any(
            (key_words <= kept_words or kept_words <= key_words) and (key_words & kept_words & distinctive)
            for kept_words in (set(k.split()) for k in seen_keys)
        ):
            continue
        seen_keys.add(key)
        cleaned.append(
            {
                "name": name[:75],
                "description": desc[:900] or f"A place in {char_name}'s world.",
                "atmosphere": str(loc.get("atmosphere") or "").strip()[:300],
                "tags": coerce_string_list(loc.get("tags")) or ["world location"],
                "default_time": str(loc.get("default_time") or "").strip(),
                "selected": True,
            }
        )
    if primary_clean:
        primary_key = _location_name_key(primary_clean)
        primary_words = set(primary_key.split())
        # Containment preference: the LLM's opening-place string is often a
        # fuller phrase than the curated row ("A coffee shop booth by the
        # window, Tokyo" vs the row "The Coffee Shop"). When a kept row's
        # words sit inside the primary string, surface that row as primary
        # instead of minting a stub-described duplicate.
        contained_idx = next(
            (
                i
                for i, loc in enumerate(cleaned)
                if set(_location_name_key(loc["name"]).split()) <= primary_words
                and len(set(_location_name_key(loc["name"]).split())) >= 1
            ),
            None,
        )
        if contained_idx is not None:
            cleaned.insert(0, cleaned.pop(contained_idx))
        elif primary_key not in seen_keys:
            keep, _ = _location_quality(primary_clean, "", char_name)
            if keep:
                cleaned.insert(
                    0,
                    {
                        "name": primary_clean[:75],
                        "description": f"The opening setting where scenes with {char_name} begin.",
                        "tags": ["primary setting"],
                        "default_time": "",
                        "selected": True,
                    },
                )
    return cleaned[:cap]


# Set-dressing terms vision loves to report that are not identity: they
# make image prompts dress the scene instead of the character.
_SET_DRESSING_TAG_PARTS = (
    "chair",
    "sofa",
    "couch",
    "table",
    "desk setting",
    "backlight",
    "rim light",
    "lighting",
    "sitting",
    "crossed legs",
    "standing",
    "pose",
    "background",
    "setting",
    "indoors",
    "outdoors",
    "close-up",
    "full body",
    "upper body",
    "portrait",
    "photograph",
    "illustration",
    "anime style",
    "wet hair",
    "dirty face",
)


def filter_visual_tags(tags: List[str]) -> List[str]:
    """Drop set-dressing tokens from vision/heuristic visual tags."""
    out: List[str] = []
    for raw in tags or []:
        tag = str(raw or "").strip()
        if not tag:
            continue
        lowered = tag.lower()
        if any(part in lowered for part in _SET_DRESSING_TAG_PARTS):
            continue
        if tag not in out:
            out.append(tag)
    return out[:12]


def _looks_like_world_card_data(description: str, personality: str = "") -> bool:
    """World-card shape check for the blueprint path (mirrors the import
    report's heuristic in api/routes/world_vault/characters.py, which this
    service cannot import without a cycle)."""
    desc = str(description or "")
    if len(desc) < 1500:
        return False
    lowered = desc.lower()
    markers = (
        "is the world",
        "{{char}} is",
        "the world of",
        "this world",
        "world bible",
        "setting:",
        "impersonates",
        "is not a person",
        "not a character",
        "is an object",
        "roleplay setting",
    )
    if any(marker in lowered for marker in markers):
        return True
    heading_lines = sum(1 for line in desc.splitlines() if line.strip().endswith(":"))
    first_person = lowered.count(" i ") + lowered.count(" i'm") + lowered.count(" my ")
    return heading_lines >= 4 and first_person == 0


def _extract_locations_from_card(
    char_name: str,
    description: str,
    scenario_text: str,
    first_mes: str,
    alternate_greetings: List[str],
    character_book: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Deterministically extract candidate World Vault Locations from card text & greetings."""
    locations: List[Dict[str, Any]] = []
    seen_names: set[str] = set()

    def _add_loc(name: str, desc: str, tags: Optional[List[str]] = None, time_str: Optional[str] = None) -> None:
        clean_name = re.sub(r"^[\s\-•*]+|[\s.,;:!?]+$", "", (name or "").strip())
        if not clean_name or len(clean_name) < 3 or len(clean_name) > 75:
            return
        key = clean_name.lower()
        if key in seen_names:
            return
        seen_names.add(key)
        locations.append(
            {
                "name": clean_name[:75],
                "description": (desc or f"Key setting associated with {char_name}.")[:400],
                "tags": tags or [" atmospheric lighting", "detailed background"],
                "default_time": time_str or "Evening",
                "selected": True,
            }
        )

    primary_loc = _infer_location_from_text(first_mes, scenario_text, description)
    primary_time = _infer_time_from_text(first_mes, scenario_text, description) or "Evening"
    if primary_loc:
        _add_loc(
            primary_loc,
            scenario_text[:280] if scenario_text else f"The primary opening setting where {char_name} is encountered.",
            tags=["primary setting", "cinematic environment"],
            time_str=primary_time,
        )

    for idx, alt in enumerate(alternate_greetings or []):
        alt_loc = _infer_location_from_text(alt)
        alt_time = _infer_time_from_text(alt) or primary_time
        if alt_loc:
            _add_loc(
                alt_loc,
                f"Setting from alternate greeting #{idx + 1}: {alt[:180]}...",
                tags=["alternate scenario setting"],
                time_str=alt_time,
            )

    # Scan character_book entries for place/location keywords
    if isinstance(character_book, dict):
        raw_entries = character_book.get("entries")
        entry_list = (
            list(raw_entries.values())
            if isinstance(raw_entries, dict)
            else (raw_entries if isinstance(raw_entries, list) else [])
        )
        place_Words = (
            "city",
            "kingdom",
            "realm",
            "district",
            "tower",
            "castle",
            "academy",
            "station",
            "sector",
            "tavern",
            "sanctuary",
            "temple",
            "forest",
            "ruins",
            "manor",
            "palace",
            "lab",
            "citadel",
            "alley",
            "vault",
        )
        for entry in entry_list[:30]:
            if not isinstance(entry, dict):
                continue
            comment = str(entry.get("comment") or entry.get("name") or "").strip()
            keys = entry.get("keys") or entry.get("key") or []
            first_key = str(keys[0]).strip() if isinstance(keys, list) and keys else ""
            title = comment or first_key
            content = str(entry.get("content") or "").strip()
            combined = f"{title} {content[:120]}".lower()
            if title and any(pw in combined for pw in place_Words):
                _add_loc(title, content[:320], tags=["lorebook location"])

    if not locations:
        _add_loc(
            f"{char_name}'s Domain",
            scenario_text[:280] if scenario_text else f"The primary world setting surrounding {char_name}.",
            tags=["signature setting", "atmospheric lighting"],
            time_str=primary_time,
        )
    return locations[:8]


def _derive_scenario_title(text: str, idx: int, loc: Optional[str] = None) -> str:
    """Derive a punchy, evocative scenario title from greeting text and location.

    Greeting-opening fragments ("... It", "N-NYAAA!?!") are not titles:
    the derived form needs real words before it wins over the
    location-based or numbered fallbacks.
    """
    clean = re.sub(r"[*_#\"“”\[\]\(\)]", "", (text or "").strip())
    clean = re.sub(r"!https?://\S+", "", clean).strip()
    first_non_empty = [line.strip() for line in clean.splitlines() if line.strip()]
    first_line = first_non_empty[0] if first_non_empty else ""

    # Check for quotes naming a tavern, forge, institution, etc. A quoted
    # greeting shout ("N-NYAAA!?!") is dialogue, not a place name: require
    # at least two words.
    m_name = re.search(r"['\"‘“]([^'\"’”]{3,35})['\"’”]", text or "")
    if m_name:
        spot = m_name.group(1).strip()
        # Dialogue ends in terminal punctuation; a place name does not.
        if len(spot.split()) >= 2 and not spot.endswith((".", "!", "?")):
            if loc and spot.lower() in loc.lower():
                return f"At {spot}"
            return f"{spot} Encounter"

    words = first_line.split()[:6]
    derived = " ".join(words).rstrip(".,;:-!?—")
    derived_words = [w for w in derived.split() if any(ch.isalpha() for ch in w)]
    first_word_ok = bool(derived_words) and (
        sum(ch.isalpha() for ch in derived_words[0]) / max(len(derived_words[0]), 1) >= 0.7
    )
    if len(derived_words) >= 3 and len(derived) >= 12 and derived[:1].isalnum() and first_word_ok:
        return derived[:60]

    if loc and len(loc) <= 30 and loc.lower() not in ("starting area", "unknown", "domain"):
        if idx == 0:
            return f"Arrival at {loc}"
        return f"Encounter at {loc}"
    return f"Scenario #{idx + 1}"


def _build_scenarios_from_greetings(
    char_name: str,
    scenario_text: str,
    first_mes: str,
    alternate_greetings: List[str],
    default_location: str,
    default_time: str,
) -> List[Dict[str, Any]]:
    """Turn `first_mes` + `alternate_greetings` into selectable World Vault Scenario blueprints."""
    scenarios: List[Dict[str, Any]] = []
    if first_mes and first_mes.strip():
        loc = _infer_location_from_text(first_mes, scenario_text) or default_location
        tim = _snap_time_label(_infer_time_from_text(first_mes, scenario_text) or default_time)
        title = _derive_scenario_title(first_mes, 0, loc)
        scenarios.append(
            {
                "id": "scenario_0",
                "title": title[:80] or f"{char_name} — Canonical Opening",
                "description": (scenario_text or first_mes[:240]).strip()[:500],
                "first_mes": first_mes.strip(),
                "location_name": loc,
                "story_time": tim,
                "is_primary": True,
                "selected": True,
            }
        )

    for idx, alt in enumerate(alternate_greetings or []):
        alt_clean = (alt or "").strip()
        if not alt_clean:
            continue
        loc = _infer_location_from_text(alt_clean, scenario_text) or default_location
        tim = _snap_time_label(_infer_time_from_text(alt_clean) or default_time)
        title = _derive_scenario_title(alt_clean, idx + 1, loc)
        scenarios.append(
            {
                "id": f"scenario_{idx + 1}",
                "title": title[:80],
                "description": f"Alternate opening scenario for {char_name}: {alt_clean[:220]}",
                "first_mes": alt_clean,
                "location_name": loc,
                "story_time": tim,
                "is_primary": False,
                "selected": True,
            }
        )
    return scenarios[:30]


def _persona_title_from_role(extracted: str, char_name: str) -> str:
    """A picker-safe Persona name from a captured role clause.

    The capture is a sentence fragment ("frustrated, so he goes to take a
    nap", "an Anomaly—unregistered and without status"); the first four
    words capitalized make a terrible name. Keep only the head noun
    phrase: drop subordinate clauses (comma/conjunction tails), strip
    leading articles, and take up to three content words. Narrative
    fragments with no noun head fall back to a relational default.
    """
    head = re.split(r"[,;—]| and | but | who | which | so that ", extracted or "", maxsplit=1)[0].strip()
    head = re.sub(r"^(?:a|an|the)\s+", "", head, flags=re.IGNORECASE)
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z'-]*", head)]
    stop_starts = {
        "is",
        "was",
        "are",
        "were",
        "be",
        "been",
        "he",
        "she",
        "it",
        "they",
        "you",
        "so",
        "then",
        "and",
        "but",
        "just",
        "now",
    }
    if words and words[0].lower() in stop_starts:
        words = []
    # A lone participle ("frustrated") is a mood, not a name.
    if len(words) == 1 and re.search(r"(ed|ing)$", words[0], flags=re.IGNORECASE):
        words = []
    title = " ".join(w.capitalize() for w in words[:3]).strip(" ,.")
    if len(title) < 3 or not any(ch.isalpha() for ch in title):
        return f"{char_name}'s Companion"
    return title[:60]


def _infer_persona_from_card(
    char_name: str,
    description: str,
    scenario_text: str,
    first_mes: str,
    suggested_persona: Optional[str] = None,
) -> Dict[str, Any]:
    """Infer a suggested User Persona (`{{user}}`) and skillset from the card's opening."""
    combined = "\n".join(filter(None, [suggested_persona, scenario_text, first_mes, description[:600]]))
    role_title = "Protagonist / Companion"
    role_desc = (suggested_persona or "").strip()

    role_patterns = [
        r"\{\{user\}\}\s+is\s+([^\n.!?;]{5,110})",
        r"\byou\s+are\s+(?:a|an|the)\s+([^\n.!?;]{5,90})",
        r"\bas\s+(?:her|his|their)\s+([a-zA-Z\s\-]{4,40}),\s+you\b",
    ]
    if not role_desc:
        for pat in role_patterns:
            m = re.search(pat, combined, flags=re.IGNORECASE)
            if m:
                extracted = m.group(1).strip()
                role_desc = f"Role inferred from {char_name}'s scenario: {extracted}."
                role_title = _persona_title_from_role(extracted, char_name)
                break

    if not role_desc:
        role_desc = f"The central counterpart interacting with {char_name} in this world."

    user_skills = _extract_skills_from_text(role_desc)
    if not user_skills:
        user_skills = ["Situational Awareness", "Persuasion", "Resolve"]

    return {
        "create": False,
        "name": role_title[:60],
        "description": role_desc[:500],
        "skills": user_skills[:6],
    }


def _build_wardrobe_presets(
    char_name: str,
    default_outfit: str,
    visual_tags: List[str],
    vision_wardrobe: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Build 2-4 named Wardrobe presets for 1-click outfit switching."""
    presets: List[Dict[str, Any]] = []
    seen: set[str] = set()

    if isinstance(vision_wardrobe, list):
        for item in vision_wardrobe:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            outfit = str(item.get("outfit") or "").strip()
            if name and outfit and name.lower() not in seen:
                seen.add(name.lower())
                presets.append(
                    {
                        "name": name[:40],
                        "outfit": outfit[:160],
                        "visual_tags": str(item.get("visual_tags") or ", ".join(visual_tags[:4]))[:160],
                    }
                )

    base_outfit = default_outfit or f"{char_name}'s signature attire"
    if "signature attire" not in seen and "default" not in seen:
        presets.insert(
            0,
            {
                "name": "Signature Attire",
                "outfit": base_outfit,
                "visual_tags": ", ".join(visual_tags[:5]),
            },
        )
    if len(presets) < 3:
        presets.append(
            {
                "name": "Casual / Rest",
                "outfit": f"Relaxed off-duty attire suited to {char_name}'s style",
                "visual_tags": "casual clothes, relaxed posture, soft lighting",
            }
        )
        presets.append(
            {
                "name": "Action / Expedition",
                "outfit": f"Practical travel cloak and reinforced gear for {char_name}",
                "visual_tags": "travel cloak, action pose, dramatic lighting",
            }
        )
    return presets[:5]


def _detect_and_extract_multi_characters(
    primary_name: str,
    description: str,
    personality: str,
    avatar_b64: Optional[str] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Detect cards defining multiple characters (e.g. duo cards like Fuwawa & Mococo)."""
    if not description:
        return None

    char_blocks = list(
        re.finditer(
            r"([A-Za-z0-9\s\-]+)\s*=\s*\{Character\([\"']?([^\"')]+)[\"']?\)(.*?)(?=(?:[A-Za-z0-9\s\-]+\s*=\s*\{Character|\Z))",
            description,
            flags=re.DOTALL | re.IGNORECASE,
        )
    )
    if len(char_blocks) >= 2:
        extracted = []
        for match in char_blocks:
            c_name = match.group(2).strip() or match.group(1).strip()
            c_body = match.group(3).strip()
            app_match = re.search(r"Appearance\(([^)]+)\)", c_body, flags=re.IGNORECASE)
            per_match = re.search(r"Personality\(([^)]+)\)", c_body, flags=re.IGNORECASE)
            vis_tags = []
            if app_match:
                vis_tags = [re.sub(r"[\'\"+]", "", s).strip() for s in app_match.group(1).split("+") if s.strip()]
            extracted.append(
                {
                    "name": c_name,
                    "description": c_body[:1500],
                    "personality": per_match.group(1).strip() if per_match else "",
                    "visual_tags": vis_tags or ["character portrait", "detailed"],
                    "avatar_base64": avatar_b64,
                    "character_skills": ["Coordination", "Agility", "Companion Resolve"],
                    "selected": True,
                }
            )
        return extracted

    return None


# --- Per-field enrichment --------------------------------------------------
# SillyTavern cards pack personality and scenario INTO the description
# ("personality to most: shy, distrustful…", "[Scenario: …]") while the
# dedicated fields stay empty: 13/19 cards in the corpus audit had an
# empty personality. The split below recovers that authored text
# deterministically; the LLM field passes then fill whatever is still
# missing, one call per field with a field-specific prompt, budgeted by
# what the resolved provider/model can actually emit.

_PACKED_PERSONALITY_RE = re.compile(
    r"(?:^|\n)\s*(?:personality(?:\s+(?:to|with|around|toward|towards)\s+[^\n:]{1,30})?|traits?|temperament|de[meanour]+nour)\s*:\s*",
    flags=re.IGNORECASE,
)
_PACKED_SCENARIO_RE = re.compile(
    r"\[\s*Scenario\s*:\s*([^\]]+)\]",
    flags=re.IGNORECASE,
)


def _split_packed_description(description: str) -> tuple[str, str]:
    """Recover (personality, scenario) packed into an ST description.

    Authored-text only (no invention): labelled trait blocks and bracketed
    scenario scaffolding. Returns empty strings when nothing is packed.
    The description itself is kept whole by callers — the traits remain
    valid description content; duplication in the prompt is the safe side
    of the trade against lossy subtraction.
    """
    text = str(description or "")
    personality_parts: List[str] = []
    for m in _PACKED_PERSONALITY_RE.finditer(text):
        tail = text[m.end() :]
        stop = re.search(r"\n\s*(?:[A-Za-z][^:\n]{1,30}:|sex\s*:|race\s*:|age\s*:|appearance\s*:)", tail)
        block = tail[: stop.start()] if stop else tail.split("\n")[0]
        block = block.strip().strip("[]")
        if len(block) >= 12:
            personality_parts.append(block)
    scenario_parts = [m.group(1).strip() for m in _PACKED_SCENARIO_RE.finditer(text) if len(m.group(1).strip()) >= 20]
    return "\n".join(personality_parts)[:2000], "\n".join(scenario_parts)[:2000]


def _field_token_budget(session: Session, kind: str = "world_onboarding", *, floor: int = 800, cap: int = 8192) -> int:
    """Output-token budget for an enrichment call, from the provider's own
    resolved limits (`effective_limits` already clamps to the model's known
    output cap). Hardcoded guesses are what truncated the blueprint pass
    at 1800 tokens before; the provider's number is the contract."""
    try:
        from services.llm_config import effective_limits

        budget = int(effective_limits(session, kind).get("max_output_tokens") or 0)
    except Exception:
        budget = 0
    if budget <= 0:
        budget = 2000
    return max(floor, min(budget, cap))


_FIELD_EVIDENCE_CAP = 4000


def _field_evidence(char_name: str, description: str, personality: str, scenario_text: str, first_mes: str) -> str:
    return (
        f"Character: {char_name}\n"
        f"Description: {(description or '')[:_FIELD_EVIDENCE_CAP]}\n"
        f"Personality (may be empty): {(personality or '')[:1200]}\n"
        f"Scenario (may be empty): {(scenario_text or '')[:1200]}\n"
        f"Opening Greeting: {(first_mes or '')[:1500]}"
    )


_PERSONALITY_FIELD_PROMPT = (
    "You distill a character card's personality into a rich personality profile for a living-world roleplay engine. "
    "Write 3-5 sentences (more if the card supports it): core traits, how they present to strangers vs intimates, "
    "speech habits and tells, wants and fears, and the contradictions that make them playable. Distill ONLY what the "
    "card evidence supports — never contradict it, never invent a backstory. Plain prose, no markdown, no labels. "
    "Return the profile text only."
)
_SCENARIO_FIELD_PROMPT = (
    "You write the scenario (scene setup) for a character card entering a living-world roleplay engine. Write one "
    "rich paragraph (3-6 sentences): where and when the story opens, {{user}}'s role in it as the card implies, the "
    "central tension or hook, and what is at stake. Distill ONLY what the card evidence supports; expand implication "
    "into concrete scene facts but never contradict the card. Plain prose, no markdown. Return the scenario text only."
)
_WORLD_DESCRIPTION_FIELD_PROMPT = (
    "You describe a roleplay world for a living-world engine. Write 4-6 sentences: what this place is, its "
    "atmosphere and sensory texture, who holds power and who wants what, the central tension that gives scenes "
    "stakes, and the world's operating rules (magic/tech/culture constraints) when the card states them. Ground "
    "every claim in the card evidence; invent only atmosphere, never facts that contradict the card. Plain prose, "
    "no markdown. Return the description only."
)
_LOCATION_DETAIL_FIELD_PROMPT = (
    "You describe one place in a roleplay world. Return exactly two lines:\n"
    "DESCRIPTION: 2-3 sentences — what happens there, who holds it or uses it, one sensory detail.\n"
    "ATMOSPHERE: one short sensory sentence (light, sound, smell, texture) a writer can reuse.\n"
    "Ground both in the card evidence provided; invent texture, not contradictions. No markdown."
)
_MES_EXAMPLE_FIELD_PROMPT = (
    "You write example dialogue (<START> blocks) for a character card, matching the greeting's voice, tics, and "
    "formatting exactly. Write 2 short exchanges: {{user}} speaks, then the character replies in voice (action in "
    "asterisks if the greeting does that). Reuse names/places the card establishes. Return only the exchanges, "
    "each block separated by <START>."
)
_LORE_SYNTHESIS_PROMPT = (
    "You write codex lore entries for a roleplay world whose card carries no embedded lorebook. Return ONLY JSON: "
    '{"entries": [{"keys": ["trigger", "words"], "category": "faction|place|rule|history|item|figure", '
    '"content": "one standalone fact a scene can act on, 1-3 sentences"}]}. Write 3-6 entries grounded in the card '
    "evidence: the world's operating rules, its factions or powers, its defining places, its stakes. Distill, "
    "never contradict."
)


async def _run_field_text(session: Session, *, system_prompt: str, user_content: str, floor: int = 800) -> str:
    """One prose field pass, retried once on an empty/whisper-thin reply.

    Empty string on total failure — callers keep their heuristic/empty
    fallback; a failed field never fails the import. The retry runs hotter
    (temperature 0.7) so a refusals-shaped first sample doesn't repeat.
    """
    budget = _field_token_budget(session, floor=floor)
    best = ""
    for temperature in (0.4, 0.7):
        try:
            text, _engine = await _run_llm_text(
                session,
                kind="world_onboarding",
                system_prompt=system_prompt,
                user_content=user_content,
                max_output_tokens=budget,
                temperature=temperature,
                timeout=120.0,
            )
        except Exception:
            text = None
        candidate = (text or "").strip()
        if len(candidate) > len(best):
            best = candidate
        if len(best) >= 120:
            break
    return best


async def analyze_card_for_onboarding(
    session: Session,
    *,
    file_bytes: bytes,
    filename: str,
    use_vision: bool = True,
) -> Dict[str, Any]:
    """Parse a SillyTavern card (.png/.json/.charx) and synthesize a rich WorldOnboardingBlueprint."""
    if not file_bytes:
        raise ValidationError("Character card file is empty")

    is_png = file_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    try:
        # Parsing (incl. PNG decode) is CPU work; keep it off the loop.
        char_data, avatar_bytes, _archive_members = await asyncio.to_thread(
            parse_card_file, file_bytes, filename or "card.png"
        )
    except CardParseError as exc:
        raise ValidationError(str(exc)) from exc

    char_name = str(char_data.get("name") or "").strip()
    if not char_name:
        raise ValidationError("Character card must have a name")

    return await _synthesize_card_blueprint(
        session,
        char_data=char_data,
        avatar_bytes=avatar_bytes,
        source_format="png" if is_png else ("charx" if (filename or "").lower().endswith(".charx") else "json"),
        use_vision=use_vision,
        existing_character_id=None,
    )


async def analyze_existing_character_for_onboarding(
    session: Session,
    *,
    character_id: str,
    use_vision: bool = True,
) -> Dict[str, Any]:
    """Build a WorldOnboardingBlueprint from an already-imported Character in the DB."""
    character = session.get(Character, character_id)
    if not character:
        raise NotFoundError("Character", character_id)

    avatar_bytes = await asyncio.to_thread(_read_file_bytes, character.avatar_path)

    char_data = character.model_dump()
    if character.embedded_lorebook_id:
        book = session.get(Lorebook, character.embedded_lorebook_id)
        if book:
            entries = session.exec(select(LorebookEntry).where(LorebookEntry.lorebook_id == book.id)).all()
            char_data["character_book"] = {
                "name": book.name,
                "description": book.description,
                "entries": [
                    {
                        "keys": e.keys,
                        "content": e.content,
                        "enabled": e.enabled,
                        "constant": e.constant,
                        "comment": e.insertion_order,
                    }
                    for e in entries
                ],
            }

    return await _synthesize_card_blueprint(
        session,
        char_data=char_data,
        avatar_bytes=avatar_bytes,
        source_format="existing_character",
        use_vision=use_vision,
        existing_character_id=character.id,
    )


def _plausible_location(value: object, char_name: str = "") -> str:
    """A default-location candidate that looks like a place, or "".

    The LLM blueprint pass echoes card-name fragments (“(Free-friendly)” from
    “(Free-friendly) Isekai - …”) when asked for a location and the card does
    not state one plainly. Those must fall through to text inference instead
    of becoming the character's home. The name gate is the same one
    `_curate_locations` applies to rows, minus description checks:
    scaffold prefixes, filler possessives and fragment names are rejected
    here so a junk default never seeds the timeline start label.
    """
    text = str(value or "").strip()
    if len(text) < 3 or text.startswith("(") or "friendly)" in text.lower():
        return ""
    keep, _ = _location_quality(text, "", char_name)
    return text if keep else ""


def _snap_time_label(value: object, fallback: str = "Evening") -> str:
    """Map a free-text time label onto a canonical calendar phase.

    Card text and the blueprint LLM both produce flavor labels
    ("Starlight Dusk", "Dusk (Rift Anomaly)", "Late Night") that the
    tick-calendar commit validation rejects outright. Synthesis must
    emit only canonical phases (Dawn/Morning/Midday/Afternoon/Evening/
    Night): exact match wins, then keyword containment, then fallback.
    """
    text = str(value or "").strip()
    if not text:
        return fallback
    lowered = text.lower()
    for canonical in ("Dawn", "Morning", "Midday", "Afternoon", "Evening", "Night"):
        if lowered == canonical.lower():
            return canonical
    keywords = (
        (("dusk", "twilight", "sunset", "evening"), "Evening"),
        (("dawn", "sunrise"), "Dawn"),
        (("midnight", "late night"), "Night"),
        (("high noon", "midday", "noon"), "Midday"),
        (("morning",), "Morning"),
        (("afternoon",), "Afternoon"),
        (("night",), "Night"),
    )
    for needles, canonical in keywords:
        if any(needle in lowered for needle in needles):
            return canonical
    return fallback


async def _synthesize_card_blueprint(
    session: Session,
    *,
    char_data: Dict[str, Any],
    avatar_bytes: Optional[bytes],
    source_format: str,
    use_vision: bool,
    existing_character_id: Optional[str],
) -> Dict[str, Any]:
    char_name = str(char_data.get("name") or "Character").strip()
    description = str(char_data.get("description") or "").strip()
    personality = str(char_data.get("personality") or "").strip()
    scenario_text = str(char_data.get("scenario") or "").strip()
    first_mes = str(char_data.get("first_mes") or "").strip()
    alternate_greetings = list(char_data.get("alternate_greetings") or [])
    character_book = char_data.get("character_book")
    # Recover personality/scenario packed into the description (ST style)
    # before anything reads those fields: 13/19 cards left them empty while
    # the traits sat in the description all along.
    if not personality or not scenario_text:
        _packed_pers, _packed_scen = _split_packed_description(description)
        if not personality and _packed_pers:
            personality = _packed_pers
        if not scenario_text and _packed_scen:
            scenario_text = _packed_scen

    # 1. Optional Vision LLM pass on embedded avatar portrait
    vision_data, vision_used = await _analyze_avatar_with_vision(
        session,
        avatar_bytes=avatar_bytes,
        char_name=char_name,
        char_description=description,
        use_vision=use_vision,
    )

    # 2. Optional Util LLM pass for World & Statekeeper blueprint enrichment
    blocks = app_config.get_system_prompt_blocks() or {}
    llm_system = blocks.get("world_onboarding") or _WORLD_ONBOARDING_FALLBACK_PROMPT
    # The lorebook index (entry names + trigger keys) is the card's own table
    # of its world — factions, places, named figures — so the blueprint pass
    # reads it instead of guessing a setting from the description alone.
    lorebook_index = ""
    if isinstance(character_book, dict):
        book_lines = []
        for entry in (character_book.get("entries") or [])[:30]:
            if not isinstance(entry, dict):
                continue
            entry_name = str(entry.get("name") or entry.get("comment") or "").strip()
            entry_keys = ", ".join(str(k) for k in (entry.get("keys") or [])[:6])
            if entry_name or entry_keys:
                book_lines.append(f"- {entry_name} (keys: {entry_keys})")
        if book_lines:
            lorebook_index = "\n".join(book_lines)
    creator_notes = str(char_data.get("creator_notes") or "").strip()
    llm_user = (
        f"Card Name: {char_name}\n"
        f"Description: {description[:4000]}\n"
        f"Personality: {personality[:1200]}\n"
        f"Scenario: {scenario_text[:1200]}\n"
        f"Opening Greeting: {first_mes[:1500]}\n"
        + (f"Alternate Greetings: {len(alternate_greetings)} variant openings exist.\n" if alternate_greetings else "")
        + (f"Embedded Lorebook Index:\n{lorebook_index}\n" if lorebook_index else "")
        + (f"Creator Notes: {creator_notes[:800]}\n" if creator_notes else "")
        + f"Vision Analysis: {json.dumps(vision_data) if vision_data else 'N/A'}"
    )
    llm_blueprint, engine_used = await _run_llm_json(
        session,
        kind="world_onboarding",
        system_prompt=llm_system,
        user_content=llm_user,
        # The comprehensive blueprint (world + NPCs + locations) runs past
        # 1800 output tokens on this provider; a truncated reply fails JSON
        # parsing and silently degrades the whole pass to heuristics. Budget
        # from the resolved provider/model cap instead of a hardcoded guess.
        max_output_tokens=_field_token_budget(session, floor=2000, cap=12288),
        timeout=120.0,
    )
    if llm_blueprint is None:
        # Truncated/malformed JSON (the classic provider-cap failure): one
        # retry with a compact-output reminder before degrading to heuristics.
        llm_blueprint, engine_used = await _run_llm_json(
            session,
            kind="world_onboarding",
            system_prompt=llm_system,
            user_content=llm_user
            + "\n\nIMPORTANT: reply with compact JSON only — no markdown fences, no commentary, keep every string tight.",
            max_output_tokens=_field_token_budget(session, floor=2000, cap=12288),
            temperature=0.1,
            timeout=120.0,
        )
    llm_bp = llm_blueprint or {}

    # 3. Combine Vision + LLM + Heuristic fallbacks
    is_world_card = _looks_like_world_card_data(description, personality)
    visual_tags = filter_visual_tags(
        vision_data.get("visual_tags")
        if isinstance(vision_data.get("visual_tags"), list) and vision_data.get("visual_tags")
        else _extract_visual_tags_heuristic(description, char_data.get("visual_tags"))
    )
    default_location = (
        _plausible_location(llm_bp.get("default_location"), char_name)
        or _plausible_location(vision_data.get("inferred_location"), char_name)
        or _plausible_location(char_data.get("default_location"), char_name)
        or _plausible_location(_infer_location_from_text(first_mes, scenario_text, description), char_name)
        or f"{char_name} — Opening Scene"
    )
    default_time = _snap_time_label(
        str(llm_bp.get("default_time") or "").strip()
        or str(vision_data.get("inferred_time_of_day") or "").strip()
        or str(char_data.get("default_time") or "").strip()
        or _infer_time_from_text(first_mes, scenario_text, description)
        or "Evening"
    )
    # A world card has no body to dress: the portrait outfit is the artist's
    # costume for a mascot, not scene canon. Blueprint outfit (scene dress)
    # still applies; vision outfit is suppressed for world-shaped cards.
    outfit = (
        ("" if is_world_card else str(vision_data.get("outfit_description") or "").strip())
        or str(llm_bp.get("character_outfit") or "").strip()
        or ("" if is_world_card else _infer_outfit_from_text(description, first_mes))
        or ("" if is_world_card else f"{char_name}'s signature attire")
    )
    mood = (
        str(llm_bp.get("character_mood") or "").strip()
        or str(vision_data.get("inferred_mood") or "").strip()
        or _infer_mood_from_text(first_mes, personality, description)
        or "Attentive and in-character"
    )
    activity = (
        str(llm_bp.get("current_activity") or "").strip()
        or _infer_activity_from_text(first_mes, scenario_text)
        or f"Engaging with {{{{user}}}} in {default_location}"
    )
    rel_status = (
        str(llm_bp.get("relationship_status") or "").strip()
        or _infer_relationship_from_text(scenario_text, description, first_mes)
        or "New acquaintance"
    )

    char_skills = (
        coerce_string_list(llm_bp.get("character_skills"))
        or _extract_skills_from_text(f"{description}\n{personality}\n{scenario_text}")
        or ["Observation", "Composure", "Tactical Intuition"]
    )
    persona_bp = _infer_persona_from_card(
        char_name,
        description,
        scenario_text,
        first_mes,
        char_data.get("suggested_persona"),
    )
    if isinstance(llm_bp.get("user_skills"), list) and llm_bp.get("user_skills"):
        persona_bp["skills"] = coerce_string_list(llm_bp["user_skills"])[:8]
    # The blueprint persona was always synthesized and always dropped at
    # commit (`create` stayed False from the heuristic). It becomes a real
    # Persona row when the card gives the {{user}} figure a distinct role
    # (an inferred title/description beyond the generic fallback) or the
    # card carries a suggested_persona of its own.
    _persona_desc = str(persona_bp.get("description") or "").strip()
    _generic_persona = f"The central counterpart interacting with {char_name} in this world."
    if _persona_desc and _persona_desc != _generic_persona:
        persona_bp["create"] = True

    wardrobe = _build_wardrobe_presets(
        char_name,
        outfit,
        visual_tags,
        vision_data.get("wardrobe_presets") if isinstance(vision_data.get("wardrobe_presets"), list) else None,
    )

    locations = _extract_locations_from_card(
        char_name=char_name,
        description=description,
        scenario_text=scenario_text,
        first_mes=first_mes,
        alternate_greetings=alternate_greetings,
        character_book=character_book,
    )
    if isinstance(llm_bp.get("extra_locations"), list):
        for eloc in llm_bp["extra_locations"]:
            if isinstance(eloc, dict) and eloc.get("name"):
                locations.append(
                    {
                        "name": str(eloc["name"]).strip()[:75],
                        "description": str(eloc.get("description") or f"Region in {char_name}'s world.")[:900],
                        "atmosphere": str(eloc.get("atmosphere") or "").strip()[:300],
                        "tags": eloc.get("tags") if isinstance(eloc.get("tags"), list) else ["world location"],
                        "default_time": str(eloc.get("default_time") or default_time),
                        "selected": True,
                    }
                )
    # Quality gate over the merged candidates (heuristic + LLM): filler,
    # abstractions, raw dumps and duplicates never reach the vault, and
    # the opening place is guaranteed a real row.
    locations = _curate_locations(locations, char_name=char_name, primary_name=default_location)
    if locations:
        # The curated list's first entry is the primary (containment
        # preference or guaranteed mint). Every downstream reference —
        # character default, snapshot clock, scenario fallbacks — must
        # name that exact row, not the raw LLM string.
        default_location = locations[0]["name"]

    scenarios = _build_scenarios_from_greetings(
        char_name=char_name,
        scenario_text=scenario_text,
        first_mes=first_mes,
        alternate_greetings=alternate_greetings,
        default_location=default_location,
        default_time=default_time,
    )

    # Relationships (Multi-target: {{user}} + any secondary NPCs)
    relationships: List[Dict[str, Any]] = [
        {
            "target_name": "{{user}}",
            "target_type": "user",
            "status": rel_status,
            "affinity": "neutral",
            "notes": f"Opening dynamic in {default_location}",
        }
    ]
    if isinstance(llm_bp.get("secondary_npcs"), list):
        for npc in llm_bp["secondary_npcs"][:5]:
            if isinstance(npc, dict) and npc.get("name"):
                relationships.append(
                    {
                        "target_name": str(npc["name"]).strip(),
                        "target_type": "character",
                        "status": str(npc.get("relationship_status") or npc.get("role") or "Known figure").strip(),
                        "affinity": str(npc.get("affinity") or "neutral").strip(),
                        "notes": str(npc.get("role") or "").strip(),
                    }
                )

    inventory = coerce_string_list(llm_bp.get("inventory"))

    world_name = (
        str(llm_bp.get("world_name") or "").strip()
        or (
            str(character_book.get("name")).strip()
            if isinstance(character_book, dict) and character_book.get("name")
            else ""
        )
        or f"Chronicles of {char_name}"
    )
    world_description = (
        str(llm_bp.get("world_description") or "").strip()
        or scenario_text
        or description[:400]
        or f"The world and canonical setting of {char_name}."
    )

    lorebook_bp: Dict[str, Any] = {
        "create": False,
        "name": f"{world_name} Lorebook",
        "description": f"World lore and codex entries for {world_name}.",
        "entries": [],
    }
    mapped_book = lorebook_from_character_book(character_book) if character_book else None
    if mapped_book:
        book_kwargs, entry_kwargs = mapped_book
        lorebook_bp = {
            "create": True,
            "name": book_kwargs.get("name") or f"{char_name} Lorebook",
            "description": book_kwargs.get("description") or f"Embedded lorebook from {char_name}'s card.",
            "entries": [
                {
                    "keys": e.get("keys") or [],
                    "content": e.get("content") or "",
                    "enabled": e.get("enabled", True),
                    "constant": e.get("constant", False),
                }
                for e in entry_kwargs[:50]
            ],
        }

    # 4. Per-field enrichment: one LLM call per sparse field, field-specific
    # prompt, provider-capped budget. Each pass is failure-isolated — a
    # dead field keeps its heuristic/empty value and never fails the import.
    _evidence = _field_evidence(char_name, description, personality, scenario_text, first_mes)
    if not is_world_card and len(personality) < 120:
        _filled = await _run_field_text(session, system_prompt=_PERSONALITY_FIELD_PROMPT, user_content=_evidence)
        if len(_filled) > len(personality):
            personality = _filled[:3000]
    if len(scenario_text) < 120:
        _filled = await _run_field_text(session, system_prompt=_SCENARIO_FIELD_PROMPT, user_content=_evidence)
        if len(_filled) > len(scenario_text):
            scenario_text = _filled[:3000]
    if len(world_description) < 300:
        _filled = await _run_field_text(session, system_prompt=_WORLD_DESCRIPTION_FIELD_PROMPT, user_content=_evidence)
        if len(_filled) > len(world_description):
            world_description = _filled[:3000]
    # Location detail: rows with a stub description OR no atmosphere get a
    # dedicated pass each (cap 6 rows). A rich description alone no longer
    # starves the atmosphere field.
    _loc_enriched = 0
    for _loc in locations:
        if _loc_enriched >= 6:
            break
        if len(str(_loc.get("description") or "")) >= 180 and len(str(_loc.get("atmosphere") or "")) >= 40:
            continue
        _filled = await _run_field_text(
            session,
            system_prompt=_LOCATION_DETAIL_FIELD_PROMPT,
            user_content=(f"Place: {_loc.get('name')}\nExisting note: {_loc.get('description') or ''}\n\n{_evidence}"),
            floor=600,
        )
        _desc_part, _atmos_part = _filled, ""
        for _line in _filled.splitlines():
            _s = _line.strip()
            if _s.upper().startswith("DESCRIPTION:"):
                _desc_part = _s.split(":", 1)[1].strip()
            elif _s.upper().startswith("ATMOSPHERE:"):
                _atmos_part = _s.split(":", 1)[1].strip()
        _improved = False
        if len(_desc_part) > len(str(_loc.get("description") or "")):
            _loc["description"] = _desc_part[:900]
            _improved = True
        if _atmos_part:
            _loc["atmosphere"] = _atmos_part[:300]
            _improved = True
        if _improved:
            _loc_enriched += 1
    # Lore synthesis: cards without an embedded book still deserve a codex.
    if not lorebook_bp.get("entries"):
        try:
            _lore_parsed, _lore_engine = await _run_llm_json(
                session,
                kind="world_onboarding",
                system_prompt=_LORE_SYNTHESIS_PROMPT,
                user_content=_evidence,
                max_output_tokens=_field_token_budget(session, floor=1200),
                timeout=120.0,
            )
        except Exception:
            _lore_parsed = None
        _synth_entries = []
        for _e in (_lore_parsed or {}).get("entries") or []:
            if isinstance(_e, dict) and str(_e.get("content") or "").strip():
                _synth_entries.append(
                    {
                        "keys": coerce_string_list(_e.get("keys")),
                        "content": str(_e.get("content")).strip()[:1200],
                        "enabled": True,
                        "constant": False,
                        "category": str(_e.get("category") or "").strip() or None,
                        "tags": coerce_string_list(_e.get("tags")),
                        "secondary_keys": coerce_string_list(_e.get("secondary_keys")),
                    }
                )
        if _synth_entries:
            lorebook_bp = {
                "create": True,
                "name": f"{world_name} Lorebook",
                "description": f"Synthesized codex entries for {world_name} from {char_name}'s card.",
                "entries": _synth_entries[:6],
            }
    mes_example = str(char_data.get("mes_example") or "").strip()
    if not mes_example:
        _filled = await _run_field_text(session, system_prompt=_MES_EXAMPLE_FIELD_PROMPT, user_content=_evidence)
        if _filled:
            mes_example = _filled[:3000]

    initial_state_snapshot = {
        "character_mood": mood,
        "current_activity": activity,
        "character_outfit": outfit,
        "wardrobe": wardrobe,
        "relationship_status": rel_status,
        "relationships": relationships,
        "character_skills": char_skills,
        "user_skills": persona_bp["skills"],
        "inventory": inventory,
        "scene_tension": 2.0,
        "emotional_tone": "neutral",
        "character_expression": "neutral",
        "fate_check_enabled": False,
        "fate_difficulty": "auto",
        "fate_outcome_override": "auto",
        "world_clock": {
            "day": 1,
            "time_of_day": default_time,
            "location": default_location,
            "chronology_log": [
                {
                    "day": 1,
                    "time": default_time,
                    "location": default_location,
                    "event": f"Opening scene with {char_name} at {default_location}.",
                }
            ],
        },
    }

    avatar_b64 = base64.b64encode(avatar_bytes).decode("ascii") if avatar_bytes else None

    multi_chars = _detect_and_extract_multi_characters(char_name, description, personality, avatar_b64=avatar_b64)

    source_card = {
        "name": char_name,
        "card_spec": char_data.get("card_spec") or "chara_card_v2",
        "card_spec_version": char_data.get("card_spec_version") or "2.0",
        "creator": char_data.get("creator") or "",
        "character_version": char_data.get("character_version") or "",
        "description": description,
        "personality": personality,
        "scenario": scenario_text,
        "first_mes": first_mes,
        "alternate_greetings": alternate_greetings,
        "group_greetings": char_data.get("group_greetings") or [],
        "system_prompt": char_data.get("system_prompt") or "",
        "post_history_instructions": char_data.get("post_history_instructions") or "",
        "creator_notes": char_data.get("creator_notes") or "",
        "mes_example": char_data.get("mes_example") or "",
        "tags": char_data.get("tags") or [],
        "character_book": character_book,
        "extensions": char_data.get("extensions") or {},
        "avatar_base64": avatar_b64,
    }

    return {
        "source_type": "character_card",
        "source_card": source_card,
        "world": {
            "mode": "create",
            "existing_world_id": char_data.get("world_id"),
            "name": world_name,
            "description": world_description,
        },
        "characters": [
            {
                "existing_character_id": existing_character_id,
                "name": char_name,
                "description": description,
                "personality": personality,
                "scenario": scenario_text,
                "first_mes": first_mes,
                "alternate_greetings": alternate_greetings,
                "mes_example": mes_example,
                "system_prompt": char_data.get("system_prompt") or "",
                "append_system_prompt": char_data.get("append_system_prompt") or "",
                "creator_notes": char_data.get("creator_notes") or "",
                "suggested_persona": persona_bp["description"],
                "visual_tags": visual_tags,
                "tags": char_data.get("tags") or [],
                "default_location": default_location,
                "default_time": default_time,
                "character_skills": char_skills,
                "wardrobe": wardrobe,
                "avatar_base64": avatar_b64,
                "card_spec": char_data.get("card_spec"),
                "card_spec_version": char_data.get("card_spec_version"),
                "card_metadata": char_data.get("card_metadata"),
                "selected": True,
            }
        ],
        "multi_characters_detected": bool(multi_chars),
        "available_multi_characters": multi_chars or [],
        "locations": locations,
        "scenarios": scenarios,
        "persona": persona_bp,
        "lorebook": lorebook_bp,
        "relationships": relationships,
        "initial_state_snapshot": initial_state_snapshot,
        "analysis_meta": {
            "engine_used": engine_used,
            "vision_used": vision_used,
            "source_format": source_format,
            "greetings_count": 1 + len(alternate_greetings),
            "locations_count": len(locations),
            "lore_entries_count": len(lorebook_bp["entries"]),
            "multi_characters_count": len(multi_chars) if multi_chars else 1,
        },
    }


def _extract_text_from_document_bytes(file_bytes: bytes, filename: str) -> str:
    """Extract plain text from .pdf, .txt, or .md bytes."""
    lower = (filename or "").lower()
    if lower.endswith(".pdf") or file_bytes[:4] == b"%PDF":
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(file_bytes))
            pages_text: List[str] = []
            for idx, page in enumerate(reader.pages[:60]):
                txt = (page.extract_text() or "").strip()
                if txt:
                    pages_text.append(f"--- Page {idx + 1} ---\n{txt}")
            extracted = "\n\n".join(pages_text).strip()
            if not extracted:
                raise ValidationError("PDF contains no extractable text (it may be scanned images only)")
            return extracted
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError(f"Failed to parse PDF document: {exc}") from exc

    try:
        return file_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return file_bytes.decode("latin-1", errors="replace")


def _heuristic_extract_cast_and_world_from_prose(text: str, title: str) -> Dict[str, Any]:
    """Deterministic fallback extractor when ingesting a story/PDF without an active LLM."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if len(p.strip()) > 30]
    opening_prose = "\n\n".join(paragraphs[:3])[:1200] if paragraphs else text[:1000]

    # Find capitalized names that appear frequently or near dialogue verbs
    stop_words = {
        "The",
        "And",
        "But",
        "For",
        "Nor",
        "Yet",
        "With",
        "From",
        "Into",
        "Upon",
        "Over",
        "After",
        "Before",
        "While",
        "When",
        "Where",
        "What",
        "Which",
        "Who",
        "Whom",
        "Whose",
        "This",
        "That",
        "These",
        "Those",
        "There",
        "Their",
        "They",
        "Them",
        "Then",
        "Than",
        "His",
        "Her",
        "Hers",
        "Him",
        "She",
        "He",
        "You",
        "Your",
        "Yours",
        "Our",
        "Ours",
        "Chapter",
        "Page",
        "Part",
        "Book",
        "Prologue",
        "Epilogue",
        "One",
        "Two",
        "Three",
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    }
    name_counts: Dict[str, int] = {}
    for match in re.finditer(r"\b([A-Z][a-z]{2,18})\b", text[:25000]):
        candidate = match.group(1)
        if candidate not in stop_words:
            name_counts[candidate] = name_counts.get(candidate, 0) + 1

    sorted_names = [name for name, count in sorted(name_counts.items(), key=lambda kv: (-kv[1], kv[0])) if count >= 2][
        :4
    ]
    if not sorted_names:
        sorted_names = ["Protagonist", "Deuteragonist"]

    default_loc = _infer_location_from_text(opening_prose, text[:4000]) or f"{title} — Central Setting"
    default_time = _snap_time_label(_infer_time_from_text(opening_prose, text[:4000]) or "Evening")

    characters: List[Dict[str, Any]] = []
    for idx, cname in enumerate(sorted_names[:3]):
        # Grab sentences mentioning this character
        char_sentences = [
            s.strip() for s in re.split(r"(?<=[.!?])\s+", text[:15000]) if re.search(rf"\b{re.escape(cname)}\b", s)
        ][:5]
        char_desc = " ".join(char_sentences)[:600] or f"Key character from '{title}'."
        skills = _extract_skills_from_text(char_desc) or ["Determination", "Observation", "Adaptability"]
        outfit = _infer_outfit_from_text(char_desc) or f"{cname}'s signature attire"
        characters.append(
            {
                "name": cname,
                "description": char_desc,
                "personality": f"Character from {title}. Expressive, story-driven demeanor.",
                "scenario": f"Adapted from the story '{title}' at {default_loc}.",
                "first_mes": opening_prose if idx == 0 else (char_sentences[0] if char_sentences else opening_prose),
                "alternate_greetings": paragraphs[3:5] if len(paragraphs) > 4 else [],
                "visual_tags": _extract_visual_tags_heuristic(char_desc),
                "default_location": default_loc,
                "default_time": default_time,
                "character_skills": skills,
                "wardrobe": _build_wardrobe_presets(cname, outfit, ["story character", "cinematic lighting"]),
                "selected": True,
            }
        )

    return {
        "world_name": title,
        "world_description": f"Interactive world adapted from '{title}'. {opening_prose[:280]}",
        "default_location": default_loc,
        "default_time": default_time,
        "characters": characters,
        "locations": [
            {
                "name": default_loc,
                "description": opening_prose[:320],
                "tags": ["story setting", "atmospheric"],
                "default_time": default_time,
                "selected": True,
            }
        ],
        "lore_entries": [
            {
                "keys": [title.split()[0].lower(), "chronicle", "premise"],
                "content": opening_prose[:600],
                "enabled": True,
                "constant": True,
            }
        ],
    }


async def analyze_document_for_world(
    session: Session,
    *,
    file_bytes: Optional[bytes] = None,
    filename: Optional[str] = None,
    raw_text: Optional[str] = None,
    title: Optional[str] = None,
) -> Dict[str, Any]:
    """Ingest a story PDF, Markdown/TXT file, or pasted prose and produce a Playable World Blueprint."""
    if file_bytes:
        extracted_text = _extract_text_from_document_bytes(file_bytes, filename or "story.txt")
    elif raw_text and raw_text.strip():
        extracted_text = raw_text.strip()
    else:
        raise ValidationError("Provide either a story file (.pdf, .txt, .md) or raw story text")

    if len(extracted_text.strip()) < 20:
        raise ValidationError("Story text is too short to extract a world blueprint")

    inferred_title = (
        (title or "").strip()
        or (
            os.path.splitext(os.path.basename(filename))[0].replace("_", " ").replace("-", " ").title()
            if filename
            else ""
        )
        or "Imported Story World"
    )

    heuristic_bp = _heuristic_extract_cast_and_world_from_prose(extracted_text, inferred_title)

    llm_system = (
        "You are extracting a playable living world from finished prose. Read the story excerpt and extract a World "
        "Blueprint as valid JSON only (only what the prose establishes; places must be usable as scenes, people must want something):\n"
        "{\n"
        '  "world_name": "Title of the world/setting",\n'
        '  "world_description": "2-3 sentence summary of the setting, tone, and central conflict",\n'
        '  "default_location": "Starting location name",\n'
        '  "default_time": "Starting time/era",\n'
        '  "characters": [\n'
        "    {\n"
        '      "name": "Character Name",\n'
        '      "description": "Rich appearance, backstory, and role",\n'
        '      "personality": "Personality traits and speech style",\n'
        '      "first_mes": "In-character opening scene from the story",\n'
        '      "visual_tags": ["tag1", "tag2", "tag3"],\n'
        '      "character_skills": ["Skill 1", "Skill 2", "Skill 3"],\n'
        '      "outfit": "Current outfit"\n'
        "    }\n"
        "  ],\n"
        '  "locations": [{"name": "...", "description": "...", "tags": ["tag1", "tag2"], "default_time": "..."}],\n'
        '  "lore_entries": [{"keys": ["keyword1", "keyword2"], "content": "World lore / faction / magic rule"}],\n'
        '  "persona": {"name": "Reader / Counterpart Role", "description": "...", "skills": ["Skill 1", "Skill 2"]},\n'
        '  "relationships": [{"target_name": "{{user}}", "target_type": "user", "status": "Companion", "affinity": "friendly"}]\n'
        "}"
    )
    llm_parsed, engine_used = await _run_llm_json(
        session,
        kind="story_ingest",
        system_prompt=llm_system,
        user_content=f"Story Title: {inferred_title}\n\nStory Excerpt:\n{extracted_text[:6000]}",
        max_output_tokens=1400,
        timeout=30.0,
    )

    bp = llm_parsed or heuristic_bp
    world_name = str(bp.get("world_name") or heuristic_bp["world_name"]).strip()
    world_desc = str(bp.get("world_description") or heuristic_bp["world_description"]).strip()
    default_loc = str(bp.get("default_location") or heuristic_bp["default_location"]).strip()
    default_time = str(bp.get("default_time") or heuristic_bp["default_time"]).strip()

    characters: List[Dict[str, Any]] = []
    raw_chars = (
        bp.get("characters")
        if isinstance(bp.get("characters"), list) and bp.get("characters")
        else heuristic_bp["characters"]
    )
    for c in raw_chars[:6]:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        cname = str(c["name"]).strip()
        cdesc = str(c.get("description") or f"Character from {world_name}.").strip()
        vtags = (
            c.get("visual_tags") if isinstance(c.get("visual_tags"), list) else _extract_visual_tags_heuristic(cdesc)
        )
        cskills = (
            c.get("character_skills") if isinstance(c.get("character_skills"), list) else ["Storycraft", "Resolve"]
        )
        coutfit = str(c.get("outfit") or _infer_outfit_from_text(cdesc) or f"{cname}'s signature attire").strip()
        characters.append(
            {
                "name": cname,
                "description": cdesc,
                "personality": str(c.get("personality") or "Expressive and grounded in the story world.").strip(),
                "scenario": f"Adapted from {world_name} at {default_loc}.",
                "first_mes": str(c.get("first_mes") or extracted_text[:800]).strip(),
                "alternate_greetings": c.get("alternate_greetings")
                if isinstance(c.get("alternate_greetings"), list)
                else [],
                "visual_tags": vtags,
                "default_location": default_loc,
                "default_time": default_time,
                "character_skills": cskills,
                "wardrobe": _build_wardrobe_presets(cname, coutfit, vtags),
                "selected": True,
            }
        )

    if not characters:
        characters = heuristic_bp["characters"]

    primary_char = characters[0]
    locations = (
        bp.get("locations")
        if isinstance(bp.get("locations"), list) and bp.get("locations")
        else heuristic_bp["locations"]
    )
    for loc in locations:
        if isinstance(loc, dict):
            loc.setdefault("selected", True)
            loc.setdefault("tags", ["story location"])
            loc.setdefault("default_time", default_time)

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", extracted_text) if len(p.strip()) > 40]
    opening_chunk = "\n\n".join(paragraphs[:3])[:1000] if paragraphs else extracted_text[:800]
    midpoint_chunk = (
        "\n\n".join(paragraphs[len(paragraphs) // 2 : len(paragraphs) // 2 + 2])[:1000] if len(paragraphs) > 4 else ""
    )

    scenarios = [
        {
            "title": f"Chapter 1 Opening: {default_loc}",
            "description": f"Begin at the canonical opening of '{world_name}'.",
            "first_mes": primary_char.get("first_mes") or opening_chunk,
            "location_name": default_loc,
            "story_time": default_time,
            "is_primary": True,
            "selected": True,
        }
    ]
    if midpoint_chunk:
        scenarios.append(
            {
                "title": "Mid-Story Divergence Point",
                "description": f"Enter '{world_name}' at a pivotal mid-story turning point and alter canon.",
                "first_mes": midpoint_chunk,
                "location_name": default_loc,
                "story_time": "Mid-Story Turning Point",
                "is_primary": False,
                "selected": True,
            }
        )

    persona_raw = bp.get("persona") if isinstance(bp.get("persona"), dict) else {}
    persona_bp = {
        "create": False,
        "name": str(persona_raw.get("name") or "Story Traveler").strip(),
        "description": str(
            persona_raw.get("description") or f"Active participant in the events of {world_name}."
        ).strip(),
        "skills": persona_raw.get("skills")
        if isinstance(persona_raw.get("skills"), list)
        else ["Foresight", "Persuasion", "Tactical Adaptability"],
    }

    relationships = (
        bp.get("relationships")
        if isinstance(bp.get("relationships"), list) and bp.get("relationships")
        else [
            {
                "target_name": "{{user}}",
                "target_type": "user",
                "status": "Story Counterpart",
                "affinity": "friendly",
                "notes": f"Central bond in {world_name}",
            }
        ]
    )
    for other_char in characters[1:]:
        relationships.append(
            {
                "target_name": other_char["name"],
                "target_type": "character",
                "status": "Fellow Cast Member",
                "affinity": "neutral",
                "notes": f"Co-stars in {world_name}",
            }
        )

    lore_entries = bp.get("lore_entries") if isinstance(bp.get("lore_entries"), list) else heuristic_bp["lore_entries"]
    initial_state_snapshot = {
        "character_mood": "Focused",
        "current_activity": f"Unfolding the opening chapter at {default_loc}",
        "character_outfit": primary_char["wardrobe"][0]["outfit"]
        if primary_char.get("wardrobe")
        else f"{primary_char['name']}'s attire",
        "wardrobe": primary_char.get("wardrobe") or [],
        "relationship_status": relationships[0]["status"],
        "relationships": relationships,
        "character_skills": primary_char.get("character_skills") or ["Observation"],
        "user_skills": persona_bp["skills"],
        "inventory": [],
        "scene_tension": 2.2,
        "emotional_tone": "dramatic_intense",
        "character_expression": "neutral",
        "fate_check_enabled": False,
        "fate_difficulty": "auto",
        "fate_outcome_override": "auto",
        "world_clock": {
            "day": 1,
            "time_of_day": default_time,
            "location": default_loc,
            "chronology_log": [
                {
                    "day": 1,
                    "time": default_time,
                    "location": default_loc,
                    "event": f"Story world '{world_name}' initialized at {default_loc}.",
                }
            ],
        },
    }

    return {
        "source_type": "document_story",
        "world": {
            "mode": "create",
            "existing_world_id": None,
            "name": world_name,
            "description": world_desc,
        },
        "characters": characters,
        "locations": locations,
        "scenarios": scenarios,
        "persona": persona_bp,
        "lorebook": {
            "create": True,
            "name": f"{world_name} Codex",
            "description": f"Extracted lore and world rules from '{inferred_title}'.",
            "entries": lore_entries,
        },
        "relationships": relationships,
        "initial_state_snapshot": initial_state_snapshot,
        "story_seed_content": extracted_text[:12000],
        "analysis_meta": {
            "engine_used": engine_used,
            "vision_used": False,
            "source_format": (os.path.splitext(filename or "")[1].lstrip(".") or "text").lower(),
            "characters_count": len(characters),
            "locations_count": len(locations),
            "lore_entries_count": len(lore_entries),
            "extracted_chars": len(extracted_text),
        },
    }


async def extract_scenarios_from_card_data(
    session: Session,
    *,
    char_name: str,
    scenario_text: str = "",
    first_mes: str = "",
    alternate_greetings: Optional[List[str]] = None,
    default_location: str = "Starting Area",
    default_time: str = "Evening",
    use_llm: bool = True,
) -> Dict[str, Any]:
    """Extract and refine Scenarios from first_mes and alternate_greetings."""
    scenarios = _build_scenarios_from_greetings(
        char_name=char_name,
        scenario_text=scenario_text,
        first_mes=first_mes,
        alternate_greetings=alternate_greetings or [],
        default_location=default_location,
        default_time=default_time,
    )
    engine_used = "heuristic"

    if use_llm and scenarios:
        llm_system = (
            "You are a Narrative Scenario Architect for a living world. Given character greetings, generate a punchy "
            "title (max 50 chars), inferred location name, starting phase of the day, and a 1-2 sentence scenario premise "
            "with the first tension already present for each greeting. Return valid JSON:\n"
            '{"scenarios": [{"id": "scenario_0", "title": "...", "location_name": "...", "story_time": "...", "description": "..."}]}'
        )
        sample_greetings = [
            {"id": s["id"], "preview": s["first_mes"][:300], "default_loc": s["location_name"]} for s in scenarios[:15]
        ]
        parsed, eng = await _run_llm_json(
            session,
            kind="scenario_refine",
            system_prompt=llm_system,
            user_content=f"Character: {char_name}\nContext: {scenario_text[:400]}\nGreetings:\n{json.dumps(sample_greetings)}",
            max_output_tokens=800,
        )
        if parsed and isinstance(parsed.get("scenarios"), list):
            engine_used = eng
            refined_by_id = {str(item.get("id")): item for item in parsed["scenarios"] if isinstance(item, dict)}
            for sc in scenarios:
                ref = refined_by_id.get(sc["id"])
                if ref:
                    if ref.get("title"):
                        sc["title"] = str(ref["title"]).strip()[:80]
                    if ref.get("location_name"):
                        sc["location_name"] = str(ref["location_name"]).strip()[:60]
                    if ref.get("story_time"):
                        sc["story_time"] = str(ref["story_time"]).strip()[:40]
                    if ref.get("description"):
                        sc["description"] = str(ref["description"]).strip()[:400]

    return {
        "scenarios": scenarios,
        "engine_used": engine_used,
        "total_count": len(scenarios),
    }


async def extract_visual_tags_section(
    session: Session,
    *,
    char_name: str,
    description: str = "",
    personality: str = "",
    avatar_base64: Optional[str] = None,
    existing_tags: Optional[List[str]] = None,
    use_vision: bool = True,
) -> Dict[str, Any]:
    """Generate image generation tags, wardrobe presets, and outfit description."""
    avatar_bytes = None
    if avatar_base64:
        try:
            b64_data = avatar_base64.split(",")[-1]
            avatar_bytes = base64.b64decode(b64_data)
        except Exception as exc:
            # Silent before: the vision pass then ran without the image and the
            # tags fell back to text heuristics, so the user got less accurate
            # presets with nothing saying the avatar had been ignored.
            logger.warning(
                "onboarding_avatar_decode_failed",
                char_name=char_name,
                error=str(exc),
            )
            avatar_bytes = None

    vision_data, vision_used = await _analyze_avatar_with_vision(
        session,
        avatar_bytes=avatar_bytes,
        char_name=char_name,
        char_description=description,
        use_vision=use_vision,
    )

    visual_tags = (
        vision_data.get("visual_tags")
        if isinstance(vision_data.get("visual_tags"), list) and vision_data.get("visual_tags")
        else _extract_visual_tags_heuristic(description, existing_tags)
    )

    outfit = (
        str(vision_data.get("outfit_description") or "").strip()
        or _infer_outfit_from_text(description)
        or f"{char_name}'s signature attire"
    )

    presets = _build_wardrobe_presets(
        char_name,
        outfit,
        visual_tags,
        vision_data.get("wardrobe_presets") if isinstance(vision_data.get("wardrobe_presets"), list) else None,
    )

    return {
        "visual_tags": visual_tags,
        "character_outfit": outfit,
        "wardrobe_presets": presets,
        "vision_used": vision_used,
        "engine_used": "vision" if vision_used else "heuristic",
    }


async def extract_statekeeper_turn0_section(
    session: Session,
    *,
    char_name: str,
    description: str = "",
    personality: str = "",
    scenario_text: str = "",
    first_mes: str = "",
    default_location: Optional[str] = None,
    default_time: Optional[str] = None,
    locked_fields: Optional[List[str]] = None,
    current_state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Synthesize or refresh Turn-0 Statekeeper fields, strictly preserving locked fields."""
    locked_set = set(locked_fields or [])
    curr = current_state or {}

    loc = (
        _plausible_location(default_location, char_name)
        or _plausible_location(_infer_location_from_text(first_mes, scenario_text, description), char_name)
        or f"{char_name} — Opening Scene"
    )
    tim = _snap_time_label(default_time or _infer_time_from_text(first_mes, scenario_text, description) or "Evening")

    llm_system = (
        "You are the Statekeeper seeding Turn 0 of a lived timeline. Synthesize the starting state snapshot for the "
        "opening scene as valid JSON (the facts the first beat must honor: where it is, what hour of the world's day it is, "
        "who is already mid-action):\n"
        "{\n"
        '  "character_mood": "Emotional state at start",\n'
        '  "current_activity": "Immediate action at start",\n'
        '  "character_outfit": "Detailed attire",\n'
        '  "scene_tension": 2.0,\n'
        '  "emotional_tone": "neutral",\n'
        '  "relationship_status": "Status toward {{user}}",\n'
        '  "character_skills": ["Skill 1", "Skill 2", "Skill 3"],\n'
        '  "user_skills": ["Skill 1", "Skill 2"],\n'
        '  "inventory": ["Item 1", "Item 2"]\n'
        "}"
    )
    llm_user = (
        f"Character: {char_name}\n"
        f"Description: {description[:600]}\n"
        f"Personality: {personality[:400]}\n"
        f"Scenario: {scenario_text[:500]}\n"
        f"Opening Greeting: {first_mes[:600]}\n"
        f"Location: {loc} ({tim})"
    )
    parsed, engine_used = await _run_llm_json(
        session,
        kind="statekeeper_turn0",
        system_prompt=llm_system,
        user_content=llm_user,
        max_output_tokens=700,
    )
    bp = parsed or {}

    mood = str(
        bp.get("character_mood") or _infer_mood_from_text(first_mes, personality, description) or "Composed"
    ).strip()
    activity = str(
        bp.get("current_activity")
        or _infer_activity_from_text(first_mes, scenario_text)
        or f"Meeting with {{{{user}}}} at {loc}"
    ).strip()
    outfit = str(
        bp.get("character_outfit") or _infer_outfit_from_text(description, first_mes) or f"{char_name}'s attire"
    ).strip()
    try:
        tension = float(bp.get("scene_tension", 2.0))
    except (ValueError, TypeError):
        tension = 2.0
    tone = str(bp.get("emotional_tone") or "neutral").strip()
    rel_status = str(
        bp.get("relationship_status")
        or _infer_relationship_from_text(scenario_text, description, first_mes)
        or "Acquaintance"
    ).strip()
    c_skills = (
        coerce_string_list(bp.get("character_skills"))
        or _extract_skills_from_text(f"{description}\n{personality}")
        or ["Composure", "Intuition"]
    )
    persona = _infer_persona_from_card(char_name, description, scenario_text, first_mes)
    u_skills = (
        coerce_string_list(bp.get("user_skills")) or persona.get("skills") or ["Situational Awareness", "Resolve"]
    )
    inv = coerce_string_list(bp.get("inventory"))

    # Respect locked fields!
    if "character_mood" in locked_set and "character_mood" in curr:
        mood = curr["character_mood"]
    if "current_activity" in locked_set and "current_activity" in curr:
        activity = curr["current_activity"]
    if "character_outfit" in locked_set and "character_outfit" in curr:
        outfit = curr["character_outfit"]
    if "scene_tension" in locked_set and "scene_tension" in curr:
        try:
            tension = float(curr["scene_tension"])
        except (ValueError, TypeError):
            # Every other locked field above is applied unconditionally. A
            # malformed locked value cannot be represented as a number, so the
            # lock is skipped — but silently, which made it look respected
            # while the generated value was used instead. Say so.
            logger.warning(
                "locked_scene_tension_not_numeric",
                value=curr["scene_tension"],
            )
    if "emotional_tone" in locked_set and "emotional_tone" in curr:
        tone = curr["emotional_tone"]
    if "relationship_status" in locked_set and "relationship_status" in curr:
        rel_status = curr["relationship_status"]
    if "character_skills" in locked_set and "character_skills" in curr:
        c_skills = curr["character_skills"]
    if "user_skills" in locked_set and "user_skills" in curr:
        u_skills = curr["user_skills"]
    if "inventory" in locked_set and "inventory" in curr:
        inv = curr["inventory"]

    snapshot = {
        "character_mood": mood,
        "current_activity": activity,
        "character_outfit": outfit,
        "wardrobe": curr.get("wardrobe") or _build_wardrobe_presets(char_name, outfit, []),
        "relationship_status": rel_status,
        "relationships": curr.get("relationships")
        or [
            {
                "target_name": "{{user}}",
                "target_type": "user",
                "status": rel_status,
                "affinity": "neutral",
                "notes": f"Opening dynamic at {loc}",
            }
        ],
        "character_skills": c_skills,
        "user_skills": u_skills,
        "inventory": inv,
        "scene_tension": tension,
        "emotional_tone": tone,
        "character_expression": curr.get("character_expression") or "neutral",
        "fate_check_enabled": curr.get("fate_check_enabled", False),
        "fate_difficulty": curr.get("fate_difficulty", "auto"),
        "fate_outcome_override": curr.get("fate_outcome_override", "auto"),
        "world_clock": curr.get("world_clock")
        or {
            "day": 1,
            "time_of_day": tim,
            "location": loc,
            "chronology_log": [
                {
                    "day": 1,
                    "time": tim,
                    "location": loc,
                    "event": f"Opening scene with {char_name} at {loc}.",
                }
            ],
        },
        "locked_fields": list(locked_set),
    }

    return {
        "initial_state_snapshot": snapshot,
        "engine_used": engine_used,
        "locked_fields_preserved": list(locked_set),
    }


async def extract_world_lore_section(
    session: Session,
    *,
    char_name: str,
    description: str = "",
    scenario_text: str = "",
    first_mes: str = "",
    character_book: Optional[Dict[str, Any]] = None,
    existing_locations: Optional[List[Dict[str, Any]]] = None,
    locked_fields: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Generate World setting, locations, and lorebook codex entries."""
    locked_set = set(locked_fields or [])

    world_name = (
        str(character_book.get("name")).strip()
        if isinstance(character_book, dict) and character_book.get("name")
        else ""
    ) or f"Chronicles of {char_name}"
    world_desc = scenario_text or description[:400] or f"The world and setting of {char_name}."

    locations = _extract_locations_from_card(
        char_name=char_name,
        description=description,
        scenario_text=scenario_text,
        first_mes=first_mes,
        alternate_greetings=[],
        character_book=character_book,
    )

    lorebook_bp = {
        "create": False,
        "name": f"{world_name} Lorebook",
        "description": f"World lore and codex entries for {world_name}.",
        "entries": [],
    }
    mapped_book = lorebook_from_character_book(character_book) if character_book else None
    if mapped_book:
        book_kwargs, entry_kwargs = mapped_book
        lorebook_bp = {
            "create": True,
            "name": book_kwargs.get("name") or f"{char_name} Lorebook",
            "description": book_kwargs.get("description") or f"Embedded lorebook from {char_name}'s card.",
            "entries": [
                {
                    "keys": e.get("keys") or [],
                    "content": e.get("content") or "",
                    "enabled": e.get("enabled", True),
                    "constant": e.get("constant", False),
                }
                for e in entry_kwargs[:50]
            ],
        }

    blocks = app_config.get_system_prompt_blocks() or {}
    llm_system = blocks.get("world_lore_enrich") or (
        "You are the World Lore Architect for a living world. From the character info, generate a cohesive setting "
        "with an evocative name, a 2-3 sentence overview stating the world's central tension, 2-4 places where scenes "
        "can actually happen, and 2-4 codex lore entries stated as standalone facts, as valid JSON:\n"
        "{\n"
        '  "world_name": "...",\n'
        '  "world_description": "...",\n'
        '  "locations": [{"name": "...", "description": "...", "tags": ["tag1"], "default_time": "..."}],\n'
        '  "lore_entries": [{"keys": ["keyword1"], "content": "..."}]\n'
        "}"
    )
    llm_user = (
        f"Character: {char_name}\n"
        f"Description: {description[:700]}\n"
        f"Scenario: {scenario_text[:500]}\n"
        f"Existing Lorebook: {len(lorebook_bp['entries'])} entries"
    )
    parsed, engine_used = await _run_llm_json(
        session,
        kind="world_lore_enrich",
        system_prompt=llm_system,
        user_content=llm_user,
        max_output_tokens=900,
    )
    if parsed:
        if "world_name" not in locked_set and parsed.get("world_name"):
            world_name = str(parsed["world_name"]).strip()
        if "world_description" not in locked_set and parsed.get("world_description"):
            world_desc = str(parsed["world_description"]).strip()

        if isinstance(parsed.get("locations"), list):
            loc_names = {l["name"].lower() for l in locations}
            for loc in parsed["locations"]:
                if isinstance(loc, dict) and loc.get("name"):
                    lname = str(loc["name"]).strip()
                    if lname.lower() not in loc_names:
                        loc_names.add(lname.lower())
                        locations.append(
                            {
                                "name": lname[:75],
                                "description": str(loc.get("description") or f"Area in {world_name}")[:400],
                                "tags": loc.get("tags") if isinstance(loc.get("tags"), list) else ["location"],
                                "default_time": str(loc.get("default_time") or "Day"),
                                "selected": True,
                            }
                        )

        if not lorebook_bp["entries"] and isinstance(parsed.get("lore_entries"), list):
            lorebook_bp["create"] = True
            lorebook_bp["entries"] = [
                {
                    "keys": coerce_string_list(e.get("keys")),
                    "content": str(e.get("content") or "").strip(),
                    "enabled": True,
                    "constant": False,
                }
                for e in parsed["lore_entries"]
                if isinstance(e, dict) and e.get("content")
            ]

    if existing_locations:
        loc_names = {l["name"].lower() for l in locations}
        for el in existing_locations:
            if isinstance(el, dict) and el.get("name") and str(el["name"]).lower() not in loc_names:
                loc_names.add(str(el["name"]).lower())
                locations.append(el)

    return {
        "world_name": world_name,
        "world_description": world_desc,
        "locations": locations,
        "lorebook": lorebook_bp,
        "engine_used": engine_used,
    }


async def enrich_individual_field(
    session: Session,
    *,
    field_name: str,
    current_value: str,
    char_name: str = "",
    context: str = "",
    instruction: str = "Enrich and expand while maintaining core tone and voice.",
) -> Dict[str, Any]:
    """Enrich or expand a specific text field using LLM, with graceful heuristic fallback."""
    if not current_value.strip():
        return {
            "field_name": field_name,
            "enriched_value": current_value,
            "engine_used": "none",
        }

    llm_system = (
        "You are editing one field of a living-world character record. Rewrite and enrich the field "
        f"'{field_name}' with specifics a future scene can use (places, names, habits, prices, grudges) in place "
        "of vague adjectives. Strictly adhere to the following instruction: "
        f"{instruction}\n"
        "Maintain all existing character names, relationships, personality traits, and lore integrity. "
        "Return ONLY the enriched field text. Do not include markdown code block quotes around the entire response, "
        "and do not include any preface, greeting, or conversational remarks."
    )
    llm_user = (
        f"Field: {field_name}\n"
        f"Character: {char_name or 'N/A'}\n"
        f"Context / Surrounding Lore: {context[:1000] if context else 'None provided'}\n\n"
        f"Current Content to Enrich:\n{current_value}"
    )

    enriched_text, engine_used = await _run_llm_text(
        session,
        kind="field_enrich",
        system_prompt=llm_system,
        user_content=llm_user,
        max_output_tokens=1500,
        temperature=0.4,
    )

    if enriched_text and len(enriched_text.strip()) > 10:
        return {
            "field_name": field_name,
            "enriched_value": enriched_text.strip(),
            "engine_used": engine_used,
        }

    cleaned = re.sub(r"\n{3,}", "\n\n", current_value).strip()
    return {
        "field_name": field_name,
        "enriched_value": cleaned,
        "engine_used": "heuristic",
    }


async def ingest_long_document_chained(
    session: Session,
    *,
    raw_text: str,
    title: Optional[str] = None,
    chunk_size_words: int = 3500,
    overlap_words: int = 200,
) -> Dict[str, Any]:
    """Sliding-window Map-Reduce story ingestion for long texts (up to 50k+ words)."""
    words = raw_text.split()
    total_words = len(words)
    if total_words < 20:
        raise ValidationError("Story text is too short to ingest")

    inferred_title = (title or "").strip() or "Epic Chronicle"

    if total_words <= chunk_size_words:
        bp = await analyze_document_for_world(
            session,
            raw_text=raw_text,
            title=inferred_title,
        )
        bp["total_words"] = total_words
        bp["chunk_count"] = 1
        bp["story_chapters"] = [
            {
                "chapter_index": 1,
                "title": f"{inferred_title} — Prologue",
                "synopsis": str(bp.get("world", {}).get("description") or raw_text[:300]).strip(),
                "word_count": total_words,
            }
        ]
        return bp

    step = max(100, chunk_size_words - overlap_words)
    chunks: List[str] = []
    for i in range(0, total_words, step):
        chunk_slice = words[i : i + chunk_size_words]
        if not chunk_slice:
            break
        chunks.append(" ".join(chunk_slice))
        if i + chunk_size_words >= total_words:
            break

    chunk_count = len(chunks)
    chapters: List[Dict[str, Any]] = []
    character_map: Dict[str, Dict[str, Any]] = {}
    location_map: Dict[str, Dict[str, Any]] = {}
    lore_entries: List[Dict[str, Any]] = []

    first_bp = await analyze_document_for_world(
        session,
        raw_text=chunks[0],
        title=f"{inferred_title} (Part 1)",
    )

    world_name = first_bp.get("world", {}).get("name") or inferred_title
    world_desc = first_bp.get("world", {}).get("description") or f"World of {inferred_title}."

    for c in first_bp.get("characters") or []:
        if c.get("name"):
            character_map[c["name"].lower()] = c
    for loc in first_bp.get("locations") or []:
        if loc.get("name"):
            location_map[loc["name"].lower()] = loc
    for le in first_bp.get("lorebook", {}).get("entries") or []:
        lore_entries.append(le)

    chapters.append(
        {
            "chapter_index": 1,
            "title": "Chapter 1: The Beginning",
            "synopsis": (first_bp.get("characters", [{}])[0].get("first_mes") or chunks[0][:350]).strip(),
            "word_count": len(chunks[0].split()),
        }
    )

    for idx, chunk_text in enumerate(chunks[1:], start=2):
        chunk_words = len(chunk_text.split())
        lines = [l.strip() for l in chunk_text.splitlines() if l.strip()]
        first_few = " ".join(lines[:3])[:250] if lines else f"Chapter {idx} progression"

        names_found = re.findall(
            r"\b([A-Z][a-z]{2,15})\s+(?:said|replied|shouted|whispered|looked|stepped|drew)\b", chunk_text
        )
        for name in set(names_found):
            if name.lower() not in character_map and len(character_map) < 12:
                character_map[name.lower()] = {
                    "name": name,
                    "description": f"Encountered in Chapter {idx} of {world_name}.",
                    "personality": "Determined and impactful in the unfolding tale.",
                    "scenario": f"Active during Chapter {idx}.",
                    "first_mes": f"*{name} approaches amidst the events of Chapter {idx}.*",
                    "visual_tags": ["character", "story figure"],
                    "character_skills": ["Adaptability", "Resolve"],
                    "wardrobe": _build_wardrobe_presets(name, f"{name}'s attire", []),
                    "selected": True,
                }

        locs_found = re.findall(
            r"\b(?:at|in|near|toward)\s+the\s+([A-Z][a-z]{3,20}(?:\s+[A-Z][a-z]{3,20})?)\b", chunk_text
        )
        for loc in set(locs_found):
            if loc.lower() not in location_map and len(location_map) < 10:
                location_map[loc.lower()] = {
                    "name": f"The {loc}",
                    "description": f"Key location visited during Chapter {idx}.",
                    "tags": ["story location"],
                    "default_time": "Day",
                    "selected": True,
                }

        chapters.append(
            {
                "chapter_index": idx,
                "title": f"Chapter {idx}: The Journey Unfolds",
                "synopsis": first_few,
                "word_count": chunk_words,
            }
        )

    scenarios: List[Dict[str, Any]] = []
    for ch in chapters:
        scenarios.append(
            {
                "id": f"scenario_ch_{ch['chapter_index']}",
                "title": ch["title"],
                "description": ch["synopsis"][:400],
                "first_mes": ch["synopsis"],
                "location_name": list(location_map.values())[0]["name"] if location_map else "Starting Realm",
                "story_time": "Day",
                "is_primary": ch["chapter_index"] == 1,
                "selected": True,
            }
        )

    characters = list(character_map.values())[:8]
    locations = list(location_map.values())[:10]

    return {
        "source_type": "chained_long_document",
        "world": {
            "mode": "create",
            "existing_world_id": None,
            "name": world_name,
            "description": world_desc,
        },
        "characters": characters,
        "locations": locations,
        "scenarios": scenarios,
        "persona": first_bp.get("persona")
        or {
            "name": "Chronicle Protagonist",
            "description": f"The central figure traversing {world_name}.",
            "skills": ["Survival", "Perception", "Leadership"],
        },
        "lorebook": {
            "create": True,
            "name": f"{world_name} Archive",
            "description": f"Accumulated lore across {chunk_count} story chapters ({total_words:,} words).",
            "entries": lore_entries,
        },
        "relationships": first_bp.get("relationships") or [],
        "initial_state_snapshot": first_bp.get("initial_state_snapshot") or {},
        "story_chapters": chapters,
        "total_words": total_words,
        "chunk_count": chunk_count,
        "analysis_meta": {
            "engine_used": first_bp.get("analysis_meta", {}).get("engine_used", "chained_map_reduce"),
            "total_words": total_words,
            "chunk_count": chunk_count,
            "characters_count": len(characters),
            "locations_count": len(locations),
            "chapters_count": len(chapters),
        },
    }


CROSSOVER_ARCHETYPES: Dict[str, Dict[str, str]] = {
    "rift_portal": {
        "label": "Dimensional Rift / Portal",
        "summary": "A sudden spatial anomaly tears open, pulling the traveler(s) directly into the destination world with their original gear and powers intact.",
    },
    "reincarnation": {
        "label": "Isekai Reincarnation / Awakening",
        "summary": "The traveler awakens in the destination world with full memories of their origin world, adapting their signature skills to local laws.",
    },
    "world_collision": {
        "label": "Convergence / World Collision",
        "summary": "Districts and landmarks from both worlds fuse together in a cataclysmic convergence, forcing residents and travelers to coexist.",
    },
    "summoned_hero": {
        "label": "Arcane / Technological Summoning",
        "summary": "A ritual or quantum beacon in the destination world deliberately summons the traveler(s) to resolve an impending crisis.",
    },
}


async def generate_world_crossover(
    session: Session,
    *,
    traveler_character_ids: List[str],
    target_world_id: str,
    archetype: str = "rift_portal",
    target_location_id: Optional[str] = None,
    resident_character_ids: Optional[List[str]] = None,
    custom_premise: Optional[str] = None,
) -> Dict[str, Any]:
    """Synthesize a World Crossover / Transmigration Scenario, opening greeting, and Turn-0 state."""
    if not traveler_character_ids:
        raise ValidationError("Select at least one traveler character for the crossover")

    target_world = session.get(World, target_world_id)
    if not target_world:
        raise NotFoundError("World", target_world_id)

    travelers: List[Character] = []
    for cid in traveler_character_ids:
        c = session.get(Character, cid)
        if not c:
            raise NotFoundError("Character", cid)
        travelers.append(c)

    primary_traveler = travelers[0]
    origin_world = session.get(World, primary_traveler.world_id) if primary_traveler.world_id else None
    origin_world_name = origin_world.name if origin_world else f"{primary_traveler.name}'s Origin World"
    origin_world_desc = (
        origin_world.description
        if origin_world and origin_world.description
        else (primary_traveler.scenario or primary_traveler.description or "")[:300]
    )

    target_location: Optional[Location] = None
    if target_location_id:
        target_location = session.get(Location, target_location_id)
    if not target_location:
        target_location = session.exec(select(Location).where(Location.world_id == target_world.id)).first()

    loc_name = target_location.name if target_location else f"{target_world.name} — Arrival Point"
    loc_time = _snap_time_label(
        (target_location.atmosphere if target_location and target_location.atmosphere else None)
        or "Dusk (Rift Anomaly)"
    )

    residents: List[Character] = []
    if resident_character_ids:
        for rcid in resident_character_ids:
            rc = session.get(Character, rcid)
            if rc and rc.id not in {t.id for t in travelers}:
                residents.append(rc)
    else:
        # Only two residents are used for the preview; don't materialize
        # the whole cast to keep two. LIMIT in SQL, travelers filtered by
        # NOT IN so the limit applies to actual residents.
        traveler_ids = [t.id for t in travelers]
        stmt = select(Character).where(Character.world_id == target_world.id)
        if traveler_ids:
            stmt = stmt.where(Character.id.not_in(traveler_ids))
        residents = list(session.exec(stmt.limit(2)).all())

    arch_info = CROSSOVER_ARCHETYPES.get(archetype) or CROSSOVER_ARCHETYPES["rift_portal"]
    traveler_names = ", ".join(t.name for t in travelers)
    resident_names = ", ".join(r.name for r in residents) if residents else "local inhabitants"

    blocks = app_config.get_system_prompt_blocks() or {}
    llm_system = blocks.get("world_crossover") or (
        "You are the World Crossover Architect. Two worlds with different laws now share one timeline; keep both worlds' "
        "rules true, state what the crossing costs, and name who in the destination notices first. Create the scenario "
        "where character(s) from Origin World A arrive in Destination World B. Return ONLY valid JSON:\n"
        "{\n"
        '  "scenario_title": "Evocative title for the crossover",\n'
        '  "scenario_description": "2-3 sentences explaining how their powers/tech interact with the destination world",\n'
        '  "first_mes": "Rich 2-3 paragraph in-character opening scene of the arrival/encounter",\n'
        '  "crossover_context": "Persistent world-rules note explaining Origin World vs Destination World physics/magic. Write as law, not flavor",\n'
        '  "character_mood": "Shocked, alert, or intrigued",\n'
        '  "current_activity": "Orienting after arriving in the new world"\n'
        "}"
    )
    llm_user = (
        f"Archetype: {arch_info['label']} ({arch_info['summary']})\n"
        f"Traveler(s): {traveler_names} (Origin: {origin_world_name} — {origin_world_desc[:300]})\n"
        f"Primary Traveler Description: {(primary_traveler.description or '')[:600]}\n"
        f"Destination World: {target_world.name} — {(target_world.description or '')[:500]}\n"
        f"Arrival Location: {loc_name}\n"
        f"Resident Character(s) Present: {resident_names}\n"
        f"Custom Premise: {custom_premise or 'None'}"
    )
    parsed, engine_used = await _run_llm_json(
        session,
        kind="world_crossover",
        system_prompt=llm_system,
        user_content=llm_user,
        max_output_tokens=900,
    )
    bp = parsed or {}

    scenario_title = str(
        bp.get("scenario_title") or f"Crossover: {primary_traveler.name} in {target_world.name} ({arch_info['label']})"
    ).strip()
    scenario_desc = str(
        bp.get("scenario_description")
        or f"{arch_info['summary']} {traveler_names} (from {origin_world_name}) arrives at {loc_name} in {target_world.name}."
    ).strip()
    crossover_context = str(
        bp.get("crossover_context")
        or (
            f"CROSSOVER CANON: {traveler_names} originated from '{origin_world_name}' and entered '{target_world.name}' "
            f"via {arch_info['label']}. {primary_traveler.name} retains their memories, personality, and signature skillset, "
            f"while navigating the unfamiliar laws, factions, and atmosphere of {target_world.name} ({loc_name})."
        )
    ).strip()
    first_mes = str(
        bp.get("first_mes")
        or (
            f"*The air at {loc_name} distorts with an otherworldly resonance as the boundary between {origin_world_name} "
            f"and {target_world.name} fractures. Stepping through the threshold, {primary_traveler.name} takes in the unfamiliar "
            f"skyline and strange atmosphere of {loc_name} for the first time.*\n\n"
            f'"This definitely isn\'t {origin_world_name}..." *{primary_traveler.name} murmurs, steadying their stance as they '
            f"notice {{{{user}}}} nearby.*"
        )
    ).strip()

    char_skills = _extract_skills_from_text(
        f"{primary_traveler.description or ''}\n{primary_traveler.personality or ''}\n{primary_traveler.scenario or ''}"
    ) or ["Dimensional Resilience", "Tactical Intuition", "Signature Mastery"]

    relationships: List[Dict[str, Any]] = [
        {
            "target_name": "{{user}}",
            "target_type": "user",
            "status": "Anchor / First Contact in New World",
            "affinity": "curious",
            "notes": f"Met upon arrival at {loc_name}",
        }
    ]
    for other_t in travelers[1:]:
        relationships.append(
            {
                "target_name": other_t.name,
                "target_id": other_t.id,
                "target_type": "character",
                "status": "Fellow Dimensional Traveler",
                "affinity": "trusted",
                "notes": f"Crossed over together from {origin_world_name}",
            }
        )
    for res_char in residents:
        relationships.append(
            {
                "target_name": res_char.name,
                "target_id": res_char.id,
                "target_type": "character",
                "status": f"Resident of {target_world.name}",
                "affinity": "wary",
                "notes": f"Encountered at {loc_name}",
            }
        )

    outfit = (
        _infer_outfit_from_text(primary_traveler.description, primary_traveler.first_mes)
        or f"{primary_traveler.name}'s origin-world attire"
    )
    wardrobe = _build_wardrobe_presets(primary_traveler.name, outfit, primary_traveler.visual_tags or [])
    wardrobe.append(
        {
            "name": f"{target_world.name} Disguise",
            "outfit": f"Local attire adapted to blend into {loc_name} in {target_world.name}",
            "visual_tags": f"local attire, {loc_name}, blending in",
        }
    )

    initial_state_snapshot = {
        "character_mood": str(bp.get("character_mood") or "Alert and awestruck by the unfamiliar world"),
        "current_activity": str(
            bp.get("current_activity") or f"Surveying {loc_name} after arriving from {origin_world_name}"
        ),
        "character_outfit": outfit,
        "wardrobe": wardrobe,
        "relationship_status": "Anchor / First Contact in New World",
        "relationships": relationships,
        "character_skills": char_skills,
        "user_skills": ["World Lore Guide", "Adaptability", "Diplomacy"],
        "inventory": [f"Emblem of {origin_world_name}"],
        "scene_tension": 3.0,
        "emotional_tone": "mysterious_tense",
        "character_expression": "surprised",
        "fate_check_enabled": True,
        "fate_difficulty": "moderate",
        "fate_outcome_override": "auto",
        "crossover_context": crossover_context,
        "world_clock": {
            "day": 1,
            "time_of_day": loc_time,
            "location": loc_name,
            "chronology_log": [
                {
                    "day": 1,
                    "time": loc_time,
                    "location": loc_name,
                    "event": f"CROSSOVER EVENT: {traveler_names} arrived from {origin_world_name} into {target_world.name} ({loc_name}) via {arch_info['label']}.",
                }
            ],
        },
    }

    return {
        "archetype": archetype,
        "archetype_label": arch_info["label"],
        "origin_world_name": origin_world_name,
        "target_world": {"id": target_world.id, "name": target_world.name, "description": target_world.description},
        "target_location": {"id": target_location.id if target_location else None, "name": loc_name, "time": loc_time},
        "travelers": [{"id": t.id, "name": t.name} for t in travelers],
        "residents": [{"id": r.id, "name": r.name} for r in residents],
        "scenario": {
            "title": scenario_title,
            "description": scenario_desc,
            "first_mes": first_mes,
            "location_name": loc_name,
            "story_time": loc_time,
        },
        "crossover_context": crossover_context,
        "relationships": relationships,
        "initial_state_snapshot": initial_state_snapshot,
        "engine_used": engine_used,
    }


def commit_world_blueprint(
    session: Session,
    payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Persist an onboarding or crossover World Blueprint into the World Vault.

    Creates or merges:
    - `World`
    - `Lorebook` + `LorebookEntry` rows
    - `Location` rows
    - `Character` rows (including saving decoded avatar PNGs and creating `Collection`s)
    - `Persona` row (optional)
    - `Scenario` rows
    - `WorldEdge` relationship rows
    - Optional Turn-0 `Chat` and/or `Story`
    """
    now = datetime.now(timezone.utc)
    world_cfg = payload.get("world") or {}
    mode = str(world_cfg.get("mode") or "create").lower()
    existing_world_id = world_cfg.get("existing_world_id")

    world: Optional[World] = None
    if mode == "merge" and existing_world_id:
        world = session.get(World, existing_world_id)
        if not world:
            raise NotFoundError("World", existing_world_id)
    if world is None:
        w_name = str(world_cfg.get("name") or "New Fantasy World").strip()
        w_desc = str(world_cfg.get("description") or "").strip() or None
        world = World(name=w_name, description=w_desc, created_at=now, updated_at=now)
        session.add(world)
        session.commit()
        session.refresh(world)

    # 1. Lorebook
    created_lorebook_id: Optional[str] = None
    lore_cfg = payload.get("lorebook") or {}
    if lore_cfg.get("create") and lore_cfg.get("name"):
        lorebook = Lorebook(
            name=str(lore_cfg["name"]).strip(),
            description=str(lore_cfg.get("description") or "").strip() or None,
            world_id=world.id,
            created_at=now,
            updated_at=now,
        )
        session.add(lorebook)
        session.commit()
        session.refresh(lorebook)
        created_lorebook_id = lorebook.id

        for idx, entry in enumerate(lore_cfg.get("entries") or []):
            if not isinstance(entry, dict) or not entry.get("content"):
                continue
            keys = entry.get("keys") if isinstance(entry.get("keys"), list) else []
            session.add(
                LorebookEntry(
                    lorebook_id=lorebook.id,
                    keys=[str(k).strip() for k in keys if str(k).strip()],
                    content=str(entry["content"]).strip(),
                    enabled=bool(entry.get("enabled", True)),
                    constant=bool(entry.get("constant", False)),
                    insertion_order=idx * 10,
                    category=str(entry.get("category") or "").strip() or None,
                    tags=coerce_string_list(entry.get("tags")),
                    secondary_keys=coerce_string_list(entry.get("secondary_keys")),
                    created_at=now,
                    updated_at=now,
                )
            )
        session.commit()

    # 2. Locations
    locations_by_name: Dict[str, Location] = {}
    existing_locs = session.exec(select(Location).where(Location.world_id == world.id)).all()
    for el in existing_locs:
        locations_by_name[el.name.lower()] = el

    created_location_ids: List[str] = []
    _primary_char_name = str((payload.get("characters") or [{}])[0].get("name") or "")
    for loc_bp in payload.get("locations") or []:
        if not isinstance(loc_bp, dict) or not loc_bp.get("selected", True):
            continue
        lname = _detemplate_location_text(str(loc_bp.get("name") or ""), _primary_char_name)
        if not lname:
            continue
        existing = locations_by_name.get(lname.lower())
        if existing:
            created_location_ids.append(existing.id)
            continue
        loc_desc = _detemplate_location_text(str(loc_bp.get("description") or ""), _primary_char_name)
        loc = Location(
            name=lname[:100],
            description=loc_desc or None,
            atmosphere=str(loc_bp.get("atmosphere") or "").strip()[:300] or None,
            tags=coerce_string_list(loc_bp.get("tags")),
            world_id=world.id,
            created_at=now,
            updated_at=now,
        )
        session.add(loc)
        session.commit()
        session.refresh(loc)
        locations_by_name[lname.lower()] = loc
        created_location_ids.append(loc.id)

    # 3. Characters
    created_character_ids: List[str] = []
    characters_by_name: Dict[str, Character] = {}
    for char_bp in payload.get("characters") or []:
        if not isinstance(char_bp, dict) or not char_bp.get("selected", True):
            continue
        existing_cid = char_bp.get("existing_character_id")
        character: Optional[Character] = session.get(Character, existing_cid) if existing_cid else None
        cname = str(char_bp.get("name") or "Character").strip()

        if character:
            character.name = cname
            character.description = char_bp.get("description") or character.description
            character.personality = char_bp.get("personality") or character.personality
            character.scenario = char_bp.get("scenario") or character.scenario
            character.first_mes = char_bp.get("first_mes") or character.first_mes
            if char_bp.get("alternate_greetings") is not None:
                character.alternate_greetings = list(char_bp.get("alternate_greetings") or [])
            if char_bp.get("visual_tags"):
                character.visual_tags = [str(t).strip() for t in char_bp["visual_tags"] if str(t).strip()]
            if char_bp.get("tags"):
                character.tags = normalize_tags(char_bp.get("tags"))
            character.default_location = char_bp.get("default_location") or character.default_location
            character.default_time = char_bp.get("default_time") or character.default_time
            character.suggested_persona = char_bp.get("suggested_persona") or character.suggested_persona
            # `world_id` is written through `link_to_world`, like every other
            # member. Assigning the column here made this the second writer,
            # which is the thing `world_ownership` exists to prevent: a member
            # linked here and unlinked elsewhere leaves the world counting a
            # member that does not belong to it.
            link_to_world(session, character, world.id)
            if created_lorebook_ids := ([created_lorebook_id] if created_lorebook_id else []):
                merged_lids = list(character.lorebook_ids or [])
                for lid in created_lorebook_ids:
                    if lid not in merged_lids:
                        merged_lids.append(lid)
                character.lorebook_ids = merged_lids
            character.updated_at = now
            session.add(character)
            session.commit()
            session.refresh(character)
        else:
            character = Character(
                name=cname,
                description=char_bp.get("description") or None,
                personality=char_bp.get("personality") or None,
                scenario=char_bp.get("scenario") or None,
                first_mes=char_bp.get("first_mes") or None,
                alternate_greetings=coerce_string_list(char_bp.get("alternate_greetings")) or None,
                mes_example=char_bp.get("mes_example") or None,
                system_prompt=char_bp.get("system_prompt") or None,
                append_system_prompt=char_bp.get("append_system_prompt") or None,
                creator_notes=char_bp.get("creator_notes") or None,
                suggested_persona=char_bp.get("suggested_persona") or None,
                visual_tags=coerce_string_list(char_bp.get("visual_tags")),
                tags=normalize_tags(char_bp.get("tags")),
                default_location=char_bp.get("default_location") or None,
                default_time=char_bp.get("default_time") or None,
                lorebook_ids=[created_lorebook_id] if created_lorebook_id else [],
                embedded_lorebook_id=created_lorebook_id,
                card_spec=char_bp.get("card_spec") or None,
                card_spec_version=char_bp.get("card_spec_version") or None,
                card_metadata=char_bp.get("card_metadata") or None,
                world_id=world.id,
                created_at=now,
                updated_at=now,
            )
            session.add(character)
            session.commit()
            session.refresh(character)

            if char_bp.get("avatar_base64"):
                try:
                    raw_avatar = base64.b64decode(char_bp["avatar_base64"])
                    os.makedirs(f"{app_config.settings.character_avatar_dir}/{character.id}", exist_ok=True)
                    avatar_path = f"{app_config.settings.character_avatar_dir}/{character.id}/avatar.png"
                    with open(avatar_path, "wb") as f:
                        f.write(raw_avatar)
                    character.avatar_path = avatar_path
                    session.add(character)
                    session.commit()
                    session.refresh(character)
                except Exception as exc:
                    # The avatar is decorative; the character is not. Roll back
                    # so the session is usable again: a failed commit leaves it
                    # in "pending rollback" and every later statement in this
                    # function raises PendingRollbackError, which surfaced as a
                    # 500 with the world half-built and only the avatar named.
                    try:
                        session.rollback()
                    except Exception:
                        pass
                    logger.warning("onboarding_avatar_save_failed", error=str(exc))

            collection = Collection(
                name=f"{character.name}'s Gallery",
                color="#8B5CF6",
                description=f"Scene images generated for {character.name}",
                character_id=character.id,
            )
            session.add(collection)
            session.commit()
            session.refresh(character)

        created_character_ids.append(character.id)
        characters_by_name[character.name.lower()] = character

    primary_character = session.get(Character, created_character_ids[0]) if created_character_ids else None

    # 4. Persona
    created_persona_id: Optional[str] = None
    persona_cfg = payload.get("persona") or {}
    if persona_cfg.get("create") and persona_cfg.get("name"):
        _pname = str(persona_cfg["name"]).strip()
        _existing_persona = session.exec(
            select(Persona).where(Persona.world_id == world.id, Persona.name == _pname)
        ).first()
        if _existing_persona is not None:
            created_persona_id = _existing_persona.id
        else:
            persona = Persona(
                name=_pname,
                description=str(persona_cfg.get("description") or "").strip() or None,
                world_id=world.id,
                created_at=now,
                updated_at=now,
            )
            session.add(persona)
            session.commit()
            session.refresh(persona)
            created_persona_id = persona.id

    # 5. Scenarios — one commit batch = one display group. Each greeting is
    # still its own row (prompt_template is NOT NULL per row and chats FK to
    # the specific row); group_id/variant_index only let pickers and the
    # graph collapse them into one scenario with variants.
    created_scenario_ids: List[str] = []
    primary_scenario: Optional[Scenario] = None
    _scenario_group_id = str(uuid.uuid4())
    _scenario_variant_index = 0
    for scen_bp in payload.get("scenarios") or []:
        if not isinstance(scen_bp, dict) or not scen_bp.get("selected", True):
            continue
        stitle = str(scen_bp.get("title") or scen_bp.get("name") or "").strip()
        if not stitle:
            continue
        desc_text = str(scen_bp.get("description") or "").strip()
        first_mes_text = str(scen_bp.get("first_mes") or desc_text).strip()
        scen = Scenario(
            name=stitle[:120],
            description=desc_text or None,
            prompt_template=first_mes_text or desc_text or stitle,
            world_id=world.id,
            group_id=_scenario_group_id,
            variant_index=_scenario_variant_index,
            character_id=primary_character.id if primary_character else None,
            is_primary=bool(scen_bp.get("is_primary")) or _scenario_variant_index == 0,
            created_at=now,
            updated_at=now,
        )
        _scenario_variant_index += 1
        session.add(scen)
        session.commit()
        session.refresh(scen)
        created_scenario_ids.append(scen.id)
        if primary_scenario is None or scen_bp.get("is_primary"):
            primary_scenario = scen
    # Exactly one primary per group: the blueprint's flagged row wins; the
    # variant-0 default above only stands when nothing was flagged.
    if primary_scenario is not None:
        for _sid in created_scenario_ids:
            _row = session.get(Scenario, _sid)
            if _row is not None and _row.id != primary_scenario.id and _row.is_primary:
                _row.is_primary = False
                session.add(_row)
        session.commit()

    # 6. WorldEdge graph links
    if primary_character:
        for loc_id in created_location_ids[:6]:
            _safe_create_world_edge(
                session,
                source_type="character",
                source_id=primary_character.id,
                target_type="location",
                target_id=loc_id,
                relation_type="frequents",
                label="inhabits",
            )
        for rel in payload.get("relationships") or []:
            if not isinstance(rel, dict) or rel.get("target_type") != "character":
                continue
            target_id = rel.get("target_id")
            if not target_id and rel.get("target_name"):
                tchar = characters_by_name.get(str(rel["target_name"]).strip().lower())
                if tchar:
                    target_id = tchar.id
            if target_id and target_id != primary_character.id:
                _safe_create_world_edge(
                    session,
                    source_type="character",
                    source_id=primary_character.id,
                    target_type="character",
                    target_id=target_id,
                    relation_type="relationship",
                    label=str(rel.get("status") or "connected")[:80],
                )

    # 7. Optional Turn-0 Chat creation
    created_chat_id: Optional[str] = None
    if payload.get("launch_chat", True) and primary_character:
        raw_snapshot = dict(payload.get("initial_state_snapshot") or {})
        start_loc = (
            (
                raw_snapshot.get("world_clock", {}).get("location")
                if isinstance(raw_snapshot.get("world_clock"), dict)
                else None
            )
            or primary_character.default_location
            or (locations_by_name[next(iter(locations_by_name))].name if locations_by_name else None)
        )
        start_time = (
            (
                raw_snapshot.get("world_clock", {}).get("time_of_day")
                if isinstance(raw_snapshot.get("world_clock"), dict)
                else None
            )
            or primary_character.default_time
            or "Evening"
        )
        matched_loc = locations_by_name.get(str(start_loc or "").lower())
        # The opening place must be a real Location row, not a label: mint
        # it when no curated row matches, and normalize the character's
        # default_location to the exact row name so timeline, graph and
        # whereabouts all point at one place.
        if start_loc:
            _start_clean = _detemplate_location_text(str(start_loc), primary_character.name or "")
            matched_loc = locations_by_name.get(_start_clean.lower())
            if matched_loc is None and _start_clean:
                keep_start, _ = _location_quality(_start_clean, "", primary_character.name or "")
                if keep_start:
                    matched_loc = Location(
                        name=_start_clean[:100],
                        description=f"The opening setting where scenes with {primary_character.name} begin.",
                        tags=["primary setting"],
                        world_id=world.id,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(matched_loc)
                    session.commit()
                    session.refresh(matched_loc)
                    locations_by_name[_start_clean.lower()] = matched_loc
                    created_location_ids.append(matched_loc.id)
            if matched_loc is not None:
                start_loc = matched_loc.name
                primary_character.default_location = matched_loc.name
                session.add(primary_character)
                session.commit()

        selected_scen_bp = next(
            (s for s in (payload.get("scenarios") or []) if isinstance(s, dict) and s.get("selected", True)),
            None,
        )
        override_greeting = (
            str(selected_scen_bp.get("first_mes")).strip()
            if isinstance(selected_scen_bp, dict) and selected_scen_bp.get("first_mes")
            else primary_character.first_mes
        )

        seeded_snapshot = seed_initial_state_snapshot(
            session=session,
            character=primary_character,
            scenario=primary_scenario,
            persona_name=persona_cfg.get("name") if persona_cfg.get("create") else None,
            story_location=start_loc,
            story_time=start_time,
            override_greeting=override_greeting,
            existing_snapshot=raw_snapshot,
        )

        chat = Chat(
            name=f"{primary_character.name} — {world.name}",
            world_id=world.id,
            character_id=primary_character.id,
            additional_character_ids=created_character_ids[1:],
            scenario_id=primary_scenario.id if primary_scenario else None,
            persona_id=created_persona_id,
            persona_name=str(persona_cfg.get("name") or "").strip() or None if persona_cfg.get("create") else None,
            persona_description=str(persona_cfg.get("description") or "").strip() or None
            if persona_cfg.get("create")
            else None,
            story_location=start_loc,
            story_time=start_time,
            location_id=matched_loc.id if matched_loc else (created_location_ids[0] if created_location_ids else None),
            active_lorebook_ids=[created_lorebook_id]
            if created_lorebook_id
            else list(primary_character.lorebook_ids or []),
            director_enabled=True,
            state_snapshot=seeded_snapshot,
            created_at=now,
            updated_at=now,
        )
        link_to_world(session, chat, world.id)
        session.add(chat)
        session.commit()
        session.refresh(chat)
        created_chat_id = chat.id
        from services import timeline_service as _ts

        _seeded_clock = (
            seeded_snapshot.get("world_clock") if isinstance(seeded_snapshot.get("world_clock"), dict) else {}
        )
        _ts.create_timeline(
            session,
            world_id=world.id,
            kind="chat",
            chat_id=chat.id,
            name=chat.name,
            start_day=_seeded_clock.get("day") if isinstance(_seeded_clock.get("day"), int) else None,
            start_phase=start_time or _seeded_clock.get("time_of_day"),
            start_location_id=chat.location_id,
            start_location_label=start_loc or _seeded_clock.get("location"),
        )
        session.commit()
        session.refresh(chat)

        if override_greeting:
            first_mes_rendered = substitute_tavern_vars(
                override_greeting,
                char=primary_character.name or "",
                user=chat.persona_name or "User",
                persona_description=chat.persona_description or "",
                original=primary_character.description or "",
            )
            session.add(
                Message(
                    chat_id=chat.id,
                    role=MessageRole.CHAR,
                    kind=MessageKind.CHAR,
                    character_id=primary_character.id,
                    content=first_mes_rendered,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.commit()

    # 8. Optional Story Sandbox creation
    created_story_id: Optional[str] = None
    if payload.get("launch_story") and world:
        seed_prose = str(
            payload.get("story_seed_content")
            or (primary_character.first_mes if primary_character else "")
            or world.description
            or ""
        ).strip()
        story = Story(
            title=world.name,
            description=world.description or f"Story set in {world.name}.",
            world_id=world.id,
            character_ids=list(created_character_ids),
            lorebook_ids=[created_lorebook_id] if created_lorebook_id else [],
            location_ids=list(created_location_ids),
            scenario_id=primary_scenario.id if primary_scenario else None,
            created_at=now,
            updated_at=now,
        )
        link_to_world(session, story, world.id)
        session.add(story)
        session.commit()
        session.refresh(story)
        created_story_id = story.id

        chapter = StoryChapter(
            story_id=story.id,
            chapter_number=1,
            title="Chapter 1: Awakening",
            content=seed_prose,
        )
        session.add(chapter)
        session.commit()

        from services import timeline_service as _ts2

        _ts2.create_timeline(
            session,
            world_id=world.id,
            kind="story",
            story_id=story.id,
            name=story.title,
            start_location_id=created_location_ids[0] if created_location_ids else None,
        )
        session.commit()
        session.refresh(story)

    return {
        "world_id": world.id,
        "world_name": world.name,
        "character_ids": created_character_ids,
        "location_ids": created_location_ids,
        "scenario_ids": created_scenario_ids,
        "lorebook_id": created_lorebook_id,
        "persona_id": created_persona_id,
        "chat_id": created_chat_id,
        "story_id": created_story_id,
    }


def _safe_create_world_edge(
    session: Session,
    *,
    source_type: str,
    source_id: str,
    target_type: str,
    target_id: str,
    relation_type: str,
    label: str,
) -> None:
    existing = session.exec(
        select(WorldEdge).where(
            WorldEdge.source_entity_type == source_type,
            WorldEdge.source_entity_id == source_id,
            WorldEdge.target_entity_type == target_type,
            WorldEdge.target_entity_id == target_id,
            WorldEdge.relation_type == relation_type,
        )
    ).first()
    if existing:
        existing.label = label[:100]
        session.add(existing)
    else:
        session.add(
            WorldEdge(
                source_entity_type=source_type,
                source_entity_id=source_id,
                target_entity_type=target_type,
                target_entity_id=target_id,
                relation_type=relation_type,
                label=label[:100],
            )
        )
    session.commit()


def ensure_canon_book(session: Session, world) -> Lorebook:
    """Find or create the world's Canon Chronicle lorebook (one per world).

    Shared by the manual Commit-to-Canon snapshot and the automatic
    per-turn consequence journal, so both land in the same book.
    """
    now = datetime.now(timezone.utc)
    canon_book_name = f"{world.name} — Canon Chronicle"
    canon_book = session.exec(
        select(Lorebook).where(
            Lorebook.world_id == world.id,
            Lorebook.name == canon_book_name,
        )
    ).first()
    if not canon_book:
        canon_book = Lorebook(
            name=canon_book_name,
            description=f"Persistent canonical history, relationships, and world events committed from chats in {world.name}.",
            world_id=world.id,
            created_at=now,
            updated_at=now,
        )
        session.add(canon_book)
        session.commit()
        session.refresh(canon_book)
    return canon_book


def commit_chat_to_world_canon(
    session: Session,
    *,
    chat_id: str,
) -> Dict[str, Any]:
    """Promote a Chat's Statekeeper chronology, locations, and relationships to World Vault Canon."""
    chat = session.get(Chat, chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    now = datetime.now(timezone.utc)
    character = session.get(Character, chat.character_id) if chat.character_id else None
    char_name = character.name if character else "Character"

    # Ensure a parent World exists
    world: Optional[World] = session.get(World, chat.world_id) if chat.world_id else None
    if not world and character and character.world_id:
        world = session.get(World, character.world_id)
    if not world:
        world = World(
            name=f"World of {char_name}",
            description=f"Canonical world state evolved from roleplay sessions with {char_name}.",
            created_at=now,
            updated_at=now,
        )
        session.add(world)
        session.commit()
        session.refresh(world)

    if chat.world_id != world.id:
        link_to_world(session, chat, world.id)
    if character and character.world_id != world.id:
        link_to_world(session, character, world.id)

    snapshot = snapshot_copy(chat.state_snapshot)
    wc = snapshot.get("world_clock") if isinstance(snapshot.get("world_clock"), dict) else {}
    chronology = wc.get("chronology_log") if isinstance(wc.get("chronology_log"), list) else []

    # Materialize current location if needed
    loc_created_or_linked: Optional[str] = None
    if chat.story_location:
        existing_loc = session.exec(
            select(Location).where(
                Location.world_id == world.id,
                func.lower(Location.name) == chat.story_location.strip().lower(),
            )
        ).first()
        if not existing_loc:
            existing_loc = Location(
                name=chat.story_location.strip()[:100],
                description=snapshot.get("scene_summary") or f"Canon location visited with {char_name}.",
                atmosphere=chat.story_time or wc.get("time_of_day") or "Evening",
                tags=["canon location"],
                world_id=world.id,
                created_at=now,
                updated_at=now,
            )
            session.add(existing_loc)
            session.commit()
            session.refresh(existing_loc)
        chat.location_id = existing_loc.id
        loc_created_or_linked = existing_loc.id

    canon_book = ensure_canon_book(session, world)

    active_lids = list(chat.active_lorebook_ids or [])
    if canon_book.id not in active_lids:
        active_lids.append(canon_book.id)
        chat.active_lorebook_ids = active_lids

    # Build a rich canon lorebook entry summarizing the current state & chronology
    lines = [f"[Canon Snapshot from '{chat.name}' with {char_name}]"]
    if chat.story_location or chat.story_time:
        lines.append(f"Current Location & Time: {chat.story_location or 'Unknown'} ({chat.story_time or 'Unknown'})")
    if snapshot.get("character_outfit"):
        lines.append(f"{char_name}'s Attire: {snapshot['character_outfit']}")
    if snapshot.get("relationship_status"):
        lines.append(f"Bond with User: {snapshot['relationship_status']}")
    if isinstance(snapshot.get("relationships"), list) and snapshot["relationships"]:
        rel_summary = "; ".join(
            f"{r.get('target_name')}: {r.get('status')} ({r.get('affinity', 'neutral')})"
            for r in snapshot["relationships"]
            if isinstance(r, dict) and r.get("target_name")
        )
        if rel_summary:
            lines.append(f"Relationship Network: {rel_summary}")
    if isinstance(snapshot.get("inventory"), list) and snapshot["inventory"]:
        lines.append(f"Key Items: {', '.join(str(i) for i in snapshot['inventory'][:10])}")
    if chronology:
        lines.append("Recent Canon Timeline:")
        for ev in chronology[-6:]:
            if isinstance(ev, dict) and ev.get("event"):
                lines.append(f"- Day {ev.get('day', 1)} ({ev.get('time', '')}): {ev['event']}")

    entry_content = "\n".join(lines)
    entry = LorebookEntry(
        lorebook_id=canon_book.id,
        keys=[char_name.lower(), "canon", "history", (chat.story_location or "world").lower()[:30]],
        content=entry_content,
        enabled=True,
        constant=True,
        created_at=now,
        updated_at=now,
    )
    session.add(entry)

    # Sync character-to-character relationships to WorldEdge
    edges_synced = 0
    if character and isinstance(snapshot.get("relationships"), list):
        for rel in snapshot["relationships"]:
            if not isinstance(rel, dict) or rel.get("target_type") != "character":
                continue
            tname = str(rel.get("target_name") or "").strip()
            if not tname:
                continue
            target_char = session.exec(select(Character).where(func.lower(Character.name) == tname.lower())).first()
            if target_char and target_char.id != character.id:
                _safe_create_world_edge(
                    session,
                    source_type="character",
                    source_id=character.id,
                    target_type="character",
                    target_id=target_char.id,
                    relation_type="relationship",
                    label=str(rel.get("status") or "connected")[:80],
                )
                edges_synced += 1

    # Update character defaults to reflect current canon state
    if character:
        if chat.story_location:
            character.default_location = chat.story_location
        if chat.story_time:
            character.default_time = chat.story_time
        session.add(character)

    session.add(chat)
    session.commit()

    return {
        "world_id": world.id,
        "world_name": world.name,
        "lorebook_id": canon_book.id,
        "lore_entry_id": entry.id,
        "location_id": loc_created_or_linked,
        "edges_synced": edges_synced,
        "chronology_events_committed": len(chronology),
    }


def _compile_prepare(session: Session, chat_id: str):
    """Sync pre-phase of compile_chat_to_story (runs via run_db)."""
    chat = session.get(Chat, chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    messages = session.exec(select(Message).where(Message.chat_id == chat_id).order_by(Message.created_at)).all()
    character = session.get(Character, chat.character_id) if chat.character_id else None
    char_name = character.name if character else "Character"
    user_name = chat.persona_name or "User"

    transcript_lines: List[str] = []
    beats: List[Dict[str, Any]] = []
    for idx, msg in enumerate(messages):
        if msg.image_path:
            beats.append(
                {
                    "id": f"beat-img-{idx}",
                    "type": "image",
                    "image_path": msg.image_path,
                    "content": msg.content or f"Scene illustration with {char_name}",
                }
            )
        content = (msg.content or "").strip()
        if not content:
            continue
        role_val = msg.role.value if hasattr(msg.role, "value") else str(msg.role)
        speaker = user_name if role_val == "user" else (char_name if role_val == "char" else "Narrator")
        transcript_lines.append(f"{speaker}: {content}")
        beats.append(
            {
                "id": f"beat-{idx}",
                "type": "narration" if role_val == "system" else "prose",
                "speaker": speaker,
                "content": content,
            }
        )

    raw_transcript = "\n\n".join(transcript_lines)
    # Try novelizing via RP LLM if online; otherwise format as clean literary prose
    if raw_transcript:
        blocks = app_config.get_system_prompt_blocks() or {}
        compile_prompt = blocks.get("story_compile") or (
            "You are novelizing a lived stretch of roleplay into a story chapter. Preserve the beats that occurred, "
            "in order, with consequences intact; render the chat house format as prose (actions woven into sentences, "
            "dialogue kept); add no scenes the transcript does not contain. Return ONLY valid JSON: "
            '`{"chapter_title": "...", "prose": "..."}`'
        )
    return {
        "chat": chat,
        "messages": messages,
        "char_name": char_name,
        "user_name": user_name,
        "beats": beats,
        "raw_transcript": raw_transcript,
        "compile_prompt": compile_prompt,
        "story_location": chat.story_location,
    }


def _compile_persist(session: Session, prims: dict, llm_parsed, title: Optional[str]):
    """Sync post-phase of compile_chat_to_story (runs via run_db)."""
    chat = prims["chat"]
    messages = prims["messages"]
    char_name = prims["char_name"]
    user_name = prims["user_name"]
    beats = prims["beats"]
    if prims["raw_transcript"]:
        if llm_parsed and llm_parsed.get("prose"):
            novelized_prose = str(llm_parsed["prose"]).strip()
            chapter_title = str(
                llm_parsed.get("chapter_title") or f"Chapter 1: {prims['story_location'] or 'The Encounter'}"
            ).strip()
        else:
            chapter_title = f"Chapter 1: {prims['story_location'] or 'The Encounter'}"
            prose_parts: List[str] = []
            for msg in messages:
                content = (msg.content or "").strip()
                if not content:
                    continue
                role_val = msg.role.value if hasattr(msg.role, "value") else str(msg.role)
                if role_val == "user":
                    prose_parts.append(f"**{user_name}:** {content}")
                elif role_val == "char":
                    prose_parts.append(f"**{char_name}:** {content}")
                else:
                    prose_parts.append(f"*{content}*")
            novelized_prose = "\n\n".join(prose_parts)
    else:
        chapter_title = "Chapter 1: Opening"
        novelized_prose = f"*A story beginning at {prims['story_location'] or 'the crossroads'} with {char_name}.*"
    now = datetime.now(timezone.utc)
    story_title = (title or "").strip() or chat.name or f"Chronicle of {char_name}"
    char_ids = [chat.character_id] if chat.character_id else []
    for cid in chat.additional_character_ids or []:
        if cid and cid not in char_ids:
            char_ids.append(cid)

    story = Story(
        title=story_title,
        description=f"Compiled into a Story Sandbox chapter from chat '{chat.name}' with {char_name}.",
        world_id=chat.world_id,
        character_ids=char_ids,
        lorebook_ids=list(chat.active_lorebook_ids or []),
        location_ids=[chat.location_id] if chat.location_id else [],
        scenario_id=chat.scenario_id,
        llm_model=chat.llm_model,
        persona_name=chat.persona_name,
        persona_description=chat.persona_description,
        created_at=now,
        updated_at=now,
    )
    link_to_world(session, story, chat.world_id)
    session.add(story)
    session.commit()
    session.refresh(story)

    chapter = StoryChapter(
        story_id=story.id,
        chapter_number=1,
        title=chapter_title,
        content=novelized_prose,
        beats=beats,
    )
    session.add(chapter)
    session.commit()
    session.refresh(chapter)

    from services import timeline_service as _ts3

    _chat_tl = _ts3.timeline_for_chat(session, chat)
    _head = _ts3.head_commit(session, _chat_tl) if _chat_tl else None
    if _chat_tl is not None and _head is not None:
        _ts3.fork_timeline(
            session,
            _chat_tl,
            at_commit=_head,
            new_name=story.title,
            story_id=story.id,
            start_location_id=chat.location_id,
        )
    else:
        _ts3.create_timeline(
            session,
            world_id=chat.world_id,
            kind="story",
            story_id=story.id,
            name=story.title,
            start_location_id=chat.location_id,
        )
    try:
        import copy as _copy

        _story_tl = _ts3.timeline_for_story(session, story)
        _genesis = _ts3.head_commit(session, _story_tl) if _story_tl else None
        _chat_snap, _chat_src = _ts3.snapshot_at(session, _head) if _head else (None, None)
        _lived: dict | None = None
        if isinstance(_chat_snap, dict) and isinstance(_chat_snap.get("state_snapshot"), dict):
            _lived = _copy.deepcopy(_chat_snap["state_snapshot"])
        elif isinstance(getattr(chat, "state_snapshot", None), dict):
            _lived = _copy.deepcopy(chat.state_snapshot)
        if _genesis is not None and _lived is not None:
            _genesis.snapshot_after = {
                "memory": story.memory,
                "chapter_id": chapter.id,
                "beat_id": None,
                "state_snapshot": _lived,
            }
            session.add(_genesis)
    except Exception as _stamp_exc:
        logger.warning("story_genesis_snapshot_stamp_failed", story_id=story.id, error=str(_stamp_exc))
    session.commit()
    session.refresh(story)

    return {
        "story_id": story.id,
        "title": story.title,
        "chapter_id": chapter.id,
        "chapter_title": chapter.title,
        "beats_count": len(beats),
    }


async def compile_chat_to_story(
    session: Session,
    *,
    chat_id: str,
    title: Optional[str] = None,
) -> Dict[str, Any]:
    """Compile a roleplay chat + Statekeeper timeline + generated images into a Story Sandbox chapter."""
    from infrastructure.db_executor import run_db

    prims = await run_db(_compile_prepare, session, chat_id)
    llm_parsed = None
    if prims["raw_transcript"]:
        llm_parsed, _ = await _run_llm_json(
            session,
            kind="story_compile",
            system_prompt=prims["compile_prompt"],
            user_content=f"Character: {prims['char_name']}\nCounterpart: {prims['user_name']}\nLocation: {prims['story_location'] or 'Unknown'}\n\nTranscript:\n{prims['raw_transcript'][:5000]}",
            max_output_tokens=1500,
            temperature=0.4,
        )
    return await run_db(_compile_persist, session, prims, llm_parsed, title)


def _world_tick_prepare(session: Session, world_id: str, time_advance_label: str):
    """Sync pre-phase of run_world_tick (runs via run_db)."""
    from services import timeline_service as _ts_prepare

    world = session.get(World, world_id)
    if not world:
        raise NotFoundError("World", world_id)

    characters = session.exec(select(Character).where(Character.world_id == world_id)).all()
    locations = session.exec(select(Location).where(Location.world_id == world_id)).all()

    char_names = [c.name for c in characters[:8]] or ["Local Factions"]
    loc_names = [loc.name for loc in locations[:8]] or [f"{world.name} Hub"]

    blocks = app_config.get_system_prompt_blocks() or {}
    tick_prompt = blocks.get("world_tick") or (
        "You are simulating the off-screen life of a living world for one step of its calendar. Generate 2-4 concrete "
        "off-screen events caused by what the world already contains (named characters, named places, standing tensions), "
        "each with the rumor it leaves behind, at honest phase scale (no unearned catastrophes or rescues). "
        "Return ONLY valid JSON:\n"
        '`{"events": [{"actor": "...", "location": "...", "event": "...", "rumor": "..."}], "new_time_of_day": "...", "new_tick": <int or null>}` '
        "new_tick is the exact minute-of-day the clock lands on within the world's day length (given in the user content); "
    )
    return {
        "world": world,
        "characters": characters,
        "char_names": char_names,
        "loc_names": loc_names,
        "tick_prompt": tick_prompt,
        "phases": __import__("services.timeline_service", fromlist=["calendar_phases"]).calendar_phases(world),
        "user_content": (
            f"World: {world.name} — {(world.description or '')[:400]}\n"
            f"Time Advance: {time_advance_label}\n"
            f"Day Length: {_ts_prepare.resolve_calendar(world)['ticks_per_day']} ticks (minutes per day in this world)\n"
            f"Characters in World: {', '.join(char_names)}\n"
            f"Locations in World: {', '.join(loc_names)}"
        ),
    }


def _world_tick_persist(
    session: Session, prims: dict, llm_parsed, engine_used, time_advance_label, active_chat_id, timeline_id=None
):
    """Sync post-phase of run_world_tick (runs via run_db).

    The tick advances the target chat's clock through its world's calendar,
    records off-screen NPC whereabouts in the snapshot (never on shared
    Character rows, which would leak across sibling timelines), and appends
    a sealed `world_tick` commit so the advancement is forkable/rewindable.
    `timeline_id` wins over `active_chat_id`: the chat is resolved from the
    timeline's owner.
    """
    from services import timeline_service as _ts

    world = prims["world"]
    char_names = prims["char_names"]
    loc_names = prims["loc_names"]
    new_tick_hint = llm_parsed.get("new_tick") if isinstance(llm_parsed, dict) else None

    # Resolve the target chat FIRST: fallback events (and only they) anchor
    # their first location at the chat's own location instead of the
    # synthetic "<world> Hub" prepare-time fallback.
    resolved_timeline_id = timeline_id
    chat: Optional[Chat] = None
    if resolved_timeline_id:
        _tl_row = session.get(Timeline, resolved_timeline_id)
        if _tl_row is not None and _tl_row.chat_id:
            chat = session.get(Chat, _tl_row.chat_id)
    elif active_chat_id:
        chat = session.get(Chat, active_chat_id)

    events: List[Dict[str, Any]] = []
    if llm_parsed and isinstance(llm_parsed.get("events"), list):
        for ev in llm_parsed["events"][:4]:
            if isinstance(ev, dict) and ev.get("event"):
                events.append(
                    {
                        "actor": str(ev.get("actor") or char_names[0]),
                        "location": str(ev.get("location") or loc_names[0]),
                        "event": str(ev["event"]),
                        "rumor": str(ev.get("rumor") or ev["event"]),
                    }
                )

    if not events:
        for idx, cname in enumerate(char_names[:3]):
            loc = (
                chat.story_location
                if (chat is not None and chat.story_location and idx == 0)
                else loc_names[idx % len(loc_names)]
            )
            events.append(
                {
                    "actor": cname,
                    "location": loc,
                    "event": f"{cname} pursued off-screen preparations at {loc} during {time_advance_label}.",
                    "rumor": f"Word spreads around {loc} of {cname}'s recent movements.",
                }
            )

    updated_snapshot: Optional[Dict[str, Any]] = None
    tick_clock: Optional[Dict[str, Any]] = None
    tick_commit_id: Optional[str] = None
    if chat:
        snap = snapshot_copy(chat.state_snapshot)
        wc = coerce_dict(snap.get("world_clock"))
        cur_day = coerce_int(wc.get("day"), 1)
        cur_phase = wc.get("time_of_day") if isinstance(wc.get("time_of_day"), str) else ""
        _cal = _ts.resolve_calendar(world)
        _cur_tick = wc.get("tick")
        _cur_tick = (
            _cur_tick
            if isinstance(_cur_tick, int) and 0 <= _cur_tick < _cal["ticks_per_day"]
            else _ts.tick_of_phase(_cal, cur_phase)
        )
        if isinstance(new_tick_hint, int) and 0 <= new_tick_hint < _cal["ticks_per_day"]:
            # The tick LLM named an exact minute; day rolls only if the
            # hint wraps past the current tick (a new day began).
            _delta = (new_tick_hint - _cur_tick) % _cal["ticks_per_day"]
            if _delta == 0:
                _delta = _cal["ticks_per_day"]
            day, new_tod_tick = _ts.advance_ticks(world, day=cur_day, tick=_cur_tick, minutes=_delta)
        elif "day" in time_advance_label.lower():
            day, new_tod_tick = _ts.advance_ticks(world, day=cur_day, tick=_cur_tick, minutes=_cal["ticks_per_day"])
        else:
            # One phase step: minutes until the next band starts, min 1.
            _next_starts = [b["start_tick"] for b in _cal["phases"] if b["start_tick"] > _cur_tick]
            _to_next = (_next_starts[0] - _cur_tick) if _next_starts else (_cal["ticks_per_day"] - _cur_tick)
            day, new_tod_tick = _ts.advance_ticks(world, day=cur_day, tick=_cur_tick, minutes=max(1, _to_next))
        new_tod = _ts.phase_at_tick(_cal, new_tod_tick)
        log = coerce_dict_list(wc.get("chronology_log"))
        for ev in events[:2]:
            log.append(
                {
                    "day": day,
                    "tick": new_tod_tick,
                    "time": new_tod,
                    "location": ev["location"],
                    "event": f"[Living World Tick] {ev['event']}",
                }
            )
        wc["day"] = day
        wc["tick"] = new_tod_tick
        wc["time_of_day"] = new_tod
        wc["chronology_log"] = log[-30:]
        snap["world_clock"] = wc
        _whereabouts = snap.get("npc_whereabouts")
        if not isinstance(_whereabouts, dict):
            _whereabouts = {}
        for ev in events:
            _whereabouts[ev["actor"]] = {"location": ev["location"], "day": day, "phase": new_tod}
        snap["npc_whereabouts"] = _whereabouts
        chat.story_time = _ts.format_clock_tick(world, day, new_tod_tick)
        chat.state_snapshot = snap
        session.add(chat)
        updated_snapshot = snap
        tick_clock = {"day": day, "tick": new_tod_tick, "phase": new_tod}

        _target_tl = session.get(Timeline, resolved_timeline_id) if resolved_timeline_id else None
        if _target_tl is None:
            _target_tl = _ts.timeline_for_chat(session, chat)
        if _target_tl is not None:
            _head_now = _ts.head_commit(session, _target_tl)
            _tip_now = _ts.tip_commit(session, _target_tl)
            # Rewound HEAD is behind the tip: appending at head.seq+1 would
            # collide with the abandoned future's seqs. Chat sends auto-fork
            # in that state; a tick must not rewrite history either, so the
            # snapshot/clock still advance but no commit is appended (the
            # next send auto-forks and carries this advanced state).
            if _head_now is None or _tip_now is None or _head_now.id == _tip_now.id:
                try:
                    # Savepoint: a seq collision must roll back only this
                    # append, not the tick's snapshot/clock writes above
                    # (still uncommitted on this session).
                    with session.begin_nested():
                        _tick_commit = _ts.append_commit(
                            session,
                            _target_tl,
                            kind="world_tick",
                            snapshot_after=_copy_module.deepcopy(snap),
                            clock_day=day,
                            clock_phase=new_tod,
                            clock_tick=new_tod_tick,
                            clock_location_label=(events[0]["location"] if events else chat.story_location),
                            summary="; ".join(ev["event"] for ev in events[:2]),
                            sealed=True,
                        )
                    tick_commit_id = _tick_commit.id
                except Exception as tick_append_exc:
                    # A concurrent writer (turn finalisation, the updater)
                    # can claim the next seq between the head read above
                    # and this append — `append_commit` computes
                    # head.seq + 1 under a unique constraint. The tick's
                    # snapshot/clock already advanced on the chat row; only
                    # the commit is lost, so warn and continue rather than
                    # 500ing the whole tick (the other append callers
                    # already treat this as best-effort).
                    logger.warning(
                        "world_tick_commit_append_failed",
                        chat_id=chat.id,
                        error=str(tick_append_exc),
                    )

    session.commit()
    return {
        "world_id": world.id,
        "world_name": world.name,
        "time_advance_label": time_advance_label,
        "events": events,
        "engine_used": engine_used,
        "state_snapshot": updated_snapshot,
        "timeline_commit_id": tick_commit_id,
        "clock": tick_clock,
    }


async def run_world_tick(
    session: Session,
    *,
    world_id: str,
    time_advance_label: str = "+1 Day",
    active_chat_id: Optional[str] = None,
    timeline_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Simulate off-screen NPC autonomy and living-world events across `world_id`."""
    from infrastructure.db_executor import run_db

    prims = await run_db(_world_tick_prepare, session, world_id, time_advance_label)
    llm_parsed, engine_used = await _run_llm_json(
        session,
        kind="world_tick",
        system_prompt=prims["tick_prompt"],
        user_content=prims["user_content"],
        max_output_tokens=500,
    )
    return await run_db(
        _world_tick_persist,
        session,
        prims,
        llm_parsed,
        engine_used,
        time_advance_label,
        active_chat_id,
        timeline_id,
    )


def _vision_prepare(session: Session, chat_id: str, image_path, image_base64):
    """Sync pre-phase of analyze_image_to_state, minus the file read.

    Returns (prims, target_path): prims carries everything the vision
    await and the post-phase need; target_path (path-input only) is for
    the caller's already-offloaded _read_file_bytes. Raises the same
    ValidationError for a bad base64 payload as the original body.
    """
    chat = session.get(Chat, chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    character = session.get(Character, chat.character_id) if chat.character_id else None
    char_name = character.name if character else "Character"

    raw_bytes: Optional[bytes] = None
    fallback_caption = ""

    if image_base64:
        clean_b64 = re.sub(r"^data:image/[^;]+;base64,", "", image_base64.strip())
        try:
            raw_bytes = base64.b64decode(clean_b64)
        except Exception as exc:
            raise ValidationError(f"Invalid base64 image payload: {exc}") from exc
    else:
        target_path = image_path
        if not target_path:
            latest_img_msg = session.exec(
                select(Message)
                .where(Message.chat_id == chat_id, Message.image_path.is_not(None))
                .order_by(Message.created_at.desc())
                .limit(1)
            ).first()
            if latest_img_msg:
                target_path = latest_img_msg.image_path
                fallback_caption = latest_img_msg.content or ""
        if not target_path and character and character.avatar_path:
            target_path = character.avatar_path

    return (
        {
            "chat": chat,
            "character": character,
            "char_name": char_name,
            "raw_bytes": raw_bytes if image_base64 else None,
            "fallback_caption": fallback_caption,
            "char_description": fallback_caption or (character.description if character else ""),
        },
        locals().get("target_path") if not image_base64 else None,
    )


def _vision_persist(session: Session, prims: dict, vision_res, vision_used):
    """Sync post-phase of analyze_image_to_state (runs via run_db)."""
    chat = prims["chat"]
    character = prims["character"]
    char_name = prims["char_name"]
    fallback_caption = prims["fallback_caption"]

    snap = snapshot_copy(chat.state_snapshot)
    outfit = (
        str(vision_res.get("outfit_description") or "").strip()
        or _infer_outfit_from_text(fallback_caption, character.description if character else "")
        or snap.get("character_outfit")
        or f"{char_name}'s visual attire"
    )
    mood = (
        str(vision_res.get("inferred_mood") or "").strip()
        or _infer_mood_from_text(fallback_caption)
        or snap.get("character_mood")
        or "Expressive"
    )
    inferred_loc = str(vision_res.get("inferred_location") or "").strip() or _infer_location_from_text(fallback_caption)

    snap["character_outfit"] = outfit
    snap["character_mood"] = mood
    wardrobe = coerce_dict_list(snap.get("wardrobe"))
    if outfit and not any(isinstance(w, dict) and w.get("outfit", "").lower() == outfit.lower() for w in wardrobe):
        wardrobe.append(
            {
                "name": f"Synced Look #{len(wardrobe) + 1}",
                "outfit": outfit,
                "visual_tags": ", ".join(vision_res.get("visual_tags") or [])[:120],
            }
        )
    snap["wardrobe"] = wardrobe[:10]
    if inferred_loc:
        chat.story_location = inferred_loc
        wc = coerce_dict(snap.get("world_clock"))
        wc["location"] = inferred_loc
        snap["world_clock"] = wc

    snap["statekeeper_updated_at"] = datetime.now(timezone.utc).isoformat()
    chat.state_snapshot = snap
    chat.updated_at = datetime.now(timezone.utc)
    session.add(chat)
    session.commit()
    session.refresh(chat)

    return {
        "chat_id": chat.id,
        "vision_used": vision_used,
        "character_outfit": outfit,
        "character_mood": mood,
        "story_location": chat.story_location,
        "state_snapshot": chat.state_snapshot,
    }


async def analyze_image_to_state(
    session: Session,
    *,
    chat_id: str,
    image_path: Optional[str] = None,
    image_base64: Optional[str] = None,
) -> Dict[str, Any]:
    """Reverse Vision ('Image-to-State'): Read an image and sync outfit, mood, activity, and location into `state_snapshot`."""
    from infrastructure.db_executor import run_db

    prims, target_path = await run_db(_vision_prepare, session, chat_id, image_path, image_base64)
    raw_bytes = prims["raw_bytes"]
    if not image_base64:
        raw_bytes = await asyncio.to_thread(_read_file_bytes, target_path)
        if image_path and not raw_bytes:
            # The caller asked for a specific image and it could not be read
            # (missing, too large, not a regular file). Falling through to the
            # heuristic inference answered 200 with fabricated outfit/mood
            # values and told the UI the sync had happened.
            raise ValidationError("Could not read the requested image")
    vision_res, vision_used = await _analyze_avatar_with_vision(
        session,
        avatar_bytes=raw_bytes,
        char_name=prims["char_name"],
        char_description=prims["char_description"],
        use_vision=True,
    )
    return await run_db(_vision_persist, session, prims, vision_res, vision_used)


def fast_travel_chat(
    session: Session,
    *,
    chat_id: str,
    location_id: Optional[str] = None,
    location_name: Optional[str] = None,
    time_of_day: Optional[str] = None,
) -> Dict[str, Any]:
    """Transition a chat to a new World Vault Location and log it in the World Clock."""
    chat = session.get(Chat, chat_id)
    if not chat:
        raise NotFoundError("Chat", chat_id)

    loc: Optional[Location] = None
    if location_id:
        loc = session.get(Location, location_id)
        if not loc:
            raise NotFoundError("Location", location_id)
    elif location_name and location_name.strip():
        loc_stmt = select(Location).where(func.lower(Location.name) == location_name.strip().lower())
        if chat.world_id:
            loc_stmt = loc_stmt.where(Location.world_id == chat.world_id)
        loc = session.exec(loc_stmt).first()
        if not loc:
            loc = Location(
                name=location_name.strip()[:100],
                description=f"Discovered during fast-travel in '{chat.name}'.",
                atmosphere=time_of_day or chat.story_time or "Evening",
                world_id=chat.world_id,
                tags=["fast travel"],
            )
            session.add(loc)
            session.commit()
            session.refresh(loc)
    else:
        raise ValidationError("Specify either location_id or location_name for fast-travel")

    new_loc_name = loc.name
    new_time = (time_of_day or "").strip() or loc.atmosphere or chat.story_time or "Evening"

    chat.location_id = loc.id
    chat.story_location = new_loc_name
    chat.story_time = new_time

    snap = snapshot_copy(chat.state_snapshot)
    snap["current_activity"] = f"Arriving at {new_loc_name}"
    wc = coerce_dict(snap.get("world_clock"))
    day = coerce_int(wc.get("day"), 1)
    log = coerce_dict_list(wc.get("chronology_log"))
    log.append(
        {
            "day": day,
            "time": new_time,
            "location": new_loc_name,
            "event": f"Traveled to {new_loc_name}.",
        }
    )
    wc["day"] = day
    wc["time_of_day"] = new_time
    wc["location"] = new_loc_name
    wc["chronology_log"] = log[-30:]
    snap["world_clock"] = wc
    snap["statekeeper_updated_at"] = datetime.now(timezone.utc).isoformat()

    chat.state_snapshot = snap
    chat.updated_at = datetime.now(timezone.utc)
    session.add(chat)
    insert_world_state_marker(
        session,
        chat.id,
        {"location": new_loc_name, "time": new_time, "location_id": loc.id},
    )
    session.commit()
    session.refresh(chat)

    return {
        "chat_id": chat.id,
        "location_id": loc.id,
        "story_location": chat.story_location,
        "story_time": chat.story_time,
        "state_snapshot": chat.state_snapshot,
    }
