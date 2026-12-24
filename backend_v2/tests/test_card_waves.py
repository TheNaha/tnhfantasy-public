"""Synthetic regression coverage for card-world Architect waves."""

from __future__ import annotations

import copy
import re

import pytest

from services.world_architect import architect_engine as architect


_LONG_LORE = "The card's settled shared-world evidence is precise and deliberately boring. " * 5


def _entry(category: str, *, enabled: bool = True, key: str | None = None) -> dict:
    return {
        "keys": [key or f"{category} source"],
        "content": f"{category}: {_LONG_LORE}",
        "category": category,
        "enabled": enabled,
        "origin": "card",
    }


def _blueprint(
    *,
    source_card: dict | None = None,
    scenarios: list[dict] | None = None,
    characters: list[dict] | None = None,
    locations: list[dict] | None = None,
    secondary_npcs: list[dict] | None = None,
    lore_entries: list[dict] | None = None,
    locked_fields: list[str] | None = None,
) -> dict:
    if source_card is None:
        source_card = {
            "name": "Mira",
            "description": "Mira shares a small neighborhood with people she knows well.",
            "personality": "Practical, warm, and observant.",
            "scenario": "A card scenario that belongs only to the selected opening.",
            "first_mes": "Mira: The cafe door has just opened; we have never met.",
            "alternate_greetings": ["Mira: Welcome home, roommate. The kettle is on."],
            "character_book": {"name": "Glass Signal Canon"},
        }
    if characters is None:
        characters = [
            {
                "name": "Mira",
                "presence_kind": "person",
                "cast_tier": "main",
                "description": "Mira shares a small neighborhood with people she knows well.",
                "personality": "Practical and warm.",
                "default_location": "Apartment",
            }
        ]
    if locations is None:
        locations = [
            {"name": "Cafe", "description": "A small cafe with rain-dark windows."},
            {"name": "Apartment", "description": "A lived-in apartment above a quiet street."},
        ]
    if scenarios is None:
        scenarios = [
            {
                "id": "scenario_0",
                "title": "Cafe Strangers",
                "description": "A first meeting at the cafe, with both people still deciding what to say.",
                "first_mes": "Mira: The cafe door has just opened; we have never met.",
                "location_name": "Cafe",
                "story_time": "Evening",
                "selected": True,
                "is_primary": True,
            },
            {
                "id": "scenario_1",
                "title": "Roommates at Home",
                "description": "A familiar quiet evening at home after a long day in the neighborhood.",
                "first_mes": "Mira: Welcome home, roommate. The kettle is on.",
                "location_name": "Apartment",
                "story_time": "Morning",
                "selected": True,
                "is_primary": False,
            },
        ]
    return {
        "source_type": "character_card",
        "source_card": source_card,
        "world": {
            "name": "Glass Signal",
            "description": "A small, lived-in neighborhood with a few familiar places.",
            "calendar": {
                "phases": [
                    {"name": "Morning", "start_tick": 0},
                    {"name": "Evening", "start_tick": 600},
                ],
                "events": [],
            },
        },
        "characters": characters,
        "secondary_npcs": secondary_npcs or [],
        "locations": locations,
        "location_connections": [],
        "scenarios": scenarios,
        "persona": {"name": "Ren", "description": "A local with their own life.", "create": True},
        "persona_archetypes": [],
        "lorebook": {"create": True, "name": "Glass Signal Canon", "entries": lore_entries or []},
        "relationships": [
            {
                "target_name": "{{user}}",
                "target_type": "user",
                "status": "Strangers",
                "notes": "Opening dynamic in Cafe",
            }
        ],
        "initial_state_snapshot": {
            "user_skills": ["Observation"],
            "inventory": ["first-opening-only key"],
            "relationships": [{"name": "Mira", "stage": "Strangers"}],
            "weather": "first-opening-only rain",
            "world_clock": {"day": 8, "tick": 419, "location": "Cafe"},
            "consequence_threads": [{"summary": "first-opening-only promise"}],
        },
        "analysis_meta": {"enrichment_depth": "balanced"},
        "locked_fields": locked_fields or [],
    }


def _turn_items() -> dict[int, architect.ScenarioTurn0Item]:
    return {
        0: architect.ScenarioTurn0Item(
            index=0,
            location_name="Cafe",
            time_of_day="Evening",
            start_day=3,
            start_tick=0,
            cast_names=["Mira"],
            persona_name="Ren",
            weather="Light rain",
            character_mood="Wary but polite",
            current_activity="Listening for the cafe bell",
            relationship_status="Strangers",
            objects=[
                architect.ScenarioObjectSeed(
                    id="token",
                    name="Brass token",
                    holder="location:Cafe",
                    portable=False,
                )
            ],
            npc_plans=[
                architect.ScenarioNpcPlanSeed(
                    id="check-board",
                    actor_id="Taro",
                    goal="Check whether the cafe notice board changed",
                    location_id="Cafe",
                    due_in_ticks=12,
                    action="visit",
                )
            ],
            consequence_threads=[
                architect.ScenarioSeedThread(
                    id="cafe-promise",
                    summary="Taro promised to check the cafe notice board before closing.",
                    witnesses=["Mira"],
                    known_by=["Ren"],
                    due_in_ticks=12,
                    cause="The board carried a note Mira could not read from the doorway.",
                )
            ],
        ),
        1: architect.ScenarioTurn0Item(
            index=1,
            location_name="Apartment",
            time_of_day="Morning",
            start_day=4,
            start_tick=73,
            cast_names=["Mira", "Taro"],
            persona_name="Ren",
            weather="Clear",
            character_mood="At ease",
            character_outfit="Soft house clothes",
            current_activity="Putting the kettle on",
            relationship_status="Longtime roommates",
            starting_inventory=["Room key"],
            objects=[
                architect.ScenarioObjectSeed(
                    id="room-key",
                    name="Room key",
                    holder="persona",
                    portable=True,
                ),
                architect.ScenarioObjectSeed(
                    id="letter",
                    name="Folded letter",
                    holder="character:Taro",
                    portable=True,
                ),
            ],
            npc_plans=[
                architect.ScenarioNpcPlanSeed(
                    id="deliver-letter",
                    actor_id="Taro",
                    goal="Hand Mira the letter he found in the kitchen drawer",
                    location_id="Apartment",
                    due_in_ticks=20,
                    action="give",
                    object_id="letter",
                    target_id="Mira",
                )
            ],
            consequence_threads=[
                architect.ScenarioSeedThread(
                    id="roommate-errand",
                    summary="Taro owes Ren a small favor after borrowing the room key.",
                    witnesses=["Mira", "Taro"],
                    known_by=["Ren", "Mira"],
                    due_in_ticks=60,
                    cause="The roommates agreed to trade errands after breakfast.",
                )
            ],
        ),
    }


def _install_structured_fake(
    monkeypatch,
    *,
    scale: str,
    turns: dict[int, architect.ScenarioTurn0Item] | None = None,
    scenario_batch: list[architect.ScenarioBatchItem] | None = None,
    audit=None,
    anchor=None,
    deep=False,
    factions=None,
):
    calls: list[dict] = []
    turns = turns or {}

    async def fake_run(_session, *, schema_model, system_prompt, user_content, **_kwargs):
        calls.append({"schema": schema_model, "system": system_prompt, "user": user_content})
        if schema_model is architect.AnchorIdentityResult:
            return anchor or architect.AnchorIdentityResult(
                scale=scale,
                canonical_world_name="Glass Signal",
                canonical_character_name="Mira",
                presence_kind="person",
                cast_tier="main",
                binding_scope="world",
                persona_name="Ren",
                persona_description="A local with their own life.",
            )
        if schema_model is architect.ScenarioBatchResult:
            return architect.ScenarioBatchResult(scenarios=scenario_batch or [])
        if schema_model is architect.ScenarioTurn0Result:
            return architect.ScenarioTurn0Result(scenarios=list(turns.values()))
        if schema_model is architect.SocialGraphResult:
            return architect.SocialGraphResult(edges=[])
        if schema_model is architect.SpatialGraphResult:
            return architect.SpatialGraphResult(routes=[])
        if schema_model is architect.CalendarEventsResult:
            return architect.CalendarEventsResult(events=[])
        if schema_model is architect.NpcVoiceAndFactionsResult:
            factions_result = factions or []
            return architect.NpcVoiceAndFactionsResult(
                npc_voices=[architect.NpcVoiceItem(name="Taro", sample_lines=["The board is still damp."])]
                if factions is not None
                else [],
                factions=factions_result,
            )
        if schema_model is architect.DeepLoreDomainResult:
            if not deep:
                return architect.DeepLoreDomainResult(entries=[])
            category = next(
                category for category, title, _focus in architect.DEEP_LOREBOOK_DOMAINS if title in user_content
            )
            entry_count = int(re.search(r"Write EXACTLY (\d+)", user_content).group(1))
            return architect.DeepLoreDomainResult(
                entries=[
                    architect.DeepLoreEntrySpec(
                        title=f"{category.title()} Notes {entry_index + 1}",
                        keys=[f"{category} notes {entry_index + 1}", f"{category} detail {entry_index + 1}"],
                        category=category,
                        content=f"A supported entry about {category}, example {entry_index + 1}. "
                        + ("Concrete shared details. " * 4),
                    )
                    for entry_index in range(entry_count)
                ]
            )
        if schema_model is architect.OverseerAuditResult:
            return audit or architect.OverseerAuditResult()
        raise AssertionError(f"unexpected structured schema: {schema_model.__name__}")

    monkeypatch.setattr(architect, "run_structured_json", fake_run)
    return calls


@pytest.mark.asyncio
async def test_turn_zero_keeps_incompatible_greetings_and_conflicts_local(monkeypatch):
    source_card = {
        "name": "Mira",
        "description": "Mira shares a small neighborhood with people she knows well.",
        "personality": "Practical, warm, and observant.",
        "scenario": "A card scenario that belongs only to the selected opening.",
        "first_mes": "Mira: The cafe door has just opened; we have never met.",
        "alternate_greetings": ["Mira: Welcome home, roommate. The kettle is on."],
        "character_book": {"name": "Glass Signal Canon"},
    }
    source_card["description"] = "Mira and Taro share a small household in the neighborhood."
    original_source = copy.deepcopy(source_card)
    blueprint = _blueprint(
        source_card=source_card,
        secondary_npcs=[{"name": "Taro", "presence_kind": "person", "cast_tier": "main", "role": "Neighbor"}],
        lore_entries=[
            _entry("culture", key="shared-household-routine"),
            _entry("hangouts", key="neighborhood-cafe"),
            _entry("geography", enabled=False, key="DISABLED-ORCHID-17"),
        ],
    )
    blueprint["world"]["calendar"]["events"] = [
        {"name": "The cafe door has just opened", "summary": "A first encounter at the cafe."}
    ]
    blueprint["initial_state_snapshot"]["npc_schedule_overrides"] = {"Taro": "Cafe"}
    audit = architect.OverseerAuditResult(
        conflicts=[
            {
                "path": "scenarios[0].initial_state_snapshot.objects[0].condition",
                "source": "character_book.entries[0]",
                "reason": "The card describes this token as an ordinary fixed fixture.",
            }
        ]
    )
    calls = _install_structured_fake(
        monkeypatch,
        scale="intimate",
        turns=_turn_items(),
        audit=audit,
        factions=[architect.FactionSeedItem(name="Unexpected Empire", standing=90)],
    )

    result = await architect.apply_three_wave_enrichment(None, blueprint)

    openings = result["scenarios"]
    assert [opening["first_mes"] for opening in openings] == [
        "Mira: The cafe door has just opened; we have never met.",
        "Mira: Welcome home, roommate. The kettle is on.",
    ]
    assert (
        openings[0]["cast_names"],
        openings[0]["persona_name"],
        openings[0]["start_day"],
        openings[0]["start_tick"],
    ) == (
        ["Mira"],
        "Ren",
        3,
        0,
    )
    assert (
        openings[1]["cast_names"],
        openings[1]["persona_name"],
        openings[1]["start_day"],
        openings[1]["start_tick"],
    ) == (
        ["Mira", "Taro"],
        "Ren",
        4,
        73,
    )
    first_snapshot = openings[0]["initial_state_snapshot"]
    second_snapshot = openings[1]["initial_state_snapshot"]
    assert first_snapshot["world_clock"]["location"] == "Cafe"
    assert first_snapshot["world_clock"]["tick"] == 0
    assert first_snapshot["objects"][0]["holder"] == "location:Cafe"
    assert first_snapshot["npc_plans"][0]["actor_id"] == "Taro"
    assert first_snapshot["npc_plans"][0]["location_id"] == "Cafe"
    assert first_snapshot["consequence_threads"][0]["known_by"] == ["Ren"]
    assert second_snapshot["world_clock"]["location"] == "Apartment"
    assert second_snapshot["world_clock"]["tick"] == 73
    assert second_snapshot["inventory"] == ["Room key"]
    assert second_snapshot["npc_plans"][0]["action"] == "give"
    assert second_snapshot["npc_plans"][0]["object_id"] == second_snapshot["objects"][1]["id"]
    assert second_snapshot["consequence_threads"][0]["summary"] != first_snapshot["consequence_threads"][0]["summary"]
    assert "inventory" not in result["initial_state_snapshot"]
    assert "world_clock" not in result["initial_state_snapshot"]
    assert "consequence_threads" not in result["initial_state_snapshot"]
    assert result["initial_state_snapshot"]["user_skills"] == ["Observation"]
    assert result["relationships"] == []
    assert "factions" not in result["initial_state_snapshot"]
    assert result["initial_state_snapshot"].get("npc_schedule_overrides") is None
    assert result["world"]["calendar"]["events"] == []
    assert len(result["secondary_npcs"]) == 1
    assert source_card == original_source

    report = result["analysis_meta"]["enrichment_report"]
    assert report["scale"] == "intimate"
    assert report["conflicts"] == audit.conflicts
    assert any(warning.startswith("wave3_conflict:") for warning in report["warnings"])
    assert result["readiness"]["issues"][0]["path"] == "scenarios[0].initial_state_snapshot.objects[0].condition"
    assert result["scenarios"][0]["initial_state_snapshot"]["objects"][0]["selected"] is False

    anchor_user = next(call["user"] for call in calls if call["schema"] is architect.AnchorIdentityResult)
    assert "The cafe door has just opened" not in anchor_user
    assert "Welcome home, roommate" not in anchor_user
    assert "DISABLED-ORCHID-17" not in anchor_user
    assert "The card's settled shared-world evidence" in anchor_user
    turn0_user = next(call["user"] for call in calls if call["schema"] is architect.ScenarioTurn0Result)
    assert "--- BEGIN OPENING 0" in turn0_user and "--- BEGIN OPENING 1" in turn0_user
    assert "Original card scenario context" in turn0_user
    assert "The cafe door has just opened" in turn0_user
    assert "Welcome home, roommate" in turn0_user
    assert all("DISABLED-ORCHID-17" not in call["user"] for call in calls)


@pytest.mark.asyncio
async def test_scale_requests_only_missing_domains_at_scale_budget(monkeypatch):
    expected = {
        "intimate": {"hangouts"},
        "local": {"hangouts", "geography", "social"},
        "wide": {category for category, _title, _focus in architect.DEEP_LOREBOOK_DOMAINS} - {"culture"},
    }
    for scale, expected_domains in expected.items():
        blueprint = _blueprint(
            scenarios=[],
            locations=[{"name": "Home", "description": "A quiet home with a work table."}],
            lore_entries=[
                _entry("culture"),
                _entry("hangouts", enabled=False, key="disabled-hangouts"),
            ],
        )
        calls = _install_structured_fake(monkeypatch, scale=scale, deep=True)

        result = await architect.apply_three_wave_enrichment(None, blueprint)

        domain_calls = [call for call in calls if call["schema"] is architect.DeepLoreDomainResult]
        categories = {
            category
            for call in domain_calls
            for category, title, _focus in architect.DEEP_LOREBOOK_DOMAINS
            if title in call["user"]
        }
        assert categories == expected_domains
        expected_count = 6 if scale == "wide" else 2
        assert all(
            int(re.search(r"Write EXACTLY (\d+)", call["user"]).group(1)) == expected_count for call in domain_calls
        )
        generated = [entry for entry in result["lorebook"]["entries"] if entry.get("origin") == "generated"]
        assert len(generated) == expected_count * len(expected_domains)
        assert all(entry["enabled"] and not entry["always_on"] for entry in generated)
        assert all(entry["selected"] for entry in generated)
        assert result["analysis_meta"]["enrichment_report"]["scale"] == scale


@pytest.mark.asyncio
async def test_card_names_locks_and_empty_objects_survive_suggestions(monkeypatch):
    source_card = {
        "name": "Shy girlfriend",
        "description": "Name: Yuna. A quiet resident of Glass Atrium, where the card's world begins.",
        "personality": "Patient and careful.",
        "scenario": "Yuna returns to the atrium after work.",
        "first_mes": "Yuna: I kept the light on for you.",
        "alternate_greetings": [],
        "character_book": {"name": "Glass Signal Canon"},
    }
    blueprint = _blueprint(
        source_card=source_card,
        characters=[
            {
                "name": "Shy girlfriend",
                "origin": "card",
                "presence_kind": "person",
                "description": source_card["description"],
            }
        ],
        locations=[{"name": "Glass Atrium", "origin": "card", "description": "A quiet glass atrium."}],
        scenarios=[
            {
                "id": "scenario_0",
                "title": "Scenario #1",
                "first_mes": source_card["first_mes"],
                "description": "An opening already chosen by the card author, with enough detail to review.",
                "location_name": "Glass Atrium",
                "selected": True,
                "initial_state_snapshot": {"objects": []},
            }
        ],
        lore_entries=[_entry("culture"), _entry("hangouts")],
        locked_fields=["scenarios.0.title", "scenarios.0.initial_state_snapshot.objects"],
    )
    anchor = architect.AnchorIdentityResult(
        scale="intimate",
        canonical_world_name="Glass Signal",
        canonical_character_name="Nova",
        presence_kind="person",
        persona_name="Ren",
        location_renames=[architect.LocationRenameItem(old_name="Glass Atrium", new_name="Star Hall")],
    )
    turn = architect.ScenarioTurn0Item(
        index=0,
        location_name="Glass Atrium",
        start_day=2,
        start_tick=73,
        cast_names=["Yuna"],
        persona_name="Ren",
        objects=[architect.ScenarioObjectSeed(id="cup", name="Ceramic cup", holder="persona")],
    )
    _install_structured_fake(
        monkeypatch,
        scale="intimate",
        turns={0: turn},
        scenario_batch=[
            architect.ScenarioBatchItem(
                index=0, title="Generated Replacement", premise="A generated alternate premise." * 4
            )
        ],
        anchor=anchor,
    )

    result = await architect.apply_three_wave_enrichment(None, blueprint)

    assert result["characters"][0]["name"] == "Yuna"
    assert result["locations"][0]["name"] == "Glass Atrium"
    opening = result["scenarios"][0]
    assert opening["title"] == "Scenario #1"
    assert opening["first_mes"] == source_card["first_mes"]
    assert opening["location_name"] == "Glass Atrium"
    assert opening["start_day"] == 2
    assert opening["start_tick"] == 73
    assert opening["initial_state_snapshot"]["objects"] == []
    assert opening["cast_names"] == ["Yuna"]


@pytest.mark.asyncio
async def test_setting_card_is_not_a_present_actor_or_plan_owner(monkeypatch):
    source_card = {
        "name": "Glass Signal",
        "description": "A small apartment building and neighborhood, described as a playable setting.",
        "personality": "",
        "scenario": "The setting frames a first day in the building.",
        "first_mes": "The lobby is quiet as the day begins.",
        "alternate_greetings": [],
        "character_book": {"name": "Glass Signal Canon"},
    }
    blueprint = _blueprint(
        source_card=source_card,
        characters=[
            {
                "name": "Glass Signal",
                "presence_kind": "setting",
                "description": source_card["description"],
                "schedule": [{"location_name": "Apartment"}],
            }
        ],
        locations=[{"name": "Apartment", "description": "A quiet apartment building."}],
        scenarios=[
            {
                "id": "scenario_0",
                "title": "First Day",
                "description": "The building opens onto an ordinary first morning with no chosen resident.",
                "first_mes": source_card["first_mes"],
                "location_name": "Apartment",
                "selected": True,
            }
        ],
        lore_entries=[_entry("culture"), _entry("hangouts")],
    )
    turn = architect.ScenarioTurn0Item(
        index=0,
        cast_names=["Glass Signal"],
        persona_name="Ren",
        character_mood="Alert",
        character_outfit="Blue jacket",
        current_activity="Standing in the lobby",
        npc_plans=[
            architect.ScenarioNpcPlanSeed(
                actor_id="Glass Signal",
                goal="Go to the apartment",
                location_id="Apartment",
                due_in_ticks=10,
                action="visit",
            )
        ],
    )
    audit = architect.OverseerAuditResult(
        cast_issues=[architect.CastIssueSpec(current_name="Glass Signal", action="demote")]
    )
    _install_structured_fake(
        monkeypatch,
        scale="intimate",
        turns={0: turn},
        audit=audit,
        anchor=architect.AnchorIdentityResult(
            scale="intimate",
            presence_kind="setting",
            canonical_world_name="Glass Signal",
            canonical_character_name="Glass Signal",
            persona_name="Ren",
        ),
    )

    result = await architect.apply_three_wave_enrichment(None, blueprint)

    opening = result["scenarios"][0]
    snapshot = opening["initial_state_snapshot"]
    assert opening["cast_names"] == []
    assert snapshot.get("npc_plans", []) == []
    assert "character_mood" not in snapshot
    assert "character_outfit" not in snapshot
    assert "current_activity" not in snapshot
    assert result["characters"][0]["cast_tier"] != "role"
    assert "schedule" not in result["characters"][0]


@pytest.mark.asyncio
async def test_chunked_waves_ignore_unknown_and_duplicate_indexes(monkeypatch):
    blueprint = _blueprint(
        scenarios=[
            {
                "id": "scenario_0",
                "title": "Scenario #1",
                "description": "A supported opening premise that should be edited without merging other starts.",
                "first_mes": "Mira: We are meeting at the cafe for the first time.",
                "location_name": "Cafe",
                "selected": True,
            }
        ],
        lore_entries=[_entry("culture"), _entry("hangouts")],
    )
    calls = _install_structured_fake(monkeypatch, scale="intimate")
    base_fake = architect.run_structured_json

    async def indexed_fake(_session, *, schema_model, system_prompt, user_content, **kwargs):
        if schema_model is architect.ScenarioBatchResult:
            return architect.ScenarioBatchResult(
                scenarios=[
                    architect.ScenarioBatchItem(
                        index=0, title="First valid title", premise="First valid premise, kept for this life."
                    ),
                    architect.ScenarioBatchItem(
                        index=0, title="Duplicate title", premise="This duplicate must be ignored."
                    ),
                    architect.ScenarioBatchItem(
                        index=1, title="Out of chunk", premise="This answer belongs to another chunk."
                    ),
                ]
            )
        if schema_model is architect.ScenarioTurn0Result:
            return architect.ScenarioTurn0Result(
                scenarios=[
                    architect.ScenarioTurn0Item(index=0, cast_names=[]),
                    architect.ScenarioTurn0Item(index=0, cast_names=["Mira"]),
                    architect.ScenarioTurn0Item(index=1, cast_names=["Mira"]),
                ]
            )
        return await base_fake(
            _session, schema_model=schema_model, system_prompt=system_prompt, user_content=user_content, **kwargs
        )

    monkeypatch.setattr(architect, "run_structured_json", indexed_fake)
    result = await architect.apply_three_wave_enrichment(None, blueprint)

    warnings = result["analysis_meta"]["enrichment_report"]["warnings"]
    assert "wave2_scen_duplicate_index:0" in warnings
    assert "wave2_scen_unknown_index:1" in warnings
    assert "wave2_turn0_duplicate_index:0" in warnings
    assert "wave2_turn0_unknown_index:1" in warnings
    assert result["scenarios"][0]["title"] == "First valid title"
    assert result["scenarios"][0]["cast_names"] == []
    assert result["scenarios"][0]["first_mes"] == "Mira: We are meeting at the cafe for the first time."
    assert calls


@pytest.mark.asyncio
async def test_anchor_timeout_degrades_without_restarting_the_waves(monkeypatch):
    blueprint = _blueprint(
        scenarios=[
            {
                "id": "scenario_0",
                "title": "Opening at Home",
                "description": "An ordinary morning in the apartment before the housemates leave for work.",
                "first_mes": "Mira: The kettle is already on.",
                "location_name": "Apartment",
                "selected": True,
            }
        ],
        lore_entries=[_entry("culture"), _entry("hangouts")],
    )
    _install_structured_fake(
        monkeypatch,
        scale="intimate",
        turns={0: architect.ScenarioTurn0Item(index=0, cast_names=["Mira"], persona_name="Ren")},
    )
    blueprint["source_card"]["description"] = "Two roommates share one small apartment."
    blueprint["characters"][0]["description"] = "Two roommates share one small apartment."
    base_fake = architect.run_structured_json
    anchor_attempts = 0

    async def timeout_anchor(_session, *, schema_model, system_prompt, user_content, **kwargs):
        nonlocal anchor_attempts
        if schema_model is architect.AnchorIdentityResult:
            anchor_attempts += 1
            raise TimeoutError("synthetic anchor timeout")
        return await base_fake(
            _session, schema_model=schema_model, system_prompt=system_prompt, user_content=user_content, **kwargs
        )

    monkeypatch.setattr(architect, "run_structured_json", timeout_anchor)
    result = await architect.apply_three_wave_enrichment(None, blueprint)

    report = result["analysis_meta"]["enrichment_report"]
    assert anchor_attempts == 1
    assert any(warning.startswith("wave1_anchor_failed:") for warning in report["warnings"])
    assert report["scale"] == "intimate"
    assert report["turn0_seeded"] == 1
    assert result["scenarios"][0]["cast_names"] == ["Mira"]
