"""Multi-backend Embedding Service supporting both remote OpenAI-compatible models
(e.g. OmniRoute -> gemini/gemini-embedding-2 at full native dimensions) and local CPU
sentence-transformers models (default: BAAI/bge-small-en-v1.5, 384-dim).
"""

from __future__ import annotations

import hashlib
import os
import random
import threading
import time
from collections import OrderedDict
from typing import Any, Sequence

import httpx
import structlog

logger = structlog.get_logger(__name__)

_QUERY_CACHE_MAX = 256
_QUERY_CACHE_TTL_S = 300.0

DEFAULT_LOCAL_EMBEDDING_MODEL = os.environ.get("COMFY_EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")


def _resolve_provider_connection(session: Any, provider_id: str | None) -> tuple[str, str]:
    """Resolve `(base_url, api_key)` for a configured OpenAI-compatible provider (e.g. omniroute)."""
    if not provider_id or session is None:
        return "", ""
    from sqlmodel import select

    from core.entities import Provider

    prov = session.exec(select(Provider).where(Provider.id == provider_id)).first()
    if prov is None:
        return "", ""

    # 1. Preferred: reuse the live InProcessEngine constructed by engine_factory
    #    (it already resolves provider env files, auth_config, and aliases).
    try:
        from services.engines.engine_factory import get_engine, get_provider_env

        eng = get_engine(provider_id, prov)
        if eng is not None:
            eng_url = str(getattr(eng, "base_url", None) or getattr(eng, "url", None) or "").strip().rstrip("/")
            eng_key = str(getattr(eng, "api_key", None) or "").strip()
            if eng_url and eng_key:
                return eng_url, eng_key
        env = get_provider_env(provider_id) or {}
        env_key = str(env.get("api_key") or env.get("openai_api_key") or env.get("API_KEY") or "").strip()
        if env_key:
            d = prov.model_dump()
            cfg = d.get("config") or {}
            base = str(d.get("url") or cfg.get("base_url") or cfg.get("endpoint") or "").strip().rstrip("/")
            if base:
                return base, env_key
    except Exception:
        pass

    d = prov.model_dump()
    cfg = d.get("config") or {}
    base = str(d.get("url") or cfg.get("base_url") or cfg.get("endpoint") or "").strip().rstrip("/")
    api_key = str(cfg.get("api_key") or d.get("api_key") or "").strip()
    return base, api_key


class EmbeddingService:
    """Thread-safe multi-model embedding service (local CPU + remote OpenAI-compatible)."""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._model = None
                cls._instance._models = OrderedDict()
                cls._instance._model_name = DEFAULT_LOCAL_EMBEDDING_MODEL
                cls._instance._dimension = None
                cls._instance._model_lock = threading.Lock()
                cls._instance._query_cache = OrderedDict()
                cls._instance._cache_lock = threading.Lock()
        return cls._instance

    def clear_query_cache(self) -> None:
        with self._cache_lock:
            self._query_cache.clear()

    def _get_local_model(self, model_name: str | None = None):
        target = model_name or self._model_name
        # The default model's instance lives on `self._model` (set when the
        # default finishes loading, and swappable in tests). Consult it first
        # for the default target so a swapped model is honoured instead of
        # silently loading the real one.
        if target == self._model_name and self._model is not None:
            return self._model
        if target in self._models:
            self._models.move_to_end(target)
            return self._models[target]
        with self._model_lock:
            if target in self._models:
                self._models.move_to_end(target)
                return self._models[target]
            logger.info("loading_embedding_model", model=target)
            try:
                from sentence_transformers import SentenceTransformer

                model = SentenceTransformer(target, device="cpu")
                self._models[target] = model
                # Bound retained CPU models (audit A-6): model_name is
                # caller-supplied via space creation; without a cap each
                # distinct name pins a SentenceTransformer for process life.
                while len(self._models) > 2:
                    oldest = next(iter(self._models))
                    if oldest == target:
                        break
                    del self._models[oldest]
                    logger.info("embedding_model_evicted", model=oldest)
                if target == self._model_name:
                    self._model = model
                    self._dimension = model.get_sentence_embedding_dimension()
                logger.info("embedding_model_loaded", model=target, dim=model.get_sentence_embedding_dimension())
                return model
            except Exception as e:
                logger.error("embedding_model_load_failed", model=target, error=str(e))
                raise RuntimeError(f"Failed to load embedding model '{target}': {e}") from e

    def _get_model(self):
        return self._get_local_model(self._model_name)

    def generate_embedding(self, text: str, *, model_name: str | None = None) -> list[float]:
        """Generate a single local CPU embedding vector (backwards-compatible default)."""
        if not text or not text.strip():
            return []
        target = model_name or self._model_name
        h = hashlib.sha256()
        h.update(target.encode("utf-8", errors="ignore"))
        h.update(b"\x00")
        h.update(text.encode("utf-8", errors="ignore"))
        key = h.hexdigest()
        now = time.monotonic()
        with self._cache_lock:
            cached = self._query_cache.get(key)
            if cached is not None:
                ts, cached_vec = cached
                if now - ts < _QUERY_CACHE_TTL_S:
                    self._query_cache.move_to_end(key)
                    return list(cached_vec)
                del self._query_cache[key]

        model = self._get_local_model(model_name)
        embedding = model.encode(text, normalize_embeddings=True)
        vec = embedding.tolist()
        with self._cache_lock:
            self._query_cache[key] = (time.monotonic(), vec)
            self._query_cache.move_to_end(key)
            while len(self._query_cache) > _QUERY_CACHE_MAX:
                self._query_cache.popitem(last=False)
        return list(vec)

    def generate_embeddings(self, texts: list[str], *, model_name: str | None = None) -> list[list[float]]:
        """Generate a batch of local CPU embedding vectors.

        Blank entries get a zero vector of the model's dimension (never an
        encoding of "") so a batch stays positionally aligned with its input;
        the single-text path returns [] instead (backwards-compatible).
        """
        if not texts:
            return []
        live = [i for i, t in enumerate(texts) if t and t.strip()]
        if not live:
            # Still need the dimension — but only load the model if we must answer.
            model = self._get_local_model(model_name)
            dim = self._dimension or model.get_sentence_embedding_dimension()
            return [[0.0] * dim for _ in texts]

        def _rows(encoded):
            # SentenceTransformer returns an ndarray; tolerate plain lists too.
            rows = encoded.tolist() if hasattr(encoded, "tolist") else encoded
            return [[float(v) for v in row] for row in rows]

        model = self._get_local_model(model_name)
        if len(live) == len(texts):
            return _rows(model.encode(texts, normalize_embeddings=True))
        dim = self._dimension or model.get_sentence_embedding_dimension()
        encoded = _rows(model.encode([texts[i] for i in live], normalize_embeddings=True))
        encoded_by_index = dict(zip(live, encoded))
        return [encoded_by_index[i] if i in encoded_by_index else [0.0] * dim for i in range(len(texts))]

    def generate_remote_embeddings(
        self,
        session: Any,
        *,
        provider_id: str,
        model_name: str,
        texts: Sequence[str],
        timeout: float = 60.0,
        max_retries: int = 5,
        retry_base_delay: float = 1.0,
    ) -> list[list[float]]:
        """Call an OpenAI-compatible `/v1/embeddings` endpoint with retry + backoff.

        Retries transient failures (429, 5xx, timeouts, transport errors) with
        exponential backoff + jitter, honoring `Retry-After` when present.
        Permanent 4xx errors (400, 401, 403, 404, 422) fail fast.
        """
        if not texts:
            return []
        base, api_key = _resolve_provider_connection(session, provider_id)
        if not base:
            raise RuntimeError(f"Provider '{provider_id}' has no base URL configured")
        url = f"{base}/embeddings" if base.endswith("/v1") else f"{base}/v1/embeddings"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        retryable_statuses = {429, 500, 502, 503, 504}
        attempts = max(1, int(max_retries) + 1)

        out: list[list[float]] = []
        batch_size = 12
        with httpx.Client(timeout=timeout) as client:
            for i in range(0, len(texts), batch_size):
                chunk = [t[:6000] if t else " " for t in texts[i : i + batch_size]]
                last_exc: Exception | None = None
                chunk_vecs: list[list[float]] | None = None
                for attempt in range(attempts):
                    try:
                        resp = client.post(url, json={"model": model_name, "input": chunk}, headers=headers)
                        if resp.status_code != 200:
                            err = RuntimeError(
                                f"Remote embeddings failed ({resp.status_code}) on {provider_id}/{model_name}: {resp.text[:200]}"
                            )
                            if resp.status_code in retryable_statuses and attempt + 1 < attempts:
                                last_exc = err
                                ra_raw = resp.headers.get("Retry-After")
                                delay = min(retry_base_delay * (2**attempt), 15.0)
                                if ra_raw:
                                    try:
                                        delay = min(max(float(ra_raw), 0.1), 15.0)
                                    except ValueError:
                                        pass
                                delay += random.uniform(0.05, 0.25)
                                logger.warning(
                                    "remote_embeddings_retrying",
                                    provider_id=provider_id,
                                    model_name=model_name,
                                    status_code=resp.status_code,
                                    attempt=attempt + 1,
                                    max_attempts=attempts,
                                    delay_seconds=round(delay, 2),
                                )
                                time.sleep(delay)
                                continue
                            raise err
                        data = resp.json().get("data") or []
                        data_sorted = sorted(data, key=lambda item: int(item.get("index", 0)))
                        parsed: list[list[float]] = []
                        for item in data_sorted:
                            vec = item.get("embedding")
                            if not isinstance(vec, list) or not vec:
                                raise RuntimeError(
                                    f"Invalid embedding vector returned by {provider_id}/{model_name}"
                                )
                            parsed.append([float(x) for x in vec])
                        if not parsed:
                            raise RuntimeError(f"Empty embedding batch returned by {provider_id}/{model_name}")
                        chunk_vecs = parsed
                        break
                    except (httpx.TimeoutException, httpx.TransportError, RuntimeError) as exc:
                        is_permanent = (
                            isinstance(exc, RuntimeError)
                            and "Remote embeddings failed (" in str(exc)
                            and not any(f"({sc})" in str(exc) for sc in retryable_statuses)
                        )
                        if is_permanent or attempt + 1 >= attempts:
                            raise
                        last_exc = exc
                        delay = min(retry_base_delay * (2**attempt), 15.0) + random.uniform(0.05, 0.25)
                        logger.warning(
                            "remote_embeddings_retrying",
                            provider_id=provider_id,
                            model_name=model_name,
                            error=str(exc)[:140],
                            attempt=attempt + 1,
                            max_attempts=attempts,
                            delay_seconds=round(delay, 2),
                        )
                        time.sleep(delay)
                if chunk_vecs is None:
                    raise last_exc or RuntimeError(f"Remote embeddings failed on {provider_id}/{model_name}")
                out.extend(chunk_vecs)
        return out

    def embed_for_space(
        self,
        session: Any,
        space: Any,
        texts: Sequence[str],
        *,
        timeout: float | None = None,
        max_retries: int | None = None,
        retry_base_delay: float | None = None,
    ) -> list[list[float]]:
        """Generate vectors for an `EmbeddingSpace` (remote OpenAI-compatible or local CPU)."""
        if not texts:
            return []
        backend = getattr(space, "backend", "local_sentence_transformers")
        provider_id = str(getattr(space, "provider_id", "") or "")
        model_name = str(getattr(space, "model_name", DEFAULT_LOCAL_EMBEDDING_MODEL))
        cache_key: str | None = None
        if len(texts) == 1 and texts[0] and texts[0].strip():
            h = hashlib.sha256()
            h.update(f"{backend}\x00{provider_id}\x00{model_name}\x00".encode("utf-8", errors="ignore"))
            h.update(texts[0].encode("utf-8", errors="ignore"))
            cache_key = h.hexdigest()
            now = time.monotonic()
            with self._cache_lock:
                cached = self._query_cache.get(cache_key)
                if cached is not None:
                    ts, cached_vec = cached
                    if now - ts < _QUERY_CACHE_TTL_S:
                        self._query_cache.move_to_end(cache_key)
                        return [list(cached_vec)]
                    del self._query_cache[cache_key]

        if backend == "openai_compatible":
            vecs = self.generate_remote_embeddings(
                session,
                provider_id=provider_id,
                model_name=model_name,
                texts=texts,
                timeout=timeout if timeout is not None else 60.0,
                max_retries=5 if max_retries is None else max_retries,
                retry_base_delay=1.0 if retry_base_delay is None else retry_base_delay,
            )
        else:
            vecs = self.generate_embeddings(list(texts), model_name=model_name)

        if cache_key is not None and len(vecs) == 1 and vecs[0]:
            with self._cache_lock:
                self._query_cache[cache_key] = (time.monotonic(), list(vecs[0]))
                self._query_cache.move_to_end(cache_key)
                while len(self._query_cache) > _QUERY_CACHE_MAX:
                    self._query_cache.popitem(last=False)
        return vecs

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            self._get_model()
        return int(self._dimension or 384)


def get_embedding_service() -> EmbeddingService:
    return EmbeddingService()
