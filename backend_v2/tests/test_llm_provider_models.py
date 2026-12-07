"""`GET /api/v2/llm/providers/{id}/models` lists one provider's models.

The shared model picker needs the list for the provider the user selected,
not only for whichever provider `resolve_default_provider` chooses. A failed
listing is an empty list here: the picker always accepts a free-text id, and
an invented placeholder row would be worse than none.
"""

from core.entities import Provider


def _llm_provider(session, provider_id="llm-models", provider_type="direct_url"):
    session.add(
        Provider(
            id=provider_id,
            type=provider_type,
            worker_type="llm",
            enabled=True,
            priority=1,
            credentials={},
            config={},
        )
    )
    session.commit()
    return provider_id


def test_lists_models_for_one_provider(client, session, monkeypatch):
    provider_id = _llm_provider(session)

    from services.engines import engine_factory

    class _GoodEngine:
        async def list_models(self, directory=""):
            return [{"id": "m1", "name": "Model One"}, "m2"]

    monkeypatch.setattr(engine_factory, "get_engine", lambda pid, provider: _GoodEngine())

    resp = client.get(f"/api/v2/llm/providers/{provider_id}/models")

    assert resp.status_code == 200, resp.text
    items = resp.json()
    assert [m["id"] for m in items] == ["m1", "m2"]
    assert items[0]["name"] == "Model One"
    # Enriched capability fields ride along; unknown ones stay null/empty.
    assert items[0]["context_window"] is None
    assert items[0]["capability_source"] == "provider"


def test_listing_failure_returns_empty(client, session, monkeypatch):
    provider_id = _llm_provider(session)

    from services.engines import engine_factory

    class _BrokenEngine:
        async def list_models(self, directory=""):
            raise RuntimeError("upstream 502")

    monkeypatch.setattr(engine_factory, "get_engine", lambda pid, provider: _BrokenEngine())

    resp = client.get(f"/api/v2/llm/providers/{provider_id}/models")

    assert resp.status_code == 200, resp.text
    assert resp.json() == []


def test_non_llm_provider_is_404(client, session):
    session.add(
        Provider(
            id="img-only",
            type="comfy",
            worker_type="image",
            enabled=True,
            priority=1,
            credentials={},
            config={},
        )
    )
    session.commit()

    resp = client.get("/api/v2/llm/providers/img-only/models")

    assert resp.status_code == 404
