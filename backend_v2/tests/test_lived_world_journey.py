"""Cross-route, synthetic living-world scenarios. Never use the application database."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, inspect, text

from core.entities import TimelineCommit
from infrastructure.migrations.steps import _migration_141_living_worlds


@pytest.fixture(params=["sqlite", "postgresql"])
def journey_engine(request, engine):
    if request.param == "sqlite":
        yield engine
        return
    url = os.getenv("PGVECTOR_TEST_URL")
    if not url:
        pytest.skip("PostgreSQL proof needs a disposable PGVECTOR_TEST_URL")
    db = create_engine(url)
    assert db.dialect.name == "postgresql"
    try:
        yield db
    finally:
        db.dispose()


def test_catalog_upgrade_keeps_old_moments(journey_engine):

    pg = journey_engine.dialect.name == "postgresql"
    # The normal SQLite fixture is already a fresh installation.
    db = journey_engine if pg else create_engine("sqlite://")
    with db.connect() as conn:
        tx = conn.begin()
        try:
            if pg:
                schema = "journey_" + uuid.uuid4().hex
                conn.execute(text(f'CREATE SCHEMA "{schema}"'))
                conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(text("CREATE TABLE worlds(id VARCHAR PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE timelines(id VARCHAR PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE timeline_commits(id VARCHAR PRIMARY KEY, snapshot_after TEXT)"))
            conn.execute(text("CREATE TABLE timeline_episodes(id VARCHAR PRIMARY KEY)"))
            conn.execute(text("INSERT INTO timelines VALUES ('original')"))
            conn.execute(text("INSERT INTO timeline_commits VALUES ('anchor', 'unchanged')"))
            for _ in range(2):
                _migration_141_living_worlds(conn)
            assert conn.execute(text("SELECT play_version, last_played_at FROM timelines")).one() == (0, None)
            assert conn.execute(text("SELECT snapshot_after, world_events FROM timeline_commits")).one() == (
                "unchanged",
                None,
            )
            assert "audience" in {c["name"] for c in inspect(conn).get_columns("timeline_episodes")}
            assert inspect(conn).get_foreign_keys("world_enrichments")[0]["options"]["ondelete"] == "CASCADE"
            assert (
                conn.execute(
                    TimelineCommit.__table__.select().with_only_columns(TimelineCommit.world_events)
                ).scalar_one()
                == []
            )
        finally:
            tx.rollback()


def test_competing_tick_claims(journey_engine, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlmodel import Session, SQLModel
    from core.entities import Timeline, World
    from core.exceptions import WorldConflict
    from services.timeline_service import claim_moment

    pg = journey_engine.dialect.name == "postgresql"
    # A private file rather than StaticPool: contenders must use separate connections.
    db = journey_engine if pg else create_engine(f"sqlite:///{tmp_path}/race.db")
    if pg:
        from pg_setup import create_all_locked

        with db.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        create_all_locked(db)
    else:
        SQLModel.metadata.create_all(db)
    with Session(db) as tx:
        w = World(name="Concurrent test")
        tx.add(w)
        tx.flush()
        tl = Timeline(world_id=w.id, name="Concurrent test")
        tx.add(tl)
        timeline_id, wid = tl.id, w.id
        tx.commit()
    gate = Barrier(2, timeout=10)

    def compete():
        with Session(db) as tx:
            tl = tx.get(Timeline, timeline_id)
            version = tl.play_version
            gate.wait()
            try:
                claim_moment(tx, tl, play_version=version, head_commit_id=None)
                tx.commit()
                return True
            except WorldConflict:
                tx.rollback()
                return False

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(compete) for _ in range(2)]
            assert sorted(job.result() for job in jobs) == [False, True]
        with Session(db) as tx:
            assert tx.get(Timeline, timeline_id).play_version == 1
    finally:
        with db.begin() as conn:
            conn.execute(text("DELETE FROM timelines WHERE id=:id"), {"id": timeline_id})
            conn.execute(text("DELETE FROM worlds WHERE id=:id"), {"id": wid})


def test_living_worlds_fresh_install(engine):
    with engine.begin() as conn:
        for _ in range(2):
            _migration_141_living_worlds(conn)
        assert inspect(conn).get_unique_constraints("world_enrichments")[0]["column_names"] == ["world_id", "version"]


def test_world_conflict_preserves_review_detail():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.error_handlers import register_exception_handlers
    from core.exceptions import WorldConflict

    app = FastAPI()
    register_exception_handlers(app)

    @app.post("/check")
    def check():
        raise WorldConflict("Not held", field="draft", details={"holder": "persona"})

    response = TestClient(app).post("/check")
    assert response.status_code == 409
    assert response.json() == {
        "error": "Not held",
        "code": "WORLD_CONFLICT",
        "field": "draft",
        "details": {"holder": "persona"},
    }


def test_intentional_resume_and_exact_owner_restore(client, session):
    from datetime import datetime, timezone
    from core.entities import Chat, Story, World, Location
    from services import timeline_service as ts

    world = World(name="Parallel lives")
    session.add(world)
    session.flush()
    pier = Location(world_id=world.id, name="Pier")
    session.add(pier)
    session.flush()
    a, b = (Chat(name=name, world_id=world.id) for name in ("Main", "Preview"))
    shared = Story(world_id=world.id, title="Book")
    session.add_all([a, b, shared])
    session.flush()
    first = {"world_clock": {"day": 4, "tick": 0, "location": pier.name, "location_id": pier.id}, "inventory": []}
    at = ts.create_timeline(session, world_id=world.id, chat_id=a.id, name=a.name, kind="chat", initial_snapshot=first)
    bt = ts.create_timeline(session, world_id=world.id, chat_id=b.id, name=b.name, kind="chat")
    at.story_id, shared.timeline_id = shared.id, at.id
    ts.stamp_play(at, at=datetime(2025, 1, 1, tzinfo=timezone.utc))
    genesis = at.head_commit_id
    ts.append_commit(
        session,
        at,
        kind="chat_turn",
        sealed=True,
        snapshot_after={"world_clock": {"day": 5, "tick": 300, "location": "Uncharted vault"}, "inventory": ["wafer"]},
    )
    bt.updated_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    session.commit()
    api = f"/api/v2/worlds/{world.id}"
    assert client.get(f"{api}/dashboard?timeline_id={bt.id}").json()["active_view"]["chat_id"] == b.id
    row = next(w for w in client.get("/api/v2/worlds").json() if w["id"] == world.id)
    assert row["resume"]["chat_id"] == a.id and row["resume"]["day"] == 5
    assert client.get(f"{api}/dashboard").json()["active_view"]["timeline_id"] == at.id
    assert client.get(f"{api}/dashboard?timeline_id=missing").status_code == 404
    rewind = client.post(f"/api/v2/timelines/{at.id}/rewind", json={"commit_id": genesis})
    assert rewind.status_code == 200, rewind.text
    session.expire_all()
    assert a.location_id == pier.id and a.story_location == pier.name
    assert a.state_snapshot["inventory"] == shared.state_snapshot["inventory"] == []
    assert shared.location_ids[0] == pier.id
    assert shared.state_snapshot["world_clock"]["tick"] == 0
    assert ts.resolve_moment(session, at)["rewound"]
    assert client.get(f"{api}/dashboard").json()["active_view"]["world_clock"]["day"] == 4


@pytest.mark.parametrize("field", ["review", "clock", "routes", "holders", "plans", "cast"])
def test_repairable_readiness_issues(client, mira_draft, field):
    opening = mira_draft["scenarios"][1]
    seed = opening["initial_state_snapshot"]
    if field == "review":
        mira_draft["scenarios"][0]["is_primary"] = True
    if field == "clock":
        opening["start_tick"] = 1000
    if field == "routes":
        mira_draft["location_connections"][0]["from_ref"] = "missing"
    if field == "holders":
        seed["inventory"] = ["Chessboard"]
    if field == "plans":
        seed["npc_plans"][0]["actor_id"] = "missing"
    if field == "cast":
        opening["cast_refs"] = ["cast:0", "cast:0"]
    review = client.post("/api/v2/world-vault/onboarding/review-card", json=mira_draft)
    assert not review.json()["ready"]
    assert any(i["level"] == "error" and i["path"] for i in review.json()["issues"])


def test_multipart_card_to_independent_lives(client, session, monkeypatch):
    import json
    from unittest.mock import AsyncMock
    from sqlmodel import select
    from core.entities import Character, Chat, LorebookEntry, Message, Scenario, World
    from services import world_onboarding_service as onboarding
    from services.world_architect import architect_engine
    from services.context_builder import build_context

    greeting = "You are a stranger at the café. You have a coupon marked FIRST_ONLY."
    second = "Home at last, {{user}}. Your roommate Mira has already set up the chessboard."
    book = {
        "name": "Rules",
        "entries": [
            {
                "keys": ["window"],
                "content": "Draft notes",
                "enabled": False,
                "case_sensitive": True,
                "secondary_keys": ["rain"],
                "probability": 40,
                "selective_logic": "and_any",
                "tags": ["draft"],
            },
            {"keys": ["rule"], "constant": True, "content": "No magic here."},
            *[{"keys": [str(i)], "content": "x" * 140 + str(i)} for i in range(52)],
        ],
    }
    card = {
        "spec": "chara_card_v2",
        "spec_version": "2.0",
        "data": {
            "name": "Mira",
            "creator": "A. Writer",
            "character_version": "v7",
            "description": "Mira plays chess in her apartment.",
            "personality": "Dry wit.",
            "scenario": "A casual afternoon.",
            "first_mes": greeting,
            "alternate_greetings": [second],
            "extensions": {"mira_source": {"keep": True}},
            "character_book": book,
        },
    }
    mock = AsyncMock(
        return_value=(
            {
                "world_name": "The Flat",
                "presence_kind": "person",
                "locations": [
                    {"name": "Apartment", "description": "The familiar, small apartment above the station."},
                    {"name": "Café", "description": "A corner café with copper-framed windows."},
                ],
            },
            "fake",
        )
    )
    monkeypatch.setattr(onboarding, "_run_llm_json", mock)
    monkeypatch.setattr(onboarding, "_run_field_text", AsyncMock(return_value=""))
    monkeypatch.setattr(onboarding, "_run_llm_text", AsyncMock(return_value=""))
    monkeypatch.setattr(onboarding, "_analyze_avatar_with_vision", AsyncMock(return_value=({}, False)))
    monkeypatch.setattr(architect_engine, "run_structured_json", AsyncMock(return_value=None))
    monkeypatch.setattr(
        onboarding, "_get_enrichment_settings", lambda: {"depth": "fast", "use_vision": False, "temperature": 0.2}
    )
    base = "/api/v2/world-vault/onboarding/"
    upload = client.post(
        base + "analyze-card", files={"file": ("mira.json", json.dumps(card).encode(), "application/json")}
    )
    assert upload.status_code == 200, upload.text
    bp = upload.json()
    assert not session.exec(select(Character)).all()
    assert not session.exec(select(World).where(World.name == "The Flat")).all()
    assert bp["source_card"]["personality"] == "Dry wit."
    assert bp["source_card"]["character_book"] == book
    assert bp["scenarios"][1]["first_mes"] == second
    assert len(bp["lorebook"]["entries"]) == 54
    bp["lorebook"]["entries"].append({"origin": "generated", "content": "An evening chess club.", "keys": ["club"]})
    bp["persona"].update(name="Lynn", create=True)
    bp["world"]["calendar"] = {
        "hours_per_day": 20,
        "minutes_per_hour": 50,
        "phases": [{"name": "Early", "start_tick": 0}, {"name": "Late", "start_tick": 500}],
    }
    bp["characters"][0]["schedule"] = []
    place_ref = bp["locations"][0]["ref"]
    bp["locations"][0]["name"] = "Apartment"
    bp["locations"] = bp["locations"][:1]
    bp["location_connections"] = []
    for i, sc in enumerate(bp["scenarios"]):
        sc.update(
            location_ref=place_ref,
            is_primary=i == 1,
            start_phase="Early",
            start_day=2,
            start_tick=i * 73,
            cast_refs=[bp["characters"][0]["ref"]],
        )
    bp["launch_chat"] = bp["interactive_launch"] = True
    response = client.post(base + "commit", json=bp)
    assert response.status_code == 200, response.text
    saved = response.json()
    actor = session.get(Character, saved["character_ids"][0])
    assert actor.creator == "A. Writer" and actor.character_version == "v7"
    assert actor.card_metadata["data"]["extensions"]["mira_source"] == {"keep": True}
    assert actor.first_mes == greeting
    assert saved["lorebook_id"] != actor.embedded_lorebook_id
    entries = session.exec(select(LorebookEntry).where(LorebookEntry.lorebook_id == actor.embedded_lorebook_id)).all()
    assert len(entries) == 54
    disabled = next(e for e in entries if e.content == "Draft notes")
    assert not disabled.enabled and disabled.case_sensitive and disabled.probability == 40
    assert disabled.secondary_keys == ["rain"] and disabled.tags == ["draft"]
    assert next(e for e in entries if e.content == "No magic here.").always_on
    alternate = session.get(Scenario, saved["scenario_ids"][1])
    assert alternate.is_primary and alternate.start_tick == 73
    second_launch = client.post(f"/api/v2/scenarios/{alternate.id}/launch", json={"mode": "chat"})
    assert second_launch.status_code == 200, second_launch.text
    for cid in [saved["chat_id"], second_launch.json()["chat_id"]]:
        owner = session.get(Chat, cid)
        assert owner.story_location == "Apartment" and "01:23" in owner.story_time
        rows = session.exec(select(Message).where(Message.chat_id == cid)).all()
        assert [m.content for m in rows] == [second.replace("{{user}}", "Lynn")]
        assert rows[0].character_id == actor.id
        assert "FIRST_ONLY" not in str(build_context(session, "chat", owner, rows, characters=[actor]))
    assert mock.await_count == 1


def test_correction_restores_room_and_companion_without_future_leak(client, session):
    from core.entities import Character, Chat, Location, World
    from services import timeline_service as ts

    world = World(name="Storm")
    session.add(world)
    session.flush()
    room = Location(name="Control room", world_id=world.id)
    street = Location(name="Street", world_id=world.id)
    companion = Character(name="Megumi", world_id=world.id, default_location=street.name)
    session.add_all([room, street, companion])
    session.flush()
    owner = Chat(name="Glass", world_id=world.id, character_id=companion.id)
    session.add(owner)
    session.flush()
    tl = ts.create_timeline(
        session,
        world_id=world.id,
        kind="chat",
        chat_id=owner.id,
        name=owner.name,
        initial_snapshot={
            "world_clock": {"day": 2, "tick": 812, "location": room.name, "location_id": room.id},
            "scene_character_ids": [companion.id],
        },
    )
    session.commit()
    genesis = tl.head_commit_id
    clock = f"/api/v2/worlds/{world.id}/presence?timeline_id={tl.id}"
    assert client.get(clock).json()["by_location"][room.id][0]["character_id"] == companion.id
    api = f"/api/v2/chats/{owner.id}"
    assert client.patch(api, json={"play_mode": "narrative"}).status_code == 200
    session.refresh(tl)
    assert tl.head_commit_id == genesis
    response = client.patch(api, json={"location_id": street.id})
    assert response.status_code == 200, response.text
    session.refresh(tl)
    assert ts.head_commit(session, tl).kind == "director_correction"
    assert response.json()["state_snapshot"]["world_clock"]["location"] == street.name
    assert client.post(f"/api/v2/timelines/{tl.id}/rewind", json={"commit_id": genesis}).status_code == 200
    data = client.get(api).json()
    assert data["location_id"] == room.id and data["story_location"] == room.name
    assert data["play_mode"] == "narrative"
    assert client.get(clock).json()["by_location"][room.id][0]["name"] == "Megumi"


def test_legacy_speaker_is_not_the_roster_or_a_permanent_companion(client, session, glass):
    from core.entities import Chat, Message, MessageRole, Timeline
    from services import timeline_service as ts

    tl = session.get(Timeline, glass["timeline"])
    chat = session.get(Chat, glass["chat"])
    primary, witness, extra, absent = glass["actors"]
    chat.additional_character_ids = [witness, extra, absent]
    line = Message(chat_id=chat.id, role=MessageRole.CHAR, character_id=witness, content="Wait here.")
    session.add_all([line, chat])
    session.flush()
    old = {
        "world_clock": {"day": 1, "tick": 602, "location_id": glass["a"], "location": "Apartment"},
        "npc_whereabouts": {extra: "Apartment", absent: "Pier"},
    }
    turn = ts.append_commit(session, tl, kind="chat_turn", message_id=line.id, snapshot_after=old, sealed=True)
    session.commit()
    scene = client.get(glass["path"] + "/scene").json()
    assert {actor["id"] for actor in scene["present"]} == {witness, extra}
    assert primary not in {actor["id"] for actor in scene["present"]}
    moved = {"world_clock": {"day": 1, "tick": 620, "location_id": glass["b"], "location": "Pier"}}
    ts.append_commit(session, tl, kind="travel", snapshot_after=moved, sealed=True)
    session.commit()
    assert client.get(glass["path"] + "/scene").json()["present"] == []
    assert set(ts.resolve_moment(session, tl, at=turn)["snapshot"]["scene_character_ids"]) == {witness, extra}


def test_atomic_launch_rolls_back_all_core_rows(session, mira_draft, monkeypatch):
    from sqlmodel import select
    from core.entities import World, Character, Location, Scenario, Persona
    from services import scenario_launch, world_onboarding_service

    def interrupt(*args, **kwargs):
        raise RuntimeError("launch interrupted")

    monkeypatch.setattr(scenario_launch, "stage_launch", interrupt)
    with pytest.raises(RuntimeError, match="launch interrupted"):
        world_onboarding_service.commit_world_blueprint(session, mira_draft)
    for model in (World, Character, Location, Scenario, Persona):
        assert not session.exec(select(model)).all()


def test_launch_materializes_refs_once(client, session, mira_draft):
    from sqlmodel import select
    from core.entities import Chat, Scenario, Message, Timeline
    from services import timeline_service as ts

    result = client.post("/api/v2/world-vault/onboarding/commit", json={**mira_draft, "interactive_launch": True})
    assert result.status_code == 200, result.text
    body = result.json()
    life = session.get(Timeline, body["timeline_id"])
    assert life.last_played_at is not None
    primary = session.get(Scenario, body["scenario_ids"][1])
    assert primary.character_ids == body["character_ids"][:1] and primary.is_primary
    assert not session.get(Scenario, body["scenario_ids"][0]).is_primary
    assert primary.start_tick == 73
    chat = session.get(Chat, life.chat_id)
    assert chat.scenario_id == primary.id and chat.persona_name == "Lynn"
    assert chat.state_snapshot["relationship_status"] == "Roommates"
    assert "coupon" not in str(chat.state_snapshot)
    assert chat.state_snapshot["npc_plans"][0]["due_tick"] == 173
    assert chat.state_snapshot["objects"][1]["holder"] == "location:" + chat.location_id
    assert chat.state_snapshot["inventory"] == ["Spare key"]
    assert chat.state_snapshot["world_clock"]["tick"] == 73
    assert ts.head_commit(session, life).clock_tick == 73
    assert [m.content for m in session.exec(select(Message).where(Message.chat_id == chat.id))] == [
        "Home at last, Lynn."
    ]
    relaunched = client.post(f"/api/v2/scenarios/{primary.id}/launch", json={"start_tick": 0})
    assert relaunched.status_code == 200, relaunched.text
    start = session.get(Chat, relaunched.json()["chat_id"]).state_snapshot
    assert start["world_clock"]["tick"] == 0 and start["npc_plans"][0]["due_tick"] == 100


@pytest.fixture
def mira_draft():
    from services.world_architect.playable import prepare_card_preview

    bp = {
        "source_type": "character_card",
        "world": {
            "name": "The Flat",
            "calendar": {
                "hours_per_day": 20,
                "minutes_per_hour": 50,
                "phases": [{"name": "Early", "start_tick": 0}, {"name": "Late", "start_tick": 500}],
            },
        },
        "persona": {"name": "Lynn", "create": True, "description": "A pianist"},
        "characters": [
            {
                "name": "Mira",
                "first_mes": "A stranger enters the café.",
                "creator": "A. Writer",
                "alternate_greetings": ["Home at last, {{user}}."],
                "group_greetings": ["Hello, all."],
            }
        ],
        "secondary_npcs": [{"name": "Kyle", "create_character": True}],
        "locations": [{"name": "Café"}, {"name": "Apartment"}],
        "location_connections": [{"from": "Café", "to": "Apartment", "travel_ticks": 7}],
        "scenarios": [
            {
                "id": "v0",
                "title": "Meet",
                "first_mes": "A stranger enters the café.",
                "start_tick": 0,
                "location_name": "Café",
                "initial_state_snapshot": {"inventory": ["coupon"]},
            },
            {
                "id": "v1",
                "title": "Home",
                "is_primary": True,
                "first_mes": "Home at last, {{user}}.",
                "location_name": "Apartment",
                "start_day": 2,
                "start_tick": 73,
                "cast_names": ["Mira"],
                "initial_state_snapshot": {
                    "relationship_status": "Roommates",
                    "objects": [
                        {"id": "key", "holder": "persona", "name": "Spare key"},
                        {"id": "board", "holder": "location:Apartment", "name": "Chessboard"},
                    ],
                    "npc_plans": [
                        {
                            "id": "match",
                            "actor_id": "Mira",
                            "location_id": "Apartment",
                            "goal": "Play chess",
                            "action": "visit",
                            "due_in_ticks": 100,
                        }
                    ],
                },
            },
        ],
        "initial_state_snapshot": {"inventory": ["coupon"], "relationship_status": "Strangers"},
    }
    return prepare_card_preview(bp, initialize=True)


def test_review_is_read_only_and_rejects_stale_references(client, session, mira_draft):
    from sqlmodel import select
    from core.entities import World

    assert mira_draft["readiness"]["ready"], mira_draft["readiness"]
    first, second = mira_draft["scenarios"]
    assert first["start_tick"] == 0 and second["start_tick"] == 73
    assert second["initial_state_snapshot"]["inventory"] == []
    assert second["initial_state_snapshot"]["objects"][1]["holder"] == "location:place:1"
    assert second["initial_state_snapshot"]["npc_plans"][0]["actor_id"] == "cast:0"
    url = "/api/v2/world-vault/onboarding/"
    mira_draft["locations"][1]["name"] = "Loft"
    assert client.post(url + "review-card", json=mira_draft).json()["ready"]
    second["location_ref"] = "place:deleted"
    review = client.post(url + "review-card", json=mira_draft).json()
    assert not review["ready"]
    result = client.post(url + "commit", json=mira_draft)
    assert result.status_code == 400 and result.json()["field"] == "scenarios.1.location_ref"
    assert session.exec(select(World).where(World.name == "The Flat")).first() is None


@pytest.fixture
def glass(session, monkeypatch):
    from core.entities import Character, Chat, Location, World, WorldEdge
    from services import timeline_service as ts, world_onboarding_service as onboarding
    from unittest.mock import AsyncMock

    world = World(name="Glass Signal")
    session.add(world)
    session.flush()
    a = Location(world_id=world.id, name="Apartment")
    b = Location(world_id=world.id, name="Pier")
    actors = [
        Character(world_id=world.id, name=name, default_location="Pier" if name != "Mira" else "Apartment")
        for name in ("Mira", "Kaoru", "Megumi", "Ouchi")
    ]
    session.add_all([a, b, *actors])
    session.flush()
    mira, kaoru, megumi, ouchi = actors
    road = WorldEdge(
        source_entity_type="location",
        target_entity_type="location",
        source_entity_id=a.id,
        target_entity_id=b.id,
        relation_type="connects_to",
        edge_metadata={"travel_ticks": 30},
    )
    chat = Chat(world_id=world.id, name="Quiet", character_id=mira.id, persona_name="Lynn", director_enabled=False)
    session.add_all([road, chat])
    session.flush()
    seed = {
        "world_clock": {"day": 1, "tick": 600, "location": a.name, "location_id": a.id},
        "scene_character_ids": [mira.id],
        "objects": [
            {"id": "wafer", "name": "Wafer", "holder": "character:" + kaoru.id},
            {"id": "key", "name": "Key", "holder": "persona"},
            {"id": "window", "name": "Window", "portable": False, "holder": "location:" + a.id},
        ],
    }
    tl = ts.create_timeline(
        session,
        world_id=world.id,
        name=chat.name,
        chat_id=chat.id,
        kind="chat",
        initial_snapshot=seed,
        start_tick=600,
        start_location_id=a.id,
    )
    session.commit()
    monkeypatch.setattr(
        onboarding, "_run_llm_json", AsyncMock(side_effect=AssertionError("unexpected provider request"))
    )
    monkeypatch.setattr("services.job_queue.queue_manager.enqueue", AsyncMock(return_value=True))
    return {
        "world": world.id,
        "a": a.id,
        "b": b.id,
        "chat": chat.id,
        "timeline": tl.id,
        "genesis": tl.head_commit_id,
        "actors": [actor.id for actor in actors],
        "path": f"/api/v2/timelines/{tl.id}",
        "url": f"/api/v2/chats/{chat.id}",
    }


def test_named_inventory_edits_cannot_duplicate_an_item_or_steal_it(client, session, glass):
    from core.entities import Timeline
    from services import timeline_service as ts

    url = glass["url"] + "/state-snapshot"
    tl = session.get(Timeline, glass["timeline"])
    bad = client.patch(url, json={"state_snapshot": {"inventory": ["Key", "Wafer"]}})
    assert bad.status_code == 409 and bad.json()["field"] == "action"
    session.refresh(tl)
    assert tl.head_commit_id == glass["genesis"]
    ok = client.patch(url, json={"state_snapshot": {"inventory": ["Compass"]}})
    assert ok.status_code == 200, ok.text
    session.refresh(tl)
    snap = ts.resolve_moment(session, tl)["snapshot"]
    items = {item["name"]: item["holder"] for item in snap["objects"]}
    assert items["Wafer"] == "character:" + glass["actors"][1]
    assert items["Key"] == "location:" + glass["a"]
    assert items["Compass"] == "persona" and snap["inventory"] == ["Compass"]
    assert snap["world_clock"]["tick"] == 600
    assert ts.head_commit(session, tl).kind == "director_correction"


def test_inspection_replay_custody_and_persistent_places(client, session, glass):
    from services import timeline_service as ts
    from core.entities import Timeline

    path = glass["path"]
    tl = session.get(Timeline, glass["timeline"])
    scene = client.get(path + "/scene").json()
    assert scene["world_clock"]["tick"] == 600 and scene["persona"]["name"] == "Lynn"
    assert scene["nearby"][0]["name"] == "Pier" and scene["present"][0]["name"] == "Mira"
    assert "Wafer" not in str(scene)
    read = client.post(path + "/act", json={"action": "inspect", "object_id": "key", "play_version": 0})
    assert read.json()["changed"] is False and "intact" in read.json()["result"]
    assert client.get(path + "/scene").json() == scene
    assert tl.last_played_at is None
    invalid = client.post(path + "/act", json={"action": "take", "object_id": "wafer", "play_version": 0})
    assert invalid.status_code == 409 and "Kaoru" not in invalid.text and "Wafer" not in invalid.text
    payload = {"action": "give", "object_id": "key", "target_id": glass["actors"][0], "play_version": 0}
    headers = {"Idempotency-Key": "give-" + glass["timeline"]}
    result = client.post(path + "/act", json=payload, headers=headers)
    assert result.status_code == 200, result.text
    assert client.post(path + "/act", json=payload, headers=headers).json() == result.json()
    assert client.post(path + "/act", json=payload).status_code == 409
    session.refresh(tl)
    assert tl.last_played_at and tl.play_version == 1
    assert ts.head_commit(session, tl).clock_tick == 605
    assert ts.head_commit(session, tl).world_events[0]["id"] == f"{tl.head_commit_id}:0"
    assert (
        client.post(path + "/act", json={"action": "break", "object_id": "window", "play_version": 1}).status_code
        == 200
    )
    for idx, lid in enumerate([glass["b"], glass["a"]]):
        travelled = client.post(path + "/travel", json={"destination_location_id": lid, "play_version": 2 + idx})
        assert travelled.status_code == 200, travelled.text
    current = client.get(path + "/scene").json()
    assert current["world_clock"]["tick"] == 670 and current["inventory"] == []
    assert current["objects"][0]["condition"] == "broken"
    rewind = client.post(path + "/rewind", json={"commit_id": glass["genesis"], "play_version": 4})
    assert rewind.status_code == 200, rewind.text
    restored = client.get(path + "/scene").json()
    assert restored["rewound"] and restored["inventory"] == ["Key"]
    assert next(o for o in restored["objects"] if o["id"] == "window")["condition"] == "intact"
    assert "broken" not in str(restored)
    waited = client.post(path + "/pulse", json={"minutes_elapsed": 15, "play_version": 5, "use_llm": False})
    assert waited.status_code == 200, waited.text
    assert waited.json()["chat_id"] != glass["chat"] and waited.json()["clock"]["tick"] == 615
    assert client.get(path + "/scene").json()["world_clock"]["tick"] == 600


def _decision(*operations):
    return {"operations": list(operations), "plan_results": [], "conflicts": [], "risk": 0.0, "difficulty": 1}


def test_blocked_cutaway_repair_and_scoped_disclosure(client, session, glass, monkeypatch):
    from unittest.mock import AsyncMock
    from sqlmodel import select
    from core.entities import Chat, Message, TimelineCommit
    from services import world_onboarding_service as onboarding
    from services.world_knowledge import visible_messages

    _, _, megumi, ouchi = glass["actors"]
    path, url = glass["path"], glass["url"]
    draft = {
        "play_version": 0,
        "mode": "author",
        "is_cutaway": True,
        "content": "Meanwhile, Megumi gives the wafer to Ouchi.",
        "cutaway_location_id": glass["b"],
        "cutaway_character_ids": [megumi, ouchi],
    }
    op = {"actor_id": megumi, "action": "give", "target_id": ouchi, "object_id": "wafer"}
    decision = AsyncMock(return_value=(_decision(op), "synthetic"))
    monkeypatch.setattr(onboarding, "_run_llm_json", decision)
    initial = client.get(path + "/scene").json()
    blocked = client.post(url + "/prose", json=draft)
    assert blocked.status_code == 409 and blocked.json()["field"] == "draft", blocked.text
    assert "Kaoru" in blocked.json()["details"]["conflicts"][0]["reason"]
    decision.return_value = (None, "timeout")
    unavailable = client.post(url + "/prose", json=draft)
    assert unavailable.status_code == 503
    decision.return_value = ({**_decision(), "override_clock": 120}, "synthetic")
    assert client.post(url + "/prose", json=draft).status_code == 503
    assert decision.await_count == 3
    assert client.get(path + "/scene").json() == initial
    assert not session.exec(select(Message)).all()
    assert len(session.exec(select(Chat)).all()) == 1 and len(session.exec(select(TimelineCommit)).all()) == 1

    correction = {
        "play_version": 0,
        "reason": "Correct initial holder",
        "changes": [{"kind": "custody", "id": "wafer", "value": "character:" + megumi}],
    }
    assert (
        client.post(
            path + "/correct",
            json={
                **correction,
                "changes": [*correction["changes"], {"kind": "condition", "id": "key", "value": "invalid"}],
            },
        ).status_code
        == 400
    )
    assert "character:" + glass["actors"][1] in client.get(path + "/scene?view=director").text
    fixed = client.post(path + "/correct", json=correction)
    assert fixed.status_code == 200, fixed.text
    decision.return_value = (_decision(op), "synthetic")
    accepted = client.post(url + "/prose", json={**draft, "play_version": 1})
    assert accepted.status_code == 200, accepted.text
    assert client.get(path + "/scene").json()["world_clock"]["tick"] == 600
    secret = {"actor_id": ouchi, "action": "open_thread", "value": {"id": "orchid", "summary": "ORCHID-17"}}
    decision.return_value = (_decision(secret), "synthetic")
    passage = client.post(
        url + "/prose",
        json={
            **draft,
            "play_version": 2,
            "content": "Ouchi reads ORCHID-17. Private detail.",
            "cutaway_character_ids": [ouchi],
            "elapsed_ticks": 12,
        },
    )
    assert passage.status_code == 200, passage.text
    assert client.get(path + "/scene").json()["world_clock"]["tick"] == 612
    rows = session.exec(select(Message).where(Message.chat_id == glass["chat"])).all()
    assert "ORCHID-17" in str(visible_messages(rows, viewer="character:" + ouchi))
    assert "ORCHID-17" not in str(visible_messages(rows, viewer="character:" + megumi))
    for endpoint in (
        url + "/messages?view=director",
        url + "/book",
        path + "/scene?view=director",
        url + "/recap?view=director",
    ):
        assert "ORCHID-17" in client.get(endpoint).text
    waited = client.post(path + "/pulse", json={"minutes_elapsed": 15, "play_version": 3})
    assert waited.status_code == 200 and "ORCHID-17" not in waited.text
    for endpoint in (
        url + "/messages?view=play",
        url + "/messages?view=play&q=ORCHID",
        url + "/recap",
        url + "/suggested-actions",
        path + "/scene",
    ):
        assert "ORCHID-17" not in client.get(endpoint).text
    known = client.post(
        path + "/correct",
        json={
            "play_version": 4,
            "reason": "A note arrived.",
            "changes": [{"kind": "disclose", "id": "orchid", "value": "persona"}],
        },
    )
    assert known.status_code == 200, known.text
    now = client.get(path + "/scene").json()
    assert now["threads"][0]["summary"] == "ORCHID-17" and "Private detail" not in str(now)
    assert "ORCHID-17" not in client.get(url + "/messages?view=play").text
    assert client.post(path + "/rewind", json={"commit_id": glass["genesis"], "play_version": 5}).status_code == 200
    assert "ORCHID-17" not in client.get(path + "/scene").text
    assert "ORCHID-17" not in client.get(url + "/book").text


def test_canon_picker_distinguishes_a_card_from_its_locals(client, session, glass):
    from core.entities import Character

    source = session.get(Character, glass["actors"][2])
    source.alternate_greetings = ["This is the opening."]
    session.commit()
    response = client.get(f"/api/v2/worlds/{glass['world']}/dashboard?timeline_id=canon")
    assert response.status_code == 200, response.text
    cards = [row["id"] for row in response.json()["characters"] if row["has_card_evidence"]]
    assert cards == [source.id]


def test_new_lives_and_explicit_revision_isolation(client, session, glass):
    from core.entities import Character, Chat, Location, Timeline, WorldEdge, WorldEnrichment
    from services import timeline_service as ts
    from services.world_architect.additions import catalog_at

    wid, path = glass["world"], glass["path"]
    main = session.get(Timeline, glass["timeline"])
    other = Chat(world_id=wid, name="Second")
    session.add(other)
    session.flush()
    sibling = ts.create_timeline(session, world_id=wid, kind="chat", chat_id=other.id, start_location_id=glass["a"])
    actor = session.get(Character, glass["actors"][0])
    actor.description = "Added later"
    dock = Location(world_id=wid, name="Dry Dock")
    additions = [Character(world_id=wid, name=n) for n in ("Jade", "Miles")]
    session.add_all([actor, dock, *additions])
    session.flush()
    road = WorldEdge(
        source_entity_type="location",
        source_entity_id=glass["a"],
        target_entity_type="location",
        target_entity_id=dock.id,
        relation_type="connects_to",
        edge_metadata={"travel_ticks": 20},
    )
    session.add(road)
    session.flush()
    session.add(
        WorldEnrichment(
            world_id=wid,
            version=1,
            changes={
                "created": {"location": [dock.id], "edge": [road.id], "character": [c.id for c in additions]},
                "filled": [{"kind": "character", "id": actor.id, "field": "description", "before": None}],
                "seed": {
                    "objects": [{"id": "new-tool", "holder": "location:" + dock.id, "name": "Spanner"}],
                    "npc_plans": [
                        {
                            "id": "later",
                            "actor_id": additions[0].id,
                            "goal": "Visit dock",
                            "location_id": dock.id,
                            "action": "visit",
                            "due_in_ticks": 73,
                        }
                    ],
                },
            },
        )
    )
    session.commit()
    old = catalog_at(session, wid, 0)
    assert old["characters"][actor.id].description is None and actor.description == "Added later"
    assert dock.id not in old["locations"] and road.id not in old["edges"]
    assert "Dry Dock" not in client.get(path + "/scene?view=director").text
    assert (
        client.post(path + "/travel", json={"destination_location_id": dock.id, "play_version": 0}).status_code == 404
    )
    pending = client.post(path + "/introduce", json={"world_revision": 0, "play_version": 0})
    assert pending.status_code == 409 and pending.json()["field"] == "world_revision"
    fresh = Chat(world_id=wid, name="New")
    session.add(fresh)
    session.flush()
    new = ts.create_timeline(
        session, world_id=wid, kind="chat", chat_id=fresh.id, start_tick=0, start_location_id=glass["a"]
    )
    session.commit()
    assert ts.resolve_moment(session, new)["snapshot"]["npc_plans"][0]["due_tick"] == 73
    applied = client.post(path + "/introduce", json={"world_revision": 1, "play_version": 0})
    assert applied.status_code == 200, applied.text
    assert not client.post(path + "/introduce", json={"world_revision": 1, "play_version": 1}).json()["changed"]
    life = client.get(path + "/scene?view=director").json()
    assert life["inventory"] == ["Key"] and life["npc_plans"][0]["due_tick"] == 673
    assert (
        "Dry Dock" in str(life["nearby"]) and "Dry Dock" not in client.get(f"/api/v2/timelines/{sibling.id}/scene").text
    )
    assert client.post(path + "/rewind", json={"play_version": 1, "commit_id": glass["genesis"]}).status_code == 200
    assert "Dry Dock" not in client.get(path + "/scene").text
    fork = client.post(path + "/fork-here", json={"play_version": 2})
    assert fork.status_code == 200, fork.text
    assert "Dry Dock" not in client.get("/api/v2/timelines/" + fork.json()["timeline_id"] + "/scene").text
    session.refresh(main)
    assert ts.resolve_moment(session, main)["rewound"]
