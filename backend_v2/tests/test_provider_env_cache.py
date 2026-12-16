"""Provider env-file cache (AK-3): parsed once per (path, mtime), misses uncached.

`can_create_engine` runs on async dispatch paths; `get_provider_env` used to
stat+parse up to 12 files per call. The cache keys on the file's mtime_ns so
an edited credential file is picked up without a restart.
"""

import pytest

from services.engines import engine_factory


@pytest.fixture(autouse=True)
def _clean_env_cache():
    engine_factory._PROVIDER_ENV_CACHE.clear()
    yield
    engine_factory._PROVIDER_ENV_CACHE.clear()


@pytest.fixture
def env_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_factory, "_ENV_SEARCH_PATHS", [tmp_path])
    return tmp_path


def test_parsed_once_and_returned_as_copy(env_dir):
    (env_dir / ".env.modal-x").write_text("TOKEN=one\n")
    first = engine_factory.get_provider_env("modal-x")
    assert first == {"TOKEN": "one"}
    first["TOKEN"] = "mutated"
    second = engine_factory.get_provider_env("modal-x")
    assert second == {"TOKEN": "one"}, "callers must not mutate the cached dict"


def test_mtime_change_reparses(env_dir):
    path = env_dir / ".env.modal-x"
    path.write_text("TOKEN=one\n")
    assert engine_factory.get_provider_env("modal-x") == {"TOKEN": "one"}
    path.write_text("TOKEN=two\n")
    # Force a distinct mtime (same-second writes can share mtime_ns on some fs).
    import os

    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert engine_factory.get_provider_env("modal-x") == {"TOKEN": "two"}


def test_miss_is_not_cached(env_dir):
    assert engine_factory.get_provider_env("modal-x") == {}
    (env_dir / ".env.modal-x").write_text("TOKEN=late\n")
    assert engine_factory.get_provider_env("modal-x") == {"TOKEN": "late"}


def test_variant_name_resolves(env_dir):
    (env_dir / ".env.modal-x").write_text("TOKEN=v\n")
    assert engine_factory.get_provider_env("modal_x") == {"TOKEN": "v"}
