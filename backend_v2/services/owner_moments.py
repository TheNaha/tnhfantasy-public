"""Timeline operations shared by the Chat/Story editors and cross-kind exports."""

from __future__ import annotations

import re

from sqlmodel import Session

from core.entities import Chat, Story, World
from core.exceptions import NotFoundError, ValidationError, WorldConflict
from services import timeline_service as ts
from services.updater_service import snapshot_copy


def _instant(world, label):
    cal = ts.resolve_calendar(world)
    hhmm = re.search(r"\b(\d{1,2}):(\d{2,3})\b", label)
    if hhmm:
        hour, minute = map(int, hhmm.groups())
        if hour >= cal["hours_per_day"] or minute >= cal["minutes_per_hour"]:
            raise ValidationError("Time outside the calendar day", field="story_time")
        return hour * cal["minutes_per_hour"] + minute
    return ts.tick_of_phase(cal, ts.validate_phase(world, label))


def resolved_owner(session: Session, owner: Chat | Story):
    """Detached read projection: no dirty ORM state from a prompt, preview or illustration."""
    if session is None or not getattr(owner, "timeline_id", None) or not isinstance(owner, (Chat, Story)):
        return owner
    timeline = (
        ts.timeline_for_chat(session, owner) if isinstance(owner, Chat) else ts.timeline_for_story(session, owner)
    )
    if timeline is None:
        return owner
    snap = ts.resolve_moment(session, timeline)["snapshot"]
    wc = snap["world_clock"]
    # These belong to the owner, not to history. They must survive a rewind.
    for key in ("director_mode", "last_director_decision", "statekeeper_updated_at"):
        if key in (owner.state_snapshot or {}):
            snap[key] = owner.state_snapshot[key]
    updates = {"state_snapshot": snap}
    if isinstance(owner, Chat):
        updates.update(
            location_id=wc.get("location_id"),
            story_location=wc.get("location"),
            story_time=ts.format_clock_tick(session.get(World, timeline.world_id), wc["day"], wc["tick"]),
        )
    else:
        updates["location_ids"] = list(
            dict.fromkeys(lid for lid in [wc.get("location_id"), *(owner.location_ids or [])] if lid)
        )
    return owner.model_copy(update=updates)


def _edit_inventory(session, world, snap, requested):
    """The legacy panel edits names, not object IDs. Never take an ambiguous item."""
    from collections import Counter

    from services.scene_rules import activate_scene, apply_operation
    from services.world_architect.additions import scene_catalog

    if not isinstance(requested, list) or any(not isinstance(name, str) or not name.strip() for name in requested):
        raise ValidationError("Provide an inventory of named items.", field="inventory")
    catalog = scene_catalog(session, world.id, snap)
    scene = activate_scene(snap, catalog)
    desired = Counter(name.strip().casefold() for name in requested)
    held = Counter(name.strip().casefold() for name in scene["inventory"])
    for name in desired.keys() | held.keys():
        if desired[name] == held[name]:
            continue
        matches = [o for o in scene["objects"] if o["name"].strip().casefold() == name]
        if len(matches) > 1 or desired[name] > 1:
            raise WorldConflict("Choose a specific item in Director.", field="action")
        if not matches:
            continue  # A new, explicitly authored inventory item.
        op = {"action": "take" if desired[name] else "drop", "actor_id": "persona", "object_id": matches[0]["id"]}
        apply_operation(scene, op, catalog, ts.resolve_calendar(world), [])
    scene["inventory"] = requested
    result = activate_scene(scene, catalog)
    snap.update(objects=result["objects"], inventory=result["inventory"])


def stage_editor_change(session: Session, owner: Chat | Story, updates: dict) -> None:
    """Stage a correction in the caller's transaction. Settings alone are not play."""
    if not updates.keys() & {"story_time", "story_location", "location_id", "state_snapshot", "location_ids"}:
        return
    timeline = (
        ts.timeline_for_chat(session, owner) if isinstance(owner, Chat) else ts.timeline_for_story(session, owner)
    )
    if not timeline:
        return
    moment = ts.resolve_moment(session, timeline)
    original = moment["snapshot"]
    snap = snapshot_copy(original)
    fields = updates.get("state_snapshot") or {}
    system_fields = {
        "world_revision",
        "time_loop",
        "provisioned",
        "statekeeper_updated_at",
        "director_mode",
        "last_director_decision",
        "world_clock",
        "opening_context",
    }
    locked = original.get("locked_fields") or []
    for key, val in fields.items():
        if key in system_fields or key in locked or key == "inventory":
            continue
        if key in ("objects", "scene_character_ids", "npc_plans") and val != original.get(key):
            raise WorldConflict("Use Director to correct this scene.", field="action")
        snap[key] = val
    wc = snap["world_clock"]
    raw = fields.get("world_clock") or {}
    if not isinstance(raw, dict):
        raise ValidationError("Expected a world clock", field="world_clock")
    world = session.get(World, timeline.world_id)
    cal = ts.resolve_calendar(world)
    day, tick = raw.get("day", wc["day"]), raw.get("tick", wc["tick"])
    if updates.get("story_time"):
        tick = _instant(world, updates["story_time"])
    elif raw.get("time_of_day") and "tick" not in raw:
        tick = _instant(world, raw["time_of_day"])
    if (
        type(day) is not int
        or not 1 <= day <= 2_147_483_647
        or type(tick) is not int
        or not 0 <= tick < cal["ticks_per_day"]
    ):
        raise ValidationError("Choose a valid day and tick", field="world_clock")
    wc.update(day=day, tick=tick, time_of_day=ts.phase_at_tick(cal, tick))
    if "location_ids" in updates:
        raw = {**raw, "location_id": next(iter(updates["location_ids"] or []), None)}
    if "location_id" in updates or "location_id" in raw:
        lid = updates.get("location_id", raw.get("location_id"))
        if lid:
            from services.world_architect.additions import catalog_at, revision_of

            loc = catalog_at(session, timeline.world_id, revision_of(snap), kinds=("location",))["locations"].get(lid)
            if loc is None:
                raise NotFoundError("Location", lid)
            wc.update(location_id=loc.id, location=loc.name)
        else:
            wc.update(location_id=None, location=None)
        wc.pop("sub_location", None)
    if "story_location" in updates or ("location" in raw and "location_id" not in raw):
        label = updates.get("story_location", raw.get("location"))
        if wc.get("location") != label:
            wc.update(location_id=None, location=label)
            wc.pop("sub_location", None)
    if "sub_location" in raw:
        wc["sub_location"] = raw["sub_location"]
    if "inventory" in fields and "inventory" not in locked and fields["inventory"] != original.get("inventory"):
        _edit_inventory(session, world, snap, fields["inventory"])
    changes = [
        {"field": key, "entity_id": owner.id, "before": original.get(key), "after": value}
        for key, value in snap.items()
        if value != original.get(key)
    ]
    if not changes:
        # A no-op correction must not smuggle editor-only input into a future
        # catalog pin or replace otherwise authoritative nested state.
        if "state_snapshot" in updates:
            owner.state_snapshot = {
                **original,
                **{k: fields[k] for k in ("director_mode", "statekeeper_updated_at") if k in fields},
            }
        return
    if moment["rewound"]:
        raise WorldConflict("Continue on a new path before changing this scene.", field="play_version")
    ts.claim_moment(session, timeline, play_version=moment["play_version"], head_commit_id=moment["head_commit_id"])
    wrapped = {"memory": owner.memory, "state_snapshot": snap} if isinstance(owner, Story) else snap
    commit = ts.append_commit(
        session,
        timeline,
        kind="director_correction",
        sealed=True,
        snapshot_after=wrapped,
        clock_day=day,
        clock_tick=tick,
        clock_phase=wc["time_of_day"],
        clock_location_id=wc.get("location_id"),
        clock_location_label=wc.get("location"),
        summary="Edited scene",
    )
    commit.world_events = [
        {
            "id": f"{commit.id}:0",
            "kind": "correction",
            "day": day,
            "tick": tick,
            "location_id": wc.get("location_id"),
            "actor_id": None,
            "summary": "Edited scene",
            "cause_event_id": None,
            "changes": changes,
            "audience": [],
        }
    ]
    session.add(commit)


def stage_conversion(session: Session, source: Chat | Story, destination: Chat | Story, *, chapter_id=None):
    """Exports fork the authoritative moment, never the text or stale owner caches."""
    target_chat = isinstance(destination, Chat)
    timeline = ts.timeline_for_story(session, source) if target_chat else ts.timeline_for_chat(session, source)
    head = ts.head_commit(session, timeline) if timeline else None
    snap = ts.resolve_moment(session, timeline)["snapshot"] if head else snapshot_copy(source.state_snapshot)
    wc = snap.get("world_clock") or {}
    if not head and not (wc.get("location_id") or wc.get("location")):
        legacy_chat = destination if target_chat else source
        wc = {**wc, "location_id": legacy_chat.location_id, "location": legacy_chat.story_location}
        snap["world_clock"] = wc
    destination.state_snapshot = snapshot_copy(snap)
    session.add(destination)
    args = {
        "chat_id": destination.id if target_chat else None,
        "story_id": None if target_chat else destination.id,
        "initial_snapshot": snap
        if target_chat
        else {"memory": destination.memory, "chapter_id": chapter_id, "beat_id": None, "state_snapshot": snap},
        "start_location_id": wc.get("location_id"),
        "start_location_label": wc.get("location"),
        "start_day": wc.get("day"),
        "start_tick": wc.get("tick"),
        "start_phase": wc.get("time_of_day"),
    }
    title = destination.name if target_chat else destination.title
    if head:
        return ts.fork_timeline(session, timeline, at_commit=head, new_name=title, **args)
    return ts.create_timeline(
        session, world_id=source.world_id, name=title, kind="chat" if target_chat else "story", **args
    )
