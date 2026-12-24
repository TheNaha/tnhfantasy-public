"""Canonical TimelineState schema and World Hub overlay engine.

Single source of truth for the mutable per-timeline world state shared across:
- Roleplay Chat (`Chat.state_snapshot`)
- Story Sandbox (`Story.state_snapshot`)
- Timeline Commits (`TimelineCommit.state_snapshot`)
- Living World Presence (`living_world_service.resolve_world_presence`)
- Statekeeper (`updater_service`)
- Context Builder (`context_builder.build_system_prompt_sections`)
- World Hub Active Timeline Overlay (served via the worlds dashboard /
  timeline-graph routes in `api/routes/world_vault/worlds.py`; there is no
  dedicated `/hub` route — audit D-4)

Base World tables (`World`, `Location`, `Character`, `WorldEdge`) remain the
Genesis / Canon (Day 0) record. Every active timeline carries structured deltas
inside `state_snapshot`, and only explicit `Promote to Canon` writes those
deltas back to the base tables.
"""

from __future__ import annotations

import copy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlmodel import Session, select

from core.entities import Character, Location, World


class SceneObject(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    holder: str = Field(pattern=r"^(persona|(character|location):.+)$")
    portable: bool = True
    condition: Literal["intact", "damaged", "broken"] = "intact"
    character_id: str | None = None


class Transit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    depart_at: int = Field(ge=0)
    arrive_at: int = Field(ge=0)


class NpcPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    goal: str = Field(min_length=1)
    location_id: str = Field(min_length=1)
    due_day: int = Field(ge=1, le=2_147_483_647)
    due_tick: int = Field(ge=0)
    action: Literal["visit", "meet", "give", "repair", "tell", "attempt"]
    object_id: str | None = None
    target_id: str | None = None
    thread_id: str | None = None
    status: Literal["pending", "completed", "blocked", "missed"] = "pending"
    cause_event_id: str | None = None
    in_transit: Transit | None = None

    @model_validator(mode="after")
    def check_requirements(self):
        if self.action in ("meet", "give", "tell") and (not self.target_id or self.target_id == self.actor_id):
            raise ValueError("Choose another character for the meeting, gift or disclosure.")
        if self.action in ("give", "repair") and not self.object_id:
            raise ValueError("Choose an object for this plan.")
        if self.action == "tell" and not self.thread_id:
            raise ValueError("Choose a known fact to disclose.")
        if self.in_transit and (self.in_transit.arrive_at < self.in_transit.depart_at or self.status != "pending"):
            raise ValueError("Only pending trips with a valid arrival can be in transit.")
        return self


# ── Coarse Statekeeper Domains (System 1 -> Statekeeper) ────────────────────
# Replaces 16 noisy micro-gates with 4 clear domains.
COARSE_STATE_DOMAINS: tuple[str, ...] = (
    "scene_and_time",
    "characters",
    "world_and_memory",
    "illustrate",
)

# NOTE (audit D-3, 2026-12-14): DOMAIN_TO_UPDATER_FIELDS and its only
# consumer domains_to_allowed_fields() had zero callers repo-wide
# (grep-proven) and were deleted. LEGACY_GATE_TO_DOMAIN below stays:
# legacy_gates_to_domains() is exercised by test_timeline_state_contract.

# Map legacy 16 Laya audit gates into the 4 coarse domains so older prompts or
# callers continue working seamlessly.
LEGACY_GATE_TO_DOMAIN: dict[str, str] = {
    "gate_story_location": "scene_and_time",
    "gate_story_time": "scene_and_time",
    "gate_world_clock": "scene_and_time",
    "gate_scene_summary": "scene_and_time",
    "gate_character_mood": "characters",
    "gate_current_activity": "characters",
    "gate_character_outfit": "characters",
    "gate_relationship_status": "characters",
    "gate_relationships": "characters",
    "gate_inventory": "characters",
    "gate_character_skills": "characters",
    "gate_user_skills": "characters",
    "gate_emotional_tone": "characters",
    "gate_scene_tension": "characters",
    "gate_new_memories": "world_and_memory",
    "gate_new_lore": "world_and_memory",
}


def legacy_gates_to_domains(gates: dict[str, Any] | None, threshold: float = 0.5) -> dict[str, bool]:
    """Collapse legacy 16 numeric/bool gates (or already-coarse flags) into the 4 domains."""
    out = {d: False for d in COARSE_STATE_DOMAINS}
    if not isinstance(gates, dict):
        return out
    for dom in COARSE_STATE_DOMAINS:
        val = gates.get(dom)
        if isinstance(val, bool):
            out[dom] = val
        elif isinstance(val, (int, float)) and val >= threshold:
            out[dom] = True
    for gate_key, dom in LEGACY_GATE_TO_DOMAIN.items():
        val = gates.get(gate_key)
        if isinstance(val, bool) and val:
            out[dom] = True
        elif isinstance(val, (int, float)) and val >= threshold:
            out[dom] = True
    return out


# ── Normalization Helpers ───────────────────────────────────────────────────


def normalize_whereabouts_entry(raw: Any) -> dict[str, Any] | None:
    """Normalize a single `npc_whereabouts` value (string or dict) into a canonical dict."""
    if isinstance(raw, str):
        loc = raw.strip()
        if not loc:
            return None
        return {"location": loc, "activity": "Present (live scene)"}
    if isinstance(raw, dict):
        loc = str(raw.get("location") or raw.get("station") or "").strip()
        if not loc and not raw.get("location_id"):
            return None
        entry: dict[str, Any] = {"location": loc}
        if raw.get("location_id"):
            entry["location_id"] = str(raw["location_id"])
        if type(raw.get("tick")) is int:
            entry["tick"] = raw["tick"]
        if raw.get("station"):
            entry["station"] = str(raw["station"]).strip()
            if not raw.get("location"):
                entry.pop("location", None)
        if isinstance(raw.get("day"), int):
            entry["day"] = raw["day"]
        if isinstance(raw.get("phase"), str) and raw["phase"].strip():
            entry["phase"] = raw["phase"].strip()
        if isinstance(raw.get("activity"), str) and raw["activity"].strip():
            entry["activity"] = raw["activity"].strip()
        return entry
    return None


def extract_whereabouts_map(state_snapshot: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Return `{char_name_lower: normalized_whereabouts_dict}` from any snapshot."""
    if not isinstance(state_snapshot, dict):
        return {}
    raw_wb = state_snapshot.get("npc_whereabouts")
    if not isinstance(raw_wb, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name, val in raw_wb.items():
        key = str(name or "").strip().lower()
        if not key:
            continue
        norm = normalize_whereabouts_entry(val)
        if norm is not None:
            if norm.get("station"):
                norm.setdefault("location", norm["station"])
            norm["actor"] = str(name).strip()
            out[key] = norm
    return out


def normalize_schedule_overrides(state_snapshot: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    """Return `{char_name_lower: [override_slot, ...]}` from `state_snapshot['npc_schedule_overrides']`."""
    if not isinstance(state_snapshot, dict):
        return {}
    raw = state_snapshot.get("npc_schedule_overrides")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    for char_name, slots in raw.items():
        key = str(char_name or "").strip().lower()
        if not key or not isinstance(slots, list):
            continue
        cleaned: list[dict[str, Any]] = []
        for slot in slots:
            if not isinstance(slot, dict):
                continue
            phase = str(slot.get("phase") or "").strip()
            loc_name = str(slot.get("location_name") or slot.get("location") or "").strip()
            activity = str(slot.get("activity") or "").strip()
            if not phase and not loc_name:
                continue
            item: dict[str, Any] = {
                "phase": phase,
                "location_name": loc_name,
                "activity": activity,
                "overridden": True,
            }
            if slot.get("location_id"):
                item["location_id"] = str(slot["location_id"])
            if isinstance(slot.get("start_tick"), int):
                item["start_tick"] = slot["start_tick"]
            if isinstance(slot.get("end_tick"), int):
                item["end_tick"] = slot["end_tick"]
            if isinstance(slot.get("reason"), str) and slot["reason"].strip():
                item["reason"] = slot["reason"].strip()
            cleaned.append(item)
        if cleaned:
            out[key] = cleaned
    return out


def effective_character_schedule(
    character_name: str,
    base_schedule: list[dict[str, Any]] | None,
    state_snapshot: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], bool]:
    """Overlay timeline `npc_schedule_overrides` on top of `Character.schedule`.

    Returns `(effective_slots, has_overrides)`.
    """
    base = [copy.deepcopy(s) for s in (base_schedule or []) if isinstance(s, dict)]
    overrides_map = normalize_schedule_overrides(state_snapshot)
    char_overrides = overrides_map.get((character_name or "").strip().lower())
    if not char_overrides:
        return base, False

    by_phase: dict[str, int] = {}
    for idx, slot in enumerate(base):
        ph = str(slot.get("phase") or "").strip().lower()
        if ph:
            by_phase[ph] = idx

    for ov in char_overrides:
        ph = str(ov.get("phase") or "").strip().lower()
        if ph and ph in by_phase:
            merged = {**base[by_phase[ph]], **ov, "overridden": True}
            base[by_phase[ph]] = merged
        else:
            base.append(dict(ov))
    return base, True


def normalize_location_states(state_snapshot: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Return `{loc_name_lower: {location, status, summary, updated_day}}`."""
    if not isinstance(state_snapshot, dict):
        return {}
    raw = state_snapshot.get("location_states")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for loc_name, val in raw.items():
        name_clean = str(loc_name or "").strip()
        if not name_clean:
            continue
        if isinstance(val, str) and val.strip():
            out[name_clean.lower()] = {
                "location": name_clean,
                "status": val.strip()[:80],
                "summary": "",
                "updated_day": None,
            }
        elif isinstance(val, dict):
            status = str(val.get("status") or "").strip()[:80]
            summary = str(val.get("summary") or "").strip()[:240]
            if not status and not summary:
                continue
            out[name_clean.lower()] = {
                "location": name_clean,
                "status": status or "Changed",
                "summary": summary,
                "updated_day": val.get("updated_day") if isinstance(val.get("updated_day"), int) else None,
            }
    return out


def normalize_world_flags(state_snapshot: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Return normalized list of `{key, value, summary, day, scope}` world consequences.

    `scope` defaults to `"timeline"` so run consequences stay cleanly reversible
    and isolated per timeline unless explicitly promoted to `"world"`.
    """
    if not isinstance(state_snapshot, dict):
        return []
    raw = state_snapshot.get("world_flags")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str) and item.strip():
            key = item.strip()[:80]
            if key.lower() not in seen:
                seen.add(key.lower())
                out.append({"key": key, "value": True, "summary": key, "day": None, "scope": "timeline"})
        elif isinstance(item, dict):
            key = str(item.get("key") or item.get("summary") or "").strip()[:80]
            if not key or key.lower() in seen:
                continue
            seen.add(key.lower())
            raw_scope = str(item.get("scope") or "timeline").strip().lower()
            scope = "world" if raw_scope == "world" else "timeline"
            out.append(
                {
                    "key": key,
                    "value": item.get("value", True),
                    "summary": _trim_word(str(item.get("summary") or key), 220),
                    "day": item.get("day") if isinstance(item.get("day"), int) else None,
                    "scope": scope,
                }
            )
    return out


def shared_world_flags(
    session,
    world_id: str | None,
    *,
    exclude_timeline_id: str | None = None,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Collect explicitly promoted `scope="world"` flags across active runs in `world_id`."""
    if session is None or not world_id:
        return []
    try:
        from sqlmodel import select
        from core.entities import Chat, Story

        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for model in (Chat, Story):
            rows = session.exec(select(model).where(model.world_id == world_id)).all()
            for row in rows:
                if exclude_timeline_id and getattr(row, "timeline_id", None) == exclude_timeline_id:
                    continue
                for flag in normalize_world_flags(getattr(row, "state_snapshot", None)):
                    if flag.get("scope") != "world":
                        continue
                    k = flag["key"].lower()
                    if k in seen:
                        continue
                    seen.add(k)
                    out.append(flag)
                    if len(out) >= limit:
                        return out
        return out
    except Exception:
        return []


def location_parent_id(loc: Any) -> str | None:
    """Return parent location id encoded via `parent:<id>` tag, if any."""
    tags = getattr(loc, "tags", None) if not isinstance(loc, dict) else loc.get("tags")
    for raw in tags or []:
        s = str(raw or "").strip()
        if s.lower().startswith("parent:") and len(s) > 7:
            return s.split(":", 1)[1].strip() or None
    return None


def normalize_relationship_arcs(state_snapshot: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Normalize `state_snapshot['relationships']` into structured arc cards."""
    if not isinstance(state_snapshot, dict):
        return []
    raw = state_snapshot.get("relationships")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("target") or item.get("character") or "").strip()[:80]
        if not name:
            continue
        entry: dict[str, Any] = {
            "name": name,
            "target_type": str(item.get("target_type") or "character").strip().lower(),
            **{k: item[k] for k in ("target_id", "audience", "cause_event_id") if k in item},
            "stage": str(item.get("stage") or item.get("status") or "Acquaintance").strip()[:48],
            "impression": _trim_word(str(item.get("impression") or item.get("summary") or ""), 180),
            "last_shift_reason": _trim_word(str(item.get("last_shift_reason") or item.get("reason") or ""), 140),
        }
        for key in ("trust", "affection", "tension", "affinity"):
            val = item.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                entry[key] = max(0, min(100, int(round(val))))
        out.append(entry)
    return out


def normalize_ttrpg_resources(state_snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """Return normalized TTRPG lens state (currency, rank, conditions, stats)."""
    if not isinstance(state_snapshot, dict):
        return {"currency": None, "currency_name": "coin", "rank": None, "conditions": [], "stats": {}}
    lens = state_snapshot.get("lens_state") if isinstance(state_snapshot.get("lens_state"), dict) else {}
    ttrpg = lens.get("ttrpg_mechanics") if isinstance(lens.get("ttrpg_mechanics"), dict) else {}
    conds_raw = ttrpg.get("conditions") or state_snapshot.get("conditions") or []
    conditions = [str(c).strip()[:60] for c in conds_raw if str(c).strip()] if isinstance(conds_raw, list) else []
    stats_raw = ttrpg.get("stats") if isinstance(ttrpg.get("stats"), dict) else {}
    currency = ttrpg.get("currency")
    return {
        "currency": currency if isinstance(currency, (int, float)) and not isinstance(currency, bool) else None,
        "currency_name": str(ttrpg.get("currency_name") or "coin").strip()[:24],
        "rank": str(ttrpg.get("rank")).strip()[:40] if ttrpg.get("rank") else None,
        "conditions": conditions[:12],
        "stats": stats_raw,
    }


def normalize_factions(state_snapshot: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Return normalized list of `{name, standing, heat, status, note}` faction standings."""
    if not isinstance(state_snapshot, dict):
        return []
    raw = state_snapshot.get("factions")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str) and item.strip():
            nm = item.strip()[:80]
            if nm.lower() not in seen:
                seen.add(nm.lower())
                out.append({"name": nm, "standing": 0, "heat": 0, "status": "neutral", "note": ""})
        elif isinstance(item, dict):
            nm = str(item.get("name") or "").strip()[:80]
            if not nm or nm.lower() in seen:
                continue
            seen.add(nm.lower())
            try:
                standing = max(-100, min(100, int(item.get("standing") or 0)))
            except (TypeError, ValueError, OverflowError):
                standing = 0
            try:
                heat = max(0, min(100, int(item.get("heat") or 0)))
            except (TypeError, ValueError, OverflowError):
                heat = 0
            status = str(item.get("status") or "").strip()[:40]
            if not status:
                status = (
                    "hunted"
                    if heat >= 70
                    else "watched"
                    if heat >= 35
                    else "allied"
                    if standing >= 50
                    else "trusted"
                    if standing >= 20
                    else "hostile"
                    if standing <= -40
                    else "wary"
                    if standing <= -15
                    else "neutral"
                )
            out.append(
                {
                    "name": nm,
                    "standing": standing,
                    "heat": heat,
                    "status": status,
                    "note": _trim_word(str(item.get("note") or ""), 160),
                }
            )
    return out


def normalize_timeline_state(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Return a deep-copied `state_snapshot` with canonical living-world fields normalized."""
    snap = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    if isinstance(snap.get("npc_whereabouts"), dict):
        norm_wb: dict[str, Any] = {}
        for k, v in snap["npc_whereabouts"].items():
            name = str(k or "").strip()
            entry = normalize_whereabouts_entry(v)
            if name and entry is not None:
                norm_wb[name] = entry
        snap["npc_whereabouts"] = norm_wb
    if isinstance(snap.get("location_states"), dict):
        norm_ls: dict[str, Any] = {}
        for entry in normalize_location_states(snap).values():
            norm_ls[entry["location"]] = {
                "status": entry["status"],
                "summary": entry["summary"],
                "updated_day": entry["updated_day"],
            }
        snap["location_states"] = norm_ls
    if isinstance(snap.get("world_flags"), list):
        snap["world_flags"] = normalize_world_flags(snap)
    for key, schema in (("objects", SceneObject), ("npc_plans", NpcPlan)):
        if key not in snap:
            continue
        cleaned = {}
        rows = snap[key] if isinstance(snap[key], list) else []
        for row in rows:
            try:
                valid = schema.model_validate(row)
            except ValueError:
                continue
            cleaned.setdefault(valid.id, valid.model_dump(exclude_none=True))
        if len(cleaned) != len(rows) or not isinstance(snap[key], list):
            warning = f"Some {key} could not be placed. Review them in Director."
            if warning not in snap.get("placement_warnings", []):
                snap.setdefault("placement_warnings", []).append(warning)
        snap[key] = list(cleaned.values())
    if "scene_character_ids" in snap:
        raw_ids = snap["scene_character_ids"]
        roster = [i for i in raw_ids if isinstance(i, str) and i] if isinstance(raw_ids, list) else []
        if not isinstance(raw_ids, list) or len(roster) != len(raw_ids):
            warning = "Some participants could not be placed. Review them in Director."
            if warning not in snap.get("placement_warnings", []):
                snap.setdefault("placement_warnings", []).append(warning)
        snap["scene_character_ids"] = list(dict.fromkeys(roster))
    return snap


def merge_state_deltas(
    base_snapshot: dict[str, Any] | None,
    deltas: dict[str, Any] | None,
    *,
    day: int | None = None,
    phase: str | None = None,
) -> dict[str, Any]:
    """Merge structured living-world deltas onto a fresh deep copy of `base_snapshot`."""
    snap = normalize_timeline_state(base_snapshot)
    if not isinstance(deltas, dict) or not deltas:
        return snap

    wc = snap.get("world_clock") if isinstance(snap.get("world_clock"), dict) else {}
    eff_day = day if isinstance(day, int) else (wc.get("day") if isinstance(wc.get("day"), int) else 1)
    eff_phase = phase or (wc.get("time_of_day") if isinstance(wc.get("time_of_day"), str) else None)

    # 1. npc_whereabouts
    raw_wb = deltas.get("npc_whereabouts")
    if isinstance(raw_wb, dict) and raw_wb:
        wb = dict(snap.get("npc_whereabouts") or {}) if isinstance(snap.get("npc_whereabouts"), dict) else {}
        for actor, val in raw_wb.items():
            actor_name = str(actor or "").strip()
            entry = normalize_whereabouts_entry(val)
            if actor_name and entry is not None:
                entry.setdefault("day", eff_day)
                if eff_phase and "phase" not in entry:
                    entry["phase"] = eff_phase
                wb[actor_name] = entry
        snap["npc_whereabouts"] = wb

    # 2. npc_schedule_overrides
    raw_sched = deltas.get("npc_schedule_overrides")
    if isinstance(raw_sched, dict) and raw_sched:
        existing = (
            copy.deepcopy(snap.get("npc_schedule_overrides"))
            if isinstance(snap.get("npc_schedule_overrides"), dict)
            else {}
        )
        for actor, slots in raw_sched.items():
            actor_name = str(actor or "").strip()
            if not actor_name or not isinstance(slots, list):
                continue
            cur_slots = list(existing.get(actor_name) or [])
            by_phase = {
                str(s.get("phase") or "").strip().lower(): i for i, s in enumerate(cur_slots) if isinstance(s, dict)
            }
            for slot in slots:
                if not isinstance(slot, dict):
                    continue
                ph = str(slot.get("phase") or "").strip()
                loc = str(slot.get("location_name") or slot.get("location") or "").strip()
                act = str(slot.get("activity") or "").strip()
                if not ph and not loc:
                    continue
                clean_slot = {
                    "phase": ph,
                    "location_name": loc,
                    "activity": act,
                    "reason": str(slot.get("reason") or "").strip()[:160],
                    "updated_day": eff_day,
                }
                if ph.lower() in by_phase:
                    cur_slots[by_phase[ph.lower()]] = clean_slot
                else:
                    by_phase[ph.lower()] = len(cur_slots)
                    cur_slots.append(clean_slot)
            if cur_slots:
                existing[actor_name] = cur_slots
        snap["npc_schedule_overrides"] = existing

    # 3. location_states
    raw_ls = deltas.get("location_states")
    if isinstance(raw_ls, dict) and raw_ls:
        ls = dict(snap.get("location_states") or {}) if isinstance(snap.get("location_states"), dict) else {}
        for loc_name, val in raw_ls.items():
            name = str(loc_name or "").strip()
            if not name:
                continue
            if isinstance(val, str) and val.strip():
                ls[name] = {"status": val.strip()[:80], "summary": "", "updated_day": eff_day}
            elif isinstance(val, dict):
                status = str(val.get("status") or "").strip()[:80]
                summary = str(val.get("summary") or "").strip()[:240]
                if status or summary:
                    ls[name] = {
                        "status": status or "Changed",
                        "summary": summary,
                        "updated_day": val.get("updated_day") if isinstance(val.get("updated_day"), int) else eff_day,
                    }
        snap["location_states"] = ls

    # 4. world_flags
    raw_flags = deltas.get("world_flags")
    if isinstance(raw_flags, list) and raw_flags:
        merged_flags = normalize_world_flags(snap)
        by_key = {f["key"].lower(): i for i, f in enumerate(merged_flags)}
        for item in raw_flags:
            if isinstance(item, str) and item.strip():
                k = item.strip()[:80]
                rec = {"key": k, "value": True, "summary": k, "day": eff_day}
            elif isinstance(item, dict):
                k = str(item.get("key") or item.get("summary") or "").strip()[:80]
                if not k:
                    continue
                rec = {
                    "key": k,
                    "value": item.get("value", True),
                    "summary": _trim_word(str(item.get("summary") or k), 220),
                    "day": item.get("day") if isinstance(item.get("day"), int) else eff_day,
                }
            else:
                continue
            if rec["key"].lower() in by_key:
                merged_flags[by_key[rec["key"].lower()]] = rec
            else:
                by_key[rec["key"].lower()] = len(merged_flags)
                merged_flags.append(rec)
        snap["world_flags"] = merged_flags[-25:]

    # 5. consequence_threads — structured causal consequences/rumors with scope & witnesses
    _STOPWORDS = frozenset(
        {
            "the",
            "a",
            "an",
            "of",
            "in",
            "at",
            "to",
            "is",
            "was",
            "were",
            "are",
            "for",
            "on",
            "and",
            "or",
            "with",
            "from",
            "that",
            "this",
            "by",
            "as",
            "her",
            "his",
            "its",
            "their",
            "who",
            "what",
            "be",
            "been",
            "has",
            "have",
            "had",
            "not",
            "into",
            "over",
            "under",
            "about",
            "while",
            "after",
            "before",
            "during",
            "also",
            "still",
            "possibly",
            "raising",
            "leaving",
            "openly",
            "finds",
            "found",
            "held",
            "kept",
            "made",
            "used",
            "being",
            "them",
            "they",
            "she",
            "he",
            "it",
        }
    )

    def _content_tokens(text: str) -> set[str]:
        import re as _re

        return {w for w in _re.findall(r"[a-z0-9]{3,}", (text or "").lower()) if w not in _STOPWORDS}

    def _find_similar_thread(existing: list[dict[str, Any]], summary: str, tid: str) -> int | None:
        toks = _content_tokens(summary)
        id_toks = _content_tokens(tid.replace("_", " "))
        all_toks = toks | id_toks
        if not all_toks:
            return None
        best_idx = None
        best_score = 0.0
        for i, prev in enumerate(existing):
            if str(prev.get("status") or "").lower() == "resolved":
                continue
            ptoks = _content_tokens(str(prev.get("summary") or "")) | _content_tokens(
                str(prev.get("id") or "").replace("_", " ")
            )
            if not ptoks:
                continue
            shared = len(all_toks & ptoks)
            if shared < 3:
                continue
            union = len(all_toks | ptoks)
            jaccard = shared / union if union else 0.0
            overlap = shared / min(len(all_toks), len(ptoks))
            if jaccard >= 0.42 or overlap >= 0.65:
                score = max(jaccard, overlap * 0.9)
                if score > best_score:
                    best_score = score
                    best_idx = i
        return best_idx

    raw_threads = deltas.get("consequence_threads")
    if isinstance(raw_threads, list) and raw_threads:
        merged_threads = normalize_consequence_threads(snap)
        by_id = {t["id"].lower(): i for i, t in enumerate(merged_threads)}
        by_sum = {t["summary"].lower(): i for i, t in enumerate(merged_threads)}
        for item in raw_threads:
            if isinstance(item, str) and item.strip():
                summary = _trim_word(item, 220)
                tid = _slugify_thread_id(summary)
                rec = {
                    "id": tid,
                    "summary": summary,
                    "scope": "local",
                    "location": str((snap.get("world_clock") or {}).get("location") or "").strip(),
                    "witnesses": [],
                    "status": "active",
                    "updated_day": eff_day,
                    "updated_phase": eff_phase or "",
                }
            elif isinstance(item, dict):
                summary = _trim_word(str(item.get("summary") or item.get("title") or ""), 220)
                if not summary:
                    continue
                tid = str(item.get("id") or _slugify_thread_id(summary)).strip()[:64]
                _SCOPE_RANK = {"local": 0, "faction": 1, "world": 2}
                scope = str(item.get("scope") or "local").strip().lower()
                if scope == "district":
                    scope = "faction"
                if scope not in _SCOPE_RANK:
                    scope = "local"
                status = str(item.get("status") or "active").strip().lower()
                if status not in ("active", "escalating", "resolved"):
                    status = "active"
                raw_wit = item.get("witnesses") or []
                witnesses = (
                    [str(w).strip()[:60] for w in raw_wit if str(w).strip()][:8] if isinstance(raw_wit, list) else []
                )
                raw_known = item.get("known_by") or []
                known_by = (
                    [str(w).strip()[:60] for w in raw_known if str(w).strip()][:12]
                    if isinstance(raw_known, list)
                    else []
                )
                visibility = str(item.get("visibility") or "").strip().lower()
                if visibility not in ("offscreen_cutaway", "on_scene", "public"):
                    visibility = ""
                existing_match = None
                _prev_idx = by_id.get(tid.lower())
                if _prev_idx is None and "audience" not in item:
                    _prev_idx = by_sum.get(summary.lower())
                    if _prev_idx is None:
                        _prev_idx = _find_similar_thread(merged_threads, summary, tid)
                    if _prev_idx is not None and "audience" in merged_threads[_prev_idx]:
                        _prev_idx = None
                if _prev_idx is not None:
                    existing_match = merged_threads[_prev_idx]
                    # Reuse the existing ID so evolving facts update in place
                    # instead of spawning duplicate pills on WorldHub.
                    tid = existing_match["id"]
                    # Keep thread scope monotonic so an LLM update never
                    # downgrades a faction/world thread back to local.
                    prev_scope = str(existing_match.get("scope") or "local").strip().lower()
                    if _SCOPE_RANK.get(prev_scope, 0) > _SCOPE_RANK.get(scope, 0):
                        scope = prev_scope
                    # Disclosure changes knowledge, not who saw the original event.
                    witnesses = list(existing_match.get("witnesses") or [])
                    # Merge epistemic known_by set without duplicates.
                    merged_kb: list[str] = []
                    seen_kb: set[str] = set()
                    for w in list(existing_match.get("known_by") or []) + known_by + witnesses:
                        wl = str(w).strip().lower()
                        if wl and wl not in seen_kb:
                            seen_kb.add(wl)
                            merged_kb.append(str(w).strip()[:60])
                    known_by = merged_kb[:12]
                    prev_vis = str(existing_match.get("visibility") or "").strip().lower()
                    if not visibility:
                        visibility = prev_vis
                    # Don't downgrade escalating back to active unless resolved.
                    if existing_match.get("status") == "escalating" and status == "active":
                        status = "escalating"
                elif not known_by and witnesses:
                    known_by = list(witnesses)
                rec = {
                    "id": tid,
                    "summary": summary,
                    "scope": scope,
                    "location": str(
                        item.get("location") or (snap.get("world_clock") or {}).get("location") or ""
                    ).strip()[:80],
                    "witnesses": witnesses,
                    **({"known_by": known_by} if known_by else {}),
                    **({"visibility": visibility} if visibility else {}),
                    "status": status,
                    "updated_day": item.get("updated_day") if isinstance(item.get("updated_day"), int) else eff_day,
                    "updated_phase": str(item.get("updated_phase") or eff_phase or "").strip()[:40],
                    **_extract_deadline_fields(item, existing=existing_match),
                    **_evidence_fields(item, existing_match),
                }
            else:
                continue
            idx = by_id.get(rec["id"].lower())
            if idx is None and "audience" not in rec:
                idx = by_sum.get(rec["summary"].lower())
                if idx is None:
                    idx = _find_similar_thread(merged_threads, rec["summary"], rec["id"])
                if idx is not None and "audience" in merged_threads[idx]:
                    idx = None
            if idx is not None:
                old_sum = merged_threads[idx].get("summary", "").lower()
                if old_sum in by_sum and by_sum[old_sum] == idx:
                    del by_sum[old_sum]
                merged_threads[idx] = rec
                by_id[rec["id"].lower()] = idx
                by_sum[rec["summary"].lower()] = idx
            else:
                by_id[rec["id"].lower()] = len(merged_threads)
                by_sum[rec["summary"].lower()] = len(merged_threads)
                merged_threads.append(rec)
        snap["consequence_threads"] = merged_threads[-20:]

    # 6. scene_extras — Tier 0 ephemeral scene passersby / one-off extras
    raw_extras = deltas.get("scene_extras")
    if isinstance(raw_extras, list) and raw_extras:
        merged_extras = normalize_scene_extras(snap)
        by_name = {e["name"].lower(): i for i, e in enumerate(merged_extras)}
        for item in raw_extras:
            if isinstance(item, str) and item.strip():
                nm = item.strip()[:60]
                rec = {"name": nm, "role": "Passerby", "vibe": ""}
            elif isinstance(item, dict):
                nm = str(item.get("name") or "").strip()[:60]
                if not nm:
                    continue
                if item.get("departed") or item.get("exited"):
                    if nm.lower() in by_name:
                        merged_extras[by_name[nm.lower()]] = None
                    continue
                rec = {
                    "name": nm,
                    "role": str(item.get("role") or "Extra").strip()[:80],
                    "vibe": str(item.get("vibe") or item.get("impression") or "").strip()[:120],
                }
            else:
                continue
            if nm.lower() in by_name and merged_extras[by_name[nm.lower()]] is not None:
                merged_extras[by_name[nm.lower()]] = rec
            else:
                by_name[nm.lower()] = len(merged_extras)
                merged_extras.append(rec)
        snap["scene_extras"] = [e for e in merged_extras if e is not None][-10:]

    # 7. lens_state — per-world Simulation Lens state (dating_affinity, ttrpg_mechanics, interface_sandbox)
    raw_lens = deltas.get("lens_state")
    if isinstance(raw_lens, dict) and raw_lens:
        cur_lens = copy.deepcopy(snap.get("lens_state")) if isinstance(snap.get("lens_state"), dict) else {}
        for lens_key in ("dating_affinity", "ttrpg_mechanics", "interface_sandbox"):
            val = raw_lens.get(lens_key)
            if isinstance(val, dict) and val:
                existing_sub = dict(cur_lens.get(lens_key) or {}) if isinstance(cur_lens.get(lens_key), dict) else {}
                existing_sub.update(val)
                cur_lens[lens_key] = existing_sub
        snap["lens_state"] = cur_lens

    # 8. factions — structured faction standing (-100..100) and heat/suspicion (0..100)
    raw_factions = deltas.get("factions")
    if isinstance(raw_factions, list) and raw_factions:
        merged_factions = normalize_factions(snap)
        by_fname = {f["name"].lower(): i for i, f in enumerate(merged_factions)}
        for item in raw_factions:
            if not isinstance(item, dict):
                continue
            nm = str(item.get("name") or "").strip()[:80]
            if not nm:
                continue
            idx = by_fname.get(nm.lower())
            cur = (
                dict(merged_factions[idx])
                if idx is not None
                else {"name": nm, "standing": 0, "heat": 0, "status": "neutral", "note": ""}
            )
            if isinstance(item.get("standing_delta"), (int, float)):
                cur["standing"] = max(-100, min(100, int(cur["standing"]) + int(item["standing_delta"])))
            elif isinstance(item.get("standing"), (int, float)):
                cur["standing"] = max(-100, min(100, int(item["standing"])))
            if isinstance(item.get("heat_delta"), (int, float)):
                cur["heat"] = max(0, min(100, int(cur["heat"]) + int(item["heat_delta"])))
            elif isinstance(item.get("heat"), (int, float)):
                cur["heat"] = max(0, min(100, int(item["heat"])))
            if item.get("status"):
                cur["status"] = str(item["status"]).strip()[:40]
            else:
                h, s_val = cur["heat"], cur["standing"]
                cur["status"] = (
                    "hunted"
                    if h >= 70
                    else "watched"
                    if h >= 35
                    else "allied"
                    if s_val >= 50
                    else "trusted"
                    if s_val >= 20
                    else "hostile"
                    if s_val <= -40
                    else "wary"
                    if s_val <= -15
                    else "neutral"
                )
            if item.get("note"):
                cur["note"] = _trim_word(str(item["note"]), 160)
            if idx is not None:
                merged_factions[idx] = cur
            else:
                by_fname[nm.lower()] = len(merged_factions)
                merged_factions.append(cur)
        snap["factions"] = merged_factions[-16:]

    return snap


def _trim_word(text: str, limit: int = 220) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-—.")
    return f"{cut}…" if cut else cleaned[:limit]


def thread_deadline_status(
    thread: dict[str, Any],
    *,
    current_day: int,
    current_tick: int,
    ticks_per_day: int = 1440,
) -> dict[str, Any] | None:
    """Compute remaining minutes / overdue state for a consequence thread deadline."""
    due_day = thread.get("due_day")
    due_tick = thread.get("due_tick")
    if not isinstance(due_day, int) or isinstance(due_day, bool):
        return None
    eff_due_tick = due_tick if isinstance(due_tick, int) and not isinstance(due_tick, bool) else 0
    tpd = max(1, int(ticks_per_day or 1440))
    now_abs = int(current_day) * tpd + int(current_tick)
    due_abs = int(due_day) * tpd + int(eff_due_tick)
    delta = due_abs - now_abs
    return {
        "due_day": due_day,
        "due_tick": eff_due_tick,
        "remaining_minutes": delta,
        "overdue": delta <= 0,
    }


def _extract_deadline_fields(item: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    dd = item.get("due_day")
    dt = item.get("due_tick")
    dl = item.get("deadline_label")
    if isinstance(dd, int) and not isinstance(dd, bool):
        out["due_day"] = dd
    elif existing and isinstance(existing.get("due_day"), int):
        out["due_day"] = existing["due_day"]
    if isinstance(dt, int) and not isinstance(dt, bool):
        out["due_tick"] = max(0, dt)
    elif existing and isinstance(existing.get("due_tick"), int):
        out["due_tick"] = existing["due_tick"]
    if isinstance(dl, str) and dl.strip():
        out["deadline_label"] = dl.strip()[:80]
    elif existing and isinstance(existing.get("deadline_label"), str) and existing["deadline_label"].strip():
        out["deadline_label"] = existing["deadline_label"].strip()[:80]
    return out


def _slugify_thread_id(text: str) -> str:
    import re

    slug = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return slug[:48] or "thread"


def _evidence_fields(item: dict, existing: dict | None = None) -> dict:
    out = {}
    for source in (existing or {}, item):
        if "audience" in source and "audience" not in out:
            raw = source.get("audience")
            out["audience"] = (
                list(
                    dict.fromkeys(
                        k
                        for k in raw
                        if isinstance(k, str) and (k in ("public", "persona") or k.startswith("character:"))
                    )
                )
                if isinstance(raw, list)
                else []
            )
        for key in ("cause_event_id", "location_id"):
            if isinstance(source.get(key), str) and source[key]:
                out.setdefault(key, source[key])
    return out


def normalize_consequence_threads(state_snapshot: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Return normalized active/escalating/resolved consequence threads from a snapshot."""
    if not isinstance(state_snapshot, dict):
        return []
    raw = state_snapshot.get("consequence_threads")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        summary = _trim_word(str(item.get("summary") or ""), 220)
        if not summary:
            continue
        tid = str(item.get("id") or _slugify_thread_id(summary)).strip()[:64]
        if tid.lower() in seen:
            continue
        seen.add(tid.lower())
        scope = str(item.get("scope") or "local").strip().lower()
        if scope == "district":
            scope = "faction"
        if scope not in ("local", "faction", "world"):
            scope = "local"
        status = str(item.get("status") or "active").strip().lower()
        if status not in ("active", "escalating", "resolved"):
            status = "active"
        raw_wit = item.get("witnesses") or []
        witnesses = [str(w).strip()[:60] for w in raw_wit if str(w).strip()][:8] if isinstance(raw_wit, list) else []
        raw_kb = item.get("known_by") or []
        known_by = (
            [str(w).strip()[:60] for w in raw_kb if str(w).strip()][:12]
            if isinstance(raw_kb, list)
            else list(witnesses)
        )
        visibility = str(item.get("visibility") or "").strip().lower()
        entry = {
            "id": tid,
            "summary": summary,
            "scope": scope,
            "location": str(item.get("location") or "").strip()[:80],
            "witnesses": witnesses,
            **({"known_by": known_by} if known_by else {}),
            **({"visibility": visibility} if visibility in ("offscreen_cutaway", "on_scene", "public") else {}),
            "status": status,
            "updated_day": item.get("updated_day") if isinstance(item.get("updated_day"), int) else 1,
            "updated_phase": str(item.get("updated_phase") or "").strip()[:40],
            **_extract_deadline_fields(item),
            **_evidence_fields(item),
        }
        out.append(entry)
    return out


def normalize_scene_extras(state_snapshot: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Return normalized Tier 0 ephemeral scene extras from a snapshot."""
    if not isinstance(state_snapshot, dict):
        return []
    raw = state_snapshot.get("scene_extras")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        nm = str(item.get("name") or "").strip()[:60]
        if not nm or nm.lower() in seen:
            continue
        seen.add(nm.lower())
        out.append(
            {
                "name": nm,
                "role": str(item.get("role") or "Extra").strip()[:80],
                "vibe": str(item.get("vibe") or "").strip()[:120],
            }
        )
    return out


# ── World Hub Active Timeline Overlay ───────────────────────────────────────


def resolve_world_overlay(
    session: Session,
    world_id: str,
    state_snapshot: dict[str, Any] | None,
    *,
    characters: list | None = None,
    locations: list | None = None,
) -> dict[str, Any]:
    """Compute live overlaid presence, routines, location states, and consequences for World Hub."""
    from services.living_world_service import resolve_world_presence

    world = session.get(World, world_id)
    if not world:
        return {}

    if state_snapshot is not None and (characters is None or locations is None):
        from services.world_architect.additions import catalog_at, revision_of

        catalog = catalog_at(session, world_id, revision_of(state_snapshot), kinds=("character", "location"))
        characters = list(catalog["characters"].values())
        locations = list(catalog["locations"].values())
    snap = normalize_timeline_state(state_snapshot)
    wc = snap.get("world_clock") if isinstance(snap.get("world_clock"), dict) else {}
    tick = wc.get("tick") if isinstance(wc.get("tick"), int) else None
    phase = wc.get("time_of_day") if isinstance(wc.get("time_of_day"), str) else None

    presence = resolve_world_presence(
        session,
        world_id,
        tick=tick,
        phase=phase,
        state_snapshot=snap if snap else None,
        characters=characters,
        locations=locations,
    )

    loc_states = normalize_location_states(snap)
    world_flags = normalize_world_flags(snap)
    chronology = wc.get("chronology_log") if isinstance(wc.get("chronology_log"), list) else []

    # Map relationships by lowercased target name
    rel_map: dict[str, dict[str, Any]] = {}
    if isinstance(snap.get("relationships"), list):
        for r in snap["relationships"]:
            if isinstance(r, dict) and r.get("target_name"):
                rel_map[str(r["target_name"]).strip().lower()] = r

    # Index presence card by character_id
    presence_by_char: dict[str, dict[str, Any]] = {}
    for cards in (presence.get("by_location") or {}).values():
        for card in cards:
            presence_by_char[card["character_id"]] = card
    for card in presence.get("roaming") or []:
        presence_by_char[card["character_id"]] = card

    # Materialise preloads defensively: presence consumes its copies first,
    # so a one-shot iterable here would silently exhaust (reviewer nit).
    characters = (
        list(characters)
        if characters is not None
        else list(session.exec(select(Character).where(Character.world_id == world_id)).all())
    )
    locations = (
        list(locations)
        if locations is not None
        else list(session.exec(select(Location).where(Location.world_id == world_id)).all())
    )

    char_overlays: dict[str, dict[str, Any]] = {}
    for ch in characters:
        eff_sched, has_override = effective_character_schedule(ch.name, getattr(ch, "schedule", None), snap)
        pcard = presence_by_char.get(ch.id) or {}
        rel = rel_map.get((ch.name or "").strip().lower())
        char_overlays[ch.id] = {
            "current_location_id": pcard.get("location_id"),
            "current_location_name": pcard.get("location_name"),
            "current_activity": pcard.get("activity"),
            "presence_source": pcard.get("source"),
            "effective_schedule": eff_sched,
            "routine_modified": has_override,
            "relationship_live": rel,
        }

    loc_overlays: dict[str, dict[str, Any]] = {}
    for loc in locations:
        st = loc_states.get((loc.name or "").strip().lower())
        loc_overlays[loc.id] = {
            "present_characters": (presence.get("by_location") or {}).get(loc.id, []),
            "live_status": st["status"] if st else None,
            "live_summary": st["summary"] if st else None,
            "updated_day": st["updated_day"] if st else None,
        }

    return {
        "world_clock": {
            "day": wc.get("day", 1) if isinstance(wc.get("day"), int) else 1,
            "tick": presence.get("tick"),
            "phase": presence.get("phase"),
            "location": wc.get("location"),
            "time_of_day": presence.get("phase"),
            "location_id": wc.get("location_id"),
            "sub_location": wc.get("sub_location"),
        },
        "characters": char_overlays,
        "locations": loc_overlays,
        "world_flags": world_flags,
        "consequence_threads": normalize_consequence_threads(snap),
        "scene_extras": normalize_scene_extras(snap),
        "lens_state": snap.get("lens_state") if isinstance(snap.get("lens_state"), dict) else {},
        "user_bound_interfaces": presence.get("user_bound_interfaces") or [],
        "chronology_log": chronology[-15:],
    }
