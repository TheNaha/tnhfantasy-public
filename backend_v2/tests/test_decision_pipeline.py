"""Programmable Director cascade: order, fallback, exhaustion policy."""

import pytest

from services.decision_schema import heuristic_director_decision
from services.decision_service import DecisionService
from services.llm_config import normalize_decision_pipeline


def _step(kind, **overrides):
    step = {
        "kind": kind,
        "provider_id": None,
        "model_id": None,
        "target": "util",
        "path": "/v1/decisions",
        "enabled": True,
        "timeout_seconds": 15,
    }
    step.update(overrides)
    return step


def test_normalize_keeps_order_and_clamps():
    pipeline = normalize_decision_pipeline(
        {
            "steps": [
                _step("generative_json", target="decisions"),
                {"kind": "not-a-step"},
                _step("local_laya", timeout_seconds=500),
            ],
            "on_exhausted": "heuristic",
            "deadline_seconds": 1000,
        },
        legacy_model_id="laya",
    )
    assert [s["kind"] for s in pipeline["steps"]] == ["generative_json", "local_laya"]
    # local_laya's spend floor/ceiling is 150 (measured cold-load + warm
    # inference in the backend container); other kinds clamp at 60.
    assert pipeline["steps"][1]["timeout_seconds"] == 150
    assert pipeline["on_exhausted"] == "heuristic"
    assert pipeline["deadline_seconds"] == 300


def test_normalize_synthesizes_disabled_and_same_as_util():
    disabled = normalize_decision_pipeline(None, "disabled")
    assert disabled["steps"] == [] and disabled["on_exhausted"] == "heuristic"
    same = normalize_decision_pipeline(None, "same_as_util")
    assert [s["kind"] for s in same["steps"]] == ["generative_json"]
    assert same["steps"][0]["target"] == "util"


@pytest.mark.asyncio
async def test_cascade_honours_configured_order(session, monkeypatch):
    calls = []

    async def _local(**kwargs):
        calls.append("local")
        return None

    async def _json(**kwargs):
        calls.append("json")
        return heuristic_director_decision("scene")

    pipeline = {
        "steps": [_step("local_laya", model_id="laya"), _step("generative_json", target="decisions")],
        "on_exhausted": "fail",
        "deadline_seconds": None,
    }
    monkeypatch.setattr("services.llm_config.get_decision_pipeline", lambda session=None: pipeline)
    svc = DecisionService(session)
    monkeypatch.setattr(svc, "_try_local_laya", _local)
    monkeypatch.setattr(svc, "_try_generative_json", _json)

    result = await svc._run_cascade(context_text="scene", questions=[])

    assert calls == ["local", "json"]
    assert [a["ok"] for a in result.pipeline_attempts] == [False, True]


@pytest.mark.asyncio
async def test_cascade_heuristic_on_exhaustion(session, monkeypatch):
    async def _fail(**kwargs):
        return None

    pipeline = {
        "steps": [_step("local_laya", model_id="laya")],
        "on_exhausted": "heuristic",
        "deadline_seconds": None,
    }
    monkeypatch.setattr("services.llm_config.get_decision_pipeline", lambda session=None: pipeline)
    svc = DecisionService(session)
    monkeypatch.setattr(svc, "_try_local_laya", _fail)

    result = await svc._run_cascade(context_text="scene", questions=[])

    assert result.engine_used == "heuristic"
    assert result.pipeline_attempts[0]["ok"] is False
