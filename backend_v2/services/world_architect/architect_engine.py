"""3-Wave Parallel World Architect, Deep Encyclopedia Lorebook Generator & Lore Overseer Engine.

Wave 1 — Canonical Anchor:
  Unconditionally resolves real in-world character names/aliases (e.g. "Shy girlfriend" -> "Yuna"),
  splits plural/collective NPCs (e.g. "Yuna's Parents" -> "Yuna's Mother", "Yuna's Father"),
  and synthesizes a rich, grounded World Persona (zero "Protagonist / Companion" boilerplate).

Wave 2 — Parallel Focused Micro-Passes (Uncapped Provider Output Tokens):
  Runs focused LLM passes concurrently via `asyncio.gather`:
  - Batched Scenario Authoring (original evocative Titles + rich Teaser Premises, zero copy-paste)
  - 6-Domain Encyclopedia Lorebook Expansion (6 parallel domain passes x 6 rich multi-paragraph
    triggered entries = 30-45 total entries, all `always_on: false` for Embeddings + Reranker RAG)

Wave 3 — Lore Overseer (Judge Agent `builtin-lore-overseer`):
  Audits the assembled World against the Livability Rubric and dispatches targeted parallel
  micro-passes for concrete gaps (1 capped cycle).

Also provides `reroll_world_from_scratch(session, world_id)` for the single-click Full Reroll
action on World Hub, regenerating the entire world cleanly and refreshing all embedding spaces.
"""

from __future__ import annotations

import asyncio
import copy
import re
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field
from sqlmodel import Session, select

import config as app_config
from core.entities import (
    Character,
    Location,
    Lorebook,
    LorebookEntry,
    Persona,
    Scenario,
    World,
    WorldEdge,
)
from core.exceptions import ValidationError
from core.pipeline_limits import STRUCTURED_LLM_REPAIR_TIMEOUT_SECONDS
from infrastructure.logging import get_logger
from services.structured_llm import run_structured_json

logger = get_logger("world_architect")


# ── Pydantic Schemas for Validated Structured Passes ────────────────────────


class AnchorIdentityResult(BaseModel):
    canonical_character_name: str = ""
    aliases: list[str] = Field(default_factory=list)
    persona_name: str = ""
    persona_description: str = ""
    is_modern_setting: bool = False
    era_name: str = ""


class ScenarioBatchItem(BaseModel):
    index: int
    title: str
    premise: str
    location_name: str = ""
    phase: str = ""


class ScenarioBatchResult(BaseModel):
    scenarios: list[ScenarioBatchItem] = Field(default_factory=list)


class DeepLoreEntrySpec(BaseModel):
    title: str = ""
    keys: list[str] = Field(default_factory=list)
    category: str = "lore"
    content: str = ""


class DeepLoreDomainResult(BaseModel):
    entries: list[DeepLoreEntrySpec] = Field(default_factory=list)


class MissingLocationSpec(BaseModel):
    name: str
    purpose: str = ""


class CastIssueSpec(BaseModel):
    current_name: str
    action: str = "rename"  # "rename" | "split" | "demote"
    suggested_names: list[str] = Field(default_factory=list)
    reason: str = ""


class OverseerAuditResult(BaseModel):
    score: int = 7
    verdict: str = ""
    missing_locations: list[MissingLocationSpec] = Field(default_factory=list)
    missing_lore_topics: list[str] = Field(default_factory=list)
    thin_locations: list[str] = Field(default_factory=list)
    cast_issues: list[CastIssueSpec] = Field(default_factory=list)


# ── 6 Encyclopedia Lorebook Domains (6 x 6 = ~36 entries -> 30-45 target) ───

DEEP_LOREBOOK_DOMAINS: list[tuple[str, str, str]] = [
    (
        "geography",
        "Geography, Districts, Transit & Hidden Landmarks",
        "Neighborhoods, transit lines, side streets, parks, rooftops, weather quirks, architectural details, and local geography that ground scenes in a real lived-in space.",
    ),
    (
        "culture",
        "Daily Life, Routines, Customs & Local Culture",
        "Everyday schedules, commuting rhythms, cultural habits, study/work life, shopping routines, festivals, and how ordinary residents spend mornings, afternoons, and late nights.",
    ),
    (
        "institutions",
        "Institutions, Factions, Schools, Workplaces & Economy",
        "Schools, universities, clubs, guilds, local businesses, part-time jobs, authorities, civic rules, costs of living, and organizational structures that shape daily constraints.",
    ),
    (
        "hangouts",
        "Food, Cafes, Third-Places, Shops & Nightlife",
        "Local cafes, bakeries, convenience stores, izakayas/taverns, bookstores, arcades, signature dishes, seasonal snacks, and third-places where people gather, study, or unwind.",
    ),
    (
        "history",
        "History, Traditions, Seasons & Local Folklore",
        "How this setting came to be, seasonal transitions (cherry blossoms, rainy season, winter, harvests, holidays), neighborhood legends, old landmarks, and shared memories.",
    ),
    (
        "social",
        "Unspoken Social Rules, Etiquette, Slang, Rumors & Secrets",
        "Unwritten etiquette, dating/friendship norms, local slang or idioms, gossip circles, neighborhood rumors, subtle tensions, and small everyday secrets that spark natural roleplay hooks.",
    ),
]


# ── Deterministic Guards & Name Extractors ──────────────────────────────────

_COLLECTIVE_SKIP_RE = re.compile(
    r"^(?:the\s+)?(?:students|classmates|teachers|guards|soldiers|villagers|townsfolk|crowd|pedestrians|citizens|merchants|outlaws|bandits|customers|clients|staff|neighbors|neighbours|patrons)$",
    re.IGNORECASE,
)

_PARENTS_RE = re.compile(r"^(.+?)['’]s\s+parents$", re.IGNORECASE)
_TWINS_OR_SIBLINGS_RE = re.compile(r"^(.+?)['’]s\s+(?:siblings|brothers|sisters)$", re.IGNORECASE)

_EXPLICIT_NAME_RE = re.compile(
    r"(?:^|\n)\s*(?:[-*•]\s*)?\*{0,2}(?:full\s+name|name|given\s+name|character\s+name)\*{0,2}\s*[:=]\s*\*{0,2}[\"']?([A-Za-z][A-Za-z0-9'’.\- ]{1,38})[\"']?\*{0,2}(?:\s*(?:\(|,|\n|$))",
    re.IGNORECASE,
)
_HEADING_IDENTITY_RE = re.compile(
    r"(?:^|\n)\s*#{1,3}\s+([A-Z][a-zA-Z'’\-]{1,24})\s+(?:Identity|Profile|Overview|Bio|Character)\b"
)
_NAMED_IN_PROSE_RE = re.compile(r"\b(?:(?:her|his|their)\s+name\s+is|named|called)\s+([A-Z][a-zA-Z'’\-]{2,24})\b")


def _scrub_old_name_on_character(ch: Character, old_name: str, new_name: str) -> None:
    """Replace stale pre-rename trope titles (e.g. 'Shy girlfriend') inside summary, schedule, and card_metadata."""
    old = (old_name or "").strip()
    new = (new_name or "").strip()
    if not old or not new or old.lower() == new.lower():
        return
    pat = re.compile(re.escape(old), re.IGNORECASE)

    def _deep_scrub(obj: Any) -> Any:
        if isinstance(obj, str):
            return pat.sub(new, obj)
        if isinstance(obj, list):
            return [_deep_scrub(v) for v in obj]
        if isinstance(obj, dict):
            return {k: _deep_scrub(v) for k, v in obj.items()}
        return obj

    if ch.summary and pat.search(ch.summary):
        ch.summary = pat.sub(new, ch.summary)
    if isinstance(ch.card_metadata, dict) and ch.card_metadata:
        ch.card_metadata = _deep_scrub(ch.card_metadata)
    if isinstance(ch.schedule, list) and ch.schedule:
        ch.schedule = _deep_scrub(ch.schedule)


def extract_explicit_character_name(description: str) -> str:
    """Deterministic safety net: extract explicit `Name: Yuna` or `# Yuna Identity` from card text."""
    text = (description or "").strip()
    if not text:
        return ""
    for pattern in (_EXPLICIT_NAME_RE, _HEADING_IDENTITY_RE, _NAMED_IN_PROSE_RE):
        m = pattern.search(text)
        if m:
            candidate = m.group(1).strip().strip("*_:\"'")
            if candidate and not _is_generic_or_title_char_name(candidate) and len(candidate) <= 36:
                return candidate
    return ""


def split_plural_or_collective_npc(name: str) -> list[str]:
    """Resolve ambiguous plural/collective NPC labels into distinct individuals (or `[]` to skip)."""
    clean = (name or "").strip()
    if not clean:
        return []
    if _COLLECTIVE_SKIP_RE.match(clean):
        return []
    m_par = _PARENTS_RE.match(clean)
    if m_par:
        owner = m_par.group(1).strip()
        return [f"{owner}'s Mother", f"{owner}'s Father"]
    if _TWINS_OR_SIBLINGS_RE.match(clean):
        return []
    return [clean]


def _is_generic_or_title_char_name(name: str) -> bool:
    low = (name or "").strip().lower()
    if not low:
        return True
    if len(low.split()) >= 5:
        return True
    generic_prefixes = (
        "shy ",
        "tsundere ",
        "yandere ",
        "kuudere ",
        "your ",
        "my ",
        "the ",
        "a ",
        "isekai",
        "you got ",
        "s-class ",
        "sweet ",
        "cold ",
        "quiet ",
        "nerdy ",
        "bully ",
    )
    generic_nouns = (
        "girlfriend",
        "boyfriend",
        "roommate",
        "classmate",
        "neighbor",
        "neighbour",
        "step-sister",
        "stepsister",
        "childhood friend",
        "senpai",
        "boss",
        "coworker",
        "stranger",
        "princess",
        "maid",
    )
    if any(low.startswith(p) for p in generic_prefixes):
        return True
    if low in generic_nouns or any(low.endswith(f" {n}") for n in generic_nouns):
        return True
    return False


def _is_generic_persona_name(name: str, desc: str = "") -> bool:
    low = (name or "").strip().lower()
    if not low or low in (
        "protagonist / companion",
        "protagonist",
        "companion",
        "player",
        "user",
        "traveler",
    ):
        return True
    if low.endswith(" protagonist") or "central counterpart interacting with" in (desc or "").lower():
        return True
    return False


def _needs_scenario_rewrite(scen: dict[str, Any]) -> bool:
    title = str(scen.get("title") or scen.get("name") or "").strip()
    desc = str(scen.get("description") or "").strip()
    if not title or title.lower().startswith("scenario #") or len(title) > 58:
        return True
    if title.startswith("*") or desc.startswith("Alternate opening scenario for "):
        return True
    if not desc or len(desc) < 40:
        return True
    return False


# ── Deep Encyclopedia Lorebook Generator (6 Parallel Domains -> 30-45 Entries) ─


async def generate_deep_lorebook_entries(
    session: Session,
    *,
    world_name: str,
    world_description: str,
    cast_summary: str,
    location_names: list[str],
    existing_entries: list[dict[str, Any]] | None = None,
    entries_per_domain: int = 6,
) -> list[dict[str, Any]]:
    """Run 6 parallel domain passes to produce 30-45 encyclopedia-scale triggered lorebook entries.

    All generated entries are `always_on=False`, `enabled=True` so 3072-dim Embeddings +
    Hybrid RRF + CPU Reranker pulls only the 3-5 relevant entries per roleplay turn.
    """
    sys_prompt = (
        app_config.get_config().get("system_prompts", {}).get("deep_lorebook_domain")
        or app_config.DEFAULT_CONFIG["system_prompts"]["deep_lorebook_domain"]
    )

    # Keys already present in existing entries: generated entries whose keys
    # are all duplicates of these are dropped at merge time (audit D-3 —
    # this set was built but never read).
    existing_keys_seen: set[str] = set()
    for ex in existing_entries or []:
        for k in ex.get("keys") or []:
            kl = str(k).strip().lower()
            if len(kl) >= 3:
                existing_keys_seen.add(kl)

    async def _run_domain(category: str, domain_title: str, domain_focus: str) -> list[dict[str, Any]]:
        user_msg = (
            f"World Name: {world_name}\n"
            f"World Overview:\n{world_description}\n\n"
            f"Cast Context:\n{cast_summary}\n\n"
            f"Known Locations: {', '.join(location_names) if location_names else 'None listed yet'}\n\n"
            f"TARGET DOMAIN: {domain_title}\n"
            f"DOMAIN FOCUS: {domain_focus}\n\n"
            f"Write EXACTLY {entries_per_domain} distinct, richly detailed, encyclopedia-grade lorebook entries "
            f"for this domain. Each entry MUST have:\n"
            f"- title: concise 2-6 word encyclopedia topic title\n"
            f"- keys: 4-8 concrete lowercase trigger keywords/phrases players or characters would naturally mention\n"
            f"- category: '{category}'\n"
            f"- content: 2-3 vivid, concrete, atmospheric paragraphs (150-300 words each) in neutral third person "
            f"(NEVER use 'you'/'your'/'{{{{user}}}}'). Pack in authentic sensory details, local habits, concrete names, "
            f"and playable hooks that enrich roleplay in {world_name}."
        )
        res = await run_structured_json(
            session,
            schema_model=DeepLoreDomainResult,
            system_prompt=sys_prompt,
            user_content=user_msg,
            temperature=0.35,
            timeout=STRUCTURED_LLM_REPAIR_TIMEOUT_SECONDS,
        )
        if res is None or not res.entries:
            return []

        out: list[dict[str, Any]] = []
        for item in res.entries:
            body = (item.content or "").strip()
            if len(body) < 60:
                continue
            raw_keys = [str(k).strip() for k in (item.keys or []) if str(k).strip()]
            if item.title.strip() and item.title.strip().lower() not in {k.lower() for k in raw_keys}:
                raw_keys.insert(0, item.title.strip())
            if not raw_keys:
                raw_keys = [domain_title.split(",")[0].strip()]
            out.append(
                {
                    "title": item.title.strip(),
                    "keys": raw_keys[:10],
                    "content": body,
                    "category": item.category.strip() or category,
                    "enabled": True,
                    "constant": False,
                    "always_on": False,
                    "tags": ["deep-lore", category],
                }
            )
        return out

    domain_tasks = [_run_domain(cat, title, focus) for cat, title, focus in DEEP_LOREBOOK_DOMAINS]
    domain_results = await asyncio.gather(*domain_tasks, return_exceptions=True)

    merged: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for res in domain_results:
        if isinstance(res, Exception) or not isinstance(res, list):
            continue
        for entry in res:
            tkey = (entry.get("title") or (entry.get("keys") or [""])[0]).strip().lower()
            if tkey and tkey in seen_titles:
                continue
            _ekeys = {str(k).strip().lower() for k in (entry.get("keys") or [])}
            if _ekeys and _ekeys <= existing_keys_seen:
                continue
            if tkey:
                seen_titles.add(tkey)
            entry.pop("title", None)
            merged.append(entry)
    return merged


# ── Wave 1 + Wave 2 + Wave 3 Blueprint Enrichment ───────────────────────────


async def apply_three_wave_enrichment(
    session: Session,
    blueprint: dict[str, Any],
) -> dict[str, Any]:
    """Run Wave 1 (Anchor), Wave 2 (Scenarios + 30-45 Encyclopedia Lorebook), and Wave 3 (Overseer)."""
    from services.world_onboarding_service import (
        _clean_location_name,
        _enforce_neutral_setting_text,
        _find_neutrality_violations,
        _run_field_text,
    )

    world_bp = blueprint.get("world") or {}
    chars_bp = blueprint.get("characters") or []
    locs_bp = blueprint.get("locations") or []
    scens_bp = blueprint.get("scenarios") or []
    persona_bp = blueprint.get("persona") or {}
    sec_npcs = blueprint.get("secondary_npcs") or []
    lore_bp = blueprint.get("lorebook") or {}

    if not chars_bp:
        return blueprint

    primary_char = chars_bp[0]
    world_name = str(world_bp.get("name") or "World").strip()
    world_desc = str(world_bp.get("description") or "").strip()

    # ── WAVE 1: Canonical Identity, Tailored Persona & Plural NPC Splitting ──
    cleaned_sec: list[dict[str, Any]] = []
    seen_npc_names = {str(c.get("name") or "").strip().lower() for c in chars_bp}
    for npc in sec_npcs:
        if not isinstance(npc, dict):
            continue
        expanded = split_plural_or_collective_npc(str(npc.get("name") or ""))
        for indiv_name in expanded:
            if indiv_name.lower() in seen_npc_names:
                continue
            seen_npc_names.add(indiv_name.lower())
            cleaned_sec.append({**npc, "name": indiv_name})
    blueprint["secondary_npcs"] = cleaned_sec

    # 1b. Unconditional Canonical Anchor LLM pass (never skips on prefix heuristics)
    anchor_user = (
        f"World: {world_name}\n"
        f"World Description:\n{world_desc[:2500]}\n\n"
        f"Card Name: {primary_char.get('name')}\n"
        f"Character Description:\n{str(primary_char.get('description') or '')[:2500]}\n\n"
        f"Character Personality:\n{str(primary_char.get('personality') or '')[:2500]}\n\n"
        f"Opening Message:\n{str(primary_char.get('first_mes') or '')[:2500]}"
    )
    anchor = await run_structured_json(
        session,
        schema_model=AnchorIdentityResult,
        system_prompt=(
            "You are Wave 1 of the World Architect. Extract:\n"
            "1. canonical_character_name: the character's actual in-world given name (e.g. 'Yuna' instead of "
            "'Shy girlfriend', 'Megumi' instead of \"S-Class Hero 'Comet'\"). Keep the existing name ONLY if it is "
            "already a real proper name or if this is a pure world/narrator card.\n"
            "2. aliases: any nicknames, tropes, or hero titles.\n"
            "3. persona_name & persona_description: a grounded, vivid, world-specific role and 1-2 paragraph profile "
            "for the player's persona (e.g. 'University Boyfriend', 'Next-Door Neighbor', 'Hired Adventurer') — "
            "NEVER 'Protagonist / Companion'.\n"
            "4. is_modern_setting & era_name: true if contemporary/modern Earth (leave era_name empty), false if "
            "fantasy/sci-fi/historical."
        ),
        user_content=anchor_user,
        temperature=0.2,
    )
    if anchor is not None:
        if (
            len(chars_bp) == 1
            and primary_char.get("presence_kind", "person") == "person"
            and anchor.canonical_character_name.strip()
            and len(anchor.canonical_character_name.strip()) <= 44
            and not _is_generic_or_title_char_name(anchor.canonical_character_name)
        ):
            if _is_generic_or_title_char_name(str(primary_char.get("name") or "")):
                primary_char["name"] = anchor.canonical_character_name.strip()
        if anchor.persona_name.strip() and not _is_generic_persona_name(anchor.persona_name):
            persona_bp["name"] = anchor.persona_name.strip()
            persona_bp["create"] = True
        if anchor.persona_description.strip():
            persona_bp["description"] = anchor.persona_description.strip()
        if anchor.is_modern_setting and isinstance(world_bp.get("calendar"), dict):
            world_bp["calendar"]["era_name"] = ""
        elif (
            anchor.era_name.strip()
            and isinstance(world_bp.get("calendar"), dict)
            and not world_bp["calendar"].get("era_name")
        ):
            world_bp["calendar"]["era_name"] = anchor.era_name.strip()

    # Deterministic safety net if card title is STILL a generic trope like "Shy girlfriend"
    if (
        len(chars_bp) == 1
        and primary_char.get("presence_kind", "person") == "person"
        and _is_generic_or_title_char_name(str(primary_char.get("name") or ""))
    ):
        extracted = extract_explicit_character_name(str(primary_char.get("description") or ""))
        if extracted:
            primary_char["name"] = extracted

    # ── WAVE 2: Parallel Focused Micro-Passes (Scenarios + Deep 30-45 Lorebook) ──
    loc_names = [str(l.get("name") or "").strip() for l in locs_bp if isinstance(l, dict) and l.get("name")]
    cal = world_bp.get("calendar") if isinstance(world_bp.get("calendar"), dict) else {}
    phase_names = [
        p["name"] if isinstance(p, dict) and p.get("name") else str(p) for p in (cal.get("phases") or []) if p
    ] or ["Dawn", "Morning", "Midday", "Afternoon", "Evening", "Night"]

    stale_indices = [i for i, sc in enumerate(scens_bp) if isinstance(sc, dict) and _needs_scenario_rewrite(sc)]

    async def _enrich_scenario_chunk(chunk_idxs: list[int]) -> None:
        lines = []
        for idx in chunk_idxs:
            sc = scens_bp[idx]
            greeting = str(sc.get("first_mes") or sc.get("prompt_template") or sc.get("description") or "")
            lines.append(f"Index {idx}:\n{greeting}")
        user_msg = (
            f"World: {world_name}\n"
            f"Cast: {', '.join(str(c.get('name') or '') for c in chars_bp)}\n"
            f"Locations: {', '.join(loc_names) or 'Starting Scene'}\n"
            f"Phases: {', '.join(phase_names)}\n\n"
            "Write an evocative 2-6 word Title and a rich 2-3 sentence third-person teaser Premise "
            "(NEVER copy-paste the raw greeting or use 'Alternate opening scenario for...') for each:\n\n"
            + "\n\n---\n\n".join(lines)
        )
        res = await run_structured_json(
            session,
            schema_model=ScenarioBatchResult,
            system_prompt=(
                "You are a narrative scenario editor. For each greeting index, write an original short Title, "
                "a vivid 2-3 sentence teaser Premise, the best matching Location from the provided list, and the best Phase."
            ),
            user_content=user_msg,
            temperature=0.3,
        )
        if res is None:
            return
        for item in res.scenarios:
            if 0 <= item.index < len(scens_bp):
                target = scens_bp[item.index]
                if item.title.strip():
                    target["title"] = item.title.strip()
                if item.premise.strip():
                    target["description"] = item.premise.strip()
                if item.location_name.strip():
                    target["location_name"] = item.location_name.strip()
                if item.phase.strip():
                    target["start_phase"] = item.phase.strip()

    wave2_tasks = []
    if stale_indices:
        for i in range(0, min(len(stale_indices), 25), 5):
            wave2_tasks.append(_enrich_scenario_chunk(stale_indices[i : i + 5]))

    existing_entries = list(lore_bp.get("entries") or [])
    cast_summary = "\n".join(f"- {c.get('name')}: {str(c.get('description') or '')[:1200]}" for c in chars_bp)

    deep_lore_coro = None
    if len(existing_entries) < 28:
        deep_lore_coro = generate_deep_lorebook_entries(
            session,
            world_name=world_name,
            world_description=world_desc,
            cast_summary=cast_summary,
            location_names=loc_names,
            existing_entries=existing_entries,
            entries_per_domain=6,
        )
        wave2_tasks.append(deep_lore_coro)

    if wave2_tasks:
        w2_results = await asyncio.gather(*wave2_tasks, return_exceptions=True)
        if deep_lore_coro is not None and w2_results:
            deep_entries = w2_results[-1]
            if isinstance(deep_entries, list) and deep_entries:
                existing_entries.extend(deep_entries)
                lore_bp["create"] = True
                lore_bp["name"] = lore_bp.get("name") or f"{world_name} Lorebook"
                lore_bp["entries"] = existing_entries
                blueprint["lorebook"] = lore_bp

    # ── WAVE 3: Lore Overseer Judge Pass (1 Capped Gap-Repair Cycle) ──
    cast_names = [str(c.get("name") or "") for c in chars_bp] + [str(n.get("name") or "") for n in cleaned_sec]
    overseer_prompt = (
        app_config.get_config().get("system_prompts", {}).get("lore_overseer_audit")
        or app_config.DEFAULT_CONFIG["system_prompts"]["lore_overseer_audit"]
    )
    overseer_input = (
        f"World: {world_name}\n"
        f"World Description ({len(world_desc)} chars):\n{world_desc}\n\n"
        f"Calendar Era: {cal.get('era_name')!r}\n"
        f"Cast: {cast_names}\n"
        f"Locations ({len(locs_bp)}): "
        + ", ".join(f"{l.get('name')} ({len(str(l.get('description') or ''))} chars)" for l in locs_bp)
        + f"\nLorebook Entries: {len(lore_bp.get('entries') or [])}\n"
        + f"Scenarios: {len(scens_bp)}"
    )
    audit = await run_structured_json(
        session,
        schema_model=OverseerAuditResult,
        system_prompt=overseer_prompt,
        user_content=overseer_input,
        temperature=0.25,
    )

    if audit is not None:
        repair_tasks = []
        existing_loc_low = {str(l.get("name") or "").strip().lower() for l in locs_bp}
        add_locs = [
            ml
            for ml in audit.missing_locations
            if ml.name.strip() and _clean_location_name(ml.name).lower() not in existing_loc_low
        ][: max(0, 5 - len(locs_bp))]

        async def _write_missing_location(spec: MissingLocationSpec) -> dict[str, Any] | None:
            lname = _clean_location_name(spec.name)
            txt = await _run_field_text(
                session,
                system_prompt=(
                    "Write a rich, atmospheric 2-3 paragraph encyclopedia description of this location in third person. "
                    "Focus on physical architecture, lighting across times of day, sensory details, textures, and ordinary public life. "
                    "NEVER use 'you'/'your' or mention specific cast members."
                ),
                user_content=f"World: {world_name}\nSetting:\n{world_desc}\nLocation: {lname}\nRole: {spec.purpose}",
                floor=1200,
            )
            desc = await _enforce_neutral_setting_text(
                session,
                kind="location",
                label=lname,
                text=(txt or spec.purpose or f"A daily-life setting in {world_name}.").strip(),
                character_names=cast_names,
                max_len=None,
            )
            return {
                "name": lname,
                "description": desc,
                "atmosphere": spec.purpose or f"Everyday atmosphere of {world_name}",
                "tags": ["overseer-added", "world location"],
                "default_time": cal.get("phases", [{}])[0].get("name", "Morning") if cal.get("phases") else "Morning",
                "image_prompt": f"scenic environment art of {lname} in {world_name}, detailed architecture, atmospheric lighting, no characters",
                "selected": True,
            }

        for ml in add_locs:
            repair_tasks.append(("add_loc", _write_missing_location(ml)))

        if repair_tasks:
            coros = [coro for _, coro in repair_tasks]
            results = await asyncio.gather(*coros, return_exceptions=True)
            for (kind_tag, _), res in zip(repair_tasks, results):
                if isinstance(res, Exception) or not res:
                    continue
                if kind_tag == "add_loc":
                    locs_bp.append(res)

        for l_item in locs_bp:
            ld = str(l_item.get("description") or "").strip()
            ln = str(l_item.get("name") or "")
            if ld and _find_neutrality_violations(ld, cast_names, location_name=ln):
                l_item["description"] = await _enforce_neutral_setting_text(
                    session, kind="location", label=ln, text=ld, character_names=cast_names, max_len=None
                )

        blueprint.setdefault("analysis_meta", {})["overseer_audit"] = {
            "score": audit.score,
            "verdict": audit.verdict,
            "locations_added": len(add_locs),
            "lorebook_entries_total": len(lore_bp.get("entries") or []),
        }

    return blueprint


# ── On-Demand Lore Overseer Audit for Existing Worlds (`WorldHub`) ──────────


async def run_overseer_on_world(session: Session, world_id: str) -> dict[str, Any]:
    """Run the Lore Overseer Judge on an existing World in Postgres and apply targeted gap repairs."""
    from services.rag_spaces_service import embed_entity_into_active_spaces
    from services.world_onboarding_service import (
        _clean_location_name,
        _enforce_neutral_setting_text,
        _run_field_text,
    )

    world = session.get(World, world_id)
    if world is None:
        raise ValueError(f"World '{world_id}' not found")

    chars = list(session.exec(select(Character).where(Character.world_id == world_id)).all())
    locs = list(session.exec(select(Location).where(Location.world_id == world_id)).all())
    scens = list(session.exec(select(Scenario).where(Scenario.world_id == world_id)).all())
    lorebooks = list(session.exec(select(Lorebook).where(Lorebook.world_id == world_id)).all())
    lb_ids = [lb.id for lb in lorebooks]
    lore_entries = (
        list(session.exec(select(LorebookEntry).where(LorebookEntry.lorebook_id.in_(lb_ids))).all()) if lb_ids else []
    )
    cast_names = [c.name for c in chars if c.name]
    cal = world.calendar if isinstance(world.calendar, dict) else {}

    overseer_prompt = (
        app_config.get_config().get("system_prompts", {}).get("lore_overseer_audit")
        or app_config.DEFAULT_CONFIG["system_prompts"]["lore_overseer_audit"]
    )
    overseer_input = (
        f"World: {world.name}\n"
        f"Description:\n{world.description or ''}\n\n"
        f"Calendar Era: {cal.get('era_name')!r}\n"
        f"Cast ({len(chars)}): {cast_names}\n"
        f"Locations ({len(locs)}): "
        + ", ".join(f"{l.name} ({len(l.description or '')} chars)" for l in locs)
        + f"\nLorebook Entries ({len(lore_entries)}): "
        + ", ".join(str((e.keys or ["entry"])[0]) for e in lore_entries[:30])
        + f"\nScenarios ({len(scens)}): "
        + ", ".join(sc.name for sc in scens)
    )

    audit = await run_structured_json(
        session,
        schema_model=OverseerAuditResult,
        system_prompt=overseer_prompt,
        user_content=overseer_input,
        temperature=0.25,
    )
    if audit is None:
        return {
            "world_id": world_id,
            "score": None,
            "verdict": "Overseer returned no structured audit; no changes made.",
            "locations_added": 0,
            "locations_expanded": 0,
            "lore_added": 0,
            "cast_fixed": 0,
        }

    now = datetime.now(timezone.utc)
    locations_added = 0
    locations_expanded = 0
    lore_added = 0
    cast_fixed = 0

    # 1. Fix generic trope character names + split plural/collective NPCs
    for ch in list(chars):
        if _is_generic_or_title_char_name(ch.name):
            extracted = extract_explicit_character_name(ch.description or "")
            if extracted:
                ch.name = extracted
                ch.updated_at = now
                session.add(ch)
                cast_fixed += 1
        expanded = split_plural_or_collective_npc(ch.name)
        if len(expanded) == 2:
            ch.name = expanded[0]
            ch.updated_at = now
            session.add(ch)
            twin_npc = Character(
                name=expanded[1],
                description=ch.description,
                summary=ch.summary,
                presence_kind=ch.presence_kind or "person",
                schedule=copy.deepcopy(ch.schedule or []),
                default_location=ch.default_location,
                world_id=world_id,
                lorebook_ids=list(ch.lorebook_ids or []),
                created_at=now,
                updated_at=now,
            )
            session.add(twin_npc)
            cast_fixed += 1

    # Refresh cast names after fixes
    cast_names = [c.name for c in chars if c.name]

    # 2. Add up to 3 missing daily-life locations
    existing_loc_low = {(l.name or "").strip().lower() for l in locs}
    anchor_loc = locs[0] if locs else None
    for ml in audit.missing_locations[:3]:
        lname = _clean_location_name(ml.name)
        if not lname or lname.lower() in existing_loc_low:
            continue
        raw_desc = await _run_field_text(
            session,
            system_prompt=(
                "Write a vivid, deeply detailed 2-3 paragraph third-person encyclopedia description for this location. "
                "Focus on physical space, architecture, lighting, sensory details, and ordinary public life. "
                "NEVER use 'you'/'your' or mention specific cast members."
            ),
            user_content=f"World: {world.name}\nSetting:\n{world.description or ''}\nLocation: {lname}\nRole: {ml.purpose}",
            floor=1200,
        )
        clean_desc = await _enforce_neutral_setting_text(
            session,
            kind="location",
            label=lname,
            text=(raw_desc or ml.purpose or f"A daily-life setting in {world.name}.").strip(),
            character_names=cast_names,
            max_len=None,
        )
        new_loc = Location(
            name=lname,
            description=clean_desc,
            atmosphere=(ml.purpose or f"Everyday atmosphere of {world.name}"),
            world_id=world_id,
            tags=["overseer-added"],
            created_at=now,
            updated_at=now,
        )
        session.add(new_loc)
        session.flush()
        if anchor_loc is not None:
            session.add(
                WorldEdge(
                    source_entity_type="location",
                    source_entity_id=anchor_loc.id,
                    target_entity_type="location",
                    target_entity_id=new_loc.id,
                    relation_type="connects_to",
                    label="path",
                    edge_metadata={"travel_ticks": 15, "bidirectional": True},
                    created_at=now,
                    updated_at=now,
                )
            )
        existing_loc_low.add(lname.lower())
        locations_added += 1

    # 3. Expand thin locations (< 900 chars)
    loc_by_low = {(l.name or "").strip().lower(): l for l in locs}
    for thin_name in audit.thin_locations[:4]:
        loc_row = loc_by_low.get((thin_name or "").strip().lower())
        if loc_row is None or len(loc_row.description or "") >= 900:
            continue
        raw_exp = await _run_field_text(
            session,
            system_prompt=(
                "Expand this location description into 2-3 vivid, atmospheric third-person encyclopedia paragraphs "
                "(architecture, spatial layout, lighting, smells, textures, ordinary public life). "
                "NEVER use 'you'/'your' or narrate active character scenes."
            ),
            user_content=f"World: {world.name}\nLocation: {loc_row.name}\nCurrent:\n{loc_row.description or ''}",
            floor=1200,
        )
        if raw_exp and len(raw_exp.strip()) > len(loc_row.description or ""):
            loc_row.description = await _enforce_neutral_setting_text(
                session,
                kind="location",
                label=loc_row.name,
                text=raw_exp.strip(),
                character_names=cast_names,
                max_len=None,
            )
            loc_row.updated_at = now
            session.add(loc_row)
            locations_expanded += 1

    # 4. Add missing lorebook entries & embed into active/fallback spaces
    target_lb = lorebooks[0] if lorebooks else None
    if target_lb is None and audit.missing_lore_topics:
        target_lb = Lorebook(
            name=f"{world.name} Codex",
            description=f"World lore and setting details for {world.name}.",
            world_id=world_id,
            created_at=now,
            updated_at=now,
        )
        session.add(target_lb)
        session.flush()

    created_entries: list[LorebookEntry] = []
    if target_lb is not None:
        for topic in audit.missing_lore_topics[:6]:
            if not (topic or "").strip():
                continue
            body = await _run_field_text(
                session,
                system_prompt=(
                    "Write a deeply detailed 2-3 paragraph worldbuilding lorebook entry about this topic "
                    "in neutral third person with concrete details, customs, and cultural texture. "
                    "NEVER use 'you'/'your'."
                ),
                user_content=f"World: {world.name}\nSetting:\n{world.description or ''}\nTopic: {topic}",
                floor=1200,
            )
            body = (body or "").strip()
            if len(body) < 40:
                continue
            keys = [w.strip(".,:;!?") for w in topic.split() if len(w.strip(".,:;!?")) >= 3][:6] or [topic[:30]]
            entry = LorebookEntry(
                lorebook_id=target_lb.id,
                keys=keys,
                content=body,
                category="lore",
                enabled=True,
                always_on=False,
                tags=["overseer-added"],
                created_at=now,
                updated_at=now,
            )
            session.add(entry)
            session.flush()
            created_entries.append(entry)
            lore_added += 1

    session.commit()

    # Embed loop offloaded (audit A-3/B-11): sync CPU embed + DB writes on
    # the request session would block the event loop and is not thread-safe
    # to share. Snapshot pairs here, embed in a worker thread on its own
    # session. Failures are logged per-entry, never fatal (post-commit).
    _embed_jobs = [
        (entry.id, f"{' '.join(entry.keys or [])} {entry.content or ''}".strip()) for entry in created_entries
    ]
    if _embed_jobs:

        def _embed_all():
            from infrastructure.database import get_session_sync

            with get_session_sync() as embed_session:
                for _eid, _txt in _embed_jobs:
                    try:
                        embed_entity_into_active_spaces(
                            embed_session, entity_type="lorebook_entry", entity_id=_eid, text=_txt
                        )
                    except Exception as _exc:
                        logger.warning("overseer_embed_entry_failed", entry_id=_eid, error=str(_exc))

        await asyncio.to_thread(_embed_all)

    return {
        "world_id": world_id,
        "score": audit.score,
        "verdict": audit.verdict,
        "locations_added": locations_added,
        "locations_expanded": locations_expanded,
        "lore_added": lore_added,
        "cast_fixed": cast_fixed,
    }


# ── Single-Click Full Reroll World From Scratch (`WorldHub`) ────────────────


async def reroll_world_from_scratch(session: Session, world_id: str) -> dict[str, Any]:
    """Full one-click reroll of an existing World using the uncapped 3-Wave Architect pipeline.

    Regenerates:
      1. Canonical Character Names (fixes trope titles like 'Shy girlfriend' -> 'Yuna') + Plural NPC splits
      2. Grounded World Persona (eliminates 'Protagonist / Companion')
      3. Rich 3-4 paragraph neutral World Overview
      4. Deep Character Personality & Summary dossiers
      5. Rich 2-3 paragraph neutral Location descriptions (parallel)
      6. Re-authored Scenario titles, rich premises, locations, phases, cast & persona links
      7. 30-45 Encyclopedia-scale Lorebook entries (6 parallel domain passes, all triggered)
      8. Re-embeds every Lorebook entry in all active & fallback embedding spaces
    """
    from services import timeline_service
    from services.rag_spaces_service import embed_entity_into_active_spaces
    from services.world_onboarding_service import (
        _PERSONALITY_FIELD_PROMPT,
        _WORLD_DESCRIPTION_FIELD_PROMPT,
        _enforce_neutral_setting_text,
        _enrichment_prompt,
        _run_field_text,
    )

    world = session.get(World, world_id)
    if world is None:
        raise ValueError(f"World '{world_id}' not found")

    now = datetime.now(timezone.utc)
    chars = list(session.exec(select(Character).where(Character.world_id == world_id)).all())
    locs = list(session.exec(select(Location).where(Location.world_id == world_id)).all())
    scens = list(session.exec(select(Scenario).where(Scenario.world_id == world_id)).all())
    personas = list(session.exec(select(Persona).where(Persona.world_id == world_id)).all())
    lorebooks = list(session.exec(select(Lorebook).where(Lorebook.world_id == world_id)).all())

    primary_char = chars[0] if chars else None
    cal = timeline_service.resolve_calendar(world)
    phase_names = [p["name"] for p in (cal.get("phases") or []) if isinstance(p, dict) and p.get("name")] or [
        "Dawn",
        "Morning",
        "Midday",
        "Afternoon",
        "Evening",
        "Night",
    ]

    cast_fixed = 0
    personas_updated = 0
    locations_expanded = 0
    scenarios_upgraded = 0

    # 1. Wave 1 Canonical Anchor (Name + Persona + Calendar Era)
    world_persona = personas[0] if personas else None
    if primary_char is not None:
        anchor_user = (
            f"World: {world.name}\n"
            f"World Description:\n{world.description or ''}\n\n"
            f"Current Character Name: {primary_char.name}\n"
            f"Character Description:\n{primary_char.description or ''}\n\n"
            f"Character Personality:\n{primary_char.personality or ''}\n\n"
            f"Opening Message:\n{primary_char.first_mes or ''}"
        )
        anchor = await run_structured_json(
            session,
            schema_model=AnchorIdentityResult,
            system_prompt=(
                "You are Wave 1 of the World Architect. Extract:\n"
                "1. canonical_character_name: the character's actual in-world proper name (e.g. 'Yuna' instead of "
                "'Shy girlfriend'). Keep the existing name ONLY if it is already a real proper name or a pure world/narrator card.\n"
                "2. aliases: any nicknames or titles.\n"
                "3. persona_name & persona_description: a grounded, vivid, world-specific role and rich 1-2 paragraph "
                "profile for the player's persona in this world — NEVER 'Protagonist / Companion'.\n"
                "4. is_modern_setting & era_name: true if contemporary/modern Earth (leave era_name empty), false if "
                "fantasy/sci-fi/historical."
            ),
            user_content=anchor_user,
            temperature=0.2,
        )
        if anchor is not None:
            if (
                (primary_char.presence_kind or "person") == "person"
                and anchor.canonical_character_name.strip()
                and not _is_generic_or_title_char_name(anchor.canonical_character_name)
                and _is_generic_or_title_char_name(primary_char.name)
            ):
                old_name = primary_char.name
                primary_char.name = anchor.canonical_character_name.strip()
                _scrub_old_name_on_character(primary_char, old_name, primary_char.name)
                primary_char.updated_at = now
                session.add(primary_char)
                cast_fixed += 1

            if anchor.persona_name.strip() and not _is_generic_persona_name(anchor.persona_name):
                if world_persona is None:
                    world_persona = Persona(
                        name=anchor.persona_name.strip(),
                        description=anchor.persona_description.strip() or f"A resident living in {world.name}.",
                        world_id=world.id,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(world_persona)
                    session.flush()
                    personas_updated += 1
                else:
                    world_persona.name = anchor.persona_name.strip()
                    if anchor.persona_description.strip():
                        world_persona.description = anchor.persona_description.strip()
                    world_persona.updated_at = now
                    session.add(world_persona)
                    personas_updated += 1

            if isinstance(world.calendar, dict):
                new_cal = copy.deepcopy(world.calendar)
                if anchor.is_modern_setting:
                    new_cal["era_name"] = ""
                    world.calendar = new_cal
                elif anchor.era_name.strip() and not new_cal.get("era_name"):
                    new_cal["era_name"] = anchor.era_name.strip()
                    world.calendar = new_cal

        # Deterministic safety net for trope names
        if (primary_char.presence_kind or "person") == "person" and _is_generic_or_title_char_name(primary_char.name):
            extracted = extract_explicit_character_name(primary_char.description or "")
            if extracted:
                old_name = primary_char.name
                primary_char.name = extracted
                _scrub_old_name_on_character(primary_char, old_name, primary_char.name)
                primary_char.updated_at = now
                session.add(primary_char)
                cast_fixed += 1

        # Focused Persona fallback if Wave 1 left a generic 'Protagonist / Companion' persona
        if world_persona is None or _is_generic_persona_name(world_persona.name, world_persona.description or ""):
            p_retry = await run_structured_json(
                session,
                schema_model=AnchorIdentityResult,
                system_prompt=(
                    "Invent a grounded, vivid, world-specific role (persona_name) and a rich 1-2 paragraph "
                    "persona_description for the player character who lives in this world alongside the cast. "
                    "persona_name MUST be a concrete in-world role (e.g. 'University Boyfriend', 'Next-Door Neighbor', "
                    "'Fellow Student', 'Guild Adventurer', 'Night-Shift Regular') — NEVER 'Protagonist', 'Companion', or empty."
                ),
                user_content=(
                    f"World: {world.name}\n"
                    f"Primary Character: {primary_char.name}\n"
                    f"Character Description:\n{(primary_char.description or '')[:2500]}\n"
                    f"Opening:\n{(primary_char.first_mes or '')[:1200]}"
                ),
                temperature=0.25,
            )
            if p_retry and p_retry.persona_name.strip() and not _is_generic_persona_name(p_retry.persona_name):
                if world_persona is None:
                    world_persona = Persona(
                        name=p_retry.persona_name.strip(),
                        description=p_retry.persona_description.strip() or f"A resident living in {world.name}.",
                        world_id=world.id,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(world_persona)
                    session.flush()
                else:
                    world_persona.name = p_retry.persona_name.strip()
                    if p_retry.persona_description.strip():
                        world_persona.description = p_retry.persona_description.strip()
                    world_persona.updated_at = now
                    session.add(world_persona)
                personas_updated += 1

    # Split any plural NPCs in cast
    for ch in list(chars):
        expanded = split_plural_or_collective_npc(ch.name)
        if len(expanded) == 2:
            ch.name = expanded[0]
            ch.updated_at = now
            session.add(ch)
            twin_npc = Character(
                name=expanded[1],
                description=ch.description,
                summary=ch.summary,
                presence_kind=ch.presence_kind or "person",
                schedule=copy.deepcopy(ch.schedule or []),
                default_location=ch.default_location,
                world_id=world_id,
                lorebook_ids=list(ch.lorebook_ids or []),
                created_at=now,
                updated_at=now,
            )
            session.add(twin_npc)
            chars.append(twin_npc)
            cast_fixed += 1

    cast_names = [c.name for c in chars if c.name]

    # 2. Enrich World Description (rich 3-4 neutral paragraphs)
    world_evidence = (
        f"World Name: {world.name}\n"
        f"Current Description:\n{world.description or ''}\n\n"
        f"Cast Context:\n"
        + "\n".join(f"- {c.name}: {c.description or ''}" for c in chars[:4])
        + "\n\nLocations: "
        + ", ".join(l.name for l in locs)
    )
    new_world_desc = await _run_field_text(
        session,
        system_prompt=_enrichment_prompt("onboarding_world_description", _WORLD_DESCRIPTION_FIELD_PROMPT),
        user_content=world_evidence,
        floor=1500,
    )
    if new_world_desc and len(new_world_desc.strip()) >= 120:
        world.description = await _enforce_neutral_setting_text(
            session,
            kind="world",
            label=world.name,
            text=new_world_desc.strip(),
            character_names=cast_names,
            max_len=None,
        )
        world.updated_at = now
        session.add(world)

    # 3. Enrich Cast Personalities in parallel (deep 3-4 paragraph dossiers)
    async def _enrich_char_personality(ch: Character) -> tuple[Character, str]:
        if (ch.presence_kind or "person") == "place":
            return ch, ""
        ev = (
            f"Character: {ch.name}\n"
            f"World: {world.name}\n"
            f"Description:\n{(ch.description or '')[:2500]}\n\n"
            f"Current Personality:\n{(ch.personality or '')[:2500]}\n\n"
            f"Opening Message:\n{(ch.first_mes or '')[:2500]}"
        )
        pers = await _run_field_text(
            session,
            system_prompt=_enrichment_prompt("onboarding_personality", _PERSONALITY_FIELD_PROMPT),
            user_content=ev,
            floor=1500,
        )
        return ch, (pers or "").strip()

    pers_results = await asyncio.gather(
        *[_enrich_char_personality(c) for c in chars],
        return_exceptions=True,
    )
    for res in pers_results:
        if isinstance(res, Exception):
            continue
        ch, new_pers = res
        if new_pers and len(new_pers) >= 120:
            ch.personality = new_pers
            ch.updated_at = now
            session.add(ch)

    # 4. Expand ALL Locations in parallel into rich 2-3 paragraph neutral descriptions
    async def _expand_loc(loc: Location) -> tuple[Location, str]:
        raw = await _run_field_text(
            session,
            system_prompt=(
                "Write a vivid, deeply atmospheric 2-3 paragraph third-person encyclopedia description for this location "
                "(architecture, spatial layout, lighting across times of day, smells, textures, ambient sounds, and "
                "ordinary everyday life). NEVER use 'you'/'your' or narrate active character scenes."
            ),
            user_content=(
                f"World: {world.name}\n"
                f"World Overview:\n{world.description or ''}\n\n"
                f"Location: {loc.name}\n"
                f"Current Description:\n{loc.description or ''}"
            ),
            floor=1500,
        )
        if not raw or len(raw.strip()) < 100:
            return loc, ""
        clean = await _enforce_neutral_setting_text(
            session,
            kind="location",
            label=loc.name,
            text=raw.strip(),
            character_names=cast_names,
            max_len=None,
        )
        return loc, clean

    loc_results = await asyncio.gather(*[_expand_loc(l) for l in locs], return_exceptions=True)
    for res in loc_results:
        if isinstance(res, Exception):
            continue
        loc, new_desc = res
        if new_desc:
            loc.description = new_desc
            loc.updated_at = now
            session.add(loc)
            locations_expanded += 1

    # 5. Re-author Scenarios in parallel batches
    loc_by_low = {(l.name or "").strip().lower(): l for l in locs}
    loc_names = [l.name for l in locs if l.name]
    all_char_ids = [c.id for c in chars]

    if scens:

        async def _reroll_scen_chunk(chunk: list[tuple[int, Scenario]]) -> list[tuple[Scenario, ScenarioBatchItem]]:
            lines = []
            for idx, sc in chunk:
                greeting = sc.opening_message or sc.prompt_template or sc.description or ""
                lines.append(f"Index {idx}:\n{greeting}")
            user_msg = (
                f"World: {world.name}\n"
                f"Cast: {', '.join(cast_names)}\n"
                f"Locations: {', '.join(loc_names) or 'Starting Scene'}\n"
                f"Phases: {', '.join(phase_names)}\n\n"
                "Write an evocative 2-6 word Title and a rich 2-3 sentence third-person teaser Premise "
                "(NEVER copy-paste the raw greeting) for each:\n\n" + "\n\n---\n\n".join(lines)
            )
            res = await run_structured_json(
                session,
                schema_model=ScenarioBatchResult,
                system_prompt=(
                    "You are a narrative scenario editor. For each greeting index, write an original short Title, "
                    "a vivid 2-3 sentence teaser Premise, the best matching Location from the provided list, and the best Phase."
                ),
                user_content=user_msg,
                temperature=0.3,
            )
            if res is None:
                return []
            idx_map = {idx: sc for idx, sc in chunk}
            return [(idx_map[item.index], item) for item in res.scenarios if item.index in idx_map]

        indexed_scens = list(enumerate(scens))
        scen_chunks = [indexed_scens[i : i + 5] for i in range(0, len(indexed_scens), 5)]
        scen_results = await asyncio.gather(*[_reroll_scen_chunk(ch) for ch in scen_chunks], return_exceptions=True)
        for res in scen_results:
            if isinstance(res, Exception) or not isinstance(res, list):
                continue
            for sc, item in res:
                if item.title.strip():
                    sc.name = item.title.strip()
                if item.premise.strip():
                    sc.description = item.premise.strip()
                matched_loc = loc_by_low.get((item.location_name or "").strip().lower())
                if matched_loc is not None:
                    sc.location_id = matched_loc.id
                if item.phase.strip():
                    snapped = timeline_service.snap_phase(world, item.phase.strip())
                    sc.start_phase = snapped
                    sc.start_tick = timeline_service.tick_of_phase(cal, snapped)
                if world_persona is not None:
                    sc.suggested_persona_id = world_persona.id
                if not sc.character_ids and all_char_ids:
                    sc.character_ids = all_char_ids[:4]
                sc.updated_at = now
                session.add(sc)
                scenarios_upgraded += 1

    # 6. Deep Encyclopedia Lorebook Expansion (6 parallel domains -> 30-45 rich triggered entries)
    target_lb = lorebooks[0] if lorebooks else None
    if target_lb is None:
        target_lb = Lorebook(
            name=f"{world.name} Lorebook",
            description=f"Encyclopedia codex and worldbuilding lore for {world.name}.",
            world_id=world.id,
            created_at=now,
            updated_at=now,
        )
        session.add(target_lb)
        session.flush()
        lorebooks.append(target_lb)

    # Generate FIRST, replace second (audit B-12): the old order deleted
    # every existing entry and flushed before the six LLM domains ran,
    # so a total generation failure committed an emptied lorebook —
    # user lore permanently gone, replaced by nothing.
    cast_summary = "\n".join(f"- {c.name}: {c.description or ''}" for c in chars[:4])
    deep_entries = await generate_deep_lorebook_entries(
        session,
        world_name=world.name,
        world_description=world.description or "",
        cast_summary=cast_summary,
        location_names=loc_names,
        existing_entries=[],
        entries_per_domain=6,
    )

    if not deep_entries:
        # Nothing generated: keep the existing lorebook intact. Commit the
        # waves 1-6 regeneration first (reviewer 2026-12-14): a bare
        # rollback here would discard the whole reroll's flushed work and
        # force re-burning paid calls on retry, when only the lorebook
        # replacement failed. The pre-existing lorebook was not touched
        # yet (deletes happen below, after generation).
        session.commit()
        raise ValidationError(
            "Deep lorebook generation returned no entries; the existing lorebook was left unchanged "
            "and the regenerated cast/locations/scenarios were kept. Check the provider connection and retry to regenerate lore only."
        )

    # Clear previous auto-generated entries on full reroll so we get a clean 30-45 encyclopedia set
    old_entries = list(session.exec(select(LorebookEntry).where(LorebookEntry.lorebook_id == target_lb.id)).all())
    for oe in old_entries:
        session.delete(oe)
    session.flush()

    new_lb_entries: list[LorebookEntry] = []
    for item in deep_entries:
        entry = LorebookEntry(
            lorebook_id=target_lb.id,
            keys=item.get("keys") or [world.name],
            content=item.get("content") or "",
            category=item.get("category") or "lore",
            enabled=True,
            always_on=False,
            tags=item.get("tags") or ["deep-lore"],
            created_at=now,
            updated_at=now,
        )
        session.add(entry)
        session.flush()
        new_lb_entries.append(entry)

    # Ensure scenarios & characters link to the lorebook
    all_lb_ids = [lb.id for lb in lorebooks]
    for sc in scens:
        if all_lb_ids:
            sc.lorebook_ids = all_lb_ids
            session.add(sc)
    for ch in chars:
        if all_lb_ids and target_lb.id not in (ch.lorebook_ids or []):
            ch.lorebook_ids = list({*(ch.lorebook_ids or []), target_lb.id})
            session.add(ch)

    session.commit()

    # 7. Embed every new lorebook entry into all active & fallback embedding spaces
    # Offloaded like the overseer loop above (audit A-3/B-11).
    embedded_count = 0
    _embed_jobs = [
        (entry.id, f"{' '.join(entry.keys or [])} {entry.content or ''}".strip()) for entry in new_lb_entries
    ]
    if _embed_jobs:

        def _embed_all():
            from infrastructure.database import get_session_sync

            count = 0
            with get_session_sync() as embed_session:
                for _eid, _txt in _embed_jobs:
                    try:
                        embed_entity_into_active_spaces(
                            embed_session,
                            entity_type="lorebook_entry",
                            entity_id=_eid,
                            text=_txt,
                        )
                        count += 1
                    except Exception as _exc:
                        logger.warning("reroll_embed_entry_failed", entry_id=_eid, error=str(_exc))
            return count

        embedded_count = await asyncio.to_thread(_embed_all)

    return {
        "world_id": world.id,
        "world_name": world.name,
        "cast_fixed": cast_fixed,
        "personas_updated": personas_updated,
        "locations_expanded": locations_expanded,
        "scenarios_upgraded": scenarios_upgraded,
        "lorebook_entries_created": len(new_lb_entries),
        "lorebook_entries_embedded": embedded_count,
    }
