"""The LLM provider connectivity test must not launder a failed model listing.

`POST /api/v2/llm/providers/{id}/test` reports `{healthy, models, error}`. The
model fetch used to swallow its exception and return `models: []` with
`error: None` while `healthy: True`, which a caller reading only the list sees
as "this provider serves no models" — the truth being that listing failed.
"""

from types import SimpleNamespace
from unittest.mock import patch

import api.routes.world_vault.llm_config as llm_config


class _HealthyButUnlistableEngine:
    async def check_health(self):
        return {"status": "healthy"}

    async def list_models(self, directory=""):
        raise RuntimeError("worker refused the listing")


def _runtime(mode: str):
    return SimpleNamespace(mode=mode, worker_url=None)


async def test_llm_provider_test_reports_a_model_list_failure():
    provider = SimpleNamespace(id="p1", type="llm")

    with (
        patch.object(llm_config, "_llm_provider_row", return_value=provider),
        patch.object(
            llm_config,
            "resolve_provider_runtime_async",
            return_value=_runtime("in_process"),
        ),
        patch(
            "services.engines.engine_factory.get_engine",
            return_value=_HealthyButUnlistableEngine(),
        ),
    ):
        result = await llm_config.test_llm_provider("p1", session=None)

    assert result["healthy"] is True
    assert result["models"] == []
    assert result["error"] is not None
    assert "Model list failed" in result["error"]


async def test_provider_health_reports_a_model_list_failure():
    """The aggregate health route polls the same listing; it must not differ."""
    provider = SimpleNamespace(id="p2", type="llm", enabled=True)

    with (
        patch.object(
            llm_config,
            "resolve_provider_runtime_async",
            return_value=_runtime("in_process"),
        ),
        patch(
            "services.engines.engine_factory.get_engine",
            return_value=_HealthyButUnlistableEngine(),
        ),
    ):
        result = await llm_config._check_single_provider_health(provider)

    assert result["healthy"] is True
    assert result["models"] == []
    assert result["error"] is not None
    assert "Model list failed" in result["error"]
