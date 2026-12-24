"""Append-only canon revisions, projected at the revision an individual life has adopted."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from pydantic import ValidationError as InvalidRecord
from sqlalchemy import func
from sqlmodel import Session, select

from core.entities import (
    Character,
    Chat,
    Location,
    Lorebook,
    LorebookEntry,
    Persona,
    Scenario,
    Timeline,
    World,
    WorldEdge,
    WorldEnrichment,
)
from core.exceptions import WorldConflict
from services import timeline_service as ts
from services.timeline_state import NpcPlan, SceneObject
from services.world_architect.playable import anchor_plans
from services.world_ownership import members_of

_MEMBERS = {
    "character": Character,
    "location": Location,
    "lorebook": Lorebook,
    "persona": Persona,
    "scenario": Scenario,
}
SCENE_MEMBERS = ("character", "location", "edge")


def revision_of(snapshot: dict | None) -> int:
    version = (snapshot or {}).get("world_revision")
    return version if type(version) is int and version > 0 else 0


def latest_revision(session: Session, world_id: str) -> int:
    return (
        session.exec(select(func.max(WorldEnrichment.version)).where(WorldEnrichment.world_id == world_id)).one() or 0
    )


def outstanding(session: Session, world_id: str, revision: int) -> list[WorldEnrichment]:
    return list(
        session.exec(
            select(WorldEnrichment)
            .where(
                WorldEnrichment.world_id == world_id,
                WorldEnrichment.version > revision,
            )
            .order_by(WorldEnrichment.version)
        )
    )


def pending_summary(revisions: list[WorldEnrichment]) -> dict:
    counts = Counter()
    fills = 0
    for change in revisions:
        changes = change.changes if isinstance(change.changes, dict) else {}
        for kind, ids in (changes.get("created") or {}).items():
            counts[kind] += len(ids)
        fills += len(changes.get("filled") or [])
    return {"created": dict(counts), "filled": fills, "versions": len(revisions)}


def catalog_at(session: Session, world_id: str, revision: int | None, *, kinds=None) -> dict:
    """ID maps of local rows. None is today's canon; zero is the pre-enrichment catalog.

    Read-only consumers can narrow the set of kinds. Project previous values on detached
    copies only; changing even one instrumented ORM field would leak into a later flush.
    """
    kinds = kinds if kinds is not None else (*_MEMBERS, "edge", "lorebook_entry")
    later = outstanding(session, world_id, revision) if revision is not None else ()
    hidden: dict[str, set] = {}
    restore: dict[tuple[str, str], dict] = {}
    for change in reversed(later):
        for kind, ids in change.changes["created"].items():
            hidden.setdefault(kind, set()).update(ids)
        for fill in change.changes["filled"]:
            restore.setdefault((fill["kind"], fill["id"]), {})[fill["field"]] = fill["before"]

    def project(kind, rows):
        out = {}
        omitted = hidden.get(kind, ())
        for row in rows:
            if row.id not in omitted:
                before = restore.get((kind, row.id))
                out[row.id] = row.model_copy(update=deepcopy(before)) if before else row
        return out

    result = {"world_id": world_id, "revision": revision}
    for kind, model in _MEMBERS.items():
        if kind in kinds or (kind == "lorebook" and "lorebook_entry" in kinds):
            result[kind + "s"] = project(kind, members_of(session, world_id, model))
    if "edge" in kinds:
        ids = [key for k in _MEMBERS for key in result.get(k + "s", ())]
        edges = session.exec(select(WorldEdge).where(WorldEdge.source_entity_id.in_(ids))) if ids else ()
        result["edges"] = project(
            "edge",
            (
                e
                for e in edges
                if e.source_entity_id in result.get(e.source_entity_type + "s", ())
                and e.target_entity_id in result.get(e.target_entity_type + "s", ())
            ),
        )
    if "lorebook_entry" in kinds:
        entries = (
            session.exec(
                select(LorebookEntry).where(
                    LorebookEntry.lorebook_id.in_(list(result["lorebooks"])),
                    LorebookEntry.timeline_id.is_(None),
                )
            )
            if result["lorebooks"]
            else ()
        )
        result["lorebook_entries"] = project("lorebook_entry", entries)
    return result


def require_adopted(session: Session, world_id: str, snapshot: dict, fields: dict) -> None:
    """Compatibility with the host is checked by the caller, including explicit crossover grants."""
    targets = set()
    for field in ("character_id", "persona_id", "scenario_id", "location_id", "start_location_id"):
        if fields.get(field):
            targets.add(fields[field])
    for field in ("additional_character_ids", "character_ids", "location_ids", "active_lorebook_ids", "lorebook_ids"):
        targets.update(fields.get(field) or [])
    if not targets:
        return
    for revision in outstanding(session, world_id, revision_of(snapshot)):
        if any(not targets.isdisjoint(ids) for ids in revision.changes["created"].values()):
            raise WorldConflict("Introduce these changes to this life first.", field="world_revision")


def scene_catalog(session: Session, world_id: str, snapshot: dict) -> dict:
    return catalog_at(session, world_id, revision_of(snapshot), kinds=SCENE_MEMBERS)


def apply_defaults(
    session: Session, world_id: str, snapshot: dict, revisions: list[WorldEnrichment], calendar: dict
) -> None:
    """Merge only absent additions into a detached genesis or introduction snapshot."""
    if not revisions:
        return
    snapshot["world_revision"] = revisions[-1].version
    if not any(any(r.changes.get("seed", {}).values()) for r in revisions):
        return
    catalog = catalog_at(session, world_id, revisions[-1].version, kinds=("character", "location"))
    places, actors = catalog["locations"], catalog["characters"]
    items = {o.get("id") for o in snapshot.get("objects") or [] if isinstance(o, dict)}
    plans = {p.get("id") for p in snapshot.get("npc_plans") or [] if isinstance(p, dict)}
    threads = {t.get("id") for t in snapshot.get("consequence_threads") or [] if isinstance(t, dict)}
    clock = snapshot.get("world_clock") or {}
    clock_day = clock.get("day") if type(clock.get("day")) is int else 1
    clock_tick = clock.get("tick") if type(clock.get("tick")) is int else 0
    for revision in revisions:
        seed = deepcopy(revision.changes.get("seed") or {})
        seed["world_clock"] = snapshot["world_clock"]
        anchor_plans(seed, calendar)
        # A later explicit Studio deletion may invalidate a default. Never grant inventory.
        for raw in seed.get("objects") or []:
            try:
                item = SceneObject.model_validate(raw)
            except InvalidRecord:
                continue
            if item.id in items or not item.holder.startswith("location:") or item.holder[9:] not in places:
                continue
            if item.character_id and item.character_id not in actors:
                continue
            snapshot.setdefault("objects", []).append(item.model_dump(exclude_none=True))
            items.add(item.id)
        for raw in seed.get("npc_plans") or []:
            try:
                plan = NpcPlan.model_validate(raw)
            except InvalidRecord:
                continue
            if (
                plan.id in plans
                or plan.actor_id not in actors
                or plan.location_id not in places
                or (plan.target_id and plan.target_id not in actors)
                or (plan.object_id and plan.object_id not in items)
                or (plan.thread_id and plan.thread_id not in threads)
                or plan.status != "pending"
                or not 0 <= plan.due_tick < calendar["ticks_per_day"]
                or (plan.due_day, plan.due_tick) <= (clock_day, clock_tick)
            ):
                continue
            snapshot.setdefault("npc_plans", []).append(plan.model_dump(exclude_none=True))
            plans.add(plan.id)


def seed_genesis(session: Session, world_id: str, snapshot: dict, calendar: dict) -> None:
    """New lives only. The caller has already resolved the opening clock."""
    snapshot["world_revision"] = 0
    apply_defaults(session, world_id, snapshot, outstanding(session, world_id, 0), calendar)


def introduce(session: Session, timeline: Timeline, *, play_version: int, world_revision: int) -> dict:
    from services.play_guard import claim_player

    moment = ts.resolve_moment(session, timeline)
    snap = moment["snapshot"]
    adopted = revision_of(snap)
    chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    if not chat:
        raise WorldConflict("Introduce additions in a Chronicle.", field="action")
    if play_version != moment["play_version"]:
        raise WorldConflict("Reload this scene before introducing changes.", field="play_version")
    world = session.exec(select(World).where(World.id == timeline.world_id).with_for_update()).one()
    pending = outstanding(session, world.id, adopted)
    latest = pending[-1].version if pending else adopted
    if world_revision != latest:
        raise WorldConflict(
            "The world has changed. Review its additions again.",
            field="world_revision",
            details={"world_revision": latest},
        )
    if not pending:
        return {
            "chat_id": chat.id,
            "story_id": timeline.story_id,
            "timeline_id": timeline.id,
            "commit_id": moment["head_commit_id"],
            "play_version": play_version,
            "events": [],
            "changed": False,
            "world_revision": adopted,
        }
    apply_defaults(session, world.id, snap, pending, ts.resolve_calendar(world))
    try:
        timeline = claim_player(session, timeline, moment, play_version=play_version)
        chat = session.get(Chat, timeline.chat_id)
        wc = snap["world_clock"]
        summary = "New additions are now available in this world."
        ts.stamp_play(timeline)
        commit = ts.append_commit(
            session,
            timeline,
            kind="world_introduction",
            sealed=True,
            summary=summary,
            snapshot_after=snap,
            clock_day=wc["day"],
            clock_tick=wc["tick"],
            clock_phase=wc["time_of_day"],
            clock_location_id=wc.get("location_id"),
            clock_location_label=wc.get("location"),
        )
        commit.world_events = [
            {
                "id": f"{commit.id}:0",
                "kind": "introduction",
                "day": wc["day"],
                "tick": wc["tick"],
                "location_id": wc.get("location_id"),
                "actor_id": None,
                "summary": summary,
                "cause_event_id": None,
                "audience": ["persona"],
                "changes": [{"field": "world_revision", "entity_id": world.id, "before": adopted, "after": latest}],
            }
        ]
        session.add(commit)
        response = {
            "chat_id": chat.id,
            "story_id": timeline.story_id,
            "timeline_id": timeline.id,
            "commit_id": commit.id,
            "play_version": timeline.play_version,
            "world_revision": latest,
            "events": commit.world_events,
            "changed": True,
        }
        session.commit()
        return response
    except Exception:
        session.rollback()
        raise
