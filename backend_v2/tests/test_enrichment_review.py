from __future__ import annotations

from copy import deepcopy

import pytest
from pydantic import ValidationError as PydanticValidationError
from sqlmodel import select

from core.entities import (
    Character,
    Location,
    Lorebook,
    LorebookEntry,
    Persona,
    Scenario,
    World,
    WorldEnrichment,
)
from core.exceptions import ValidationError as DomainValidationError, WorldConflict
from services.world_architect import architect_engine, review


def _seed_world(session, *, alternate=True):
    world = World(name="Harbor Quarter", description="A close-knit dockside neighborhood.")
    session.add(world)
    session.flush()
    location = Location(
        name="Market Square",
        description="A stone plaza between the piers and the old counting house.",
        world_id=world.id,
    )
    character = Character(
        name="Sera",
        description="A dockworker who knows which boats came in before dawn.",
        personality="Practical, observant, and quietly protective of her crew.",
        first_mes="The Market Square is still slick with fog, {{user}}.",
        alternate_greetings=["Sera lifts a hand from the pier rail as the bell rings."] if alternate else [],
        default_location="Market Square",
        world_id=world.id,
    )
    session.add_all([location, character])
    session.commit()
    session.refresh(world)
    session.refresh(location)
    session.refresh(character)
    return world, location, character


def _request(preview, proposals):
    return review.ApplyRequest.model_validate(
        {
            "base_revision": preview["base_revision"],
            "review_id": preview["review_id"],
            "proposals": proposals,
        }
    )


def _apply(session, world_id, preview, proposals):
    return review.apply_review(session, world_id, _request(preview, proposals))


def test_has_card_evidence_distinguishes_cards_from_members():
    assert not review.has_card_evidence({"name": "A world-only character", "description": "A local resident."})
    assert review.has_card_evidence({"card_spec": "chara_card_v2", "name": "Sera"})
    assert review.has_card_evidence({"group_greetings": ["Good morning."]})


def _generated_suggestions(blueprint):
    blueprint["locations"].append(
        {
            "name": "North Lantern Footbridge",
            "description": "A narrow iron bridge linking the warehouses to the northern quay.",
            "atmosphere": "Salt mist beads along the cold railings.",
            "tags": ["quay", {"label": "invalid model tag"}, "bridge"],
            "origin": "generated",
            "selected": True,
        }
    )
    blueprint["lorebook"]["entries"].append(
        {
            "content": "The north quay's lantern tender changes the glass at the end of each watch. A chipped blue pane is left in place until the replacement boat arrives, and dockworkers use its color to tell whether the late cargo has cleared inspection.",
            "keys": ["north quay lantern", "blue pane"],
            "category": "culture",
            "tags": ["dockside custom"],
            "enabled": True,
            "always_on": False,
            "origin": "generated",
            "selected": True,
        }
    )
    return blueprint


@pytest.mark.asyncio
async def test_preview_is_read_only_and_selective_apply_requires_prerequisites(session):
    world, _location, _character = _seed_world(session)

    preview = await review.preview_world(session, world.id, review.PreviewRequest())
    assert preview["base_revision"] == 0
    assert preview["proposals"]
    review.ApplyRequest.model_validate(
        {
            "base_revision": preview["base_revision"],
            "review_id": preview["review_id"],
            "proposals": preview["proposals"],
        }
    )
    assert session.exec(select(Persona).where(Persona.world_id == world.id)).all() == []
    assert session.exec(select(Scenario).where(Scenario.world_id == world.id)).all() == []
    assert session.exec(select(WorldEnrichment).where(WorldEnrichment.world_id == world.id)).all() == []

    persona = next(row for row in preview["proposals"] if row["op"] == "create" and row["kind"] == "persona")
    scenarios = [row for row in preview["proposals"] if row["op"] == "create" and row["kind"] == "scenario"]
    assert len(scenarios) == 2
    with pytest.raises(WorldConflict, match="prerequisites"):
        _apply(session, world.id, preview, [scenarios[0]])

    applied = _apply(session, world.id, preview, [scenarios[0], persona])
    assert applied["world_revision"] == 1
    assert len(applied["created"]["persona"]) == 1
    assert len(applied["created"]["scenario"]) == 1
    assert len(session.exec(select(Scenario).where(Scenario.world_id == world.id)).all()) == 1
    assert len(session.exec(select(Persona).where(Persona.world_id == world.id)).all()) == 1


@pytest.mark.asyncio
async def test_catalog_edits_and_competing_previews_are_stale(session, monkeypatch):
    world, location, _character = _seed_world(session, alternate=False)

    async def suggest_atmosphere(_session, blueprint):
        blueprint["locations"][0]["atmosphere"] = "A gray harbor wind rattles the awnings."
        return blueprint

    monkeypatch.setattr(architect_engine, "apply_three_wave_enrichment", suggest_atmosphere)
    preview = await review.preview_world(session, world.id, review.PreviewRequest(use_ai=True))
    fill = next(row for row in preview["proposals"] if row["op"] == "fill" and row["kind"] == "location")

    tampered = deepcopy(fill)
    tampered["value"] = "A client-authored overwrite"
    with pytest.raises(WorldConflict, match="changed"):
        _apply(session, world.id, preview, [tampered])

    location.atmosphere = "An authored weathered sailcloth canopy."
    session.add(location)
    session.commit()
    with pytest.raises(WorldConflict, match="catalog revision"):
        _apply(session, world.id, preview, [fill])
    assert session.exec(select(WorldEnrichment).where(WorldEnrichment.world_id == world.id)).all() == []

    first = await review.preview_world(session, world.id, review.PreviewRequest())
    second = await review.preview_world(session, world.id, review.PreviewRequest())
    persona = next(row for row in first["proposals"] if row["op"] == "create" and row["kind"] == "persona")
    _apply(session, world.id, first, [persona])
    second_persona = next(row for row in second["proposals"] if row["op"] == "create" and row["kind"] == "persona")
    with pytest.raises(WorldConflict, match="world changed"):
        _apply(session, world.id, second, [second_persona])


@pytest.mark.asyncio
async def test_apply_rolls_back_staged_catalog_rows_on_failure(session, monkeypatch):
    world, _location, _character = _seed_world(session, alternate=False)

    async def suggest(_session, blueprint):
        return _generated_suggestions(blueprint)

    monkeypatch.setattr(architect_engine, "apply_three_wave_enrichment", suggest)
    preview = await review.preview_world(session, world.id, review.PreviewRequest(use_ai=True))
    proposals = [
        row for row in preview["proposals"] if row["op"] == "create" and row["kind"] in {"location", "lorebook"}
    ]
    assert {row["kind"] for row in proposals} == {"location", "lorebook"}
    stage_book = review.stage_book

    def fail_after_staging(*args, **kwargs):
        stage_book(*args, **kwargs)
        raise RuntimeError("staging failed")

    monkeypatch.setattr(review, "stage_book", fail_after_staging)
    with pytest.raises(RuntimeError, match="staging failed"):
        _apply(session, world.id, preview, proposals)

    assert (
        session.exec(
            select(Location).where(Location.world_id == world.id, Location.name == "North Lantern Footbridge")
        ).all()
        == []
    )
    assert session.exec(select(Lorebook).where(Lorebook.world_id == world.id)).all() == []
    assert session.exec(select(WorldEnrichment).where(WorldEnrichment.world_id == world.id)).all() == []


@pytest.mark.asyncio
async def test_ai_preview_regenerates_without_writes_and_apply_retry_is_idempotent(session, monkeypatch):
    world, _location, _character = _seed_world(session, alternate=False)
    calls = 0

    async def suggest(_session, blueprint):
        nonlocal calls
        calls += 1
        return _generated_suggestions(blueprint)

    monkeypatch.setattr(architect_engine, "apply_three_wave_enrichment", suggest)
    first = await review.preview_world(session, world.id, review.PreviewRequest(use_ai=True))
    second = await review.preview_world(session, world.id, review.PreviewRequest(use_ai=True))
    assert calls == 2
    assert first["proposals"]
    assert second["proposals"]
    assert [row.name for row in session.exec(select(Location).where(Location.world_id == world.id)).all()] == [
        "Market Square"
    ]
    assert session.exec(select(Lorebook).where(Lorebook.world_id == world.id)).all() == []

    selected = [row for row in first["proposals"] if row["op"] == "create" and row["kind"] in {"location", "lorebook"}]
    assert {row["kind"] for row in selected} == {"location", "lorebook"}
    duplicate = selected + [selected[0]]
    with pytest.raises(PydanticValidationError, match="unique"):
        _request(first, duplicate)

    result = _apply(session, world.id, first, list(reversed(selected)))
    assert calls == 2
    assert len(result["created"]["location"]) == 1
    assert len(result["created"]["lorebook"]) == 1
    assert len(result["created"]["lorebook_entry"]) == 1
    assert result["world_revision"] == 1

    retry = _apply(session, world.id, first, selected)
    assert retry == result
    assert calls == 2
    assert len(session.exec(select(Location).where(Location.world_id == world.id)).all()) == 2
    assert len(session.exec(select(Lorebook).where(Lorebook.world_id == world.id)).all()) == 1
    assert len(session.exec(select(LorebookEntry)).all()) == 1


@pytest.mark.asyncio
async def test_review_preserves_existing_authored_fields_and_zero_tick(session, monkeypatch):
    world = World(name="Lantern Ward", description="An authored shared premise.")
    session.add(world)
    session.flush()
    location = Location(
        name="Market Square",
        description="The old stone market, laid by hand.",
        atmosphere="Rain-dark paving smells faintly of mint.",
        world_id=world.id,
    )
    character = Character(
        name="Sera",
        description="A dockworker with a sharp memory.",
        personality="Practical and wary of easy promises.",
        first_mes="The Market Square is empty before dawn, {{user}}.",
        default_location="Market Square",
        schedule=[{"phase": "Dawn", "location_name": "Market Square", "activity": "Checking the early cargo."}],
        world_id=world.id,
    )
    persona = Persona(name="Mara", description="A careful newcomer.", world_id=world.id)
    lorebook = Lorebook(name="Canon Ledger", world_id=world.id)
    session.add_all([location, character, persona, lorebook])
    session.flush()
    entry = LorebookEntry(
        lorebook_id=lorebook.id,
        content="The old quay bell rings three times when the river fog reaches the pilings.",
        keys=["quay bell"],
        enabled=False,
        always_on=True,
    )
    session.add(entry)
    session.flush()
    scenario = Scenario(
        name="Before the First Ferry",
        description="Sera waits beneath the market awning.",
        prompt_template="Keep this authored instruction exactly.",
        world_id=world.id,
        character_id=character.id,
        character_ids=[character.id],
        location_id=location.id,
        start_day=1,
        start_tick=0,
        start_phase="Dawn",
        lorebook_ids=[lorebook.id],
        suggested_persona_id=persona.id,
        opening_message=character.first_mes,
        initial_state_snapshot={
            "world_clock": {"day": 1, "tick": 0, "time_of_day": "Dawn", "location": location.name},
            "inventory": [],
            "opening_context": "This accepted opening stays local.",
        },
        is_primary=True,
        variant_index=0,
    )
    session.add(scenario)
    session.commit()

    async def mutate_only_the_draft(_session, blueprint):
        blueprint["world"]["description"] = "Mutated draft only."
        blueprint["world"]["calendar"]["events"] = [{"name": "An unsupported recurring festival"}]
        blueprint["characters"][0]["description"] = "Rewritten draft only."
        blueprint["locations"][0]["description"] = "Rewritten place draft only."
        blueprint["locations"][0]["atmosphere"] = "Rewritten atmosphere draft only."
        blueprint["scenarios"][0]["start_tick"] = 900
        blueprint["scenarios"][0]["initial_state_snapshot"] = {"inventory": ["stolen chart"]}
        blueprint["lorebook"]["entries"][0]["enabled"] = True
        blueprint["lorebook"]["entries"][0]["always_on"] = False
        return _generated_suggestions(blueprint)

    monkeypatch.setattr(architect_engine, "apply_three_wave_enrichment", mutate_only_the_draft)
    preview = await review.preview_world(session, world.id, review.PreviewRequest(use_ai=True))
    creates = [row for row in preview["proposals"] if row["op"] == "create" and row["kind"] == "location"]
    assert len(creates) == 1
    assert not any(
        row.get("id") == scenario.id and row.get("field") in {"opening_message", "start_tick", "initial_state_snapshot"}
        for row in preview["proposals"]
    )
    _apply(session, world.id, preview, creates)

    session.refresh(world)
    session.refresh(location)
    session.refresh(character)
    session.refresh(scenario)
    session.refresh(entry)
    assert world.description == "An authored shared premise."
    assert world.calendar.get("events") is None
    assert character.description == "A dockworker with a sharp memory."
    assert location.description == "The old stone market, laid by hand."
    assert location.atmosphere == "Rain-dark paving smells faintly of mint."
    assert scenario.prompt_template == "Keep this authored instruction exactly."
    assert scenario.start_tick == 0
    assert scenario.initial_state_snapshot["inventory"] == []
    assert entry.enabled is False
    assert entry.always_on is True


@pytest.mark.asyncio
async def test_empty_world_requires_source_material(session):
    world = World(name="Unnamed Draft")
    session.add(world)
    session.commit()
    with pytest.raises(DomainValidationError, match="source material"):
        await review.preview_world(session, world.id, review.PreviewRequest())


@pytest.mark.asyncio
async def test_accepted_opening_seed_is_relative_and_never_grants_persona_items(session, monkeypatch):
    world, location, character = _seed_world(session, alternate=False)

    async def add_relative_seed(_session, blueprint):
        scenario = blueprint["scenarios"][0]
        scenario["initial_state_snapshot"] = {
            "world_clock": {
                "day": 1,
                "tick": 0,
                "time_of_day": "Dawn",
                "location": location.name,
            },
            "objects": [
                {"id": "lamp", "name": "Blue inspection lamp", "holder": f"location:{location.name}"},
                {"id": "coin", "name": "Persona coin", "holder": "persona"},
            ],
            "inventory": ["Persona coin"],
            "npc_plans": [
                {
                    "id": "check-lamps",
                    "actor_id": character.name,
                    "goal": "Check the inspection lamps before the next boat arrives.",
                    "location_id": location.name,
                    "due_in_ticks": 20,
                    "action": "visit",
                }
            ],
        }
        return blueprint

    monkeypatch.setattr(architect_engine, "apply_three_wave_enrichment", add_relative_seed)
    preview = await review.preview_world(session, world.id, review.PreviewRequest(use_ai=True))
    persona = next(row for row in preview["proposals"] if row["op"] == "create" and row["kind"] == "persona")
    scenario = next(row for row in preview["proposals"] if row["op"] == "create" and row["kind"] == "scenario")
    result = _apply(session, world.id, preview, [persona, scenario])

    enrichment = session.get(WorldEnrichment, preview["review_id"])
    assert enrichment is not None
    seed = enrichment.changes["seed"]
    assert len(seed["objects"]) == 1
    assert seed["objects"][0]["holder"] == f"location:{location.id}"
    assert seed["objects"][0]["name"] == "Blue inspection lamp"
    assert len(seed["npc_plans"]) == 1
    plan = seed["npc_plans"][0]
    assert plan["actor_id"] == character.id
    assert plan["location_id"] == location.id
    assert plan["due_in_ticks"] == 20
    assert "due_day" not in plan and "due_tick" not in plan
    scenario_row = session.get(Scenario, result["created"]["scenario"][0])
    assert scenario_row is not None
    snapshot = scenario_row.initial_state_snapshot
    assert snapshot["objects"][0]["holder"] == f"location:{location.id}"
    assert snapshot["npc_plans"][0]["actor_id"] == character.id
    assert snapshot["npc_plans"][0]["location_id"] == location.id
    assert result["world_revision"] == 1


@pytest.mark.asyncio
async def test_card_authored_greetings_survive_unselected_ai_suggestions(session, monkeypatch):
    world, _location, _character = _seed_world(session)

    async def mark_alternate_unselected(_session, blueprint):
        blueprint["scenarios"][1]["selected"] = False
        return blueprint

    monkeypatch.setattr(architect_engine, "apply_three_wave_enrichment", mark_alternate_unselected)
    preview = await review.preview_world(session, world.id, review.PreviewRequest(use_ai=True))
    scenarios = [row for row in preview["proposals"] if row["op"] == "create" and row["kind"] == "scenario"]
    assert len(scenarios) == 2
    assert [row["value"]["opening_message"] for row in scenarios] == [
        "The Market Square is still slick with fog, {{user}}.",
        "Sera lifts a hand from the pier rail as the bell rings.",
    ]
