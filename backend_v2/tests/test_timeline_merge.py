"""Tests for World-Level Git Timeline Graph and Two-Parent Merge Commits."""

from __future__ import annotations

from core.entities import Character, Location, LorebookEntry, Timeline, World
from services import timeline_service
from services.world_ownership import link_to_world


def _seed_world_and_two_timelines(client, session):
    world = World(name="Astral Reach", description="Floating archipelagos.")
    session.add(world)
    session.flush()
    char = Character(name="Seraphina", description="Sky navigator.")
    loc = Location(name="Cloud Pier", description="Mooring deck for airships.")
    link_to_world(session, char, world.id)
    link_to_world(session, loc, world.id)
    session.add(char)
    session.add(loc)
    session.commit()

    # Mainline chat
    c1 = client.post(
        "/api/v2/chats",
        json={
            "name": "Main Voyage",
            "world_id": world.id,
            "character_id": char.id,
            "location_id": loc.id,
            "story_location": loc.name,
            "start_day": 1,
            "start_tick": 480,
            "require_anchor": True,
        },
    ).json()
    tl1 = session.get(Timeline, c1["timeline_id"])
    t1_c2 = timeline_service.append_commit(
        session,
        tl1,
        kind="chat_turn",
        snapshot_after={
            "character_mood": "Focused",
            "inventory": ["Brass Compass"],
            "quests_and_goals": ["Chart the eastern rift"],
            "world_clock": {"day": 2, "tick": 600, "time_of_day": "Morning", "location": "Cloud Pier"},
        },
        clock_day=2,
        clock_tick=600,
        clock_location_id=loc.id,
        clock_location_label=loc.name,
        summary="Charted the eastern rift",
        sealed=True,
    )
    session.commit()

    # Fork a parallel branch from commit #2
    c2 = client.post(
        "/api/v2/chats",
        json={
            "name": "Side Expedition",
            "character_id": char.id,
            "fork_from_commit_id": t1_c2.id,
        },
    ).json()
    tl2 = session.get(Timeline, c2["timeline_id"])
    t2_c2 = timeline_service.append_commit(
        session,
        tl2,
        kind="chat_turn",
        snapshot_after={
            "character_mood": "Exhilarated",
            "inventory": ["Brass Compass", "Aether Crystal"],
            "quests_and_goals": ["Chart the eastern rift", "Deliver crystal to Council"],
            "world_clock": {"day": 3, "tick": 900, "time_of_day": "Afternoon", "location": "Cloud Pier"},
        },
        clock_day=3,
        clock_tick=900,
        clock_location_id=loc.id,
        clock_location_label=loc.name,
        summary="Recovered the Aether Crystal",
        sealed=True,
    )
    session.commit()
    return world, tl1, tl2, t1_c2, t2_c2


def test_world_timeline_graph_and_two_parent_merge(client, session):
    world, tl1, tl2, t1_c2, t2_c2 = _seed_world_and_two_timelines(client, session)

    # Preview merge of Side Expedition -> Main Voyage
    prev = client.post(
        f"/api/v2/timelines/{tl1.id}/merge/preview",
        json={"source_timeline_id": tl2.id, "strategy": "target_wins"},
    )
    assert prev.status_code == 200, prev.text
    pdata = prev.json()
    assert pdata["cross_world"] is False
    assert "Aether Crystal" in pdata["diff"]["added_inventory"]
    assert "Deliver crystal to Council" in pdata["diff"]["added_quests"]
    assert any(c["field"] == "character_mood" and c["resolved"] == "Focused" for c in pdata["conflicts"])

    # Execute merge with Canon Chronicle logging
    merged = client.post(
        f"/api/v2/timelines/{tl1.id}/merge",
        json={
            "source_timeline_id": tl2.id,
            "strategy": "source_wins",
            "summary": "Converged the Aether Crystal expedition back into Main Voyage",
            "record_canon": True,
        },
    )
    assert merged.status_code == 200, merged.text
    mdata = merged.json()
    assert mdata["parent_commit_ids"] == [t1_c2.id, t2_c2.id]
    assert mdata["journal_entry_id"] is not None
    entry = session.get(LorebookEntry, mdata["journal_entry_id"])
    assert entry is not None
    assert "Aether Crystal" in entry.content

    # World timeline graph returns both lanes, fork edge, and two-parent merge edge
    graph_resp = client.get(f"/api/v2/worlds/{world.id}/timeline-graph")
    assert graph_resp.status_code == 200, graph_resp.text
    graph = graph_resp.json()
    assert len(graph["timelines"]) == 2
    edge_kinds = {e["kind"] for e in graph["edges"]}
    assert "fork" in edge_kinds
    assert "merge" in edge_kinds

    # Target chat's live state_snapshot now carries the merged inventory & source_wins mood
    chat_data = client.get(f"/api/v2/chats/{tl1.chat_id}").json()
    assert "Aether Crystal" in chat_data["state_snapshot"]["inventory"]
    assert chat_data["state_snapshot"]["character_mood"] == "Exhilarated"


def test_cross_world_merge_requires_crossover_grant(client, session):
    world_a, tl_a, _, _, _ = _seed_world_and_two_timelines(client, session)
    world_b = World(name="Obsidian Deep")
    session.add(world_b)
    session.commit()

    chat_b = client.post("/api/v2/chats", json={"name": "Deep Dive", "world_id": world_b.id}).json()
    tl_b_id = chat_b["timeline_id"]

    # Without crossover grant, cross-world merge must be rejected (400)
    denied = client.post(
        f"/api/v2/timelines/{tl_a.id}/merge/preview",
        json={"source_timeline_id": tl_b_id},
    )
    assert denied.status_code == 400

    # Grant crossover -> preview succeeds with cross_world=True
    grant = client.post(
        f"/api/v2/worlds/{world_b.id}/crossovers",
        json={"target_world_id": world_a.id, "note": "Rift bridge"},
    )
    assert grant.status_code == 200, grant.text

    allowed = client.post(
        f"/api/v2/timelines/{tl_a.id}/merge/preview",
        json={"source_timeline_id": tl_b_id},
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["cross_world"] is True
