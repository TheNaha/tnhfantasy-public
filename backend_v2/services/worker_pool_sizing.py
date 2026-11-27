"""Worker-pool sizing: one rule, two callers.

The pool sizes are computed twice — once at startup
(`api/startup_helpers.configure_worker_pool`) and once whenever a provider is
paused/enabled (`services/provider_runtime.monitor_provider_changes`, driven by
every `PROVIDER_STATUS` event). The two copies disagreed:

* the startup rule fans a `hybrid` provider out to BOTH the image and the LLM
  pool; the runtime copy counted it as `"hybrid"`, which is not a pool, and then
  silently dropped it from the sizing map;
* the startup rule sizes the LLM pool from `llm.max_workers` (default 2) and
  documents why; the runtime copy sized it as one worker per enabled LLM
  provider.

So with one LLM provider and `llm.max_workers = 2`, toggling ANY provider
resized the LLM pool to 1 — and a background memory extraction then blocked the
next chat reply, which is exactly the regression the startup rule was changed
to prevent. This module is the single implementation both call.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from core.entities import CATEGORY_IMAGE, CATEGORY_LLM, CATEGORY_TTS

#: Category used when a provider's `worker_type` is blank or unrecognised.
DEFAULT_CATEGORY = CATEGORY_IMAGE

#: The LLM pool's default when `llm.max_workers` is missing or unusable.
DEFAULT_LLM_WORKERS = 2


def compute_pool_sizing(
    enabled_providers: Iterable[Any],
    *,
    llm_max_workers: Any = None,
) -> dict[str, int]:
    """Return `{category: worker_count}` for the job pools.

    Rules, both of which used to exist only in the startup copy:

    * `hybrid` counts toward image AND llm (it serves both);
    * an unknown category counts as image;
    * the llm pool is sized by WORK, not by provider count: `llm.max_workers`
      (default 2), because one provider serves chat replies, narrator jobs,
      memory extraction and story continuations, and a count of providers is not
      a count of concurrent things they are asked to do.
    """
    counts: dict[str, int] = {
        CATEGORY_IMAGE: 0,
        CATEGORY_LLM: 0,
        CATEGORY_TTS: 0,
    }

    for provider in enabled_providers:
        category = getattr(provider, "worker_type", "") or DEFAULT_CATEGORY
        if category == "hybrid":
            counts[CATEGORY_IMAGE] += 1
            counts[CATEGORY_LLM] += 1
        elif category in counts:
            counts[category] += 1
        else:
            counts[DEFAULT_CATEGORY] += 1

    sizing = {category: max(1, count) for category, count in counts.items()}

    try:
        sizing[CATEGORY_LLM] = max(1, int(llm_max_workers))
    except (TypeError, ValueError):
        sizing[CATEGORY_LLM] = DEFAULT_LLM_WORKERS

    return sizing
