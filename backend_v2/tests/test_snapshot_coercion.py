"""Stored-JSON and LLM-answer coercion on the Statekeeper/Director paths.

`Chat.state_snapshot` is a free-form JSON column written by the Statekeeper LLM
AND by `PATCH /chats/{id}/state-snapshot`, which merges an arbitrary nested
dict. A non-numeric `world_clock.day` used to make `int()` raise inside every
later turn of that chat — permanently breaking it, since nothing rewrites the
value — and a non-numeric `character_affinity` did the same on the affinity
path. LLM answers arrived unvalidated too.
"""

import pytest

from core.entities import Chat, Character
from services.decision_schema import DirectorDecisionResult, parse_director_result
from services.updater_service import (
    apply_updater_result,
    coerce_dict,
    coerce_dict_list,
    coerce_int,
    coerce_string_list,
)


class TestCoercers:
    def test_coerce_int_never_raises_on_stored_json(self):
        assert coerce_int(3, 1) == 3
        assert coerce_int("4", 1) == 4
        assert coerce_int(4.9, 1) == 4
        assert coerce_int("two", 1) == 1
        assert coerce_int(None, 1) == 1
        assert coerce_int(True, 1) == 1, "a bool is not a day count"
        assert coerce_int({"day": 2}, 1) == 1
        assert coerce_int(float("nan"), 1) == 1

    def test_coerce_dict_returns_empty_for_non_dicts(self):
        assert coerce_dict({"day": 2}) == {"day": 2}
        assert coerce_dict("noon") == {}
        assert coerce_dict(None) == {}
        assert coerce_dict([1, 2]) == {}

    def test_coerce_dict_list_drops_non_dict_entries(self):
        assert coerce_dict_list([{"a": 1}, "x", None]) == [{"a": 1}]
        assert coerce_dict_list("abc") == []

    def test_coerce_string_list_splits_a_bare_string(self):
        # An LLM asked for an array sometimes answers a comma-separated string;
        # iterating it stored one CHARACTER per skill.
        assert coerce_string_list("Swordsmanship, Stealth\nLockpicking") == [
            "Swordsmanship",
            "Stealth",
            "Lockpicking",
        ]
        assert coerce_string_list([" a ", "", 3]) == ["a", "3"]
        assert coerce_string_list(None) == []
        assert coerce_string_list({"a": 1}) == []


@pytest.fixture
def chat_with_poisoned_snapshot(session):
    character = Character(name="Poisoned", description="")
    session.add(character)
    session.commit()
    session.refresh(character)

    chat = Chat(
        name="Poisoned chat",
        character_id=character.id,
        state_snapshot={
            "world_clock": {"day": "two", "chronology_log": "not-a-list"},
            "character_affinity": "high",
            "wardrobe": ["not-a-dict"],
            "inventory": "torch, rope",
            "relationships": "nobody",
        },
    )
    session.add(chat)
    session.commit()
    session.refresh(chat)
    return chat, character


def test_state_updater_survives_a_poisoned_snapshot(session, chat_with_poisoned_snapshot):
    chat, character = chat_with_poisoned_snapshot
    raw = (
        '{"story_location": "Harbour", "affinity_delta": 1, '
        '"inventory_add": ["lantern"], "character_mood": "wary"}'
    )

    result = apply_updater_result(
        session,
        chat_id=chat.id,
        character_id=character.id,
        raw_text=raw,
    )

    assert result["applied"] is True
    session.refresh(chat)
    snapshot = chat.state_snapshot
    # The non-numeric values became usable ones rather than raising.
    assert isinstance(snapshot["world_clock"]["day"], int)
    assert isinstance(snapshot["character_affinity"], int)
    assert "lantern" in snapshot["inventory"]


def test_fast_answer_bool_gets_the_documented_probability():
    """`bool` is an `int` subclass, so the 0.85/0.15 branch used to be dead."""
    result = parse_director_result(
        {
            "next_speaker": "character",
            "gate_scene_tone": True,
            "continue_chain": False,
        }
    )
    assert isinstance(result, DirectorDecisionResult)
    assert result.updater_gates["gate_scene_tone"] == pytest.approx(0.85)
    assert result.continue_chain_probability == pytest.approx(0.15)


def test_null_probability_does_not_raise():
    """`.get(k, default)` does not cover a present null from a worker."""
    result = parse_director_result(
        {
            "next_speaker": {"choice": "character", "probabilities": {"character": 1.0}},
            "gate_scene_tone": {"probability": None},
        }
    )
    assert isinstance(result, DirectorDecisionResult)
