"""Per-role model pins on PUT /api/v2/llm/default-provider.

The pins live on the Provider row's JSON config (the resolver's step 2 in
``services/llm_config.py``). PUT must persist them, GET must surface them for
the Settings pickers, an empty string clears a pin, and an omitted pin is
left unchanged.
"""

import pytest
from sqlmodel import Session

from core.entities import Provider
from services import llm_config


@pytest.fixture(autouse=True)
def _isolate_operator_llm_config(tmp_path, monkeypatch):
    """`set_default_provider()` writes the operator's real `llm_config.json`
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


def test_put_persists_and_get_surfaces_per_role_pins(client, session):
    provider = _seed_provider(session, "llm-pins", {"unrelated": "keep-me"})

    resp = client.put(
        "/api/v2/llm/default-provider",
        json={
            "provider_id": "llm-pins",
            "model_id": "model-a",
            "default_rp_model": "rp-1",
            "default_util_model": "util-1",
        },
    )
    assert resp.status_code == 200, resp.text

    session.refresh(provider)
    assert provider.config["default_rp_model"] == "rp-1"
    assert provider.config["default_util_model"] == "util-1"
    assert provider.config["unrelated"] == "keep-me"

    body = client.get("/api/v2/llm/default-provider").json()
    assert body["default_rp_model"] == "rp-1"
    assert body["default_util_model"] == "util-1"


def test_put_with_empty_pin_clears_it_and_omitted_pin_is_unchanged(client, session):
    provider = _seed_provider(
        session,
        "llm-pins-2",
        {"default_rp_model": "rp-old", "default_util_model": "util-old"},
    )

    resp = client.put(
        "/api/v2/llm/default-provider",
        json={
            "provider_id": "llm-pins-2",
            "model_id": "model-a",
            "default_util_model": "",
        },
    )
    assert resp.status_code == 200, resp.text

    session.refresh(provider)
    assert provider.config["default_rp_model"] == "rp-old"
    assert "default_util_model" not in provider.config


def test_get_surfaces_existing_pins(client, session):
    _seed_provider(
        session,
        "llm-pins-3",
        {"default_rp_model": "rp-seeded", "default_util_model": "util-seeded"},
    )

    resp = client.get("/api/v2/llm/default-provider")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["provider_id"] == "llm-pins-3"
    assert body["default_rp_model"] == "rp-seeded"
    assert body["default_util_model"] == "util-seeded"
