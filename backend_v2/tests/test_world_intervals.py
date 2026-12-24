"""Deterministic examples of travel, clock, custody, privacy and causal evidence."""

from copy import deepcopy

import pytest

from core.entities import Character, Location, World, WorldEdge
from core.exceptions import WorldConflict
from services import timeline_service as ts
from services.world_knowledge import visible_snapshot
from services.world_simulation import advance_scene


def courier():
    cal = ts.resolve_calendar(
        World(name="River", calendar={"events": [{"name": "Bell", "phase": "Evening", "day_interval": 1}]})
    )
    places = [Location(id="a", name="Wharf"), Location(id="b", name="Court")]
    actors = [
        Character(id="k", name="Kaoru", default_location="Wharf"),
        Character(id="o", name="Ouchi", default_location="Court"),
    ]
    road = WorldEdge(
        source_entity_type="location",
        source_entity_id="a",
        target_entity_type="location",
        target_entity_id="b",
        relation_type="connects_to",
        edge_metadata={"travel_ticks": 30, "bidirectional": False},
    )
    catalog = {"characters": {c.id: c for c in actors}, "locations": {p.id: p for p in places}, "edges": {"road": road}}
    snap = {
        "world_clock": {
            "day": 1,
            "tick": 600,
            "time_of_day": ts.phase_at_tick(cal, 600),
            "location": "Wharf",
            "location_id": "a",
        },
        "scene_character_ids": ["k"],
        "objects": [
            {"id": "w", "name": "Wafer", "holder": "character:k"},
            {"id": "window", "name": "Window", "holder": "location:a", "portable": False},
        ],
        "consequence_threads": [
            {
                "id": "exchange",
                "summary": "ORCHID-17",
                "due_day": 1,
                "due_tick": 720,
                "cause_event_id": "source:0",
                "audience": ["character:k"],
            }
        ],
        "npc_plans": [
            {
                "id": "delivery",
                "actor_id": "k",
                "target_id": "o",
                "location_id": "b",
                "goal": "Deliver wafer",
                "action": "give",
                "due_day": 1,
                "due_tick": 720,
                "object_id": "w",
                "thread_id": "exchange",
                "cause_event_id": "source:0",
            }
        ],
    }
    return snap, catalog, cal


def advance(snap, catalog, cal, ticks, ops=None, **decisions):
    return advance_scene(
        snap, catalog=catalog, calendar=cal, elapsed_ticks=ticks, operations=ops or [], decisions=decisions
    )


def test_split_advance_is_one_trip_one_delivery_and_no_rumor():
    snap, catalog, cal = courier()
    before = deepcopy(snap)
    travelling, first = advance(snap, catalog, cal, 100)
    assert snap == before
    assert travelling["npc_plans"][0]["in_transit"] == {"depart_at": 690, "arrive_at": 720}
    assert travelling["scene_character_ids"] == []
    assert first[0]["summary"] == "Kaoru leaves." and "persona" in first[0]["audience"]
    delivered, second = advance(travelling, catalog, cal, 380)
    once, effects = advance(snap, catalog, cal, 480)
    assert once == delivered
    assert [e["summary"] for e in first + second] == [e["summary"] for e in effects]
    assert delivered["objects"][0]["holder"] == "character:o"
    assert delivered["npc_plans"][0]["status"] == "completed"
    assert delivered["consequence_threads"][0]["status"] == "resolved"
    changes = [e for e in effects if any(c["field"] == "holder" for c in e["changes"])]
    assert len(changes) == 1 and changes[0]["cause_event_id"] == "source:0"
    assert "persona" not in changes[0]["audience"]
    assert "ORCHID-17" not in str(visible_snapshot(delivered, viewer="persona", catalog=catalog))
    after, more = advance(delivered, catalog, cal, 1440 * 30)
    assert after["objects"][0]["holder"] == "character:o"
    assert not any(e["kind"] == "plan" for e in more)
    assert [e["summary"] for e in more].count("Bell") == 1


@pytest.mark.parametrize(
    "barrier,status",
    [("closed", "blocked"), ("reverse", "blocked"), ("stolen", "blocked"), ("absent", "blocked"), ("late", "missed")],
)
def test_failed_appointment_escalates_exactly_once(barrier, status):
    snap, catalog, cal = courier()
    if barrier == "closed":
        snap["location_states"] = {"Court": {"status": "closed", "summary": "Flood"}}
    if barrier == "reverse":
        e = catalog["edges"]["road"]
        e.source_entity_id, e.target_entity_id = "b", "a"
    if barrier == "stolen":
        snap["objects"][0]["holder"] = "persona"
    if barrier == "absent":
        catalog["characters"]["o"].default_location = "Wharf"
    if barrier == "late":
        snap["world_clock"]["tick"] = 700
    after, events = advance(snap, catalog, cal, 420)
    assert after["npc_plans"][0]["status"] == status
    assert after["objects"][0]["holder"] == snap["objects"][0]["holder"]
    assert after["consequence_threads"][0]["status"] == "escalating"
    assert [e["cause_event_id"] for e in events if e["kind"] == "deadline"] == ["source:0"]
    _, more = advance(after, catalog, cal, 9999)
    assert not any(e["kind"] in ("plan", "deadline") for e in more)


def test_fixture_damage_and_repair_preserve_location_evidence():
    snap, catalog, cal = courier()
    snap["location_states"] = {"Wharf": {"status": "open", "summary": "Heavy fog"}}
    op = {"action": "break", "object_id": "window", "actor_id": "persona"}
    broken, effects = advance(snap, catalog, cal, 5, [op])
    assert broken["objects"][1]["condition"] == "broken"
    assert broken["location_states"]["Wharf"]["summary"] == "Heavy fog · Window: broken"
    assert effects[0]["audience"] == ["persona", "character:k"]
    with pytest.raises(WorldConflict):
        advance(snap, catalog, cal, 5, [op, {**op, "action": "take"}])
    assert "condition" not in snap["objects"][1]
    repaired, _ = advance(broken, catalog, cal, 5, [{**op, "action": "repair"}])
    assert repaired["location_states"]["Wharf"]["summary"] == "Heavy fog · Window: intact"


def test_distinct_legacy_instances_are_not_duplicated_when_reactivated():
    snap, catalog, cal = courier()
    snap["inventory"] = ["Key", "Key", "Wafer"]
    active, _ = advance(snap, catalog, cal, 0)
    assert active["inventory"] == ["Key", "Key"]
    replay, _ = advance(active, catalog, cal, 0)
    assert replay["objects"] == active["objects"]
    assert len({item["id"] for item in replay["objects"]}) == 4
    assert replay["objects"][0]["holder"] == "character:k"


def test_invalid_legacy_records_do_not_destroy_a_scene():
    snap, catalog, cal = courier()
    snap["objects"].append({"holder": "anywhere"})
    snap["npc_plans"].append({"action": "teleport"})
    recovered, _ = advance(snap, catalog, cal, 0)
    assert [o["id"] for o in recovered["objects"]] == ["w", "window"]
    assert len(recovered["placement_warnings"]) == 2
