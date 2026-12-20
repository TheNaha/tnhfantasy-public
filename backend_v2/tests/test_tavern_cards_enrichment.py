"""Enrichment pipeline & Tavern-Cards corpus verification tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from sqlmodel import select

from core.character_cards import parse_card_file
from core.entities import Character, Location, Lorebook, World, WorldEdge
from services.world_onboarding_service import (
    _clean_card_summary,
    _detect_presence_kind,
    analyze_card_for_onboarding,
    commit_world_blueprint,
)
from tests.repo_paths import repo_root


def _cards_dir():
    root = repo_root()
    if root is None:
        return None
    d = root / "Tavern-Cards"
    return d if d.is_dir() else None


def test_tavern_cards_parse_and_classify_presence():
    cards_dir = _cards_dir()
    if cards_dir is None:
        pytest.skip("Tavern-Cards directory not present")

    card_files = sorted(cards_dir.glob("*.png"))
    assert len(card_files) >= 5

    by_stem = {}
    for fp in card_files:
        char_data, _avatar_bytes, _fmt = parse_card_file(fp.read_bytes(), fp.name)
        name = char_data.get("name") or fp.stem
        desc = char_data.get("description") or ""
        pers = char_data.get("personality") or ""
        pk = _detect_presence_kind(name, desc, pers)
        summary = _clean_card_summary(name, desc, pers)
        assert pk in ("person", "entity", "place")
        assert summary and "{{" not in summary
        by_stem[fp.stem] = (pk, summary)

    if "command_line" in by_stem:
        assert by_stem["command_line"][0] == "entity"
    if "akari" in by_stem:
        assert by_stem["akari"][0] == "person"
    if "isekai__a_world_that_cannot_contain_your_power" in by_stem:
        assert by_stem["isekai__a_world_that_cannot_contain_your_power"][0] == "place"


@pytest.mark.asyncio
async def test_card_enrichment_populates_calendar_schedule_graph_and_dedupes_worlds(session):
    cards_dir = _cards_dir()
    if cards_dir is None or not (cards_dir / "akari.png").exists():
        pytest.skip("akari.png not present")

    akari_bytes = (cards_dir / "akari.png").read_bytes()

    mock_blueprint = {
        "presence_kind": "person",
        "card_summary": "A shy stray catgirl huddled in a rain-soaked Tokyo alleyway clutching a battered umbrella.",
        "world_name": "Modern Day Japan",
        "world_description": "Contemporary Tokyo during a relentless monsoon season where narrow alleys hide lonely souls beneath neon lights and humming vending machines.",
        "calendar": {
            "day_noun": "Day",
            "era_name": "Reiwa Era",
            "epoch_year": 8,
            "days_per_year": 365,
            "hours_per_day": 24,
            "phases": [
                {"name": "Dawn", "start_tick": 300},
                {"name": "Morning", "start_tick": 480},
                {"name": "Afternoon", "start_tick": 780},
                {"name": "Evening", "start_tick": 1020},
                {"name": "Night", "start_tick": 1260},
            ],
        },
        "default_location": "The Alleyway Corner",
        "default_time": "Evening",
        "character_mood": "Cold, wary, and hungry",
        "current_activity": "Shivering under a damp cardboard box with a battered umbrella",
        "character_outfit": "Oversized faded hoodie, worn skirt, rain-soaked socks",
        "relationship_status": "Wary stray encountering a passing stranger",
        "character_skills": ["Street Survival", "Acute Hearing", "Scavenging"],
        "user_skills": ["Empathy", "Urban Navigation"],
        "inventory": ["Battered Umbrella"],
        "character_schedule": [
            {"phase": "Morning", "location": "Convenience Store Backdoor", "activity": "Searching for discarded bento boxes"},
            {"phase": "Evening", "location": "The Alleyway Corner", "activity": "Sheltering from the rain"},
        ],
        "secondary_npcs": [
            {
                "name": "Convenience Store Clerk",
                "role": "Night-shift clerk who occasionally leaves warm food out back",
                "relationship_status": "Quietly sympathetic",
                "affinity": "warm",
                "presence_kind": "person",
            }
        ],
        "extra_locations": [
            {
                "name": "The Alleyway Corner",
                "description": "A narrow rain-slick Tokyo alley tucked behind a convenience store.",
                "atmosphere": "Cold rain drumming on corrugated tin under humming neon.",
                "tags": ["alley", "rain", "urban"],
                "default_time": "Evening",
                "image_prompt": "narrow rain-soaked Tokyo back alley at dusk, wet asphalt reflecting neon signs, cardboard shelter",
            },
            {
                "name": "Convenience Store Backdoor",
                "description": "Fluorescent-lit service entrance behind a 24-hour konbini.",
                "atmosphere": "Warm exhaust air smelling of fried snacks and ozone.",
                "tags": ["store", "urban"],
                "default_time": "Night",
                "image_prompt": "Japanese convenience store back entrance at night in rain, glowing vending machines",
            },
        ],
        "location_connections": [
            {"from": "The Alleyway Corner", "to": "Convenience Store Backdoor", "travel_ticks": 10, "terrain": "wet alley"}
        ],
        "world_banner_prompt": "Rainy Tokyo neighborhood at twilight with neon reflections",
        "world_map_prompt": "Illustrated neighborhood map of a rainy Tokyo district",
    }

    with (
        patch(
            "services.world_onboarding_service._analyze_avatar_with_vision",
            new=AsyncMock(return_value=({}, False)),
        ),
        patch(
            "services.world_onboarding_service._run_llm_json",
            new=AsyncMock(return_value=(mock_blueprint, "mock_llm")),
        ),
        patch(
            "services.world_onboarding_service._run_field_text",
            new=AsyncMock(return_value="Rich enriched prose text grounded in the character card evidence."),
        ),
    ):
        bp = await analyze_card_for_onboarding(session, file_bytes=akari_bytes, filename="akari.png", use_vision=False)

    assert bp["world"]["calendar"]["era_name"] == "Reiwa Era"
    assert bp["world"]["art_prompts"]["banner_prompt"]
    assert bp["characters"][0]["presence_kind"] == "person"
    assert bp["characters"][0]["summary"]
    assert len(bp["characters"][0]["schedule"]) >= 2
    assert len(bp["location_connections"]) >= 1
    assert bp["completeness"]["score"] >= 85

    # Enable secondary NPC promotion and commit
    bp["secondary_npcs"][0]["create_character"] = True
    bp["launch_chat"] = False
    res1 = commit_world_blueprint(session, bp)
    world_id = res1["world_id"]

    world = session.get(World, world_id)
    assert world is not None
    assert world.calendar["era_name"] == "Reiwa Era"
    assert world.art_prompts["banner_prompt"]

    chars = session.exec(select(Character).where(Character.world_id == world_id)).all()
    assert len(chars) == 2
    akari = next(c for c in chars if c.name.lower().startswith("akari"))
    assert akari.presence_kind == "person"
    assert akari.summary
    assert len(akari.schedule) >= 2
    assert all(s.get("location_id") for s in akari.schedule)

    locs = session.exec(select(Location).where(Location.world_id == world_id)).all()
    assert len(locs) >= 2
    assert all(l.map_x is not None and l.map_y is not None and l.image_prompt for l in locs)

    connect_edges = session.exec(select(WorldEdge).where(WorldEdge.relation_type == "connects_to")).all()
    assert len(connect_edges) >= 1
    assert connect_edges[0].edge_metadata.get("travel_ticks") == 10

    # Re-committing a second blueprint for "Modern Day Japan" auto-merges into
    # the existing World instead of creating duplicate worlds.
    bp2 = {
        "world": {"mode": "create", "auto_merge_by_name": True, "name": "modern day japan"},
        "characters": [{"name": "Second Resident", "selected": True}],
        "locations": [],
        "scenarios": [],
        "launch_chat": False,
    }
    res2 = commit_world_blueprint(session, bp2)
    assert res2["world_id"] == world_id
    non_bucket_worlds = session.exec(select(World).where(World.is_shared_bucket == False)).all()  # noqa: E712
    assert len(non_bucket_worlds) == 1


def test_enrichment_quality_regressions(client, session):
    """Regression coverage for hours->minutes ticks, presence_kind, summaries, weather, and HTTP commit edges."""
    from services.updater_service import _infer_weather_from_text
    from services.world_onboarding_service import (
        _clean_card_summary,
        _detect_presence_kind,
        _normalize_blueprint_calendar,
    )

    # 1. Hour-based start_tick (0, 6, 12, 18, 22) must auto-scale to minutes (0, 360, 720, 1080, 1320)
    cal = _normalize_blueprint_calendar(
        {
            "hours_per_day": 24,
            "minutes_per_hour": 60,
            "phases": [
                {"name": "Dawn", "start_tick": 0},
                {"name": "Morning", "start_tick": 6},
                {"name": "Afternoon", "start_tick": 12},
                {"name": "Evening", "start_tick": 18},
                {"name": "Night", "start_tick": 22},
            ],
        }
    )
    assert [p["start_tick"] for p in cal["phases"]] == [0, 360, 720, 1080, 1320]

    # 2. Individual character cards (even without stat colons or with LLM "place" drift) stay `person`
    assert (
        _detect_presence_kind(
            "Eleanora – The Goth Bully who's secretly sweet",
            "Everyone at school knows Eleanora as the terrifying bully. She curses and threatens, but across the street in her room she is soft and tender.",
            "Aggressive, intimidating, foul-mouthed, sweet in private",
            llm_verdict="place",
        )
        == "person"
    )
    assert (
        _detect_presence_kind(
            "Command line",
            "{{char}} is not a character. {{char}} is an object floating in {{user}}'s vision.",
            "",
        )
        == "entity"
    )
    assert (
        _detect_presence_kind(
            "Isekai World",
            "{{char}} is the world of Aedros, its laws, and inhabitants. {{char}} impersonates NPCs.",
            "",
        )
        == "place"
    )

    # 3. Clean card summary strips W++/PList brackets and substitutes {{char}} / {{user}}
    s1 = _clean_card_summary("Command line", "{{char}} is not a character. {{char}} is an object.")
    assert s1.startswith("Command line is not a character.")
    s2 = _clean_card_summary(
        "Akari",
        "[ name: Akari, personality: shy, cautious ]\n{{char}} is a stray catgirl sheltering from the rain.",
    )
    assert "[" not in s2
    assert "Akari" in s2

    # 4. Weather inference catches rainy-season openings instead of defaulting to Clear
    assert _infer_weather_from_text("Modern-day Japan in the middle of a brutal rainy season with heavy downpour.") == "Heavy rain"

    # 5. HTTP POST /api/v2/world-vault/onboarding/commit preserves `location_connections` and de-overlaps merged pins
    resp1 = client.post(
        "/api/v2/world-vault/onboarding/commit",
        json={
            "world": {"mode": "create", "auto_merge_by_name": True, "name": "Test Realm"},
            "characters": [{"name": "Hero A", "selected": True}],
            "locations": [
                {"name": "Central Plaza", "map_x": 0.5, "map_y": 0.5, "selected": True},
                {"name": "North Gate", "map_x": 0.7, "map_y": 0.3, "selected": True},
            ],
            "location_connections": [
                {"from": "Central Plaza", "to": "North Gate", "travel_ticks": 15, "terrain": "cobblestone road"}
            ],
            "launch_chat": False,
        },
    )
    assert resp1.status_code == 200, resp1.text
    world_id = resp1.json()["world_id"]
    edges = session.exec(select(WorldEdge).where(WorldEdge.relation_type == "connects_to")).all()
    assert len(edges) == 1
    assert edges[0].edge_metadata.get("travel_ticks") == 15

    # Merging a second card whose primary location is also (0.5, 0.5) must de-overlap its pin
    resp2 = client.post(
        "/api/v2/world-vault/onboarding/commit",
        json={
            "world": {"mode": "create", "auto_merge_by_name": True, "name": "Test Realm"},
            "characters": [{"name": "Hero B", "selected": True}],
            "locations": [{"name": "Second Plaza", "map_x": 0.5, "map_y": 0.5, "selected": True}],
            "launch_chat": False,
        },
    )
    assert resp2.status_code == 200, resp2.text
    locs = session.exec(select(Location).where(Location.world_id == world_id)).all()
    by_name = {l.name: (l.map_x, l.map_y) for l in locs}
    assert by_name["Central Plaza"] != by_name["Second Plaza"]


def test_commit_defaults_to_separate_world_and_disambiguates_name(session):
    """Unrelated cards that share an LLM-chosen world name must NOT silently merge by default."""
    res1 = commit_world_blueprint(
        session,
        {
            "world": {"mode": "create", "name": "Aedros"},
            "characters": [{"name": "Yuki", "presence_kind": "person", "selected": True}],
            "lorebook": {"create": True, "name": "World of Aedros", "entries": [{"content": "First world lore."}]},
            "locations": [],
            "scenarios": [],
            "launch_chat": False,
        },
    )
    res2 = commit_world_blueprint(
        session,
        {
            "world": {"mode": "create", "name": "Aedros"},
            "characters": [{"name": "Aldric", "presence_kind": "person", "selected": True}],
            "lorebook": {"create": True, "name": "World of Aedros", "entries": [{"content": "Second world lore."}]},
            "locations": [],
            "scenarios": [],
            "launch_chat": False,
        },
    )
    assert res1["world_id"] != res2["world_id"]
    w1 = session.get(World, res1["world_id"])
    w2 = session.get(World, res2["world_id"])
    assert w1.name == "Aedros"
    assert w2.name == "Aedros (Aldric)"
    non_bucket_worlds = session.exec(select(World).where(World.is_shared_bucket == False)).all()  # noqa: E712
    assert len(non_bucket_worlds) == 2
    lb2 = session.get(Lorebook, res2["lorebook_id"])
    assert lb2 is not None and lb2.name == "World of Aedros (Aldric)"
