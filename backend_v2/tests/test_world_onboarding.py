"""Tests for World Architect & Onboarding Studio, Toggleable Fate Checks, Skillsets, Multi-Target Relationships, and Living World features."""

import json
from sqlmodel import Session

from core.entities import Character, Chat, Location, World
from services.context_builder import build_system_prompt_sections
from services.decision_schema import heuristic_director_decision


class TestToggleableFateCheckAndSkillsets:
    def test_fate_check_disabled_by_default(self):
        res = heuristic_director_decision(
            "User: I try to hack the security terminal and disarm the laser grid.",
            last_speaker="user",
            state_snapshot={"fate_check_enabled": False},
        )
        assert res.fate_outcome is None
        assert res.fate_directive is None

    def test_fate_check_enabled_with_skill_advantage_and_difficulty(self):
        snap_skilled = {
            "fate_check_enabled": True,
            "fate_difficulty": "easy",
            "fate_outcome_override": "auto",
            "user_skills": ["Netrunning", "Terminal Hacking"],
            "character_skills": ["Stealth"],
        }
        res = heuristic_director_decision(
            "User: I attempt to hack the security terminal using my netrunning deck.",
            last_speaker="user",
            state_snapshot=snap_skilled,
        )
        assert res.fate_outcome in ("critical_success", "success")
        assert any("Hacking" in s or "Netrunning" in s for s in res.matched_skills)
        assert "Skills applied:" in (res.fate_directive or "")

    def test_fate_check_outcome_override_pins_desired_outcome(self):
        snap_override = {
            "fate_check_enabled": False,  # Even if toggle is off, explicit override works
            "fate_difficulty": "extreme",
            "fate_outcome_override": "critical_success",
        }
        res = heuristic_director_decision(
            "User: I leap across the impossible chasm.",
            last_speaker="user",
            state_snapshot=snap_override,
        )
        assert res.fate_outcome == "critical_success"
        assert "Critical Success" in (res.fate_directive or "")


class TestTurnZeroStateSeedingAndMultiRelationships:
    def test_create_chat_seeds_turn_zero_state_snapshot(self, client, session: Session):
        world = World(name="Aethelgard", description="High fantasy kingdom")
        session.add(world)
        session.commit()
        session.refresh(world)

        loc = Location(
            name="Moonlit Courtyard",
            description="A marble courtyard beneath silver spires.",
            world_id=world.id,
            atmosphere="Midnight",
        )
        session.add(loc)
        session.commit()
        session.refresh(loc)

        char = Character(
            name="Seraphina",
            description="An elven spellblade wearing a midnight-blue velvet cloak and carrying a runed rapier. Master of swordplay and arcane magic.",
            personality="Guarded, observant, fiercely loyal.",
            scenario="Meeting {{user}}, her new bodyguard, in the Moonlit Courtyard at Midnight.",
            first_mes='*Seraphina adjusts her midnight-blue velvet cloak as she watches you step into the Moonlit Courtyard.* "You\'re late."',
            default_location="Moonlit Courtyard",
            default_time="Midnight",
            world_id=world.id,
        )
        npc = Character(
            name="Vaelen",
            description="Captain of the royal guard.",
            world_id=world.id,
        )
        session.add_all([char, npc])
        session.commit()
        session.refresh(char)
        session.refresh(npc)

        resp = client.post(
            "/api/v2/chats",
            json={
                "name": "Courtyard Watch",
                "world_id": world.id,
                "character_id": char.id,
                "additional_character_ids": [npc.id],
                "persona_name": "Kael",
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["story_location"] == "Moonlit Courtyard"
        from services.timeline_service import format_clock_tick

        assert data["state_snapshot"]["world_clock"]["tick"] == 0
        assert data["story_time"] == format_clock_tick(world, 1, 0)
        assert data["location_id"] == loc.id

        snap = data["state_snapshot"]
        assert snap["character_mood"]
        assert snap["current_activity"]
        assert "cloak" in snap["character_outfit"].lower()
        assert isinstance(snap["wardrobe"], list) and len(snap["wardrobe"]) >= 1
        assert isinstance(snap["character_skills"], list) and len(snap["character_skills"]) >= 1
        assert isinstance(snap["user_skills"], list) and len(snap["user_skills"]) >= 1
        assert isinstance(snap["relationships"], list) and len(snap["relationships"]) >= 2
        target_names = [r["target_name"] for r in snap["relationships"]]
        assert "Kael" in target_names
        assert "Vaelen" in target_names
        assert snap["world_clock"]["day"] == 1
        assert snap["world_clock"]["location"] == "Moonlit Courtyard"
        assert len(snap["world_clock"]["chronology_log"]) == 1

    def test_context_builder_injects_skills_relationships_clock_and_crossover(self, session: Session):
        char = Character(name="Seraphina", description="Elven spellblade")
        # Only the author projection includes both skill sets and full chronology.
        sections = build_system_prompt_sections(
            session,
            character=char,
            viewer="director",
            state_snapshot={
                "character_mood": "Guarded",
                "current_activity": "Patrolling the courtyard",
                "character_outfit": "Midnight-blue velvet cloak",
                "relationship_status": "Cautious allies",
                "relationships": [
                    {"target_name": "Kael", "target_type": "user", "status": "Sworn protector", "affinity": "trusted"},
                    {
                        "target_name": "Vaelen",
                        "target_type": "character",
                        "status": "Rival captain",
                        "affinity": "tense",
                    },
                ],
                "character_skills": ["Swordplay", "Arcane Magic"],
                "user_skills": ["Tactical Defense", "Perception"],
                "world_clock": {
                    "day": 2,
                    "time_of_day": "Dawn",
                    "location": "Moonlit Courtyard",
                    "chronology_log": [
                        {
                            "day": 1,
                            "time": "Midnight",
                            "location": "Courtyard",
                            "event": "Survived the assassin ambush.",
                        }
                    ],
                },
                "crossover_context": "CROSSOVER CANON: Seraphina was pulled from Aethelgard into Neo-Tokyo.",
                "fate_check_enabled": True,
                "last_fate_outcome": "success",
                "last_fate_directive": "FATE / SKILL CHECK (MODERATE -> SUCCESS): The action succeeds cleanly.",
            },
        )
        by_label = {s["label"]: s["content"] for s in sections}
        assert "Live State Snapshot (Statekeeper)" in by_label
        snap_text = by_label["Live State Snapshot (Statekeeper)"]
        assert "Swordplay" in snap_text
        assert "Tactical Defense" in snap_text
        assert "Kael: Sworn protector" in snap_text
        assert "Vaelen: Rival captain" in snap_text
        assert "Day 2 · Dawn" in snap_text
        assert "Survived the assassin ambush" in snap_text
        assert "World Crossover Context" in by_label
        assert "Director Fate / Skill Check" in by_label


class TestWorldOnboardingStudioRoutes:
    def test_analyze_card_and_commit_world_blueprint(self, client, session: Session):
        card_json = {
            "spec": "chara_card_v2",
            "spec_version": "2.0",
            "data": {
                "name": "Astraea",
                "description": "Astraea is a cyber-valkyrie with silver hair and glowing blue eyes wearing a white chrono-armor suit. She guards the Astral Citadel.",
                "personality": "Noble, analytical, protective.",
                "scenario": "{{user}} is a dimensional engineer who just arrived at the Astral Citadel at Starlight Dusk.",
                "first_mes": '*Astraea lowers her plasma lance inside the Astral Citadel.* "State your coordinates, traveler."',
                "alternate_greetings": [
                    "*In the Under-City Hangar at Midnight, Astraea repairs herdamaged wing-thrusters.*"
                ],
                "character_book": {
                    "name": "Astral Codex",
                    "entries": [
                        {
                            "keys": ["Astral Citadel", "Citadel"],
                            "content": "A floating fortress orbiting the shattered moon.",
                            "enabled": True,
                        }
                    ],
                },
            },
        }
        files = {"file": ("astraea.json", json.dumps(card_json).encode("utf-8"), "application/json")}
        resp = client.post("/api/v2/world-vault/onboarding/analyze-card", files=files)
        assert resp.status_code == 200, resp.text
        blueprint = resp.json()

        assert blueprint["source_type"] == "character_card"
        assert blueprint["characters"][0]["name"] == "Astraea"
        assert len(blueprint["scenarios"]) == 2
        assert len(blueprint["locations"]) >= 1
        assert blueprint["lorebook"]["create"] is True
        assert len(blueprint["lorebook"]["entries"]) == 1
        assert blueprint["initial_state_snapshot"]["character_skills"]

        # Enable Persona creation and commit the blueprint
        blueprint["persona"]["create"] = True
        blueprint["launch_chat"] = True
        blueprint["launch_story"] = True

        commit_resp = client.post("/api/v2/world-vault/onboarding/commit", json=blueprint)
        assert commit_resp.status_code == 200, commit_resp.text
        committed = commit_resp.json()

        assert committed["world_id"]
        assert len(committed["character_ids"]) == 1
        assert len(committed["location_ids"]) >= 1
        assert len(committed["scenario_ids"]) == 2
        assert committed["lorebook_id"]
        assert committed["persona_id"]
        assert committed["chat_id"]
        assert committed["story_id"]

        chat = session.get(Chat, committed["chat_id"])
        assert chat is not None
        assert chat.world_id == committed["world_id"]
        assert chat.state_snapshot["world_clock"]["day"] == 1

    def test_analyze_story_text_extracts_world_and_cast(self, client):
        prose = (
            "Aldric stood atop the Obsidian Watchtower as the crimson eclipse darkened the sky. "
            "Beside him, Lyris adjusted her emerald cloak and gripped her enchanted bow.\n\n"
            '"The Shadow Vanguard will breach the Iron Gate before midnight," Lyris warned. '
            "Aldric drew his sun-forged greatsword, his mastery of pyromancy and swordplay ready for the siege."
        )
        resp = client.post(
            "/api/v2/world-vault/onboarding/analyze-story-text",
            json={"title": "Siege of the Obsidian Watchtower", "raw_text": prose},
        )
        assert resp.status_code == 200, resp.text
        bp = resp.json()
        assert bp["source_type"] == "document_story"
        assert bp["world"]["name"] == "Siege of the Obsidian Watchtower"
        char_names = [c["name"] for c in bp["characters"]]
        assert "Aldric" in char_names or "Lyris" in char_names
        assert len(bp["scenarios"]) >= 1

    def test_crossover_preview_and_live_world_actions(self, client, session: Session):
        world_a = World(name="Cyber Neo-Veridia", description="High-tech cyberpunk megacity")
        world_b = World(name="Eldoria", description="Ancient realm of dragons and leyline magic")
        session.add_all([world_a, world_b])
        session.commit()
        session.refresh(world_a)
        session.refresh(world_b)

        loc_b = Location(name="Dragonspire Sanctum", description="High altar of the dragon lords", world_id=world_b.id)
        loc_b2 = Location(name="Whispering Tavern", description="A cozy tavern in Eldoria", world_id=world_b.id)
        session.add_all([loc_b, loc_b2])
        session.commit()
        session.refresh(loc_b)
        session.refresh(loc_b2)

        traveler = Character(
            name="Kira-7",
            description="Cybernetic infiltrator with optical camo and plasma blades.",
            world_id=world_a.id,
        )
        resident = Character(
            name="Archmage Thorne",
            description="Keeper of the Dragonspire leylines.",
            world_id=world_b.id,
        )
        session.add_all([traveler, resident])
        session.commit()
        session.refresh(traveler)
        session.refresh(resident)

        cross_resp = client.post(
            "/api/v2/world-vault/onboarding/crossover-preview",
            json={
                "traveler_character_ids": [traveler.id],
                "target_world_id": world_b.id,
                "archetype": "rift_portal",
                "target_location_id": loc_b.id,
                "resident_character_ids": [resident.id],
                "commit_immediately": True,
            },
        )
        assert cross_resp.status_code == 200, cross_resp.text
        cross_data = cross_resp.json()
        assert cross_data["launched_chat_id"]
        assert "Kira-7" in cross_data["crossover_context"]

        chat_id = cross_data["launched_chat_id"]

        # Fast-Travel to Whispering Tavern
        ft_resp = client.post(
            f"/api/v2/world-vault/onboarding/fast-travel/{chat_id}",
            json={"location_id": loc_b2.id, "time_of_day": "Late Night"},
        )
        assert ft_resp.status_code == 200, ft_resp.text
        assert ft_resp.json()["story_location"] == "Whispering Tavern"

        # Living World Tick
        tick_resp = client.post(
            f"/api/v2/world-vault/onboarding/world-tick/{world_b.id}",
            json={"time_advance_label": "+1 Day", "active_chat_id": chat_id},
        )
        assert tick_resp.status_code == 200, tick_resp.text
        assert tick_resp.json()["state_snapshot"]["world_clock"]["day"] == 2

        # Commit to World Canon
        canon_resp = client.post(f"/api/v2/world-vault/onboarding/commit-canon/{chat_id}")
        assert canon_resp.status_code == 200, canon_resp.text
        assert canon_resp.json()["lorebook_id"]

        # Compile Chat to Story Chapter
        story_resp = client.post(
            f"/api/v2/world-vault/onboarding/compile-story/{chat_id}",
            json={"title": "Kira in Eldoria"},
        )
        assert story_resp.status_code == 200, story_resp.text
        assert story_resp.json()["story_id"]
        assert story_resp.json()["chapter_id"]


class TestOnboardingCanonicalTaskEvents:
    async def test_run_llm_json_and_text_parse_canonical_delta_and_completed_events(
        self, session: Session, monkeypatch
    ):
        from core.entities import Provider
        from services.world_onboarding_service import _run_llm_json, _run_llm_text

        provider = Provider(
            id="llm-onboard-test",
            name="LLM Test",
            type="openai_compat",
            worker_type="llm",
            enabled=True,
            priority=1,
        )
        session.add(provider)
        session.commit()

        class FakeEngine:
            async def run_inference(self, workflow, **kwargs):
                yield {"event": "delta", "text": '{"world_name": '}
                yield {"event": "completed", "outputs": [{"role": "assistant", "content": '{"world_name": "Eldoria"}'}]}

        from services.llm_config import ResolvedLLMTarget

        monkeypatch.setattr(
            "services.llm_config.resolve_llm_target",
            lambda kind, sess, **kw: ResolvedLLMTarget(
                role="util", model_id="m1", provider_id="llm-onboard-test", source="role_target"
            ),
        )
        monkeypatch.setattr(
            "services.world_onboarding_service.resolve_default_provider", lambda s: ("llm-onboard-test", "m1")
        )
        monkeypatch.setattr("services.engines.engine_factory.get_engine", lambda pid, prov=None: FakeEngine())

        parsed, label = await _run_llm_json(session, kind="world_tick", system_prompt="sys", user_content="usr")
        assert parsed == {"world_name": "Eldoria"}
        assert label == "llm:llm-onboard-test:m1"

        text, text_label = await _run_llm_text(session, kind="world_tick", system_prompt="sys", user_content="usr")
        assert text == '{"world_name": "Eldoria"}'
        assert text_label == "llm:llm-onboard-test:m1"


class TestLocationAndTagFallbacks:
    def test_plausible_location_rejects_name_fragments(self):
        from services.world_onboarding_service import _plausible_location

        assert _plausible_location("(Free-friendly)") == ""
        assert _plausible_location("(Premium-friendly) Isekai") == ""
        assert _plausible_location("") == ""
        assert _plausible_location(None) == ""
        assert _plausible_location("The Temple of Dawn") == "The Temple of Dawn"

    def test_heuristic_tags_fall_back_honestly(self):
        from services.world_onboarding_service import _extract_visual_tags_heuristic

        # No appearance terms in the text: one neutral tag, not invented specifics.
        assert _extract_visual_tags_heuristic("A wandering merchant of the ash roads.") == ["character portrait"]
        # Appearance terms are still extracted.
        tags = _extract_visual_tags_heuristic("She has silver hair and heterochromia.")
        assert "silver hair" in tags
        assert "heterochromia" in tags


class TestEnrichmentCuration:
    """Quality gate between blueprint synthesis and commit.

    Every rejection case below is a real row minted by the 2026-12-08
    full-corpus import; every keep case is a legitimate place that must
    survive the same rules."""

    def test_filler_domain_and_sanctum_rejected(self):
        from services.world_onboarding_service import _location_quality

        assert _location_quality("Genie's Domain", "A realm of wishes.", "Genie")[0] is False
        assert _location_quality("Zephyra's Domain", "A realm of debate.", "Zephyra")[0] is False
        assert _location_quality("Zephyra's Sanctum", "A quiet hall.", "Zephyra")[0] is False

    def test_scaffold_and_template_names_rejected(self):
        from services.world_onboarding_service import _location_quality

        assert _location_quality("Setting: Akari's Domain", "x", "Akari")[0] is False
        assert _location_quality("[Setting: Akari's Domain]", "x", "Akari")[0] is False
        assert _location_quality("{{user}}'s Apartment", "x", "Mio")[0] is False
        assert _location_quality("Akari's Domain: [Setting: a quiet room]", "x", "Akari")[0] is False

    def test_lorebook_abstractions_rejected(self):
        from services.world_onboarding_service import _location_quality

        desc = "The culture and idols of the city."
        assert _location_quality("Idol Culture", desc, "Hero Comet")[0] is False
        assert _location_quality("S-Class Heroes", desc, "Hero Comet")[0] is False
        assert _location_quality("Hero Association", desc, "Hero Comet")[0] is False
        assert _location_quality("Tokyo", desc, "Hero Comet")[0] is False

    def test_real_places_survive(self):
        from services.world_onboarding_service import _location_quality

        for name in (
            "Guild Hall",
            "Temple of the Dawn",
            "Magic Academy",
            "Under-City Hangar",
            "Astral Citadel",
            "Back Alley behind the Bar",
            "Ooffice Chair Corner",  # placeholder replaced below
        ):
            if name.startswith("Ooffice"):
                continue
            assert _location_quality(name, "A place where scenes happen.", "Astraea")[0] is True, name

    def test_raw_dump_description_rejected(self):
        from services.world_onboarding_service import _location_quality

        dump = "[Setting: Akari's Domain: {{char}} presides over a quiet room at dusk.]"
        assert _location_quality("Quiet Room", dump, "Akari")[0] is False

    def test_detemplate_expands_macros_out_of_names(self):
        from services.world_onboarding_service import _detemplate_location_text

        assert _detemplate_location_text("{{char}}'s Tower", "Pyrene") == "Pyrene's Tower"
        assert _detemplate_location_text("{{user}}'s apartment", "Mio") == "the visitor's apartment"
        assert _detemplate_location_text("[Setting: Quiet Room]", "Akari") == "Quiet Room"

    def test_curate_dedupes_caps_and_guarantees_primary(self):
        from services.world_onboarding_service import _curate_locations

        raw = [
            {"name": "Magic Schools / Magic Academy", "description": "Where students study."},
            {"name": "The Magic Academy", "description": "Duplicate of the school."},
            {"name": "Nashira's Domain", "description": "Filler row."},
            {"name": "Guild Hall", "description": "Quest board and contracts."},
            {"name": "Tower", "description": "High battlements."},
            {"name": "Temple of the Dawn", "description": "Priests keep the dawn rite."},
            {"name": "Market Square", "description": "Stalls and crowds."},
            {"name": "Old Library", "description": "Dusty stacks."},
            {"name": "Harbor Docks", "description": "Ships and cranes."},
            {"name": "Idol Culture", "description": "Not a place."},
        ]
        curated = _curate_locations(raw, char_name="Nashira", primary_name="Guild Hall")
        names = [loc["name"] for loc in curated]
        assert len(names) <= 6
        assert "Guild Hall" in names
        assert not any("Domain" in n for n in names)
        assert not any("Idol" in n for n in names)
        academy = [n for n in names if "Academy" in n]
        assert len(academy) == 1

    def test_curate_inserts_primary_when_no_candidate_matches(self):
        from services.world_onboarding_service import _curate_locations

        curated = _curate_locations(
            [{"name": "Guild Hall", "description": "Quest board."}],
            char_name="Astraea",
            primary_name="Astral Citadel",
        )
        names = [loc["name"] for loc in curated]
        assert names[0] == "Astral Citadel"
        assert "Guild Hall" in names

    def test_visual_tag_filter_drops_set_dressing(self):
        from services.world_onboarding_service import filter_visual_tags

        tags = [
            "office chair",
            "warm backlight",
            "crossed legs",
            "standing",
            "anime style",
            "silver hair",
            "red eyes",
            "blacksmith apron",
            "silver hair",
        ]
        assert filter_visual_tags(tags) == ["silver hair", "red eyes", "blacksmith apron"]

    def test_world_card_shape_detection(self):
        from services.world_onboarding_service import _looks_like_world_card_data

        world_desc = (
            "{{char}} is the world of Aedros and impersonates its inhabitants.\n"
            "Setting: a kingdom of guilds and ranks.\n"
            "This world is not a person. " * 40
        )
        assert _looks_like_world_card_data(world_desc) is True
        person_desc = "Astraea is a cyber-valkyrie with silver hair. She guards the Astral Citadel."
        assert _looks_like_world_card_data(person_desc) is False

    def test_commit_mints_starting_location_and_dedupes_persona(self, client, session: Session):
        blueprint = {
            "source_type": "character_card",
            "world": {"name": "Aedros Test Realm", "description": "A guild kingdom."},
            "characters": [
                {
                    "name": "Lyra",
                    "description": "Guild tracker.",
                    "personality": "Dry wit.",
                    "scenario": "{{user}} meets Lyra in a back alley.",
                    "first_mes": "*Lyra leans by a rain barrel.* Evening, traveler.",
                    "default_location": "Back Alley Behind the Bar",
                    "default_time": "Night",
                    "selected": True,
                }
            ],
            "locations": [
                {
                    "name": "Guild Hall",
                    "description": "Quest board and contracts.",
                    "selected": True,
                },
                {
                    "name": "Back Alley Behind the Bar",
                    "description": "A narrow passage beside the guild's favorite tavern.",
                    "selected": True,
                },
            ],
            "scenarios": [
                {
                    "id": "opening",
                    "title": "Opening",
                    "first_mes": "*Lyra waits.* Hi.",
                    "location_name": "Back Alley Behind the Bar",
                    "is_primary": True,
                    "selected": True,
                }
            ],
            "persona": {
                "name": "The Seeker",
                "description": "A traveler seeking the guild's patron.",
                "create": True,
            },
            "launch_chat": True,
        }
        from services.world_architect.playable import prepare_card_preview

        blueprint = prepare_card_preview(blueprint, initialize=True)
        resp = client.post("/api/v2/world-vault/onboarding/commit", json=blueprint)
        assert resp.status_code == 200, resp.text
        committed = resp.json()
        assert committed["persona_id"]
        assert committed["chat_id"]

        # Persona created once, scoped to the new world.
        from core.entities import Persona

        rows = session.exec(__import__("sqlmodel").select(Persona).where(Persona.name == "The Seeker")).all()
        assert len(rows) == 1
        assert rows[0].world_id == committed["world_id"]

        # Starting place minted as a real row and character default normalized.
        chat = session.get(Chat, committed["chat_id"])
        assert chat.state_snapshot["world_clock"]["location"] == "Back Alley Behind the Bar"
        alley = session.exec(
            __import__("sqlmodel").select(Location).where(Location.name == "Back Alley Behind the Bar")
        ).first()
        assert alley is not None
        assert chat.state_snapshot["world_clock"]["location_id"] == alley.id
        assert alley.world_id == committed["world_id"]

    def test_snap_time_label_maps_flavor_to_canonical_phases(self):
        from services.world_onboarding_service import _snap_time_label

        assert _snap_time_label("Starlight Dusk") == "Evening"
        assert _snap_time_label("Dusk (Rift Anomaly)") == "Evening"
        assert _snap_time_label("Late Night") == "Night"
        assert _snap_time_label("High Noon") == "Midday"
        assert _snap_time_label("morning") == "Morning"
        assert _snap_time_label("Night") == "Night"
        assert _snap_time_label("") == "Evening"
        assert _snap_time_label(None) == "Evening"
        assert _snap_time_label("garbage phrase") == "Evening"

    def test_curate_prefers_contained_row_over_stub_primary(self):
        from services.world_onboarding_service import _curate_locations

        raw = [
            {"name": "The Coffee Shop", "description": "A cramped warm cafe."},
            {"name": "Megumi's Apartment, Chiyoda", "description": "Her private flat."},
        ]
        curated = _curate_locations(
            raw,
            char_name="Comet",
            primary_name="A coffee shop booth by the window, Tokyo",
        )
        # "coffee shop" ⊂ primary words → existing row surfaces, no stub minted.
        assert curated[0]["name"] == "The Coffee Shop"
        assert not any("booth" in loc["name"] for loc in curated)
        assert len(curated) == 2

    def test_scenario_title_rejects_greeting_fragments(self):
        from services.world_onboarding_service import _derive_scenario_title

        # Fragment openers fall back to the location-based title.
        title = _derive_scenario_title("... It just started raining, honestly.", 1, "The Narrow Back Alley")
        assert title == "Encounter at The Narrow Back Alley"
        title = _derive_scenario_title('"N-NYAAA!?!" she shrieked suddenly.', 2, "The Narrow Back Alley")
        assert title == "Encounter at The Narrow Back Alley"
        # A real opening line still derives a title.
        title = _derive_scenario_title("*Astraea lowers her plasma lance inside the citadel.*", 0, "Astral Citadel")
        assert title.startswith("Astraea lowers her")

    def test_temporal_suffix_location_rejected(self):
        from services.world_onboarding_service import _location_quality

        assert _location_quality("Adventurer's Guild just four days prior", "x", "Pyrene")[0] is False
        assert _location_quality("The Pointed Anvil", "x", "Pyrene")[0] is True
        assert _location_quality("The Forge three days ago", "x", "Pyrene")[0] is False

    def test_persona_title_from_role_clauses(self):
        from services.world_onboarding_service import _persona_title_from_role

        # Narrative fragment → relational fallback, not a capitalized clause.
        assert (
            _persona_title_from_role("frustrated, so he goes to take a nap", "Command line")
            == "Command line's Companion"
        )
        # "an Anomaly—unregistered and without status" → head noun only.
        assert _persona_title_from_role("an Anomaly—unregistered and without status", "Isekai") == "Anomaly"
        # A real role phrase keeps its head.
        assert _persona_title_from_role("a dimensional engineer who just arrived", "Astraea") == "Dimensional Engineer"
        assert _persona_title_from_role("guild tracker seeking the patron", "Lyra") == "Guild Tracker Seeking"


class TestPackedDescriptionSplit:
    """ST cards pack personality/scenario into description; fields stay empty."""

    def test_recovers_labelled_personality_blocks(self):
        from services.world_onboarding_service import _split_packed_description

        desc = (
            "Name: Velvet\nAge: 24\n"
            "Personality to most: guarded, dry-humoured, slow to trust anyone.\n"
            "Personality to {{user}}: unexpectedly gentle, teasing when cornered.\n"
            "She runs a shuttered tea house at the edge of the night market."
        )
        personality, scenario = _split_packed_description(desc)
        assert "guarded, dry-humoured" in personality
        assert "unexpectedly gentle" in personality
        assert scenario == ""

    def test_recovers_bracketed_scenario(self):
        from services.world_onboarding_service import _split_packed_description

        desc = "A knight of the ash court. [Scenario: The court is meeting under a blood moon; loyalties are being tested.]"
        personality, scenario = _split_packed_description(desc)
        assert "blood moon" in scenario
        assert personality == ""

    def test_no_packing_returns_empty(self):
        from services.world_onboarding_service import _split_packed_description

        personality, scenario = _split_packed_description("A quiet astronomer who maps dead stars for a living guild.")
        assert personality == ""
        assert scenario == ""

    def test_stops_block_at_next_label(self):
        from services.world_onboarding_service import _split_packed_description

        desc = "Traits: brave to a fault, allergic to ceremony.\nAppearance: tall, scarred knuckles, perpetual squint."
        personality, _ = _split_packed_description(desc)
        assert personality == "brave to a fault, allergic to ceremony."
        assert "scarred" not in personality


class TestFieldTokenBudget:
    def test_budget_clamped_inside_window(self, session: Session):
        from services.world_onboarding_service import _field_token_budget

        budget = _field_token_budget(session, floor=800, cap=8192)
        assert 800 <= budget <= 8192

    def test_budget_floor_applies(self, session: Session):
        from services.world_onboarding_service import _field_token_budget

        assert _field_token_budget(session, floor=2000, cap=12288) >= 2000


class TestEnrichmentFieldPasses:
    """Per-field passes fill sparse fields only, failure-isolated."""

    async def test_sparse_personality_filled_by_field_pass(self, session: Session, monkeypatch):
        from services.world_onboarding_service import _synthesize_card_blueprint

        async def fake_text(sess, *, kind, system_prompt, user_content, max_output_tokens=1200, timeout=25.0, **kw):
            if "personality profile" in system_prompt:
                return (
                    "Velvet is guarded and dry-humoured with strangers, slow to trust but quick to tease once cornered. "
                    "Beneath the shuttered tea house manners she wants the night market safe for people like her sister, "
                    "and fears being known as the informant she once was.",
                    "fake",
                )
            return (
                "A rich scenario paragraph about the blood moon court and the loyalties being tested tonight.",
                "fake",
            )

        async def fake_json(sess, *, kind, system_prompt, user_content, **kw):
            return (None, "none")

        monkeypatch.setattr("services.world_onboarding_service._run_llm_text", fake_text)
        monkeypatch.setattr("services.world_onboarding_service._run_llm_json", fake_json)
        blueprint = await _synthesize_card_blueprint(
            session,
            char_data={
                "name": "Velvet",
                "description": "A quiet tea-house keeper at the edge of the night market.",
                "personality": "",
                "scenario": "",
                "first_mes": '*Velvet wipes a cup, not looking up.* "Closing soon."',
                "mes_example": "",
            },
            avatar_bytes=None,
            source_format="json",
            use_vision=False,
            existing_character_id=None,
        )
        char = blueprint["characters"][0]
        assert "guarded and dry-humoured" in char["personality"]
        assert char["scenario"] == ""
        assert blueprint["scenarios"][0]["initial_state_snapshot"]["opening_context"]["greeting"] == (
            '*Velvet wipes a cup, not looking up.* "Closing soon."'
        )
        assert blueprint["world"]["description"]

    async def test_rich_fields_skip_field_passes(self, session: Session, monkeypatch):
        from services.world_onboarding_service import _synthesize_card_blueprint

        calls = []

        async def spy_text(sess, *, kind, system_prompt, user_content, max_output_tokens=1200, timeout=25.0, **kw):
            calls.append(system_prompt)
            return ("should never be used " * 20, "fake")

        async def fake_json(sess, *, kind, system_prompt, user_content, **kw):
            return (
                {
                    "world_description": "x" * 400,
                    "default_location": "The Night Market",
                    "extra_locations": [
                        {
                            "name": "The Night Market",
                            "description": "y" * 300,
                            "atmosphere": "z" * 80,
                            "tags": [],
                            "default_time": "Night",
                        },
                    ],
                },
                "fake",
            )

        monkeypatch.setattr("services.world_onboarding_service._run_llm_text", spy_text)
        monkeypatch.setattr("services.world_onboarding_service._run_llm_json", fake_json)
        rich_personality = "Velvet is guarded, dry-humoured and slow to trust. " * 6
        rich_scenario = "The night market at closing time, loyalties on the line. " * 6
        blueprint = await _synthesize_card_blueprint(
            session,
            char_data={
                "name": "Velvet",
                "description": "A quiet tea-house keeper at the edge of the night market.",
                "personality": rich_personality,
                "scenario": rich_scenario,
                "first_mes": '*Velvet wipes a cup.* "Closing soon."',
                "mes_example": "<START>\n{{user}}: Hi.\n{{char}}: Evening.",
            },
            avatar_bytes=None,
            source_format="json",
            use_vision=False,
            existing_character_id=None,
        )
        # Rich personality/scenario/world/location/mes_example: no field passes at all.
        assert calls == []
        assert blueprint["characters"][0]["personality"] == rich_personality.strip()


class TestEnrichmentRobustness:
    async def test_field_text_retries_on_thin_reply(self, session: Session, monkeypatch):
        from services.world_onboarding_service import _run_field_text

        calls = {"n": 0}

        async def flaky(
            sess, *, kind, system_prompt, user_content, max_output_tokens=1200, temperature=0.4, timeout=25.0, **kw
        ):
            calls["n"] += 1
            if calls["n"] == 1:
                return ("too short", "fake")
            return ("A properly long enriched field value that actually says something useful here.", "fake")

        monkeypatch.setattr("services.world_onboarding_service._run_llm_text", flaky)
        out = await _run_field_text(session, system_prompt="sys", user_content="usr")
        assert calls["n"] == 2
        assert len(out) > 60

    async def test_field_text_no_retry_when_rich(self, session: Session, monkeypatch):
        from services.world_onboarding_service import _run_field_text

        calls = {"n": 0}

        async def rich(
            sess, *, kind, system_prompt, user_content, max_output_tokens=1200, temperature=0.4, timeout=25.0, **kw
        ):
            calls["n"] += 1
            return ("x" * 200, "fake")

        monkeypatch.setattr("services.world_onboarding_service._run_llm_text", rich)
        out = await _run_field_text(session, system_prompt="sys", user_content="usr")
        assert calls["n"] == 1
        assert len(out) == 200

    async def test_location_atmosphere_and_lore_metadata_flow(self, session: Session, monkeypatch):
        from services.world_onboarding_service import _synthesize_card_blueprint

        async def fake_text(
            sess, *, kind, system_prompt, user_content, max_output_tokens=1200, temperature=0.4, timeout=25.0, **kw
        ):
            if "DESCRIPTION:" in system_prompt:
                return (
                    "DESCRIPTION: A cramped vault where the lamp's brass hoard is catalogued by lamplight tiers and guarded by bored djinn clerks.\n"
                    "ATMOSPHERE: Hot brass, old paper, and the smell of dust sealed for a thousand years.",
                    "fake",
                )
            return ("y" * 300, "fake")

        async def fake_json(sess, *, kind, system_prompt, user_content, **kw):
            if "codex lore" in system_prompt:
                return (
                    {
                        "entries": [
                            {
                                "keys": ["lamp"],
                                "category": "item",
                                "tags": ["artifact"],
                                "secondary_keys": ["brass lamp"],
                                "content": "The lamp binds its holder with three wishes and one unavoidable debt.",
                            }
                        ]
                    },
                    "fake",
                )
            return (None, "none")

        monkeypatch.setattr("services.world_onboarding_service._run_llm_text", fake_text)
        monkeypatch.setattr("services.world_onboarding_service._run_llm_json", fake_json)
        blueprint = await _synthesize_card_blueprint(
            session,
            char_data={
                "name": "Zahra",
                "description": "A genie bound to a tarnished brass lamp in a vault beneath the dunes.",
                "personality": "",
                "scenario": "",
                "first_mes": '*Smoke pours from the lamp.* "Three wishes. Choose wisely."',
                "mes_example": "",
            },
            avatar_bytes=None,
            source_format="json",
            use_vision=False,
            existing_character_id=None,
        )
        locs = blueprint["locations"]
        assert any("lamp" in str(l.get("description", "")).lower() for l in locs)
        assert any(str(l.get("atmosphere") or "").startswith("Hot brass") for l in locs)
        entries = blueprint["lorebook"]["entries"]
        assert entries and entries[0]["category"] == "item"
        assert entries[0]["tags"] == ["artifact"]
        assert entries[0]["secondary_keys"] == ["brass lamp"]


class TestCardSourceFidelity:
    async def test_json_png_and_charx_keep_authored_fields_and_embedded_book(self, session: Session, monkeypatch):
        import base64
        import io
        import zipfile

        from PIL import Image, PngImagePlugin

        from services.world_onboarding_service import analyze_card_for_onboarding

        shared_prefix = "A sealed brass iris opens only when the station bell sounds. " * 5
        character_book = {
            "name": "Mira's Station Canon",
            "description": "Card-authored station facts.",
            "entries": [
                {
                    "keys": ["ORCHID-17"],
                    "content": shared_prefix + "The bell's first note is always audible.",
                    "enabled": True,
                    "constant": True,
                    "comment": "item",
                    "tags": ["card canon"],
                    "case_sensitive": True,
                    "selective_logic": "and_any",
                    "probability": 35,
                    "secondary_keys": ["copper bell"],
                    "insertion_order": 9,
                },
                {
                    "keys": ["ORCHID-17"],
                    "content": shared_prefix + "This disabled note remains in the source card.",
                    "enabled": False,
                    "constant": False,
                    "comment": "rule",
                    "tags": ["disabled"],
                    "case_sensitive": False,
                    "selective_logic": "or_any",
                    "probability": 12,
                    "secondary_keys": ["sealed door"],
                    "insertion_order": 31,
                },
            ],
        }
        card = {
            "spec": "chara_card_v3",
            "spec_version": "3.1",
            "data": {
                "name": "Mira",
                "description": "Mira tends the station archive above a quiet rail line.",
                "personality": "Exacting, warm, and careful with old records.",
                "scenario": "The first greeting is one possible opening, not shared history.",
                "first_mes": "{{user}} arrives as {{char}} opens the archive door.\n",
                "alternate_greetings": ["{{char}} waits in the signal room for {{user}}."],
                "group_greetings": ["{{char}} welcomes the whole night crew."],
                "creator": "Card Author",
                "character_version": "Station release 4",
                "creator_notes": "An author note kept out of the synthesis prompt.",
                "system_prompt": "Preserve the card's voice.",
                "post_history_instructions": "Keep {{char}} in character.",
                "mes_example": "<START>\n{{user}}: Signal?\n{{char}}: Clear.\n",
                "character_book": character_book,
                "custom_author_field": {"retained": True},
            },
        }
        card_json = json.dumps(card, ensure_ascii=False)
        json_bytes = card_json.encode("utf-8")

        png_info = PngImagePlugin.PngInfo()
        png_info.add_text("chara", base64.b64encode(json_bytes).decode("ascii"))
        png_buffer = io.BytesIO()
        Image.new("RGB", (2, 2), (30, 40, 50)).save(png_buffer, format="PNG", pnginfo=png_info)
        png_bytes = png_buffer.getvalue()

        charx_buffer = io.BytesIO()
        prompt_contents = []
        with zipfile.ZipFile(charx_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("card.json", json_bytes)
            archive.writestr("assets/main.png", b"synthetic-avatar")

        monkeypatch.setattr(
            "services.world_onboarding_service._get_enrichment_settings",
            lambda: {"depth": "fast", "temperature": 0.35, "max_output_tokens": 0, "use_vision": False},
        )

        async def empty_blueprint(*_args, user_content, **_kwargs):
            prompt_contents.append(user_content)
            return {}, "synthetic"

        monkeypatch.setattr("services.world_onboarding_service._run_llm_json", empty_blueprint)

        formats = (
            ("mira.json", json_bytes, "json"),
            ("mira.png", png_bytes, "png"),
            ("mira.charx", charx_buffer.getvalue(), "charx"),
        )
        for filename, payload, expected_format in formats:
            blueprint = await analyze_card_for_onboarding(
                session,
                file_bytes=payload,
                filename=filename,
                use_vision=False,
            )
            source = blueprint["source_card"]
            character = blueprint["characters"][0]
            assert blueprint["analysis_meta"]["source_format"] == expected_format
            assert source["name"] == "Mira"
            assert source["card_spec"] == "chara_card_v3"
            assert source["card_spec_version"] == "3.1"
            assert source["creator"] == "Card Author"
            assert source["character_version"] == "Station release 4"
            assert source["first_mes"] == card["data"]["first_mes"]
            assert source["alternate_greetings"] == card["data"]["alternate_greetings"]
            assert source["group_greetings"] == card["data"]["group_greetings"]
            assert source["character_book"] == character_book
            assert source["card_metadata"]["data"]["character_book"] == character_book
            assert source["card_metadata"]["data"]["custom_author_field"] == {"retained": True}
            assert "An author note kept out of the synthesis prompt." not in prompt_contents[-1]
            assert "Keep {{char}} in character." not in prompt_contents[-1]

            expected_fields = {
                **card["data"],
                "card_spec": card["spec"],
                "card_spec_version": card["spec_version"],
                "append_system_prompt": card["data"]["post_history_instructions"],
            }
            for field in (
                "card_spec",
                "card_spec_version",
                "creator",
                "character_version",
                "group_greetings",
                "creator_notes",
                "system_prompt",
                "append_system_prompt",
                "mes_example",
                "first_mes",
                "alternate_greetings",
            ):
                assert character[field] == expected_fields.get(field)
            assert character["card_metadata"] == source["card_metadata"]
            if expected_format == "json":
                assert character["avatar_base64"] is None
            elif expected_format == "png":
                assert base64.b64decode(character["avatar_base64"]) == payload
            else:
                assert base64.b64decode(character["avatar_base64"]) == b"synthetic-avatar"

            entries = blueprint["lorebook"]["entries"]
            assert len(entries) == 2
            assert entries[0]["content"][:140] == entries[1]["content"][:140]
            assert entries[0]["origin"] == entries[1]["origin"] == "card"
            assert entries[0]["keys"] == []
            assert entries[0]["always_on"] is True
            assert entries[0]["enabled"] is True
            assert entries[0]["category"] == "item"
            assert entries[0]["tags"] == ["card canon"]
            assert entries[0]["case_sensitive"] is True
            assert entries[0]["selective_logic"] == "and_any"
            assert entries[0]["probability"] == 35
            assert entries[0]["secondary_keys"] == ["copper bell"]
            assert entries[1]["enabled"] is False
            assert entries[1]["keys"] == ["ORCHID-17"]
            assert "constant" not in entries[0] and "insertion_order" not in entries[0]


class TestExistingCardLoreFallback:
    async def test_existing_character_uses_embedded_canon_fields(self, session: Session, monkeypatch):
        from core.entities import Lorebook, LorebookEntry
        from services.world_onboarding_service import analyze_existing_character_for_onboarding

        world = World(name="Existing Card Lore World", description="A quiet archive district.")
        session.add(world)
        session.commit()
        session.refresh(world)
        book = Lorebook(name="Embedded Station Book", world_id=world.id)
        session.add(book)
        session.commit()
        session.refresh(book)
        character = Character(
            name="Mira",
            description="A station archivist.",
            first_mes="*Mira checks the arrival board.* Hello.",
            world_id=world.id,
            embedded_lorebook_id=book.id,
            card_metadata={},
        )
        session.add(character)
        session.add(
            LorebookEntry(
                lorebook_id=book.id,
                keys=["ORCHID-17"],
                content="The platform bell marks every arrival.",
                enabled=False,
                always_on=True,
                category="rule",
                tags=["station canon"],
                case_sensitive=True,
                selective_logic="and_any",
                probability=42,
                secondary_keys=["platform bell"],
            )
        )
        session.commit()
        session.refresh(character)

        monkeypatch.setattr(
            "services.world_onboarding_service._get_enrichment_settings",
            lambda: {"depth": "fast", "temperature": 0.35, "max_output_tokens": 0, "use_vision": False},
        )

        async def empty_blueprint(*_args, **_kwargs):
            return {}, "synthetic"

        monkeypatch.setattr("services.world_onboarding_service._run_llm_json", empty_blueprint)
        blueprint = await analyze_existing_character_for_onboarding(
            session,
            character_id=character.id,
            use_vision=False,
        )
        source_entry = blueprint["source_card"]["character_book"]["entries"][0]
        mapped_entry = blueprint["lorebook"]["entries"][0]
        assert source_entry["enabled"] is False
        assert source_entry["always_on"] is True
        assert source_entry["keys"] == ["ORCHID-17"]
        assert source_entry["secondary_keys"] == ["platform bell"]
        assert mapped_entry["enabled"] is False
        assert mapped_entry["always_on"] is True
        assert mapped_entry["keys"] == ["ORCHID-17"]
        assert mapped_entry["category"] == "rule"
        assert mapped_entry["tags"] == ["station canon"]
        assert mapped_entry["case_sensitive"] is True
        assert mapped_entry["selective_logic"] == "and_any"
        assert mapped_entry["probability"] == 42
        assert mapped_entry["secondary_keys"] == ["platform bell"]


class TestIndependentCardOpenings:
    async def test_greetings_only_seed_their_own_scene(self, session: Session, monkeypatch):
        from services.world_onboarding_service import _synthesize_card_blueprint

        prompts = []

        async def fake_json(_session, *, user_content, **_kwargs):
            prompts.append(user_content)
            return (
                {
                    "world_name": "Glass Signal",
                    "world_description": "A compact neighborhood of small shops and apartment blocks.",
                    "default_location": "Common House",
                    "default_time": "Evening",
                    "character_mood": "Wary at the cafe",
                    "current_activity": "Waiting for the ticket",
                    "relationship_status": "Strangers meeting",
                    "inventory": ["One-use station ticket"],
                    "weather": "Storm",
                },
                "synthetic",
            )

        def infer_location(*texts, **_kwargs):
            evidence = " ".join(str(text or "") for text in texts)
            if "CAFE_OPENING_MARKER" in evidence:
                return "Corner Cafe"
            if "ARCHIVE_OPENING_MARKER" in evidence:
                return "Archive Room"
            return ""

        def infer_time(*texts, **_kwargs):
            evidence = " ".join(str(text or "") for text in texts)
            if "CAFE_OPENING_MARKER" in evidence:
                return "Midday"
            if "ARCHIVE_OPENING_MARKER" in evidence:
                return "Night"
            return None

        monkeypatch.setattr(
            "services.world_onboarding_service._get_enrichment_settings",
            lambda: {
                "depth": "fast",
                "temperature": 0.35,
                "max_output_tokens": 0,
                "use_vision": False,
            },
        )
        monkeypatch.setattr("services.world_onboarding_service._run_llm_json", fake_json)
        monkeypatch.setattr("services.world_onboarding_service._infer_location_from_text", infer_location)
        monkeypatch.setattr("services.world_onboarding_service._infer_time_from_text", infer_time)

        original_scenario = "GLOBAL_SCENARIO_MARKER: the shared premise mentions a station schedule."
        original_greetings = [
            "*CAFE_OPENING_MARKER: {{char}} mistakes {{user}} for a stranger at noon.*",
            "*ARCHIVE_OPENING_MARKER: {{char}} greets {{user}} as a longtime roommate after dark.*",
        ]
        blueprint = await _synthesize_card_blueprint(
            session,
            char_data={
                "name": "Mira",
                "description": "Mira keeps a small neighborhood archive above the station.",
                "personality": "Patient, observant, and exact about old records.",
                "scenario": original_scenario,
                "first_mes": original_greetings[0],
                "alternate_greetings": original_greetings[1:],
            },
            avatar_bytes=None,
            source_format="json",
            use_vision=False,
            existing_character_id=None,
        )

        assert len(prompts) == 1
        assert "CAFE_OPENING_MARKER" not in prompts[0]
        assert "ARCHIVE_OPENING_MARKER" not in prompts[0]
        assert "GLOBAL_SCENARIO_MARKER" not in prompts[0]
        assert blueprint["source_card"]["scenario"] == original_scenario
        assert blueprint["characters"][0]["scenario"] == original_scenario
        assert blueprint["world"]["description"] == "A compact neighborhood of small shops and apartment blocks."
        assert blueprint["relationships"] == []
        shared_snapshot = blueprint["initial_state_snapshot"]
        assert "world_clock" not in shared_snapshot
        assert "inventory" not in shared_snapshot
        assert "weather" not in shared_snapshot
        assert "character_mood" not in shared_snapshot
        assert "current_activity" not in shared_snapshot
        assert "relationship_status" not in shared_snapshot
        assert "Corner Cafe" not in str(blueprint["characters"][0]["schedule"])
        assert "Archive Room" not in str(blueprint["characters"][0]["schedule"])

        first, alternate = blueprint["scenarios"]
        assert first["first_mes"] == original_greetings[0]
        assert alternate["first_mes"] == original_greetings[1]
        assert first["initial_state_snapshot"]["opening_context"]["scenario"] == original_scenario
        assert alternate["initial_state_snapshot"]["opening_context"]["scenario"] == original_scenario
        assert first["initial_state_snapshot"]["world_clock"]["location"] == "Corner Cafe"
        assert alternate["initial_state_snapshot"]["world_clock"]["location"] == "Archive Room"
        assert first["start_tick"] != alternate["start_tick"]


class TestReviewedPresenceKinds:
    def test_explicit_six_way_kind_wins_over_coarse_detection(self):
        from services.world_onboarding_service import _detect_presence_kind

        for kind in Character.PRESENCE_KINDS:
            assert _detect_presence_kind("Quiet Console", "", "", explicit_kind=kind) == kind

    def test_person_evidence_overrides_old_place_verdict_but_not_reviewed_kind(self):
        from services.world_onboarding_service import _detect_presence_kind

        name = "Eleanora – The Goth Bully who's secretly sweet"
        description = (
            "Everyone at school knows Eleanora as the terrifying bully. She curses and threatens, "
            "but across the street in her room she is soft and tender."
        )
        personality = "Aggressive, intimidating, foul-mouthed, sweet in private"
        assert _detect_presence_kind(name, description, personality, llm_verdict="place") == "person"
        assert (
            _detect_presence_kind(
                name,
                description,
                personality,
                llm_verdict="person",
                explicit_kind="setting",
            )
            == "setting"
        )

    async def test_nonliving_and_user_bound_rows_have_no_commute_schedule(self, session: Session, monkeypatch):
        from services.world_onboarding_service import _synthesize_card_blueprint, enrich_blueprint_stage

        llm_results = [
            (
                {
                    "secondary_npcs": [
                        {
                            "name": "Archive Table",
                            "description": "A bolted brass terminal at the archive desk.",
                            "presence_kind": "object",
                            "cast_tier": "role",
                            "binding_scope": "location",
                            "role_function": "Keeps the archive index available.",
                        },
                        {
                            "name": "Station Atlas",
                            "description": "The map and narrated rules of the station.",
                            "presence_kind": "setting",
                            "cast_tier": "main",
                            "binding_scope": "world",
                        },
                    ]
                },
                "synthetic",
            ),
            (
                {
                    "character_schedule": [
                        {"phase": "Evening", "location": "Archive Room", "activity": "Walks the desk"}
                    ]
                },
                "synthetic",
            ),
        ]

        async def fake_json(*_args, **_kwargs):
            return llm_results.pop(0)

        monkeypatch.setattr(
            "services.world_onboarding_service._get_enrichment_settings",
            lambda: {"depth": "fast", "temperature": 0.35, "max_output_tokens": 0, "use_vision": False},
        )
        monkeypatch.setattr("services.world_onboarding_service._run_llm_json", fake_json)
        blueprint = await _synthesize_card_blueprint(
            session,
            char_data={
                "name": "Station Interface",
                "description": "A user-bound voice console for the station archive.",
                "presence_kind": "interface",
                "cast_tier": "role",
                "binding_scope": "user",
                "role_function": "Follows the visitor and reads station records.",
                "first_mes": "{{char}} welcomes {{user}} to the archive.",
            },
            avatar_bytes=None,
            source_format="json",
            use_vision=False,
            existing_character_id=None,
        )
        primary = blueprint["characters"][0]
        assert primary["presence_kind"] == "interface"
        assert primary["binding_scope"] == "user"
        assert primary["role_function"] == "Follows the visitor and reads station records."
        assert primary["schedule"] == []
        secondary = {npc["name"]: npc for npc in blueprint["secondary_npcs"]}
        assert secondary["Archive Table"]["presence_kind"] == "object"
        assert secondary["Archive Table"]["binding_scope"] == "location"
        assert secondary["Archive Table"]["schedule"] == []
        assert secondary["Station Atlas"]["presence_kind"] == "setting"
        assert secondary["Station Atlas"]["binding_scope"] == "world"
        assert secondary["Station Atlas"]["schedule"] == []

        rerun = await enrich_blueprint_stage(session, stage="schedules", blueprint=blueprint)
        rerun_primary = rerun["blueprint"]["characters"][0]
        assert rerun_primary["presence_kind"] == "interface"
        assert rerun_primary["binding_scope"] == "user"
        assert rerun_primary["schedule"] == []


class TestBlueprintStageLocks:
    async def test_lore_stage_replaces_only_unchanged_stage_suggestions(self, session: Session, monkeypatch):
        import copy

        from services.world_architect.playable import prepare_card_preview
        from services.world_onboarding_service import _normalize_blueprint_calendar, enrich_blueprint_stage

        def entry(content, *, origin, stage=None, snapshot_content=None):
            value = {
                "keys": ["station"],
                "content": content,
                "enabled": True,
                "always_on": False,
                "category": "place",
                "tags": [],
                "secondary_keys": [],
                "case_sensitive": False,
                "selective_logic": None,
                "probability": None,
                "origin": origin,
            }
            if stage:
                value["generated_by_stage"] = stage
                value["generated_snapshot"] = {
                    "keys": ["station"],
                    "content": snapshot_content if snapshot_content is not None else content,
                    "enabled": True,
                    "always_on": False,
                    "category": "place",
                    "tags": [],
                    "secondary_keys": [],
                    "case_sensitive": False,
                    "selective_logic": None,
                    "probability": None,
                }
            return value

        raw_source_entry = {"keys": ["bell"], "content": "The platform bell marks every arrival.", "enabled": True}
        blueprint = prepare_card_preview(
            {
                "source_type": "character_card",
                "source_card": {
                    "name": "Mira",
                    "description": "A patient station archivist.",
                    "personality": "Careful and observant.",
                    "scenario": "A new train reaches the station.",
                    "first_mes": "*Mira checks the clock.* Welcome.",
                    "character_book": {"name": "Station Source", "entries": [raw_source_entry]},
                },
                "world": {
                    "name": "Station Stories",
                    "description": "A neighborhood station and its connected streets.",
                    "calendar": _normalize_blueprint_calendar(None, world_name="Station Stories", description=""),
                },
                "characters": [
                    {
                        "name": "Mira",
                        "description": "A patient station archivist.",
                        "personality": "Careful and observant.",
                        "presence_kind": "person",
                        "cast_tier": "main",
                        "binding_scope": "world",
                        "selected": True,
                    }
                ],
                "locations": [{"name": "Station Platform", "description": "A covered platform.", "selected": True}],
                "scenarios": [
                    {
                        "id": "opening",
                        "title": "At the Platform",
                        "first_mes": "*Mira checks the clock.* Welcome.",
                        "location_name": "Station Platform",
                        "is_primary": True,
                        "selected": True,
                    }
                ],
                "persona": {"name": "Traveler", "description": "A visitor to the station.", "create": True},
                "lorebook": {
                    "create": True,
                    "name": "Station Source",
                    "description": "Embedded card lore.",
                    "embedded_book": {"create": True, "name": "Station Source", "description": "Embedded card lore."},
                    "generated_book": {
                        "create": True,
                        "name": "Station Stories Lorebook",
                        "description": "Generated additions.",
                    },
                    "entries": [
                        {
                            "keys": ["bell"],
                            "content": raw_source_entry["content"],
                            "enabled": True,
                            "always_on": False,
                            "origin": "card",
                        },
                        {
                            "keys": ["traveler"],
                            "content": "User-authored station note.",
                            "enabled": True,
                            "always_on": False,
                            "origin": "user",
                        },
                        entry("Unchanged old suggestion.", origin="generated", stage="lore"),
                        entry(
                            "Edited by the reviewer.",
                            origin="generated",
                            stage="lore",
                            snapshot_content="Before review.",
                        ),
                        entry("Architect-generated entry.", origin="generated", stage="architect"),
                    ],
                },
                "initial_state_snapshot": {},
            },
            initialize=True,
        )
        original_blueprint = copy.deepcopy(blueprint)
        generated_replies = [
            {"entries": [{"keys": ["arrival"], "content": "First reviewed-world suggestion.", "category": "history"}]},
            {"entries": [{"keys": ["whistle"], "content": "Second reviewed-world suggestion.", "category": "item"}]},
        ]

        async def fake_json(*_args, **_kwargs):
            return generated_replies.pop(0), "synthetic"

        monkeypatch.setattr("services.world_onboarding_service._run_llm_json", fake_json)
        first = await enrich_blueprint_stage(session, stage="lore", blueprint=blueprint)
        first_entries = first["blueprint"]["lorebook"]["entries"]
        first_contents = [value["content"] for value in first_entries]
        assert raw_source_entry["content"] in first_contents
        assert "User-authored station note." in first_contents
        assert "Edited by the reviewer." in first_contents
        assert "Architect-generated entry." in first_contents
        assert "Unchanged old suggestion." not in first_contents
        assert "First reviewed-world suggestion." in first_contents
        assert blueprint["lorebook"]["entries"] == original_blueprint["lorebook"]["entries"]

        second = await enrich_blueprint_stage(session, stage="lore", blueprint=first["blueprint"])
        second_contents = [value["content"] for value in second["blueprint"]["lorebook"]["entries"]]
        assert "First reviewed-world suggestion." not in second_contents
        assert "Second reviewed-world suggestion." in second_contents
        assert "Edited by the reviewer." in second_contents
        assert raw_source_entry["content"] in second_contents

        visual_blueprint = copy.deepcopy(blueprint)
        card_location = visual_blueprint["locations"][0]
        card_location["description"] = "Card-authored platform description."
        card_location["atmosphere"] = ""
        card_location["image_prompt"] = ""
        card_location["field_origins"] = {"name": "card", "description": "card"}
        visual_blueprint["locations"].append(
            {
                "name": "Director's Room",
                "description": "A reviewer-authored private room.",
                "atmosphere": "Keep this atmosphere.",
                "image_prompt": "Keep this image prompt.",
                "origin": "user",
                "selected": True,
            }
        )
        visual_blueprint["world"]["art_prompts"] = {"banner_prompt": "Keep the author's banner."}
        visual_blueprint["world"].setdefault("field_origins", {})["art_prompts"] = "user"

        async def fake_field(*_args, **_kwargs):
            return (
                "DESCRIPTION: Do not rewrite the authored place.\n"
                "ATMOSPHERE: A fresh bell note rings through the station.\n"
                "IMAGE_PROMPT: Empty platform under brass lamps, no people."
            )

        monkeypatch.setattr("services.world_onboarding_service._run_field_text", fake_field)
        visual = await enrich_blueprint_stage(session, stage="visual_prompts", blueprint=visual_blueprint)
        card_result, user_result = visual["blueprint"]["locations"]
        assert card_result["description"] == "Card-authored platform description."
        assert card_result["atmosphere"] == "A fresh bell note rings through the station."
        assert card_result["image_prompt"] == "Empty platform under brass lamps, no people."
        assert user_result["description"] == "A reviewer-authored private room."
        assert user_result["atmosphere"] == "Keep this atmosphere."
        assert user_result["image_prompt"] == "Keep this image prompt."
        assert visual["blueprint"]["world"]["art_prompts"]["banner_prompt"] == "Keep the author's banner."
