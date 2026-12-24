"""Evidence-based projections. A character sees what it witnessed, never the author's transcript."""

from __future__ import annotations

from copy import deepcopy

from services.timeline_state import (
    normalize_consequence_threads,
    normalize_location_states,
    normalize_relationship_arcs,
)


def scene_audience(snapshot: dict) -> list[str]:
    return ["persona", *(f"character:{cid}" for cid in dict.fromkeys(snapshot.get("scene_character_ids") or []) if cid)]


def allows(audience, viewer: str) -> bool:
    return (
        viewer == "director"
        or isinstance(audience, (list, set, tuple))
        and ("public" in audience or viewer in audience)
    )


def _keys(value) -> list[str]:
    return (
        [
            key
            for key in value
            if isinstance(key, str) and (key in ("persona", "public") or key.startswith("character:"))
        ]
        if isinstance(value, list)
        else []
    )


def message_audience(message) -> list[str]:
    meta = message.message_metadata or {}
    if (
        meta.get("book_only")
        or meta.get("skip_state_update")
        or meta.get("needs_review")
        or meta.get("rejected")
        or meta.get("world_disposition") in ("superseded", "needs_review")
    ):
        return []
    if meta.get("is_cutaway") or meta.get("visibility") == "offscreen_cutaway":
        return [v for v in _keys(meta.get("audience")) if v.startswith("character:")]
    if "audience" in meta:
        return _keys(meta["audience"])
    # Legacy rows predate audience tracking: everyone in the chat saw them, so
    # they stay visible to every viewer (a character viewer would otherwise
    # lose every pre-upgrade user turn).
    who = getattr(message, "character_id", None)
    return ["public", *([f"character:{who}"] if who else [])]


def visible_messages(messages: list, *, viewer: str) -> list:
    if viewer == "director":
        return list(messages)
    return [m for m in messages if allows(message_audience(m), viewer)]


def viewer_key(name, catalog: dict) -> str | None:
    if not isinstance(name, str):
        return None
    key = name.strip()
    if key == "persona":
        return key
    actors = catalog.get("characters") or {}
    actor_id = key.removeprefix("character:")
    if actor_id in actors:
        return f"character:{actor_id}"
    if key.startswith("character:"):
        return None
    matches = [a.id for a in actors.values() if a.name.strip().casefold() == key.casefold()]
    return f"character:{matches[0]}" if len(matches) == 1 else None


def thread_audience(thread: dict, catalog: dict) -> list[str]:
    if "audience" in thread:
        # Occurrence audience is immutable. A later disclosure only grants the disclosed fact.
        audience = _keys(thread["audience"])
    elif thread.get("visibility") == "public":
        return ["public"]
    elif thread.get("visibility") == "offscreen_cutaway":
        audience = []
    elif thread.get("visibility") == "on_scene":
        audience = ["persona"]
    elif not thread.get("known_by") and not thread.get("witnesses") and not thread.get("visibility"):
        return ["public"]  # ordinary unscoped legacy setting fact
    else:
        audience = []
    grants = list(thread.get("known_by") or [])
    if "audience" not in thread:
        grants.extend(thread.get("witnesses") or [])
    for recipient in grants:
        key = viewer_key(recipient, catalog)
        if key and key not in audience:
            audience.append(key)
    return audience


def visible_events(events: list, *, viewer: str, visible_ids=()) -> list:
    if viewer == "director":
        return list(events)
    seen = set(visible_ids)
    result = []
    for event in events:
        if not allows(event.get("audience"), viewer):
            continue
        # Never expose a raw diff (it can include a full private plan or an undisclosed cause).
        item = {key: event.get(key) for key in ("id", "kind", "day", "tick", "location_id", "actor_id", "summary")}
        cause = event.get("cause_event_id")
        item["cause_event_id"] = cause if cause in seen else None
        seen.add(item["id"])
        result.append(item)
    return result


_COMMON = ("world_revision", "weather", "scene_character_ids", "scene_extras", "simulation_lenses")
_PERSONA = (
    "user_skills",
    "time_loop",
    "fate_check_enabled",
    "fate_difficulty",
    "fate_outcome_override",
    "persona_role",
)
_SCENE = (
    "current_activity",
    "character_expression",
    "character_outfit",
    "physical_condition",
    "emotional_tone",
    "relationship_status",
    "character_mood",
    "opening_context",
)


def visible_snapshot(snapshot: dict, *, viewer: str, catalog: dict) -> dict:
    """Return detached, prompt-safe data. No private lists, global chronology or raw scene summaries."""
    if viewer == "director":
        return deepcopy(snapshot)
    snap = snapshot or {}
    persona = viewer == "persona"
    actor_id = viewer.removeprefix("character:") if viewer.startswith("character:") else None
    keys = _COMMON + (_PERSONA if persona else ())
    if persona or actor_id in (snap.get("scene_character_ids") or []):
        keys += _SCENE
    out = {k: deepcopy(snap[k]) for k in keys if k in snap}
    wc = snap.get("world_clock") or {}
    out["world_clock"] = {
        k: wc[k] for k in ("day", "tick", "time_of_day", "location_id", "location", "sub_location") if k in wc
    }
    loc_id = wc.get("location_id")
    loc = catalog.get("locations", {}).get(loc_id)
    if loc and (condition := normalize_location_states(snap).get(loc.name.strip().lower())):
        out["location_states"] = {loc.name: {k: condition[k] for k in ("status", "summary", "updated_day")}}
    out["objects"] = [
        deepcopy(o)
        for o in snap.get("objects") or []
        if isinstance(o, dict) and (o.get("holder") == viewer or loc_id and o.get("holder") == f"location:{loc_id}")
    ]
    out["inventory"] = [o["name"] for o in out["objects"] if o.get("holder") == viewer and o.get("name")]
    if persona and not snap.get("objects"):
        out["inventory"] = [i for i in snap.get("inventory") or [] if isinstance(i, str)]
    out["relationships"] = []
    for arc in normalize_relationship_arcs(snap):
        if "audience" in arc:
            if not allows(arc["audience"], viewer):
                continue
        elif not persona and viewer_key(arc.get("target_id") or arc["name"], catalog) != viewer:
            continue
        out["relationships"].append({k: v for k, v in arc.items() if k not in ("audience", "cause_event_id")})
    out["consequence_threads"] = []
    for thread in normalize_consequence_threads(snap):
        if allows(thread_audience(thread, catalog), viewer):
            out["consequence_threads"].append(
                {
                    k: v
                    for k, v in thread.items()
                    if k
                    not in (
                        "audience",
                        "cause_event_id",
                        "known_by",
                        "witnesses",
                        "visibility",
                    )
                }
            )
    summary = snap.get("scene_summary")
    if summary and allows(snap.get("scene_summary_audience"), viewer):
        out["scene_summary"] = summary
    return out
