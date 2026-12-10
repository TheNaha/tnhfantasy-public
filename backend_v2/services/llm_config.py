"""Shared LLM configuration helpers used by chats, stories, and world integration."""

import json
import os
import threading
from dataclasses import dataclass
from typing import Any

from sqlmodel import Session, select

from core.entities import Provider
from core.exceptions import ServiceUnavailableError
from infrastructure.logging import get_logger

_CONFIG_PATH = os.path.join(os.environ.get("DATA_DIR", "/data"), "llm_config.json")

_DEFAULT_MODEL_FALLBACK = "default"

# Cache for _read_config(). get_default_llm_model() runs inside async handlers on
# every chat message, story continue, suggest and impersonate, and each call was
# a blocking open()+json.load() on the event loop. The file only changes when the
# user picks a different default, which goes through set_default_provider() and
# invalidates the cache, so a stat()-based mtime check is enough to stay correct
# if anything else writes the file.
_read_cache: dict[str, Any] = {"mtime": None, "data": None}

# Serializes set_default_provider / set_active_models so two concurrent calls
# cannot read the same llm_config.json, merge differently, and have the second
# atomic write overwrite the first.
_write_lock = threading.Lock()

# ---------------------------------------------------------------------------
# Unified LLM control plane.
#
# One resolver (`resolve_llm_target`) picks provider+model per role; engines
# only execute. Role targets live in `llm_config.json` under `role_targets`:
# `{rp, util, decisions} -> {provider_id, model_id}` (provider optional,
# model required). Precedence, highest first:
#   1. Explicit pin: caller override, then chat/story `llm_model` pin.
#   2. `role_targets[role]`.
#   3. Registry primary for the role (only when no pin/target exists); the
#      registry fallback chain applies inside the registry-backed provider.
#   4. Fail visibly naming the role. `disabled` is legal only for
#      `decisions` (explicit user choice -> heuristic Director path).
# Arbitrary model ids are honored end-to-end for direct providers; explicit
# pins/targets are never gated on `_served_models`/the registry.
# ---------------------------------------------------------------------------
ROLE_NAMES = ("rp", "util", "decisions", "onboarding")
DIRECT_PROVIDER_TYPES = ("openai_compat", "ollama", "anthropic", "google", "direct_url")
REGISTRY_PROVIDER_TYPES = ("modal_llm", "modal_vllm", "beam_llm", "beam_vllm")
_LEGACY_CONFIG_KEYS = ("provider_id", "model_id", "active_rp", "active_util", "active_decisions")
_PLACEHOLDER_MODEL_IDS = ("", "default", "rp", "util", "decisions", "onboarding", "same_as_rp", "same", "same_as_util")
_KIND_ROLE_OVERRIDES = {"director": "decisions", "world_onboarding": "onboarding"}


@dataclass(frozen=True)
class ResolvedLLMTarget:
    """The one (provider, model) decision for a role's work."""

    role: str
    model_id: str
    provider_id: str | None = None
    source: str = ""
    fallbacks: tuple["ResolvedLLMTarget", ...] = ()


logger = get_logger("llm_config")


def _clean_model_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _pin_target(role: str, pin: dict[str, Any] | None) -> ResolvedLLMTarget | None:
    if not isinstance(pin, dict):
        return None
    model_id = _clean_model_id(pin.get("model_id"))
    if not model_id:
        return None
    fallbacks = tuple(
        ResolvedLLMTarget(role=role, model_id=f["model_id"], provider_id=f.get("provider_id"), source="fallback")
        for f in normalize_fallback_targets(pin.get("fallbacks"))
    )
    return ResolvedLLMTarget(
        role=role,
        model_id=model_id,
        provider_id=_clean_model_id(pin.get("provider_id")),
        source="pin",
        fallbacks=fallbacks,
    )


def _read_config() -> dict[str, Any] | None:
    """Read the user-selected default LLM provider/model from llm_config.json."""
    try:
        mtime = os.path.getmtime(_CONFIG_PATH)
    except OSError:
        # Missing or unreadable: treat as absent and drop any cached value.
        _read_cache["mtime"] = None
        _read_cache["data"] = None
        return None

    if _read_cache["mtime"] == mtime:
        return _read_cache["data"]

    try:
        with open(_CONFIG_PATH) as f:
            data = json.load(f)
        data = data if isinstance(data, dict) else None
    except Exception as exc:
        # Degrades rather than destroys, so this is not the `favorites.json`
        # case: a corrupt file reads as "no default provider chosen" and
        # `job_submission_service` silently drops `preferred_provider_id`, so
        # every LLM job falls back to load-balancer choice. Worth warning about —
        # it used to log nothing at all, at any level.
        logger.warning("llm_config_read_failed", path=_CONFIG_PATH, error=str(exc))
        return None

    _read_cache["mtime"] = mtime
    _read_cache["data"] = data
    return data


def _invalidate_cache() -> None:
    _read_cache["mtime"] = None
    _read_cache["data"] = None


def get_default_llm_model() -> str:
    """Resolve the user-selected LLM model id.

    Precedence: llm_config.json model_id -> settings.default_llm_model -> 'default'.
    """
    data = _read_config()
    if data:
        model_id = data.get("model_id")
        if model_id:
            return model_id
    try:
        from config import settings

        configured = getattr(settings, "default_llm_model", None)
        if configured:
            return configured
    except Exception as exc:
        logger.warning("config_default_llm_read_failed", error=str(exc))
    return _DEFAULT_MODEL_FALLBACK


def _stored_provider_override(session: Session) -> tuple[str, str] | None:
    """Return (provider_id, model_id) from llm_config.json if the provider still exists."""
    data = _read_config()
    if not data:
        return None
    provider_id = data.get("provider_id")
    model_id = data.get("model_id")
    if not provider_id or not model_id:
        return None
    provider = session.get(Provider, provider_id)
    if (
        provider
        and provider.enabled
        and (provider.worker_type in ("llm", "hybrid") or (hasattr(provider, "serves") and provider.serves("llm")))
    ):
        return provider_id, model_id
    return None


def resolve_default_provider(session: Session) -> tuple[str, str] | None:
    """Resolve the default LLM provider.

    Precedence: explicit llm_config.json override (verified against DB) ->
    auto-select from enabled LLM providers (local/direct_url/openai_compat
    preferred, then the first available). Returns None if no LLM provider exists.
    """
    stored = _stored_provider_override(session)
    if stored:
        return stored

    providers = session.exec(
        select(Provider)
        .where(Provider.worker_type.in_(["llm", "hybrid"]), Provider.enabled == True)  # noqa: E712
        # ORDER BY makes the fallback deterministic: a tie on `priority` breaks
        # on `id`, which is unique, so `providers[0]` is the same provider for
        # two consecutive calls with identical configuration. Without it Postgres
        # makes no ordering promise and the fallback could drift between calls.
        .order_by(Provider.priority, Provider.id)
    ).all()

    if not providers:
        return None

    selected = (
        next(
            (
                p
                for p in providers
                if p.type in ("direct_url", "openai_compat", "remote_hybrid", "remote_llm") or "local" in p.id.lower()
            ),
            None,
        )
        or providers[0]
    )
    return selected.id, get_default_llm_model()


# ---------------------------------------------------------------------------
# Job-kind aware model resolution (the rp/util router).
#
# `get_default_llm_model()` answers "which model serves LLM work", which was the
# whole story when there was one model. With a two-role registry the right
# question is "which *kind* of work is this", because an rp model is chosen for
# prose and a util model for structure, and neither is good at the other's job.
#
# This is deliberately layered on top of the existing single-model answer rather
# than replacing it: a deployment with one provider and no per-role setup keeps
# resolving exactly as it did, and the router only takes over once a provider
# actually serves the model the registry names.
# ---------------------------------------------------------------------------


def _provider_role_model_for(session: Session, provider_id: str | None, role: str) -> str | None:
    """A provider row's configured model for `role`, if any.

    Two key tiers, by provider kind:

    * Per-role keys (`default_rp_model` / `default_util_model`) are explicit
      operator pins — honoured for every provider type.
    * `model` / `default_model` are honoured only for direct providers
      (`openai_compat`, `ollama`, `anthropic`, `google`), where the config
      IS the operator's choice of upstream model id (arbitrary ids must
      pass through verbatim). For worker providers those keys merely
      *declare* what the worker serves, so they are not pins here.
    """
    if not provider_id:
        return None
    prov = session.get(Provider, provider_id)
    if not prov:
        return None
    cfg = getattr(prov, "config", None) or {}
    if role in ("util", "decisions"):
        keys = (
            ("default_util_model", "model", "default_model")
            if prov.type in ("openai_compat", "ollama", "anthropic", "google")
            else ("default_util_model",)
        )
    else:
        keys = (
            ("default_rp_model", "model", "default_model")
            if prov.type in ("openai_compat", "ollama", "anthropic", "google")
            else ("default_rp_model",)
        )
    for key in keys:
        if cfg.get(key):
            return str(cfg[key])
    return None


def _provider_role_model(session: Session, role: str) -> str | None:
    """The resolved default provider's configured model for `role`, if any."""
    try:
        prov_info = resolve_default_provider(session)
    except Exception as exc:
        logger.debug("provider_role_model_failed", error=str(exc))
        return None
    if not prov_info:
        return None
    return _provider_role_model_for(session, prov_info[0], role)


def _role_for_kind(kind: str | None) -> str:
    """Job kind -> role (`rp`/`util`/`decisions`); unknown kinds default to `rp`."""
    if kind in ROLE_NAMES:
        return kind
    if kind in _KIND_ROLE_OVERRIDES:
        return _KIND_ROLE_OVERRIDES[kind]
    try:
        from services.llm_router import get_router

        role = get_router().role_for_kind(kind)
        if role in ROLE_NAMES:
            return role
    except Exception as exc:
        logger.warning("role_for_kind_failed", kind=kind, error=str(exc))
    return "rp"


def normalize_fallback_targets(raw: Any) -> list[dict[str, Any]]:
    """Normalize an ordered fallback list, capped at 5, deduped by pair."""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str | None, str]] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        model_id = _clean_model_id(entry.get("model_id"))
        if not model_id:
            continue
        provider_id = _clean_model_id(entry.get("provider_id"))
        key = (provider_id, model_id)
        if key in seen:
            continue
        seen.add(key)
        out.append({"provider_id": provider_id, "model_id": model_id})
        if len(out) >= 5:
            break
    return out


def validate_llm_provider(session: Session | None, provider_id: str | None) -> None:
    """Raise ValueError unless `provider_id` names an enabled LLM provider."""
    cleaned = _clean_model_id(provider_id)
    if cleaned is None:
        return
    if session is None:
        raise ValueError(f"LLM provider {cleaned!r} cannot be validated without a session")
    provider = session.get(Provider, cleaned)
    if provider is None or not provider.enabled:
        raise ValueError(f"LLM provider {cleaned!r} does not exist or is disabled")
    if not (provider.worker_type in ("llm", "hybrid") or (hasattr(provider, "serves") and provider.serves("llm"))):
        raise ValueError(f"provider {cleaned!r} does not serve LLM work")


def _normalize_role_targets(raw: Any) -> dict[str, dict[str, Any]]:
    targets: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return targets
    for role in ROLE_NAMES:
        entry = raw.get(role)
        if not isinstance(entry, dict):
            continue
        model_id = _clean_model_id(entry.get("model_id"))
        if not model_id:
            continue
        targets[role] = {
            "model_id": model_id,
            "provider_id": _clean_model_id(entry.get("provider_id")),
            "fallbacks": normalize_fallback_targets(entry.get("fallbacks")),
        }
    return targets


def _effective_role_targets(session: Session | None, data: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """The role targets in force, migrating legacy keys in memory.

    Migrated files (with `role_targets`) return as stored. Un-migrated files
    resolve through the *effective* legacy chain so no write is needed for
    correct routing — and so the first write can seed `role_targets` from
    exactly what resolution already does today:

      provider pin (`_provider_role_model_for`: `default_rp/util_model`, plus
      `model`/`default_model` for direct providers)
      > `active_*` (with `same_as_rp`/`same_as_util` resolved to the actual
        model they alias — never seeded as a literal target)
      > legacy single `model_id`.

    Seeding only from `active_*`/legacy default would silently drop
    per-provider role pins, so the provider tier comes first.
    """
    if data is None:
        data = _read_config() or {}
    if isinstance(data.get("role_targets"), dict):
        return _normalize_role_targets(data.get("role_targets"))

    legacy_provider_id: str | None = None
    provider_pin: dict[str, str] = {}
    if session is not None:
        try:
            resolved = resolve_default_provider(session)
        except Exception:
            resolved = None
        if resolved:
            legacy_provider_id = resolved[0]
            for role in ROLE_NAMES:
                pin = _provider_role_model_for(session, legacy_provider_id, role)
                if pin:
                    provider_pin[role] = pin

    active_rp = _clean_model_id(data.get("active_rp"))
    active_util = _clean_model_id(data.get("active_util"))
    active_decisions = _clean_model_id(data.get("active_decisions"))
    legacy_model = _clean_model_id(data.get("model_id"))

    targets: dict[str, dict[str, Any]] = {}

    rp_model = provider_pin.get("rp") or active_rp or legacy_model
    if rp_model and rp_model not in ("same_as_rp", "same"):
        targets["rp"] = {"model_id": rp_model, "provider_id": legacy_provider_id}

    util_model = provider_pin.get("util")
    if not util_model:
        if active_util in ("same_as_rp", "same"):
            util_model = rp_model
        elif active_util:
            util_model = active_util
        else:
            util_model = legacy_model
    if util_model and util_model not in ("same_as_rp", "same", "disabled"):
        targets["util"] = {"model_id": util_model, "provider_id": legacy_provider_id}

    # `active_decisions` outranks the provider pin: DecisionService read it
    # (incl. the explicit `disabled`/`same_as_util` sentinels) directly, so
    # honoring a provider `default_util_model` here would silently turn a
    # rules-only Director back into an LLM one after the cutover.
    decisions_model = active_decisions or provider_pin.get("decisions")
    if decisions_model == "same_as_util":
        decisions_model = targets.get("util", {}).get("model_id") or "same_as_util"
    elif not decisions_model:
        decisions_model = legacy_model
    if decisions_model and decisions_model not in ("same_as_rp", "same"):
        targets["decisions"] = {"model_id": decisions_model, "provider_id": legacy_provider_id}
    return targets


def get_role_targets(session: Session | None = None) -> dict[str, dict[str, Any]]:
    """Configured role targets (`{role: {model_id, provider_id}}`), effective view."""
    return _effective_role_targets(session)


def can_provider_serve_model(provider: Any, model_id: str | None) -> bool:
    """Whether `provider` can run exactly `model_id` (same-model failover).

    Direct API providers pass arbitrary ids through verbatim, so they can
    serve any concrete model. Registry-backed workers (modal/beam LLM)
    serve registry models. Other workers serve what their config declares
    (`default_model`/`model`/per-role keys/`served_models`/`models`); with
    no declaration their capacity is unknown and they are not excluded.
    Placeholder ids (`default`, role names) are remapped by the engines, so
    every provider "serves" them here.
    """
    if provider is None:
        return False
    if getattr(provider, "enabled", True) is False:
        return False
    model = _clean_model_id(model_id)
    if model is None or model in _PLACEHOLDER_MODEL_IDS or model == "disabled":
        return True
    ptype = getattr(provider, "type", None) or ""
    if ptype in DIRECT_PROVIDER_TYPES:
        return True
    cfg = getattr(provider, "config", None) or {}
    declared: set[str] = set()
    for key in ("default_model", "model", "default_rp_model", "default_util_model", "active_rp", "active_util"):
        value = _clean_model_id(cfg.get(key))
        if value:
            declared.add(value)
    for key in ("served_models", "models"):
        value = cfg.get(key)
        if isinstance(value, (list, tuple, set)):
            for item in value:
                cleaned = _clean_model_id(item)
                if cleaned:
                    declared.add(cleaned)
    if ptype in REGISTRY_PROVIDER_TYPES:
        if model in declared:
            return True
        try:
            from services.llm_router import get_router

            entry = get_router().registry.models.get(model)
            return bool(entry is not None and getattr(entry, "enabled", True))
        except Exception as exc:
            logger.warning("can_provider_serve_model_registry_failed", error=str(exc))
            return False
    if declared:
        return model in declared
    return True


#: Provider config keys that are inference samplers or the context budget.
#: A provider row only contributes these when the user actually edited them
#: and the save recorded the key in `_explicit_sampler_keys`; the schema
#: defaults (temperature 0.7, max_output_tokens 4096) used to be persisted as
#: if they were choices and were silently inert. Missing marker = untouched.
_EXPLICIT_SAMPLER_KEYS = (
    "temperature",
    "top_p",
    "max_output_tokens",
    "frequency_penalty",
    "presence_penalty",
    "max_context_tokens",
)

_EFFECTIVE_SAMPLER_KEYS = ("temperature", "top_p", "frequency_penalty", "presence_penalty")


def provider_sampler_defaults(provider: Any) -> dict[str, Any]:
    """Inference defaults a provider row explicitly declares.

    Only keys listed in `provider.config["_explicit_sampler_keys"]` count.
    Legacy rows persisted schema defaults without the marker; honouring them
    would resurrect values the user never chose.
    """
    if provider is None:
        return {}
    cfg = getattr(provider, "config", None) or {}
    explicit = cfg.get("_explicit_sampler_keys")
    if not isinstance(explicit, list):
        return {}
    allowed = {str(k) for k in explicit}
    return {key: cfg[key] for key in _EXPLICIT_SAMPLER_KEYS if key in allowed and cfg.get(key) is not None}


def _global_ai_config() -> dict[str, Any]:
    try:
        from config import get_config

        return (get_config() or {}).get("ai", {}) or {}
    except Exception:
        return {}


def _positive_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        ivalue = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return ivalue if ivalue > 0 else None


def effective_limits(
    session: Session | None,
    kind: str | None,
    *,
    target: "ResolvedLLMTarget | None" = None,
    entity_samplers: dict[str, Any] | None = None,
    pin: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Context/output/sampler limits for `kind`, with where each came from.

    Precedence for output: entity override > provider explicit > registry role
    sampler > global `ai.*` > kind default; then clamped to the model's known
    output cap. For context: entity override > provider explicit > the model's
    known window > global `ai.maxContextTokens` > 4096; then clamped so at
    least 1024 prompt tokens remain below the window.

    Unknown capabilities never cap anything: ``None`` contributes no value.
    """
    role = _role_for_kind(kind)
    if target is None:
        target = resolve_llm_target(kind, session, pin=pin)
    entity = entity_samplers or {}
    provider = None
    if session is not None and target.provider_id:
        provider = session.get(Provider, target.provider_id)
    provider_defaults = provider_sampler_defaults(provider)
    registry_sampler: dict[str, Any] = {}
    try:
        from services.llm_router import get_router

        registry = get_router().registry
        # Registry sampler defaults describe registry models. Applying them to
        # an arbitrary direct-provider model gave it 2048 output and the rp
        # finetune's temperature, no matter what the provider advertised.
        if target.model_id in registry.models:
            registry_sampler = registry.role_sampler(role)
    except Exception:
        registry_sampler = {}
    global_ai = _global_ai_config()
    capability = None
    if session is not None:
        try:
            from services.model_capabilities import get_model_capability

            capability = get_model_capability(session, target.provider_id, target.model_id)
        except Exception:
            capability = None

    # ---- output ----
    desired_output = _positive_int(entity.get("max_output_tokens"))
    if desired_output is not None:
        output_source = "entity"
    else:
        desired_output = _positive_int(provider_defaults.get("max_output_tokens"))
        output_source = "provider" if desired_output is not None else ""
    if desired_output is None:
        # The model's own published cap is a real default, not only a ceiling.
        # Without this, a direct-provider model fell through to the registry's
        # per-role sampler (2048) even when the provider advertised 128k.
        desired_output = _positive_int((capability or {}).get("max_output_tokens"))
        if desired_output is not None:
            output_source = "model"
    if desired_output is None:
        desired_output = _positive_int(registry_sampler.get("max_output_tokens")) or _positive_int(
            registry_sampler.get("max_tokens")
        )
        if desired_output is not None:
            output_source = "registry"
    if desired_output is None:
        desired_output = _positive_int(global_ai.get("max_output_tokens")) or _positive_int(
            global_ai.get("maxOutputTokens")
        )
        if desired_output is not None:
            output_source = "global"
    if desired_output is None:
        desired_output = 2048 if kind in ("chat_reply", "narrator") else 1024
        output_source = "fallback"
    cap_output = _positive_int((capability or {}).get("max_output_tokens"))
    if cap_output is not None:
        desired_output = min(desired_output, cap_output)
    max_output_tokens = max(desired_output, 16)

    # ---- context ----
    desired_context = _positive_int(entity.get("max_context_tokens"))
    if desired_context is not None:
        context_source = "entity"
    else:
        desired_context = _positive_int(provider_defaults.get("max_context_tokens"))
        context_source = "provider" if desired_context is not None else ""
    window = _positive_int((capability or {}).get("context_window"))
    if desired_context is None and window is not None:
        desired_context = window
        context_source = "model"
    if desired_context is None:
        desired_context = _positive_int(global_ai.get("maxContextTokens")) or _positive_int(
            global_ai.get("max_context_tokens")
        )
        if desired_context is not None:
            context_source = "global"
    if desired_context is None:
        desired_context = 4096
        context_source = "fallback"
    if window is not None:
        context_budget = min(desired_context, max(window - max(max_output_tokens, 2048), 1024))
    else:
        context_budget = desired_context

    # ---- sampler ----
    sampler: dict[str, Any] = {}
    sampler_sources: dict[str, str] = {}
    for key in _EFFECTIVE_SAMPLER_KEYS:
        value = entity.get(key)
        if value is not None:
            sampler[key] = value
            sampler_sources[key] = "entity"
            continue
        if key in provider_defaults:
            sampler[key] = provider_defaults[key]
            sampler_sources[key] = "provider"
            continue
        if key in registry_sampler:
            sampler[key] = registry_sampler[key]
            sampler_sources[key] = "registry"
            continue
        if global_ai.get(key) is not None:
            sampler[key] = global_ai[key]
            sampler_sources[key] = "global"

    sources = {
        "context": context_source,
        "output": output_source,
        "sampler": sampler_sources,
    }
    return {
        "context_budget": int(context_budget),
        "max_output_tokens": int(max_output_tokens),
        "sampler": sampler,
        "capability": capability,
        "sources": sources,
    }


def set_role_target(
    role: str,
    model_id: str | None,
    provider_id: str | None = None,
    session: Session | None = None,
    *,
    fallbacks: list[dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Upsert (or, with no `model_id`, clear) one role target.

    `fallbacks=None` preserves the entry's existing list; any provided list
    (including `[]`) replaces it. The first write migrates `llm_config.json`
    under `_write_lock`, so a concurrent reader never sees a partial file.
    """
    if role not in ROLE_NAMES:
        raise ValueError(f"unknown LLM role {role!r}; expected one of {ROLE_NAMES}")
    cleaned_model = _clean_model_id(model_id)
    if cleaned_model == "disabled" and role != "decisions":
        raise ValueError("the `disabled` sentinel is only legal for the `decisions` role")
    cleaned_provider = _clean_model_id(provider_id)
    with _write_lock:
        current = _read_config() or {}
        if isinstance(current.get("role_targets"), dict):
            targets = _normalize_role_targets(current.get("role_targets"))
            payload = dict(current)
        else:
            targets = _effective_role_targets(session, data=current)
            payload = {k: v for k, v in current.items() if k not in _LEGACY_CONFIG_KEYS}
        if cleaned_model:
            preserved = targets.get(role, {}).get("fallbacks", []) if fallbacks is None else fallbacks
            targets[role] = {
                "model_id": cleaned_model,
                "provider_id": cleaned_provider,
                "fallbacks": normalize_fallback_targets(preserved),
            }
        else:
            targets.pop(role, None)
        payload["role_targets"] = targets
        _atomic_write_config(payload)
    return targets


def resolve_llm_target(
    kind: str | None,
    session: Session | None = None,
    *,
    override: str | None = None,
    chat_model: str | None = None,
    story_model: str | None = None,
    pin: dict[str, Any] | None = None,
) -> ResolvedLLMTarget:
    """The single control-plane decision: provider+model for `kind`'s role.

    Precedence (see module header): override > entity pin > chat/story pin >
    role target > registry primary > fail naming the role. Explicit
    pins/targets honor arbitrary model ids verbatim — no registry gate.
    """
    role = _role_for_kind(kind)
    if override:
        return ResolvedLLMTarget(role=role, model_id=override, provider_id=None, source="override")
    pinned = _pin_target(role, pin)
    if pinned is not None:
        return pinned
    if chat_model:
        return ResolvedLLMTarget(role=role, model_id=chat_model, provider_id=None, source="pin")
    if story_model:
        return ResolvedLLMTarget(role=role, model_id=story_model, provider_id=None, source="pin")
    effective_targets = _effective_role_targets(session)
    target = effective_targets.get(role)
    # Dedicated `onboarding` role gracefully falls back to `util` when unset so
    # existing installs work without extra setup while allowing power users to
    # pin a stronger reasoning/structured-JSON model for card-to-world import.
    if (not target or not target.get("model_id")) and role == "onboarding":
        target = effective_targets.get("util")
    if target and target.get("model_id"):
        fallbacks = tuple(
            ResolvedLLMTarget(
                role=role,
                model_id=f["model_id"],
                provider_id=f.get("provider_id"),
                source="fallback",
            )
            for f in normalize_fallback_targets(target.get("fallbacks"))
        )
        return ResolvedLLMTarget(
            role=role,
            model_id=target["model_id"],
            provider_id=target.get("provider_id"),
            source="role_target",
            fallbacks=fallbacks,
        )
    try:
        from services.llm_router import get_router

        registry = get_router().registry
        registry_role = "util" if role == "onboarding" else role
        primary = registry.primary(registry_role)
        fallbacks = tuple(
            ResolvedLLMTarget(role=role, model_id=m.id, provider_id=None, source="fallback")
            for m in registry.enabled_for(registry_role)
            if m.id != primary.id
        )
        return ResolvedLLMTarget(
            role=role, model_id=primary.id, provider_id=None, source="registry", fallbacks=fallbacks
        )
    except Exception as exc:
        raise ServiceUnavailableError(
            f"no model configured for role `{role}` (kind {kind!r}): set a {role} role target in LLM Studio routing",
            service=f"llm:{role}",
        ) from exc


def resolve_llm_targets(
    kind: str | None,
    session: Session | None = None,
    *,
    override: str | None = None,
    chat_model: str | None = None,
    story_model: str | None = None,
    pin: dict[str, Any] | None = None,
) -> list[ResolvedLLMTarget]:
    """The ordered targets a job may advance through: primary, then fallbacks."""
    primary = resolve_llm_target(
        kind,
        session,
        override=override,
        chat_model=chat_model,
        story_model=story_model,
        pin=pin,
    )
    ordered = [primary, *primary.fallbacks]
    out: list[ResolvedLLMTarget] = []
    seen: set[tuple[str | None, str]] = set()
    for target in ordered:
        key = (target.provider_id, target.model_id)
        if key in seen:
            continue
        seen.add(key)
        out.append(target)
    return out


def resolve_fallback_chain(
    kind: str | None,
    *,
    session: Session,
    override: str | None = None,
    chat_model: str | None = None,
    story_model: str | None = None,
    pin: dict[str, Any] | None = None,
) -> list[str]:
    """The ordered model ids a job of this kind may advance through.

    Registry-resolved jobs keep the registry chain (primary first) — the
    fallback happens *inside* the registry-backed provider at dispatch.
    Every explicit pin/target collapses to exactly `[model]`: the control
    plane never silently substitutes a different model.
    """
    try:
        target = resolve_llm_target(
            kind, session, override=override, chat_model=chat_model, story_model=story_model, pin=pin
        )
    except ServiceUnavailableError:
        return [get_default_llm_model()]
    if target.source != "registry":
        return [
            t.model_id
            for t in resolve_llm_targets(
                kind, session, override=override, chat_model=chat_model, story_model=story_model, pin=pin
            )
        ]
    try:
        from services.llm_router import get_router

        ids = [m.id for m in get_router().registry.enabled_for(target.role)][:8]
    except Exception:
        return [target.model_id]
    if not ids:
        return [target.model_id]
    if ids[0] == target.model_id:
        return ids
    if target.model_id in ids:
        idx = ids.index(target.model_id)
        return ids[idx:] + ids[:idx]
    return [target.model_id] + [mid for mid in ids if mid != target.model_id]


def model_scopes_for_kind(kind: str | None, override: str | None, session) -> set[str]:
    """The model scopes that apply to a job of this kind.

    A variant can be scoped to a model id ("artemis_31b") or to a role
    ("rp"). Both are offered, so a variant can say "for the prose model"
    without pinning a particular file — which is the useful form, because the
    chat's model pin changes and a pinned scope would stop matching.

    This is the set `AgentPromptVariant.model_scope` is matched against, and
    it is what makes "many different variations of system prompts for various
    LLMs" expressible: the router picks the model before the prompt is
    built, and the prompt Laya may choose is filtered by that model.
    """
    scopes: set[str] = set()
    try:
        model = resolve_llm_target(kind, session, override=override).model_id
    except Exception:
        model = None
    if model:
        scopes.add(str(model).strip().lower())
    try:
        from services.llm_router import get_router

        role = get_router().role_for_kind(kind)
        if role:
            scopes.add(str(role).strip().lower())
    except Exception as exc:
        logger.debug("model_scopes_resolve_failed", error=str(exc))
    return scopes


def _atomic_write_config(payload: dict[str, Any]) -> None:
    """Atomically replace `llm_config.json` with `payload`.

    Caller must hold `_write_lock`. Writes a temp file in the same directory and
    renames it, so a concurrent reader can never observe a truncated/partial JSON
    document — `get_default_llm_model()` runs on every chat message, and a
    half-written file used to make it silently fall back to the default model.
    """
    import tempfile

    directory = os.path.dirname(_CONFIG_PATH)
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".llm_config.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(payload, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, _CONFIG_PATH)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    _invalidate_cache()


def get_active_models(registry: Any = None) -> dict[str, str]:
    """Return active model IDs for rp, util, decisions, and image roles."""
    data = _read_config() or {}
    active_rp = data.get("active_rp")
    active_util = data.get("active_util")
    active_decisions = data.get("active_decisions")
    active_image = data.get("active_image") or data.get("default_image_model") or ""

    if not active_rp or not active_util or not active_decisions:
        try:
            if registry is None:
                from services.llm_router import get_router

                reg = get_router().registry
            else:
                reg = registry
            if not active_rp:
                active_rp = reg.primary("rp").id
            if not active_util:
                active_util = reg.primary("util").id
            if not active_decisions:
                try:
                    active_decisions = reg.primary("decisions").id
                except Exception:
                    active_decisions = "laya_multilingual"
        except Exception as exc:
            logger.debug("get_active_models_fallback_failed", error=str(exc))
            active_rp = active_rp or "artemis_31b"
            active_util = active_util or active_rp
            active_decisions = active_decisions or "laya_multilingual"

    return {
        "rp": active_rp,
        "util": active_util,
        "decisions": active_decisions,
        "image": active_image,
    }


DECISION_STEP_KINDS = (
    "remote_laya",
    "modal_laya",
    "beam_laya",
    "local_laya",
    "generative_json",
    "remote_decisions",
)


def _legacy_decisions_target(session: Session | None) -> tuple[str | None, str | None]:
    target = _effective_role_targets(session).get("decisions") or {}
    model_id = _clean_model_id(target.get("model_id"))
    if not model_id:
        try:
            from services.llm_router import get_router

            model_id = get_router().registry.primary("decisions").id
        except Exception:
            model_id = None
    return model_id, _clean_model_id(target.get("provider_id"))


def _natural_pipeline(model_id: str | None, provider_id: str | None) -> dict[str, Any]:
    if model_id == "disabled":
        return {"steps": [], "on_exhausted": "heuristic", "deadline_seconds": None}
    if model_id == "same_as_util":
        return {
            "steps": [
                {
                    "kind": "generative_json",
                    "provider_id": None,
                    "model_id": None,
                    "target": "util",
                    "path": "/v1/decisions",
                    "enabled": True,
                    "timeout_seconds": 15,
                }
            ],
            "on_exhausted": "fail",
            "deadline_seconds": None,
        }
    steps = [
        {
            "kind": kind,
            "provider_id": provider_id,
            "model_id": model_id,
            "target": "decisions",
            "path": "/v1/decisions",
            "enabled": True,
            "timeout_seconds": 15,
        }
        for kind in ("remote_laya", "modal_laya", "beam_laya")
    ]
    steps.append(
        {
            "kind": "generative_json",
            "provider_id": None,
            "model_id": None,
            "target": "util",
            "path": "/v1/decisions",
            "enabled": True,
            "timeout_seconds": 30,
        }
    )
    steps.append(
        {
            "kind": "local_laya",
            "provider_id": None,
            "model_id": model_id,
            "target": "decisions",
            "path": "/v1/decisions",
            "enabled": True,
            "timeout_seconds": 150,
        }
    )
    return {"steps": steps, "on_exhausted": "fail", "deadline_seconds": 240}


def normalize_decision_pipeline(
    raw: Any,
    legacy_model_id: str | None = None,
    legacy_provider_id: str | None = None,
) -> dict[str, Any]:
    """Normalize a stored/requested cascade; synthesize the legacy order."""
    if not isinstance(raw, dict) or not isinstance(raw.get("steps"), list):
        return _natural_pipeline(legacy_model_id, legacy_provider_id)
    steps: list[dict[str, Any]] = []
    for entry in raw["steps"]:
        if len(steps) >= 12:
            break
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "").strip()
        if kind not in DECISION_STEP_KINDS:
            continue
        try:
            timeout = int(entry.get("timeout_seconds") or 15)
        except (TypeError, ValueError):
            timeout = 15
        spend_floor = 150 if kind == "local_laya" else 60
        if kind == "local_laya":
            # Measured in the backend container: cold load ~24-45s, warm
            # inference on the full evaluate union set ~100s. Any budget
            # under that cuts the only in-process tier before it answers.
            timeout = max(timeout, spend_floor)
        steps.append(
            {
                "kind": kind,
                "provider_id": _clean_model_id(entry.get("provider_id")),
                "model_id": _clean_model_id(entry.get("model_id")),
                "target": "decisions" if entry.get("target") == "decisions" else "util",
                "path": str(entry.get("path") or "/v1/decisions"),
                "enabled": bool(entry.get("enabled", True)),
                "timeout_seconds": max(1, min(timeout, spend_floor)),
            }
        )
    # Generative-first: measured local_laya inference on the evaluate union
    # set is ~190s in this container while generative_json answers in ~8s.
    # Keep local as the deep fallback, not the gate every Evaluate waits on.
    steps.sort(key=lambda s: 0 if s["kind"] == "generative_json" else 1)
    on_exhausted = "heuristic" if raw.get("on_exhausted") == "heuristic" else "fail"
    deadline = raw.get("deadline_seconds")
    try:
        deadline = max(5, min(int(deadline), 300)) if deadline is not None else None
    except (TypeError, ValueError):
        deadline = None
    return {"steps": steps, "on_exhausted": on_exhausted, "deadline_seconds": deadline}


def get_decision_pipeline(session: Session | None = None) -> dict[str, Any]:
    """The configured cascade, or the legacy order synthesized in memory."""
    data = _read_config() or {}
    model_id, provider_id = _legacy_decisions_target(session)
    return normalize_decision_pipeline(data.get("decision_pipeline"), model_id, provider_id)


def set_decision_pipeline(session: Session | None, pipeline: Any) -> dict[str, Any]:
    model_id, provider_id = _legacy_decisions_target(session)
    normalized = normalize_decision_pipeline(pipeline, model_id, provider_id)
    with _write_lock:
        current = _read_config() or {}
        payload = dict(current)
        payload["decision_pipeline"] = normalized
        _atomic_write_config(payload)
    return normalized
