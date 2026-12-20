"""Tests for Living World roadmap features: defaults, companion travel, missing art,
witness-scoped asymmetry, promote-to-canon preview, suggested actions, and persona journal.
"""

from __future__ import annotations

from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlmodel import Session

from core.entities import Character, Chat, Location, Persona, Scenario, World
from services.living_world_service import apply_automatic_phase_pulse, execute_world_travel
from services.timeline_service import create_timeline, resolve_calendar
from services.updater_service import _infer_activity_from_text, _infer_default_user_skills


def test_infer_activity_skips_quoted_dialogue():
    assert _infer_activity_from_text('*"Good morning, traveler!"*') is None
    assert _infer_activity_from_text('*“Come sit by the stove.”*') is None
    assert _infer_activity_from_text("*Pours warm chamomile tea by the window.*") == "Pours warm chamomile tea by the window."


def test_infer_default_user_skills_genre_aware():
    assert _infer_default_user_skills("A cozy rainy attic conservatory romance with tea") == ["Observation", "Conversation"]
    assert _infer_default_user_skills("A dark dungeon conspiracy with sword combat") == ["Situational Awareness", "Resolve"]


def test_default_calendar_intuitive_phase_hours():
    cal = resolve_calendar(None)
    starts = {p["name"]: p["start_tick"] for p in cal["phases"]}
    assert starts == {
        "Dawn": 300,
        "Morning": 480,
        "Midday": 720,
        "Afternoon": 840,
        "Evening": 1080,
        "Night": 1260,
    }


def test_companion_aware_travel_updates_whereabouts(session: Session):
    world = World(name="Travel Test World", description="test")
    session.add(world)
    session.flush()
    loc_a = Location(world_id=world.id, name="Attic")
    loc_b = Location(world_id=world.id, name="Tea Room")
    char = Character(world_id=world.id, name="Sora", description="Botanist", presence_kind="person")
    session.add_all([loc_a, loc_b, char])
    session.flush()
    chat = Chat(
        name="Run",
        world_id=world.id,
        character_id=char.id,
        location_id=loc_a.id,
        story_location=loc_a.name,
        state_snapshot={"world_clock": {"day": 1, "tick": 600, "time_of_day": "Morning", "location": "Attic"}},
    )
    session.add(chat)
    session.flush()
    tl = create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        name="Run",
        start_location_label="Parlor",
        initial_snapshot=chat.state_snapshot,
    )
    session.commit()

    res = execute_world_travel(
        session,
        tl,
        destination_location_id=loc_b.id,
        accompany_character_ids=[char.id],
    )
    assert res["accompanied_characters"] == [{"id": char.id, "name": "Sora"}]
    session.refresh(chat)
    assert chat.state_snapshot["npc_whereabouts"]["Sora"]["location"] == "Tea Room"


def test_fill_missing_art_dry_run_counts(session: Session, client: TestClient):
    world = World(name="Artless World", description="needs art")
    session.add(world)
    session.flush()
    loc = Location(world_id=world.id, name="Courtyard")
    living = Character(world_id=world.id, name="Iris", description="Hero", presence_kind="person")
    obj = Character(world_id=world.id, name="Codex", description="System", presence_kind="interface")
    session.add_all([loc, living, obj])
    session.commit()

    resp = client.post(f"/api/v2/worlds/{world.id}/fill-missing-art", json={"dry_run": True})
    assert resp.status_code == 200
    data = resp.json()
    assert data["counts"] == {"cover": 1, "map": 1, "locations": 1, "characters": 1, "total": 4}


def test_promote_to_canon_preview_and_suggested_actions(session: Session, client: TestClient):
    world = World(name="Canon World", description="cozy romance tea")
    session.add(world)
    session.flush()
    loc_a = Location(world_id=world.id, name="Garden")
    loc_b = Location(world_id=world.id, name="Parlor")
    char = Character(world_id=world.id, name="Ren", description="Gentle host", default_location="Garden", default_time="Morning")
    scen = Scenario(world_id=world.id, name="Opening", scenario_kind="opening", is_primary=True, start_day=1, start_phase="Morning")
    session.add_all([loc_a, loc_b, char, scen])
    session.flush()
    chat = Chat(
        name="Run",
        world_id=world.id,
        character_id=char.id,
        location_id=loc_b.id,
        story_location="Parlor",
        state_snapshot={"world_clock": {"day": 2, "tick": 1080, "time_of_day": "Evening", "location": "Parlor"}},
    )
    session.add(chat)
    session.flush()
    tl = create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        name="Run",
        start_location_label="Parlor",
        initial_snapshot=chat.state_snapshot,
    )
    session.commit()

    prev = client.get(f"/api/v2/timelines/{tl.id}/promote-to-canon/preview")
    assert prev.status_code == 200
    pdata = prev.json()
    assert len(pdata["character_changes"]) == 1
    assert pdata["character_changes"][0]["location_before"] == "Garden"
    assert pdata["character_changes"][0]["location_after"] == "Parlor"

    acts = client.get(f"/api/v2/chats/{chat.id}/suggested-actions")
    assert acts.status_code == 200
    chips = acts.json()["chips"]
    assert 1 <= len(chips) <= 4


def test_persona_journal_and_cross_world_travel(session: Session, client: TestClient):
    w1 = World(name="World One", description="first")
    w2 = World(name="World Two", description="second")
    session.add_all([w1, w2])
    session.flush()
    p = Persona(world_id=w1.id, name="Kael", description="Traveler")
    ch2 = Character(world_id=w2.id, name="Lyra", description="Guide")
    session.add_all([p, ch2])
    session.commit()

    r_add = client.post(f"/api/v2/personas/{p.id}/journal", json={"note": "Saved the Brass Ledger", "world_id": w1.id})
    assert r_add.status_code == 200
    eid = r_add.json()["entry"]["id"]

    r_list = client.get(f"/api/v2/personas/{p.id}/journal")
    assert r_list.status_code == 200
    assert len(r_list.json()["entries"]) == 1

    r_travel = client.post(
        f"/api/v2/personas/{p.id}/travel-to-world",
        json={"world_id": w2.id, "travel_note": "Stepped through the mirror"},
    )
    assert r_travel.status_code == 200
    new_chat = session.get(Chat, r_travel.json()["chat_id"])
    assert new_chat is not None
    assert "Saved the Brass Ledger" in (new_chat.state_snapshot or {}).get("cross_world_journal", [])

    r_del = client.delete(f"/api/v2/personas/{p.id}/journal/{eid}")
    assert r_del.status_code == 200


def test_phase_pulse_propagates_overdue_thread_scope(session: Session):
    world = World(name="Rumor World", description="test")
    session.add(world)
    session.flush()
    char = Character(world_id=world.id, name="Mara", description="Clerk")
    session.add(char)
    session.flush()
    snap = {
        "world_clock": {"day": 1, "tick": 720, "time_of_day": "Midday", "location": "Hall"},
        "consequence_threads": [
            {"id": "missing_ink", "summary": "Stolen indigo ink", "scope": "local", "status": "active", "due_day": 1, "due_tick": 600, "witnesses": ["Mara"]},
        ],
    }
    chat = Chat(name="Run", world_id=world.id, character_id=char.id, state_snapshot=snap)
    session.add(chat)
    session.flush()
    tl = create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=chat.id,
        name="Run",
        start_location_label="Parlor",
        initial_snapshot=chat.state_snapshot,
    )
    session.commit()

    with patch("services.living_world_service.resolve_world_presence", return_value={"by_location": {}}):
        apply_automatic_phase_pulse(
            session,
            chat=chat,
            timeline=tl,
            prev_phase="Morning",
            next_phase="Midday",
            next_day=1,
            next_tick=720,
            snapshot=snap,
            location_label="Hall",
        )
    session.refresh(chat)
    thread = chat.state_snapshot["consequence_threads"][0]
    assert thread["status"] == "escalating"
    assert thread["scope"] == "faction"
