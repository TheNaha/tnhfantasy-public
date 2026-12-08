"""Role targets on PUT /api/v2/llm/role-targets (control-plane cutover).

Per-role pins moved from provider config (`default_rp_model` /
`default_util_model`, written by the old `PUT /llm/default-provider`) to
`role_targets` in `llm_config.json`. PUT must persist a target, GET
`/llm/default-provider` (read-only `rp` shim) must surface the resolved
`rp` model, clearing a role removes its target, and an omitted role is
left unchanged. The old PUT endpoint is gone (405).
"""

import pytest
from sqlmodel import Session

from core.entities import Provider
from services import llm_config


@pytest.fixture(autouse=True)
def _isolate_operator_llm_config(tmp_path, monkeypatch):
    """`set_role_target()` writes the operator's real `llm_config.json`
    via `_CONFIG_PATH`; point it at a tmp file (and drop the mtime read-cache)
    so the test cannot clobber real config."""
    monkeypatch.setattr(llm_config, "_CONFIG_PATH", str(tmp_path / "llm_config.json"))
    monkeypatch.setattr(llm_config, "_read_cache", {"mtime": None, "data": None})


def _seed_provider(session: Session, provider_id: str, config: dict) -> Provider:
    provider = Provider(
        id=provider_id,
        type="direct_url",
        worker_type="llm",
        enabled=True,
        priority=1,
        credentials={},
        config=config,
    )
    session.add(provider)
    session.commit()
    return provider


def test_put_persists_role_targets_and_get_surfaces_rp(client, session):
    provider = _seed_provider(session, "llm-pins", {"unrelated": "keep-me"})

    resp = client.put(
        "/api/v2/llm/role-targets",
        json={"role": "rp", "provider_id": "llm-pins", "model_id": "rp-1"},
    )
    assert resp.status_code == 200, resp.text
    resp = client.put(
        "/api/v2/llm/role-targets",
        json={"role": "util", "provider_id": "llm-pins", "model_id": "util-1"},
    )
    assert resp.status_code == 200, resp.text

    targets = llm_config.get_role_targets(session)
    # Normalized shape includes the (empty) fallback chain — fallbacks are
    # first-class on a role target, so the pin is the full current shape.
    assert targets["rp"] == {"model_id": "rp-1", "provider_id": "llm-pins", "fallbacks": []}
    assert targets["util"] == {"model_id": "util-1", "provider_id": "llm-pins", "fallbacks": []}
    # Provider config is untouched now (pins live in role_targets, not there).
    session.refresh(provider)
    assert provider.config == {"unrelated": "keep-me"}

    body = client.get("/api/v2/llm/default-provider").json()
    assert body["provider_id"] == "llm-pins"
    assert body["model_id"] == "rp-1"


def test_old_default_provider_put_is_gone(client, session):
    _seed_provider(session, "llm-pins-2", {})
    resp = client.put(
        "/api/v2/llm/default-provider",
        json={"provider_id": "llm-pins-2", "model_id": "model-a"},
    )
    assert resp.status_code == 405, resp.text


def test_clearing_a_role_removes_only_that_target(client, session):
    _seed_provider(session, "llm-pins-3", {})
    client.put("/api/v2/llm/role-targets", json={"role": "rp", "model_id": "rp-1"})
    client.put("/api/v2/llm/role-targets", json={"role": "util", "model_id": "util-1"})

    resp = client.put("/api/v2/llm/role-targets", json={"role": "util", "model_id": ""})
    assert resp.status_code == 200, resp.text

    targets = llm_config.get_role_targets(session)
    assert "util" not in targets
    assert targets["rp"]["model_id"] == "rp-1"


def test_get_surfaces_seeded_provider_pins_via_migration(client, session):
    """Effective legacy pins (provider config) still resolve pre-migration."""
    _seed_provider(
        session,
        "llm-pins-4",
        {"default_rp_model": "rp-seeded", "default_util_model": "util-seeded"},
    )

    resp = client.get("/api/v2/llm/default-provider")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["provider_id"] == "llm-pins-4"
    assert body["model_id"] == "rp-seeded"
    assert body["default_rp_model"] == "rp-seeded"
    assert body["default_util_model"] == "util-seeded"
