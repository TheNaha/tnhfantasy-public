"""Effective LLM config surfaces for the Studio diagnostics panel."""

import pytest

from services import llm_config


@pytest.fixture(autouse=True)
def _isolate_llm_config(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_config, "_CONFIG_PATH", str(tmp_path / "llm_config.json"))
    monkeypatch.setattr(llm_config, "_read_cache", {"mtime": None, "data": None})


def test_routing_exposes_context_budget_per_role(client, session):
    llm_config.set_role_target("decisions", "disabled", session=session)

    body = client.get("/api/v2/llm/routing").json()

    assert isinstance(body["roles"]["rp"]["context_budget"], int)
    assert isinstance(body["roles"]["util"]["context_budget"], int)
    # A disabled Director has no context budget to to classify with.
    assert body["roles"]["decisions"]["context_budget"] is None


def test_runtime_defaults_include_effective_settings(client):
    body = client.get("/api/v2/llm/runtime-defaults").json()

    for key in (
        "rag_enabled",
        "rag_max_distance",
        "memory_extraction_enabled",
        "tts_enabled",
        "idle_sim_enabled",
        "idle_sim_interval_seconds",
        "llm_timeout",
        "llm_max_retries",
        "llm_stagger_delay",
    ):
        assert key in body
