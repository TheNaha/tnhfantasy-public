"""Unified LLM control plane: `resolve_llm_target` + `role_targets` storage.

Contract pinned here (plan: LLM Control-Plane Unification):

1. Explicit pin (override, then chat/story ``llm_model``) wins verbatim —
   arbitrary ids honored end-to-end, no registry/served gate.
2. ``role_targets[role]`` from ``llm_config.json`` next (provider optional).
3. Registry primary for the role only when no pin/target exists; the
   registry fallback chain applies inside the registry-backed provider.
4. Otherwise fail visibly (`ServiceUnavailableError` naming the role);
   ``disabled`` remains legal only for ``decisions``.

Migration: the first write seeds ``role_targets`` from the *effective*
legacy resolution — per-provider role pins
(``llm_config._provider_role_model`` inputs: ``default_rp_model`` /
``default_util_model``, plus ``model``/``default_model`` for direct
providers) first, then ``active_*``, then the legacy single default —
and drops the legacy keys. Seeding only from ``active_*``/legacy default
would silently drop operator pins on provider rows, so the provider-pin
tier is asserted explicitly below.
"""

import json

import pytest
from sqlmodel import Session

from core.entities import Provider
from core.exceptions import ServiceUnavailableError
from services import llm_config
from services.llm_config import (
    ResolvedLLMTarget,
    get_role_targets,
    resolve_llm_target,
    set_role_target,
)


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    cfg = tmp_path / "llm_config.json"
    monkeypatch.setattr(llm_config, "_CONFIG_PATH", str(cfg))
    monkeypatch.setattr(llm_config, "_read_cache", {"mtime": None, "data": None})
    return cfg


def _seed(session: Session, provider_id="llm-direct", ptype="openai_compat", config=None):
    provider = Provider(
        id=provider_id,
        type=ptype,
        worker_type="llm",
        enabled=True,
        priority=1,
        credentials={},
        config=config or {},
    )
    session.add(provider)
    session.commit()
    return provider


def _write_raw(payload: dict) -> None:
    with open(llm_config._CONFIG_PATH, "w") as f:
        json.dump(payload, f)
    llm_config._invalidate_cache()


# ---------------------------------------------------------------------------
# Precedence
# ---------------------------------------------------------------------------


def test_override_and_chat_pin_win_verbatim(session):
    _seed(session)
    set_role_target("rp", "target-model", "llm-direct", session=session)

    t = resolve_llm_target("chat_reply", session, override="free-text-override-1")
    assert isinstance(t, ResolvedLLMTarget)
    assert (t.role, t.model_id, t.source) == ("rp", "free-text-override-1", "override")

    t = resolve_llm_target("chat_reply", session, chat_model="chat-pinned-2")
    assert (t.model_id, t.source) == ("chat-pinned-2", "pin")

    t = resolve_llm_target("chat_reply", session, story_model="story-pinned-3")
    assert (t.model_id, t.source) == ("story-pinned-3", "pin")


def test_role_target_honors_arbitrary_direct_model_id(session):
    _seed(session)
    set_role_target("util", "some/free-text-model:not-in-any-registry", "llm-direct", session=session)

    t = resolve_llm_target("memory_extraction", session)
    assert t.role == "util"
    assert t.model_id == "some/free-text-model:not-in-any-registry"
    assert t.provider_id == "llm-direct"
    assert t.source == "role_target"


def test_registry_primary_only_when_no_pin_or_target(session):
    _seed(session)
    from services.llm_router import get_router

    assert get_role_targets(session) == {}
    t = resolve_llm_target("chat_reply", session)
    assert t.source == "registry"
    assert t.model_id == get_router().registry.primary("rp").id


def test_missing_target_fails_naming_the_role(session, monkeypatch):
    _seed(session)

    def _boom():
        raise LookupError("registry unavailable")

    import services.llm_router as router_mod

    monkeypatch.setattr(router_mod, "get_router", _boom)
    with pytest.raises(ServiceUnavailableError) as exc:
        resolve_llm_target("chat_reply", session)
    assert "rp" in str(exc.value)


def test_decisions_disabled_sentinel_is_legal_only_for_decisions(session):
    set_role_target("decisions", "disabled", None, session=session)

    t = resolve_llm_target("director", session)
    assert (t.role, t.model_id, t.source) == ("decisions", "disabled", "role_target")

    # `disabled` as an rp/usil target is a configuration error, not a model.
    with pytest.raises(ValueError):
        set_role_target("rp", "disabled", None, session=session)


def test_role_name_kinds_resolve_themselves(session):
    set_role_target("util", "util-model-x", None, session=session)
    assert resolve_llm_target("util", session).model_id == "util-model-x"
    assert resolve_llm_target("state_updater", session).model_id == "util-model-x"


# ---------------------------------------------------------------------------
# Fallback chain: same-model only for explicit targets; registry chain only
# for registry-resolved jobs.
# ---------------------------------------------------------------------------


def test_fallback_chain_collapses_to_exact_model_for_targets(session):
    from services.llm_config import resolve_fallback_chain

    _seed(session)
    set_role_target("rp", "exact-target-model", "llm-direct", session=session)
    assert resolve_fallback_chain("chat_reply", session=session) == ["exact-target-model"]
    assert resolve_fallback_chain("chat_reply", session=session, override="pin-1") == ["pin-1"]


def test_fallback_chain_is_registry_order_for_registry_jobs(session):
    from services.llm_config import resolve_fallback_chain
    from services.llm_router import get_router

    _seed(session)
    chain = resolve_fallback_chain("chat_reply", session=session)
    expected = [m.id for m in get_router().registry.enabled_for("rp")]
    assert chain[0] == expected[0]
    assert chain == expected[: len(chain)]


# ---------------------------------------------------------------------------
# Migration on write: effective legacy resolution seeds role_targets.
# ---------------------------------------------------------------------------


def test_migration_seeds_from_provider_pins_then_active_then_legacy(session):
    provider = _seed(
        session,
        config={"default_rp_model": "provider-rp-pin", "default_util_model": "provider-util-pin"},
    )
    _write_raw(
        {
            "provider_id": provider.id,
            "model_id": "legacy-single-model",
            "active_rp": "active-rp-model",
            "active_util": "same_as_rp",
            "active_decisions": "disabled",
        }
    )

    # First write (any role) migrates the whole file.
    set_role_target("util", "provider-util-pin", provider.id, session=session)

    with open(llm_config._CONFIG_PATH) as f:
        data = json.load(f)
    for legacy_key in ("provider_id", "model_id", "active_rp", "active_util", "active_decisions"):
        assert legacy_key not in data, legacy_key
    targets = data["role_targets"]
    # Provider pin tier wins over active_rp for rp.
    assert targets["rp"]["model_id"] == "provider-rp-pin"
    assert targets["rp"]["provider_id"] == provider.id
    # util was overwritten by the explicit write, to the same pin value.
    assert targets["util"]["model_id"] == "provider-util-pin"
    assert targets["decisions"]["model_id"] == "disabled"

    # And resolution now reads the migrated targets.
    assert resolve_llm_target("chat_reply", session).model_id == "provider-rp-pin"


def test_migration_same_as_rp_util_seeds_resolved_rp_model(session):
    provider = _seed(session, config={})
    _write_raw(
        {
            "provider_id": provider.id,
            "model_id": "legacy-single-model",
            "active_rp": "active-rp-model",
            "active_util": "same_as_rp",
        }
    )
    set_role_target("decisions", "disabled", None, session=session)
    targets = get_role_targets(session)
    assert targets["rp"]["model_id"] == "active-rp-model"
    assert targets["util"]["model_id"] == "active-rp-model"


def test_unmigrated_file_resolves_effectively_before_any_write(session):
    provider = _seed(session, config={"default_rp_model": "provider-rp-pin"})
    _write_raw(
        {
            "provider_id": provider.id,
            "model_id": "legacy-single-model",
            "active_rp": "active-rp-model",
        }
    )
    # No write yet: resolver must still see the effective legacy pin.
    t = resolve_llm_target("chat_reply", session)
    assert t.model_id == "provider-rp-pin"
    assert t.provider_id == provider.id


def test_direct_provider_model_key_seeds_when_no_pins(session):
    provider = _seed(session, ptype="openai_compat", config={"model": "direct-config-model"})
    _write_raw({"provider_id": provider.id, "model_id": "legacy-single-model"})
    set_role_target("decisions", "disabled", None, session=session)
    targets = get_role_targets(session)
    assert targets["rp"]["model_id"] == "direct-config-model"
    assert targets["util"]["model_id"] == "direct-config-model"


def test_clearing_a_role_target(session):
    _seed(session)
    set_role_target("rp", "rp-model-1", "llm-direct", session=session)
    assert resolve_llm_target("chat_reply", session).model_id == "rp-model-1"
    set_role_target("rp", None, None, session=session)
    assert "rp" not in get_role_targets(session)


# ---------------------------------------------------------------------------
# Same-model failover plumbing
# ---------------------------------------------------------------------------


def test_can_provider_serve_model(session):
    direct = _seed(session, "llm-direct", "openai_compat", {"model": "anything-goes"})
    modal = _seed(session, "llm-modal", "modal_llm", {})
    remote = _seed(session, "llm-remote", "remote_llm", {"default_model": "declared-model"})

    from services.llm_config import can_provider_serve_model

    # Direct endpoints pass arbitrary ids through verbatim.
    assert can_provider_serve_model(direct, "arbitrary/free-text-id")
    # Remote workers serve only what they declare.
    assert can_provider_serve_model(remote, "declared-model")
    assert not can_provider_serve_model(remote, "undeclared-model")
    # modal_llm serves registry models.
    from services.llm_router import get_router

    reg_id = get_router().registry.primary("rp").id
    assert can_provider_serve_model(modal, reg_id)
    assert not can_provider_serve_model(modal, "not-a-registry-model-xyz")


@pytest.mark.asyncio
async def test_job_runner_passes_exact_model_to_load_balancer(session):
    from services.job_runner import select_next_provider

    calls = {}

    class _FakeProvider:
        id = "llm-direct"

    class _FakeLB:
        async def get_next_provider(self, **kwargs):
            calls.update(kwargs)
            return _FakeProvider()

    class _FakeJobService:
        async def update_job(self, *args, **kwargs):  # pragma: no cover - failure path only
            raise AssertionError("job must not be failed on the success path")

    provider = await select_next_provider(
        load_balancer=_FakeLB(),
        job_service=_FakeJobService(),
        job_id="job-1",
        exhausted_providers=set(),
        preferred_provider_id="llm-direct",
        required_model_id="exact-model-1",
        task_type="llm",
    )
    assert provider.id == "llm-direct"
    assert calls["required_model_id"] == "exact-model-1"
