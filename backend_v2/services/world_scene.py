"""The bounded Play/Director projection, deliberately not a serialization of the dashboard or owner."""

from __future__ import annotations

from sqlmodel import Session, select

from core.entities import Chat, Message, Story, Timeline, TimelineCommit, World
from core.exceptions import NotFoundError
from services import timeline_service as ts
from services.chat_utils import history_at_head
from services.living_world_service import resolve_world_presence, route_in_catalog
from services.scene_rules import activate_scene, at_location, closed_ids
from services.timeline_state import normalize_location_states
from services.world_architect.additions import catalog_at, outstanding, pending_summary, revision_of
from services.world_knowledge import allows, message_audience, visible_events, visible_snapshot


def _page(session, timeline, head, viewer, before_seq):
    if head is None:
        return [], False, None
    upper = min(before_seq, head.seq + 1) if before_seq else head.seq + 1
    # One narrow lookahead. Hidden rows can't turn into a summary or a visible cause.
    rows = session.exec(
        select(TimelineCommit, Message)
        .outerjoin(Message, TimelineCommit.message_id == Message.id)
        .where(TimelineCommit.timeline_id == timeline.id, TimelineCommit.seq < upper)
        .order_by(TimelineCommit.seq.desc())
        .limit(31)
    ).all()
    visible = {
        e["id"] for commit, _ in rows[:30] for e in commit.world_events or [] if allows(e.get("audience"), viewer)
    }
    history = []
    for commit, message in rows[:30]:
        events = visible_events(commit.world_events or [], viewer=viewer, visible_ids=visible)
        if viewer == "director":
            summary = commit.summary or (message.content[:160] if message else None)
        elif events:
            summary = events[0]["summary"]
        elif commit.world_events or commit.kind in ("cutaway_beat", "book_prose", "director_correction", "world_tick"):
            continue
        elif message:
            if not allows(message_audience(message), viewer):
                continue
            summary = message.content[:160]
        elif commit.kind in ("system", "travel", "time_jump", "story_beat", "fork_point"):
            summary = {
                "system": "Opening",
                "travel": "Travelled",
                "time_jump": "Time changed",
                "story_beat": "A passage unfolds",
                "fork_point": "A new path",
            }[commit.kind]
        else:
            continue
        history.append(
            {
                "commit_id": commit.id,
                "seq": commit.seq,
                "kind": commit.kind,
                "day": commit.clock_day,
                "tick": commit.clock_tick,
                "location": commit.clock_location_label,
                "summary": summary,
                "events": events,
            }
        )
    return history, len(rows) > 30, rows[min(29, len(rows) - 1)][0].seq if rows else None


def _nearby(snap, catalog):
    current = snap["world_clock"].get("location_id")
    if not current or current not in catalog["locations"]:
        return []
    closed = closed_ids(snap, catalog)
    options = {}
    for edge in catalog["edges"].values():
        if (
            edge.source_entity_type != "location"
            or edge.target_entity_type != "location"
            or edge.relation_type != "connects_to"
        ):
            continue
        src, dst = edge.source_entity_id, edge.target_entity_id
        meta = edge.edge_metadata or {}
        if dst == current and not meta.get("one_way") and meta.get("bidirectional", True):
            src, dst = dst, src
        if src != current or dst == current or dst in options:
            continue
        place = catalog["locations"][dst]
        path = route_in_catalog({**catalog, "closed": closed}, src, dst)
        available = path["reachable"]
        options[dst] = {
            "id": dst,
            "name": place.name,
            "travel_ticks": path["travel_ticks"] if available else None,
            "available": available,
            "reason": None if available else "Closed" if dst in closed else "No open route",
        }
    return sorted(options.values(), key=lambda r: (not r["available"], r["travel_ticks"] or 0, r["name"]))


def scene_for(session: Session, timeline: Timeline, *, viewer: str, before_seq=None):
    world = session.get(World, timeline.world_id)
    if not world:
        raise NotFoundError("World", timeline.world_id)
    moment = ts.resolve_moment(session, timeline)
    raw = moment["snapshot"]
    revision = revision_of(raw)
    later = outstanding(session, world.id, revision)
    catalog = catalog_at(session, world.id, revision, kinds=("character", "location", "scenario", "edge"))
    chat = session.get(Chat, timeline.chat_id) if timeline.chat_id else None
    owner = chat or (session.get(Story, timeline.story_id) if timeline.story_id else None)
    if not owner:
        raise NotFoundError("Timeline owner", timeline.id)
    scenario = catalog["scenarios"].get(owner.scenario_id)
    head = ts.head_commit(session, timeline)
    tip = ts.tip_commit(session, timeline)
    recent = history_at_head(session, chat, viewer=viewer, branch_id=chat.active_branch_id, limit=5) if chat else []
    snap = activate_scene(raw, catalog)
    view = visible_snapshot(snap, viewer=viewer, catalog=catalog)
    wc = snap["world_clock"]
    cal = ts.resolve_calendar(world)
    location = catalog["locations"].get(wc.get("location_id"))
    local = normalize_location_states(snap).get(location.name.strip().lower(), {}) if location else {}
    parent = None
    if location:
        parent_id = next(
            (
                tag.partition(":")[2].strip()
                for tag in location.tags or []
                if isinstance(tag, str) and tag.lower().startswith("parent:")
            ),
            None,
        )
        parent = catalog["locations"].get(parent_id)
    presence = resolve_world_presence(
        session,
        world.id,
        tick=wc["tick"],
        state_snapshot=snap,
        characters=catalog["characters"].values(),
        locations=catalog["locations"].values(),
    )
    present = []
    for cid in snap["scene_character_ids"]:
        c = catalog["characters"][cid]
        present.append(
            {
                "id": cid,
                "character_id": cid,
                "name": c.name,
                "avatar_path": c.avatar_path,
                "presence_kind": c.presence_kind,
                "role": c.role_function,
                "can_accompany": c.cast_tier != "role" and c.binding_scope != "location",
            }
        )
    history, has_older, oldest_seq = _page(session, timeline, head, viewer, before_seq)
    recap = next(
        (
            m.content[:220]
            for m in reversed(recent)
            if m.content
            and m.kind not in ("chapter_divider", "image")
            and not (m.message_metadata or {}).get("world_state_marker")
        ),
        None,
    )
    if history and history[0]["events"]:
        recap = history[0]["summary"]
    result = {
        "timeline_id": timeline.id,
        "chat_id": timeline.chat_id,
        "story_id": timeline.story_id,
        "world_id": world.id,
        "world_name": world.name,
        "world_image_path": world.cover_image_path,
        "name": timeline.name,
        "head_commit_id": moment["head_commit_id"],
        "tip_commit_id": tip.id if tip else None,
        "play_version": moment["play_version"],
        "world_revision": revision,
        "latest_world_revision": later[-1].version if later else revision,
        "approximate": moment["approximate"],
        "rewound": moment["rewound"],
        "persona": {
            "id": getattr(owner, "persona_id", None),
            "name": owner.persona_name or "Traveler",
            "role": getattr(owner, "world_role", None) or snap.get("persona_role"),
        },
        "scenario": {"id": scenario.id if scenario else None, "name": scenario.name if scenario else None},
        "world_clock": {
            k: wc.get(k) for k in ("day", "tick", "time_of_day", "location_id", "location", "sub_location")
        },
        "calendar": cal,
        "weather": view.get("weather"),
        "location": {
            "id": location.id if location else None,
            "name": wc.get("location"),
            "sub_location": wc.get("sub_location"),
            "image_path": location.image_path if location else None,
            "parent_image_path": parent.image_path if parent else None,
            "status": local.get("status"),
            "summary": local.get("summary"),
        },
        "needs_link": location is None,
        "present": present,
        "nearby": _nearby(snap, catalog),
        "bound_interfaces": presence.get("user_bound_interfaces", []),
        "objects": view.get("objects", []),
        "inventory": view.get("inventory", []),
        "relationships": view.get("relationships") or [],
        "threads": view.get("consequence_threads") or [],
        "recap": recap,
        "history": history,
        "has_older": has_older,
        "oldest_seq": oldest_seq,
    }
    if viewer == "director":
        warnings = list(snap.get("placement_warnings") or [])
        if not location:
            warnings.append("Place needs linking")
        result.update(
            npc_plans=snap["npc_plans"],
            revision_summary=pending_summary(later),
            warnings=warnings,
            characters=[
                {
                    "id": c.id,
                    "name": c.name,
                    "presence_kind": c.presence_kind,
                    "location_id": at_location(snap, catalog, c.id, calendar=cal),
                }
                for c in catalog["characters"].values()
            ],
            locations=[{"id": p.id, "name": p.name} for p in catalog["locations"].values()],
        )
    return result
