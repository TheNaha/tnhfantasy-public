"""Stage a Chat-backed Chronicle or a standalone Story at a single selected opening."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field
from sqlmodel import Session, select

from core.entities import (
    Character,
    Chat,
    Location,
    Lorebook,
    Message,
    MessageKind,
    MessageRole,
    Persona,
    Scenario,
    Story,
    StoryBeat,
    StoryBeatRole,
    StoryChapter,
    Timeline,
    TimelineCommit,
    World,
)
from core.exceptions import NotFoundError, ValidationError
from services import timeline_service as ts
from services.chat_utils import substitute_tavern_vars
from services.updater_service import seed_initial_state_snapshot, snapshot_copy
from services.world_architect.playable import anchor_plans
from services.world_ownership import assert_world_compatible, link_to_world


class LaunchScenarioRequest(BaseModel):
    mode: Literal["chat", "story"] = "chat"
    name: str | None = None
    persona_id: str | None = None
    persona_name: str | None = None
    character_ids: list[str] | None = None
    location_id: str | None = None
    start_day: int | None = Field(default=None, ge=1, le=2_147_483_647)
    start_tick: int | None = Field(default=None, ge=0)
    start_phase: str | None = None
    lorebook_ids: list[str] | None = None


def stage_launch(session: Session, scenario: Scenario, req: LaunchScenarioRequest) -> dict:
    """The caller owns the transaction, including any source materialization."""
    wid = scenario.world_id
    world = session.get(World, wid)
    if not world:
        raise NotFoundError("World", wid)

    catalog = None

    def member(model, identifier):
        if not identifier:
            return None
        obj = session.get(model, identifier)
        if obj is None:
            raise NotFoundError(model.__name__, identifier)
        assert_world_compatible(session, obj, wid, kind=model.__name__)
        if catalog is not None and obj.world_id == wid:
            row = catalog[model.__name__.lower() + "s"].get(identifier)
            if row is None:
                raise ValidationError("This addition was not available at the checkpoint.", field="source_commit_id")
            return row
        return obj

    def fallback(model):
        if catalog is not None:
            return next(iter(catalog[model.__name__.lower() + "s"].values()), None)
        return session.exec(
            select(model).where(model.world_id == wid).order_by(model.created_at, model.id).limit(1)
        ).first()

    anchor, source = None, None
    snapshot = snapshot_copy(scenario.initial_state_snapshot)
    if scenario.scenario_kind == "transfer":
        source = session.get(Timeline, scenario.source_timeline_id) if scenario.source_timeline_id else None
        anchor = session.get(TimelineCommit, scenario.source_commit_id) if scenario.source_commit_id else None
        if not source or not anchor or source.world_id != wid or anchor.timeline_id != source.id:
            raise ValidationError("This checkpoint has no valid source moment.", field="source_commit_id")
        snapshot = ts.resolve_moment(session, source, at=anchor)["snapshot"]
        from services.world_architect.additions import catalog_at, revision_of

        catalog = catalog_at(
            session, wid, revision_of(snapshot), kinds=("character", "location", "persona", "lorebook")
        )
    reviewed = "opening_context" in snapshot or "scene_character_ids" in snapshot
    wc = snapshot.get("world_clock") or {}
    focal = member(Character, scenario.character_id)
    cast_ids = req.character_ids if req.character_ids is not None else scenario.character_ids or []
    if not cast_ids and not reviewed and req.character_ids is None:
        focal = focal or fallback(Character)
        cast_ids = [focal.id] if focal else []
    cast = [member(Character, cid) for cid in dict.fromkeys(cast_ids) if cid]
    speakers = [c for c in cast if c.presence_kind not in ("place", "setting", "object", "interface")]
    speaker = speakers[0] if speakers else None
    focal = focal or speaker
    persona = member(Persona, req.persona_id if req.persona_id is not None else scenario.suggested_persona_id)
    if not persona and req.persona_id is None:
        persona = fallback(Persona)
    identity = {
        "persona_id": persona.id if persona else None,
        "persona_name": (req.persona_name or "").strip() or (persona.name if persona else "Traveler"),
        "persona_description": persona.description if persona else None,
    }
    loc = member(Location, req.location_id or (wc.get("location_id") if source else scenario.location_id))
    if not loc and not reviewed and not source:
        loc = fallback(Location)
    label = loc.name if loc else wc.get("location") or (focal.default_location if focal else None) or "Starting Scene"
    location_id = loc.id if loc else None
    lore = list(dict.fromkeys(req.lorebook_ids if req.lorebook_ids is not None else scenario.lorebook_ids or []))
    for lid in lore:
        member(Lorebook, lid)
    cal = ts.resolve_calendar(world)
    day = req.start_day or (wc.get("day") if source else scenario.start_day) or 1
    tick = req.start_tick
    if tick is None and req.start_phase:
        tick = ts.tick_of_phase(cal, ts.validate_phase(world, req.start_phase))
    if tick is None:
        tick = wc.get("tick") if source else scenario.start_tick
    if tick is None:
        tick = ts.tick_of_phase(cal, scenario.start_phase or wc.get("time_of_day"))
    if not 0 <= tick < cal["ticks_per_day"]:
        raise ValidationError("The starting tick is outside this world's day.", field="start_tick")
    phase = ts.phase_at_tick(cal, tick)
    raw = scenario.opening_message or (focal.first_mes if not source and focal and not reviewed else "") or ""
    text = (
        substitute_tavern_vars(
            raw,
            char=focal.name if focal else "Narrator",
            user=identity["persona_name"],
            original=focal.description if focal else "",
            persona_description=identity["persona_description"] or "",
        )
        if raw
        else ""
    )
    if not snapshot:
        snapshot = seed_initial_state_snapshot(
            session=session,
            character=speaker,
            scenario=scenario,
            persona=persona,
            story_location=label,
            story_time=phase,
            start_day=day,
            start_tick=tick,
            override_greeting=text,
        )
    clock = snapshot.setdefault("world_clock", {})
    clock.update(day=day, tick=tick, time_of_day=phase, location=label, location_id=location_id)
    if req.location_id:
        clock.pop("sub_location", None)
    if not source:
        clock["chronology_log"] = [
            {
                "day": day,
                "tick": tick,
                "location": label,
                "time": phase,
                "event": f"Beginning at {label}.",
                "audience": ["persona"],
            }
        ]
        snapshot["scene_character_ids"] = [c.id for c in speakers]
        if reviewed:
            snapshot["opening_context"] = text
            snapshot["focal_card_id"] = focal.id if focal else None
        for c in speakers:
            snapshot.setdefault("npc_whereabouts", {})[c.name] = {
                "location": label,
                "location_id": location_id,
                "day": day,
                "tick": tick,
                "activity": "With you",
            }
        anchor_plans(snapshot, cal)
        held = [o["name"] for o in snapshot.get("objects", []) if o.get("holder") == "persona"]
        if held:
            inventory = snapshot.setdefault("inventory", [])
            inventory.extend(name for name in held if name not in inventory)
    title = (req.name or "").strip() or scenario.name
    now = datetime.now(timezone.utc)
    common = dict(
        world_id=wid,
        scenario_id=scenario.id,
        state_snapshot=snapshot_copy(snapshot),
        created_at=now,
        updated_at=now,
        **identity,
    )
    if req.mode == "chat":
        prompt = (scenario.prompt_template or "").strip()
        owner = Chat(
            name=title,
            character_id=speaker.id if speaker else None,
            additional_character_ids=[c.id for c in speakers[1:]],
            active_lorebook_ids=lore,
            location_id=location_id,
            story_location=label,
            story_time=ts.format_clock_tick(world, day, tick),
            append_system_prompt=prompt if prompt and prompt != raw.strip() and not reviewed else None,
            idle_sim_enabled=False,
            **common,
        )
    else:
        owner = Story(
            title=title,
            description=scenario.description or scenario.handoff_summary or "",
            character_ids=[c.id for c in cast],
            location_ids=[location_id] if location_id else [],
            lorebook_ids=lore,
            statekeeper_enabled=True,
            **common,
        )
    link_to_world(session, owner, wid)
    session.flush()
    chat_id, story_id = (owner.id, None) if req.mode == "chat" else (None, owner.id)
    initial = snapshot
    opening_message = None
    if chat_id:
        audience = ["persona", *("character:" + cid for cid in snapshot.get("scene_character_ids", []))]
        if scenario.handoff_summary:
            session.add(
                Message(
                    chat_id=chat_id,
                    role=MessageRole.SYSTEM,
                    kind=MessageKind.SYSTEM,
                    content=f"[Previously on this timeline]\n{scenario.handoff_summary.strip()}",
                    message_metadata={"transfer_scenario_id": scenario.id, "audience": audience},
                )
            )
        if text:
            narrator = not speaker or (focal and focal.presence_kind in ("place", "setting"))
            opening_message = Message(
                chat_id=chat_id,
                role=MessageRole.STORY if narrator else MessageRole.CHAR,
                kind=MessageKind.NARRATOR if narrator else MessageKind.CHAR,
                content=text,
                character_id=None if narrator else speaker.id,
                message_metadata={"opening": True, "audience": audience},
            )
            session.add(opening_message)
    else:
        prose = "\n\n".join(filter(None, (scenario.handoff_summary, text)))
        chapter = StoryChapter(story_id=story_id, chapter_number=1, title="Chapter 1", content=prose)
        session.add(chapter)
        session.flush()
        beat = None
        if prose:
            beat = StoryBeat(chapter_id=chapter.id, position=0, role=StoryBeatRole.NARRATOR, content=prose)
            session.add(beat)
        initial = {
            "memory": owner.memory,
            "chapter_id": chapter.id,
            "beat_id": beat.id if beat else None,
            "state_snapshot": snapshot_copy(snapshot),
        }
    session.flush()
    options = dict(
        chat_id=chat_id,
        story_id=story_id,
        start_day=day,
        start_tick=tick,
        start_phase=phase,
        start_location_id=location_id,
        start_location_label=label,
        initial_snapshot=initial,
    )
    if source:
        timeline = ts.fork_timeline(session, source, at_commit=anchor, new_name=title, **options)
    else:
        timeline = ts.create_timeline(session, world_id=wid, name=title, kind=req.mode, **options)
    genesis = ts.head_commit(session, timeline)
    if opening_message and genesis:
        genesis.message_id = opening_message.id
        session.add(genesis)
    session.flush()
    return {
        "mode": req.mode,
        "chat_id": chat_id,
        "story_id": story_id,
        "timeline_id": timeline.id,
        "scenario_id": scenario.id,
    }


def launch_scenario_bundle(session: Session, scenario: Scenario, req: LaunchScenarioRequest) -> dict:
    result = stage_launch(session, scenario, req)
    ts.stamp_play(session.get(Timeline, result["timeline_id"]))
    session.commit()
    return result
