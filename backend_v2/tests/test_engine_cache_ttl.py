"""The engine cache must close an engine it drops, including on TTL expiry.

A `TTLCache(ttl=…)` evicts silently, so the engine's httpx/Modal client was
never closed: each provider leaked one client per TTL window. The TTL is now
enforced in `get_engine`, which goes through `close_engine_when_idle`.
"""
import time
from types import SimpleNamespace

import pytest

from services.engines import engine_factory


class _FakeEngine:
    def __init__(self, provider_id: str = "p1") -> None:
        self.provider_id = provider_id
        self._active_jobs: dict = {}
        self.closed = False

    async def close(self) -> None:
        self.closed = True


def _provider(provider_id: str = "p1") -> SimpleNamespace:
    # An unknown type makes `get_engine` stop right after the cache check, which
    # is the part under test.
    return SimpleNamespace(
        id=provider_id,
        type="does-not-exist",
        worker_type="",
        capabilities=[],
        credentials={},
        config={},
    )


@pytest.fixture(autouse=True)
def _clean_cache():
    engine_factory.clear_engine_cache()
    yield
    engine_factory.clear_engine_cache()


def test_expired_engine_is_closed_and_dropped(monkeypatch):
    fake = _FakeEngine()
    with engine_factory._ENGINE_CACHE_LOCK:
        engine_factory._ENGINE_CACHE["p1"] = fake
        engine_factory._ENGINE_STORED_AT["p1"] = time.monotonic() - 10
    monkeypatch.setattr(engine_factory, "ENGINE_CACHE_TTL_SECONDS", 1.0)

    assert engine_factory.get_engine("p1", provider=_provider()) is None
    assert "p1" not in engine_factory._ENGINE_CACHE
    assert "p1" not in engine_factory._ENGINE_STORED_AT
    assert fake.closed is True


def test_fresh_engine_is_returned_from_the_cache(monkeypatch):
    fake = _FakeEngine()
    with engine_factory._ENGINE_CACHE_LOCK:
        engine_factory._ENGINE_CACHE["p1"] = fake
        engine_factory._ENGINE_STORED_AT["p1"] = time.monotonic()
    monkeypatch.setattr(engine_factory, "ENGINE_CACHE_TTL_SECONDS", 3600.0)

    assert engine_factory.get_engine("p1", provider=_provider()) is fake
    assert fake.closed is False


def test_lru_eviction_closes_the_evicted_engine():
    """Size eviction goes through the same close path as every other removal."""
    first = _FakeEngine("p0")
    engine_factory._store_engine("p0", first)
    for i in range(1, engine_factory._ENGINE_CACHE.maxsize):
        engine_factory._store_engine(f"p{i}", _FakeEngine(f"p{i}"))

    assert first.closed is False
    engine_factory._store_engine("overflow", _FakeEngine("overflow"))

    assert first.closed is True
    assert "p0" not in engine_factory._ENGINE_CACHE
    assert "p0" not in engine_factory._ENGINE_STORED_AT
