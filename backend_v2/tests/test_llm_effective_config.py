"""Effective budget/sampler resolution from capabilities and provider rows."""

from core.entities import LLMModelCapability, Provider
from services.chat_utils import history_row_limit
from services.llm_config import ResolvedLLMTarget, effective_limits, provider_sampler_defaults


def _provider(session, provider_id="prov", config=None):
    row = Provider(
        id=provider_id,
        type="openai_compat",
        worker_type="llm",
        enabled=True,
        priority=1,
        credentials={},
        config=config or {},
    )
    session.add(row)
    session.commit()
    return row


def _capability(session, provider_key, model_id, **fields):
    session.add(LLMModelCapability(provider_key=provider_key, model_id=model_id, source="user", **fields))
    session.commit()


def test_provider_sampler_defaults_requires_marker(session):
    marked = _provider(
        session,
        "p1",
        {"temperature": 0.2, "max_output_tokens": 1024, "_explicit_sampler_keys": ["temperature"]},
    )
    assert provider_sampler_defaults(marked) == {"temperature": 0.2}

    unmarked = _provider(session, "p2", {"temperature": 0.7, "max_output_tokens": 4096})
    assert provider_sampler_defaults(unmarked) == {}
    assert provider_sampler_defaults(None) == {}


def test_effective_limits_prefers_capability_window(session):
    _provider(session, "prov")
    _capability(session, "prov", "big-model", context_window=1048576, max_output_tokens=8192)
    target = ResolvedLLMTarget(role="rp", model_id="big-model", provider_id="prov", source="role_target")

    limits = effective_limits(session, "chat_reply", target=target)

    assert limits["context_budget"] > 100000
    # The model's own published cap is its output default.
    assert limits["max_output_tokens"] == 8192
    assert limits["sources"]["context"] == "model"
    assert limits["sources"]["output"] == "model"


def test_effective_limits_entity_context_wins(session):
    _provider(session, "prov")
    _capability(session, "prov", "big-model", context_window=1048576)
    target = ResolvedLLMTarget(role="rp", model_id="big-model", provider_id="prov", source="role_target")

    limits = effective_limits(session, "chat_reply", target=target, entity_samplers={"max_context_tokens": 8192})

    assert limits["context_budget"] == 8192
    assert limits["sources"]["context"] == "entity"


def test_effective_limits_provider_temperature_reaches_sampler(session):
    _provider(session, "prov", {"temperature": 0.2, "_explicit_sampler_keys": ["temperature"]})
    _capability(session, "prov", "m1", context_window=65536)
    target = ResolvedLLMTarget(role="rp", model_id="m1", provider_id="prov", source="role_target")

    limits = effective_limits(session, "chat_reply", target=target)

    assert limits["sampler"]["temperature"] == 0.2
    assert limits["sources"]["sampler"]["temperature"] == "provider"


def test_capability_clamps_output(session):
    _provider(session, "prov")
    _capability(session, "prov", "m1", context_window=131072, max_output_tokens=512)
    target = ResolvedLLMTarget(role="rp", model_id="m1", provider_id="prov", source="role_target")

    limits = effective_limits(session, "chat_reply", target=target, entity_samplers={"max_output_tokens": 4096})

    assert limits["max_output_tokens"] == 512


def test_history_row_limit_scales_with_budget():
    assert history_row_limit(4096) == 200
    assert history_row_limit(32768) == 200
    assert history_row_limit(100000) == 5000
