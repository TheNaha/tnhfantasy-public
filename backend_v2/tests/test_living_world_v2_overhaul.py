"""Contract tests for the Living World v2 overhaul.

Covers:
  - 2-axis entity model (presence_kind x cast_tier x binding_scope + role_function)
  - Relative output_dir avatar resolution (fixing World Art Studio 404s)
  - Persona placeholder guard (blocking 'Protagonist / Companion')
  - Per-world Simulation Lenses & auto-inference
  - World Ledger (consequence_threads, scene_extras, lens_state, clock_minutes_delta)
  - World Pulse off-screen simulation & POST /api/v2/timelines/{id}/pulse
  - Prompt context builder: interface_actor swap, world_role, Role Fixtures, Extras, Threads & Lenses
  - Promoting scene_extras to Tier 1 Role NPC or Tier 2 Main Cast
"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from core.entities import Character, Chat, Location, World
from services import timeline_service
from services.chat_utils import (
    infer_world_simulation_lenses,
    is_placeholder_persona_name,
    sanitize_persona_name,
)
from services.context_builder import build_system_prompt_sections, chat_context_kwargs
from services.living_world_service import resolve_world_presence, run_world_pulse
from services.timeline_state import normalize_consequence_threads, normalize_scene_extras
from services.updater_service import apply_updater_result


class TestTwoAxisEntityModel:
    def test_character_2axis_fields_round_trip_and_validate(self, client, session: Session):
        w = World(name="Aedros Test", description="Fantasy realm with guilds and ranks.")
        session.add(w)
        session.commit()

        resp = client.post(
            "/api/v2/characters",
            json={
                "name": "Watch Sergeant Rell",
                "world_id": w.id,
                "presence_kind": "person",
                "cast_tier": "role",
                "binding_scope": "location",
                "role_function": "Inspects rank sigils at North Gate.",
                "default_location": "North Gate",
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["cast_tier"] == "role"
        assert data["binding_scope"] == "location"
        assert data["role_function"] == "Inspects rank sigils at North Gate."

        bad_tier = client.patch(f"/api/v2/characters/{data['id']}", json={"cast_tier": "boss"})
        assert bad_tier.status_code in (400, 422)

        bad_scope = client.patch(f"/api/v2/characters/{data['id']}", json={"binding_scope": "galaxy"})
        assert bad_scope.status_code in (400, 422)

    def test_presence_skips_setting_pins_role_and_separates_user_bound_interface(self, session: Session):
        w = World(name="Sandbox Realm")
        session.add(w)
        session.flush()
        loc = Location(name="Market Row", world_id=w.id)
        session.add(loc)
        session.flush()

        setting_card = Character(
            name="Isekai World Bible",
            world_id=w.id,
            presence_kind="place",
            default_location="Market Row",
        )
        cmd_line = Character(
            name="Command line",
            world_id=w.id,
            presence_kind="entity",
            binding_scope="user",
            role_function="Real-life command console visible only to {{user}}.",
        )
        clerk = Character(
            name="Guild Clerk",
            world_id=w.id,
            presence_kind="person",
            cast_tier="role",
            binding_scope="location",
            role_function="Registers adventurers.",
            default_location="Market Row",
        )
        yuki = Character(
            name="Yuki",
            world_id=w.id,
            presence_kind="person",
            cast_tier="main",
            default_location="Market Row",
        )
        session.add_all([setting_card, cmd_line, clerk, yuki])
        session.commit()

        pres = resolve_world_presence(session, w.id, tick=720)
        at_market = pres["by_location"][loc.id]
        names_at_market = {c["name"] for c in at_market}

        assert "Isekai World Bible" not in names_at_market
        assert "Command line" not in names_at_market
        assert "Guild Clerk" in names_at_market
        assert "Yuki" in names_at_market
        assert len(pres["user_bound_interfaces"]) == 1
        assert pres["user_bound_interfaces"][0]["name"] == "Command line"
        clerk_card = next(c for c in at_market if c["name"] == "Guild Clerk")
        assert clerk_card["cast_tier"] == "role"
        assert clerk_card["role_function"] == "Registers adventurers."


class TestAvatarResolutionAndPersonaGuard:
    def test_resolve_output_dir_relative_avatar_no_404(self, client, session: Session, tmp_path, monkeypatch):
        import config as app_config

        rel_dir = tmp_path / "default_user" / "roleplay"
        rel_dir.mkdir(parents=True)
        img_file = rel_dir / "npc_avatar.png"
        # Minimal valid PNG header bytes
        img_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        monkeypatch.setattr(app_config.settings, "output_dir", str(tmp_path))

        w = World(name="Avatar World")
        session.add(w)
        session.flush()
        char = Character(
            name="Merchant Vosk",
            world_id=w.id,
            avatar_path="default_user/roleplay/npc_avatar.png",
        )
        session.add(char)
        session.commit()

        r = client.get(f"/api/v2/characters/{char.id}/avatar")
        assert r.status_code == 200
        detail = client.get(f"/api/v2/characters/{char.id}").json()
        assert detail["has_avatar"] is True

    def test_placeholder_persona_guard_on_chat_create(self, client, session: Session):
        assert is_placeholder_persona_name("Protagonist / Companion") is True
        assert sanitize_persona_name("Protagonist / Companion") == "Traveler"
        assert sanitize_persona_name("Naha") == "Naha"

        w = World(name="Bau Bau Lane")
        session.add(w)
        session.commit()

        resp = client.post(
            "/api/v2/chats",
            json={
                "name": "Morning Walk",
                "world_id": w.id,
                "persona_name": "Protagonist / Companion",
                "world_role": "New Neighbor on Bau Bau Lane",
                "play_mode": "live",
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["persona_name"] == "Traveler"
        assert body["world_role"] == "New Neighbor on Bau Bau Lane"
        assert body["play_mode"] == "live"


class TestSimulationLensesAndContextBuilder:
    def test_infer_simulation_lenses_for_command_line_and_fantasy(self):
        w_cmd = World(name="Real Life", description="Everyday apartment with a strange console.")
        cmd_char = Character(name="Command line", world_id=w_cmd.id, presence_kind="entity", binding_scope="user")
        lenses = infer_world_simulation_lenses(w_cmd, [cmd_char])
        assert "interface_sandbox" in lenses

        w_rpg = World(name="Aedros", description="Medieval fantasy guild ranks and dungeons.")
        lenses_rpg = infer_world_simulation_lenses(w_rpg, [])
        assert "ttrpg_mechanics" in lenses_rpg

    def test_context_builder_uses_interface_actor_and_injects_ledger(self, session: Session):
        w = World(name="Modern Sandbox", description="Real life with a hidden command console.")
        session.add(w)
        session.flush()
        loc = Location(name="Apartment", world_id=w.id)
        session.add(loc)
        session.flush()

        cmd = Character(
            name="Command line",
            world_id=w.id,
            presence_kind="entity",
            binding_scope="user",
            role_function="Executes reality commands visible only to {{user}}.",
            description="{{char}} is not a character. {{char}} is an object.",
        )
        neighbor = Character(
            name="Landlord Sato",
            world_id=w.id,
            presence_kind="person",
            cast_tier="role",
            binding_scope="location",
            role_function="Collects rent and notices strange noises.",
            default_location="Apartment",
        )
        session.add_all([cmd, neighbor])
        session.flush()

        chat = Chat(
            name="Testing Console",
            world_id=w.id,
            character_id=cmd.id,
            location_id=loc.id,
            story_location="Apartment",
            persona_name="Naha",
            world_role="Tired programmer on a day off",
            state_snapshot={
                "world_clock": {"day": 1, "tick": 600, "time_of_day": "Morning", "location": "Apartment"},
                "consequence_threads": [
                    {
                        "id": "power_flicker",
                        "summary": "The hallway lights flickered after running /spawn.",
                        "scope": "local",
                        "witnesses": ["Landlord Sato"],
                        "status": "active",
                    }
                ],
                "scene_extras": [{"name": "Delivery Courier", "role": "Courier", "vibe": "Hurried"}],
            },
        )
        session.add(chat)
        session.commit()

        kwargs = chat_context_kwargs(chat, characters=[cmd], session=session)
        kwargs.setdefault("state_snapshot", chat.state_snapshot)
        sections = build_system_prompt_sections(session, character=cmd, **kwargs)
        keys = [s["key"] for s in sections]
        joined = "\n".join(s["content"] for s in sections)

        assert "interface_actor" in keys
        assert "roleplay_default" not in keys
        assert "Tired programmer on a day off" in joined
        assert "Landlord Sato" in joined
        assert "Delivery Courier" in joined
        # A tenant's interface cannot inherit the landlord's private observation.
        assert "The hallway lights flickered" not in joined
        assert "Active World Lenses" in joined


class TestWorldLedgerPulseAndPromote:
    @pytest.mark.asyncio
    async def test_world_pulse_advances_clock_clears_extras_and_appends_commit(self, session: Session):
        w = World(name="Aedros")
        session.add(w)
        session.flush()
        loc = Location(name="Cobblestone Market Row", world_id=w.id)
        session.add(loc)
        session.flush()

        chat = Chat(
            name="Run 1",
            world_id=w.id,
            location_id=loc.id,
            story_location="Cobblestone Market Row",
            state_snapshot={
                "world_clock": {"day": 1, "tick": 720, "time_of_day": "Midday", "location": "Cobblestone Market Row"},
                "scene_extras": [{"name": "Startled Peddler", "role": "Vendor", "vibe": "Nervous"}],
                "consequence_threads": [
                    {
                        "id": "tail_rumor",
                        "summary": "Whispered rumors of an unregistered catgirl in Market Row.",
                        "visibility": "public",
                        "scope": "local",
                        "witnesses": ["Merchant Vosk"],
                        "status": "active",
                    }
                ],
            },
        )
        session.add(chat)
        session.flush()
        tl = timeline_service.create_timeline(
            session,
            world_id=w.id,
            kind="chat",
            chat_id=chat.id,
            start_day=1,
            start_tick=720,
            start_phase="Midday",
            start_location_id=loc.id,
            start_location_label=loc.name,
        )
        session.commit()

        res = await run_world_pulse(
            session,
            tl,
            minutes_elapsed=240,  # Midday -> Afternoon/Evening (phase crossing)
            reason="Resting at the square",
            use_llm=False,
        )
        assert res["minutes_elapsed"] == 240
        assert res["crossed_phase"] is True
        assert res["message_id"] is not None
        assert "Whispered rumors" in res["chronicle"]

        session.refresh(chat)
        assert chat.state_snapshot["world_clock"]["tick"] == 960
        assert chat.state_snapshot["scene_extras"] == []

    def test_promote_extra_to_role_npc_clears_scene_extras(self, client, session: Session):
        w = World(name="Promote World")
        session.add(w)
        session.flush()
        chat = Chat(
            name="Promote Chat",
            world_id=w.id,
            state_snapshot={
                "scene_extras": [{"name": "Mailman Ken", "role": "Postman", "vibe": "Bewildered"}],
            },
        )
        session.add(chat)
        session.commit()

        resp = client.post(
            f"/api/v2/worlds/{w.id}/npcs/promote",
            json={
                "name": "Mailman Ken",
                "summary": "Neighborhood mail carrier on Bau Bau Lane.",
                "default_location": "Bau Bau Lane",
                "chat_id": chat.id,
                "cast_tier": "role",
                "role_function": "Delivers mail every morning.",
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["character"]["cast_tier"] == "role"
        assert data["character"]["binding_scope"] == "location"
        assert data["character"]["role_function"] == "Delivers mail every morning."

        session.refresh(chat)
        assert chat.state_snapshot["scene_extras"] == []

    def test_updater_clock_minutes_delta_and_threads(self, session: Session):
        w = World(name="Tick World")
        session.add(w)
        session.flush()
        chat = Chat(
            name="Tick Chat",
            world_id=w.id,
            state_snapshot={
                "world_clock": {"day": 1, "tick": 720, "time_of_day": "Midday", "location": "Plaza"},
            },
        )
        session.add(chat)
        session.commit()

        raw_json = (
            '{"clock_minutes_delta": 25, '
            '"scene_extras": [{"name": "Street Sweeper", "role": "Cleaner", "vibe": "Quiet"}], '
            '"consequence_threads": [{"id": "broken_stall", "summary": "A fruit stall was overturned.", "scope": "local", "status": "active"}]}'
        )
        apply_updater_result(
            session,
            chat_id=chat.id,
            character_id=None,
            raw_text=raw_json,
            triggered_gates=["scene_and_time", "world_and_memory"],
        )
        session.refresh(chat)
        assert chat.state_snapshot["world_clock"]["tick"] == 745
        assert len(normalize_scene_extras(chat.state_snapshot)) == 1
        assert len(normalize_consequence_threads(chat.state_snapshot)) == 1

    def test_trim_word_boundary_avoids_mid_word_cut(self):
        from api.routes.world_vault.chats import _trim_word_boundary

        s = (
            "The afternoon turns warm and golden as the three of us walk down Bau Bau Lane "
            "toward the bakery and unpack moving boxes on the porch."
        )
        trimmed = _trim_word_boundary(s, 100)
        assert trimmed.endswith("…")
        assert not trimmed.endswith("and …")
        assert len(trimmed) <= 101

    def test_detect_presence_kind_keeps_superhero_person(self):
        from services.world_onboarding_service import _detect_presence_kind

        desc = (
            "AI RULES WORLD OVERVIEW you and S-Class Hero 'Comet' are childhood friends. "
            "She protects the city while hiding her exhaustion. Her cape is frayed, she smiles at him, "
            "and she secretly misses her old apartment."
        )
        assert _detect_presence_kind("S-Class Hero 'Comet'", desc, "", llm_verdict="place") == "person"

    @pytest.mark.asyncio
    async def test_update_stage_runs_fallback_when_audit_timed_out(self, session: Session, monkeypatch):
        from services.pipeline_stages import update_stage
        import services.updater_service as upd

        captured = {}

        async def _fake_enqueue(
            _session,
            *,
            chat_id,
            character_id,
            decision,
            job_service,
            pending_chain=None,
            branch_id=None,
            cutaway_mode=False,
            cutaway_character_names=None,
            cutaway_location_label=None,
        ):
            assert not cutaway_mode and not cutaway_character_names and not cutaway_location_label
            captured["chat_id"] = chat_id
            captured["should_run"] = decision.should_run_updater
            captured["gates"] = list(decision.triggered_gates)
            captured["engine"] = decision.engine_used
            return "fake-updater-job"

        monkeypatch.setattr(upd, "enqueue_state_updater_if_needed", _fake_enqueue)
        chat = Chat(name="Timeout Test", character_id="char-1")
        ctx = {
            "session": session,
            "chat": chat,
            "chat_id": "chat-1",
            "character_id": "char-1",
            "audit_decision": None,
            "job_service": object(),
            "job_meta": {},
        }
        job_id = await update_stage(ctx)
        assert job_id == "fake-updater-job"
        assert captured["should_run"] is True
        assert captured["engine"] == "fallback_no_audit"
        assert "gate_world_clock" in captured["gates"]
        assert "gate_lore_discovery" in captured["gates"]

    def test_list_characters_filters_by_world_id(self, client, session: Session):
        w1 = World(name="Orbital A")
        w2 = World(name="Orbital B")
        session.add(w1)
        session.add(w2)
        session.flush()
        session.add(Character(name="Judge A", world_id=w1.id))
        session.add(Character(name="Clerk B", world_id=w2.id))
        session.commit()

        all_resp = client.get("/api/v2/characters")
        assert all_resp.status_code == 200
        assert len(all_resp.json()) >= 2

        filt_resp = client.get(f"/api/v2/characters?world_id={w1.id}")
        assert filt_resp.status_code == 200
        names = [c["name"] for c in filt_resp.json()]
        assert names == ["Judge A"]

    def test_chat_model_returns_none_when_unpinned(self, session: Session):
        from services.pipeline_stages import _chat_model

        chat = Chat(name="Unpinned")
        assert _chat_model("narrator", chat, session) is None
        chat.llm_model = "my-custom-model"
        assert _chat_model("narrator", chat, session) == "my-custom-model"

    def test_updater_auto_creates_canon_lorebook_for_new_lore(self, session: Session):
        w = World(name="Loreless World")
        session.add(w)
        session.flush()
        chat = Chat(
            name="Loreless Chat",
            world_id=w.id,
            state_snapshot={
                "world_clock": {"day": 1, "tick": 720, "time_of_day": "Afternoon", "location": "Chamber 09"},
            },
        )
        session.add(chat)
        session.commit()

        raw_json = (
            '{"new_lore": [{"keys": ["Article 7"], "category": "lore", '
            '"content": "Article 7 liens halve habitat oxygen rations."}]}'
        )
        res = apply_updater_result(
            session,
            chat_id=chat.id,
            character_id=None,
            raw_text=raw_json,
            triggered_gates=["gate_lore_discovery"],
        )
        assert res["lore_created"] == 1
        session.refresh(chat)
        assert chat.active_lorebook_ids

    def test_updater_does_not_emit_redundant_same_phase_time_update(self, session: Session):
        w = World(name="Phase World")
        session.add(w)
        session.flush()
        chat = Chat(
            name="Phase Chat",
            world_id=w.id,
            story_time="1st day · 12:00 · Afternoon",
            state_snapshot={
                "world_clock": {"day": 1, "tick": 720, "time_of_day": "Afternoon", "location": "Chamber 09"},
            },
        )
        session.add(chat)
        session.commit()

        res = apply_updater_result(
            session,
            chat_id=chat.id,
            character_id=None,
            raw_text='{"clock_minutes_delta": 10}',
            triggered_gates=["gate_world_clock"],
        )
        assert "time" not in (res.get("world_updates") or {})

    def test_infer_outfit_does_not_slice_at_64_chars(self):
        from services.updater_service import _infer_outfit_from_text

        text = "wearing a slate-black orbital magistrate robe trimmed in cracked gold foil."
        assert _infer_outfit_from_text(text) == "a slate-black orbital magistrate robe trimmed in cracked gold foil"

    @pytest.mark.asyncio
    async def test_world_pulse_chronology_avoids_mid_word_and_double_punct(self, session: Session):
        from services.living_world_service import run_world_pulse

        w = World(name="Chrono World")
        session.add(w)
        session.flush()
        chat = Chat(
            name="Chrono Run",
            world_id=w.id,
            story_location="Chamber 09 (Courtroom)",
            state_snapshot={
                "world_clock": {
                    "day": 1,
                    "tick": 720,
                    "time_of_day": "Afternoon",
                    "location": "Chamber 09 (Courtroom)",
                },
            },
        )
        session.add(chat)
        session.flush()
        tl = timeline_service.create_timeline(
            session,
            world_id=w.id,
            kind="chat",
            chat_id=chat.id,
            start_day=1,
            start_tick=720,
            start_phase="Afternoon",
        )
        session.commit()

        long_reason = (
            "Advocate Kai ducks out of Chamber 09 side maintenance hatch into Docking Airlock B, "
            "bribes Sweeper Unit B-4 with coolant paste, and asks about the locker…"
        )
        res = await run_world_pulse(session, tl, minutes_elapsed=30, reason=long_reason, use_llm=False)
        assert "…." not in res["chronicle"]
        session.refresh(chat)
        ev = chat.state_snapshot["world_clock"]["chronology_log"][-1]["event"]
        assert len(ev) <= 221
        assert ev.endswith("…") or ev.endswith(".")

    @pytest.mark.asyncio
    async def test_consequence_thread_deadline_auto_escalates_on_world_pulse(self, session: Session):
        from services.living_world_service import run_world_pulse
        from services.timeline_state import normalize_consequence_threads, thread_deadline_status

        w = World(name="Deadline World")
        session.add(w)
        session.flush()
        chat = Chat(
            name="Deadline Run",
            world_id=w.id,
            story_location="Chamber 09",
            state_snapshot={
                "world_clock": {"day": 14, "tick": 720, "time_of_day": "Afternoon", "location": "Chamber 09"},
                "consequence_threads": [
                    {
                        "id": "oxygen_lien",
                        "summary": "Client's oxygen lien doubles when the recess gavel falls.",
                        "scope": "faction",
                        "status": "active",
                        "due_day": 14,
                        "due_tick": 750,
                        "deadline_label": "Lien doubles",
                    }
                ],
            },
        )
        session.add(chat)
        session.flush()
        tl = timeline_service.create_timeline(
            session,
            world_id=w.id,
            kind="chat",
            chat_id=chat.id,
            start_day=14,
            start_tick=720,
            start_phase="Afternoon",
        )
        session.commit()

        before = normalize_consequence_threads(chat.state_snapshot)[0]
        assert before["due_day"] == 14 and before["due_tick"] == 750
        st_before = thread_deadline_status(before, current_day=14, current_tick=720, ticks_per_day=1440)
        assert st_before == {"due_day": 14, "due_tick": 750, "remaining_minutes": 30, "overdue": False}

        await run_world_pulse(session, tl, minutes_elapsed=45, reason="Recess expires", use_llm=False)
        session.refresh(chat)
        after = normalize_consequence_threads(chat.state_snapshot)[0]
        assert after["status"] == "escalating"
        assert after["due_day"] == 14 and after["due_tick"] == 750

    @pytest.mark.asyncio
    async def test_world_pulse_only_judges_ambiguous_plans_once(self, session, monkeypatch):
        from services import world_onboarding_service as onboarding
        from services.living_world_service import run_world_pulse
        from core.entities import Chat, Character, Location, World

        calls = []

        async def judge(*args, **kwargs):
            calls.append(kwargs)
            return {
                "operations": [],
                "risk": 0.0,
                "difficulty": 1,
                "conflicts": [],
                "plan_results": [{"id": f"p{i}", "outcome": "completed"} for i in range(3)],
            }, "synthetic"

        monkeypatch.setattr(onboarding, "_run_llm_json", judge)
        world = World(name="Quiet court")
        session.add(world)
        session.flush()
        place = Location(name="Court", world_id=world.id)
        actor = Character(world_id=world.id, name="Clerk", default_location=place.name)
        chat = Chat(name="Trial", world_id=world.id)
        session.add_all([place, actor, chat])
        session.flush()
        plans = [
            {
                "id": f"p{i}",
                "actor_id": actor.id,
                "location_id": place.id,
                "goal": "Contest the charge",
                "action": "attempt",
                "status": "pending",
                "due_day": 1,
                "due_tick": 720 + i,
            }
            for i in range(3)
        ]
        tl = timeline_service.create_timeline(
            session,
            world_id=world.id,
            kind="chat",
            chat_id=chat.id,
            start_tick=600,
            start_location_id=place.id,
            initial_snapshot={"npc_plans": plans, "world_clock": {"day": 1, "tick": 600}},
        )
        session.commit()
        await run_world_pulse(session, tl, minutes_elapsed=30, use_llm=True)
        assert not calls
        await run_world_pulse(session, tl, minutes_elapsed=120, use_llm=True)
        assert len(calls) == 1 and calls[0]["kind"] == "state_updater"
        session.refresh(chat)
        assert [p["status"] for p in chat.state_snapshot["npc_plans"]] == ["completed"] * 3
        await run_world_pulse(session, tl, minutes_elapsed=120, use_llm=True)
        assert len(calls) == 1
