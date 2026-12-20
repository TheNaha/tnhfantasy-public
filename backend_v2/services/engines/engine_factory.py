"""
In-Process Engine Factory and Registry.

Manages the lifecycle, caching, and credential resolution for InProcessEngine instances
(ModalEngine, DirectComfyEngine, OpenAICompatLLMEngine, ModalLlamaCPPEngine, ModalTTSEngine).
Resolves credentials from provider DB models, .env.<provider_id> files, and system environment variables.
"""

import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from cachetools import LRUCache

from infrastructure.logging import get_logger
from core.config_utils import parse_positive_float
from services.engines.base import InProcessEngine
from services.engines.beam_engine import BeamEngine
from services.engines.direct_comfy_engine import DirectComfyEngine, DirectTTSEngine
from services.engines.llm_engine import (
    AnthropicLLMEngine,
    GoogleLLMEngine,
    ModalLlamaCPPEngine,
    OpenAICompatLLMEngine,
)
from services.engines.modal_engine import HAS_MODAL, ModalEngine
from services.engines.modal_tts_engine import ModalTTSEngine
from services.engines.hybrid_engine import HybridRemoteEngine
from services.engines.worker_transport_engines import (
    BeamLLMEngine,
    BeamTTSEngine,
    RemoteLLMEngine,
    RemoteTTSEngine,
)
from services.engines.registry import (
    resolve_provider_type,
    supports_setup as _registry_supports_setup,
)

logger = get_logger("engine_factory")

#: The Modal app and remote class that `deployables/modal/llm/app.py` declares
#: (`APP_NAME = "tnh-llm"`, `class ChatLLM`). Defined here as well so the
#: factory's fallback and the engine's own default cannot drift, which is the
#: same reason the registry owns provider-type routing rather than repeating it
#: in three call sites.
DEFAULT_MODAL_LLM_APP_NAME = "tnh-llm"
DEFAULT_MODAL_LLM_CLS_NAME = "ChatLLM"


# Engine instances cache credentials and resolved config, so entries age out:
# an out-of-band credential rotation (env-file edit without a process
# restart) self-heals at worst one TTL late. API-driven PATCH/DELETE calls
# invalidate_engine() for the immediate path. Frozen at import by design:
# changing COMFY_ENGINE_CACHE_TTL_SECONDS requires a process restart. Env-only
# like the other COMFY_* operational knobs.
ENGINE_CACHE_TTL_SECONDS = parse_positive_float(os.getenv("COMFY_ENGINE_CACHE_TTL_SECONDS"), 1800.0)
# The TTL is enforced by `get_engine`, not by the cache itself. A
# `TTLCache(ttl=…)` evicts silently — the entry disappears and nothing closes
# the engine's httpx/Modal client, so every provider leaked one client per TTL
# window. Removal now always goes through `invalidate_engine`,
# `clear_engine_cache`, or the age check below, all of which call
# `close_engine_when_idle` (idle-aware, so a streaming job is not aborted).
# `LRUCache` bounds the size; an eviction there is only reachable at 128
# simultaneous providers.
_ENGINE_CACHE: LRUCache = LRUCache(maxsize=128)
# Monotonic store time per provider, so the age check above is exact.
_ENGINE_STORED_AT: dict[str, float] = {}
# Guards the check-then-act on `_ENGINE_CACHE` in `get_engine()`. Without it
# two concurrent coroutines can both miss the cache and both construct (and
# load GPU models for) the same InProcessEngine — a resource leak and a
# wasted ~seconds of model loading on every duplicate race.
_ENGINE_CACHE_LOCK = threading.Lock()

# Locations to search for .env files
#
# The /comfyui path is where the Docker volume mount of the project root lives
# (read-only). Without it, per-provider credential files like .env.modal-zetsuke
# — which sit at the host project root — are invisible to the backend, and
# can_create_engine() returns False for the existing Modal/Beam providers.
# A non-existent path is harmless (Path.is_file() returns False).
_ENV_SEARCH_PATHS = [
    Path.cwd(),
    Path(__file__).resolve().parent.parent.parent,  # backend_v2/
    Path(__file__).resolve().parent.parent.parent.parent,  # comfyui stack root
    Path(os.getenv("COMFY_PROVIDER_ENV_PATH", "/comfyui")),
]


def _parse_env_file(file_path: Path) -> Dict[str, str]:
    """Parse a simple KEY=VALUE format .env file without external dependencies."""
    env_vars: Dict[str, str] = {}
    if not file_path.is_file():
        return env_vars

    try:
        with open(file_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, val = line.split("=", 1)
                    key = key.strip()
                    val = val.strip().strip("'\"")
                    if key:
                        env_vars[key] = val
    except Exception as exc:
        logger.warning("env_file_parse_error", path=str(file_path), error=str(exc))
    return env_vars


# Parsed provider env files, keyed by provider id -> (path, mtime_ns, vars).
# `can_create_engine` runs on async dispatch paths; without this every cache
# miss stat+parsed up to 12 files on the loop. Keyed on mtime so an edited
# credential file is picked up without a restart.
_PROVIDER_ENV_CACHE: dict[str, tuple[Path, int, Dict[str, str]]] = {}
_PROVIDER_ENV_CACHE_LOCK = threading.Lock()


def get_provider_env(provider_id: str) -> Dict[str, str]:
    """
    Search for .env.<provider_id> in candidate directories.
    Handles variations like '-' vs '_'.
    """
    candidates = [
        f".env.{provider_id}",
        f".env.{provider_id.replace('_', '-')}",
        f".env.{provider_id.replace('-', '_')}",
    ]
    found: Path | None = None
    for base_dir in _ENV_SEARCH_PATHS:
        for candidate in candidates:
            file_path = base_dir / candidate
            if file_path.is_file():
                found = file_path
                break
        if found is not None:
            break
    if found is None:
        return {}
    try:
        mtime_ns = found.stat().st_mtime_ns
    except OSError:
        return _parse_env_file(found)
    with _PROVIDER_ENV_CACHE_LOCK:
        cached = _PROVIDER_ENV_CACHE.get(provider_id)
        if cached is not None and cached[0] == found and cached[1] == mtime_ns:
            return dict(cached[2])
    parsed = _parse_env_file(found)
    with _PROVIDER_ENV_CACHE_LOCK:
        _PROVIDER_ENV_CACHE[provider_id] = (found, mtime_ns, parsed)
    return dict(parsed)


def can_create_engine(provider: Any) -> bool:
    """Check if the necessary credentials or URLs exist to construct an in-process engine.

    Routing (which provider identity maps to which engine type) lives in
    registry.resolve_provider_type — this function only checks that the
    credentials/URLs the resolved type needs are present.
    """
    if not provider:
        return False
    provider_id = getattr(provider, "id", "")
    provider_type = getattr(provider, "type", "")
    worker_type = getattr(provider, "worker_type", "")
    capabilities = getattr(provider, "capabilities", None) or []
    creds = getattr(provider, "credentials", None) or {}
    config = getattr(provider, "config", None) or {}
    env_vars = get_provider_env(provider_id)

    rtype = resolve_provider_type(provider_type, provider_id, worker_type, capabilities)
    if rtype is None:
        return False

    token_id = (
        creds.get("token_id")
        or creds.get("MODAL_TOKEN_ID")
        or env_vars.get("MODAL_TOKEN_ID")
        or env_vars.get("token_id")
        or os.getenv("MODAL_TOKEN_ID")
    )
    token_secret = (
        creds.get("token_secret")
        or creds.get("MODAL_TOKEN_SECRET")
        or env_vars.get("MODAL_TOKEN_SECRET")
        or env_vars.get("token_secret")
        or os.getenv("MODAL_TOKEN_SECRET")
    )

    # TTS: Modal credentials only.
    if rtype == "modal_tts":
        return bool(HAS_MODAL and token_id and token_secret)

    # Beam LLM/TTS: an API key and the endpoint, exactly like Beam image minus
    # the storage URL — these dialects stream their result rather than storing
    # it on a shared volume, so there is nothing to point a storage app at.
    if rtype in ("beam_llm", "beam_tts"):
        beam_key = (
            creds.get("api_key")
            or creds.get("BEAM_API_KEY")
            or env_vars.get("BEAM_API_KEY")
            or os.getenv("BEAM_API_KEY")
        )
        gpu_url = (
            config.get("gpu_url") or creds.get("gpu_url") or env_vars.get("BEAM_GPU_URL") or os.getenv("BEAM_GPU_URL")
        )
        return bool(beam_key and gpu_url)

    # Self-hosted containers: a service token and a URL. The same keys the image
    # agent sidecar uses, so a provider row written for one works for the other.
    if rtype in ("remote_llm", "remote_tts"):
        service_token = (
            creds.get("agent_token")
            or creds.get("token")
            or creds.get("remote_agent_token")
            or env_vars.get("AGENT_TOKEN")
            or env_vars.get("REMOTE_AGENT_TOKEN")
            or os.getenv("AGENT_TOKEN")
            or os.getenv("REMOTE_AGENT_TOKEN")
        )
        container_url = (
            config.get("base_url")
            or config.get("agent_url")
            or config.get("remote_agent_url")
            or config.get("url")
            or creds.get("base_url")
            or creds.get("agent_url")
            or creds.get("remote_agent_url")
            or env_vars.get("AGENT_URL")
            or env_vars.get("REMOTE_AGENT_URL")
            or env_vars.get("BASE_URL")
            or os.getenv("AGENT_URL")
            or os.getenv("REMOTE_AGENT_URL")
        )
        return bool(service_token and container_url)

    if rtype == "remote_hybrid":
        # remote_hybrid mirrors get_engine: base_url defaults to
        # http://localhost when none is configured, so a provider with only a
        # token is still constructible. Don't false-negative it here.
        service_token = (
            creds.get("agent_token")
            or creds.get("token")
            or creds.get("remote_agent_token")
            or env_vars.get("AGENT_TOKEN")
            or env_vars.get("REMOTE_AGENT_TOKEN")
            or os.getenv("AGENT_TOKEN")
            or os.getenv("REMOTE_AGENT_TOKEN")
        )
        return bool(service_token)

    # Direct ComfyUI (TTS dialect), same rule as direct_url: always
    # constructible, the URL defaults to localhost.
    if rtype == "direct_tts":
        return True

    # Hosted LLM: each wire protocol authenticates with its own key.
    # (Checked before the OpenAICompat base_url fallback so a stray
    # base_url can never misroute them to the wrong protocol.)
    if rtype == "anthropic":
        api_key = (
            creds.get("api_key")
            or creds.get("ANTHROPIC_API_KEY")
            or env_vars.get("ANTHROPIC_API_KEY")
            or os.getenv("ANTHROPIC_API_KEY")
        )
        return bool(api_key)
    if rtype == "google":
        api_key = (
            creds.get("api_key")
            or creds.get("GOOGLE_API_KEY")
            or env_vars.get("GOOGLE_API_KEY")
            or os.getenv("GOOGLE_API_KEY")
        )
        return bool(api_key)
    if rtype in ("openai_compat", "ollama"):
        base_url = (
            config.get("base_url")
            or config.get("api_base")
            or config.get("endpoint_url")
            or config.get("openai_api_base")
            or creds.get("base_url")
            or creds.get("api_base")
            or creds.get("endpoint_url")
            or env_vars.get("OPENAI_API_BASE")
            or env_vars.get("BASE_URL")
            or os.getenv("OPENAI_API_BASE")
        )
        return bool(base_url)

    # Serverless LLM (llama.cpp on Modal): Modal credentials. `modal_vllm` is
    # the legacy spelling of `modal_llm`; both reach this branch.
    if rtype in ("modal_vllm", "modal_llm"):
        return bool(HAS_MODAL and token_id and token_secret)

    # Modal image.
    if rtype == "modal":
        return bool(HAS_MODAL and token_id and token_secret)

    # Beam image (serverless REST + websocket, no modal package).
    if rtype == "beam":
        beam_key = (
            creds.get("api_key")
            or creds.get("BEAM_API_KEY")
            or env_vars.get("BEAM_API_KEY")
            or os.getenv("BEAM_API_KEY")
        )
        gpu_url = (
            config.get("gpu_url") or creds.get("gpu_url") or env_vars.get("BEAM_GPU_URL") or os.getenv("BEAM_GPU_URL")
        )
        storage_url = (
            config.get("storage_url")
            or creds.get("storage_url")
            or env_vars.get("BEAM_STORAGE_URL")
            or os.getenv("BEAM_STORAGE_URL")
        )
        return bool(beam_key and gpu_url and storage_url)

    # Direct ComfyUI (plain) or RemoteComfy (ComfyUI + agent sidecar).
    if rtype in ("direct_url", "remote_comfy"):
        # Parity with get_engine below which defaults unset URL to
        # http://localhost:8188: a Direct provider is always constructible.
        return True

    return False


def engine_supports_setup(provider: Any) -> bool:
    """Whether the in-process engine for this provider implements setup.

    Routing lives in registry.resolve_provider_type and the per-type verdict
    in registry.supports_setup — image engines and modal_vllm/modal_llm own
    storage that needs initialising; Direct is trivially true (setup_models
    is a no-op success without an agent); hosted LLM and TTS inherit the
    base setup_models which reports False.
    Callers must still gate on can_create_engine first.
    """
    if not provider:
        return False
    rtype = resolve_provider_type(
        getattr(provider, "type", ""),
        getattr(provider, "id", ""),
        getattr(provider, "worker_type", ""),
        getattr(provider, "capabilities", None) or [],
    )
    return _registry_supports_setup(rtype)


def _store_engine(provider_id: str, engine: InProcessEngine) -> InProcessEngine:
    """Cache `engine` under lock, returning any concurrently created entry."""
    evicted: InProcessEngine | None = None
    with _ENGINE_CACHE_LOCK:
        existing = _ENGINE_CACHE.get(provider_id)
        if existing is not None:
            close_engine_when_idle(engine)
            return existing
        # Evict the LRU entry ourselves so it is closed. Letting `LRUCache`
        # evict on assignment drops the engine silently, which is the leak this
        # cache's explicit removal paths exist to avoid.
        if len(_ENGINE_CACHE) >= _ENGINE_CACHE.maxsize:
            old_id, evicted = _ENGINE_CACHE.popitem()
            _ENGINE_STORED_AT.pop(old_id, None)
        _ENGINE_CACHE[provider_id] = engine
        _ENGINE_STORED_AT[provider_id] = time.monotonic()
    if evicted is not None:
        close_engine_when_idle(evicted)
    return engine


def get_engine(provider_id: Any, provider: Optional[Any] = None) -> Optional[InProcessEngine]:
    """
    Retrieve or construct an InProcessEngine instance for provider_id.
    Instances are cached by provider_id.
    """
    if hasattr(provider_id, "id") and not isinstance(provider_id, str):
        provider = provider_id
        provider_id = str(provider.id)

    # Check cache under lock to prevent a race where two threads both see a
    # cache miss and both construct an engine for the same provider.
    expired: InProcessEngine | None = None
    with _ENGINE_CACHE_LOCK:
        cached = _ENGINE_CACHE.get(provider_id)
        stored_at = _ENGINE_STORED_AT.get(provider_id)
        is_expired = (
            cached is not None and stored_at is not None and (time.monotonic() - stored_at) > ENGINE_CACHE_TTL_SECONDS
        )
        if is_expired:
            _ENGINE_CACHE.pop(provider_id, None)
            _ENGINE_STORED_AT.pop(provider_id, None)
            expired = cached
        elif cached is not None:
            # Returned while still holding the lock, so a concurrent
            # `invalidate_engine` cannot close it between here and the caller.
            return cached
    if expired is not None:
        # Credentials may have rotated out of band; drop (and close) the stale
        # engine before rebuilding. The cache itself never expires entries now,
        # precisely so this close is not skipped.
        close_engine_when_idle(expired)

    if provider is None:
        try:
            from infrastructure.deps import get_session_sync
            from infrastructure.repositories import ProviderRepository

            session = get_session_sync()
            try:
                repo = ProviderRepository(session)
                provider = repo.get(provider_id)
            finally:
                session.close()
        except Exception as exc:
            # A transient DB failure leaves `provider` None, so the engine is
            # built from empty type/worker/capabilities and resolved by the
            # registry's legacy id-prefix heuristics — then cached for the TTL.
            # That is a wrong engine serving a provider for 30 minutes; it must
            # not be a debug line.
            logger.warning(
                "engine_factory_db_lookup_failed",
                provider_id=provider_id,
                error=str(exc),
            )

    provider_type = getattr(provider, "type", "") if provider else ""
    worker_type = getattr(provider, "worker_type", "") if provider else ""
    capabilities = getattr(provider, "capabilities", None) or [] if provider else []
    creds = getattr(provider, "credentials", None) or {} if provider else {}
    config = getattr(provider, "config", None) or {} if provider else {}
    env_vars = get_provider_env(provider_id)

    # Single routing decision for all three entry points (can_create /
    # supports_setup / get_engine): registry owns the mapping, the blocks
    # below only construct.
    rtype = resolve_provider_type(provider_type, provider_id, worker_type, capabilities)
    if rtype is None:
        return None

    token_id = (
        creds.get("token_id")
        or creds.get("MODAL_TOKEN_ID")
        or env_vars.get("MODAL_TOKEN_ID")
        or env_vars.get("token_id")
        or os.getenv("MODAL_TOKEN_ID")
    )
    token_secret = (
        creds.get("token_secret")
        or creds.get("MODAL_TOKEN_SECRET")
        or env_vars.get("MODAL_TOKEN_SECRET")
        or env_vars.get("token_secret")
        or os.getenv("MODAL_TOKEN_SECRET")
    )

    # 1. TTS Provider
    if rtype == "modal_tts":
        if token_id and token_secret:
            app_name = (
                config.get("app_name")
                or env_vars.get("MODAL_TTS_APP_NAME")
                or os.getenv("MODAL_TTS_APP_NAME")
                or "comfy-modal-tts"
            )
            cls_name = (
                config.get("cls_name") or env_vars.get("MODAL_TTS_CLASS") or os.getenv("MODAL_TTS_CLASS") or "TTSWorker"
            )
            storage_cls_name = (
                config.get("storage_cls_name")
                or env_vars.get("MODAL_TTS_STORAGE_CLASS")
                or os.getenv("MODAL_TTS_STORAGE_CLASS")
                or "TTSFileStorage"
            )
            engine = ModalTTSEngine(
                provider_id=provider_id,
                token_id=token_id,
                token_secret=token_secret,
                app_name=app_name,
                cls_name=cls_name,
                storage_cls_name=storage_cls_name,
            )
            return _store_engine(provider_id, engine)

    # 2. LLM Provider (serverless llama.cpp, hosted APIs, OpenAI-compat local)
    if rtype in ("openai_compat", "ollama", "anthropic", "google", "modal_llm", "modal_vllm"):
        if rtype in ("modal_llm", "modal_vllm"):
            # `modal_vllm` is the legacy spelling of `modal_llm`; both reach
            # here so a row written before the rename keeps working.
            app_name = (
                config.get("app_name")
                or env_vars.get("MODAL_LLM_APP_NAME")
                or os.getenv("MODAL_LLM_APP_NAME")
                or DEFAULT_MODAL_LLM_APP_NAME
            )
            cls_name = (
                config.get("cls_name")
                or env_vars.get("MODAL_LLM_CLASS")
                or os.getenv("MODAL_LLM_CLASS")
                or DEFAULT_MODAL_LLM_CLS_NAME
            )
            engine = ModalLlamaCPPEngine(
                provider_id=provider_id,
                token_id=token_id,
                token_secret=token_secret,
                app_name=app_name,
                cls_name=cls_name,
                default_model=(
                    config.get("default_model")
                    or config.get("model")
                    or env_vars.get("LLM_MODEL")
                    or os.getenv("LLM_MODEL")
                    or "default-model"
                ),
                default_rp_model=(config.get("default_rp_model") or config.get("rp_model") or "rp"),
                default_util_model=(config.get("default_util_model") or config.get("util_model") or "util"),
                hf_token=(creds.get("hf_token") or env_vars.get("HF_TOKEN") or os.getenv("HF_TOKEN") or ""),
                civitai_token=(
                    creds.get("civitai_token") or env_vars.get("CIVITAI_TOKEN") or os.getenv("CIVITAI_TOKEN") or ""
                ),
            )
            return _store_engine(provider_id, engine)

        # Hosted LLM APIs get their own engines (correct wire protocol).
        # Checked before the OpenAICompat base_url fallback so a stray
        # base_url on the provider can never misroute them.
        if rtype == "anthropic":
            api_key = (
                creds.get("api_key")
                or creds.get("ANTHROPIC_API_KEY")
                or env_vars.get("ANTHROPIC_API_KEY")
                or os.getenv("ANTHROPIC_API_KEY")
            )
            if api_key:
                default_model = (
                    config.get("default_model")
                    or config.get("model")
                    or env_vars.get("ANTHROPIC_MODEL")
                    or "claude-3-5-sonnet-latest"
                )
                engine = AnthropicLLMEngine(
                    provider_id=provider_id,
                    api_key=api_key,
                    default_model=default_model,
                    default_rp_model=config.get("default_rp_model") or config.get("rp_model"),
                    default_util_model=config.get("default_util_model") or config.get("util_model"),
                )
                return _store_engine(provider_id, engine)
            return None

        if rtype == "google":
            api_key = (
                creds.get("api_key")
                or creds.get("GOOGLE_API_KEY")
                or env_vars.get("GOOGLE_API_KEY")
                or os.getenv("GOOGLE_API_KEY")
            )
            if api_key:
                default_model = (
                    config.get("default_model")
                    or config.get("model")
                    or env_vars.get("GOOGLE_MODEL")
                    or "gemini-2.0-flash"
                )
                engine = GoogleLLMEngine(
                    provider_id=provider_id,
                    api_key=api_key,
                    default_model=default_model,
                    default_rp_model=config.get("default_rp_model") or config.get("rp_model"),
                    default_util_model=config.get("default_util_model") or config.get("util_model"),
                )
                return _store_engine(provider_id, engine)
            return None

        # Row config wins over env: the UI-saved value must not be silently
        # overridden by a stale process/.env value (config-first, like every
        # other branch). Env remains the fallback for env-only deployments.
        base_url = (
            config.get("base_url")
            or config.get("api_base")
            or config.get("endpoint_url")
            or config.get("openai_api_base")
            or creds.get("base_url")
            or creds.get("api_base")
            or creds.get("endpoint_url")
            or env_vars.get("OPENAI_API_BASE")
            or env_vars.get("BASE_URL")
            or os.getenv("OPENAI_API_BASE")
        )
        if base_url:
            api_key = (
                creds.get("api_key")
                or creds.get("OPENAI_API_KEY")
                or env_vars.get("OPENAI_API_KEY")
                or env_vars.get("API_KEY")
                or os.getenv("OPENAI_API_KEY")
            )
            if not api_key and (provider_type == "ollama" or ":11434" in (base_url or "")):
                api_key = "ollama"
            default_model = (
                config.get("default_model")
                or config.get("model")
                or env_vars.get("OPENAI_MODEL")
                or env_vars.get("MODEL")
                or env_vars.get("LLM_MODEL")
                or os.getenv("LLM_MODEL")
                or "default-model"
            )
            engine = OpenAICompatLLMEngine(
                provider_id=provider_id,
                base_url=base_url,
                api_key=api_key,
                default_model=default_model,
                default_rp_model=config.get("default_rp_model") or config.get("rp_model"),
                default_util_model=config.get("default_util_model") or config.get("util_model"),
                reasoning_effort=config.get("reasoning_effort"),
            )
            return _store_engine(provider_id, engine)

    # 2b. Self-hosted containers for the LLM and TTS categories.
    if rtype in ("remote_llm", "remote_tts"):
        service_token = (
            creds.get("agent_token")
            or creds.get("token")
            or creds.get("remote_agent_token")
            or env_vars.get("AGENT_TOKEN")
            or env_vars.get("REMOTE_AGENT_TOKEN")
            or os.getenv("AGENT_TOKEN")
            or os.getenv("REMOTE_AGENT_TOKEN")
        )
        container_url = (
            config.get("base_url")
            or config.get("agent_url")
            or config.get("remote_agent_url")
            or config.get("url")
            or creds.get("base_url")
            or creds.get("agent_url")
            or creds.get("remote_agent_url")
            or env_vars.get("AGENT_URL")
            or env_vars.get("REMOTE_AGENT_URL")
            or env_vars.get("BASE_URL")
            or os.getenv("AGENT_URL")
            or os.getenv("REMOTE_AGENT_URL")
        )
        if not (service_token and container_url):
            return None
        if rtype == "remote_llm":
            engine = RemoteLLMEngine(
                provider_id=provider_id,
                agent_url=container_url,
                agent_token=service_token,
                default_model=(
                    config.get("default_model")
                    or config.get("model")
                    or env_vars.get("LLM_MODEL")
                    or os.getenv("LLM_MODEL")
                    or "default"
                ),
                default_rp_model=(config.get("default_rp_model") or config.get("rp_model") or "rp"),
                default_util_model=(config.get("default_util_model") or config.get("util_model") or "util"),
            )
        else:
            engine = RemoteTTSEngine(
                provider_id=provider_id,
                agent_url=container_url,
                agent_token=service_token,
                default_voice=(
                    config.get("default_voice")
                    or config.get("voice")
                    or env_vars.get("TTS_DEFAULT_VOICE")
                    or os.getenv("TTS_DEFAULT_VOICE")
                    or ""
                ),
            )
        return _store_engine(provider_id, engine)

    # 2b2. Remote Hybrid Engine (unified Image + LLM + TTS on a single node)
    if rtype == "remote_hybrid":
        base_url = (
            config.get("base_url")
            or config.get("agent_url")
            or config.get("url")
            or creds.get("base_url")
            or creds.get("agent_url")
            or env_vars.get("AGENT_URL")
            or env_vars.get("BASE_URL")
            or os.getenv("AGENT_URL")
            or "http://localhost"
        )
        service_token = (
            creds.get("agent_token")
            or creds.get("token")
            or creds.get("remote_agent_token")
            or env_vars.get("AGENT_TOKEN")
            or env_vars.get("REMOTE_AGENT_TOKEN")
            or os.getenv("AGENT_TOKEN")
            or os.getenv("REMOTE_AGENT_TOKEN")
            or ""
        )
        engine = HybridRemoteEngine(
            provider_id=provider_id,
            base_url=base_url,
            agent_token=service_token,
            comfy_url=config.get("comfy_url") or creds.get("comfy_url"),
            agent_url=config.get("agent_url") or creds.get("agent_url"),
            llm_url=config.get("llm_url") or creds.get("llm_url"),
            comfy_port=int(config.get("comfy_port") or 8188),
            agent_port=int(config.get("agent_port") or 8001),
            llm_port=int(config.get("llm_port") or 8003),
            concurrency_policy=config.get("concurrency_policy") or "auto",
            hf_token=(creds.get("hf_token") or env_vars.get("HF_TOKEN") or os.getenv("HF_TOKEN") or ""),
            civitai_token=(
                creds.get("civitai_token") or env_vars.get("CIVITAI_TOKEN") or os.getenv("CIVITAI_TOKEN") or ""
            ),
            default_model=(
                config.get("default_model")
                or config.get("model")
                or env_vars.get("LLM_MODEL")
                or os.getenv("LLM_MODEL")
                or "default"
            ),
            default_rp_model=(config.get("default_rp_model") or config.get("rp_model") or "rp"),
            default_util_model=(config.get("default_util_model") or config.get("util_model") or "util"),
        )
        return _store_engine(provider_id, engine)

    # 2c. Beam LLM/TTS. Shares everything with Beam image except the frame
    # dialect, which lives on the subclass.
    if rtype in ("beam_llm", "beam_tts"):
        beam_key = (
            creds.get("api_key")
            or creds.get("BEAM_API_KEY")
            or env_vars.get("BEAM_API_KEY")
            or os.getenv("BEAM_API_KEY")
        )
        gpu_url = (
            config.get("gpu_url") or creds.get("gpu_url") or env_vars.get("BEAM_GPU_URL") or os.getenv("BEAM_GPU_URL")
        )
        if not (beam_key and gpu_url):
            return None
        engine_cls = BeamLLMEngine if rtype == "beam_llm" else BeamTTSEngine
        engine = engine_cls(
            provider_id=provider_id,
            api_key=beam_key,
            gpu_url=gpu_url,
            workspace_id=(
                creds.get("workspace_id")
                or config.get("workspace_id")
                or env_vars.get("BEAM_WORKSPACE_ID")
                or os.getenv("BEAM_WORKSPACE_ID")
                or ""
            ),
            gpu_type=(
                config.get("gpu_type")
                or creds.get("gpu_type")
                or env_vars.get("BEAM_GPU_TYPE")
                or os.getenv("BEAM_GPU_TYPE")
                or "RTX4090"
            ),
            default_model=(config.get("default_model") or config.get("model") or ""),
            default_rp_model=(config.get("default_rp_model") or config.get("rp_model") or ""),
            default_util_model=(config.get("default_util_model") or config.get("util_model") or ""),
            default_voice=(config.get("default_voice") or config.get("voice") or ""),
        )
        return _store_engine(provider_id, engine)

    # 2d. Direct ComfyUI speaking the TTS dialect.
    if rtype == "direct_tts":
        comfy_url = (
            config.get("comfy_url")
            or config.get("comfyui_url")
            or creds.get("comfy_url")
            or env_vars.get("COMFYUI_URL")
            or os.getenv("COMFYUI_URL")
            or "http://localhost:8188"
        )
        agent_url = (
            config.get("agent_url")
            or config.get("remote_agent_url")
            or env_vars.get("AGENT_URL")
            or os.getenv("AGENT_URL")
            or ""
        )
        agent_token = (
            creds.get("agent_token")
            or creds.get("remote_agent_token")
            or env_vars.get("AGENT_TOKEN")
            or os.getenv("AGENT_TOKEN")
            or ""
        )
        engine = DirectTTSEngine(
            provider_id=provider_id,
            comfy_url=comfy_url,
            api_key=(
                creds.get("comfyui_api_key")
                or creds.get("api_key")
                or config.get("comfyui_api_key")
                or env_vars.get("COMFYUI_API_KEY")
                or os.getenv("COMFYUI_API_KEY")
                or ""
            ),
            agent_url=agent_url,
            agent_token=agent_token,
            default_voice=(config.get("default_voice") or config.get("voice") or ""),
        )
        return _store_engine(provider_id, engine)

    # 3. Modal Image Provider
    if rtype == "modal":
        app_name = (
            config.get("app_name")
            or env_vars.get("MODAL_APP_NAME")
            or os.getenv("MODAL_APP_NAME")
            or "comfy-modal-stack"
        )
        hf_token = creds.get("hf_token") or env_vars.get("HF_TOKEN") or os.getenv("HF_TOKEN")
        civitai_token = creds.get("civitai_token") or env_vars.get("CIVITAI_TOKEN") or os.getenv("CIVITAI_TOKEN")
        if token_id and token_secret:
            engine = ModalEngine(
                provider_id=provider_id,
                token_id=token_id,
                token_secret=token_secret,
                app_name=app_name,
                hf_token=hf_token,
                civitai_token=civitai_token,
                fast_mode_enabled=bool(config.get("fast_mode_enabled")),
                fast_class_name=str(config.get("fast_class_name") or "ComfyUIFastStable"),
            )
            return _store_engine(provider_id, engine)

    # 3b. Beam Image Provider (serverless REST + websocket, no modal package)
    if rtype == "beam":
        beam_key = (
            creds.get("api_key")
            or creds.get("BEAM_API_KEY")
            or env_vars.get("BEAM_API_KEY")
            or os.getenv("BEAM_API_KEY")
        )
        gpu_url = (
            config.get("gpu_url") or creds.get("gpu_url") or env_vars.get("BEAM_GPU_URL") or os.getenv("BEAM_GPU_URL")
        )
        gpu_url_fast = (
            config.get("gpu_url_fast")
            or creds.get("gpu_url_fast")
            or env_vars.get("BEAM_FAST_GPU_URL")
            or os.getenv("BEAM_FAST_GPU_URL")
            or ""
        )
        storage_url = (
            config.get("storage_url")
            or creds.get("storage_url")
            or env_vars.get("BEAM_STORAGE_URL")
            or os.getenv("BEAM_STORAGE_URL")
        )
        download_url = (
            config.get("download_url")
            or creds.get("download_url")
            or env_vars.get("BEAM_DOWNLOAD_URL")
            or os.getenv("BEAM_DOWNLOAD_URL")
            or ""
        )
        extractor_url = (
            config.get("extractor_url")
            or creds.get("extractor_url")
            or env_vars.get("BEAM_EXTRACTOR_URL")
            or os.getenv("BEAM_EXTRACTOR_URL")
            or ""
        )
        workspace_id = (
            creds.get("workspace_id")
            or config.get("workspace_id")
            or env_vars.get("BEAM_WORKSPACE_ID")
            or os.getenv("BEAM_WORKSPACE_ID")
            or ""
        )
        hf_token = creds.get("hf_token") or env_vars.get("HF_TOKEN") or os.getenv("HF_TOKEN") or ""
        civitai_token = creds.get("civitai_token") or env_vars.get("CIVITAI_TOKEN") or os.getenv("CIVITAI_TOKEN") or ""
        if beam_key and gpu_url and storage_url:
            engine = BeamEngine(
                provider_id=provider_id,
                api_key=beam_key,
                workspace_id=workspace_id,
                gpu_url=gpu_url,
                storage_url=storage_url,
                download_url=download_url,
                extractor_url=extractor_url,
                hf_token=hf_token,
                gpu_url_fast=gpu_url_fast,
                fast_gpu_type=(
                    config.get("fast_gpu_type")
                    or creds.get("fast_gpu_type")
                    or env_vars.get("BEAM_FAST_GPU_TYPE")
                    or os.getenv("BEAM_FAST_GPU_TYPE")
                    or "A100"
                ),
                civitai_token=civitai_token,
                gpu_type=(
                    config.get("gpu_type")
                    or creds.get("gpu_type")
                    or env_vars.get("BEAM_GPU_TYPE")
                    or os.getenv("BEAM_GPU_TYPE")
                    or "RTX4090"
                ),
            )
            return _store_engine(provider_id, engine)
        return None

    # 4. Direct Comfy Provider (plain, or + agent sidecar for remote_comfy)
    if rtype in ("direct_url", "remote_comfy"):
        comfy_url = (
            config.get("comfy_url")
            or config.get("comfyui_url")
            or config.get("endpoint_url")
            or creds.get("comfy_url")
            or creds.get("endpoint_url")
            or env_vars.get("COMFYUI_URL")
            or os.getenv("COMFYUI_URL")
            or "http://localhost:8188"
        )
        api_key = (
            creds.get("api_key")
            or creds.get("comfyui_api_key")
            or creds.get("agent_api_key")
            or config.get("api_key")
            or config.get("comfyui_api_key")
            or env_vars.get("COMFYUI_API_KEY")
            or os.getenv("COMFYUI_API_KEY")
        )
        stall_timeout_raw = config.get("stall_timeout") or env_vars.get("COMFYUI_STALL_TIMEOUT", 300.0)
        try:
            stall_timeout = float(stall_timeout_raw)
        except (TypeError, ValueError):
            logger.warning(
                "engine_factory_stall_timeout_invalid",
                provider_id=provider_id,
                raw=stall_timeout_raw,
            )
            stall_timeout = 300.0
        agent_url = (
            config.get("agent_url")
            or config.get("remote_agent_url")
            or creds.get("agent_url")
            or creds.get("remote_agent_url")
            or env_vars.get("REMOTE_AGENT_URL")
            or env_vars.get("COMFYUI_AGENT_URL")
            or os.getenv("REMOTE_AGENT_URL")
            or ""
        )
        agent_token = (
            creds.get("agent_token")
            or creds.get("remote_agent_token")
            or config.get("agent_token")
            or config.get("remote_agent_token")
            or env_vars.get("REMOTE_AGENT_TOKEN")
            or env_vars.get("COMFYUI_AGENT_TOKEN")
            or os.getenv("REMOTE_AGENT_TOKEN")
            or ""
        )
        if not agent_url and (
            provider_type == "remote_comfy" or "remote_comfy" in provider_id or "remote-comfy" in provider_id
        ):
            # The old remote_comfy container defaulted REMOTE_AGENT_URL to
            # http://localhost:8001. An empty agent_url silently degrades the
            # engine to the direct_url shape (no mutation support, empty
            # agent listings read as success); keep the old default and say
            # so loudly instead.
            agent_url = "http://localhost:8001"
            logger.warning(
                "engine_factory_agent_url_default",
                provider_id=provider_id,
                agent_url=agent_url,
            )

        engine = DirectComfyEngine(
            provider_id=provider_id,
            comfy_url=comfy_url,
            api_key=api_key,
            stall_timeout=stall_timeout,
            agent_url=agent_url,
            agent_token=agent_token,
            hf_token=(creds.get("hf_token") or env_vars.get("HF_TOKEN") or os.getenv("HF_TOKEN") or ""),
            civitai_token=(
                creds.get("civitai_token") or env_vars.get("CIVITAI_TOKEN") or os.getenv("CIVITAI_TOKEN") or ""
            ),
        )
        return _store_engine(provider_id, engine)

    return None


def register_engine(provider_id: str, engine: InProcessEngine) -> None:
    """Manually register an in-process engine (e.g. for testing)."""
    with _ENGINE_CACHE_LOCK:
        _ENGINE_CACHE[provider_id] = engine
        # Match `_store_engine`, so a registered engine ages like a built one.
        _ENGINE_STORED_AT[provider_id] = time.monotonic()


#: Close tasks awaiting completion. `loop.create_task(close())` on its own holds
#: only a weak reference, so the coroutine could be collected before the loop ran
#: it — the same hazard the queue documents for its workers. Holding the result
#: here keeps the close alive; the set is pruned on completion.
_closing_tasks: set = set()

#: Engines that were invalidated while a job was still streaming through them.
#: Dropping the cache entry without closing would strand the old client; closing
#: it would abort the in-flight stream and re-bill a generation that already ran.
#: These are closed by `drain_pending_engine_closes`, which base.run_inference's
#: finally block calls when the job's engine goes idle.
_pending_close: Dict[int, Any] = {}
_pending_close_lock = threading.Lock()


def _close_engine(engine) -> None:
    close = getattr(engine, "close", None)
    if close is None:
        return
    import asyncio

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            asyncio.run(close())
        except Exception as exc:
            logger.warning("engine_close_failed_sync", error=str(exc))
        return
    try:
        task = loop.create_task(close())
        _closing_tasks.add(task)
        task.add_done_callback(_closing_tasks.discard)
    except Exception as exc:
        logger.warning("engine_close_task_failed", error=str(exc))


def close_engine_when_idle(engine) -> None:
    """Close `engine` once no job is streaming through it. Safe mid-flight.

    An engine being invalidated while a job runs cannot simply be closed: its
    httpx client is the connection the job's stream is travelling on, so closing
    it aborts the job, and the provider has already been paid for the
    generation. The cache entry is dropped immediately (so no new work uses it)
    and the close is deferred to the point the last job finishes — which is what
    `run_inference`'s `finally` in `base.py` reports through.
    """
    if engine is None:
        return
    if not _engine_has_active_jobs(engine):
        _close_engine(engine)
        return
    key = id(engine)
    with _pending_close_lock:
        if key not in _pending_close:
            _pending_close[key] = engine
    logger.info(
        "engine_close_deferred_to_idle",
        provider_id=getattr(engine, "provider_id", None),
    )


def _engine_has_active_jobs(engine) -> bool:
    active = getattr(engine, "_active_jobs", None)
    return bool(active)


def drain_pending_engine_closes(engine) -> None:
    """Close `engine` if its invalidation was deferred and it is now idle.

    Called from base.run_inference's finally block for the engine that just
    finished a job.
    """
    key = id(engine)
    with _pending_close_lock:
        if key not in _pending_close:
            return
        if _engine_has_active_jobs(engine):
            return
        del _pending_close[key]
    _close_engine(engine)


def clear_engine_cache() -> None:
    """Clear all cached engine instances, closing any HTTP clients.

    Engines with a job still streaming are deferred rather than closed, per
    `close_engine_when_idle`. This is the shutdown path — it is also how a
    provider deleted mid-generation eventually frees its client.
    """
    with _ENGINE_CACHE_LOCK:
        for engine in list(_ENGINE_CACHE.values()):
            close_engine_when_idle(engine)
        _ENGINE_CACHE.clear()
        _ENGINE_STORED_AT.clear()


def invalidate_engine(provider_id: str) -> None:
    """Drop one provider's cached engine so the next use rebuilds it.

    Call after credential/config rotation (provider PATCH, token refresh):
    a cached engine otherwise keeps serving with stale credentials until
    the cache TTL expires. (Unbuilt engines are never cached, so a failed
    `get_engine` returning None is *not* sticky — only successful builds
    need invalidating.) The load-balancer health entry goes with it so the
    next dispatch re-probes instead of trusting a verdict for the old config.
    """
    with _ENGINE_CACHE_LOCK:
        _stale = _ENGINE_CACHE.pop(provider_id, None)
        _ENGINE_STORED_AT.pop(provider_id, None)
    if _stale is not None:
        # Idle-aware: closes now when nothing is streaming, defers to job
        # completion otherwise. The plain close here used to abort an in-flight
        # generation (the provider had already been paid) and drop the task it
        # created to do it.
        close_engine_when_idle(_stale)
    try:
        from services.load_balancer import _provider_health_cache, _capability_cache

        # _check_provider_health writes both the bare key and per-task-type
        # keys (image/llm/tts). Pop all of them so a just-rotated provider is
        # re-probed for every modality instead of trusting a stale verdict for
        # up to the 15s TTL.
        for task_type in (None, "image", "llm", "tts"):
            key = f"in_process:{provider_id}" if task_type is None else f"in_process:{provider_id}:{task_type}"
            _provider_health_cache.pop(key, None)
        # Capability cache is keyed by provider id; stale sampler/scheduler
        # capabilities can select a provider for a job it cannot run.
        _capability_cache.pop(provider_id, None)
    except Exception as exc:
        logger.warning(
            "invalidate_engine_cache_clear_failed",
            provider_id=provider_id,
            error=str(exc),
        )
    # The cached ComfyUI node graph goes with it. This is the one place every
    # runtime change funnels through (provider PATCH, token refresh), and the
    # graph cache had no caller for it at all — its own docstring named this
    # path — so a provider that came back from a restart with a different
    # install served the pre-restart `/object_info` for the full TTL, and the
    # user composed against a node that was no longer there.
    try:
        from api.routes.nodes import invalidate_object_info_cache

        invalidate_object_info_cache(provider_id)
    except Exception as exc:
        # Never let a cache-clearing path fail a config update.
        logger.debug(
            "invalidate_object_info_cache_failed",
            provider_id=provider_id,
            error=str(exc),
        )
