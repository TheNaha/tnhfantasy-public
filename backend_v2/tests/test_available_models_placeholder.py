"""`/api/v2/llm/available-models` must mark a model list it could not obtain.

When `engine.list_models("")` (or the worker's `/list-models`) raised, the route
returned `[{id: "default", name: "<provider> (default)"}]` — byte for byte the
shape of a real model. The three pickers that consume it rendered it as a
selectable model, and selecting it stored a model id no engine knows, which then
failed on every request with the provider's own "unknown model".

`is_placeholder: true` says what the entry is, so a picker can grey it out and
label it instead of offering it.
"""
from core.entities import Provider


def _llm_provider(session):
    session.add(Provider(
        id="llm-ph",
        type="direct_url",
        worker_type="llm",
        enabled=True,
        priority=1,
        credentials={},
        config={},
    ))
    session.commit()


def test_placeholder_is_flagged_when_listing_fails(client, session, monkeypatch):
    _llm_provider(session)

    from services.engines import engine_factory

    class _BrokenEngine:
        async def list_models(self, directory=""):
            raise RuntimeError("upstream 502")

    monkeypatch.setattr(engine_factory, "get_engine", lambda pid, provider: _BrokenEngine())

    resp = client.get("/api/v2/llm/available-models")

    assert resp.status_code == 200, resp.text
    models = resp.json()
    assert len(models) == 1
    assert models[0]["is_placeholder"] is True
    assert models[0]["id"] == "default"


def test_a_real_model_is_not_flagged(client, session, monkeypatch):
    _llm_provider(session)

    from services.engines import engine_factory

    class _GoodEngine:
        async def list_models(self, directory=""):
            return [{"id": "llama-3", "name": "llama-3"}]

    monkeypatch.setattr(engine_factory, "get_engine", lambda pid, provider: _GoodEngine())

    resp = client.get("/api/v2/llm/available-models")

    models = resp.json()
    assert [m["id"] for m in models] == ["llama-3"]
    assert not models[0].get("is_placeholder")
