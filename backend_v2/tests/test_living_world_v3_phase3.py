"""Tests for Living World v3 Phase 3: automatic phase-crossing pulses,
relationship arc normalization, TTRPG resources, and timeline-scoped presence API.
"""

from __future__ import annotations

from sqlmodel import Session, select

from core.entities import Character, Chat, Location, Message, TimelineCommit, World
from services import timeline_service
from services.living_world_service import apply_automatic_phase_pulse
from services.timeline_state import normalize_relationship_arcs, normalize_ttrpg_resources


def test_apply_automatic_phase_pulse_escalates_overdue_and_logs_movement(session: Session):
    w = World(name="Pulse Test", description="A medieval city.")
    session.add(w)
    session.flush()
    loc_a = Location(name="Market Row", world_id=w.id)
    loc_b = Location(name="Guildhall", world_id=w.id)
    session.add_all([loc_a, loc_b])
    session.flush()

    npc = Character(
        name="Yuki",
        world_id=w.id,
        presence_kind="person",
        cast_tier="main",
        schedule=[
            {"phase": "Morning", "location_id": loc_a.id, "activity": "Buying bread"},
            {"phase": "Midday", "location_id": loc_b.id, "activity": "Checking quests"},
        ],
    )
    bystander = Character(
        name="Sora",
        world_id=w.id,
        presence_kind="person",
        cast_tier="main",
        schedule=[
            {"phase": "Morning", "location_id": loc_a.id, "activity": "Sweeping stalls"},
            {"phase": "Midday", "location_id": loc_b.id, "activity": "Checking quests"},
        ],
    )
    session.add_all([npc, bystander])
    session.flush()

    snap = {
        "world_clock": {"day": 1, "tick": 480, "time_of_day": "Midday", "location": "Market Row"},
        "consequence_threads": [
            {
                "id": "guild_dues",
                "summary": "Guild registration fee due before midday.",
                "status": "active",
                "due_day": 1,
                "due_tick": 420,
                "deadline_label": "Guild registration deadline",
            }
        ],
    }
    chat = Chat(
        name="Pulse Run",
        world_id=w.id,
        character_id=npc.id,
        location_id=loc_a.id,
        state_snapshot=snap,
    )
    session.add(chat)
    session.flush()

    tl = timeline_service.create_timeline(session, world_id=w.id, kind="chat", chat_id=chat.id, name="Run")
    chat.timeline_id = tl.id
    session.add(chat)
    session.commit()

    res = apply_automatic_phase_pulse(
        session,
        chat=chat,
        timeline=tl,
        prev_phase="Morning",
        next_phase="Midday",
        next_day=1,
        next_tick=480,
        snapshot=snap,
        location_label="Market Row",
    )
    session.commit()

    assert res["escalated_count"] == 1
    assert not any("Yuki" in line for line in res["moved_npcs"])
    assert any("Sora moved to Guildhall" in line for line in res["moved_npcs"])
    assert "Guild registration deadline" in res["chronicle"]

    msg = session.get(Message, res["message_id"])
    assert msg is not None
    assert msg.message_metadata.get("entry_mode") == "world_pulse"
    assert msg.message_metadata.get("auto_phase_crossing") is True

    commit = session.exec(
        select(TimelineCommit).where(TimelineCommit.id == res["commit_id"])
    ).first()
    assert commit is not None
    assert commit.kind == "world_pulse"
    assert commit.sealed_at is not None

    threads = (chat.state_snapshot or {}).get("consequence_threads") or []
    assert threads[0]["status"] == "escalating"


def test_relationship_arcs_and_ttrpg_resources_normalize_and_clamp():
    snap = {
        "relationships": [
            {
                "name": "Yuki",
                "target_type": "character",
                "stage": "Confidant",
                "trust": 120,
                "affection": 74,
                "tension": -5,
                "impression": "Relies on you in unfamiliar streets.",
                "last_shift_reason": "Backed her up at the guild desk.",
            }
        ],
        "lens_state": {
            "ttrpg_mechanics": {
                "currency": 45,
                "currency_name": "silver",
                "rank": "E-Rank",
                "conditions": ["Tired", "  "],
                "stats": {"STR": 10},
            }
        },
    }
    arcs = normalize_relationship_arcs(snap)
    assert len(arcs) == 1
    assert arcs[0]["name"] == "Yuki"
    assert arcs[0]["stage"] == "Confidant"
    assert arcs[0]["trust"] == 100
    assert arcs[0]["affection"] == 74
    assert arcs[0]["tension"] == 0

    res = normalize_ttrpg_resources(snap)
    assert res["currency"] == 45
    assert res["currency_name"] == "silver"
    assert res["rank"] == "E-Rank"
    assert res["conditions"] == ["Tired"]


def test_presence_endpoint_applies_timeline_whereabouts_override(client, session: Session):
    w = World(name="Presence TL Test")
    session.add(w)
    session.flush()
    loc_a = Location(name="Inn", world_id=w.id)
    loc_b = Location(name="Docks", world_id=w.id)
    session.add_all([loc_a, loc_b])
    session.flush()

    npc = Character(
        name="Mira",
        world_id=w.id,
        presence_kind="person",
        cast_tier="main",
        schedule=[{"phase": "Midday", "location_id": loc_a.id, "activity": "Resting"}],
    )
    session.add(npc)
    session.flush()

    chat = Chat(
        name="Mira Run",
        world_id=w.id,
        character_id=npc.id,
        location_id=loc_a.id,
        state_snapshot={
            "world_clock": {"day": 1, "tick": 720, "time_of_day": "Midday", "location": "Docks"},
            "npc_whereabouts": {"Mira": {"location": "Docks", "activity": "Watching the ferry"}},
        },
    )
    session.add(chat)
    session.flush()
    tl = timeline_service.create_timeline(session, world_id=w.id, kind="chat", chat_id=chat.id, name="Run")
    chat.timeline_id = tl.id
    session.add(chat)
    session.commit()

    # Without timeline_id: Canon schedule says Inn
    canon_resp = client.get(f"/api/v2/worlds/{w.id}/presence?tick=720")
    assert canon_resp.status_code == 200
    canon_ids_at_docks = [r["character_id"] for r in canon_resp.json()["by_location"].get(loc_b.id, [])]
    assert npc.id not in canon_ids_at_docks

    # With timeline_id: Live override puts Mira at Docks
    tl_resp = client.get(f"/api/v2/worlds/{w.id}/presence?timeline_id={tl.id}")
    assert tl_resp.status_code == 200
    tl_ids_at_docks = [r["character_id"] for r in tl_resp.json()["by_location"].get(loc_b.id, [])]
    assert npc.id in tl_ids_at_docks
