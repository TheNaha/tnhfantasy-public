"""One sizing rule for the worker pools, at startup and on a provider toggle.

The two copies used to disagree. Startup fanned a `hybrid` provider out to both
image and LLM and sized the LLM pool from `llm.max_workers`; the live monitor
counted hybrid under `"hybrid"` (not a pool) and sized LLM by provider count. So
with one LLM provider and `llm.max_workers = 2`, toggling ANY provider collapsed
the LLM pool to one worker, and a background memory extraction then blocked the
next chat reply.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

from services.worker_pool_sizing import compute_pool_sizing


def _provider(worker_type):
    return SimpleNamespace(worker_type=worker_type)


class TestComputePoolSizing:
    def test_hybrid_provider_sizes_both_image_and_llm(self):
        sizing = compute_pool_sizing([_provider("hybrid")], llm_max_workers=2)

        assert sizing["image"] == 1
        assert sizing["llm"] == 2  # from llm.max_workers, not the provider count
        assert sizing["tts"] == 1

    def test_llm_pool_follows_the_configured_work_not_the_provider_count(self):
        providers = [_provider("llm")] * 3

        assert compute_pool_sizing(providers, llm_max_workers=1)["llm"] == 1
        assert compute_pool_sizing(providers, llm_max_workers=4)["llm"] == 4

    def test_unknown_worker_type_counts_as_image(self):
        sizing = compute_pool_sizing([_provider("something-new")], llm_max_workers=2)

        assert sizing["image"] == 1

    def test_blank_worker_type_counts_as_image(self):
        sizing = compute_pool_sizing([_provider("")], llm_max_workers=2)

        assert sizing["image"] == 1

    def test_empty_deployment_still_has_one_worker_per_pool(self):
        sizing = compute_pool_sizing([], llm_max_workers=None)

        assert sizing == {"image": 1, "llm": 2, "tts": 1}

    def test_bad_llm_setting_falls_back_to_two(self):
        assert compute_pool_sizing([], llm_max_workers="not-a-number")["llm"] == 2


def test_live_resize_uses_the_shared_rule():
    """The monitor must not grow its own copy of the sizing arithmetic again."""
    from services import provider_runtime

    source = inspect.getsource(provider_runtime.monitor_provider_changes)

    assert "compute_pool_sizing" in source
    assert 'worker_type' not in source, (
        "monitor_provider_changes is counting provider categories itself again; "
        "it must size through services/worker_pool_sizing"
    )


def test_startup_uses_the_shared_rule():
    from api import startup_helpers

    source = inspect.getsource(startup_helpers.configure_worker_pool)

    assert "compute_pool_sizing" in source
    assert 'worker_type' not in source
