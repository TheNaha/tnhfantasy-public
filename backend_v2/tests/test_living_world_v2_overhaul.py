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
        assert "The hallway lights flickered" in joined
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

        async def _fake_enqueue(_session, *, chat_id, character_id, decision, job_service, pending_chain=None, branch_id=None):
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
