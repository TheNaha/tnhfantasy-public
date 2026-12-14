"""2026-12-13 audit (B-2..B-6): boundary validators and coercion guards.

Stories and agents accepted inf/nan samplers and huge sampler ints that
chats already rejected (B-36): inf serialises to invalid strict JSON on
the provider wire, and a 10**20 int overflows the PG INTEGER sampler
columns at commit. Bundle restore called int() on unvalidated JSON and
aborted the whole import. Three int() sites still missed OverflowError.
"""

import math

import pytest
from pydantic import ValidationError as PydanticValidationError

from api.routes.world_vault.agents import AgentProfileCreate, AgentProfileUpdate
from api.routes.world_vault.stories import UpdateStoryRequest


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan")])
def test_story_samplers_reject_non_finite(bad):
    for field in ("temperature", "top_p", "frequency_penalty", "presence_penalty"):
        with pytest.raises(PydanticValidationError):
            UpdateStoryRequest(**{field: bad})


@pytest.mark.parametrize("field", ["max_output_tokens", "word_count_goal"])
def test_story_sampler_ints_reject_out_of_range(field):
    with pytest.raises(PydanticValidationError):
        UpdateStoryRequest(**{field: 10**20})
    with pytest.raises(PydanticValidationError):
        UpdateStoryRequest(**{field: -1})
    assert getattr(UpdateStoryRequest(**{field: 4096}), field) == 4096


@pytest.mark.parametrize("bad", [float("inf"), float("nan")])
def test_agent_samplers_reject_non_finite_and_out_of_range(bad):
    # Valid lengths throughout, so the ONLY failure available is the
    # sampler under test (reviewer nit: the old fixture also violated
    # slug/template minimums and passed for the wrong reason).
    with pytest.raises(PydanticValidationError):
        AgentProfileCreate(
            slug="tester",
            name="Tester",
            description="desc here",
            system_prompt_template="template here",
            temperature=bad,
        )
    with pytest.raises(PydanticValidationError):
        AgentProfileUpdate(top_p=bad)
    with pytest.raises(PydanticValidationError):
        AgentProfileUpdate(temperature=3.0)
    with pytest.raises(PydanticValidationError):
        AgentProfileUpdate(max_tokens=10**20)
    with pytest.raises(PydanticValidationError):
        AgentProfileUpdate(max_tokens=0)
    assert AgentProfileUpdate(temperature=0.7, max_tokens=1024).max_tokens == 1024


def test_bundle_depth_falls_back_instead_of_aborting():
    from api.routes.world_vault.characters import _bundle_depth

    assert _bundle_depth(2) == 2
    assert _bundle_depth("3") == 3
    assert _bundle_depth(None) == 4
    assert _bundle_depth(True) == 4
    assert _bundle_depth("deep") == 4
    assert _bundle_depth(float("inf")) == 4
    assert _bundle_depth(float("nan")) == 4


def test_overflow_error_sites_do_not_raise():
    from core.character_cards import _as_int

    assert _as_int(float("inf"), default=9) == 9
    assert _as_int(float("nan"), default=9) == 9

    from api.routes.world_vault.lorebooks import _st_int, _st_selective_logic

    assert _st_int({"depth": float("inf")}, "depth") is None
    assert _st_selective_logic(float("inf")) == 0


def test_director_mode_mirror_preserves_client_snapshot(client, session):
    """B-1: a PATCH carrying both director_mode and state_snapshot must not
    silently discard the client's snapshot (the old dict() mirror replaced
    it wholesale); the mirror applies on top of the client value."""
    from core.entities import Chat

    chat = Chat(name="Mirror")
    session.add(chat)
    session.commit()
    session.refresh(chat)

    response = client.patch(
        f"/api/v2/chats/{chat.id}",
        json={
            "director_mode": "wild",
            "state_snapshot": {"world_clock": {"day": 3}, "custom": "kept"},
        },
    )
    assert response.status_code == 200, response.text
    session.refresh(chat)
    assert chat.state_snapshot["custom"] == "kept"
    assert chat.state_snapshot["world_clock"]["day"] == 3
    assert chat.state_snapshot["director_mode"] == "wild"
    assert chat.director_mode == "wild"


def test_progress_notify_pacing_gate(monkeypatch):
    """P-4: progress-type NOTIFYs coalesce per job; terminal always passes."""
    from core import events

    events._last_progress_notify_at.clear()
    now = [1000.0]
    monkeypatch.setattr(events.time, "monotonic", lambda: now[0])

    assert events._should_notify_cross_process(events.EventType.JOB_PROGRESS, "job-1") is True
    now[0] += 0.1
    assert events._should_notify_cross_process(events.EventType.JOB_PROGRESS, "job-1") is False
    assert events._should_notify_cross_process(events.EventType.JOB_UPDATED, "job-1") is False
    # A different job is not paced by job-1's clock.
    assert events._should_notify_cross_process(events.EventType.JOB_PROGRESS, "job-2") is True
    # Terminal events always notify, immediately.
    assert events._should_notify_cross_process(events.EventType.JOB_COMPLETED, "job-1") is True
    assert events._should_notify_cross_process(events.EventType.JOB_FAILED, "job-1") is True
    # After the interval, progress notifies again.
    now[0] += events.PROGRESS_NOTIFY_INTERVAL_SECONDS
    assert events._should_notify_cross_process(events.EventType.JOB_PROGRESS, "job-1") is True
    events._last_progress_notify_at.clear()


def test_math_is_finite_guard_sanity():
    # The validators lean on math.isfinite; keep the assumption explicit.
    assert math.isfinite(0.7)
    assert not math.isfinite(float("inf"))
