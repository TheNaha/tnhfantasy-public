"""Anti-drift contract tests for TimelineState, Living World presence, Neutrality Gate, and Dual-Character splitting."""

from __future__ import annotations

from datetime import datetime, timezone

from core.entities import Character, Location, Timeline, TimelineCommit, World
from services.decision_schema import allowed_updater_fields
from services.living_world_service import resolve_world_presence
from services.timeline_state import (
    COARSE_STATE_DOMAINS,
    effective_character_schedule,
    extract_whereabouts_map,
    legacy_gates_to_domains,
    merge_state_deltas,
    resolve_world_overlay,
)
from services.world_onboarding_service import (
    _clean_card_display_name,
    _detect_dual_character_names,
    _find_neutrality_violations,
)


def test_whereabouts_normalizes_both_string_and_dict_shapes():
    snap = {
        "npc_whereabouts": {
            "Alice": "Tavern",
            "Bob": {"location": "Library", "day": 2, "phase": "Evening", "activity": "Studying"},
            "ShipAI": {"station": "Bridge", "day": 2, "phase": "Evening"},
        }
    }
    wb = extract_whereabouts_map(snap)
    assert wb["alice"]["location"] == "Tavern"
    assert wb["bob"]["location"] == "Library"
    assert wb["bob"]["activity"] == "Studying"
    assert wb["shipai"]["location"] == "Bridge"


def test_living_world_presence_respects_dict_whereabouts_and_schedule_overrides(session):
    now = datetime.now(timezone.utc)
    world = World(name="Test Realm", description="A neutral stone city.", created_at=now, updated_at=now)
    session.add(world)
    session.commit()
    session.refresh(world)

    loc_a = Location(name="Guild Hall", world_id=world.id, created_at=now, updated_at=now)
    loc_b = Location(name="Harbor", world_id=world.id, created_at=now, updated_at=now)
    session.add(loc_a)
    session.add(loc_b)
    session.commit()
    session.refresh(loc_a)
    session.refresh(loc_b)

    char_a = Character(
        name="Mira",
        world_id=world.id,
        default_location="Guild Hall",
        schedule=[{"phase": "Morning", "location_name": "Guild Hall", "activity": "Sorting quests"}],
        created_at=now,
        updated_at=now,
    )
    char_b = Character(
        name="Kael",
        world_id=world.id,
        default_location="Guild Hall",
        schedule=[{"phase": "Morning", "location_name": "Guild Hall", "activity": "Guarding door"}],
        created_at=now,
        updated_at=now,
    )
    session.add(char_a)
    session.add(char_b)
    session.commit()
    session.refresh(char_a)
    session.refresh(char_b)

    snap = merge_state_deltas(
        {},
        {
            "npc_whereabouts": {"Mira": {"location": "Harbor", "activity": "Watching ships"}},
            "npc_schedule_overrides": {
                "Kael": [
                    {
                        "phase": "Morning",
                        "location_name": "Harbor",
                        "activity": "Patrolling docks",
                        "reason": "Reassigned",
                    }
                ]
            },
            "location_states": {"Harbor": {"status": "Storm-battered", "summary": "Pier 3 is flooded."}},
            "world_flags": [{"key": "harbor_storm", "summary": "A sudden gale closed Pier 3."}],
        },
        day=3,
        phase="Morning",
    )

    presence = resolve_world_presence(session, world.id, phase="Morning", state_snapshot=snap)
    harbor_names = {c["name"] for c in presence["by_location"][loc_b.id]}
    assert harbor_names == {"Mira", "Kael"}

    eff_sched, modified = effective_character_schedule("Kael", char_b.schedule, snap)
    assert modified is True
    assert eff_sched[0]["location_name"] == "Harbor"
    assert eff_sched[0]["overridden"] is True

    overlay = resolve_world_overlay(session, world.id, snap)
    assert overlay["locations"][loc_b.id]["live_status"] == "Storm-battered"
    assert overlay["characters"][char_b.id]["routine_modified"] is True
    assert len(overlay["world_flags"]) == 1


def test_coarse_state_domains_and_legacy_mapping():
    assert COARSE_STATE_DOMAINS == ("scene_and_time", "characters", "world_and_memory", "illustrate")
    doms = legacy_gates_to_domains({"gate_world_clock": 0.9, "gate_character_mood": 0.8, "gate_new_lore": 0.2})
    assert doms["scene_and_time"] is True
    assert doms["characters"] is True
    assert doms["world_and_memory"] is False

    allowed = allowed_updater_fields(["scene_and_time", "characters", "world_and_memory"])
    assert allowed is not None
    assert "location_states" in allowed
    assert "npc_whereabouts" in allowed
    assert "npc_schedule_overrides" in allowed
    assert "world_flags" in allowed


def test_neutrality_gate_detects_second_person_and_cast_names():
    assert (
        _find_neutrality_violations(
            "A quiet brick stairwell illuminated by afternoon sun through wire-meshed glass.",
            ["Eleanora", "Mio Aizawa"],
        )
        == []
    )

    v1 = _find_neutrality_violations(
        "The hallway where Eleanora drags you through the green door.",
        ["Eleanora"],
    )
    assert "you" in [x.lower() for x in v1]
    assert "Eleanora" in v1

    v2 = _find_neutrality_violations(
        "The studio where Fuwawa and Mococo record streams.",
        ["Fuwawa Abyssgard", "Mococo Abyssgard"],
    )
    assert "Fuwawa" in v2
    assert "Mococo" in v2

    # Private owned room allows static mention of its owner, but still blocks 'you' and other cast
    assert (
        _find_neutrality_violations(
            "Hana's compact domestic kitchen lined with aligned spice jars.",
            ["Hana", "Mochi"],
            location_name="Hana's Kitchen",
        )
        == []
    )
    v_priv = _find_neutrality_violations(
        "Hana's kitchen where she invites you for tea.",
        ["Hana", "Mochi"],
        location_name="Hana's Kitchen",
    )
    assert "you" in [x.lower() for x in v_priv]
    assert "Hana" not in v_priv


def test_dual_character_detection_and_emoji_cleaning():
    clean, _ = _clean_card_display_name("💙Fuwawa and Mococo 🩷")
    assert clean == "Fuwawa and Mococo"

    split = _detect_dual_character_names(clean, "Fuwawa Abyssgard and Mococo Abyssgard are twin sisters.")
    assert split == ["Fuwawa Abyssgard", "Mococo Abyssgard"]

    # Non-person titles must NOT split
    assert _detect_dual_character_names("Sticky Notes and Sugar", "") == []
    assert _detect_dual_character_names("The World of Brass and Smoke", "") == []
    assert _detect_dual_character_names("Eleanora", "") == []


def test_world_dashboard_endpoint_returns_active_timeline_overlay(client, session):
    now = datetime.now(timezone.utc)
    world = World(name="Overlay World", description="Neutral harbor town.", created_at=now, updated_at=now)
    session.add(world)
    session.commit()
    session.refresh(world)

    loc = Location(name="Market Square", world_id=world.id, created_at=now, updated_at=now)
    char = Character(name="Lyra", world_id=world.id, default_location="Market Square", created_at=now, updated_at=now)
    session.add(loc)
    session.add(char)
    session.commit()

    from core.entities import Chat

    chat = Chat(world_id=world.id, name="Main Run")
    session.add(chat)
    session.flush()
    tl = Timeline(
        world_id=world.id,
        chat_id=chat.id,
        name="Main Run",
        start_day=1,
        start_phase="Morning",
        created_at=now,
        updated_at=now,
    )
    session.add(tl)
    session.commit()
    session.refresh(tl)

    commit = TimelineCommit(
        timeline_id=tl.id,
        seq=1,
        kind="chat_turn",
        clock_day=4,
        clock_phase="Evening",
        snapshot_after={
            "world_clock": {"day": 4, "tick": 1140, "time_of_day": "Evening", "location": "Market Square"},
            "location_states": {"Market Square": {"status": "Festival", "summary": "Lanterns line every stall."}},
            "world_flags": [{"key": "lantern_festival", "summary": "The annual Lantern Festival began."}],
        },
        sealed_at=now,
        created_at=now,
    )
    session.add(commit)
    session.commit()
    session.refresh(commit)
    tl.head_commit_id = commit.id
    chat.timeline_id = tl.id
    session.add_all([tl, chat])
    session.commit()

    res_live = client.get(f"/api/v2/worlds/{world.id}/dashboard?timeline_id=latest")
    assert res_live.status_code == 200
    body_live = res_live.json()
    assert body_live["active_view"]["mode"] == "timeline"
    assert body_live["active_view"]["world_clock"]["day"] == 4
    assert body_live["locations"][0]["live_status"] == "Festival"
    assert len(body_live["world_flags"]) == 1

    res_canon = client.get(f"/api/v2/worlds/{world.id}/dashboard?timeline_id=canon")
    assert res_canon.status_code == 200
    body_canon = res_canon.json()
    assert body_canon["active_view"]["mode"] == "canon"
    assert body_canon["locations"][0]["live_status"] is None
    assert body_canon["world_flags"] == []
