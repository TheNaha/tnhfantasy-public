"""Transactional staging of a simulated interval. No session boundaries here."""

from __future__ import annotations

from sqlmodel import Session

from core.entities import Message, Story, Timeline, TimelineCommit, World
from services import timeline_service as ts
from services.world_architect.additions import scene_catalog
from services.world_knowledge import visible_events


def attach_events(commit: TimelineCommit, snapshot: dict, events: list) -> None:
    """Resolve only local causal pointers after the real commit ID exists; never re-stamp copied history."""
    previous = commit.world_events or []
    ids = {e["id"]: f"{commit.id}:{i}" for i, e in enumerate(events, start=len(previous))}
    for row in [*events, *(snapshot.get("npc_plans") or []), *(snapshot.get("consequence_threads") or [])]:
        if row.get("cause_event_id") in ids:
            row["cause_event_id"] = ids[row["cause_event_id"]]
    for event in events:
        event["id"] = ids[event["id"]]
        for change in event["changes"]:
            for field in ("before", "after"):
                row = change[field]
                if isinstance(row, dict) and row.get("cause_event_id") in ids:
                    row["cause_event_id"] = ids[row["cause_event_id"]]
    commit.world_events = [*previous, *events]


def stage_moment(
    session: Session,
    timeline: Timeline,
    snapshot: dict,
    events: list,
    *,
    kind: str,
    summary: str,
    message: Message | None = None,
    beat_id: str | None = None,
    sealed=True,
    wrapper=None,
) -> TimelineCommit:
    wc = snapshot["world_clock"]
    if timeline.story_id and not timeline.chat_id and wrapper is None:
        story = session.get(Story, timeline.story_id)
        head = ts.head_commit(session, timeline)
        prior = (head.snapshot_after or {}) if head else {}
        wrapper = {k: prior[k] for k in ("chapter_id", "beat_id") if k in prior}
        wrapper["memory"] = story.memory
    commit = ts.append_commit(
        session,
        timeline,
        kind=kind,
        message_id=message.id if message else None,
        beat_id=beat_id,
        clock_day=wc["day"],
        clock_tick=wc["tick"],
        clock_phase=wc["time_of_day"],
        clock_location_id=wc.get("location_id"),
        clock_location_label=wc.get("location"),
        snapshot_after=None,
        sealed=sealed,
        summary=summary,
        project=False,
    )
    attach_events(commit, snapshot, events)
    if message and events:
        message.message_metadata = {**(message.message_metadata or {}), "cause_event_id": events[0]["id"]}
        session.add(message)
    commit.snapshot_after = {**wrapper, "state_snapshot": snapshot} if wrapper is not None else snapshot
    session.add(commit)
    session.flush()
    ts.sync_timeline_owners(session, commit)
    return commit


def response_for(timeline, commit, *, viewer="persona", changed=True):
    return {
        "chat_id": timeline.chat_id,
        "story_id": timeline.story_id,
        "timeline_id": timeline.id,
        "commit_id": commit.id if commit else timeline.head_commit_id,
        "play_version": timeline.play_version,
        "events": visible_events(commit.world_events or [], viewer=viewer) if changed and commit else [],
        "changed": changed,
    }


def advance_bound(
    session: Session, timeline: Timeline, snapshot: dict, *, elapsed_ticks: int, operations=None, decisions=None
) -> tuple[dict, list]:
    """Durable reply and updater path: no synchronous model or second clock interpretation."""
    from services.world_simulation import advance_scene

    world = session.get(World, timeline.world_id)
    return advance_scene(
        snapshot,
        catalog=scene_catalog(session, world.id, snapshot),
        calendar=ts.resolve_calendar(world),
        elapsed_ticks=elapsed_ticks,
        operations=operations or [],
        decisions={"defer_attempts": True, **(decisions or {})},
    )
