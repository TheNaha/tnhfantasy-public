"""CPU Cross-Encoder Reranker service for high-precision RAG retrieval.

Uses `sentence_transformers.CrossEncoder` (already installed in the backend container)
to rescore Hybrid Search (pgvector + keyword RRF) candidates so only genuinely
scene-relevant lorebook entries, memories, and timeline episodes reach the Actor prompt.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Sequence, TypeVar

import structlog

logger = structlog.get_logger("reranker_service")

_SCORE_CACHE_MAX = 256
_SCORE_CACHE_TTL_S = 300.0

T = TypeVar("T")

AVAILABLE_CPU_RERANKERS: tuple[dict[str, str], ...] = (
    {
        "id": "cross-encoder/ms-marco-MiniLM-L-6-v2",
        "name": "MS-MARCO MiniLM L6 v2 (Fast CPU · ~80MB)",
        "description": "Ultra-fast English cross-encoder (~30-50ms for 15 candidates on CPU).",
    },
    {
        "id": "BAAI/bge-reranker-base",
        "name": "BGE Reranker Base (Higher Accuracy · ~280MB)",
        "description": "Stronger multilingual/narrative precision (~120ms for 15 candidates on CPU).",
    },
)


def reranker_config() -> dict[str, Any]:
    """Read live reranker settings from config.json."""
    import config as app_config

    ai = (app_config.get_config().get("ai") or {}) if hasattr(app_config, "get_config") else {}
    try:
        # BK-10: config validation gates the API write path, but a hand-edited
        # config.json can still carry a non-numeric string here; never raise
        # on the retrieval hot path.
        min_score = float(ai.get("rerankerMinScore", -5.5))
    except (TypeError, ValueError, OverflowError):
        min_score = -5.5
    return {
        "enabled": bool(ai.get("rerankerEnabled", True)),
        "model": str(ai.get("rerankerModel") or AVAILABLE_CPU_RERANKERS[0]["id"]),
        "min_score": min_score,
    }


class RerankerService:
    """Thread-safe lazy singleton hosting CPU CrossEncoder models by name."""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._models = OrderedDict()
                cls._instance._model_lock = threading.Lock()
                cls._instance._predict_lock = threading.Lock()
                cls._instance._score_cache = OrderedDict()
                cls._instance._cache_lock = threading.Lock()
        return cls._instance

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._score_cache.clear()

    @staticmethod
    def _cache_key(model_name: str, query: str, truncated_texts: Sequence[str]) -> str:
        h = hashlib.sha256()
        h.update(model_name.encode("utf-8", errors="ignore"))
        h.update(b"\x00")
        h.update(query.encode("utf-8", errors="ignore"))
        for t in truncated_texts:
            h.update(b"\x00")
            h.update(t.encode("utf-8", errors="ignore"))
        return h.hexdigest()

    def _get_model(self, model_name: str):
        if model_name in self._models:
            self._models.move_to_end(model_name)
            return self._models[model_name]
        with self._model_lock:
            if model_name in self._models:
                self._models.move_to_end(model_name)
                return self._models[model_name]
            logger.info("loading_reranker_model", model=model_name)
            from sentence_transformers import CrossEncoder

            model = CrossEncoder(model_name, device="cpu")
            self._models[model_name] = model
            # Bound retained CrossEncoders (audit A-6): at most 2 models
            # (the configured one + one alternate) live in process memory.
            while len(self._models) > 2:
                oldest = next(iter(self._models))
                if oldest == model_name:
                    break
                del self._models[oldest]
                logger.info("reranker_model_evicted", model=oldest)
            logger.info("reranker_model_loaded", model=model_name)
            return model

    def score_pairs(self, query: str, texts: Sequence[str], *, model_name: str | None = None) -> list[float]:
        if not query or not texts:
            return []
        cfg = reranker_config()
        target_model = model_name or cfg["model"]
        truncated = [t[:1000] for t in texts]
        key = self._cache_key(target_model, query, truncated)
        now = time.monotonic()
        with self._cache_lock:
            cached = self._score_cache.get(key)
            if cached is not None:
                ts, cached_scores = cached
                if now - ts < _SCORE_CACHE_TTL_S:
                    self._score_cache.move_to_end(key)
                    return list(cached_scores)
                del self._score_cache[key]

        model = self._get_model(target_model)
        pairs = [(query, t) for t in truncated]
        # Serialize CPU CrossEncoder inference so concurrent requests (e.g. system-prompt
        # preview + chat turn) don't thrash PyTorch/OpenMP threads into 100s+ stalls.
        with self._predict_lock:
            raw_scores = model.predict(pairs, show_progress_bar=False)
        scores = [float(s) for s in raw_scores]
        with self._cache_lock:
            self._score_cache[key] = (time.monotonic(), scores)
            self._score_cache.move_to_end(key)
            while len(self._score_cache) > _SCORE_CACHE_MAX:
                self._score_cache.popitem(last=False)
        return list(scores)

    def rerank(
        self,
        query: str,
        items: Sequence[T],
        *,
        text_fn: Callable[[T], str],
        limit: int = 5,
        min_score: float | None = None,
        model_name: str | None = None,
    ) -> list[tuple[T, float]]:
        """Score `items` against `query` and return top `limit` `(item, score)` pairs."""
        if not items:
            return []
        cfg = reranker_config()
        if not cfg["enabled"] or not (query or "").strip():
            return [(it, 0.0) for it in list(items)[:limit]]
        cutoff = cfg["min_score"] if min_score is None else float(min_score)
        try:
            texts = [text_fn(it) for it in items]
            scores = self.score_pairs(query, texts, model_name=model_name)
            ranked = sorted(zip(items, scores), key=lambda pair: pair[1], reverse=True)
            filtered = [(it, sc) for it, sc in ranked if sc >= cutoff]
            return filtered[:limit]
        except Exception as exc:
            logger.warning("reranker_failed_falling_back", error=str(exc))
            return [(it, 0.0) for it in list(items)[:limit]]


def get_reranker_service() -> RerankerService:
    return RerankerService()
