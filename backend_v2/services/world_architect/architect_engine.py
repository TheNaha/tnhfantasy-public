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


class LocationRenameItem(BaseModel):
    old_name: str
    new_name: str


class WorldToneSpec(BaseModel):
    model_config = {"populate_by_name": True}
    tone_register: str = Field(default="", alias="register")  # e.g. "grounded dark fantasy", "cozy contemporary slice-of-life", "dry clinical sci-fi"
    humor_level: str = ""  # "minimal" | "dry" | "warm" | "banter-heavy"
    style_note: str = ""
    forbidden_anachronisms: list[str] = Field(default_factory=list)


class PersonaArchetypeItem(BaseModel):
    name: str
    description: str


class CalendarEventSpec(BaseModel):
    name: str
    day_interval: int = 3
    phase: str = ""
    summary: str = ""
    scope: str = "world"
    location: str = ""


class CalendarEventsResult(BaseModel):
    events: list[CalendarEventSpec] = Field(default_factory=list)


class NpcVoiceItem(BaseModel):
    name: str
    sample_lines: list[str] = Field(default_factory=list)


class FactionSeedItem(BaseModel):
    name: str
    standing: int = 0
    heat: int = 0
    note: str = ""


class NpcVoiceAndFactionsResult(BaseModel):
    npc_voices: list[NpcVoiceItem] = Field(default_factory=list)
    factions: list[FactionSeedItem] = Field(default_factory=list)


class AnchorIdentityResult(BaseModel):
    canonical_world_name: str = ""
    canonical_character_name: str = ""
    aliases: list[str] = Field(default_factory=list)
    presence_kind: str = ""  # "person" | "entity" | "interface" | "object" | "place" | "setting"
    cast_tier: str = ""  # "main" | "role"
    binding_scope: str = ""  # "user" | "location" | "world"
    role_function: str = ""
    persona_name: str = ""
    persona_description: str = ""
    persona_archetypes: list[PersonaArchetypeItem] = Field(default_factory=list)
    world_tone: WorldToneSpec | None = None
    is_modern_setting: bool = False
    era_name: str = ""
    location_renames: list[LocationRenameItem] = Field(default_factory=list)
    visual_style_tokens: str = ""


class SocialEdgeItem(BaseModel):
    source_name: str
    target_name: str
    label: str
    relation_type: str = "relationship"
    affinity: int = 50
    history: str = ""


class SocialGraphResult(BaseModel):
    edges: list[SocialEdgeItem] = Field(default_factory=list)


class SpatialRouteItem(BaseModel):
    from_location: str
    to_location: str
    travel_ticks: int = 20
    terrain: str = "street"
    route_desc: str = ""
    bidirectional: bool = True


class SpatialGraphResult(BaseModel):
    routes: list[SpatialRouteItem] = Field(default_factory=list)


class ScenarioSeedThread(BaseModel):
    summary: str
    scope: str = "local"  # "local" | "faction" | "world"
    witnesses: list[str] = Field(default_factory=list)


class ScenarioTurn0Item(BaseModel):
    index: int
    location_name: str = ""
    time_of_day: str = ""
    weather: str = ""
    character_mood: str = ""
    character_outfit: str = ""
    current_activity: str = ""
    relationship_status: str = ""
    starting_inventory: list[str] = Field(default_factory=list)
    consequence_threads: list[ScenarioSeedThread] = Field(default_factory=list)


class ScenarioTurn0Result(BaseModel):
    scenarios: list[ScenarioTurn0Item] = Field(default_factory=list)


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
            # Scrub leaked macro tokens from timeless world encyclopedia entries
            body = re.sub(r"\{\{\s*user\s*\}\}", "a newcomer", body, flags=re.IGNORECASE)
            body = re.sub(r"\{\{\s*char\s*\}\}", world_name, body, flags=re.IGNORECASE)
            if len(body) < 60:
                continue
            raw_keys = [str(k).strip() for k in (item.keys or []) if str(k).strip()]
            if item.title.strip() and item.title.strip().lower() not in {k.lower() for k in raw_keys}:
                raw_keys.insert(0, item.title.strip())
            if not raw_keys:
                raw_keys = [domain_title.split(",")[0].strip()]
            # Populate secondary_keys for selective retrieval on domain-specific topics
            sec_keys = [k for k in raw_keys[3:6]] if len(raw_keys) > 4 else []
            out.append(
                {
                    "title": item.title.strip(),
                    "keys": raw_keys[:10],
                    "secondary_keys": sec_keys,
                    "content": body,
                    "category": item.category.strip() or category,
                    "enabled": True,
                    "constant": False,
                    "always_on": False,
                    "tags": ["world-encyclopedia", "deep-lore", category],
                }
            )
        return out

    domain_tasks = [_run_domain(cat, title, focus) for cat, title, focus in DEEP_LOREBOOK_DOMAINS]
    domain_results = await asyncio.gather(*domain_tasks, return_exceptions=True)

    # Retry any domain that returned empty or errored ONCE so no encyclopedia pillar silently vanishes
    empty_domains = [
        (idx, DEEP_LOREBOOK_DOMAINS[idx])
        for idx, res in enumerate(domain_results)
        if isinstance(res, Exception) or not isinstance(res, list) or not res
    ]
    if empty_domains:
        retry_results = await asyncio.gather(
            *[_run_domain(cat, title, focus) for _, (cat, title, focus) in empty_domains],
            return_exceptions=True,
        )
        domain_results = list(domain_results)
        for (idx, (cat, _title, _focus)), rres in zip(empty_domains, retry_results):
            if not isinstance(rres, Exception) and isinstance(rres, list) and rres:
                domain_results[idx] = rres
            else:
                logger.warning("deep_lorebook_domain_empty_after_retry", category=cat, error=str(rres)[:160] if isinstance(rres, Exception) else "empty")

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

    # 1b. Unconditional Canonical Anchor, Full Naming Sheet & Classification pass
    report: dict[str, Any] = {
        "renames": [],
        "aliases_saved": [],
        "lore_entries_added": 0,
        "locations_added": 0,
        "locations_expanded": 0,
        "cast_issues_applied": 0,
        "social_edges_seeded": 0,
        "spatial_routes_seeded": 0,
        "turn0_seeded": 0,
        "warnings": [],
    }
    loc_list_preview = ", ".join(str(l.get("name") or "") for l in locs_bp if isinstance(l, dict) and l.get("name"))
    anchor_user = (
        f"World: {world_name}\n"
        f"World Description:\n{world_desc[:3000]}\n\n"
        f"Card Name: {primary_char.get('name')}\n"
        f"Detected Presence Kind: {primary_char.get('presence_kind', 'person')}\n"
        f"Current Locations: {loc_list_preview or 'None'}\n"
        f"Current Persona: {persona_bp.get('name') or ''}\n"
        f"Character Description:\n{str(primary_char.get('description') or '')[:3000]}\n\n"
        f"Character Personality:\n{str(primary_char.get('personality') or '')[:2500]}\n\n"
        f"Opening Message:\n{str(primary_char.get('first_mes') or '')[:2500]}"
    )
    anchor = await run_structured_json(
        session,
        schema_model=AnchorIdentityResult,
        system_prompt=(
            "You are Wave 1 of the World Architect. Produce a cohesive Naming & Classification Sheet:\n"
            "1. canonical_world_name: If the World name is generic, descriptive, or looks like a raw card title "
            "(e.g. 'World of Shy girlfriend', 'Isekai - A World That Cannot Contain Your Power'), invent an evocative, "
            "grounded proper in-world setting name. Otherwise keep the exact author-given proper name.\n"
            "2. canonical_character_name: The entity's real proper in-world name. If the card title is a trope, "
            "sentence, or descriptive title (e.g. 'Shy girlfriend', \"S-Class Hero 'Comet'\", "
            "'Isekai - A World That Cannot Contain Your Power'), invent or extract a crisp, memorable proper name "
            "(max 40 chars). Preserve explicit author-given proper names untouched.\n"
            "3. aliases: Any original card titles, nicknames, tropes, or hero titles that should still resolve.\n"
            "4. presence_kind: STRICTLY classify as one of: 'person' (living individual), 'entity'/'interface'/'object' "
            "(non-living AI, terminal, system, artifact, disembodied guide), or 'place'/'setting' (an entire world, "
            "narrator, or setting card).\n"
            "5. cast_tier: 'main' for core cast or 'role' for one-job local fixtures.\n"
            "6. binding_scope: 'user' ONLY if non-living entity/interface/object bound to the player; 'location' if tied "
            "to one venue; 'world' for living characters (NEVER 'user' for a living person!).\n"
            "7. role_function: Concise 3-10 word functional role if non-living or tier-1 fixture.\n"
            "8. persona_name & persona_description: The PLAYER CHARACTER ({{user}}) — a DISTINCT person from "
            "canonical_character_name (e.g. for an isekai with sister Yuki, invent the player sibling's name & background). "
            "NEVER reuse canonical_character_name, and NEVER use 'Protagonist', 'Companion', 'Traveler', or 'The Unranked Anomaly'.\n"
            "9. is_modern_setting & era_name: true if contemporary Earth (era_name=''), else appropriate era name.\n"
            "10. location_renames: Rename ANY generic/descriptive location names (e.g. 'Crowded plaza of a trade city', "
            "'Starting Scene', 'Main Street') to evocative proper in-world place names. Leave already-good proper names alone.\n"
            "11. visual_style_tokens: 6-12 concise art-direction tokens for ENVIRONMENT art ONLY — medium, lighting, palette, "
            "and architecture (e.g. 'painterly anime fantasy, warm lamplight, rich stone textures, muted earth palette'). "
            "NEVER include character traits (hair, eyes, ears, tails, clothing)!\n"
            "12. persona_archetypes: 2-3 DISTINCT playable starting personas (including persona_name/description) offering "
            "different replay angles (e.g., sibling outsider, local clerk, wandering artisan). NEVER reuse canonical_character_name.\n"
            "13. world_tone: {register, humor_level ('minimal'|'dry'|'warm'|'banter-heavy'), style_note, forbidden_anachronisms}."
        ),
        user_content=anchor_user,
        temperature=0.25,
    )
    if anchor is not None:
        old_char_name = str(primary_char.get("name") or "").strip()
        # World rename (preserve already strong proper names)
        if anchor.canonical_world_name.strip() and len(anchor.canonical_world_name.strip()) <= 64:
            _wn_low = world_name.lower()
            if (
                _wn_low.startswith("world of ")
                or _wn_low in ("world", "new world", "shared world", "unnamed world")
                or _is_generic_or_title_char_name(world_name)
                or len(world_name.split()) >= 6
            ):
                if anchor.canonical_world_name.strip() != world_name:
                    _old_wn = world_name
                    report["renames"].append({"kind": "world", "from": _old_wn, "to": anchor.canonical_world_name.strip()})
                    world_name = anchor.canonical_world_name.strip()
                    world_bp["name"] = world_name
                    if isinstance(lore_bp.get("name"), str) and _old_wn.lower() in lore_bp["name"].lower():
                        lore_bp["name"] = f"{world_name} Lorebook"
        # Presence classification (strictly apply valid values)
        _valid_pk = {"person", "entity", "interface", "object", "place", "setting"}
        if anchor.presence_kind.strip().lower() in _valid_pk:
            primary_char["presence_kind"] = anchor.presence_kind.strip().lower()
        if anchor.cast_tier.strip().lower() in {"main", "role"}:
            primary_char["cast_tier"] = anchor.cast_tier.strip().lower()
        if anchor.binding_scope.strip().lower() in {"user", "location", "world"}:
            _bs = anchor.binding_scope.strip().lower()
            # Living persons belong to the world (or a location), never bound as a 'user' interface
            if _bs == "user" and primary_char.get("presence_kind", "person") == "person":
                _bs = "world"
            primary_char["binding_scope"] = _bs
        if anchor.role_function.strip():
            primary_char["role_function"] = anchor.role_function.strip()[:120]

        # Canonical character rename (covers person, entity, interface, place — ANY unnamed/descriptive card!)
        _new_cname = anchor.canonical_character_name.strip()
        if (
            len(chars_bp) == 1
            and _new_cname
            and len(_new_cname) <= 44
            and not _is_generic_or_title_char_name(_new_cname)
            and _is_generic_or_title_char_name(old_char_name)
            and _new_cname.lower() != old_char_name.lower()
        ):
            primary_char["name"] = _new_cname
            report["renames"].append({"kind": primary_char.get("presence_kind", "person"), "from": old_char_name, "to": _new_cname})

        # Persist aliases (keep old card title + anchor aliases)
        _merged_aliases: list[str] = []
        for _al in [*(anchor.aliases or []), old_char_name]:
            _al_clean = str(_al or "").strip()
            if _al_clean and _al_clean.lower() != str(primary_char.get("name") or "").strip().lower():
                if _al_clean.lower() not in {x.lower() for x in _merged_aliases}:
                    _merged_aliases.append(_al_clean)
        if _merged_aliases:
            primary_char["aliases"] = _merged_aliases[:12]
            _cm = dict(primary_char.get("card_metadata") or {})
            _cm["aliases"] = _merged_aliases[:12]
            primary_char["card_metadata"] = _cm
            report["aliases_saved"] = _merged_aliases[:12]

        # Grounded persona (reject generic/placeholder titles AND never duplicate primary character's name)
        _p_name = anchor.persona_name.strip()
        _p_low = _p_name.lower()
        _primary_nm_low = str(primary_char.get("name") or "").strip().lower()
        if (
            _p_name
            and not _is_generic_persona_name(_p_name)
            and _p_low not in {"the unranked anomaly", "anomaly", "the anomaly", "player character"}
            and _p_low != _primary_nm_low
        ):
            persona_bp["name"] = _p_name
            persona_bp["create"] = True
            if anchor.persona_description.strip():
                persona_bp["description"] = re.sub(
                    r"\{\{\s*user\s*\}\}", _p_name, anchor.persona_description.strip(), flags=re.IGNORECASE
                )
        elif _p_low == _primary_nm_low:
            report["warnings"].append("wave1_persona_matched_character_name_rejected")
            # Keep persona distinct if Anchor confused char vs player
            if not persona_bp.get("name") or str(persona_bp.get("name")).strip().lower() == _primary_nm_low:
                persona_bp["name"] = "Haru" if "sister" in world_desc.lower() or "sister" in str(primary_char.get("description") or "").lower() else "Ren"
                persona_bp["create"] = True
        elif anchor.persona_description.strip():
            persona_bp["description"] = re.sub(
                r"\{\{\s*user\s*\}\}", persona_bp.get("name") or "the protagonist", anchor.persona_description.strip(), flags=re.IGNORECASE
            )
        if anchor.is_modern_setting and isinstance(world_bp.get("calendar"), dict):
            world_bp["calendar"]["era_name"] = ""
        elif (
            anchor.era_name.strip()
            and isinstance(world_bp.get("calendar"), dict)
            and not world_bp["calendar"].get("era_name")
        ):
            world_bp["calendar"]["era_name"] = anchor.era_name.strip()

        # Apply location renames consistently across locations, scenarios, connections, schedules
        _loc_rename_map: dict[str, str] = {}
        for lr in anchor.location_renames or []:
            _old_l = str(lr.old_name or "").strip()
            _new_l = _clean_location_name(str(lr.new_name or "").strip())
            if _old_l and _new_l and _old_l.lower() != _new_l.lower() and len(_new_l) <= 80:
                _loc_rename_map[_old_l.lower()] = _new_l
        if _loc_rename_map:
            for l_item in locs_bp:
                _cur_ln = str(l_item.get("name") or "").strip()
                if _cur_ln.lower() in _loc_rename_map:
                    _renamed = _loc_rename_map[_cur_ln.lower()]
                    report["renames"].append({"kind": "location", "from": _cur_ln, "to": _renamed})
                    l_item["name"] = _renamed
                    if l_item.get("image_prompt"):
                        l_item["image_prompt"] = re.sub(
                            re.escape(_cur_ln), _renamed, str(l_item["image_prompt"]), flags=re.IGNORECASE
                        )
            for sc in scens_bp:
                _sln = str(sc.get("location_name") or "").strip().lower()
                if _sln in _loc_rename_map:
                    sc["location_name"] = _loc_rename_map[_sln]
            for conn in blueprint.get("location_connections") or []:
                if not isinstance(conn, dict):
                    continue
                for fk in ("from", "to", "source", "target"):
                    _v = str(conn.get(fk) or "").strip().lower()
                    if _v in _loc_rename_map:
                        conn[fk] = _loc_rename_map[_v]
            for c_item in [*chars_bp, *cleaned_sec]:
                if str(c_item.get("default_location") or "").strip().lower() in _loc_rename_map:
                    c_item["default_location"] = _loc_rename_map[str(c_item["default_location"]).strip().lower()]
                for slot in c_item.get("schedule") or []:
                    if isinstance(slot, dict) and str(slot.get("location_name") or "").strip().lower() in _loc_rename_map:
                        slot["location_name"] = _loc_rename_map[str(slot["location_name"]).strip().lower()]
            # Also update base initial_state_snapshot.world_clock.location so commit never mints a ghost duplicate!
            _init_wc = (blueprint.get("initial_state_snapshot") or {}).get("world_clock")
            if isinstance(_init_wc, dict):
                _iwl = str(_init_wc.get("location") or "").strip().lower()
                if _iwl in _loc_rename_map:
                    _init_wc["location"] = _loc_rename_map[_iwl]

        # Save style tokens & Genre Tone Lock onto world art_prompts
        _ap = dict(world_bp.get("art_prompts") or {})
        if anchor.visual_style_tokens.strip():
            _ap["style_tokens"] = anchor.visual_style_tokens.strip()[:240]
        if anchor.world_tone is not None:
            _wt = anchor.world_tone
            if any((_wt.tone_register, _wt.humor_level, _wt.style_note, _wt.forbidden_anachronisms)):
                _ap["world_tone"] = {
                    "register": _wt.tone_register.strip()[:120],
                    "humor_level": _wt.humor_level.strip()[:40],
                    "style_note": _wt.style_note.strip()[:280],
                    "forbidden_anachronisms": [str(x).strip() for x in (_wt.forbidden_anachronisms or []) if str(x).strip()][:10],
                }
        if _ap:
            world_bp["art_prompts"] = _ap

        # Store 2-3 distinct replayable persona archetypes (never duplicating primary character name or persona base name)
        def _pa_base(n: str) -> str:
            return re.split(r"[,(—]|\s+[-–]\s+", str(n or ""), maxsplit=1)[0].strip().lower()

        _pa_list: list[dict[str, str]] = []
        _seen_pa = {str(primary_char.get("name") or "").strip().lower()}
        _seen_pa_base = {_pa_base(primary_char.get("name") or "")}
        if persona_bp.get("name"):
            _seen_pa.add(str(persona_bp["name"]).strip().lower())
            _seen_pa_base.add(_pa_base(persona_bp["name"]))
        for pa in anchor.persona_archetypes or []:
            _pan = str(pa.name or "").strip()
            _pbase = _pa_base(_pan)
            if (
                not _pan
                or _pan.lower() in _seen_pa
                or (_pbase and _pbase in _seen_pa_base)
                or _is_generic_persona_name(_pan)
            ):
                continue
            _seen_pa.add(_pan.lower())
            if _pbase:
                _seen_pa_base.add(_pbase)
            _pa_list.append(
                {
                    "name": _pan[:80],
                    "description": re.sub(r"\{\{\s*user\s*\}\}", _pan, str(pa.description or "").strip(), flags=re.IGNORECASE)[:800],
                }
            )
        if _pa_list:
            blueprint["persona_archetypes"] = _pa_list[:3]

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

    # Tag untagged imported card lore clearly so canon facts stay distinct from generated encyclopedia lore
    # (preserve explicit card-supplied tags untouched)
    existing_entries = list(lore_bp.get("entries") or [])
    for _ex in existing_entries:
        if isinstance(_ex, dict):
            _etags = list(_ex.get("tags") or [])
            if not _etags:
                _ex["tags"] = ["card-canon"]
    cast_summary = "\n".join(f"- {c.get('name')}: {str(c.get('description') or '')[:1200]}" for c in chars_bp)

    # Trigger deep encyclopedia expansion based on DOMAIN COVERAGE & richness, not just raw count
    _covered_domains = {
        str(e.get("category") or "").strip().lower()
        for e in existing_entries
        if isinstance(e, dict) and len(str(e.get("content") or "")) >= 220
    }
    _target_domains = {cat for cat, _, _ in DEEP_LOREBOOK_DOMAINS}
    _needs_deep_lore = len(_covered_domains & _target_domains) < 4 or len(existing_entries) < 28

    deep_lore_coro = None
    if _needs_deep_lore:
        deep_lore_coro = generate_deep_lorebook_entries(
            session,
            world_name=world_name,
            world_description=world_desc,
            cast_summary=cast_summary,
            location_names=loc_names,
            existing_entries=existing_entries,
            entries_per_domain=6,
        )
        wave2_tasks.append(("deep_lore", deep_lore_coro))

    # Wave 2b: Seeded Social Graph (cast<->cast & persona<->cast relationships)
    _all_named_cast = [str(c.get("name") or "").strip() for c in [*chars_bp, *cleaned_sec] if c.get("name")]
    if len(_all_named_cast) >= 2:
        async def _build_social_graph() -> SocialGraphResult | None:
            return await run_structured_json(
                session,
                schema_model=SocialGraphResult,
                system_prompt=(
                    "Design the pre-existing social web for this living world. Produce 4-10 concrete relationships "
                    "between the listed characters (and the player persona where natural). Give each edge a vivid "
                    "short label, relation_type (friend, rival, family, colleague, romantic_tension, mentor, debtor, "
                    "suspicious, ally), starting affinity (0-100), and a 1-sentence shared history hook."
                ),
                user_content=(
                    f"World: {world_name}\n"
                    f"Persona: {persona_bp.get('name') or 'Newcomer'} — {str(persona_bp.get('description') or '')[:400]}\n"
                    f"Cast:\n"
                    + "\n".join(
                        f"- {c.get('name')} ({c.get('presence_kind', 'person')}/{c.get('cast_tier', 'main')}): "
                        f"{str(c.get('summary') or c.get('description') or '')[:220]}"
                        for c in [*chars_bp, *cleaned_sec]
                        if c.get("name")
                    )
                ),
                temperature=0.35,
            )
        wave2_tasks.append(("social_graph", _build_social_graph()))

    # Wave 2c: Grounded Spatial Graph (`connects_to` routes with travel_ticks & route flavor)
    if len(loc_names) >= 2:
        async def _build_spatial_graph() -> SpatialGraphResult | None:
            return await run_structured_json(
                session,
                schema_model=SpatialGraphResult,
                system_prompt=(
                    "Connect these world locations into a realistic, navigable map graph. Every location must be "
                    "reachable from every other location. For each route specify exact from_location and to_location "
                    "names from the list, realistic travel_ticks in minutes (5-90), terrain (alley, street, hall, "
                    "transit, trail, portal, etc.), and a vivid 1-sentence route_desc."
                ),
                user_content=(
                    f"World: {world_name}\nLocations:\n"
                    + "\n".join(
                        f"- {l.get('name')}: {str(l.get('atmosphere') or l.get('description') or '')[:180]}"
                        for l in locs_bp
                        if isinstance(l, dict) and l.get("name")
                    )
                ),
                temperature=0.25,
            )
        wave2_tasks.append(("spatial_graph", _build_spatial_graph()))

    # Wave 2d: Opening-Faithful Turn-0 State & Seeded Active Hooks per Scenario
    if scens_bp:
        async def _build_turn0_chunk(chunk_idxs: list[int]) -> ScenarioTurn0Result | None:
            _items = []
            for idx in chunk_idxs:
                sc = scens_bp[idx]
                _items.append(
                    f"Index {idx} ({sc.get('title') or sc.get('name')}):\n"
                    f"Location hint: {sc.get('location_name') or ''}\n"
                    f"Phase hint: {sc.get('start_phase') or ''}\n"
                    f"Opening:\n{str(sc.get('first_mes') or sc.get('description') or '')[:1400]}"
                )
            return await run_structured_json(
                session,
                schema_model=ScenarioTurn0Result,
                system_prompt=(
                    "For each scenario index, extract exact Turn-0 live state strictly faithful to the opening text. "
                    "Use real names (NEVER {{user}} or {{char}}). Seed 1-2 active consequence_threads (open rumors, "
                    "pressures, deadlines, or unresolved hooks) so the world feels already in motion at Turn 0."
                ),
                user_content=(
                    f"World: {world_name}\nLocations: {', '.join(loc_names)}\n"
                    f"Phases: {', '.join(phase_names)}\n\n" + "\n\n---\n\n".join(_items)
                ),
                temperature=0.25,
            )
        for _ti in range(0, min(len(scens_bp), 20), 4):
            wave2_tasks.append(("turn0", _build_turn0_chunk(list(range(_ti, min(len(scens_bp), _ti + 4))))))

    # Wave 2e: Recurring Calendar Events Deck (makes passing time feel alive)
    async def _build_calendar_events() -> CalendarEventsResult | None:
        return await run_structured_json(
            session,
            schema_model=CalendarEventsResult,
            system_prompt=(
                "Design 3-5 recurring or timed world events tied to this setting's daily/weekly rhythm "
                "(e.g., market day, watch inspection, rainstorm front, guild muster, evening broadcast, midnight reset). "
                "Give each a short name, day_interval (1-7), optional phase from the provided list, crisp summary, "
                "scope ('local'|'faction'|'world'), and location."
            ),
            user_content=(
                f"World: {world_name}\nOverview: {world_desc[:1000]}\n"
                f"Phases: {', '.join(phase_names)}\nLocations: {', '.join(loc_names[:8])}"
            ),
            temperature=0.35,
        )
    wave2_tasks.append(("calendar_events", _build_calendar_events()))

    # Wave 2f: Per-NPC Voice Sheets (mes_example) & Starting Faction Standings
    if cleaned_sec or len(loc_names) >= 2:
        async def _build_voices_and_factions() -> NpcVoiceAndFactionsResult | None:
            return await run_structured_json(
                session,
                schema_model=NpcVoiceAndFactionsResult,
                system_prompt=(
                    "1. For each listed secondary NPC, write 2-3 short, unmistakable sample dialogue lines "
                    "matching their occupation, class, and personality (distinct from the main character). "
                    "2. Define 2-4 real local factions/authorities/groups in this world with starting standing "
                    "(-100..100), initial heat/suspicion (0..100), and a 1-sentence note."
                ),
                user_content=(
                    f"World: {world_name}\nOverview: {world_desc[:1000]}\n"
                    f"Secondary NPCs:\n"
                    + "\n".join(
                        f"- {n.get('name')}: {str(n.get('role') or n.get('summary') or '')[:200]}"
                        for n in cleaned_sec[:8]
                    )
                ),
                temperature=0.4,
            )
        wave2_tasks.append(("voices_factions", _build_voices_and_factions()))

    # Separate tagged vs untagged scenario tasks cleanly
    _wrapped_w2 = [t if isinstance(t, tuple) else ("scen", t) for t in wave2_tasks]
    if _wrapped_w2:
        w2_results = await asyncio.gather(*[coro for _, coro in _wrapped_w2], return_exceptions=True)
        for (tag, _), res in zip(_wrapped_w2, w2_results):
            if isinstance(res, Exception):
                report["warnings"].append(f"wave2_{tag}_failed: {str(res)[:160]}")
                continue
            if tag == "deep_lore" and isinstance(res, list) and res:
                existing_entries.extend(res)
                lore_bp["create"] = True
                lore_bp["name"] = lore_bp.get("name") or f"{world_name} Lorebook"
                lore_bp["entries"] = existing_entries
                blueprint["lorebook"] = lore_bp
                report["lore_entries_added"] += len(res)
            elif tag == "social_graph" and res is not None and getattr(res, "edges", None):
                _rels = list(blueprint.get("relationships") or [])
                _seen_edge = {
                    (str(r.get("source_name") or "").lower(), str(r.get("target_name") or "").lower())
                    for r in _rels
                    if isinstance(r, dict)
                }
                for ed in res.edges:
                    _sk = (ed.source_name.strip().lower(), ed.target_name.strip().lower())
                    if not _sk[0] or not _sk[1] or _sk[0] == _sk[1] or _sk in _seen_edge:
                        continue
                    _seen_edge.add(_sk)
                    _rels.append(
                        {
                            "source_name": ed.source_name.strip(),
                            "target_name": ed.target_name.strip(),
                            "target_type": "character",
                            "relation_type": ed.relation_type.strip()[:40] or "relationship",
                            "status": ed.label.strip()[:120],
                            "affinity": max(0, min(100, int(ed.affinity))),
                            "history": ed.history.strip()[:240],
                        }
                    )
                    report["social_edges_seeded"] += 1
                blueprint["relationships"] = _rels
            elif tag == "spatial_graph" and res is not None and getattr(res, "routes", None):
                _loc_lookup = {str(l.get("name") or "").strip().lower(): l.get("name") for l in locs_bp if l.get("name")}
                _new_conns = []
                for rt in res.routes:
                    _src = _loc_lookup.get(rt.from_location.strip().lower())
                    _dst = _loc_lookup.get(rt.to_location.strip().lower())
                    if not _src or not _dst or _src == _dst:
                        continue
                    _new_conns.append(
                        {
                            "from": _src,
                            "to": _dst,
                            "travel_ticks": max(5, min(240, int(rt.travel_ticks))),
                            "terrain": rt.terrain.strip()[:60] or "route",
                            "route_desc": rt.route_desc.strip()[:220],
                            "bidirectional": bool(rt.bidirectional),
                        }
                    )
                if _new_conns:
                    blueprint["location_connections"] = _new_conns
                    report["spatial_routes_seeded"] = len(_new_conns)
            elif tag == "calendar_events" and res is not None and getattr(res, "events", None):
                _cal = dict(world_bp.get("calendar") or {})
                _cal_evs = []
                for j, ev in enumerate(res.events[:6]):
                    if not ev.name.strip():
                        continue
                    _cal_evs.append(
                        {
                            "id": re.sub(r"[^a-z0-9]+", "_", ev.name.lower()).strip("_")[:28] or f"ev_{j}",
                            "name": ev.name.strip()[:80],
                            "day_interval": max(1, min(30, int(ev.day_interval or 3))),
                            "phase": ev.phase.strip() if ev.phase.strip() in phase_names else "",
                            "summary": ev.summary.strip()[:220],
                            "scope": ev.scope if ev.scope in ("local", "faction", "world") else "world",
                            "location": ev.location.strip()[:80],
                        }
                    )
                if _cal_evs:
                    _cal["events"] = _cal_evs
                    world_bp["calendar"] = _cal
                    report["calendar_events_seeded"] = len(_cal_evs)
            elif tag == "voices_factions" and res is not None:
                _voice_by_nm = {
                    str(v.name or "").strip().lower(): [str(x).strip() for x in (v.sample_lines or []) if str(x).strip()]
                    for v in (res.npc_voices or [])
                }
                for _sn in cleaned_sec:
                    _lines = _voice_by_nm.get(str(_sn.get("name") or "").strip().lower())
                    if _lines:
                        _sn["mes_example"] = "\n".join(
                            f"<START>\n{{{{char}}}}: {ln}" for ln in _lines[:3]
                        )
                if res.factions:
                    _bsnap = dict(blueprint.get("initial_state_snapshot") or {})
                    _bsnap["factions"] = [
                        {
                            "name": f.name.strip()[:80],
                            "standing": max(-100, min(100, int(f.standing or 0))),
                            "heat": max(0, min(100, int(f.heat or 0))),
                            "note": f.note.strip()[:160],
                        }
                        for f in res.factions[:5]
                        if f.name.strip()
                    ]
                    blueprint["initial_state_snapshot"] = _bsnap
                    report["factions_seeded"] = len(_bsnap["factions"])
            elif tag == "turn0" and res is not None and getattr(res, "scenarios", None):
                for item in res.scenarios:
                    if 0 <= item.index < len(scens_bp):
                        sc = scens_bp[item.index]
                        if item.location_name.strip():
                            sc["location_name"] = item.location_name.strip()
                        if item.time_of_day.strip():
                            sc["start_phase"] = item.time_of_day.strip()
                        _init_snap = dict(sc.get("initial_state_snapshot") or {})
                        _wc = dict(_init_snap.get("world_clock") or {})
                        if item.location_name.strip():
                            _wc["location"] = item.location_name.strip()
                        if item.time_of_day.strip():
                            _wc["time_of_day"] = item.time_of_day.strip()
                        _init_snap["world_clock"] = _wc
                        for fk, fv in (
                            ("weather", item.weather),
                            ("character_mood", item.character_mood),
                            ("character_outfit", item.character_outfit),
                            ("current_activity", item.current_activity),
                            ("relationship_status", item.relationship_status),
                        ):
                            if fv and fv.strip():
                                _init_snap[fk] = re.sub(
                                    r"\{\{\s*user\s*\}\}", persona_bp.get("name") or "Traveler", fv.strip(), flags=re.IGNORECASE
                                )
                        if item.starting_inventory:
                            _init_snap["inventory"] = [str(x).strip() for x in item.starting_inventory if str(x).strip()][:10]
                        if item.consequence_threads:
                            _init_snap["consequence_threads"] = [
                                {
                                    "id": re.sub(r"[^a-z0-9]+", "_", th.summary.lower()).strip("_")[:40] or f"hook_{j}",
                                    "summary": th.summary.strip()[:220],
                                    "scope": th.scope if th.scope in ("local", "faction", "world") else "local",
                                    "location": item.location_name.strip() or loc_names[0] if loc_names else "",
                                    "witnesses": [str(w).strip() for w in th.witnesses if str(w).strip()][:6],
                                    "status": "active",
                                }
                                for j, th in enumerate(item.consequence_threads[:3])
                                if th.summary.strip()
                            ]
                        sc["initial_state_snapshot"] = _init_snap
                        report["turn0_seeded"] += 1

    # ── WAVE 3: Lore Overseer Judge Pass (1 Capped Gap-Repair Cycle) ──
    cast_names = [str(c.get("name") or "") for c in chars_bp] + [str(n.get("name") or "") for n in cleaned_sec]
    overseer_prompt = (
        app_config.get_config().get("system_prompts", {}).get("lore_overseer_audit")
        or app_config.DEFAULT_CONFIG["system_prompts"]["lore_overseer_audit"]
    )
    _scen_preview = "\n".join(
        f"  - {sc.get('title') or sc.get('name')}: {str(sc.get('description') or '')[:140]}"
        for sc in scens_bp[:12]
        if isinstance(sc, dict)
    )
    overseer_input = (
        f"World: {world_name}\n"
        f"World Description ({len(world_desc)} chars):\n{world_desc}\n\n"
        f"Calendar Era: {cal.get('era_name')!r}\n"
        f"Cast: {cast_names}\n"
        f"Locations ({len(locs_bp)}): "
        + ", ".join(f"{l.get('name')} ({len(str(l.get('description') or ''))} chars)" for l in locs_bp)
        + f"\nLorebook Entries: {len(lore_bp.get('entries') or [])}\n"
        + f"Scenarios ({len(scens_bp)}):\n{_scen_preview}"
    )
    audit = await run_structured_json(
        session,
        schema_model=OverseerAuditResult,
        system_prompt=overseer_prompt,
        user_content=overseer_input,
        temperature=0.25,
        timeout=45.0,
    )

    if audit is not None:
        repair_tasks = []
        existing_loc_low = {str(l.get("name") or "").strip().lower() for l in locs_bp}
        # Act on missing locations without the old hard `len >= 5` stop (cap at 3 targeted additions)
        add_locs = [
            ml
            for ml in audit.missing_locations
            if ml.name.strip() and _clean_location_name(ml.name).lower() not in existing_loc_low
        ][:3]
        _style_tok = str((world_bp.get("art_prompts") or {}).get("style_tokens") or "").strip()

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
            img_prompt = (
                f"scenic environment art of {lname} in {world_name}, detailed architecture, atmospheric lighting, no characters"
                + (f", {_style_tok}" if _style_tok else "")
            )
            return {
                "name": lname,
                "description": desc,
                "atmosphere": spec.purpose or f"Everyday atmosphere of {world_name}",
                "tags": ["overseer-added", "world location"],
                "default_time": cal.get("phases", [{}])[0].get("name", "Morning") if cal.get("phases") else "Morning",
                "image_prompt": img_prompt[:550],
                "selected": True,
            }

        async def _expand_thin_location(loc_item: dict[str, Any]) -> tuple[dict[str, Any], str]:
            lname = str(loc_item.get("name") or "")
            txt = await _run_field_text(
                session,
                system_prompt=(
                    "Expand this thin location description into 2-3 vivid, sensory third-person paragraphs covering "
                    "architecture, light/weather shifts, textures, sounds, and everyday public life. NEVER use 'you'/'your'."
                ),
                user_content=(
                    f"World: {world_name}\nLocation: {lname}\n"
                    f"Existing description: {loc_item.get('description') or ''}\n"
                    f"Atmosphere: {loc_item.get('atmosphere') or ''}"
                ),
                floor=900,
            )
            return loc_item, (txt or "").strip()

        async def _write_missing_lore_topic(topic: str) -> dict[str, Any] | None:
            txt = await _run_field_text(
                session,
                system_prompt=(
                    "Write one rich encyclopedia lorebook entry (2-3 vivid paragraphs) in neutral third person "
                    "(NEVER 'you'/'your'/'{{user}}'). Focus on concrete facts, sensory detail, and playable hooks."
                ),
                user_content=f"World: {world_name}\nOverview:\n{world_desc[:2000]}\nTopic to cover: {topic}",
                floor=900,
            )
            body = re.sub(r"\{\{\s*user\s*\}\}", "a newcomer", (txt or "").strip(), flags=re.IGNORECASE)
            if len(body) < 80:
                return None
            _keys = [topic.strip(), *[w.strip().lower() for w in re.findall(r"[A-Za-z]{4,}", topic)[:5]]]
            return {
                "keys": list(dict.fromkeys(_keys))[:8],
                "content": body,
                "category": "overseer-lore",
                "enabled": True,
                "constant": False,
                "always_on": False,
                "tags": ["world-encyclopedia", "overseer-added"],
            }

        for ml in add_locs:
            repair_tasks.append(("add_loc", _write_missing_location(ml)))

        _thin_names_low = {str(n or "").strip().lower() for n in (audit.thin_locations or []) if str(n or "").strip()}
        for l_item in locs_bp:
            _ln_low = str(l_item.get("name") or "").strip().lower()
            if _ln_low in _thin_names_low or len(str(l_item.get("description") or "").strip()) < 160:
                repair_tasks.append(("expand_loc", _expand_thin_location(l_item)))

        for _topic in (audit.missing_lore_topics or [])[:6]:
            if str(_topic or "").strip():
                repair_tasks.append(("add_lore", _write_missing_lore_topic(str(_topic).strip())))

        if repair_tasks:
            coros = [coro for _, coro in repair_tasks]
            results = await asyncio.gather(*coros, return_exceptions=True)
            for (kind_tag, _), res in zip(repair_tasks, results):
                if isinstance(res, Exception) or not res:
                    if isinstance(res, Exception):
                        report["warnings"].append(f"wave3_{kind_tag}_failed: {str(res)[:120]}")
                    continue
                if kind_tag == "add_loc":
                    locs_bp.append(res)
                    report["locations_added"] += 1
                elif kind_tag == "expand_loc":
                    _target_l, _expanded = res
                    if len(_expanded) > len(str(_target_l.get("description") or "")):
                        _target_l["description"] = _expanded
                        report["locations_expanded"] += 1
                elif kind_tag == "add_lore":
                    _lb_entries = list(lore_bp.get("entries") or [])
                    _lb_entries.append(res)
                    lore_bp["create"] = True
                    lore_bp["name"] = lore_bp.get("name") or f"{world_name} Lorebook"
                    lore_bp["entries"] = _lb_entries
                    blueprint["lorebook"] = lore_bp
                    report["lore_entries_added"] += 1

        # Act on Overseer cast_issues (rename / split / demote)
        for ci in audit.cast_issues or []:
            _cur_low = str(ci.current_name or "").strip().lower()
            if not _cur_low:
                continue
            for c_list in (chars_bp, cleaned_sec):
                for c_row in c_list:
                    if str(c_row.get("name") or "").strip().lower() != _cur_low:
                        continue
                    if ci.action == "demote":
                        c_row["cast_tier"] = "role"
                        report["cast_issues_applied"] += 1
                    elif ci.action == "rename" and ci.suggested_names:
                        _new_nm = ci.suggested_names[0].strip()
                        if _new_nm and len(_new_nm) <= 44:
                            _old_nm = c_row["name"]
                            report["renames"].append({"kind": "overseer_cast", "from": _old_nm, "to": _new_nm})
                            c_row["name"] = _new_nm
                            report["cast_issues_applied"] += 1
                            # Keep relationship graph edge names synced with the Overseer rename
                            for _rel in blueprint.get("relationships") or []:
                                if isinstance(_rel, dict):
                                    for _rk in ("source_name", "target_name"):
                                        if str(_rel.get(_rk) or "").strip().lower() == _old_nm.lower():
                                            _rel[_rk] = _new_nm
                    elif ci.action == "split" and c_list is cleaned_sec and len(ci.suggested_names) >= 2:
                        _extras = []
                        for _sn in ci.suggested_names[:3]:
                            _sn_c = _sn.strip()
                            if _sn_c:
                                _extras.append({**c_row, "name": _sn_c})
                        if _extras:
                            c_row["name"] = _extras[0]["name"]
                            cleaned_sec.extend(_extras[1:])
                            report["cast_issues_applied"] += 1

        for l_item in locs_bp:
            ld = str(l_item.get("description") or "").strip()
            ln = str(l_item.get("name") or "")
            if ld and _find_neutrality_violations(ld, cast_names, location_name=ln):
                l_item["description"] = await _enforce_neutral_setting_text(
                    session, kind="location", label=ln, text=ld, character_names=cast_names, max_len=None
                )

        # ── WAVE 3.5: Cross-Entity Integrity Pass & Style-Matched Art Prompts ──
        _valid_loc_names = [str(l.get("name") or "").strip() for l in locs_bp if isinstance(l, dict) and l.get("name")]
        _valid_loc_map = {n.lower(): n for n in _valid_loc_names}
        _fallback_loc = _valid_loc_names[0] if _valid_loc_names else "Starting Scene"
        _style_tok = str((world_bp.get("art_prompts") or {}).get("style_tokens") or "").strip()

        for l_item in locs_bp:
            _ip = str(l_item.get("image_prompt") or "").strip()
            if not _ip:
                l_item["image_prompt"] = (
                    f"scenic environment art of {l_item.get('name')} in {world_name}, atmospheric lighting, no characters"
                    + (f", {_style_tok}" if _style_tok else "")
                )[:550]
            elif _style_tok and _style_tok.split(",")[0].strip().lower() not in _ip.lower():
                l_item["image_prompt"] = f"{_ip}, {_style_tok}"[:550]

        for sc in scens_bp:
            if not isinstance(sc, dict):
                continue
            _sln = str(sc.get("location_name") or "").strip().lower()
            if _sln and _sln in _valid_loc_map:
                sc["location_name"] = _valid_loc_map[_sln]
            elif _valid_loc_names:
                sc["location_name"] = _fallback_loc
            if not str(sc.get("start_phase") or "").strip() and phase_names:
                sc["start_phase"] = phase_names[1] if len(phase_names) > 1 else phase_names[0]

        # Connect any orphan (e.g. Overseer-added) locations into the spatial graph so every place is reachable
        _conns = list(blueprint.get("location_connections") or [])
        _connected_low: set[str] = set()
        for _cn in _conns:
            if isinstance(_cn, dict):
                _connected_low.add(str(_cn.get("from") or "").strip().lower())
                _connected_low.add(str(_cn.get("to") or "").strip().lower())
        if _valid_loc_names:
            _hub = _valid_loc_names[0]
            for _ln in _valid_loc_names:
                if _ln.lower() not in _connected_low and _ln != _hub:
                    _conns.append(
                        {
                            "from": _hub,
                            "to": _ln,
                            "travel_ticks": 18,
                            "terrain": "street",
                            "route_desc": f"A well-worn path linking {_hub} and {_ln}.",
                            "bidirectional": True,
                        }
                    )
                    _connected_low.add(_ln.lower())
                    report["spatial_routes_seeded"] += 1
        blueprint["location_connections"] = _conns

        # Ensure secondary NPCs have clean tier/scope defaults and scrub {{user}} in relationships
        for _sn in cleaned_sec:
            if not _sn.get("cast_tier"):
                _sn["cast_tier"] = "role"
            if not _sn.get("binding_scope"):
                _sn["binding_scope"] = "location" if _sn["cast_tier"] == "role" else "world"
        _pname_clean = str(persona_bp.get("name") or "Traveler").strip()
        _primary_clean = str(primary_char.get("name") or "Character").strip()
        for _rel in blueprint.get("relationships") or []:
            if isinstance(_rel, dict):
                for _rk in ("source_name", "target_name", "status", "history"):
                    if isinstance(_rel.get(_rk), str) and "{{user}}" in _rel[_rk].lower():
                        _rel[_rk] = re.sub(r"\{\{\s*user\s*\}\}", _pname_clean, _rel[_rk], flags=re.IGNORECASE)

        # Scrub {{user}}, {{char}}, and pre-rename trope titles from base initial_state_snapshot
        _base_snap = blueprint.get("initial_state_snapshot")
        if isinstance(_base_snap, dict):
            for _sk, _sv in list(_base_snap.items()):
                if isinstance(_sv, str):
                    _cv = re.sub(r"\{\{\s*user\s*\}\}", _pname_clean, _sv, flags=re.IGNORECASE)
                    _cv = re.sub(r"\{\{\s*char\s*\}\}", _primary_clean, _cv, flags=re.IGNORECASE)
                    _base_snap[_sk] = _cv
            _bwc = _base_snap.get("world_clock")
            if isinstance(_bwc, dict):
                for _ce in _bwc.get("chronology_log") or []:
                    if isinstance(_ce, dict) and isinstance(_ce.get("event"), str):
                        _ev = _ce["event"]
                        for _rn in report.get("renames") or []:
                            if _rn.get("kind") == "person" and _rn.get("from") and _rn.get("to"):
                                _ev = _ev.replace(_rn["from"], _rn["to"])
                        _ce["event"] = re.sub(r"\{\{\s*user\s*\}\}", _pname_clean, _ev, flags=re.IGNORECASE)
                # Mirror primary scenario's seeded consequence_threads into base snapshot when missing
                if not _base_snap.get("consequence_threads") and scens_bp:
                    _p_scen = next((s for s in scens_bp if s.get("is_primary")), scens_bp[0])
                    _p_threads = ((_p_scen.get("initial_state_snapshot") or {}).get("consequence_threads")) or []
                    if _p_threads:
                        _base_snap["consequence_threads"] = list(_p_threads)

        for c_item in [*chars_bp, *cleaned_sec]:
            if not isinstance(c_item, dict):
                continue
            _dloc = str(c_item.get("default_location") or "").strip().lower()
            if _dloc and _dloc in _valid_loc_map:
                c_item["default_location"] = _valid_loc_map[_dloc]
            elif _valid_loc_names and c_item.get("presence_kind") not in ("place", "setting"):
                c_item["default_location"] = _fallback_loc
            for slot in c_item.get("schedule") or []:
                if not isinstance(slot, dict):
                    continue
                _sl = str(slot.get("location_name") or "").strip().lower()
                if _sl in _valid_loc_map:
                    slot["location_name"] = _valid_loc_map[_sl]
                elif _valid_loc_names:
                    slot["location_name"] = _fallback_loc

        # Deduplicate lore entries by normalized content prefix
        _dedup_entries = []
        _seen_lore_body: set[str] = set()
        for _le in lore_bp.get("entries") or []:
            if not isinstance(_le, dict):
                continue
            _sig = re.sub(r"\s+", " ", str(_le.get("content") or "").strip().lower())[:140]
            if _sig and _sig in _seen_lore_body:
                continue
            if _sig:
                _seen_lore_body.add(_sig)
            _dedup_entries.append(_le)
        if lore_bp.get("entries") is not None:
            lore_bp["entries"] = _dedup_entries

        blueprint.setdefault("analysis_meta", {})["overseer_audit"] = {
            "score": audit.score,
            "verdict": audit.verdict,
            "locations_added": report["locations_added"],
            "locations_expanded": report["locations_expanded"],
            "cast_issues_applied": report["cast_issues_applied"],
            "lorebook_entries_total": len(lore_bp.get("entries") or []),
        }
    blueprint.setdefault("analysis_meta", {})["enrichment_report"] = report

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
        timeout=45.0,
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
