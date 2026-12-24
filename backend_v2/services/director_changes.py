"""A deliberate Director correction changes only explicitly reviewed fields on the active path."""

from __future__ import annotations

from core.exceptions import ValidationError
from services.scene_rules import _fixture, diff, emit, place_actor, update_inventory
from services.world_knowledge import allows, scene_audience, thread_audience


def _require(ok, field):
    if not ok:
        raise ValidationError("Choose an available record and a valid replacement.", field=field)


def correct_scene(snap, catalog, cal, request, events):
    from services.world_simulation import _cutaway

    wc = snap["world_clock"]
    actors, locations = catalog["characters"], catalog["locations"]
    items = {o["id"]: o for o in snap["objects"]}
    threads = {t["id"]: t for t in snap["consequence_threads"]}
    for index, change in enumerate(request["changes"]):
        kind, key, value = change["kind"], change["id"], change["value"]
        field = f"changes.{index}"
        changes, cause, audience = [], None, []
        if kind == "link_place":
            _require(isinstance(value, str) and value in locations, field)
            place = locations[value]
            changes = [
                diff("location_id", "persona", wc.get("location_id"), value),
                diff("location", "persona", wc.get("location"), place.name),
            ]
            if wc.get("location_id") != value:
                wc.pop("sub_location", None)
            wc.update(location_id=value, location=place.name)
            for cid in snap["scene_character_ids"]:
                place_actor(snap, catalog, cid, value, present=True)
        elif kind == "presence":
            actor = actors.get(key)
            _require(actor and actor.presence_kind in (None, "person", "entity") and type(value) is bool, field)
            before = key in snap["scene_character_ids"]
            if value == before:
                continue
            if value:
                _require(wc.get("location_id") in locations, field)
                for plan in snap["npc_plans"]:
                    if plan["actor_id"] == key and plan.pop("in_transit", None):
                        changes.append(diff("status", plan["id"], plan["status"], "blocked"))
                        plan["status"] = "blocked"
            place_actor(snap, catalog, key, wc.get("location_id") if value else None, present=value)
            changes.append(diff("presence", key, before, value))
        elif kind == "disclose":
            _require(
                key in threads
                and isinstance(value, str)
                and (value == "persona" or value.startswith("character:") and value[10:] in actors),
                field,
            )
            thread = threads[key]
            if allows(thread_audience(thread, catalog), value):
                continue
            before = thread.get("known_by") or []
            thread["known_by"] = [*before, value]
            cause, audience = thread.get("cause_event_id"), [value]
            changes.append(diff("known_by", key, before, thread["known_by"]))
        else:
            _require(key in items and isinstance(value, str), field)
            item = items[key]
            if kind == "custody":
                kind = "holder"
                holder, _, subject = value.partition(":")
                _require(
                    item["portable"]
                    and (
                        value == "persona"
                        or holder == "character"
                        and subject in actors
                        or holder == "location"
                        and subject in locations
                    ),
                    field,
                )
            else:
                _require(kind == "condition" and value in ("intact", "damaged", "broken"), field)
            if item[kind] == value:
                continue
            changes.append(diff(kind, key, item[kind], value))
            item[kind] = value
            if not item["portable"] and item["holder"].startswith("location:"):
                if place := _fixture(snap, catalog, item["holder"][9:], item):
                    changes.append(place)
            update_inventory(snap)
        if any(c["before"] != c["after"] for c in changes):
            emit(
                events,
                snap,
                "knowledge" if audience else "correction",
                threads[key]["summary"] if audience else request["reason"],
                location=wc.get("location_id"),
                changes=changes,
                cause=cause,
                audience=audience,
            )
    passage = request.get("passage")
    if not passage:
        return "", {}
    audience = _cutaway(passage, snap, catalog, cal) if passage.get("is_cutaway") else scene_audience(snap)
    emit(events, snap, "correction", request["reason"], location=wc.get("location_id"))
    meta = {
        "entry_mode": "prose",
        "authored_by": "director",
        "elapsed_ticks": 0,
        "audience": audience,
        "is_cutaway": bool(passage.get("is_cutaway")),
        "cutaway_character_ids": passage.get("cutaway_character_ids"),
        "cutaway_location_id": passage.get("cutaway_location_id"),
        "visibility": "offscreen_cutaway" if passage.get("is_cutaway") else "on_scene",
    }
    return passage["content"], meta
