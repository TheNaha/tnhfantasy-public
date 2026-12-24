"""Statekeeper ("Updater") Service — gated background World Vault state extractor.

Runs asynchronously after a turn ONLY when at least one of the System 1
Director's `gate_*` probabilities crosses the activation threshold
(`UPDATER_GATE_THRESHOLD`, in `core.pipeline_limits`), or when manually
triggered from the UI.

The Updater's system prompt and sampling come from the `updater` agent
profile and its active variant, so the agent is editable in the LLM Studio
rather than hardcoded here. The JSON-only requirement is appended to whatever
the agent says: it is the one contract a prompt rewrite must not break.
"""

from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlmodel import Session, select

from core.entities import (
    Character,
    Chat,
    Location,
    Lorebook,
    LorebookEntry,
    Message,
    MessageKind,
    MessageRole,
    Scenario,
    Story,
    StoryChapter,
    Timeline,
    TimelineCommit,
    WorldEdge,
    World,
)
from core.exceptions import WorldConflict
from infrastructure.logging import get_logger
from infrastructure.repositories.message_repo import resolve_effective_branch, thread_scope
from services.chat_utils import insert_world_state_marker
from services.decision_schema import (
    ALWAYS_ALLOWED_UPDATER_FIELDS,
    GATE_FIELD_MAP,
    GATE_LABELS,
    STATE_UPDATER_SCHEMA,
    UPDATER_GATE_KEYS,
    DirectorDecisionResult,
    allowed_updater_fields,
)
from services.memory_extraction import create_memories_from_extraction

logger = get_logger("updater_service")


def _snap_seed_time_label(world_id: str, time_label: str, session: Session | None = None) -> str:
    """Snap a seeded phase to its world's calendar.

    `seed_initial_state_snapshot` is session-free by design (pure dict
    builder called from routes that own the session); callers that have
    one pass it in. Without one, a short-lived `get_session_sync()` session
    reads the real `World.calendar` row — `get_session_sync` (not
    `SessionLocal`) so the test/DI seam that rebinds it applies here too.
    """
    try:
        from services.timeline_service import snap_phase

        if session is not None:
            world = session.get(World, world_id)
        else:
            from infrastructure.database import get_session_sync

            with get_session_sync() as _session:
                world = _session.get(World, world_id)
                return snap_phase(world, time_label) if world is not None else time_label
        return snap_phase(world, time_label) if world is not None else time_label
    except Exception as exc:
        logger.warning("seed_snap_phase_failed", world_id=world_id, error=str(exc))
        return time_label


def _seed_clock_tick(world_id: str | None, time_label: str, session: Session | None = None) -> int | None:
    """Band-start tick for a seeded phase label under its world's calendar.

    Same session rationale as `_snap_seed_time_label`; returns None when
    no world resolves (the caller then falls back to the default
    calendar), so a missing world never breaks seeding.
    """
    if not world_id:
        return None
    try:
        from services.timeline_service import resolve_calendar, tick_of_phase

        if session is not None:
            world = session.get(World, world_id)
            if world is None:
                return None
            return tick_of_phase(resolve_calendar(world), time_label)
        from infrastructure.database import get_session_sync

        with get_session_sync() as _session:
            world = _session.get(World, world_id)
            if world is None:
                return None
            return tick_of_phase(resolve_calendar(world), time_label)
    except Exception as exc:
        logger.warning("seed_clock_tick_failed", world_id=world_id, error=str(exc))
        return None


def _crosses_midnight(prior_tick: Any, tick: Any, day_length: int) -> bool:
    """Late day to early morning, with a shorter forward interval than rollback."""
    return (
        type(prior_tick) is int
        and type(tick) is int
        and 0 <= prior_tick < day_length
        and 0 <= tick * 4 < day_length
        and 2 * (prior_tick - tick) > day_length
    )


def _resolve_monotonic_clock(
    cal: Dict[str, Any],
    *,
    prior_day: int,
    prior_tick: Any,
    new_day: int,
    phase_label: Optional[str] = None,
    explicit_tick: Optional[int] = None,
) -> tuple[int, int, str]:
    """Resolve (day, tick, phase) for a Statekeeper clock delta, monotonically.

    Tick is authoritative and absolute time never goes backwards:

    - An explicit tick (a precise ``HH:MM`` converted by the caller) is
      accepted as-is, except that one landing earlier on the same day wraps
      to the next day — 02:15 after 16:00 is past midnight, not a rollback.
    - A phase-only label keeps the prior tick when it already falls inside
      that phase's band, advances to the band start when the band is ahead,
      and is IGNORED when the band start is behind the prior tick on the
      same day: a phase word echoed from the greeting must not drag an
      Evening 960 clock back to Dawn 0 (which also wrote a tick-0
      chronology entry after tick 960), and must not fabricate a day skip
      either — the prior tick/phase stands.
    - With no usable prior tick, a phase-only label resolves to its band
      start (the pre-existing behaviour for a fresh clock).

    Returns `(day, tick, phase)`; the phase is always derived from the
    returned tick when a prior tick was kept or an explicit tick was given.
    """
    from services.timeline_service import phase_at_tick, tick_of_phase

    ticks_per_day = cal["ticks_per_day"]
    prior_valid = isinstance(prior_tick, int) and not isinstance(prior_tick, bool) and 0 <= prior_tick < ticks_per_day
    if explicit_tick is not None:
        # A slightly earlier clock is a stale regression, not a new day.
        if prior_valid and new_day == prior_day and explicit_tick < prior_tick:
            if _crosses_midnight(prior_tick, explicit_tick, ticks_per_day):
                new_day = prior_day + 1
            else:
                logger.warning(
                    "clock_explicit_tick_rollback_ignored",
                    prior_day=prior_day,
                    prior_tick=prior_tick,
                    explicit_tick=explicit_tick,
                )
                return new_day, prior_tick, phase_at_tick(cal, prior_tick)
        return new_day, explicit_tick, phase_at_tick(cal, explicit_tick)
    assert phase_label is not None
    if prior_valid and phase_at_tick(cal, prior_tick) == phase_label:
        return new_day, prior_tick, phase_label
    band_start = tick_of_phase(cal, phase_label)
    if prior_valid and new_day == prior_day and band_start < prior_tick:
        logger.warning(
            "clock_phase_rollback_ignored",
            prior_day=prior_day,
            prior_tick=prior_tick,
            phase=phase_label,
            band_start=band_start,
        )
        return new_day, prior_tick, phase_at_tick(cal, prior_tick)
    return new_day, band_start, phase_label


def coerce_int(value: Any, default: int) -> int:
    """`int(value)` for values that came out of stored JSON, never raising.

    `Chat.state_snapshot` is a free-form JSON column that three writers fill:
    the Statekeeper LLM, `PATCH /chats/{id}/state-snapshot` (which merges an
    arbitrary nested dict), and older versions of this module. A value that is
    not numeric — `{"world_clock": {"day": "two"}}` — used to make `int()`
    raise inside every later turn of that chat, so the chat was permanently
    broken by one bad write. Bools are not integers here: `True + 1` would
    silently become a day count.
    """
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value == value and value not in (float("inf"), float("-inf")) else default
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except (TypeError, ValueError, OverflowError):
            return default
    return default


def coerce_dict(value: Any) -> Dict[str, Any]:
    """The value as a dict, or `{}`.

    `dict(x)` raises on a string, a list of non-pairs or an int — and
    `state_snapshot`'s nested values are client-writable, so
    `{"world_clock": "noon"}` used to 500 the state-snapshot PATCH and
    fast-travel, and permanently break every Statekeeper turn for the chat.

    Returns the value ITSELF, not a copy, so a caller that mutates the result
    writes through to the loaded document — see `snapshot_copy` for why a
    snapshot writer must copy first.
    """
    return value if isinstance(value, dict) else {}


def snapshot_copy(current: Any) -> Dict[str, Any]:
    """A deep, mutable copy of a chat's `state_snapshot`, for a writer to edit.

    `dict(chat.state_snapshot or {})` copies only the top level, and
    `coerce_dict` / `coerce_dict_list` hand back the object they are given. So

        snap = dict(chat.state_snapshot or {})
        wc = coerce_dict(snap.get("world_clock"))
        wc["day"] = day + 1

    mutates the nested dict that is still the ORM's loaded value. When the clock
    is the only thing the writer changes, the new top-level dict compares equal
    to the old one and the flush emits no UPDATE at all: `run_world_tick`
    returned "Day 4", wrote `chat.story_time`, and left
    `state_snapshot.world_clock` at "Day 3" — the HUD clock never moved while
    the header date did. Deep-copying breaks the aliasing, which is what makes
    the assignment a real change.
    """
    if not isinstance(current, dict):
        return {}
    return copy.deepcopy(current)


def coerce_dict_list(value: Any) -> List[Dict[str, Any]]:
    """The list entries that are dicts, for a stored JSON list of records.

    Same hazard as `coerce_int`: a string would iterate as characters, and the
    next append then mixed a dict into a list of characters, which is what got
    persisted and rendered.
    """
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def coerce_string_list(value: Any) -> List[str]:
    """A list of trimmed non-empty strings from stored or LLM-written JSON.

    Accepts a list (each item stringified) or a single string, which is split
    on commas and newlines: an LLM asked for a JSON array sometimes answers
    `"Swordsmanship, Stealth"`, and the old comprehensions iterated that
    string one CHARACTER at a time, storing `["S", "w", "o", ...]` as the
    character's skills.
    """
    if isinstance(value, str):
        parts = re.split(r"[,\n;]+", value)
        return [part.strip() for part in parts if part.strip()]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _extract_skills_from_text(text: Optional[str]) -> List[str]:
    """Extract RPG/roleplay skill tags from character or persona text."""
    if not text:
        return []
    t_low = text.lower()
    skills: List[str] = []
    skill_cues = (
        ("hack", "Netrunning / Hacking"),
        ("netrun", "Netrunning"),
        ("magic", "Arcane Magic"),
        ("spell", "Spellcasting"),
        ("pyroman", "Pyromancy"),
        ("sword", "Swordplay"),
        ("blade", "Blade Combat"),
        ("archery", "Archery"),
        ("bow", "Marksmanship"),
        ("sniper", "Precision Marksmanship"),
        ("stealth", "Stealth & Infiltration"),
        ("infiltrat", "Infiltration"),
        ("heal", "Healing Arts"),
        ("medic", "Field Medicine"),
        ("alchem", "Alchemy"),
        ("detective", "Investigation & Deduction"),
        ("engineer", "Engineering & Tech"),
        ("pilot", "Piloting"),
        ("bard", "Music & Performance"),
        ("diploma", "Diplomacy & Persuasion"),
        ("tactic", "Tactical Command"),
        ("guard", "Tactical Defense"),
    )
    for cue, label in skill_cues:
        if cue in t_low and label not in skills:
            skills.append(label)
    return skills[:6]


def _infer_outfit_from_text(*texts: Optional[str]) -> Optional[str]:
    combined = "\n".join(filter(None, texts))
    if not combined:
        return None
    m = re.search(
        r"(?:wearing|dressed in|clad in|wears|adjusts\s+(?:her|his|their))\s+([^.,;!\n*\"“”]{4,140})",
        combined,
        flags=re.IGNORECASE,
    )
    if m:
        raw = m.group(1).strip()
        if len(raw) >= 135 and " " in raw:
            raw = raw.rsplit(" ", 1)[0].rstrip(" ,;:-—")
        return raw
    return None


def _infer_mood_from_text(*texts: Optional[str]) -> Optional[str]:
    combined = "\n".join(filter(None, texts)).lower()
    if not combined:
        return None
    if any(w in combined[:700] for w in ("glare", "scowl", "furious", "cold", "hostile", "suspicious", "guarded")):
        return "Guarded & watchful"
    if any(w in combined[:700] for w in ("smile", "grin", "warm", "welcome", "cheerful", "laugh")):
        return "Warm & welcoming"
    if any(w in combined[:700] for w in ("blush", "nervous", "shy", "fidget", "hesitate")):
        return "Flustered & hesitant"
    if any(w in combined[:700] for w in ("sigh", "sad", "tears", "lonely", "weary")):
        return "Melancholic & weary"
    return "Attentive & curious"


def _infer_activity_from_text(*texts: Optional[str]) -> Optional[str]:
    for t in texts:
        if not t:
            continue
        action_match = re.search(r"\*([^*]{8,95})\*", t)
        if action_match:
            candidate = action_match.group(1).strip()
            # Never copy quoted dialogue lines into current_activity.
            if any(q in candidate for q in ('"', "“", "”")):
                continue
            return candidate[:85]
    return None


def _infer_default_user_skills(*texts: Optional[str]) -> List[str]:
    combined = "\n".join(filter(None, texts)).lower()
    cozy_cues = (
        "cozy",
        "slice of life",
        "slice-of-life",
        "romance",
        "cafe",
        "café",
        "conservatory",
        "tea ",
        "bakery",
        "college",
        "high school",
        "apartment",
        "campus",
        "rainy attic",
        "botanical",
    )
    action_cues = (
        "combat",
        "dungeon",
        "sword",
        "magic",
        "quest",
        "monster",
        "battle",
        "conspiracy",
        "detective",
        "mystery",
        "ward",
        "frontier",
        "war",
        "empire",
        "assassin",
    )
    if any(c in combined for c in cozy_cues) and not any(c in combined for c in action_cues):
        return ["Observation", "Conversation"]
    return ["Situational Awareness", "Resolve"]


def _infer_location_from_text(*texts: Optional[str]) -> Optional[str]:
    combined = "\n".join(filter(None, texts))
    if not combined:
        return None
    patterns = [
        r"\b(?:inside|into|at|within|beneath|atop)\s+the\s+([A-Z][A-Za-z0-9\s\-']{3,45}?)(?=[.,;!\n*\"“”]|\s+(?:at|as|where|when|while)\b)",
        r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,3})\b",
    ]
    m = re.search(patterns[0], combined)
    if m:
        return m.group(1).strip()
    return None


def _infer_time_from_text(*texts: Optional[str]) -> Optional[str]:
    combined = "\n".join(filter(None, texts))
    if not combined:
        return None
    m = re.search(
        r"\b(Midnight|Dawn|Dusk|Twilight|Sunset|Sunrise|Midday|Morning|Afternoon|Evening|Late Night|Starlight Dusk|High Noon|Noon)\b",
        combined,
        flags=re.IGNORECASE,
    )
    if m:
        return m.group(1).title()
    return None


def _infer_weather_from_text(*texts: Optional[str]) -> Optional[str]:
    combined = "\n".join(filter(None, texts)).lower()
    if not combined:
        return None
    weather_cues = (
        (("typhoon", "downpour", "torrential", "heavy rain", "pouring rain", "rainy season"), "Heavy rain"),
        (("thunderstorm", "lightning", "storm clouds", "storm"), "Thunderstorm"),
        (("rain", "drizzle", "puddles", "wet asphalt", "umbrella"), "Rainy"),
        (("blizzard", "snowstorm"), "Blizzard"),
        (("snow", "frost", "freezing", "icicles"), "Snowy & cold"),
        (("thick fog", "misty", "foggy", "haze", "fog"), "Misty & foggy"),
        (("overcast", "grey daylight", "cloudy"), "Overcast"),
        (("scorching", "blazing sun", "sweltering", "heatwave"), "Hot & sunny"),
        (("windy", "gale", "howling wind"), "Windy"),
    )
    for cues, label in weather_cues:
        if any(cue in combined for cue in cues):
            return label
    return None


def _infer_relationship_from_text(*texts: Optional[str]) -> Optional[str]:
    combined = "\n".join(filter(None, texts)).lower()
    if not combined:
        return None
    if any(w in combined for w in ("enemy", "rival", "captive", "nemesis")):
        return "Tense rivals / adversaries"
    if any(w in combined for w in ("bodyguard", "protector", "knight", "companion")):
        return "Sworn companion / ally"
    if any(w in combined for w in ("childhood friend", "best friend", "old friend", "partner")):
        return "Close companions"
    if any(w in combined for w in ("wife", "husband", "lover", "girlfriend", "boyfriend", "fiance")):
        return "Romantic partners"
    if any(w in combined for w in ("master", "mentor", "commander", "employer", "boss")):
        return "Professional / hierarchical bond"
    return None


def seed_initial_state_snapshot(
    *,
    session: Session | None = None,
    character: Optional[Character] = None,
    scenario: Optional[Scenario] = None,
    persona: Optional[Any] = None,
    first_mes: Optional[str] = None,
    override_greeting: Optional[str] = None,
    persona_name: Optional[str] = None,
    persona_description: Optional[str] = None,
    story_location: Optional[str] = None,
    story_time: Optional[str] = None,
    additional_characters: Optional[List[Character]] = None,
    existing_snapshot: Optional[Dict[str, Any]] = None,
    start_day: Optional[int] = None,
    start_tick: Optional[int] = None,
) -> Dict[str, Any]:
    """Build a rich Turn-0 Statekeeper snapshot from character/scenario metadata & opening prose."""
    snap: Dict[str, Any] = dict(existing_snapshot or {})
    user_label = (persona_name or (getattr(persona, "name", None) if persona else None) or "User").strip() or "User"
    effective_persona_desc = persona_description or (getattr(persona, "description", None) if persona else None)
    effective_greeting = (
        override_greeting or first_mes or (getattr(character, "first_mes", None) if character else None)
    )

    # Check if card_metadata carries pre-extracted TNH onboarding blueprint data
    card_meta = (getattr(character, "card_metadata", None) or {}) if character else {}
    tnh_ext = (
        card_meta.get("data", {}).get("extensions", {}).get("tnh_onboarding") or card_meta.get("tnh_onboarding") or {}
    )
    if isinstance(tnh_ext, dict):
        for k in (
            "character_mood",
            "current_activity",
            "character_outfit",
            "relationship_status",
            "relationships",
            "character_skills",
            "user_skills",
            "wardrobe",
            "inventory",
            "world_clock",
        ):
            if k not in snap and tnh_ext.get(k):
                snap[k] = tnh_ext[k]

    scenario_text = (
        (getattr(scenario, "description", None) or getattr(scenario, "prompt_template", None))
        if scenario
        else (getattr(character, "scenario", None) if character else None)
    )
    prose = "\n".join(
        filter(
            None,
            [
                effective_greeting,
                scenario_text,
                getattr(character, "description", None) if character else None,
                getattr(character, "personality", None) if character else None,
            ],
        )
    )

    # 1. Outfit extraction from visual_tags or prose
    if not snap.get("character_outfit"):
        outfit_keywords = (
            "armor",
            "cloak",
            "dress",
            "robe",
            "jacket",
            "coat",
            "uniform",
            "suit",
            "hoodie",
            "kimono",
            "tunic",
            "gown",
            "leather",
            "shirt",
            "skirt",
            "cape",
        )
        visual_tags = list((getattr(character, "visual_tags", None) if character else None) or [])
        outfit_tags = [t for t in visual_tags if any(kw in t.lower() for kw in outfit_keywords)]
        if outfit_tags:
            snap["character_outfit"] = ", ".join(outfit_tags[:4])
        else:
            inferred_outfit = _infer_outfit_from_text(prose)
            if inferred_outfit:
                snap["character_outfit"] = inferred_outfit
            elif character:
                snap["character_outfit"] = f"{getattr(character, 'name', 'character')}'s signature attire"

    # 2. Wardrobe presets
    if not isinstance(snap.get("wardrobe"), list) or not snap.get("wardrobe"):
        default_outfit = snap.get("character_outfit") or "Signature attire"
        char_tags = getattr(character, "visual_tags", None) or []
        snap["wardrobe"] = [
            {"name": "Signature Attire", "outfit": default_outfit, "visual_tags": ", ".join(char_tags[:4])},
            {
                "name": "Casual / Rest",
                "outfit": f"Relaxed off-duty attire for {getattr(character, 'name', 'character')}",
                "visual_tags": "casual clothes, relaxed",
            },
        ]

    # 3. Mood extraction
    if not snap.get("character_mood"):
        snap["character_mood"] = (
            _infer_mood_from_text(
                effective_greeting, getattr(character, "personality", None) if character else None, prose
            )
            or "Attentive & curious"
        )

    # 3b. Emotional tone / atmosphere initialization (defaults to Conversational, updated by Statekeeper)
    if not snap.get("emotional_tone"):
        snap["emotional_tone"] = "Conversational"

    # 4. Current activity extraction from opening greeting
    if not snap.get("current_activity"):
        inferred_act = _infer_activity_from_text(effective_greeting, scenario_text)
        default_loc = getattr(character, "default_location", None) if character else None
        if inferred_act:
            snap["current_activity"] = inferred_act
        elif story_location or default_loc:
            loc_str = story_location or default_loc
            snap["current_activity"] = f"Present at {loc_str}"
        else:
            snap["current_activity"] = "Engaging in conversation"

    # 5. Multi-target Relationships & primary relationship_status
    if not snap.get("relationship_status"):
        snap["relationship_status"] = _infer_relationship_from_text(prose) or f"New encounter with {user_label}"

    if not isinstance(snap.get("relationships"), list) or not snap.get("relationships"):
        rels: List[Dict[str, Any]] = [
            {
                "target_name": user_label,
                "target_type": "user",
                "target_id": None,
                "status": snap["relationship_status"],
                "affinity": "neutral",
            }
        ]
        for add_char in additional_characters or []:
            if add_char and add_char.name:
                _pk = (getattr(add_char, "presence_kind", None) or "").strip().lower()
                if _pk in ("entity", "interface", "object", "place", "setting"):
                    continue
                rels.append(
                    {
                        "target_name": add_char.name,
                        "target_type": "character",
                        "target_id": add_char.id,
                        "status": "Scene companion",
                        "affinity": "neutral",
                    }
                )
        snap["relationships"] = rels

    # 6. Character & User Skillsets
    if not isinstance(snap.get("character_skills"), list) or not snap.get("character_skills"):
        skills = _extract_skills_from_text(prose)
        snap["character_skills"] = skills or ["Observation", "Composure"]

    if not isinstance(snap.get("user_skills"), list) or not snap.get("user_skills"):
        u_skills = _extract_skills_from_text(effective_persona_desc or scenario_text)
        snap["user_skills"] = u_skills or _infer_default_user_skills(prose)

    # 7. Inventory
    if not isinstance(snap.get("inventory"), list):
        snap["inventory"] = []

    # 8. Fate / Skill check settings (toggleable, default off with auto difficulty/outcome)
    snap.setdefault("fate_check_enabled", False)
    snap.setdefault("fate_difficulty", "auto")
    snap.setdefault("fate_outcome_override", "auto")

    # 8b. Extended Physical & Narrative State
    snap.setdefault("physical_condition", "Healthy & unharmed")
    snap.setdefault("weather", _infer_weather_from_text(prose) or "Clear")
    snap.setdefault("quests_and_goals", [])
    snap.setdefault("social_status", "Neutral observer")

    # 9. Cohesive World Clock & Chronology Log
    loc_label = (
        story_location or (getattr(character, "default_location", None) if character else None) or "Starting Scene"
    )
    # The seeded clock's phase is snapped against the character's world
    # calendar when the card names one; with no world (or no calendar) the
    # stored label passes through and `create_timeline` validation owns it.
    _seed_world_id = getattr(character, "world_id", None) if character else None
    # Explicit story_time wins, then the card's default_time, then the time
    # the greeting/scenario actually describes. The old hardcoded
    # "Day 1 · Evening" fallback seeded tick 960 for every card without a
    # default_time — including dawn greetings — and the first Statekeeper
    # pass then "corrected" it backwards. With nothing to infer, seed the
    # world's first calendar phase (snapped below) instead of Evening.
    time_label = (
        story_time
        or (getattr(character, "default_time", None) if character else None)
        or _infer_time_from_text(effective_greeting, scenario_text)
    )
    if _seed_world_id:
        time_label = _snap_seed_time_label(_seed_world_id, time_label or "", session)
    elif not time_label:
        time_label = "Day 1 · Dawn"
    if isinstance(snap.get("world_clock"), dict):
        # An existing clock is the caller's lived state (fork/inherited) and
        # is never rewritten here — EXCEPT its location label: when the
        # caller resolved a linked location (`story_location` from
        # `location_id`) after the snapshot was assembled, the header's
        # synced `story_location` and the snapshot clock must agree from
        # creation, not diverge as "Starting Scene" until a later write.
        # A blank clock location — or one still carrying the "Starting
        # Scene" sentinel from a template/client snapshot — is filled from
        # the resolved label. A real inherited place is never overwritten.
        _clock_loc = snap["world_clock"].get("location")
        _clock_loc_fillable = not (
            isinstance(_clock_loc, str) and _clock_loc.strip() and _clock_loc.strip() != "Starting Scene"
        )
        if loc_label and loc_label != "Starting Scene" and _clock_loc_fillable:
            snap["world_clock"] = {**snap["world_clock"], "location": loc_label}
            _chrono = snap["world_clock"].get("chronology_log")
            if isinstance(_chrono, list):
                for _entry in _chrono:
                    if isinstance(_entry, dict) and not (
                        isinstance(_entry.get("location"), str)
                        and str(_entry.get("location")).strip()
                        and str(_entry.get("location")).strip() != "Starting Scene"
                    ):
                        _entry["location"] = loc_label
    else:
        # Fresh clock only (an existing_snapshot clock is the caller's lived
        # state and is never rewritten here). An explicit `start_day` seeds
        # the day the timeline begins on; turn commits later read this day,
        # so hardcoding 1 made a Day-7 timeline's first turns record Day 1.
        seed_day = start_day if isinstance(start_day, int) and start_day >= 1 else 1
        # Tick is authoritative; the phase label is derived compat. An
        # explicit start_tick wins; otherwise the seeded phase's band
        # start under the character's world calendar, else the default
        # calendar's band start for that label.
        seed_tick = start_tick if isinstance(start_tick, int) and start_tick >= 0 else None
        if seed_tick is None:
            seed_tick = _seed_clock_tick(_seed_world_id, time_label, session)
        if seed_tick is None:
            from services.timeline_service import resolve_calendar as _resolve_cal
            from services.timeline_service import tick_of_phase as _tick_of

            seed_tick = _tick_of(_resolve_cal(None), time_label)
        elif isinstance(start_tick, int) and start_tick >= 0 and _seed_world_id and session is not None:
            # Explicit start_tick is authoritative: derive the Turn-0 phase
            # label from the world's calendar so e.g. tick=360 displays "dusk"
            # rather than defaulting to the first phase ("morning").
            from services.timeline_service import phase_at_tick as _seed_phase_at
            from services.timeline_service import resolve_calendar as _seed_resolve_cal

            _sw = session.get(World, _seed_world_id)
            if _sw is not None:
                _scal = _seed_resolve_cal(_sw)
                if 0 <= seed_tick < _scal["ticks_per_day"]:
                    time_label = _seed_phase_at(_scal, seed_tick)
        snap["world_clock"] = {
            "day": seed_day,
            "tick": seed_tick,
            "time_of_day": time_label,
            "location": loc_label,
            "chronology_log": [
                {
                    "day": seed_day,
                    "tick": seed_tick,
                    "time": time_label,
                    "location": loc_label,
                    "event": f"Scene begins with {getattr(character, 'name', 'the cast')} at {loc_label}.",
                }
            ],
        }

    return snap


def record_director_decision(
    session: Session,
    chat_id: str,
    decision: DirectorDecisionResult,
) -> Dict[str, Any]:
    """Immediately persist the System 1 Director's instantaneous telemetry on `Chat.state_snapshot`."""
    chat = session.get(Chat, chat_id)
    if not chat:
        return {}

    now_iso = datetime.now(timezone.utc).isoformat()
    snapshot = snapshot_copy(chat.state_snapshot)
    locked = set(snapshot.get("locked_fields") or [])

    if "scene_tension" not in locked and "tension" not in locked:
        snapshot["scene_tension"] = decision.scene_tension
        snapshot["scene_tension_label"] = getattr(decision, "scene_tension_label", "normal")
    # Laya only routes. Tone, mood, expression and pacing are NOT written here:
    # `emotional_tone`, `character_mood` and `character_expression` belong to the
    # Updater (mood / scene-tone gates) and pacing is per-turn routing telemetry
    # carried in `last_director_decision` only, never state and never injected
    # into the actor's prompt (the fate fields below reach the actor only
    # behind the user's explicit fate-check opt-in).
    if "fate" not in locked and "fate_check" not in locked:
        snapshot["is_risky_action_probability"] = decision.is_risky_action_probability
        snapshot["action_difficulty"] = decision.action_difficulty
        snapshot["last_fate_outcome"] = decision.fate_outcome
        snapshot["last_fate_directive"] = decision.fate_directive
        snapshot["matched_skills"] = decision.matched_skills

    # Affinity is Statekeeper-owned: the Updater applies it, and only when the
    # relationship gate fires. Laya is never asked about it.

    snapshot["last_director_decision"] = decision.to_dict()
    snapshot["director_updated_at"] = now_iso

    chat.state_snapshot = snapshot
    chat.updated_at = datetime.now(timezone.utc)
    session.add(chat)
    session.commit()
    return snapshot


def build_state_updater_prompt(
    *,
    character_name: str,
    user_name: str,
    current_location: Optional[str],
    current_time: Optional[str],
    state_snapshot: Dict[str, Any],
    recent_lines: List[str],
    triggered_gates: List[str],
    available_expressions: Optional[List[str]] = None,
    elapsed_ticks: int | None = None,
    bound_mode: bool = False,
    cutaway_mode: bool = False,
    cutaway_character_ids: Optional[List[str]] = None,
    cutaway_location_label: Optional[str] = None,
) -> str:
    """Build a focused JSON-only delta extraction prompt for the `util` model."""
    gates = list(triggered_gates or UPDATER_GATE_KEYS)
    allowed = allowed_updater_fields(gates, state_snapshot.get("director_mode"))
    if allowed is None:
        allowed = set(ALWAYS_ALLOWED_UPDATER_FIELDS)
        for fields in GATE_FIELD_MAP.values():
            allowed.update(fields)
    else:
        allowed = set(allowed)
    if bound_mode:
        allowed -= {"story_location", "story_time", "clock_day_delta", "clock_tick", "chronology_event"}
        if cutaway_mode:
            allowed &= {
                "npc_whereabouts",
                "location_states",
                "weather",
                "consequence_threads",
                "npc_plans",
                "object_operations",
            }
    if cutaway_mode:
        allowed.discard("scene_summary")
        allowed.discard("new_lore")
        allowed.discard("new_memories")

    schema_lines: List[str] = []

    if "character_mood" in allowed:
        schema_lines.append(
            f"  \"character_mood\": \"nuanced current emotional state of {character_name} (use real names, NEVER {{{{user}}}} or {{{{char}}}}; e.g. 'Guarded but curious', 'Playful and teasing') if changed, else null\""
        )
    if "character_expression" in allowed and available_expressions:
        options = ", ".join(f"'{e}'" for e in available_expressions)
        schema_lines.append(
            f'  "character_expression": "the avatar expression that best fits {character_name} right now, '
            f'EXACTLY one of [{options}], or null if unchanged"'
        )
    if "emotional_tone" in allowed:
        schema_lines.append(
            "  \"emotional_tone\": \"nuanced ambient atmosphere/vibe of the scene (e.g. 'Tense, rain-slicked alleyway', 'Lively crowded tavern') if changed, else null\""
        )
    if "relationship_status" in allowed:
        schema_lines.append(
            f'  "relationship_status": "updated current dynamic with {user_name} (replace stale Turn-0 phrasing whenever tone, trust, or conflict shifts, e.g. \'Wary standoff — bargaining under threat\')",\n'
            '  "relationships_update": [{"target_name": "name of person/character", "target_type": "user|character", "status": "updated dynamic", "affinity": 50}],\n'
            '  "affinity_delta": "integer from -2 to 2 for how much the latest beat changed the primary affinity (0 if unchanged)"'
        )
    if "character_outfit" in allowed:
        schema_lines.append(
            f'  "character_outfit": "current clothing/attire of {character_name} if known or changed, else null"'
        )
    if "current_activity" in allowed:
        schema_lines.append(f'  "current_activity": "what {character_name} is currently doing"')
    if "physical_condition" in allowed:
        schema_lines.append(
            f'  "physical_condition": "current physical status, injuries, or fatigue of {character_name} or player if changed, else null"'
        )
    if "inventory_add" in allowed and not bound_mode:
        schema_lines.append(
            '  "inventory_add": ["newly acquired, carried, or explicitly produced key item names"],\n'
            '  "inventory_remove": ["consumed/dropped/given-away item names"]'
        )
    if "object_operations" in allowed:
        schema_lines.append(
            '  "object_operations": [{"action": "inspect|take|drop|give|break|repair|tell|arrive|leave|change_place|open_thread|resolve_thread|set_relationship", "actor_id": "persona or an exact registered character ID", "object_id": "exact current object ID when required", "target_id": "exact registered character ID when required", "thread_id": "exact known thread ID when required", "location_id": "exact adopted place ID when required", "value": "the validated operation-specific record when required"}]'
        )
    if "scene_character_ids" in allowed:
        schema_lines.append(
            '  "scene_character_ids": ["exact IDs of people or agentive entities confirmed physically present in the foreground; never add a nearby or scheduled actor"]'
        )
    if "npc_plans" in allowed:
        schema_lines.append(
            '  "npc_plans": [{"id": "stable plan ID", "actor_id": "registered person or agentive entity ID", "goal": "motivated intention", "location_id": "adopted place ID", "due_day": 1, "due_tick": 600, "action": "visit|meet|give|repair|tell|attempt", "object_id": "optional exact object ID", "target_id": "optional character ID", "thread_id": "optional known thread ID", "status": "pending"}]'
        )
    if "story_time" in allowed and not bound_mode:
        schema_lines.append(
            '  "story_time": "updated time-of-day or date matching the current calendar (do NOT jump phases merely from a figure of speech like \'minutes to midday\'), else null",\n'
            '  "clock_day_delta": "integer days elapsed (0 if same day, 1 if next day, etc.)",\n'
            '  "clock_minutes_delta": "integer minutes elapsed during this beat (e.g. 5, 15, 45; 0 if instant)",\n'
            '  "chronology_event": "1 concise sentence logging any canon timeline milestone or time transition, else null"'
        )
    elif "clock_minutes_delta" in allowed:
        schema_lines.append(
            '  "clock_minutes_delta": "integer minutes elapsed during this beat (e.g. 3, 10, 30; 0 if instant)"'
        )
    if "scene_extras" in allowed:
        schema_lines.append(
            '  "scene_extras": [{"name": "ephemeral bystander/extra in THIS scene only", "role": "e.g. Startled Merchant / Mailman", "vibe": "short impression"}]'
        )
    if "consequence_threads" in allowed:
        schema_lines.append(
            '  "consequence_threads": [{"id": "short_snake_id", "summary": "1 sentence consequence or rumor created/evolved (REUSE the exact existing id when updating a clue, roll failure, or discovery — NEVER invent a new id for the same fact)", "scope": "local|faction|world", "location": "where it happened", "witnesses": ["ONLY names physically present when this happened"], "status": "active|escalating|resolved", "due_day": "optional integer day if time-limited", "due_tick": "optional integer minute-tick of day when deadline expires", "deadline_label": "optional short label e.g. Lien doubles at 15:00"}]'
        )
    if "factions" in allowed:
        schema_lines.append(
            '  "factions": [{"name": "Faction or Authority Name (e.g. City Watch, Guild)", "standing_delta": "integer -20..20", "heat_delta": "integer -20..20", "note": "short reason if changed"}]'
        )
    if "lens_state" in allowed:
        schema_lines.append(
            '  "lens_state": {"interface_sandbox": {"active_effects": ["optional active command/mechanic states"]}, "ttrpg_mechanics": {"threat_level": "calm|tense|danger", "last_check": "optional"}, "dating_affinity": {"vibe_note": "optional"}}'
        )
    if "story_location" in allowed:
        schema_lines.append(
            '  "story_location": "updated specific room/building/place if the prose moved somewhere different (NEVER leave an old location frozen when characters are clearly in a tavern, room, street, etc.), else null"'
        )
    if "location_states" in allowed:
        schema_lines.append(
            '  "location_states": {"Location Name": {"status": "short condition e.g. Damaged / Closed / Crowded", "summary": "1 sentence on what changed at this location"}}'
        )
    if "npc_whereabouts" in allowed:
        schema_lines.append(
            '  "npc_whereabouts": {"Character Name": {"location": "where they moved/went", "activity": "what they are doing there"}}'
        )
    if "npc_schedule_overrides" in allowed:
        schema_lines.append(
            '  "npc_schedule_overrides": {"Character Name": [{"phase": "Morning|Afternoon|Evening|Night", "location_name": "new routine location", "activity": "new recurring activity", "reason": "why their daily routine changed (only for lasting shifts)"}]}'
        )
    if "world_flags" in allowed:
        schema_lines.append(
            '  "world_flags": [{"key": "short_snake_key", "summary": "1 concise sentence describing a lasting consequence or major world change", "scope": "timeline|world"}]'
        )
    if "weather" in allowed:
        schema_lines.append('  "weather": "updated weather or environmental conditions if changed, else null"')
    if "character_skills_add" in allowed:
        schema_lines.append(
            f'  "character_skills_add": ["any newly demonstrated skill or ability of {character_name}"]'
        )
    if "user_skills_add" in allowed:
        schema_lines.append(f'  "user_skills_add": ["any newly demonstrated skill or ability of {user_name}"]')
    if "new_memories" in allowed:
        schema_lines.append(
            '  "new_memories": ["1-3 concise single-sentence durable facts worth remembering long-term"]'
        )
    if "new_lore" in allowed:
        schema_lines.append(
            '  "new_lore": [{"keys": ["keyword1", "keyword2"], "category": "location|faction|item|lore", "content": "1-2 sentence factual world-building entry"}]'
        )
    if "quests_and_goals" in allowed:
        schema_lines.append(
            '  "quests_and_goals": ["active narrative objectives, promises, or goals formed or progressed in this scene"]'
        )
    if "social_status" in allowed:
        schema_lines.append(
            '  "social_status": "reputation, faction standing, or public social status changes if changed, else null"'
        )

    if not cutaway_mode:
        schema_lines.append('  "scene_summary": "1-2 sentence factual summary of the current foreground scene"')

    schema_block = "{\n" + ",\n".join(schema_lines) + "\n}"

    # Name the gates that fired. The field restriction is structural — an
    # unfired gate's field is not in the schema above — but saying WHICH
    # situation triggered the extraction is the prompt half: the model is
    # told "the mood shifted and the clock advanced", not just handed a
    # narrow set of keys with no reason.
    fired_note = ""
    if triggered_gates:
        labels = [GATE_LABELS.get(g, g) for g in triggered_gates]
        fired_note = (
            "\nThe Director detected that these changed in this turn: "
            + ", ".join(labels)
            + ". Update only what those changes imply, and leave every other "
            "field alone. A field is not listed because it did not change."
        )

    statekeeper_catalog = (
        state_snapshot.get("_statekeeper_catalog")
        if isinstance(state_snapshot.get("_statekeeper_catalog"), dict)
        else {}
    )
    current_state_summary = {
        "world_clock": state_snapshot.get("world_clock") or {},
        "story_location": current_location,
        "story_time": current_time,
        "weather": state_snapshot.get("weather"),
        "scene_character_ids": state_snapshot.get("scene_character_ids") or [],
        "objects": state_snapshot.get("objects") or [],
        "npc_plans": state_snapshot.get("npc_plans") or [],
        "registered_actors": statekeeper_catalog.get("actors") or [],
        "registered_places": statekeeper_catalog.get("places") or [],
        "emotional_tone": state_snapshot.get("emotional_tone"),
        "character_mood": state_snapshot.get("character_mood"),
        "current_activity": state_snapshot.get("current_activity"),
        "character_outfit": state_snapshot.get("character_outfit"),
        "physical_condition": state_snapshot.get("physical_condition"),
        "relationship_status": state_snapshot.get("relationship_status"),
        "relationships": state_snapshot.get("relationships") or [],
        "character_affinity": state_snapshot.get("character_affinity", 50),
        "character_skills": state_snapshot.get("character_skills") or [],
        "user_skills": state_snapshot.get("user_skills") or [],
        "inventory": state_snapshot.get("inventory") or [],
        "quests_and_goals": state_snapshot.get("quests_and_goals") or [],
        "social_status": state_snapshot.get("social_status"),
        "scene_summary": state_snapshot.get("scene_summary"),
    }

    bound_note = ""
    if bound_mode:
        bound_note = (
            "\nThis output is bound to one already-written passage. Do not change the persona's location, "
            "inventory, clock phase, day, or tick by returning display strings. The reducer owns those facts. "
            f"The reply already charged {max(0, elapsed_ticks or 0)} ticks; any clock_minutes_delta is a total estimate, "
            "and only time beyond that amount can be advanced. Use exact registered IDs for every physical effect."
        )
    if cutaway_mode:
        bound_note += (
            "\nThis is a private Meanwhile. The persona is absent. Use only the attending actor IDs "
            f"{cutaway_character_ids or []} at {cutaway_location_label or 'the selected place'}. "
            "Never change foreground company, mood, inventory, skills, weather, location, or scene summary. "
            "Only propose validated off-screen whereabouts, local place conditions, plans, consequences, "
            "and physical operations for those attending actors. Do not disclose hidden details beyond them."
        )

    return (
        "You are the World Vault Statekeeper (Updater). Read the current state and the recent "
        "conversation transcript, then extract ONLY factual updates that occurred.\n" + fired_note + bound_note + "\n"
        "Respond with ONLY a valid JSON object matching this exact schema (no markdown fences, no commentary):\n"
        f"{schema_block}\n\n"
        f"Current State:\n{json.dumps(current_state_summary, ensure_ascii=False)}\n\n"
        "Recent Conversation:\n" + "\n".join(recent_lines)
    )


def _resolve_updater_agent_prompt(
    session: Session,
    *,
    char_name: str,
    user_name: str,
    chat: Any,
    triggered_gates: Optional[List[str]] = None,
) -> tuple[str, Dict[str, Any]]:
    """Resolve the Statekeeper's system prompt and sampling from its agent profile.

    The `updater` agent row (and any of its prompt variants) used to be
    decorative: the Statekeeper's system prompt was a hardcoded string, so
    editing the agent in the LLM Studio changed nothing about how the state
    extraction actually ran. Every other agent type is variant-driven, and the
    Updater is the one that was not.

    Resolution order:

    1. a variant SCOPED to one of the fired gates (and/or to the model that
       will answer) — the most specific match wins;
    2. the agent's active variant;
    3. the profile's own template;
    4. the hardcoded prompt.

    `require_enabled=False` because a disabled Statekeeper should fall back
    to the built-in prompt rather than stop extracting state altogether.

    A scoped variant is a deliberate statement that the prompt is FOR that
    situation, so it is applied automatically — the scope IS its activation.
    The field restriction was already structural — an unfired gate's field is
    absent from the schema it is shown, and anything smuggled in is dropped
    on the way back — and this is the prompt half of the same idea.

    The "output valid JSON only" instruction is NOT part of the agent's
    template. It is the one requirement of the Statekeeper that a prompt
    rewrite must not be able to break, so it is appended after the agent's own
    text.
    """
    fallback = "You are a precise JSON-only roleplay state extractor. Output valid JSON only."

    gates = [g for g in (triggered_gates or []) if g]
    try:
        from services.agent_variants import ResolvedAgent, resolve_agent, scoped_variants
        from services.chat_utils import render_agent_template
        from core.entities import AgentProfile

        model_scopes: Optional[set[str]] = None
        try:
            from services.llm_config import model_scopes_for_kind

            model_scopes = model_scopes_for_kind("state_updater", None, session)
        except Exception:
            model_scopes = None

        resolved = None
        if gates or model_scopes:
            # The variants that apply here, most specific first: scoped to
            # both the model and the gate, then either, then unscoped.
            applicable = scoped_variants(
                session,
                "updater",
                model_scopes=model_scopes,
                gate_scopes=gates,
            )
            # Only a SCOPED variant is auto-applied. An unscoped one is the
            # agent's generic default, and picking it here would bypass the
            # "active variant" rule the rest of the system follows.
            scoped_only = [
                v
                for v in applicable
                if (getattr(v, "model_scope", None) or "").strip() or (getattr(v, "gate_scope", None) or "").strip()
            ]
            if scoped_only:
                profile = session.get(AgentProfile, scoped_only[0].agent_id)
                if profile is not None:
                    resolved = ResolvedAgent(profile=profile, variant=scoped_only[0])

        if resolved is None:
            resolved = resolve_agent(
                session,
                "updater",
                require_enabled=False,
                model_scopes=model_scopes,
                gate_scopes=gates or None,
            )
    except Exception as exc:
        logger.warning("updater_agent_resolution_failed", error=str(exc))
        return fallback, {}

    if resolved is None:
        return fallback, {}

    template = resolved.prompt_template
    if not template:
        return fallback, {}

    rendered = render_agent_template(
        template,
        character_name=char_name,
        user_name=user_name,
        story_location=getattr(chat, "story_location", "") or "",
        story_time=getattr(chat, "story_time", "") or "",
    )

    # The prompt names what shifted. The schema below already restricts the
    # fields; saying it in words is the other half.
    gate_note = ""
    if gates:
        from services.decision_schema import GATE_LABELS

        labels = [GATE_LABELS.get(g, g) for g in gates]
        gate_note = (
            "\nThe Director detected that these changed in this turn: "
            + ", ".join(labels)
            + ". Update only what those changes imply, and leave every other "
            "field alone."
        )

    return f"{rendered.strip()}{gate_note}\n\nOutput valid JSON only.", resolved.sampler_overrides()


def _capture_statekeeper_binding(session, owner, *, commit_id, play_origin, branch_id, allowed_kinds):
    """Keep a delayed extractor on the exact turn that produced its prompt."""
    from services import timeline_service as ts
    from services.play_guard import capture_origin, matches_origin

    timeline = (
        ts.timeline_for_chat(session, owner) if isinstance(owner, Chat) else ts.timeline_for_story(session, owner)
    )
    if timeline is None:
        return (commit_id, None, None) if play_origin is None else (None, None, None)
    head = ts.head_commit(session, timeline)
    if head is None:
        return None, None, None
    if commit_id is None:
        if head.kind not in allowed_kinds:
            return None, None, None
        commit_id = head.id
    if head.id != commit_id or head.kind not in allowed_kinds:
        return None, None, None
    branch = branch_id or getattr(owner, "active_branch_id", None)
    if play_origin is None:
        play_origin = capture_origin(session, owner, branch)
    if (
        play_origin is None
        or play_origin.get("timeline_id") != timeline.id
        or play_origin.get("head_commit_id") != commit_id
        or play_origin.get("branch_id") != branch
        or not matches_origin(session, play_origin)
    ):
        return None, None, None
    return commit_id, play_origin, timeline


def _statekeeper_cutaway_scope(
    session, owner, *, commit_id, timeline, requested, legacy_names=None, legacy_location=None
):
    """Resolve meanwhile participants from the bound server-stamped passage."""
    if timeline is None:
        return bool(requested), [], None, list(legacy_names or []), legacy_location, True
    commit = session.get(TimelineCommit, commit_id) if commit_id else None
    if commit is None or commit.timeline_id != timeline.id:
        return False, [], None, [], None, False
    if isinstance(owner, Chat):
        source = session.get(Message, commit.message_id) if commit.message_id else None
        metadata = source.message_metadata if source and isinstance(source.message_metadata, dict) else {}
    else:
        from core.entities import StoryBeat

        source = session.get(StoryBeat, commit.beat_id) if commit.beat_id else None
        metadata = source.extra if source and isinstance(source.extra, dict) else {}
    cutaway = bool(metadata.get("is_cutaway") or metadata.get("visibility") == "offscreen_cutaway")
    if requested and not cutaway or cutaway and source is None:
        return cutaway, [], None, [], None, False
    if not cutaway:
        return False, [], None, [], None, True

    from services import timeline_service as ts
    from services.world_architect.additions import scene_catalog

    moment = ts.resolve_moment(session, timeline)
    if not isinstance(moment.get("snapshot"), dict):
        return True, [], None, [], None, False
    catalog = scene_catalog(session, timeline.world_id, moment["snapshot"])
    raw_ids = metadata.get("cutaway_character_ids")
    if not isinstance(raw_ids, list) or any(not isinstance(value, str) for value in raw_ids):
        return True, [], None, [], None, False
    character_ids: list[str] = []
    for actor_id in raw_ids:
        actor = catalog.get("characters", {}).get(actor_id)
        if actor is None or getattr(actor, "presence_kind", None) not in (None, "person", "entity"):
            return True, [], None, [], None, False
        if actor_id not in character_ids:
            character_ids.append(actor_id)
    raw_location_id = metadata.get("cutaway_location_id")
    location_id = raw_location_id if isinstance(raw_location_id, str) else None
    if raw_location_id and location_id not in catalog.get("locations", {}):
        return True, [], None, [], None, False
    location_label = catalog["locations"][location_id].name if location_id else None
    names = [catalog["characters"][actor_id].name for actor_id in character_ids]
    return True, character_ids, location_id, names, location_label, True


def _statekeeper_prompt_snapshot(
    session, owner, timeline, *, character_id, cutaway_ids, cutaway_location_id, cutaway_location_label, cutaway
):
    raw = snapshot_copy(getattr(owner, "state_snapshot", None))
    if timeline is None:
        return raw

    from services import timeline_service as ts
    from services.world_architect.additions import scene_catalog
    from services.world_knowledge import allows, thread_audience, visible_snapshot

    moment = ts.resolve_moment(session, timeline)
    if not isinstance(moment.get("snapshot"), dict):
        return {}
    raw = snapshot_copy(moment["snapshot"])
    catalog = scene_catalog(session, timeline.world_id, raw)
    if cutaway:
        if cutaway_location_id:
            raw_clock = dict(raw.get("world_clock") or {})
            raw_clock.update(location_id=cutaway_location_id, location=cutaway_location_label)
            raw["world_clock"] = raw_clock
        raw["scene_character_ids"] = list(cutaway_ids)
        views = [visible_snapshot(raw, viewer=f"character:{actor_id}", catalog=catalog) for actor_id in cutaway_ids]
        if views:
            safe = copy.deepcopy(views[0])
            for key in list(safe):
                if any(view.get(key) != safe[key] for view in views[1:]):
                    safe.pop(key, None)
        else:
            wc = raw.get("world_clock") or {}
            safe = {"world_clock": {key: wc[key] for key in ("day", "tick", "time_of_day") if key in wc}}
        safe["world_clock"] = {
            key: value for key, value in (raw.get("world_clock") or {}).items() if key in ("day", "tick", "time_of_day")
        }
        if cutaway_location_id:
            safe["world_clock"].update(location_id=cutaway_location_id, location=cutaway_location_label)
        safe["scene_character_ids"] = list(cutaway_ids)
        safe["objects"] = [
            item
            for item in raw.get("objects", [])
            if isinstance(item, dict)
            and (
                item.get("holder") == f"location:{cutaway_location_id}"
                or any(item.get("holder") == f"character:{actor_id}" for actor_id in cutaway_ids)
            )
        ]
        safe["npc_plans"] = [
            plan
            for plan in raw.get("npc_plans", [])
            if isinstance(plan, dict) and len(cutaway_ids) == 1 and plan.get("actor_id") == cutaway_ids[0]
        ]
        safe["consequence_threads"] = [
            thread
            for thread in raw.get("consequence_threads", [])
            if isinstance(thread, dict)
            and cutaway_ids
            and all(allows(thread_audience(thread, catalog), f"character:{actor_id}") for actor_id in cutaway_ids)
        ]
        for field in (
            "weather",
            "character_mood",
            "character_expression",
            "current_activity",
            "character_outfit",
            "physical_condition",
            "emotional_tone",
            "relationship_status",
            "scene_summary",
            "inventory",
            "user_skills",
        ):
            safe.pop(field, None)
        actor_rows = [{"id": actor_id, "name": catalog["characters"][actor_id].name} for actor_id in cutaway_ids]
        place_rows = [{"id": cutaway_location_id, "name": cutaway_location_label}] if cutaway_location_id else []
    else:
        safe = visible_snapshot(raw, viewer="persona", catalog=catalog)
        current_location_id = (raw.get("world_clock") or {}).get("location_id")
        place_ids = {current_location_id} if current_location_id in catalog.get("locations", {}) else set()
        for edge in (catalog.get("edges") or {}).values():
            if (
                getattr(edge, "source_entity_type", None) == "location"
                and edge.source_entity_id == current_location_id
                and getattr(edge, "target_entity_type", None) == "location"
                and edge.target_entity_id in catalog.get("locations", {})
            ):
                place_ids.add(edge.target_entity_id)
        actor_ids = list(dict.fromkeys([*(raw.get("scene_character_ids") or []), character_id]))
        actor_rows = [
            {"id": actor_id, "name": catalog["characters"][actor_id].name}
            for actor_id in actor_ids
            if actor_id in catalog.get("characters", {})
            and getattr(catalog["characters"][actor_id], "presence_kind", None) in (None, "person", "entity")
            and getattr(catalog["characters"][actor_id], "binding_scope", None) != "user"
        ]
        place_rows = [{"id": location_id, "name": catalog["locations"][location_id].name} for location_id in place_ids]
    safe["_statekeeper_catalog"] = {"actors": actor_rows, "places": place_rows}
    return safe


def _updater_read_phase(
    session: Session,
    chat_id: str,
    character_id: Optional[str],
    branch_id: Optional[str],
    *,
    commit_id: str | None = None,
    play_origin: dict | None = None,
    cutaway_mode: bool = False,
    cutaway_character_ids: Optional[List[str]] = None,
    cutaway_location_label: Optional[str] = None,
):
    """Sync read phase of `enqueue_state_updater_if_needed` (runs via run_db).

    Returns `(chat, character, char_name, user_name, recent_lines)` or `None`
    when there is nothing to enqueue for (no chat / no messages / no lines).
    """
    chat = session.get(Chat, chat_id)
    if not chat:
        return None

    character = session.get(Character, character_id) if character_id else None
    char_name = character.name if character else "Character"
    user_name = chat.persona_name or "User"

    thread = thread_scope(resolve_effective_branch(session, chat_id, branch_id))
    recent_msgs = list(
        session.exec(
            select(Message).where(Message.chat_id == chat_id, thread).order_by(Message.created_at.desc()).limit(10)
        ).all()
    )
    if play_origin is not None:
        from services import timeline_service as ts
        from services.play_guard import matches_origin

        if not matches_origin(session, play_origin):
            return None
        bound_id = commit_id or play_origin.get("head_commit_id")
        source_commit = session.get(TimelineCommit, bound_id) if bound_id else None
        source_timeline = session.get(Timeline, source_commit.timeline_id) if source_commit is not None else None
        source_head = ts.head_commit(session, source_timeline) if source_timeline is not None else None
        if (
            source_commit is None
            or source_timeline is None
            or source_head is None
            or source_commit.timeline_id != play_origin.get("timeline_id")
            or source_commit.id != play_origin.get("head_commit_id")
            or source_commit.id != source_head.id
        ):
            return None
        source_message = session.get(Message, source_commit.message_id) if source_commit.message_id else None
        if source_message is None:
            return None
        source_meta = source_message.message_metadata if isinstance(source_message.message_metadata, dict) else {}
        if (
            source_meta.get("needs_review")
            or source_meta.get("rejected")
            or source_meta.get("world_disposition") in ("superseded", "needs_review")
        ):
            return None
        cutaway_mode = bool(source_meta.get("is_cutaway") or source_meta.get("visibility") == "offscreen_cutaway")
        upper = (source_message.created_at, source_message.id)
        recent_msgs = [msg for msg in recent_msgs if (msg.created_at, msg.id) <= upper]
        if all(msg.id != source_message.id for msg in recent_msgs):
            recent_msgs.append(source_message)
        if cutaway_mode:
            recent_msgs = [source_message]
        else:
            from services.world_knowledge import visible_messages

            recent_msgs = visible_messages(recent_msgs, viewer="persona")
    if play_origin is None:
        if cutaway_mode:
            # A legacy unbound cutaway has no source token to establish which
            # private passage or attendees the extractor is allowed to use.
            return None
        from services.world_knowledge import visible_messages

        recent_msgs = visible_messages(recent_msgs, viewer="persona")
    if not recent_msgs:
        return None

    recent_lines: List[str] = []
    for msg in reversed(recent_msgs):
        if msg.role == MessageRole.SYSTEM:
            continue
        if getattr(msg, "kind", None) in (MessageKind.CHAPTER_DIVIDER, MessageKind.CHAPTER_DIVIDER.value):
            continue
        meta = msg.message_metadata if isinstance(getattr(msg, "message_metadata", None), dict) else {}
        content = (msg.content or "").strip()
        if not content:
            continue
        if meta.get("is_cutaway") or meta.get("visibility") == "offscreen_cutaway":
            cut_loc = cutaway_location_label or "elsewhere"
            attendees = ", ".join(cutaway_character_ids or []) or "no identified attendees"
            recent_lines.append(
                f"[PRIVATE OFF-SCREEN CUTAWAY at {cut_loc}; attendees={attendees}; the persona is absent]: {content}"
            )
            continue
        speaker = user_name if msg.role == MessageRole.USER else char_name
        recent_lines.append(f"{speaker}: {content}")

    if not recent_lines:
        return None
    return chat, character, char_name, user_name, recent_lines


async def enqueue_state_updater_if_needed(
    session: Session,
    *,
    chat_id: str,
    character_id: Optional[str],
    decision: DirectorDecisionResult,
    job_service: Any,
    force: bool = False,
    pending_chain: Optional[Dict[str, Any]] = None,
    branch_id: Optional[str] = None,
    cutaway_mode: bool = False,
    cutaway_character_names: Optional[List[str]] = None,
    cutaway_location_label: Optional[str] = None,
    commit_id: Optional[str] = None,
    play_origin: dict | None = None,
    elapsed_ticks: int | None = None,
) -> Optional[str]:
    """Enqueue a background `state_updater` LLM job bound to its source moment."""
    from infrastructure.db_executor import run_db

    chat = session.get(Chat, chat_id)
    if chat is None:
        return None
    _commit_id, play_origin, timeline = _capture_statekeeper_binding(
        session,
        chat,
        commit_id=commit_id,
        play_origin=play_origin,
        branch_id=branch_id,
        allowed_kinds=("chat_turn", "prose_beat", "cutaway_beat"),
    )
    if getattr(chat, "timeline_id", None) and _commit_id is None:
        return None
    cutaway_mode, cutaway_ids, cutaway_location_id, cutaway_names, cutaway_label, scope_ok = _statekeeper_cutaway_scope(
        session,
        chat,
        commit_id=_commit_id,
        timeline=timeline,
        requested=cutaway_mode,
        legacy_names=cutaway_character_names,
        legacy_location=cutaway_location_label,
    )
    if not scope_ok:
        return None
    if cutaway_mode:
        force = True
        pending_chain = None
        cutaway_character_names = cutaway_names
        cutaway_location_label = cutaway_label
    elif not force and not decision.should_run_updater:
        return None

    from functools import partial

    read = await run_db(
        partial(
            _updater_read_phase,
            session,
            chat_id,
            character_id,
            branch_id,
            commit_id=_commit_id,
            play_origin=play_origin,
            cutaway_mode=cutaway_mode,
            cutaway_character_ids=cutaway_ids,
            cutaway_location_label=cutaway_location_label,
        )
    )
    if read is None:
        return None
    chat, character, char_name, user_name, recent_lines = read
    if timeline is not None:
        from services import timeline_service as _ts_prompt
        from services.world_architect.additions import scene_catalog

        _prompt_moment = _ts_prompt.resolve_moment(session, timeline)
        if not isinstance(_prompt_moment.get("snapshot"), dict):
            return None
        _prompt_catalog = scene_catalog(session, timeline.world_id, _prompt_moment["snapshot"])
        _prompt_character_id = character_id or chat.character_id
        if cutaway_mode:
            char_name = cutaway_character_names[0] if cutaway_character_names else "Off-screen cast"
            character = None
        elif _prompt_character_id:
            _prompt_character = _prompt_catalog.get("characters", {}).get(_prompt_character_id)
            if _prompt_character is None:
                return None
            if (
                getattr(_prompt_character, "presence_kind", None) not in (None, "person", "entity")
                or getattr(_prompt_character, "binding_scope", None) == "user"
            ):
                character = None
                char_name = "Character"
            else:
                character = _prompt_character
                char_name = _prompt_character.name
    state_snapshot = _statekeeper_prompt_snapshot(
        session,
        chat,
        timeline,
        character_id=character_id,
        cutaway_ids=cutaway_ids,
        cutaway_location_id=cutaway_location_id,
        cutaway_location_label=cutaway_location_label,
        cutaway=cutaway_mode,
    )
    clock = coerce_dict(state_snapshot.get("world_clock"))
    current_location = cutaway_location_label if cutaway_mode else clock.get("location") or chat.story_location
    current_time = clock.get("time_of_day") or chat.story_time
    triggered = list(decision.triggered_gates) if decision.triggered_gates else list(UPDATER_GATE_KEYS)
    prompt = build_state_updater_prompt(
        character_name=char_name,
        user_name=user_name,
        current_location=current_location,
        current_time=current_time,
        state_snapshot=state_snapshot,
        recent_lines=recent_lines,
        triggered_gates=triggered,
        available_expressions=list((getattr(character, "expressions", None) or {}).keys()) if character else None,
        elapsed_ticks=elapsed_ticks,
        bound_mode=play_origin is not None,
        cutaway_mode=cutaway_mode,
        cutaway_character_ids=cutaway_ids,
        cutaway_location_label=cutaway_location_label,
    )

    prompt_chat = copy.copy(chat)
    prompt_chat.story_location = current_location
    prompt_chat.story_time = current_time
    system_prompt, samplers = _resolve_updater_agent_prompt(
        session,
        char_name=char_name,
        user_name=user_name,
        chat=prompt_chat,
        triggered_gates=triggered,
    )

    from services.llm_workflow import build_llm_workflow

    workflow, metadata = build_llm_workflow(
        messages=[
            {
                "role": "system",
                "content": system_prompt,
            },
            {"role": "user", "content": prompt},
        ],
        type_="state_updater",
        chat_id=chat_id,
        character_id=character_id,
        workspace="chat",
        source="state_updater",
        model=None,
        session=session,
        # Sampling travels in `samplers`, not as loose kwargs. `build_llm_workflow`
        # has a closed keyword-only signature with no `temperature` /
        # `max_output_tokens` parameters, and passing them directly raised a
        # TypeError that escaped this function (the `try` below only wraps the
        # enqueue, not the build) and was then swallowed at DEBUG level by the
        # post-turn hook in `job_processing.py` — so the Statekeeper silently
        # never ran, and with it neither memory extraction nor turn chaining.
        #
        # The extraction settings win over the agent's own sampling: a
        # Statekeeper that runs at a creative temperature produces prose where
        # the schema wants JSON. Keep the established extractor token ceiling;
        # agent overrides fill in the remaining sampling settings.
        samplers={
            **samplers,
            "temperature": 0.2,
            "max_output_tokens": 600,
        },
        background=True,
        response_format=STATE_UPDATER_SCHEMA,
        extra_metadata={
            "commit_id": _commit_id,
            "triggered_gates": triggered,
            **({"play_origin": play_origin} if play_origin is not None else {}),
            **({"elapsed_ticks": elapsed_ticks} if elapsed_ticks is not None else {}),
            **({"cutaway_mode": True} if cutaway_mode else {}),
            **({"cutaway_character_ids": list(cutaway_ids)} if cutaway_mode else {}),
            **({"cutaway_location_id": cutaway_location_id} if cutaway_mode and cutaway_location_id else {}),
            **({"cutaway_character_names": list(cutaway_character_names)} if cutaway_character_names else {}),
            **({"cutaway_location_label": cutaway_location_label} if cutaway_location_label else {}),
            **({"pending_chain": pending_chain} if pending_chain else {}),
        },
    )

    try:
        if play_origin is not None:
            from services.play_guard import matches_origin

            if not matches_origin(session, play_origin):
                return None
        job = await job_service.create_job(task_type="llm", workflow=workflow, metadata=metadata)
        from services.job_queue import queue_manager

        await queue_manager.enqueue(job.id, task_type="llm")
        logger.info(
            "state_updater_enqueued",
            chat_id=chat_id,
            job_id=job.id,
            triggered_gates=triggered,
        )
        return job.id
    except Exception as exc:
        logger.warning("state_updater_enqueue_failed", chat_id=chat_id, error=str(exc))
        return None


def parse_updater_json(raw_text: str) -> Dict[str, Any]:
    """Parse JSON object from the Statekeeper LLM completion."""
    if not raw_text:
        return {}
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        brace_start = cleaned.find("{")
        brace_end = cleaned.rfind("}")
        if brace_start != -1 and brace_end > brace_start:
            cleaned = cleaned[brace_start : brace_end + 1]
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        logger.warning("state_updater_json_parse_failed", preview=raw_text[:120])
        return {}


def apply_updater_result(
    session: Session,
    *,
    chat_id: str,
    character_id: Optional[str],
    raw_text: str,
    triggered_gates: Optional[List[str]] = None,
    commit_id: Optional[str] = None,
    cutaway_mode: bool = False,
    cutaway_character_names: Optional[List[str]] = None,
    cutaway_location_label: Optional[str] = None,
    play_origin: dict | None = None,
    elapsed_ticks: int | None = None,
) -> Dict[str, Any]:
    """Apply the Statekeeper's deltas, rolling the session back if anything raises.

    This runs on the JOB RUNNER's session (`job_processing` passes
    `job_service.session`), which stays alive for the rest of the job — and the
    caller's failure handler reuses it to write the FAILED row. A raise part-way
    through used to leave half-applied `add`/`flush` state on that session, so
    the failure write itself could hit `PendingRollbackError`. The inner function
    is unchanged; this wrapper only owns the rollback.

    NOT atomic. `_apply_updater_result` commits internally (the lore write and
    the final snapshot), so a raise after one of those commits leaves it
    applied; and because the session is shared, rolling back here also discards
    anything else the caller had pending. What this guarantees is narrower and
    is what the failure path needs: the session is usable again.
    """
    try:
        return _apply_updater_result(
            session,
            chat_id=chat_id,
            character_id=character_id,
            raw_text=raw_text,
            triggered_gates=triggered_gates,
            commit_id=commit_id,
            cutaway_mode=cutaway_mode,
            cutaway_character_names=cutaway_character_names,
            cutaway_location_label=cutaway_location_label,
            play_origin=play_origin,
            elapsed_ticks=elapsed_ticks,
        )
    except Exception:
        try:
            session.rollback()
        except Exception:
            pass
        raise


_JOURNAL_CONSEQUENTIAL_KEYS = (
    "chronology_event",
    "inventory_add",
    "inventory_remove",
    "physical_condition",
    "quests_and_goals",
    "social_status",
)


def record_consequence_journal(
    session,
    chat,
    deltas: Dict[str, Any],
    snapshot: Dict[str, Any],
    *,
    transactional: bool = False,
) -> str | None:
    """Append one turn's consequential deltas to the world's Canon Chronicle.

    The statekeeper's deltas otherwise only overwrite `state_snapshot` — the
    history of what changed is lost. This journals the consequential keys
    (events, inventory, condition, goals, standing) as one dated lorebook
    entry per turn in the same Canon Chronicle book Commit-to-Canon uses.
    Ephemeral keys (mood, outfit, expression, tone) are never journalled, and
    `new_lore` keeps its own write path. Returns the new entry's id, or None
    when nothing was journalled (disabled, no consequential keys, or failure).
    Never raises: the caller must not lose the turn to a journal failure.
    """
    nested = None
    try:
        if not coerce_dict(chat.state_snapshot).get("consequence_journal_enabled", True):
            return None
        present = {key: deltas.get(key) for key in _JOURNAL_CONSEQUENTIAL_KEYS if deltas.get(key)}
        if not present:
            return None
        from services.world_onboarding_service import ensure_canon_book
        from services.world_ownership import resolve_world_or_bucket

        world_id = chat.world_id
        if not world_id and chat.character_id:
            character = session.get(Character, chat.character_id)
            world_id = character.world_id if character else None
        world_id = resolve_world_or_bucket(session, world_id)
        world = session.get(World, world_id)
        if world is None:
            return None
        if transactional:
            canon_book = session.exec(
                select(Lorebook).where(
                    Lorebook.world_id == world.id,
                    Lorebook.name == f"{world.name} — Canon Chronicle",
                )
            ).first()
            if canon_book is None:
                return None
        else:
            canon_book = ensure_canon_book(session, world)

        clock = snapshot.get("world_clock") if isinstance(snapshot.get("world_clock"), dict) else {}
        day = clock.get("day")
        place = (chat.story_location or "Unknown place").strip()
        lines = [f"Day {day} — {place}" if day else place]
        if present.get("chronology_event"):
            lines.append(f"Event: {present['chronology_event']}")
        if present.get("inventory_add"):
            lines.append(f"Gained: {', '.join(str(i) for i in present['inventory_add'])}")
        if present.get("inventory_remove"):
            lines.append(f"Lost: {', '.join(str(i) for i in present['inventory_remove'])}")
        if present.get("physical_condition"):
            lines.append(f"Condition: {present['physical_condition']}")
        if present.get("social_status"):
            lines.append(f"Standing: {present['social_status']}")
        if present.get("quests_and_goals"):
            lines.append(f"Goals: {'; '.join(str(q) for q in present['quests_and_goals'])}")

        character_name = None
        if chat.character_id:
            character = session.get(Character, chat.character_id)
            character_name = character.name if character else None
        user_name = (chat.persona_name or "Traveler").strip() or "Traveler"
        from services.chat_utils import substitute_tavern_vars

        content_text = substitute_tavern_vars(
            "\n".join(lines),
            char=character_name or "Character",
            user=user_name,
        )
        keys = [k for k in [character_name, f"Day {day}" if day else None, place.lower()[:30]] if k]
        tags = ["consequence-journal", "scope:timeline"]
        if getattr(chat, "timeline_id", None):
            tags.append(f"timeline:{chat.timeline_id}")
        from services.timeline_service import current_head_seq

        _tl_id = getattr(chat, "timeline_id", None)
        _tl_seq = current_head_seq(session, _tl_id)
        now = datetime.now(timezone.utc)
        if transactional:
            nested = session.begin_nested()
        entry = LorebookEntry(
            lorebook_id=canon_book.id,
            keys=keys,
            content=content_text,
            category="canon",
            tags=tags,
            enabled=True,
            always_on=False,
            timeline_id=_tl_id,
            commit_seq=_tl_seq,
            created_at=now,
            updated_at=now,
        )
        session.add(entry)
        session.flush()
        if transactional:
            nested.commit()
        else:
            session.commit()
        return entry.id
    except Exception as exc:
        try:
            if nested is not None:
                nested.rollback()
            else:
                session.rollback()
        except Exception:
            pass
        logger.warning("consequence_journal_failed", chat_id=getattr(chat, "id", None), error=str(exc))
        return None


def _apply_updater_result(
    session: Session,
    *,
    chat_id: str,
    character_id: Optional[str],
    raw_text: str,
    triggered_gates: Optional[List[str]] = None,
    commit_id: Optional[str] = None,
    cutaway_mode: bool = False,
    cutaway_character_names: Optional[List[str]] = None,
    cutaway_location_label: Optional[str] = None,
    play_origin: dict | None = None,
    elapsed_ticks: int | None = None,
) -> Dict[str, Any]:
    """Apply parsed Statekeeper JSON deltas to `Chat`, `CharacterMemory`, and `LorebookEntry`."""
    deltas = parse_updater_json(raw_text)
    chat = session.get(Chat, chat_id)
    if not chat:
        return {"applied": False, "reason": "chat_not_found"}
    if not deltas and play_origin is None:
        return {"applied": False, "reason": "empty_or_invalid_json"}

    now = datetime.now(timezone.utc)
    world_updates: Dict[str, Any] = {}
    applied_fields: List[str] = []
    bound = None
    staged_origin = None
    if play_origin is not None:
        from services.statekeeper_effects import (
            mark_needs_review_for_bound,
            prepare_bound_update,
            seal_superseded_commit,
        )

        bound, rejected = prepare_bound_update(
            session,
            chat,
            parsed_deltas=deltas,
            triggered_gates=triggered_gates,
            commit_id=commit_id,
            play_origin=play_origin,
            elapsed_ticks=elapsed_ticks,
            character_id=character_id,
            cutaway_mode=cutaway_mode,
        )
        if rejected is not None:
            source_commit_id = commit_id or play_origin.get("head_commit_id")
            if rejected.get("world_disposition") == "superseded":
                seal_superseded_commit(session, source_commit_id, chat.timeline_id)
            elif rejected.get("world_disposition") == "needs_review":
                mark_needs_review_for_bound(session, chat, source_commit_id)
            session.flush()
            return rejected
        if bound is None:
            return {"applied": False, "world_disposition": "superseded"}
        if not deltas:
            return {"applied": False, "reason": "empty_or_invalid_json"}
        if (
            bound.snapshot == bound.initial_snapshot
            and not bound.events
            and bound.extra_ticks == 0
            and not bound.deltas
        ):
            if bound.commit.sealed_at is None:
                from services import timeline_service as _ts_noop

                _wc_noop = coerce_dict(bound.initial_snapshot.get("world_clock"))
                _ts_noop.seal_commit(
                    session,
                    bound.commit,
                    snapshot_after=copy.deepcopy(bound.initial_snapshot),
                    clock_day=_wc_noop.get("day") if type(_wc_noop.get("day")) is int else None,
                    clock_phase=_wc_noop.get("time_of_day"),
                    clock_tick=_wc_noop.get("tick") if type(_wc_noop.get("tick")) is int else None,
                    clock_location_id=_wc_noop.get("location_id"),
                    clock_location_label=_wc_noop.get("location"),
                )
            session.flush()
            return {"applied": False, "reason": "no_changes", "play_origin": bound.origin}
        try:
            from services.play_guard import claim_output, play_origin as _play_origin

            claim_output(session, bound.timeline, bound.origin)
            staged_origin = _play_origin(bound.timeline, bound.branch_id)
        except WorldConflict:
            _stale_timeline_id = bound.timeline.id
            session.rollback()
            seal_superseded_commit(session, commit_id or play_origin.get("head_commit_id"), _stale_timeline_id)
            session.flush()
            return {"applied": False, "world_disposition": "superseded"}
        deltas = bound.deltas
        cutaway_mode = bound.cutaway
        cutaway_character_names = [
            bound.catalog["characters"][actor_id].name
            for actor_id in bound.cutaway_character_ids
            if actor_id in bound.catalog.get("characters", {})
        ]
        cutaway_location = bound.catalog.get("locations", {}).get(bound.cutaway_location_id)
        cutaway_location_label = cutaway_location.name if cutaway_location is not None else None
        snapshot = copy.deepcopy(bound.snapshot)
        _bound_clock = coerce_dict(snapshot.get("world_clock"))
        _old_story_time = chat.story_time
        if isinstance(_bound_clock.get("time_of_day"), str):
            chat.story_time = _bound_clock["time_of_day"]
            if chat.story_time != _old_story_time:
                world_updates["time"] = chat.story_time
                applied_fields.append("clock_minutes_delta")
        if isinstance(_bound_clock.get("location"), str):
            chat.story_location = _bound_clock["location"]
        if isinstance(_bound_clock.get("location_id"), str):
            chat.location_id = _bound_clock["location_id"]
        if bound.events:
            applied_fields.append("world_events")
    else:
        snapshot = snapshot_copy(chat.state_snapshot)

    # Gate enforcement: a gate that did not fire may not mutate its fields.
    allowed_fields = allowed_updater_fields(triggered_gates, snapshot.get("director_mode"))
    dropped_keys: List[str] = list(bound.dropped_keys) if bound is not None else []
    if allowed_fields is not None:
        dropped_keys = sorted(set(dropped_keys) | {key for key in deltas if key not in allowed_fields})
        if dropped_keys:
            logger.info(
                "state_updater_dropped_ungated_fields",
                chat_id=chat_id,
                dropped=dropped_keys,
                triggered_gates=list(triggered_gates or []),
            )
            deltas = {key: value for key, value in deltas.items() if key in allowed_fields}

    # Cutaways have a positive allowlist. Bound output has already passed the
    # revision-aware reducer; this also keeps unbound legacy calls from writing
    # foreground state, shared knowledge, or the player's inventory.
    if cutaway_mode and bound is None:
        allowed_cutaway = {"npc_whereabouts", "location_states", "weather", "consequence_threads"}
        deltas = {key: value for key, value in deltas.items() if key in allowed_cutaway}
        cut_names = {str(name).strip().casefold() for name in (cutaway_character_names or []) if str(name).strip()}
        raw_whereabouts = deltas.get("npc_whereabouts")
        if isinstance(raw_whereabouts, dict):
            scoped_whereabouts = {}
            for name, value in raw_whereabouts.items():
                if str(name).strip().casefold() not in cut_names:
                    continue
                location = (
                    value.get("location") or value.get("station")
                    if isinstance(value, dict)
                    else value
                    if isinstance(value, str)
                    else None
                )
                if (
                    cutaway_location_label
                    and isinstance(location, str)
                    and location.strip().casefold() == cutaway_location_label.strip().casefold()
                ):
                    scoped_whereabouts[name] = value
            deltas["npc_whereabouts"] = scoped_whereabouts
        raw_location_states = deltas.get("location_states")
        if isinstance(raw_location_states, dict):
            deltas["location_states"] = {
                name: value
                for name, value in raw_location_states.items()
                if cutaway_location_label and str(name).strip().casefold() == cutaway_location_label.strip().casefold()
            }
        if deltas.get("weather"):
            if cutaway_location_label:
                states = dict(deltas.get("location_states") or {})
                previous = states.get(cutaway_location_label)
                prior = previous if isinstance(previous, dict) else {}
                states[cutaway_location_label] = {
                    "status": prior.get("status") or "Weather conditions",
                    "summary": (
                        str(prior.get("summary") or "")
                        + (" · " if prior.get("summary") else "")
                        + f"Weather: {str(deltas['weather']).strip()[:180]}"
                    )[:240],
                }
                deltas["location_states"] = states
            deltas.pop("weather", None)

    # 1. World State (location & time) + Auto-Materialize Location in World Vault
    new_loc = deltas.get("story_location")
    if isinstance(new_loc, str) and new_loc.strip() and new_loc.strip().lower() != "null":
        loc_clean = new_loc.strip()
        if loc_clean != chat.story_location:
            chat.story_location = loc_clean
            world_updates["location"] = loc_clean
            applied_fields.append("story_location")
            matched_loc = None
            if chat.world_id:
                matched_loc = session.exec(
                    select(Location)
                    .where(
                        Location.world_id == chat.world_id,
                        func.lower(Location.name) == loc_clean.lower(),
                    )
                    .limit(1)
                ).first()
            if matched_loc is None:
                matched_loc = session.exec(
                    select(Location).where(func.lower(Location.name) == loc_clean.lower()).limit(1)
                ).first()
            if matched_loc is None and chat.world_id:
                # If Statekeeper emitted a sub-area like "Fog Wharf — base of the crane"
                # or an abbreviated mashup like "Baggage Van — The Gilded Pheasant",
                # snap back to the canonical graph-connected Location instead of
                # spawning duplicate orphan nodes that break Travel routing.
                _wlocs = session.exec(select(Location).where(Location.world_id == chat.world_id)).all()
                _lc_low = loc_clean.lower()
                for _wl in _wlocs:
                    if (
                        _wl.name
                        and len(_wl.name) >= 4
                        and "auto-discovered" not in (_wl.tags or [])
                        and _lc_low.startswith(_wl.name.strip().lower())
                        and len(loc_clean) > len(_wl.name.strip())
                    ):
                        matched_loc = _wl
                        if isinstance(snapshot.get("world_clock"), dict):
                            snapshot["world_clock"] = {
                                **snapshot["world_clock"],
                                "sub_location": loc_clean,
                            }
                        else:
                            snapshot["world_clock"] = {"sub_location": loc_clean}
                        break
                if matched_loc is None:
                    _prefix = re.split(r"\s*[—–]\s*", loc_clean, maxsplit=1)[0].strip()
                    _loc_stop = {"the", "and", "of", "at", "in", "to"}
                    _ptoks = {w for w in re.findall(r"[a-z0-9]{2,}", _prefix.lower()) if w not in _loc_stop}
                    if _ptoks:

                        def _tok_match(a: str, b: str) -> bool:
                            if a == b:
                                return True
                            shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
                            return len(shorter) >= 4 and longer.startswith(shorter)

                        _best_wl = None
                        _best_overlap = 0.0
                        for _wl in _wlocs:
                            if not _wl.name or "auto-discovered" in (_wl.tags or []):
                                continue
                            _wtoks = {w for w in re.findall(r"[a-z0-9]{2,}", _wl.name.lower()) if w not in _loc_stop}
                            if not _wtoks:
                                continue
                            _shared = sum(1 for pt in _ptoks if any(_tok_match(pt, wt) for wt in _wtoks))
                            # Match against the shorter canonical name so phrases like
                            # "Adventurer's Guildhall, Bellmarket Plaza" snap cleanly
                            # onto canonical "The Adventurer's Guild".
                            _denom = min(len(_ptoks), len(_wtoks))
                            _overlap = _shared / _denom
                            if _shared >= 2 and _overlap >= 0.75 and _overlap > _best_overlap:
                                _best_overlap = _overlap
                                _best_wl = _wl
                        if _best_wl is not None:
                            matched_loc = _best_wl
                            if isinstance(snapshot.get("world_clock"), dict):
                                snapshot["world_clock"] = {
                                    **snapshot["world_clock"],
                                    "sub_location": loc_clean,
                                }
                            else:
                                snapshot["world_clock"] = {"sub_location": loc_clean}
                            loc_clean = _best_wl.name
                            chat.story_location = _best_wl.name
                            world_updates["location"] = _best_wl.name
            if matched_loc is None and snapshot.get("auto_create_locations", True):
                # Never pollute the shared World Vault `locations` table with
                # verbose prose scene descriptions (e.g. "Back alley off Café
                # Meridian — wreckage of shattered brick..."). Keep those on
                # `chat.story_location` (and still link any canonical parent
                # prefix) while only materializing short, canonical names.
                _loc_is_canonical = (
                    2 <= len(loc_clean) <= 64
                    and "—" not in loc_clean
                    and "–" not in loc_clean
                    and loc_clean.count(",") <= 1
                    and not loc_clean.endswith(".")
                    and len(loc_clean.split()) <= 8
                )
                if not _loc_is_canonical:
                    logger.info(
                        "state_updater_skipped_noncanonical_location_create",
                        chat_id=chat_id,
                        loc_len=len(loc_clean),
                        loc_preview=loc_clean[:64],
                    )
                else:
                    # Materialize a new Location row in the World Vault automatically
                    _weather_note = str(deltas.get("weather") or snapshot.get("weather") or "").strip()
                    _time_note = str(deltas.get("story_time") or chat.story_time or "").strip()
                    _summary_raw = str(deltas.get("scene_summary") or "").strip()
                    _loc_desc = (
                        f"{loc_clean} is a newly visited setting in this world. "
                        + (
                            f"First encountered during {_time_note.lower()}"
                            if _time_note
                            else "First encountered during active roleplay"
                        )
                        + (f" under {_weather_note.lower()} conditions. " if _weather_note else ". ")
                        + (_summary_raw if _summary_raw else f"An emerging part of the world around {chat.name}.")
                    )
                    _loc_tags = ["auto-discovered"]
                    if chat.world_id:
                        _wlocs = session.exec(select(Location).where(Location.world_id == chat.world_id)).all()
                        _lc_low = loc_clean.lower()
                        for _wl in _wlocs:
                            if (
                                _wl.name
                                and len(_wl.name) >= 4
                                and _wl.name.strip().lower() in _lc_low
                                and "auto-discovered" not in (_wl.tags or [])
                            ):
                                _loc_tags.append(f"parent:{_wl.id}")
                                break
                    matched_loc = Location(
                        name=loc_clean,
                        description=_loc_desc,
                        atmosphere=_weather_note or _time_note or "Atmospheric roleplay setting",
                        tags=_loc_tags,
                        world_id=chat.world_id,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(matched_loc)
                    session.flush()
            if matched_loc is not None:
                chat.location_id = matched_loc.id
                world_updates["location_id"] = matched_loc.id

    new_time = deltas.get("story_time")
    _clock_world = session.get(World, chat.world_id) if chat.world_id else None
    if isinstance(new_time, str) and new_time.strip() and new_time.strip().lower() != "null":
        # A precise HH:MM in the label converts to a tick under a 60-minute
        # calendar (the common case) so the tick-authoritative branch below
        # derives the phase instead of snapping the words to a band start
        # and losing the time ("02:15 AM" -> Dawn was actively wrong).
        _hhmm = re.search(r"\b(\d{1,2}):(\d{2})\b", new_time)
        _cal_for_time = None
        if _hhmm:
            from services.timeline_service import resolve_calendar as _rcal

            _cal_for_time = _rcal(_clock_world)
        if _hhmm and _cal_for_time and _cal_for_time.get("minutes_per_hour") == 60:
            _h, _m = int(_hhmm.group(1)), int(_hhmm.group(2))
            _tick = _h * 60 + _m
            if 0 <= _tick < _cal_for_time["ticks_per_day"]:
                deltas["clock_tick"] = _tick
        else:
            from services.timeline_service import snap_phase as _snap_time_phase

            time_clean = _snap_time_phase(_clock_world, new_time.strip())
            if time_clean != chat.story_time:
                chat.story_time = time_clean
                world_updates["time"] = time_clean
                applied_fields.append("story_time")

    # 1b. Cohesive World Clock & Canon Chronology Log
    # Tick resolution is monotonic (see `_resolve_monotonic_clock`): the old
    # phase-only branch reset the tick to the phase's band start on EVERY
    # run — even with no time delta at all — so a clock at Evening 1000
    # drifted back to 960 each turn, and a "Dawn" echoed from the greeting
    # rewound Evening 960 to tick 0 same-day.
    clock = coerce_dict(snapshot.get("world_clock"))
    from services.timeline_service import phase_at_tick as _phase_at_tick
    from services.timeline_service import resolve_calendar as _resolve_clock_cal
    from services.timeline_service import snap_phase as _snap_clock_phase

    _clock_cal = _resolve_clock_cal(_clock_world)
    _prior_day = coerce_int(clock.get("day"), 1)
    _prior_tick = clock.get("tick")
    _prior_tick_valid = (
        isinstance(_prior_tick, int)
        and not isinstance(_prior_tick, bool)
        and 0 <= _prior_tick < _clock_cal["ticks_per_day"]
    )
    _prior_phase = (
        _phase_at_tick(_clock_cal, _prior_tick)
        if _prior_tick_valid
        else (
            _snap_clock_phase(_clock_world, clock.get("time_of_day"))
            if isinstance(clock.get("time_of_day"), str) and clock.get("time_of_day")
            else None
        )
    )
    cur_day = _prior_day
    try:
        day_delta = int(deltas.get("clock_day_delta") or 0)
    except (TypeError, ValueError, OverflowError):
        day_delta = 0
    # Clamp single-turn LLM day jumps so a hallucinated number (e.g. +218 days
    # from a 2-hour scene) can never warp a long-horizon timeline.
    if day_delta > 7:
        logger.warning("state_updater_clamped_day_delta", chat_id=chat_id, raw_day_delta=day_delta, clamped_to=7)
        day_delta = 7
    elif day_delta < 0:
        day_delta = 0
    try:
        minutes_delta = int(deltas.get("clock_minutes_delta") or 0)
    except (TypeError, ValueError, OverflowError):
        minutes_delta = 0
    minutes_delta = max(0, min(minutes_delta, 720))
    # Reject phantom day increments inside short same-scene turns: an LLM
    # returning clock_day_delta=1 while minutes_delta < 360 silently inflated
    # Leg 1 -> Leg 4 and Orbit 1 -> Orbit 2. Only treat explicit_t < prior_tick
    # as a genuine midnight wrap when crossing from the late band into the
    # early band (e.g. >= 1080 -> < 360), never on stale regressions (420 -> 385).
    if day_delta == 1 and minutes_delta < 360:
        _explicit_t = deltas.get("clock_tick")
        _tpd = _clock_cal["ticks_per_day"]
        if not _crosses_midnight(_prior_tick, _explicit_t, _tpd):
            logger.info(
                "state_updater_suppressed_phantom_day_delta",
                chat_id=chat_id,
                minutes_delta=minutes_delta,
                prior_tick=_prior_tick,
                explicit_tick=_explicit_t,
            )
            day_delta = 0
    if day_delta > 0:
        cur_day += day_delta
    _new_day = max(_prior_day, max(1, cur_day))
    # Never let a late/stale Statekeeper write regress the clock behind the
    # timeline's current HEAD commit (e.g. after concurrent pulses or travel).
    if getattr(chat, "timeline_id", None):
        from core.entities import Timeline as _TlModel
        from services import timeline_service as _tl_svc

        _live_tl = session.get(_TlModel, chat.timeline_id)
        if _live_tl is not None:
            _live_head = _tl_svc.head_commit(session, _live_tl)
            if _live_head is not None and _live_head.kind == "travel":
                # If a travel commit just set HEAD's canonical location and this
                # updater's delta came from an older turn, keep HEAD's location
                # instead of reverting to the prior car.
                _head_loc = (_live_head.clock_location_label or "").strip()
                _head_ts = getattr(_live_head, "created_at", None)
                if (
                    _head_loc
                    and chat.story_location != _head_loc
                    and _head_ts is not None
                    and _live_head.clock_day == _prior_day
                ):
                    _delta_loc = str(deltas.get("story_location") or "").strip()
                    if _delta_loc and _delta_loc.lower() != _head_loc.lower():
                        chat.story_location = _head_loc
                        if _live_head.clock_location_id:
                            chat.location_id = _live_head.clock_location_id
                        world_updates.pop("location", None)
                        world_updates.pop("location_id", None)
            if _live_head is not None and isinstance(_live_head.clock_day, int) and _live_head.clock_day > _new_day:
                logger.warning(
                    "state_updater_prevented_clock_regression",
                    chat_id=chat_id,
                    candidate_day=_new_day,
                    head_day=_live_head.clock_day,
                )
                _new_day = _live_head.clock_day
                _prior_day = max(_prior_day, _live_head.clock_day)
                if isinstance(_live_head.clock_tick, int):
                    _prior_tick = _live_head.clock_tick
                    _prior_tick_valid = 0 <= _prior_tick < _clock_cal["ticks_per_day"]
                # Preserve threads/flags written by newer pulses/beats when this
                # late updater finishes behind HEAD.
                _hs = _live_head.snapshot_after if isinstance(_live_head.snapshot_after, dict) else {}
                _h_lived = _hs["state_snapshot"] if isinstance(_hs.get("state_snapshot"), dict) else _hs
                if isinstance(_h_lived, dict):
                    if not snapshot.get("consequence_threads") and _h_lived.get("consequence_threads"):
                        snapshot["consequence_threads"] = copy.deepcopy(_h_lived["consequence_threads"])
                    if not snapshot.get("world_flags") and _h_lived.get("world_flags"):
                        snapshot["world_flags"] = copy.deepcopy(_h_lived["world_flags"])
    _delta_tick = deltas.get("clock_tick")
    if (
        isinstance(_delta_tick, int)
        and not isinstance(_delta_tick, bool)
        and 0 <= _delta_tick < _clock_cal["ticks_per_day"]
    ):
        # Tick is authoritative when the delta carries one; the phase label
        # on the chat and in the snapshot is derived from it.
        _new_day, _new_tick, _new_phase = _resolve_monotonic_clock(
            _clock_cal,
            prior_day=_prior_day,
            prior_tick=_prior_tick,
            new_day=_new_day,
            explicit_tick=_delta_tick,
        )
        clock["tick"] = _new_tick
        clock["time_of_day"] = _new_phase
        if chat.story_time != _new_phase:
            chat.story_time = _new_phase
            if _new_phase != _prior_phase:
                world_updates["time"] = _new_phase
    elif minutes_delta > 0 and day_delta == 0 and "story_time" not in applied_fields:
        from services.timeline_service import advance_ticks as _advance_ticks

        base_tick = _prior_tick if _prior_tick_valid else 0
        _new_day, _new_tick = _advance_ticks(_clock_world, day=_prior_day, tick=base_tick, minutes=minutes_delta)
        _new_phase = _phase_at_tick(_clock_cal, _new_tick)
        clock["tick"] = _new_tick
        clock["time_of_day"] = _new_phase
        applied_fields.append("clock_minutes_delta")
        if chat.story_time != _new_phase:
            chat.story_time = _new_phase
            if _new_phase != _prior_phase:
                world_updates["time"] = _new_phase
    else:
        _candidate_phase = _snap_clock_phase(_clock_world, chat.story_time or clock.get("time_of_day") or "Day 1")
        _new_day, _new_tick, _new_phase = _resolve_monotonic_clock(
            _clock_cal,
            prior_day=_prior_day,
            prior_tick=_prior_tick,
            new_day=_new_day,
            phase_label=_candidate_phase,
        )
        if _new_phase != _candidate_phase:
            # Phase-only rollback ignored: undo the story_time snap above so
            # neither the chat column nor the world-state marker claims it.
            if "story_time" in applied_fields:
                applied_fields.remove("story_time")
            if world_updates.get("time") == _candidate_phase:
                world_updates.pop("time", None)
        clock["tick"] = _new_tick
        clock["time_of_day"] = _new_phase
        if chat.story_time != _new_phase:
            chat.story_time = _new_phase
            if _new_phase != _prior_phase:
                world_updates["time"] = _new_phase
    clock["day"] = _new_day
    clock["location"] = chat.story_location or clock.get("location") or "Scene"

    chronology_log: List[Dict[str, Any]] = coerce_dict_list(clock.get("chronology_log"))
    chrono_event = deltas.get("chronology_event")
    if isinstance(chrono_event, str) and chrono_event.strip() and chrono_event.strip().lower() != "null":
        chronology_log.append(
            {
                "day": clock["day"],
                "tick": clock.get("tick"),
                "time": clock["time_of_day"],
                "location": clock["location"],
                "event": chrono_event.strip(),
                "timestamp": now.isoformat(),
            }
        )
    elif world_updates:
        summary_ev = deltas.get("scene_summary") or f"Transitioned to {clock['location']} ({clock['time_of_day']})."
        chronology_log.append(
            {
                "day": clock["day"],
                "tick": clock.get("tick"),
                "time": clock["time_of_day"],
                "location": clock["location"],
                "event": str(summary_ev).strip(),
                "timestamp": now.isoformat(),
            }
        )
    clock["chronology_log"] = chronology_log[-50:]
    snapshot["world_clock"] = clock

    # 2. Character & Scene State Snapshot + Wardrobe Presets
    #
    # `scene_tension` and `pacing_directive` used to be in this list. Neither
    # is authorized by ANY gate in `GATE_FIELD_MAP`, so the filter below always
    # dropped them and the entries could never do anything. `scene_tension` is
    # written by the Director instead (`record_director_decision`), and
    # `pacing_directive` is per-turn routing telemetry, never state — the
    # Director's own comment says so.
    locked = set(snapshot.get("locked_fields") or [])
    for field_key in (
        "character_mood",
        "current_activity",
        "character_outfit",
        "relationship_status",
        "scene_summary",
        "emotional_tone",
        "physical_condition",
        "weather",
        "social_status",
    ):
        if field_key in locked:
            continue
        if field_key == "character_mood" and "mood" in locked:
            continue
        if field_key == "emotional_tone" and "tone" in locked:
            continue
        val = deltas.get(field_key)
        if isinstance(val, str) and val.strip() and val.strip().lower() != "null":
            from services.chat_utils import substitute_tavern_vars

            _char_row = session.get(Character, character_id) if character_id else None
            cleaned_val = substitute_tavern_vars(
                val.strip(),
                char=(_char_row.name if _char_row else "Character"),
                user=(chat.persona_name or "Traveler"),
            )
            snapshot[field_key] = cleaned_val
            applied_fields.append(field_key)

    # Avatar expression: Updater-owned (mood gate). Validated against the
    # character's registered expressions so a hallucinated label never lands.
    new_expr = deltas.get("character_expression")
    if (
        isinstance(new_expr, str)
        and new_expr.strip()
        and new_expr.strip().lower() != "null"
        and "character_expression" not in locked
        and "expression" not in locked
        and character_id
    ):
        expr_char = session.get(Character, character_id)
        expr_map = getattr(expr_char, "expressions", None) or {}
        matched_expr = next((k for k in expr_map if k.lower() == new_expr.strip().lower()), None)
        if matched_expr and matched_expr != snapshot.get("character_expression"):
            snapshot["character_expression"] = matched_expr
            snapshot["character_expression_avatar"] = expr_map[matched_expr]
            applied_fields.append("character_expression")
            if bound is None:
                try:
                    insert_world_state_marker(
                        session, chat_id, {"expression": matched_expr, "expression_avatar": expr_map[matched_expr]}
                    )
                except Exception as exc:
                    logger.warning("state_updater_expression_marker_failed", chat_id=chat_id, error=str(exc))

    if "inventory" not in locked and isinstance(deltas.get("inventory"), list):
        snapshot["inventory"] = deltas["inventory"]

    if "quests_and_goals" not in locked and isinstance(deltas.get("quests_and_goals"), list):
        snapshot["quests_and_goals"] = [str(q).strip() for q in deltas["quests_and_goals"] if str(q).strip()]
        applied_fields.append("quests_and_goals")

    # Auto-save newly detected outfit into character's wardrobe presets
    new_outfit = snapshot.get("character_outfit")
    if isinstance(new_outfit, str) and new_outfit.strip():
        wardrobe: List[Dict[str, str]] = coerce_dict_list(snapshot.get("wardrobe"))
        # Two shapes exist in stored data: `outfit` (what the onboarding vision
        # sync and the UI write) and `description` (what this path used to
        # write). Read both, so a look saved by either writer is recognised
        # instead of being appended a second time. New entries use `outfit`.
        existing_descs = {str(w.get("outfit") or w.get("description") or "").strip().lower() for w in wardrobe}
        if new_outfit.strip().lower() not in existing_descs:
            label = f"Outfit #{len(wardrobe) + 1}" if wardrobe else "Default"
            wardrobe.append({"name": label, "outfit": new_outfit.strip()})
            snapshot["wardrobe"] = wardrobe[:20]

    # 2b. Multi-Target Relationships & WorldEdge Graph Sync
    user_label = (chat.persona_name or "User").strip() or "User"
    _user_aliases = {"{{user}}", "user", user_label.lower()}
    current_rels: List[Dict[str, Any]] = coerce_dict_list(snapshot.get("relationships"))
    rel_by_target: Dict[str, Dict[str, Any]] = {}
    for r in current_rels:
        if isinstance(r, dict) and r.get("target_name"):
            raw_key = str(r["target_name"]).strip().lower()
            is_user_rel = raw_key in _user_aliases or str(r.get("target_type") or "").lower() == "user"
            canon_key = user_label.lower() if is_user_rel else raw_key
            item = dict(r)
            if is_user_rel:
                item["target_name"] = user_label
                item["target_type"] = "user"
                if chat.persona_id and not item.get("target_id"):
                    item["target_id"] = chat.persona_id
            # Prefer richer entry if both {{user}} and Persona name existed
            if canon_key not in rel_by_target or len(str(item.get("status") or "")) >= len(
                str(rel_by_target[canon_key].get("status") or "")
            ):
                rel_by_target[canon_key] = item

    # Keep primary user relationship synced if relationship_status changed
    if snapshot.get("relationship_status"):
        u_key = user_label.lower()
        existing_u = rel_by_target.get(u_key) or {
            "target_name": user_label,
            "target_type": "user",
            "target_id": chat.persona_id,
            "affinity": 50,
        }
        existing_u["status"] = snapshot["relationship_status"]
        rel_by_target[u_key] = existing_u

    rels_update = deltas.get("relationships_update")
    if isinstance(rels_update, list):
        for r_up in rels_update:
            if not isinstance(r_up, dict):
                continue
            t_name = str(r_up.get("target_name") or "").strip()
            t_status = str(r_up.get("status") or "").strip()
            if not t_name or not t_status or t_status.lower() == "null":
                continue
            is_user_up = t_name.lower() in _user_aliases or str(r_up.get("target_type") or "").lower() == "user"
            t_key = user_label.lower() if is_user_up else t_name.lower()
            entry = rel_by_target.get(t_key) or {
                "target_name": user_label if is_user_up else t_name,
                "target_type": "user" if is_user_up else str(r_up.get("target_type") or "character"),
                "target_id": (chat.persona_id if is_user_up else r_up.get("target_id")),
                "affinity": 50,
            }
            entry["status"] = t_status
            if (
                isinstance(r_up.get("affinity"), (int, float))
                and r_up["affinity"] == r_up["affinity"]
                and abs(r_up["affinity"]) != float("inf")
            ):
                entry["affinity"] = max(0, min(100, int(r_up["affinity"])))
            rel_by_target[t_key] = entry

            # Sync character-to-character or character-to-chat relationship to WorldEdge
            if character_id and bound is None:
                try:
                    target_char = session.exec(
                        select(Character).where(func.lower(Character.name) == t_key).limit(1)
                    ).first()
                    if target_char and target_char.id != character_id:
                        entry["target_id"] = target_char.id
                        entry["target_type"] = "character"
                        existing_edge = session.exec(
                            select(WorldEdge).where(
                                WorldEdge.source_entity_type == "character",
                                WorldEdge.source_entity_id == character_id,
                                WorldEdge.target_entity_type == "character",
                                WorldEdge.target_entity_id == target_char.id,
                                WorldEdge.relation_type == "relationship",
                            )
                        ).first()
                        if existing_edge:
                            existing_edge.label = t_status[:250]
                            existing_edge.updated_at = now
                            session.add(existing_edge)
                        else:
                            session.add(
                                WorldEdge(
                                    source_entity_type="character",
                                    source_entity_id=character_id,
                                    target_entity_type="character",
                                    target_entity_id=target_char.id,
                                    relation_type="relationship",
                                    label=t_status[:250],
                                    created_at=now,
                                    updated_at=now,
                                )
                            )
                except Exception as exc:
                    # Not silent: the relationship graph is a World Vault
                    # contract, and a failure here drops an edge the Statekeeper
                    # reported. The turn still commits (one bad edge must not
                    # cost the whole narration), but it has to be visible.
                    logger.warning(
                        "state_updater_world_edge_sync_failed",
                        target=t_key,
                        error=str(exc),
                    )

    snapshot["relationships"] = list(rel_by_target.values())
    if bound is not None:
        for relationship in snapshot["relationships"]:
            if isinstance(relationship, dict) and "audience" not in relationship:
                relationship["audience"] = list(bound.source_audience)

    # 2b-ii. Scalar affinity delta (Statekeeper-owned; the Director only suggests it)
    if "affinity_delta" in deltas and "character_affinity" not in locked and "affinity" not in locked:
        try:
            aff_delta = int(deltas.get("affinity_delta") or 0)
        except (TypeError, ValueError, OverflowError):
            aff_delta = 0
        aff_delta = max(-2, min(2, aff_delta))
        if aff_delta:
            curr_aff = coerce_int(snapshot.get("character_affinity"), 50)
            snapshot["character_affinity"] = max(0, min(100, curr_aff + aff_delta))
            snapshot["last_affinity_delta"] = aff_delta
            applied_fields.append("character_affinity")

    # 2c. Character & User Skillsets
    for delta_key, snap_key in (
        ("character_skills_add", "character_skills"),
        ("user_skills_add", "user_skills"),
    ):
        existing_skills: List[str] = coerce_string_list(snapshot.get(snap_key))
        seen_lower = {s.lower() for s in existing_skills}
        added = deltas.get(delta_key)
        if isinstance(added, list):
            for s in added:
                if isinstance(s, str) and s.strip() and s.strip().lower() not in seen_lower:
                    existing_skills.append(s.strip())
                    seen_lower.add(s.strip().lower())
        snapshot[snap_key] = existing_skills

    # 3. Inventory / Items
    current_inv: List[str] = coerce_string_list(snapshot.get("inventory"))
    inv_lower_map = {item.lower(): item for item in current_inv if isinstance(item, str)}

    inv_remove = deltas.get("inventory_remove")
    if isinstance(inv_remove, list):
        for rem in inv_remove:
            if isinstance(rem, str) and rem.strip():
                inv_lower_map.pop(rem.strip().lower(), None)

    inv_add = deltas.get("inventory_add")
    if isinstance(inv_add, list):
        for add in inv_add:
            if isinstance(add, str) and add.strip():
                clean_item = add.strip()
                inv_lower_map[clean_item.lower()] = clean_item

    if (isinstance(inv_add, list) and inv_add) or (isinstance(inv_remove, list) and inv_remove):
        applied_fields.append("inventory")

    snapshot["inventory"] = list(inv_lower_map.values())

    if world_updates and bound is None:
        try:
            insert_world_state_marker(session, chat_id, world_updates)
        except Exception as exc:
            logger.warning("state_updater_world_marker_failed", chat_id=chat_id, error=str(exc))

    # 4. Durable Character Memories
    memories_created = 0
    new_memories = deltas.get("new_memories")
    if character_id and isinstance(new_memories, list):
        clean_memories = [str(m).strip() for m in new_memories if isinstance(m, str) and str(m).strip()]
        if clean_memories:
            try:
                if bound is None:
                    from services.timeline_service import current_head_seq

                    _tl_id = getattr(chat, "timeline_id", None)
                    _tl_seq = current_head_seq(session, _tl_id)
                    memories_created = create_memories_from_extraction(
                        session,
                        character_id,
                        clean_memories,
                        timeline_id=_tl_id,
                        commit_seq=_tl_seq,
                        source_kind="turn" if _tl_id else "canon",
                    )
                else:
                    actor = bound.catalog.get("characters", {}).get(character_id)
                    viewer = f"character:{character_id}"
                    if (
                        not bound.cutaway
                        and actor is not None
                        and getattr(actor, "presence_kind", None) in (None, "person", "entity")
                        and viewer in bound.source_audience
                    ):
                        memories_created = create_memories_from_extraction(
                            session,
                            character_id,
                            clean_memories,
                            timeline_id=bound.timeline.id,
                            commit_seq=bound.commit.seq,
                            source_kind="turn",
                            audience=bound.source_audience,
                            play_origin=staged_origin,
                            source_chat_id=chat.id,
                            viewer=viewer,
                            branch_id=bound.branch_id,
                            catalog=bound.catalog,
                            commit=False,
                        )
                if memories_created > 0:
                    applied_fields.append("new_memories")
            except Exception as exc:
                logger.warning("state_updater_memory_creation_failed", chat_id=chat_id, error=str(exc))

    # 5. Lorebook Discovery
    lore_created = 0
    bound_lore_entries: List[LorebookEntry] = []
    new_lore = deltas.get("new_lore")
    if isinstance(new_lore, list) and new_lore:
        target_lorebook_id = None
        if bound is None:
            if chat.active_lorebook_ids:
                target_lorebook_id = chat.active_lorebook_ids[0]
            elif character_id:
                char_obj = session.get(Character, character_id)
                if char_obj and char_obj.lorebook_ids:
                    target_lorebook_id = char_obj.lorebook_ids[0]
        else:
            from services.world_architect.additions import catalog_at

            active_catalog = catalog_at(
                session,
                bound.timeline.world_id,
                snapshot.get("world_revision", 0),
                kinds=("lorebook",),
            )
            active_book_ids = set(active_catalog.get("lorebooks", {}))
            candidates = [*(chat.active_lorebook_ids or [])]
            if character_id:
                char_obj = session.get(Character, character_id)
                candidates.extend(char_obj.lorebook_ids or [] if char_obj else [])
            target_lorebook_id = next((book_id for book_id in candidates if book_id in active_book_ids), None)

        if bound is None and not target_lorebook_id and _clock_world is not None:
            try:
                from services.world_onboarding_service import ensure_canon_book

                target_lorebook_id = ensure_canon_book(session, _clock_world).id
                existing_lbs = list(chat.active_lorebook_ids or [])
                if target_lorebook_id not in existing_lbs:
                    existing_lbs.append(target_lorebook_id)
                    chat.active_lorebook_ids = existing_lbs
                    session.add(chat)
            except Exception as exc:
                logger.warning("state_updater_ensure_canon_book_failed", chat_id=chat_id, error=str(exc))

        if target_lorebook_id:
            _created_lore_entries: List[LorebookEntry] = []
            for item in new_lore[:3]:
                if not isinstance(item, dict):
                    continue
                content = str(item.get("content") or "").strip()
                raw_keys = item.get("keys") or []
                keys = [str(k).strip() for k in raw_keys if str(k).strip()] if isinstance(raw_keys, list) else []
                if not content or not keys:
                    continue
                from services.chat_utils import substitute_tavern_vars

                _char_row = session.get(Character, character_id) if character_id else None
                content = substitute_tavern_vars(
                    content,
                    char=(_char_row.name if _char_row else "Character"),
                    user=(chat.persona_name or "Traveler"),
                )
                from services.timeline_service import current_head_seq

                _lore_tl_id = bound.timeline.id if bound is not None else getattr(chat, "timeline_id", None)
                _lore_tl_seq = bound.commit.seq if bound is not None else current_head_seq(session, _lore_tl_id)
                _lore_tags = ["auto-discovered", "scope:timeline"]
                if _lore_tl_id:
                    _lore_tags.append(f"timeline:{_lore_tl_id}")
                entry = LorebookEntry(
                    lorebook_id=target_lorebook_id,
                    keys=keys,
                    content=content,
                    category=str(item.get("category") or "lore"),
                    tags=_lore_tags,
                    always_on=False,
                    enabled=True,
                    timeline_id=_lore_tl_id,
                    commit_seq=_lore_tl_seq,
                    created_at=now,
                    updated_at=now,
                )
                session.add(entry)
                session.flush()
                _created_lore_entries.append(entry)
                lore_created += 1
            if lore_created:
                if bound is None:
                    session.commit()
                    try:
                        from services.rag_spaces_service import embed_entity_into_active_spaces

                        for _ent in _created_lore_entries:
                            _txt = f"{' '.join(_ent.keys or [])} {_ent.content or ''}".strip()
                            embed_entity_into_active_spaces(
                                session,
                                entity_type="lorebook_entry",
                                entity_id=_ent.id,
                                text=_txt,
                            )
                    except Exception as _emb_exc:
                        logger.warning("auto_discovered_lore_embed_failed", chat_id=chat_id, error=str(_emb_exc))
                else:
                    bound_lore_entries = list(_created_lore_entries)
                    session.flush()
                applied_fields.append("new_lore")

    # 5a-2. Track named emergent NPCs not yet in the World's Character table so the UI
    # can offer a 1-click "Promote to World Cast" chip without polluting Cast with extras.
    if chat.world_id:
        _existing_cast_low = {
            (c.name or "").strip().lower()
            for c in session.exec(select(Character).where(Character.world_id == chat.world_id)).all()
            if c.name
        }
        _ignore_npc_low = {
            "{{user}}",
            "user",
            (chat.persona_name or "").strip().lower(),
            "stranger",
            "passerby",
            "crowd",
            "clerk",
            "barista",
            "guard",
            "waiter",
            "waitress",
            "driver",
            "narrator",
        }
        _disc_list: List[Dict[str, Any]] = coerce_dict_list(snapshot.get("discovered_npcs"))
        _disc_by_low: Dict[str, Dict[str, Any]] = {
            str(d.get("name") or "").strip().lower(): dict(d)
            for d in _disc_list
            if isinstance(d, dict) and d.get("name")
        }
        _wc_day = (
            (snapshot.get("world_clock") or {}).get("day", 1) if isinstance(snapshot.get("world_clock"), dict) else 1
        )
        _candidate_npcs: List[tuple[str, str]] = []
        for _ru in (
            (deltas.get("relationships_update") or []) if isinstance(deltas.get("relationships_update"), list) else []
        ):
            if isinstance(_ru, dict) and str(_ru.get("target_type") or "").lower() != "user":
                _nm = str(_ru.get("target_name") or "").strip()
                if _nm:
                    _candidate_npcs.append((_nm, str(_ru.get("status") or "").strip()))
        _wb_raw = deltas.get("npc_whereabouts")
        if isinstance(_wb_raw, dict):
            for _nm, _loc_val in _wb_raw.items():
                if isinstance(_nm, str) and _nm.strip():
                    _candidate_npcs.append((_nm.strip(), f"Seen at {_loc_val}" if isinstance(_loc_val, str) else ""))
        _disc_changed = False
        for _nm, _note in _candidate_npcs:
            _low = _nm.lower()
            if len(_nm) < 2 or _low in _existing_cast_low or _low in _ignore_npc_low:
                continue
            if _low in _disc_by_low:
                _disc_by_low[_low]["mentions"] = int(_disc_by_low[_low].get("mentions") or 1) + 1
                if _note:
                    _disc_by_low[_low]["summary"] = _note[:240]
                if chat.story_location:
                    _disc_by_low[_low]["last_location"] = chat.story_location
            else:
                _disc_by_low[_low] = {
                    "name": _nm[:80],
                    "summary": _note[:240] or f"Encountered in {chat.story_location or chat.name}",
                    "first_seen_day": _wc_day,
                    "last_location": chat.story_location or "",
                    "mentions": 1,
                }
            _disc_changed = True
        if _disc_changed:
            snapshot["discovered_npcs"] = list(_disc_by_low.values())[:20]
            applied_fields.append("discovered_npcs")

    # 5b. Canonical living-world deltas (npc_whereabouts, npc_schedule_overrides,
    # location_states, world_flags, consequence_threads, scene_extras, lens_state)
    # merged through the single TimelineState module.
    _lw_delta_keys = (
        "npc_whereabouts",
        "npc_schedule_overrides",
        "location_states",
        "world_flags",
        "consequence_threads",
        "scene_extras",
        "lens_state",
        "factions",
    )
    _lw_deltas = {k: deltas[k] for k in _lw_delta_keys if k in deltas and deltas[k]}
    if cutaway_mode and isinstance(_lw_deltas.get("consequence_threads"), list):
        _cut_cast = [str(n).strip() for n in (cutaway_character_names or []) if str(n).strip()]
        _scoped_threads = []
        for _t in _lw_deltas["consequence_threads"]:
            if not isinstance(_t, dict):
                continue
            _nt = dict(_t)
            _nt["visibility"] = "offscreen_cutaway"
            _nt.pop("audience", None)
            _nt.pop("cause_event_id", None)
            _nt["witnesses"] = list(dict.fromkeys(_cut_cast))[:8]
            _nt["known_by"] = list(dict.fromkeys(_cut_cast))[:12]
            if cutaway_location_label and not str(_nt.get("location") or "").strip():
                _nt["location"] = cutaway_location_label
            _scoped_threads.append(_nt)
        _lw_deltas["consequence_threads"] = _scoped_threads
    if _lw_deltas:
        from services.timeline_state import merge_state_deltas

        _wc_cur = snapshot.get("world_clock") if isinstance(snapshot.get("world_clock"), dict) else {}
        snapshot = merge_state_deltas(
            snapshot,
            _lw_deltas,
            day=_wc_cur.get("day") if isinstance(_wc_cur.get("day"), int) else 1,
            phase=_wc_cur.get("time_of_day") if isinstance(_wc_cur.get("time_of_day"), str) else None,
        )
        for _k in _lw_deltas:
            if _k not in applied_fields:
                applied_fields.append(_k)

    summary_parts: List[str] = []
    if "emotional_tone" in applied_fields:
        summary_parts.append(f"Scene tone → '{snapshot.get('emotional_tone')}'")
    if "character_mood" in applied_fields:
        summary_parts.append(f"Character mood → '{snapshot.get('character_mood')}'")
    if "character_expression" in applied_fields:
        summary_parts.append(f"Expression → '{snapshot.get('character_expression')}'")
    if "story_location" in applied_fields:
        summary_parts.append(f"Location → '{chat.story_location}'")
    if "story_time" in applied_fields:
        summary_parts.append(f"Time → '{chat.story_time}'")
    if "current_activity" in applied_fields:
        summary_parts.append(f"Activity → '{snapshot.get('current_activity')}'")
    if "character_outfit" in applied_fields:
        summary_parts.append(f"Outfit → '{snapshot.get('character_outfit')}'")
    if "relationship_status" in applied_fields:
        summary_parts.append(f"Relationship → '{snapshot.get('relationship_status')}'")
    if "physical_condition" in applied_fields:
        summary_parts.append(f"Condition → '{snapshot.get('physical_condition')}'")
    if "weather" in applied_fields:
        summary_parts.append(f"Weather → '{snapshot.get('weather')}'")
    if "quests_and_goals" in applied_fields:
        summary_parts.append(f"Quests updated ({len(snapshot.get('quests_and_goals') or [])} active)")
    if "social_status" in applied_fields:
        summary_parts.append(f"Social status → '{snapshot.get('social_status')}'")
    if "inventory" in applied_fields:
        summary_parts.append(f"Inventory updated ({len(snapshot.get('inventory') or [])} items)")
    if memories_created > 0:
        summary_parts.append(f"{memories_created} durable memor{'y' if memories_created == 1 else 'ies'} saved")
    if lore_created > 0:
        summary_parts.append(f"{lore_created} lorebook entr{'y' if lore_created == 1 else 'ies'} added")

    action_summary = "; ".join(summary_parts) if summary_parts else "State confirmed consistent (no changes needed)"
    if cutaway_mode:
        action_summary = "Off-screen developments recorded."
    if bound is not None and "scene_summary" in applied_fields and not bound.cutaway:
        snapshot["scene_summary_audience"] = list(bound.source_audience)

    # NOTE: the canonical living-world deltas merge ran once above (§5b).
    # A second identical merge used to run here (audit B-14) with a stale
    # clock — idempotent, but double work and a drift trap. Deleted.

    last_updater_result = {
        "applied": True,
        "timestamp": now.isoformat(),
        "triggered_gates": list(triggered_gates or []),
        "applied_fields": applied_fields,
        "dropped_keys": dropped_keys,
        "world_updates": world_updates,
        "memories_created": memories_created,
        "lore_created": lore_created,
        "summary": action_summary,
        "deltas": {} if cutaway_mode else deltas,
    }
    snapshot["last_updater_result"] = last_updater_result
    snapshot["statekeeper_updated_at"] = now.isoformat()
    snapshot["last_triggered_gates"] = list(triggered_gates or [])

    chat.state_snapshot = snapshot
    chat.updated_at = now
    session.add(chat)
    if bound is None:
        session.commit()
    else:
        session.flush()
    # 6. Consequence journal — append this turn's consequential deltas to the
    # world's Canon Chronicle lorebook. Failure-isolated inside the helper:
    # a journal failure must never fail the turn or roll back applied deltas.
    journal_entry_id: str | None = None
    try:
        if not cutaway_mode:
            journal_entry_id = record_consequence_journal(
                session,
                chat,
                deltas,
                snapshot,
                transactional=bound is not None,
            )
    except Exception as exc:  # pragma: no cover - helper already swallows; belt-and-braces
        logger.warning("consequence_journal_failed", chat_id=chat_id, error=str(exc))

    if bound is not None:
        from services import timeline_service as _ts_bound
        from services.turn_store import attach_events, stage_moment
        from services.play_guard import play_origin as _origin_after_write
        from services.world_knowledge import visible_events

        _clock_after = coerce_dict(snapshot.get("world_clock"))
        _summary = (
            "A private Meanwhile scene occurred."
            if bound.cutaway
            else str(snapshot.get("scene_summary") or action_summary).strip()
        )
        if bound.commit.sealed_at is None:
            if bound.events:
                attach_events(bound.commit, snapshot, bound.events)
            result_commit = _ts_bound.seal_commit(
                session,
                bound.commit,
                snapshot_after=copy.deepcopy(snapshot),
                clock_day=_clock_after.get("day") if type(_clock_after.get("day")) is int else None,
                clock_phase=_clock_after.get("time_of_day"),
                clock_tick=_clock_after.get("tick") if type(_clock_after.get("tick")) is int else None,
                clock_location_id=chat.location_id,
                clock_location_label=_clock_after.get("location") or chat.story_location,
                summary=_summary,
                journal_entry_id=journal_entry_id,
            )
            result_commit = result_commit or bound.commit
            if "location_id" in _clock_after:
                result_commit.clock_location_id = _clock_after.get("location_id")
            if "location" in _clock_after:
                result_commit.clock_location_label = _clock_after.get("location")
        else:
            result_commit = stage_moment(
                session,
                bound.timeline,
                snapshot,
                bound.events,
                kind="state_updater",
                summary=_summary,
            )
            result_commit.journal_entry_id = journal_entry_id
        chat.state_snapshot = copy.deepcopy(snapshot)
        session.add(chat)
        session.flush()
        if bound_lore_entries:
            session.add_all(bound_lore_entries)
        session.commit()
        try:
            if bound_lore_entries:
                from services.rag_spaces_service import embed_entity_into_active_spaces

                for entry in bound_lore_entries:
                    text = f"{' '.join(entry.keys or [])} {entry.content or ''}".strip()
                    embed_entity_into_active_spaces(
                        session,
                        entity_type="lorebook_entry",
                        entity_id=entry.id,
                        text=text,
                    )
        except Exception as exc:
            logger.warning("auto_discovered_lore_embed_failed", chat_id=chat_id, error=str(exc))
        staged_origin = _origin_after_write(bound.timeline, bound.branch_id)
        return {
            "applied": True,
            "chat_id": chat_id,
            "world_updates": world_updates,
            "memories_created": memories_created,
            "lore_created": lore_created,
            "last_updater_result": last_updater_result,
            "state_snapshot": snapshot,
            "commit_id": result_commit.id,
            "play_origin": staged_origin,
            "events": visible_events(result_commit.world_events or [], viewer="persona"),
        }

    # 7. Seal this turn's timeline commit (appended by job finalisation when
    # the reply persisted) with the post-updater snapshot, so fork/rewind
    # resolve this exact state. Failure-isolated like the journal: a seal
    # failure must never fail the turn. The enqueue binds the commit id; the
    # latest-open fallback covers jobs enqueued before that binding (and the
    # finalisation race the binding cannot see). Any OLDER still-open
    # chat_turn commits are swept sealed too (their append-time snapshots
    # stand) so no turn commit stays open forever — the sweep never touches
    # NEWER turns, whose own Statekeeper may still be in flight.
    try:
        from services import timeline_service

        timeline = timeline_service.timeline_for_chat(session, chat)
        if timeline is not None:
            _target: TimelineCommit | None = None
            if commit_id:
                _bound = session.get(TimelineCommit, commit_id)
                if _bound is not None and _bound.timeline_id == timeline.id:
                    _target = _bound
            if _target is None and not commit_id:
                _target = timeline_service.latest_commit(session, timeline, kind="chat_turn", open_only=True)
            if _target is not None:
                _prev_phase = _target.clock_phase
                _seal_clock = snapshot.get("world_clock") if isinstance(snapshot.get("world_clock"), dict) else {}
                _sealed = timeline_service.seal_commit(
                    session,
                    _target,
                    snapshot_after=copy.deepcopy(snapshot),
                    clock_day=_seal_clock.get("day") if isinstance(_seal_clock.get("day"), int) else None,
                    clock_phase=_seal_clock.get("time_of_day"),
                    clock_tick=_seal_clock.get("tick") if isinstance(_seal_clock.get("tick"), int) else None,
                    clock_location_id=chat.location_id,
                    clock_location_label=_seal_clock.get("location") or chat.story_location,
                    summary="A private Meanwhile scene occurred." if cutaway_mode else snapshot.get("scene_summary"),
                    journal_entry_id=journal_entry_id,
                )
                session.commit()
                if _sealed is not None:
                    # Sweep older open turn commits (lost races, legacy
                    # unbound jobs): stamp them sealed with the snapshot
                    # finalisation captured, so the spine's sealed set is
                    # complete. Their snapshots are NOT overwritten.
                    try:
                        _stale = session.exec(
                            select(TimelineCommit).where(
                                TimelineCommit.timeline_id == timeline.id,
                                TimelineCommit.kind == "chat_turn",
                                TimelineCommit.sealed_at.is_(None),
                                TimelineCommit.seq < _target.seq,
                            )
                        ).all()
                        for _stale_commit in _stale:
                            _stale_commit.sealed_at = now
                            session.add(_stale_commit)
                        if _stale:
                            session.commit()
                    except Exception as _sweep_exc:
                        try:
                            session.rollback()
                        except Exception:
                            pass
                        logger.warning("timeline_open_commit_sweep_failed", chat_id=chat_id, error=str(_sweep_exc))
                    # Phase crossings: when the sealed turn lands the clock on a
                    # new calendar phase, run a deterministic zero-LLM off-screen
                    # pulse (schedule movement + overdue thread escalation +
                    # inline diegetic chronicle + sealed world_pulse commit).
                    try:
                        _world_row = session.get(World, chat.world_id) if chat.world_id else None
                        _cross_phase = (
                            _seal_clock.get("time_of_day") if isinstance(_seal_clock.get("time_of_day"), str) else None
                        )
                        if _world_row is not None and _cross_phase and _prev_phase and _prev_phase != _cross_phase:
                            from services.living_world_service import apply_automatic_phase_pulse

                            apply_automatic_phase_pulse(
                                session,
                                chat=chat,
                                timeline=timeline,
                                prev_phase=_prev_phase,
                                next_phase=_cross_phase,
                                next_day=_seal_clock.get("day") if isinstance(_seal_clock.get("day"), int) else 1,
                                next_tick=_seal_clock.get("tick") if isinstance(_seal_clock.get("tick"), int) else 0,
                                snapshot=snapshot,
                                location_label=_seal_clock.get("location") or chat.story_location,
                            )
                            session.commit()
                    except Exception as _cross_exc:
                        try:
                            session.rollback()
                        except Exception:
                            pass
                        logger.warning("phase_crossing_tick_failed", chat_id=chat_id, error=str(_cross_exc))
    except Exception as exc:
        try:
            session.rollback()
        except Exception:
            pass
        logger.warning("timeline_commit_seal_failed", chat_id=chat_id, error=str(exc))
    return {
        "applied": True,
        "chat_id": chat_id,
        "world_updates": world_updates,
        "memories_created": memories_created,
        "lore_created": lore_created,
        "last_updater_result": last_updater_result,
        "state_snapshot": snapshot,
    }


_STORY_GATE_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "gate_world_clock",
        (
            "dawn",
            "morning",
            "noon",
            "afternoon",
            "evening",
            "dusk",
            "night",
            "midnight",
            "hour",
            "hours",
            "next day",
            "days later",
            "sunrise",
            "sunset",
            "slept",
            "woke",
        ),
    ),
    (
        "gate_location_or_scene",
        (
            "entered",
            "arrived",
            "walked into",
            "stepped into",
            "traveled",
            "left the",
            "reached the",
            "tavern",
            "castle",
            "forest",
            "harbor",
            "hall",
            "chamber",
            "street",
            "city",
        ),
    ),
    (
        "gate_weather_environment",
        ("rain", "storm", "snow", "fog", "mist", "wind", "thunder", "sunlight", "blizzard", "heat"),
    ),
    (
        "gate_inventory_or_items",
        (
            "picked up",
            "handed",
            "gave",
            "took the",
            "drew",
            "equipped",
            "dropped",
            "lost the",
            "coin",
            "key",
            "letter",
            "blade",
            "potion",
            "relic",
            "map",
        ),
    ),
    (
        "gate_physical_condition",
        ("wounded", "bleeding", "injured", "exhausted", "healed", "bruised", "scar", "poison", "tired", "collapsed"),
    ),
    (
        "gate_character_outfit",
        ("wearing", "changed into", "cloak", "armor", "dress", "robe", "coat", "uniform", "removed"),
    ),
    (
        "gate_relationship_dynamic",
        (
            "trusted",
            "betrayed",
            "kissed",
            "embraced",
            "vowed",
            "promised",
            "argued",
            "reconciled",
            "forgave",
            "ally",
            "enemy",
        ),
    ),
    (
        "gate_quests_or_goals",
        ("quest", "mission", "objective", "goal", "vow", "search for", "must find", "promised to", "task"),
    ),
    (
        "gate_lore_discovery",
        ("ancient", "legend", "prophecy", "secret", "history", "chronicle", "forbidden", "revealed"),
    ),
    ("gate_social_status", ("bounty", "knight", "exile", "wanted", "promoted", "noble", "outlaw", "reputation")),
    ("gate_durable_memory", ("remembered", "confessed", "truth", "never forget", "swore", "secretly")),
)


def infer_story_beat_gates(prose: str) -> List[str]:
    """Infer coarse Statekeeper domains + legacy gates for a Story beat."""
    text = (prose or "").strip()
    if len(text) < 20:
        return []
    low = text.lower()
    gates: List[str] = [
        "scene_and_time",
        "characters",
        "world_and_memory",
        "gate_world_clock",
        "gate_character_mood",
        "gate_current_activity",
        "gate_scene_tone",
    ]
    for gate_key, cues in _STORY_GATE_PATTERNS:
        if any(cue in low for cue in cues) and gate_key not in gates:
            gates.append(gate_key)
    return gates


async def enqueue_story_state_updater_if_needed(
    session: Session,
    *,
    story_id: str,
    chapter_id: Optional[str] = None,
    beat_content: str = "",
    job_service: Any,
    commit_id: Optional[str] = None,
    play_origin: dict | None = None,
    elapsed_ticks: int | None = None,
    force: bool = False,
    cutaway_mode: bool = False,
    cutaway_character_names: Optional[List[str]] = None,
    cutaway_location_label: Optional[str] = None,
) -> Optional[str]:
    """Enqueue a background Statekeeper job bound to one Story beat."""
    story = session.get(Story, story_id)
    if story is None:
        return None
    commit_id, play_origin, timeline = _capture_statekeeper_binding(
        session,
        story,
        commit_id=commit_id,
        play_origin=play_origin,
        branch_id=None,
        allowed_kinds=("story_beat", "prose_beat", "cutaway_beat"),
    )
    if getattr(story, "timeline_id", None) and commit_id is None:
        return None
    cutaway_mode, cutaway_ids, cutaway_location_id, cutaway_names, cutaway_label, scope_ok = _statekeeper_cutaway_scope(
        session,
        story,
        commit_id=commit_id,
        timeline=timeline,
        requested=cutaway_mode,
        legacy_names=cutaway_character_names,
        legacy_location=cutaway_location_label,
    )
    if not scope_ok:
        return None
    if cutaway_mode:
        force = True
        cutaway_character_names = cutaway_names
        cutaway_location_label = cutaway_label
    if not force and getattr(story, "statekeeper_enabled", True) is False:
        return None

    recent_lines: List[str] = []
    source_beat = None
    if timeline is not None and commit_id:
        source_commit = session.get(TimelineCommit, commit_id)
        if source_commit is None or source_commit.timeline_id != timeline.id or source_commit.beat_id is None:
            return None
        from core.entities import StoryBeat

        source_beat = session.get(StoryBeat, source_commit.beat_id)
        if source_beat is None:
            return None
        beat_meta = source_beat.extra if isinstance(source_beat.extra, dict) else {}
        if any(beat_meta.get(key) for key in ("book_only", "skip_state_update", "needs_review", "rejected")):
            return None
        beat_audience = beat_meta.get("audience")
        if (
            isinstance(beat_audience, list)
            and "public" not in beat_audience
            and "persona" not in beat_audience
            and not cutaway_mode
        ):
            return None
        content = (source_beat.content or "").strip()
        if content:
            role_label = "Author" if source_beat.role == "user" else "Narrator"
            if cutaway_mode:
                attendees = ", ".join(cutaway_ids) or "no identified attendees"
                recent_lines.append(f"[PRIVATE OFF-SCREEN CUTAWAY; attendees={attendees}]: {content}")
            else:
                recent_lines.append(f"{role_label}: {content}")
    else:
        if chapter_id:
            chapter = session.get(StoryChapter, chapter_id)
            if chapter and isinstance(chapter.beats, list) and chapter.beats:
                for beat in chapter.beats[-6:]:
                    if isinstance(beat, dict) and (beat.get("content") or "").strip():
                        role_label = "Author" if beat.get("role") == "user" else "Narrator"
                        recent_lines.append(f"{role_label}: {(beat.get('content') or '').strip()}")
            elif chapter and (chapter.content or "").strip():
                recent_lines.append(f"Narrator: {chapter.content.strip()[-2000:]}")
        if beat_content and beat_content.strip() and (not recent_lines or beat_content.strip() not in recent_lines[-1]):
            recent_lines.append(f"Narrator: {beat_content.strip()}")
    if not recent_lines:
        return None

    combined_prose = "\n".join(recent_lines[-3:])
    triggered = list(UPDATER_GATE_KEYS) if force else infer_story_beat_gates(combined_prose)
    if not triggered:
        return None

    primary_char = None
    char_ids = story.character_ids or []
    if char_ids:
        primary_char = session.get(Character, char_ids[0])
        if timeline is not None:
            from services.world_architect.additions import scene_catalog

            _snapshot = snapshot_copy(story.state_snapshot)
            if char_ids[0] not in scene_catalog(session, timeline.world_id, _snapshot).get("characters", {}):
                primary_char = None
    char_name = primary_char.name if primary_char else (story.title or "Protagonist")
    user_name = story.persona_name or "Narrator"

    snap = _statekeeper_prompt_snapshot(
        session,
        story,
        timeline,
        character_id=primary_char.id if primary_char else None,
        cutaway_ids=cutaway_ids,
        cutaway_location_id=cutaway_location_id,
        cutaway_location_label=cutaway_location_label,
        cutaway=cutaway_mode,
    )
    clock = coerce_dict(snap.get("world_clock"))
    current_location = cutaway_location_label if cutaway_mode else clock.get("location")
    prompt = build_state_updater_prompt(
        character_name=char_name,
        user_name=user_name,
        current_location=current_location,
        current_time=clock.get("time_of_day"),
        state_snapshot=snap,
        recent_lines=recent_lines,
        triggered_gates=triggered,
        available_expressions=list((getattr(primary_char, "expressions", None) or {}).keys()) if primary_char else None,
        elapsed_ticks=elapsed_ticks,
        bound_mode=play_origin is not None,
        cutaway_mode=cutaway_mode,
        cutaway_character_ids=cutaway_ids,
        cutaway_location_label=cutaway_location_label,
    )
    prompt_chat = type(
        "StatekeeperStoryContext", (), {"story_location": current_location, "story_time": clock.get("time_of_day")}
    )()
    system_prompt, samplers = _resolve_updater_agent_prompt(
        session,
        char_name=char_name,
        user_name=user_name,
        chat=prompt_chat,
        triggered_gates=triggered,
    )

    from services.llm_workflow import build_llm_workflow

    workflow, metadata = build_llm_workflow(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
        type_="state_updater",
        story_id=story_id,
        character_id=primary_char.id if primary_char else None,
        workspace="story",
        source="state_updater",
        model=None,
        session=session,
        samplers={**samplers, "temperature": 0.2},
        background=True,
        response_format=STATE_UPDATER_SCHEMA,
        extra_metadata={
            "story_id": story_id,
            "chapter_id": chapter_id,
            "commit_id": commit_id,
            "triggered_gates": triggered,
            **({"play_origin": play_origin} if play_origin is not None else {}),
            **({"elapsed_ticks": elapsed_ticks} if elapsed_ticks is not None else {}),
            **({"cutaway_mode": True} if cutaway_mode else {}),
            **({"cutaway_character_ids": list(cutaway_ids)} if cutaway_mode else {}),
            **({"cutaway_location_id": cutaway_location_id} if cutaway_mode and cutaway_location_id else {}),
            **({"cutaway_character_names": list(cutaway_character_names)} if cutaway_character_names else {}),
            **({"cutaway_location_label": cutaway_location_label} if cutaway_location_label else {}),
        },
    )

    try:
        if play_origin is not None:
            from services.play_guard import matches_origin

            if not matches_origin(session, play_origin):
                return None
        job = await job_service.create_job(task_type="llm", workflow=workflow, metadata=metadata)
        from services.job_queue import queue_manager

        await queue_manager.enqueue(job.id, task_type="llm")
        logger.info(
            "story_state_updater_enqueued",
            story_id=story_id,
            job_id=job.id,
            triggered_gates=triggered,
        )
        return job.id
    except Exception as exc:
        logger.warning("story_state_updater_enqueue_failed", story_id=story_id, error=str(exc))
        return None


def apply_story_updater_result(
    session: Session,
    *,
    story_id: str,
    raw_text: str,
    triggered_gates: Optional[List[str]] = None,
    commit_id: Optional[str] = None,
    play_origin: dict | None = None,
    elapsed_ticks: int | None = None,
) -> Dict[str, Any]:
    """Apply Statekeeper deltas to a Story's `state_snapshot`, World Clock, and TimelineCommit."""
    try:
        return _apply_story_updater_result(
            session,
            story_id=story_id,
            raw_text=raw_text,
            triggered_gates=triggered_gates,
            commit_id=commit_id,
            play_origin=play_origin,
            elapsed_ticks=elapsed_ticks,
        )
    except Exception:
        try:
            session.rollback()
        except Exception:
            pass
        raise


def _apply_story_updater_result(
    session: Session,
    *,
    story_id: str,
    raw_text: str,
    triggered_gates: Optional[List[str]] = None,
    commit_id: Optional[str] = None,
    play_origin: dict | None = None,
    elapsed_ticks: int | None = None,
) -> Dict[str, Any]:
    deltas = parse_updater_json(raw_text)
    story = session.get(Story, story_id)
    if not story:
        return {"applied": False, "reason": "story_not_found"}
    if not deltas and play_origin is None:
        return {"applied": False, "reason": "empty_or_invalid_json"}

    now = datetime.now(timezone.utc)
    world_updates: Dict[str, Any] = {}
    applied_fields: List[str] = []
    bound = None
    staged_origin = None
    if play_origin is not None:
        from services.statekeeper_effects import (
            mark_needs_review_for_bound,
            prepare_bound_update,
            seal_superseded_commit,
        )

        bound, rejected = prepare_bound_update(
            session,
            story,
            parsed_deltas=deltas,
            triggered_gates=triggered_gates,
            commit_id=commit_id,
            play_origin=play_origin,
            elapsed_ticks=elapsed_ticks,
            cutaway_mode=False,
        )
        if rejected is not None:
            source_commit_id = commit_id or play_origin.get("head_commit_id")
            if rejected.get("world_disposition") == "superseded":
                seal_superseded_commit(session, source_commit_id, story.timeline_id)
            elif rejected.get("world_disposition") == "needs_review":
                mark_needs_review_for_bound(session, story, source_commit_id)
            session.flush()
            return rejected
        if bound is None:
            return {"applied": False, "world_disposition": "superseded"}
        if not deltas:
            return {"applied": False, "reason": "empty_or_invalid_json"}
        if (
            bound.snapshot == bound.initial_snapshot
            and not bound.events
            and bound.extra_ticks == 0
            and not bound.deltas
        ):
            return {"applied": False, "reason": "no_changes", "play_origin": bound.origin}
        try:
            from services.play_guard import claim_output, play_origin as _play_origin

            claim_output(session, bound.timeline, bound.origin)
            staged_origin = _play_origin(bound.timeline, bound.branch_id)
        except WorldConflict:
            _stale_timeline_id = bound.timeline.id
            session.rollback()
            seal_superseded_commit(session, commit_id or play_origin.get("head_commit_id"), _stale_timeline_id)
            session.flush()
            return {"applied": False, "world_disposition": "superseded"}
        deltas = bound.deltas
        snapshot = copy.deepcopy(bound.snapshot)
        if bound.events:
            applied_fields.append("world_events")
    else:
        snapshot = snapshot_copy(story.state_snapshot)

    allowed_fields = allowed_updater_fields(triggered_gates, snapshot.get("director_mode"))
    dropped_keys: List[str] = list(bound.dropped_keys) if bound is not None else []
    if allowed_fields is not None:
        dropped_keys = sorted(set(dropped_keys) | {key for key in deltas if key not in allowed_fields})
        if dropped_keys:
            deltas = {key: value for key, value in deltas.items() if key in allowed_fields}

    clock = coerce_dict(snapshot.get("world_clock"))
    prev_phase = clock.get("time_of_day") if isinstance(clock.get("time_of_day"), str) else None
    cur_location = clock.get("location") or ""
    matched_loc_id: str | None = (
        clock.get("location_id") if bound is not None else story.location_ids[0] if story.location_ids else None
    )

    # 1. Location + auto-materialize Location row inside story's world
    new_loc = deltas.get("story_location")
    if isinstance(new_loc, str) and new_loc.strip() and new_loc.strip().lower() != "null":
        loc_clean = new_loc.strip()
        if loc_clean != cur_location:
            cur_location = loc_clean
            world_updates["location"] = loc_clean
            applied_fields.append("story_location")
            matched_loc = None
            if story.world_id:
                matched_loc = session.exec(
                    select(Location)
                    .where(
                        Location.world_id == story.world_id,
                        func.lower(Location.name) == loc_clean.lower(),
                    )
                    .limit(1)
                ).first()
            if matched_loc is None and story.world_id:
                _wlocs = session.exec(select(Location).where(Location.world_id == story.world_id)).all()
                _lc_low = loc_clean.lower()
                for _wl in _wlocs:
                    if (
                        _wl.name
                        and len(_wl.name) >= 4
                        and "auto-discovered" not in (_wl.tags or [])
                        and _lc_low.startswith(_wl.name.strip().lower())
                        and len(loc_clean) > len(_wl.name.strip())
                    ):
                        matched_loc = _wl
                        if isinstance(snapshot.get("world_clock"), dict):
                            snapshot["world_clock"] = {
                                **snapshot["world_clock"],
                                "sub_location": loc_clean,
                            }
                        else:
                            snapshot["world_clock"] = {"sub_location": loc_clean}
                        break
            if matched_loc is None and snapshot.get("auto_create_locations", True):
                from services.world_ownership import link_to_world

                matched_loc = Location(
                    name=loc_clean,
                    description=deltas.get("scene_summary") or f"Discovered in story '{story.title}'.",
                    atmosphere=deltas.get("story_time") or "Atmospheric story setting",
                    tags=["auto-discovered"],
                    created_at=now,
                    updated_at=now,
                )
                if story.world_id:
                    link_to_world(session, matched_loc, story.world_id)
                session.add(matched_loc)
                session.flush()
            if matched_loc is not None:
                matched_loc_id = matched_loc.id
                world_updates["location_id"] = matched_loc.id
                existing_locs = list(story.location_ids or [])
                if matched_loc.id not in existing_locs:
                    story.location_ids = existing_locs + [matched_loc.id]

    # 2. World Clock (day, tick, phase, chronology_log)
    _clock_world = session.get(World, story.world_id) if story.world_id else None
    from services.timeline_service import (
        resolve_calendar as _resolve_clock_cal,
        snap_phase as _snap_clock_phase,
        tick_phases_for as _tick_phases_for,
    )

    _clock_cal = _resolve_clock_cal(_clock_world)
    new_time = deltas.get("story_time")
    if isinstance(new_time, str) and new_time.strip() and new_time.strip().lower() != "null":
        _hhmm = re.search(r"\b(\d{1,2}):(\d{2})\b", new_time)
        if _hhmm and _clock_cal.get("minutes_per_hour") == 60:
            _h, _m = int(_hhmm.group(1)), int(_hhmm.group(2))
            _tick = _h * 60 + _m
            if 0 <= _tick < _clock_cal["ticks_per_day"]:
                deltas["clock_tick"] = _tick
        else:
            time_clean = _snap_clock_phase(_clock_world, new_time.strip())
            if time_clean != clock.get("time_of_day"):
                clock["time_of_day"] = time_clean
                world_updates["time"] = time_clean
                applied_fields.append("story_time")

    cur_day = coerce_int(clock.get("day"), 1)
    _prior_day = cur_day
    _prior_tick = clock.get("tick")
    # Crossing baseline is the phase the clock held BEFORE this delta (the
    # story_time snap above already overwrote clock["time_of_day"], so
    # `prev_phase` no longer means that by the seal step).
    _pre_delta_phase = prev_phase
    try:
        day_delta = int(deltas.get("clock_day_delta") or 0)
    except (TypeError, ValueError, OverflowError):
        day_delta = 0
    # Finite-but-huge deltas (1e308) would push the day past any sane
    # bound; clamp before adding (PG INTEGER ceiling, audit B-6).
    day_delta = max(0, min(day_delta, 2_147_483_647))
    if day_delta > 0:
        cur_day += day_delta
        applied_fields.append("clock_day_delta")
    _new_day = max(1, min(cur_day, 2_147_483_647))
    # Monotonic tick resolution, same contract as the chat path: a
    # phase-only label keeps the prior tick inside its band and never
    # rewinds same-day to a band start behind it (see
    # `_resolve_monotonic_clock`). The old story branch kept the tick only
    # when story_time was untouched, and reset it to the band start
    # whenever the phase was re-reported.
    _delta_tick = deltas.get("clock_tick")
    if (
        isinstance(_delta_tick, int)
        and not isinstance(_delta_tick, bool)
        and 0 <= _delta_tick < _clock_cal["ticks_per_day"]
    ):
        _new_day, _new_tick, _new_phase = _resolve_monotonic_clock(
            _clock_cal,
            prior_day=_prior_day,
            prior_tick=_prior_tick,
            new_day=_new_day,
            explicit_tick=_delta_tick,
        )
        clock["tick"] = _new_tick
        clock["time_of_day"] = _new_phase
        world_updates["time"] = _new_phase
        if "story_time" not in applied_fields:
            applied_fields.append("story_time")
    else:
        _candidate_phase = _snap_clock_phase(_clock_world, clock.get("time_of_day") or prev_phase or "")
        _new_day, _new_tick, _new_phase = _resolve_monotonic_clock(
            _clock_cal,
            prior_day=_prior_day,
            prior_tick=_prior_tick,
            new_day=_new_day,
            phase_label=_candidate_phase,
        )
        if _new_phase != _candidate_phase:
            if "story_time" in applied_fields:
                applied_fields.remove("story_time")
            if world_updates.get("time") == _candidate_phase:
                world_updates.pop("time", None)
        clock["tick"] = _new_tick
        clock["time_of_day"] = _new_phase
    clock["day"] = _new_day
    clock["location"] = cur_location or clock.get("location") or "Starting Scene"

    chronology_log: List[Dict[str, Any]] = coerce_dict_list(clock.get("chronology_log"))
    chrono_event = deltas.get("chronology_event")
    if isinstance(chrono_event, str) and chrono_event.strip() and chrono_event.strip().lower() != "null":
        chronology_log.append(
            {
                "day": clock["day"],
                "tick": clock.get("tick"),
                "time": clock["time_of_day"],
                "location": clock["location"],
                "event": chrono_event.strip(),
                "timestamp": now.isoformat(),
            }
        )
    elif world_updates:
        summary_ev = deltas.get("scene_summary") or f"Story moved to {clock['location']} ({clock['time_of_day']})."
        chronology_log.append(
            {
                "day": clock["day"],
                "tick": clock.get("tick"),
                "time": clock["time_of_day"],
                "location": clock["location"],
                "event": str(summary_ev).strip(),
                "timestamp": now.isoformat(),
            }
        )
    clock["chronology_log"] = chronology_log[-50:]
    snapshot["world_clock"] = clock

    # 3. Character & Scene Snapshot Fields
    locked = set(snapshot.get("locked_fields") or [])
    for field_key in (
        "character_mood",
        "current_activity",
        "character_outfit",
        "relationship_status",
        "scene_summary",
        "emotional_tone",
        "physical_condition",
        "weather",
        "social_status",
    ):
        if field_key in locked:
            continue
        val = deltas.get(field_key)
        if isinstance(val, str) and val.strip() and val.strip().lower() != "null":
            from services.chat_utils import substitute_tavern_vars

            _story_char_id = (story.character_ids or [None])[0] if getattr(story, "character_ids", None) else None
            _char_row = session.get(Character, _story_char_id) if _story_char_id else None
            cleaned_val = substitute_tavern_vars(
                val.strip(),
                char=(_char_row.name if _char_row else "Character"),
                user=(story.persona_name or "Traveler"),
            )
            snapshot[field_key] = cleaned_val
            applied_fields.append(field_key)

    if "inventory" not in locked:
        if isinstance(deltas.get("inventory"), list):
            snapshot["inventory"] = deltas["inventory"]
            applied_fields.append("inventory")
        else:
            inv = list(snapshot.get("inventory") or [])
            inv_changed = False
            for add_item in deltas.get("inventory_add") or []:
                s = str(add_item).strip()
                if s and s not in inv:
                    inv.append(s)
                    inv_changed = True
            for rem_item in deltas.get("inventory_remove") or []:
                s = str(rem_item).strip().lower()
                new_inv = [x for x in inv if str(x).strip().lower() != s]
                if len(new_inv) != len(inv):
                    inv = new_inv
                    inv_changed = True
            if inv_changed:
                snapshot["inventory"] = inv
                applied_fields.append("inventory")

    if "quests_and_goals" not in locked and isinstance(deltas.get("quests_and_goals"), list):
        snapshot["quests_and_goals"] = [str(q).strip() for q in deltas["quests_and_goals"] if str(q).strip()]
        applied_fields.append("quests_and_goals")

    # 4. Relationships update
    rels_update = deltas.get("relationships_update")
    if isinstance(rels_update, list) and rels_update:
        current_rels = coerce_dict_list(snapshot.get("relationships"))
        rel_by_target = {
            str(r.get("target_name") or "").strip().lower(): dict(r)
            for r in current_rels
            if isinstance(r, dict) and r.get("target_name")
        }
        for r_up in rels_update:
            if not isinstance(r_up, dict):
                continue
            t_name = str(r_up.get("target_name") or "").strip()
            if not t_name:
                continue
            key = t_name.lower()
            entry = rel_by_target.get(key) or {"target_name": t_name, "target_type": "character", "affinity": 50}
            if r_up.get("status"):
                entry["status"] = str(r_up["status"]).strip()
            if isinstance(r_up.get("affinity"), (int, float)):
                entry["affinity"] = max(0, min(100, int(r_up["affinity"])))
            rel_by_target[key] = entry
        snapshot["relationships"] = list(rel_by_target.values())
        if bound is not None:
            for relationship in snapshot["relationships"]:
                if isinstance(relationship, dict) and "audience" not in relationship:
                    relationship["audience"] = list(bound.source_audience)
        applied_fields.append("relationships")

    # 5. Lore discovery
    lore_created = 0
    new_lore = deltas.get("new_lore")
    if isinstance(new_lore, list) and new_lore:
        if bound is None:
            target_lb_id = (story.lorebook_ids or [None])[0]
        else:
            from services.world_architect.additions import catalog_at

            active_catalog = catalog_at(
                session,
                bound.timeline.world_id,
                snapshot.get("world_revision", 0),
                kinds=("lorebook",),
            )
            active_book_ids = set(active_catalog.get("lorebooks", {}))
            target_lb_id = next((book_id for book_id in (story.lorebook_ids or []) if book_id in active_book_ids), None)
        if bound is None and not target_lb_id and story.world_id:
            from services.world_onboarding_service import ensure_canon_book

            if _clock_world is not None:
                target_lb_id = ensure_canon_book(session, _clock_world).id
        if target_lb_id:
            from services.timeline_service import current_head_seq

            _story_tl_id = bound.timeline.id if bound is not None else getattr(story, "timeline_id", None)
            _story_tl_seq = bound.commit.seq if bound is not None else current_head_seq(session, _story_tl_id)
            for item in new_lore[:3]:
                if not isinstance(item, dict):
                    continue
                content = str(item.get("content") or "").strip()
                keys = coerce_string_list(item.get("keys"))
                if not content or not keys:
                    continue
                entry = LorebookEntry(
                    lorebook_id=target_lb_id,
                    keys=keys,
                    content=content,
                    category=str(item.get("category") or "lore"),
                    tags=(
                        ["auto-discovered", "story-statekeeper"]
                        if bound is None
                        else ["auto-discovered", "story-statekeeper", "scope:timeline"]
                    ),
                    timeline_id=_story_tl_id,
                    commit_seq=_story_tl_seq,
                    created_at=now,
                    updated_at=now,
                )
                session.add(entry)
                lore_created += 1
            if lore_created:
                applied_fields.append("new_lore")

    # 5b. Canonical living-world deltas (npc_whereabouts, npc_schedule_overrides,
    # location_states, world_flags, consequence_threads, scene_extras, lens_state)
    # merged through the single TimelineState module.
    _lw_delta_keys = (
        "npc_whereabouts",
        "npc_schedule_overrides",
        "location_states",
        "world_flags",
        "consequence_threads",
        "scene_extras",
        "lens_state",
        "factions",
    )
    _lw_deltas = {k: deltas[k] for k in _lw_delta_keys if k in deltas and deltas[k]}
    if _lw_deltas:
        from services.timeline_state import merge_state_deltas

        snapshot = merge_state_deltas(
            snapshot,
            _lw_deltas,
            day=clock.get("day") if isinstance(clock.get("day"), int) else 1,
            phase=clock.get("time_of_day") if isinstance(clock.get("time_of_day"), str) else None,
        )
        for _k in _lw_deltas:
            if _k not in applied_fields:
                applied_fields.append(_k)

    if bound is not None and "scene_summary" in applied_fields and not bound.cutaway:
        snapshot["scene_summary_audience"] = list(bound.source_audience)
    last_updater_result = {
        "applied": True,
        "timestamp": now.isoformat(),
        "triggered_gates": list(triggered_gates or []),
        "applied_fields": applied_fields,
        "dropped_keys": dropped_keys,
        "world_updates": world_updates,
        "lore_created": lore_created,
        **({"summary": "Off-screen developments recorded."} if bound is not None and bound.cutaway else {}),
        "deltas": {} if bound is not None and bound.cutaway else deltas,
    }
    snapshot["last_updater_result"] = last_updater_result
    snapshot["statekeeper_updated_at"] = now.isoformat()
    snapshot["last_triggered_gates"] = list(triggered_gates or [])

    story.state_snapshot = snapshot
    story.updated_at = now
    session.add(story)
    if bound is None:
        session.commit()
    else:
        session.flush()

    if bound is not None:
        from services import timeline_service as _ts_bound_story
        from services.turn_store import attach_events, stage_moment
        from services.play_guard import play_origin as _origin_after_write
        from services.world_knowledge import visible_events

        summary = (
            "A private Meanwhile scene occurred."
            if bound.cutaway
            else str(snapshot.get("scene_summary") or "Story state updated.").strip()
        )
        _clock_after = coerce_dict(snapshot.get("world_clock"))
        if bound.commit.sealed_at is None:
            wrapper = (
                {
                    key: bound.commit.snapshot_after[key]
                    for key in ("memory", "chapter_id", "beat_id")
                    if key in bound.commit.snapshot_after
                }
                if isinstance(bound.commit.snapshot_after, dict)
                else {}
            )
            wrapper["memory"] = story.memory
            wrapper["state_snapshot"] = copy.deepcopy(snapshot)
            if bound.events:
                attach_events(bound.commit, snapshot, bound.events)
            wrapper["state_snapshot"] = copy.deepcopy(snapshot)
            result_commit = (
                _ts_bound_story.seal_commit(
                    session,
                    bound.commit,
                    snapshot_after=wrapper,
                    clock_day=_clock_after.get("day") if type(_clock_after.get("day")) is int else None,
                    clock_phase=_clock_after.get("time_of_day"),
                    clock_tick=_clock_after.get("tick") if type(_clock_after.get("tick")) is int else None,
                    clock_location_id=_clock_after.get("location_id"),
                    clock_location_label=_clock_after.get("location"),
                    summary=summary,
                )
                or bound.commit
            )
            if "location_id" in _clock_after:
                result_commit.clock_location_id = _clock_after.get("location_id")
            if "location" in _clock_after:
                result_commit.clock_location_label = _clock_after.get("location")
        else:
            result_commit = stage_moment(
                session,
                bound.timeline,
                snapshot,
                bound.events,
                kind="state_updater",
                summary=summary,
            )
        story.state_snapshot = copy.deepcopy(snapshot)
        session.add(story)
        session.flush()
        session.commit()
        staged_origin = _origin_after_write(bound.timeline, bound.branch_id)
        return {
            "applied": True,
            "story_id": story_id,
            "world_updates": world_updates,
            "lore_created": lore_created,
            "applied_fields": applied_fields,
            "state_snapshot": snapshot,
            "commit_id": result_commit.id,
            "play_origin": staged_origin,
            "events": visible_events(result_commit.world_events or [], viewer="persona"),
        }

    # 6. Stamp the Story timeline commit + phase-crossing world_tick
    try:
        from services import timeline_service

        timeline = timeline_service.timeline_for_story(session, story)
        if timeline is not None:
            target_commit = (
                session.get(TimelineCommit, commit_id)
                if commit_id
                else (
                    timeline_service.latest_commit(session, timeline, kind="story_beat")
                    or timeline_service.head_commit(session, timeline)
                )
            )
            if target_commit is not None and target_commit.timeline_id == timeline.id:
                existing_snap = (
                    copy.deepcopy(target_commit.snapshot_after)
                    if isinstance(target_commit.snapshot_after, dict)
                    else {}
                )
                existing_snap["state_snapshot"] = copy.deepcopy(snapshot)
                existing_snap["memory"] = story.memory
                target_commit.snapshot_after = existing_snap
                target_commit.clock_day = clock.get("day")
                target_commit.clock_phase = clock.get("time_of_day")
                target_commit.clock_tick = clock.get("tick")
                if matched_loc_id:
                    target_commit.clock_location_id = matched_loc_id
                target_commit.clock_location_label = clock.get("location")
                if target_commit.sealed_at is None:
                    target_commit.sealed_at = now
                if snapshot.get("scene_summary"):
                    target_commit.summary = snapshot["scene_summary"]
                session.add(target_commit)
                session.commit()

                cross_phase = clock.get("time_of_day") if isinstance(clock.get("time_of_day"), str) else None
                if (
                    _clock_world is not None
                    and cross_phase
                    and cross_phase in _tick_phases_for(_clock_world)
                    and _pre_delta_phase != cross_phase
                ):
                    timeline_service.append_commit(
                        session,
                        timeline,
                        kind="world_tick",
                        snapshot_after={"memory": story.memory, "state_snapshot": copy.deepcopy(snapshot)},
                        clock_day=clock.get("day"),
                        clock_phase=cross_phase,
                        clock_tick=clock.get("tick"),
                        clock_location_id=matched_loc_id,
                        clock_location_label=clock.get("location"),
                        summary=f"Phase crossing: {cross_phase}",
                        sealed=True,
                    )
                    session.commit()
    except Exception as exc:
        try:
            session.rollback()
        except Exception:
            pass
        logger.warning("story_timeline_commit_seal_failed", story_id=story_id, error=str(exc))

    return {
        "applied": True,
        "story_id": story_id,
        "world_updates": world_updates,
        "lore_created": lore_created,
        "applied_fields": applied_fields,
        "state_snapshot": snapshot,
    }
