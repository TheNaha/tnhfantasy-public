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
        assert data["story_time"] == "Midnight"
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
        sections = build_system_prompt_sections(
            session,
            character=char,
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
                }
            ],
            "scenarios": [{"title": "Opening", "first_mes": "*Lyra waits.* Hi.", "selected": True}],
            "persona": {
                "name": "The Seeker",
                "description": "A traveler seeking the guild's patron.",
                "create": True,
            },
            "launch_chat": True,
        }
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
