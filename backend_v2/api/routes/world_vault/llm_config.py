import asyncio
import time
from typing import Any
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from api.deps import get_session
from core.entities import Provider
from core.exceptions import NotFoundError, ValidationError
from infrastructure.http_client import get_http_client
from infrastructure.logging import get_logger
from services.agent_variants import resolve_agent
from core.entities import AgentProfile, AgentPromptVariant
from services.llm_config import resolve_default_provider
from services.provider_runtime import resolve_provider_runtime_async
from services.model_capabilities import list_capabilities, parse_capability_entry, row_to_dict, upsert_capabilities

logger = get_logger("llm_config_route")
router = APIRouter()


class RoleTargetFallback(BaseModel):
    provider_id: str | None = None
    model_id: str


class RoleTargetRequest(BaseModel):
    # One role-target upsert. `role` | `util` | `decisions`;
    # empty/null `model_id` clears the target. Free-text model ids are
    # accepted verbatim (no registry validation for direct providers).
    # `decisions` also accepts the `disabled` sentinel (rules-only mode).
    role: str
    model_id: str | None = None
    provider_id: str | None = None
    fallbacks: list[RoleTargetFallback] | None = None


class DecisionStepRequest(BaseModel):
    kind: str
    provider_id: str | None = None
    model_id: str | None = None
    target: str = "util"
    path: str = "/v1/decisions"
    enabled: bool = True
    # A step timeout is a hang bound: cap it so a typo cannot park the
    # decision pipeline for hours. 3600s is far above any real step.
    timeout_seconds: int = Field(default=15, ge=1, le=3600)


class DecisionPipelineRequest(BaseModel):
    steps: list[DecisionStepRequest]
    on_exhausted: str = "fail"
    deadline_seconds: int | None = Field(default=None, ge=1, le=86400)


class DefaultProviderResponse(BaseModel):
    provider_id: str
    model_id: str
    # Per-role pins currently on the provider's config (None = unset).
    default_rp_model: str | None = None
    default_util_model: str | None = None


class EvaluateDecisionsRequest(BaseModel):
    character_name: str = "Aria"
    user_name: str = "Traveler"
    story_location: str | None = "Moonlit Balcony"
    story_time: str | None = "Late Night"
    last_speaker: str = "user"
    transcript_snippet: str = ""
    recent_messages: list[dict] | None = None
    state_snapshot: dict | None = None
    has_secondary_character: bool = False
    model_override: str | None = None


@router.get("/catalog")
def get_model_catalog(session: Session = Depends(get_session)):
    """Return the complete model catalog, roles, active selections, and download specifications.

    `active` now reports the effective control-plane targets (configured
    `role_targets` where present, else registry primaries) — the legacy
    `active_*` keys are read only through the migration view in
    `llm_config.get_role_targets`.
    """
    from services.llm_config import get_active_models, get_role_targets
    from services.llm_router import get_router

    router_inst = get_router()
    registry = router_inst.registry
    active = get_active_models(registry)
    targets = get_role_targets(session) or {}
    rp_active = targets.get("rp", {}).get("model_id") or active.get("rp") or registry.primary("rp").id
    util_raw = targets.get("util", {}).get("model_id") or active.get("util")
    util_active = rp_active if util_raw in ("same_as_rp", "same") else (util_raw or registry.primary("util").id)
    try:
        decisions_default = registry.primary("decisions").id
    except LookupError:
        decisions_default = "laya_multilingual"
    decisions_active = targets.get("decisions", {}).get("model_id") or active.get("decisions") or decisions_default
    shared_weights = (rp_active == util_active) or (util_raw in ("same_as_rp", "same"))

    checkpoint_recommendations = {}
    try:
        from infrastructure.deps import get_session_sync
        from services.checkpoint_recommendations import get_checkpoint_recommendations

        ckpt_session = get_session_sync()
        try:
            checkpoint_recommendations = get_checkpoint_recommendations(ckpt_session)
        finally:
            ckpt_session.close()
    except Exception as exc:
        logger.warning("checkpoint_recommendations_failed", error=str(exc))

    return {
        "catalog": registry.catalog(),
        "roles": {
            role: {
                "active": active.get(role) or registry.primary(role).id,
                "primary": registry.primary(role).id,
                "chain": [m.id for m in registry.enabled_for(role)],
            }
            for role in sorted(registry.fallback)
        },
        "active": {
            "rp": rp_active,
            "util": util_raw or util_active,
            "decisions": decisions_active,
            "image": active.get("image", ""),
        },
        "shared_weights": shared_weights,
        "checkpoint_recommendations": checkpoint_recommendations,
    }


def _routing_payload(session: Session) -> dict[str, Any]:
    """Per-role resolved + configured targets with sources (routing view)."""
    from services.llm_config import (
        ROLE_NAMES,
        effective_limits,
        get_decision_pipeline,
        get_role_targets,
        resolve_llm_target,
    )
    from services.llm_router import get_router

    described = get_router().describe()
    configured = get_role_targets(session) or {}
    roles: dict[str, Any] = {}
    for role in ROLE_NAMES:
        info = dict(described.get("roles", {}).get(role, {}))
        try:
            resolved = resolve_llm_target(role, session)
            info["resolved"] = {
                "model_id": resolved.model_id,
                "provider_id": resolved.provider_id,
                "source": resolved.source,
                "fallbacks": [{"model_id": f.model_id, "provider_id": f.provider_id} for f in resolved.fallbacks],
            }
        except Exception as exc:
            info["resolved"] = {"model_id": None, "provider_id": None, "source": "unconfigured", "error": str(exc)}
        info["configured"] = configured.get(role)
        info["fallbacks"] = (configured.get(role) or {}).get("fallbacks") or []
        info["context_budget"] = None
        info["capability"] = None
        info["effective"] = None
        if not (role == "decisions" and info["resolved"].get("model_id") in ("disabled", "same_as_util")):
            try:
                limits = effective_limits(session, role)
                info["context_budget"] = limits["context_budget"]
                info["effective"] = {
                    "context_budget": limits["context_budget"],
                    "max_output_tokens": limits["max_output_tokens"],
                    "sources": limits["sources"],
                }
                capability = limits.get("capability")
                if capability is not None:
                    info["capability"] = {k: v for k, v in capability.items() if k not in ("raw", "pricing")}
            except Exception:
                info["context_budget"] = None
        roles[role] = info
    return {
        **described,
        "roles": roles,
        "role_targets": configured,
        "decision_pipeline": get_decision_pipeline(session),
    }


@router.put("/role-targets")
def set_role_target_endpoint(request: RoleTargetRequest, session: Session = Depends(get_session)):
    """Upsert one role's (provider, model) target. Accepts free-text model ids."""
    from services.llm_config import ROLE_NAMES, set_role_target, validate_llm_provider

    if request.role not in ROLE_NAMES:
        raise ValidationError(f"role must be one of {list(ROLE_NAMES)}")
    try:
        validate_llm_provider(session, request.provider_id)
        for fallback in request.fallbacks or []:
            validate_llm_provider(session, fallback.provider_id)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    model_id = (request.model_id or "").strip() or None
    fallbacks = None
    if request.fallbacks is not None:
        fallbacks = [f.model_dump() for f in request.fallbacks]
    try:
        targets = set_role_target(request.role, model_id, request.provider_id, session=session, fallbacks=fallbacks)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    return {"status": "success", "role_targets": targets}


@router.get("/decision-pipeline")
def get_decision_pipeline_endpoint(session: Session = Depends(get_session)):
    """The ordered Director cascade and its exhaustion policy."""
    from services.llm_config import get_decision_pipeline

    return get_decision_pipeline(session)


@router.put("/decision-pipeline")
def set_decision_pipeline_endpoint(request: DecisionPipelineRequest, session: Session = Depends(get_session)):
    """Replace the Director cascade order, providers, and exhaustion policy."""
    from services.llm_config import set_decision_pipeline, validate_llm_provider

    try:
        for step in request.steps:
            validate_llm_provider(session, step.provider_id)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    return set_decision_pipeline(session, request.model_dump())


@router.post("/decisions/evaluate")
async def evaluate_director_playground(
    request: EvaluateDecisionsRequest,
    session: Session = Depends(get_session),
):
    """Run a live System 1 Director evaluation on sample or custom scene text."""
    from services.decision_service import DecisionService

    svc = DecisionService(session)
    recent_messages = list(request.recent_messages or [])
    if not recent_messages and request.transcript_snippet.strip():
        for line in request.transcript_snippet.strip().splitlines():
            line_clean = line.strip()
            if not line_clean:
                continue
            if line_clean.lower().startswith((f"{request.user_name.lower()}:", "user:", "player:")):
                content = line_clean.split(":", 1)[1].strip()
                recent_messages.append({"role": "user", "speaker": request.user_name, "content": content})
            elif line_clean.lower().startswith(("narrator:", "[narrator]")):
                content = line_clean.split(":", 1)[-1].strip()
                recent_messages.append({"role": "system", "speaker": "Narrator", "content": content})
            else:
                content = line_clean.split(":", 1)[1].strip() if ":" in line_clean else line_clean
                recent_messages.append({"role": "char", "speaker": request.character_name, "content": content})
    elif not recent_messages:
        recent_messages = [
            {
                "role": "char",
                "speaker": request.character_name,
                "content": '*She leans against the stone balustrade, her silver cloak catching the moonlight as she hands you an ancient brass key.* "Promise me you won\'t open the vault beneath the cathedral until dawn."',
            },
            {
                "role": "user",
                "speaker": request.user_name,
                "content": '*I take the brass key and slip it into my coat pocket, stepping closer to look into her eyes.* "I promise. Let\'s head inside the tavern before the storm hits."',
            },
        ]

    decision = await svc.evaluate_scene(
        character_name=request.character_name,
        user_name=request.user_name,
        story_location=request.story_location,
        story_time=request.story_time,
        state_snapshot=request.state_snapshot,
        recent_messages=recent_messages,
        last_speaker=request.last_speaker,
        has_secondary_character=request.has_secondary_character,
        model_override=request.model_override,
    )
    return decision.to_dict()


@router.get("/default-provider", response_model=DefaultProviderResponse | None)
def get_default_provider(session: Session = Depends(get_session)):
    """Read-only shim: the configured `rp` target, for chat/story pickers.

    Routing is edited only in LLM Studio (`PUT /llm/role-targets`); this GET
    answers 200 + `null` when no `rp` target is configured (never a 404, and
    never a registry primary masquerading as a configured default), so pages
    that display the effective model keep working without a special case.
    """
    from services.llm_config import get_role_targets

    configured = (get_role_targets(session) or {}).get("rp")
    if not configured:
        return None
    provider_id = configured.get("provider_id") or ""
    provider = session.get(Provider, provider_id) if provider_id else None
    cfg = getattr(provider, "config", None) or {} if provider else {}
    return DefaultProviderResponse(
        provider_id=provider_id,
        model_id=configured["model_id"],
        default_rp_model=cfg.get("default_rp_model") or None,
        default_util_model=cfg.get("default_util_model") or None,
    )


@router.get("/routing")
def get_llm_routing(session: Session = Depends(get_session)):
    """Per-role resolved targets + configured targets + sources, plus the
    registry fallback chains and kind->role table behind them.

    This is the one editable-routing read surface (LLM Studio). Editing goes
    through `PUT /llm/role-targets`; the single global default provider on
    this module is gone.
    """
    return _routing_payload(session)


@router.get("/director/gates")
def get_director_gates():
    """Return the canonical Director gate registry for LLM Studio.

    The Studio used to hardcode its own gate list, and four of its keys
    (`gate_location`, `gate_weather`, `gate_character_activity`,
    `gate_quests_and_goals`) were aliases the Director never emits. Serving the
    registry means labels, descriptions, grouping, authorized fields, and the
    threshold all come from `decision_schema.py`.
    """
    from services.decision_schema import (
        ALWAYS_ALLOWED_UPDATER_FIELDS,
        COMPLETION_UNCERTAIN_HIGH,
        COMPLETION_UNCERTAIN_LOW,
        GATE_CATEGORIES,
        GATE_DESCRIPTIONS,
        GATE_FIELD_MAP,
        GATE_LABELS,
        IMAGE_TRIGGER_THRESHOLD,
        UPDATER_GATE_KEYS,
        UPDATER_GATE_THRESHOLD,
    )

    legacy = {"gate_world_state", "gate_character_state"}
    categories = [
        {
            "id": category["id"],
            "title": category["title"],
            "gates": [
                {
                    "key": key,
                    "label": GATE_LABELS.get(key, key),
                    "description": GATE_DESCRIPTIONS.get(key, ""),
                    "fields": list(GATE_FIELD_MAP.get(key, ())),
                }
                for key in category["gates"]
            ],
        }
        for category in GATE_CATEGORIES
    ]

    return {
        "threshold": UPDATER_GATE_THRESHOLD,
        "image_threshold": IMAGE_TRIGGER_THRESHOLD,
        "completion_bands": {
            "uncertain_low": COMPLETION_UNCERTAIN_LOW,
            "uncertain_high": COMPLETION_UNCERTAIN_HIGH,
        },
        "always_allowed_fields": list(ALWAYS_ALLOWED_UPDATER_FIELDS),
        "categories": categories,
        "legacy_gates": [
            {
                "key": key,
                "label": GATE_LABELS.get(key, key),
                "fields": list(GATE_FIELD_MAP.get(key, ())),
            }
            for key in UPDATER_GATE_KEYS
            if key in legacy
        ],
    }


def _normalize_model_entries(files: Any) -> list[dict[str, str]]:
    models: list[dict[str, str]] = []
    for m in files or []:
        if isinstance(m, str):
            models.append({"id": m, "name": m})
        elif isinstance(m, dict):
            model_id = m.get("id") or m.get("path") or m.get("name")
            if model_id:
                models.append({"id": str(model_id), "name": str(m.get("name") or model_id)})
    return models


def _extract_model_ids(files: Any) -> list[str]:
    models: list[str] = []
    for m in files or []:
        if isinstance(m, dict):
            models.append(str(m.get("id") or m.get("path") or m.get("name", "?")))
        elif isinstance(m, str):
            models.append(m)
    return models


async def _fetch_remote_list_models(base_url: str) -> list[Any]:
    client = get_http_client()
    resp = await client.get(f"{base_url}/list-models", timeout=10.0)
    if resp.status_code != 200:
        return []
    data = resp.json()
    files: Any = []
    if isinstance(data, dict):
        files = data.get("files") or data.get("models") or []
        if isinstance(files, dict):
            files = files.get("files", [])
    return files if isinstance(files, list) else []


async def _fetch_provider_raw_models(provider: Provider) -> list[Any]:
    """Raw upstream model entries for one provider (un-normalised)."""
    runtime = await resolve_provider_runtime_async(provider)
    if runtime.mode == "in_process":
        from services.engines.engine_factory import get_engine

        engine = get_engine(provider.id, provider)
        if engine is None:
            return []
        return list(await engine.list_models(""))
    if not runtime.worker_url:
        return []
    return await _fetch_remote_list_models(runtime.worker_url.rstrip("/"))


def _capability_model_item(cap: dict[str, Any], name: str | None = None) -> dict[str, Any]:
    return {
        "id": cap["model_id"],
        "name": name or cap["model_id"],
        "context_window": cap.get("context_window"),
        "max_output_tokens": cap.get("max_output_tokens"),
        "supports_tools": cap.get("supports_tools"),
        "supports_vision": cap.get("supports_vision"),
        "supports_json_schema": cap.get("supports_json_schema"),
        "supports_streaming": cap.get("supports_streaming"),
        "input_modalities": cap.get("input_modalities") or [],
        "output_modalities": cap.get("output_modalities") or [],
        "pricing": cap.get("pricing"),
        "capability_source": cap.get("source"),
        "capability_fetched_at": cap.get("fetched_at"),
    }


async def _list_provider_models(
    provider: Provider, session: Session | None = None, *, refresh: bool = True
) -> list[dict[str, Any]]:
    """Models one LLM provider advertises, enriched with known capabilities.

    A live listing refreshes the capability registry; a failed listing
    serves the cached rows. This never invents a placeholder row: a picker
    can still accept a free-text id, and a fake entry is worse than [].
    """
    if not refresh:
        if session is None:
            return []
        return [_capability_model_item(c) for c in list_capabilities(session, provider.id)]
    try:
        raw_models = await _fetch_provider_raw_models(provider)
    except Exception as exc:
        logger.debug("llm_provider_models_failed", provider_id=provider.id, error=str(exc))
        raw_models = []
    if not raw_models:
        if session is not None:
            cached = list_capabilities(session, provider.id)
            if cached:
                return [_capability_model_item(c) for c in cached]
        return []
    names = {m["id"]: m["name"] for m in _normalize_model_entries(raw_models)}
    parsed = [p for p in (parse_capability_entry(provider.id, m) for m in raw_models) if p]
    if session is not None and parsed:
        try:
            upsert_capabilities(session, provider.id, parsed)
            session.commit()
        except Exception as exc:
            session.rollback()
            logger.debug("llm_provider_models_persist_failed", provider_id=provider.id, error=str(exc))
    items = [_capability_model_item(p, names.get(p["model_id"])) for p in parsed]
    return items or _normalize_model_entries(raw_models)


@router.get("/available-models")
async def get_available_models(session: Session = Depends(get_session)):
    """Return models available from the default LLM provider.

    Queries the provider worker's `/list-models` endpoint, which proxies the
    upstream model list per engine (OpenAI-compat `/models`, Anthropic, Gemini)
    with engine-specific fallbacks.
    """
    # The route awaits the worker, so the two session reads move to a thread.
    provider = await asyncio.to_thread(_default_provider_row, session)
    if not provider:
        return []

    runtime = await resolve_provider_runtime_async(provider)
    if runtime.mode == "in_process":
        try:
            from services.engines.engine_factory import get_engine

            engine = get_engine(provider.id, provider)
            if engine is not None:
                models = _normalize_model_entries(await engine.list_models(""))
                if models:
                    return models
        except Exception as exc:
            logger.debug("provider_model_fetch_failed", provider_id=provider.id, error=str(exc))
        return [{"id": "default", "name": f"{provider.id} (default)", "is_placeholder": True}]

    if not runtime.worker_url:
        return []

    base_url = runtime.worker_url.rstrip("/")
    try:
        models = _normalize_model_entries(await _fetch_remote_list_models(base_url))
        if models:
            return models
    except Exception as exc:
        logger.debug("provider_model_fetch_failed", provider_id=provider.id, error=str(exc))
    # Fallback: the provider record itself, flagged as a placeholder. It used to
    # be returned bare, indistinguishable from a real model id — and selecting
    # it stored a model id no engine knows, which then failed on every request
    # with the provider's own "unknown model". `is_placeholder` lets a picker
    # say "could not list models" instead of offering it as a choice.
    return [{"id": "default", "name": f"{provider.id} (default)", "is_placeholder": True}]


def _default_provider_row(session: Session) -> Provider | None:
    """The default LLM provider row, or None.

    Synchronous on purpose: the callers await the provider worker, so they
    cannot be plain `def` routes and these queries would run on the event loop.
    """
    resolved = resolve_default_provider(session)
    if not resolved:
        return None
    return session.get(Provider, resolved[0])


class LLMProviderInfo(BaseModel):
    provider_id: str
    provider_type: str
    enabled: bool
    is_default: bool


@router.get("/providers", response_model=list[LLMProviderInfo])
def list_llm_providers(session: Session = Depends(get_session)):
    """List all registered LLM providers."""
    providers = session.exec(
        select(Provider).where(Provider.worker_type.in_(["llm", "hybrid"]))  # noqa: E712
    ).all()

    # Try to get default without raising
    default_id = None
    resolved = resolve_default_provider(session)
    if resolved:
        default_id = resolved[0]

    return [
        LLMProviderInfo(
            provider_id=p.id,
            provider_type=p.type,
            enabled=p.enabled,
            is_default=p.id == default_id,
        )
        for p in providers
    ]


@router.post("/providers/{provider_id}/test")
async def test_llm_provider(provider_id: str, session: Session = Depends(get_session)):
    """Test connectivity to an LLM provider worker. Returns health status and available models."""
    # The route awaits the worker, so the provider lookup moves to a thread.
    provider = await asyncio.to_thread(_llm_provider_row, session, provider_id)

    runtime = await resolve_provider_runtime_async(provider)
    if runtime.mode == "in_process":
        models = []
        error = None
        healthy = False
        try:
            from services.engines.engine_factory import get_engine

            engine = get_engine(provider.id, provider)
            if engine is None:
                return {"healthy": False, "models": [], "error": "No in-process engine available for this provider"}
            health = await engine.check_health()
            healthy = health.get("status") in ("healthy", "ok") or bool(health.get("ready", False))
            try:
                models = _extract_model_ids(await engine.list_models(""))
            except Exception as exc:
                # A failed model fetch used to leave `models: []` with `error: None`,
                # so a caller reading only the list saw "this provider serves no
                # models" when the truth was "listing failed". Record it in the
                # field that already exists for exactly this.
                error = f"Model list failed: {exc}"
                logger.warning("llm_list_models_fetch_failed", provider_id=provider.id, error=str(exc))
        except Exception as e:
            error = f"Health check failed: {e}"
        return {"healthy": healthy, "models": models, "error": error, "worker_url": None}

    if not runtime.worker_url:
        return {"healthy": False, "models": [], "error": "No worker URL configured for this provider"}

    base_url = runtime.worker_url.rstrip("/")
    models = []
    error = None
    healthy = False

    client = get_http_client()
    # Health check
    try:
        resp = await client.get(f"{base_url}/health", timeout=10.0)
        healthy = resp.status_code == 200
    except Exception as e:
        error = f"Health check failed: {e}"

    # Fetch models if healthy
    if healthy:
        try:
            models = _extract_model_ids(await _fetch_remote_list_models(base_url))
        except Exception as exc:
            # Same shape as the in-process branch: report the failure instead of
            # an empty list that reads as "serves no models".
            error = f"Model list failed: {exc}"
            logger.warning("llm_list_models_fetch_failed", url=base_url, error=str(exc))

    return {"healthy": healthy, "models": models, "error": error, "worker_url": base_url}


def _llm_provider_row(session: Session, provider_id: str) -> Provider:
    """The LLM provider row, or 404.

    Synchronous on purpose: the caller awaits the provider worker, so it cannot
    be a plain `def` route and this lookup would run on the event loop.
    """
    provider = session.get(Provider, provider_id)
    if not provider or (
        provider.worker_type not in ("llm", "hybrid") and not (hasattr(provider, "serves") and provider.serves("llm"))
    ):
        raise NotFoundError("LLM provider", provider_id)
    return provider


@router.get("/providers/{provider_id}/models")
async def list_provider_models(provider_id: str, refresh: bool = True, session: Session = Depends(get_session)):
    """Models advertised by one LLM provider, for the shared model picker.

    `refresh=false` answers from the persisted capability registry only.
    """
    provider = await asyncio.to_thread(_llm_provider_row, session, provider_id)
    return await _list_provider_models(provider, session=session, refresh=refresh)


class ModelCapabilityRequest(BaseModel):
    provider_id: str = ""
    model_id: str
    # PG-int columns: bound at the edge (422) instead of 500ing at commit.
    context_window: int | None = Field(default=None, ge=1, le=2_147_483_647)
    max_output_tokens: int | None = Field(default=None, ge=1, le=2_147_483_647)
    supports_tools: bool | None = None
    supports_vision: bool | None = None
    supports_json_schema: bool | None = None
    supports_streaming: bool | None = None
    input_modalities: list[str] | None = None
    output_modalities: list[str] | None = None


@router.put("/model-capabilities")
def upsert_model_capability(request: ModelCapabilityRequest, session: Session = Depends(get_session)):
    """Hand-entered capability override. Wins over provider refreshes."""
    model_id = (request.model_id or "").strip()
    if not model_id:
        raise ValidationError("model_id is required")
    for field_name, value in (
        ("context_window", request.context_window),
        ("max_output_tokens", request.max_output_tokens),
    ):
        if value is not None and value <= 0:
            raise ValidationError(f"{field_name} must be positive")
    from core.entities import LLMModelCapability

    provider_key = (request.provider_id or "").strip()
    entry: dict[str, Any] = {
        "model_id": model_id,
        "provider_key": provider_key,
        "context_window": request.context_window,
        "max_output_tokens": request.max_output_tokens,
        "supports_tools": request.supports_tools,
        "supports_vision": request.supports_vision,
        "supports_json_schema": request.supports_json_schema,
        "supports_streaming": request.supports_streaming,
        "source": "user",
    }
    if request.input_modalities is not None:
        entry["input_modalities"] = request.input_modalities
    if request.output_modalities is not None:
        entry["output_modalities"] = request.output_modalities
    upsert_capabilities(session, provider_key, [entry])
    session.commit()
    row = session.exec(
        select(LLMModelCapability).where(
            LLMModelCapability.provider_key == provider_key,
            LLMModelCapability.model_id == model_id,
        )
    ).first()
    return {"status": "success", "capability": row_to_dict(row) if row else entry}


@router.delete("/model-capabilities")
def delete_model_capability(provider_id: str = "", model_id: str = "", session: Session = Depends(get_session)):
    """Delete one capability row (provider refresh may recreate it)."""
    from core.entities import LLMModelCapability

    model_id = (model_id or "").strip()
    if not model_id:
        raise ValidationError("model_id is required")
    provider_key = (provider_id or "").strip()
    row = session.exec(
        select(LLMModelCapability).where(
            LLMModelCapability.provider_key == provider_key,
            LLMModelCapability.model_id == model_id,
        )
    ).first()
    if row is None:
        raise NotFoundError("LLM model capability", model_id)
    session.delete(row)
    session.commit()
    return {"status": "success"}


async def _check_single_provider_health(provider: Provider) -> dict:
    """Check health for one LLM provider. Returns a status dict."""
    try:
        runtime = await resolve_provider_runtime_async(provider)
        if runtime.mode == "in_process":
            models: list[str] = []
            healthy = False
            error = None
            try:
                from services.engines.engine_factory import get_engine

                engine = get_engine(provider.id, provider)
                if engine is None:
                    return {
                        "provider_id": provider.id,
                        "provider_type": provider.type,
                        "enabled": bool(provider.enabled),
                        "healthy": False,
                        "models": [],
                        "error": "No in-process engine available for this provider",
                        "worker_url": None,
                        "latency_ms": None,
                    }
                started = time.perf_counter()
                health = await asyncio.wait_for(engine.check_health(), timeout=15.0)
                latency_ms = round((time.perf_counter() - started) * 1000, 1)
                healthy = health.get("status") in ("healthy", "ok") or bool(health.get("ready", False))
                if healthy:
                    try:
                        models = _extract_model_ids(await asyncio.wait_for(engine.list_models(""), timeout=15.0))
                    except Exception as exc:
                        # Same honesty as the single-provider test route: a failed
                        # listing must not read as "this provider serves no models".
                        error = f"Model list failed: {exc}"
                        logger.warning("llm_list_models_fetch_failed", provider_id=provider.id, error=str(exc))
                elif health.get("error"):
                    error = str(health.get("error"))
                return {
                    "provider_id": provider.id,
                    "provider_type": provider.type,
                    "enabled": bool(provider.enabled),
                    "healthy": healthy,
                    "models": models,
                    "error": error,
                    "worker_url": None,
                    "latency_ms": latency_ms,
                }
            except Exception as e:
                return {
                    "provider_id": provider.id,
                    "provider_type": provider.type,
                    "enabled": bool(provider.enabled),
                    "healthy": False,
                    "models": [],
                    "error": f"Health check failed: {e}",
                    "worker_url": None,
                    "latency_ms": None,
                }

        if not runtime.worker_url:
            return {
                "provider_id": provider.id,
                "provider_type": provider.type,
                "enabled": bool(provider.enabled),
                "healthy": False,
                "models": [],
                "error": "No worker URL configured for this provider",
                "worker_url": None,
                "latency_ms": None,
            }

        base_url = runtime.worker_url.rstrip("/")
        models: list[str] = []
        error = None
        healthy = False
        latency_ms = None

        client = get_http_client()
        started = time.perf_counter()
        try:
            resp = await client.get(f"{base_url}/health", timeout=10.0)
            latency_ms = round((time.perf_counter() - started) * 1000, 1)
            healthy = resp.status_code == 200
        except Exception as e:
            error = f"Health check failed: {e}"
            latency_ms = round((time.perf_counter() - started) * 1000, 1)

        if healthy:
            try:
                models = _extract_model_ids(await _fetch_remote_list_models(base_url))
            except Exception as exc:
                error = f"Model list failed: {exc}"
                logger.warning("llm_list_models_fetch_failed", url=base_url, error=str(exc))

        return {
            "provider_id": provider.id,
            "provider_type": provider.type,
            "enabled": bool(provider.enabled),
            "healthy": healthy,
            "models": models,
            "error": error,
            "worker_url": base_url,
            "latency_ms": latency_ms,
        }
    except Exception as e:
        return {
            "provider_id": provider.id,
            "provider_type": provider.type,
            "enabled": bool(provider.enabled),
            "healthy": False,
            "models": [],
            "error": str(e),
            "worker_url": None,
            "latency_ms": None,
        }


@router.get("/providers/health")
async def get_providers_health(session: Session = Depends(get_session)):
    """Aggregate health check for all LLM providers.

    Runs checks in parallel across every registered LLM/hybrid provider.
    Returns per-provider status including health, available models, latency, and errors.
    """
    providers = await asyncio.to_thread(
        lambda: session.exec(
            select(Provider).where(Provider.worker_type.in_(["llm", "hybrid"]))  # noqa: E712
        ).all()
    )
    results = await asyncio.gather(
        *[_check_single_provider_health(p) for p in providers],
        return_exceptions=False,
    )
    return {
        "providers": results,
        "healthy_count": sum(1 for r in results if r.get("healthy")),
        "total_count": len(results),
    }


@router.get("/agents/with-variants")
def list_agents_with_variants(session: Session = Depends(get_session)):
    """Return all agent profiles together with their prompt variants.

    Each profile includes its resolved active variant (if any) and the full
    variant list. Useful for the LLM Studio dashboard's agent management view.
    """
    profiles = session.exec(
        select(AgentProfile).order_by(AgentProfile.is_builtin.desc(), AgentProfile.created_at.asc())
    ).all()

    all_variants = session.exec(
        select(AgentPromptVariant).order_by(AgentPromptVariant.is_active.desc(), AgentPromptVariant.name.asc())
    ).all()
    variants_by_agent: dict[str, list[AgentPromptVariant]] = {}
    for v in all_variants:
        variants_by_agent.setdefault(v.agent_id, []).append(v)

    result: list[dict] = []
    for profile in profiles:
        variants = variants_by_agent.get(profile.id, [])
        resolved = resolve_agent(session, profile.slug, require_enabled=False)
        active_variant_slug = resolved.variant_slug if resolved else None
        resolved_template = resolved.prompt_template if resolved else profile.system_prompt_template

        result.append(
            {
                "id": profile.id,
                "slug": profile.slug,
                "name": profile.name,
                "agent_type": profile.agent_type,
                "description": profile.description,
                "system_prompt_template": profile.system_prompt_template,
                "model_target": profile.model_target,
                "model_override": profile.model_override,
                "is_builtin": profile.is_builtin,
                "enabled": bool(profile.enabled),
                "temperature": profile.temperature,
                "top_p": profile.top_p,
                "max_tokens": profile.max_tokens,
                "avatar_path": profile.avatar_path,
                "active_variant_slug": active_variant_slug,
                "resolved_prompt_template": resolved_template,
                "variants": [
                    {
                        "id": v.id,
                        "agent_id": v.agent_id,
                        "slug": v.slug,
                        "name": v.name,
                        "description": v.description,
                        "system_prompt_template": v.system_prompt_template,
                        "temperature": v.temperature,
                        "top_p": v.top_p,
                        "max_tokens": v.max_tokens,
                        "is_active": bool(v.is_active),
                        "selection_hint": v.selection_hint,
                        "tags": v.tags,
                        # The scopes, so a client can tell WHICH situations a
                        # variant applies to without a second request — and so the
                        # cross-agent prompt library can show them.
                        "model_scope": v.model_scope,
                        "gate_scope": v.gate_scope,
                    }
                    for v in variants
                ],
            }
        )
    return result


@router.get("/runtime-defaults")
def get_runtime_defaults(session: Session = Depends(get_session)):
    """Return GLOBAL sampling/limits plus the resolved `rp` effective values.

    `max_context_tokens`/`max_output_tokens` stay global on purpose: the chat
    slider uses them as the inherit target when it PATCHes a chat. Consumers
    that need the model-aware answer read the `effective_*` keys.
    """
    from config import get_config
    from services.context_builder import DEFAULT_MAX_TOKENS
    from services.decision_schema import IMAGE_TRIGGER_THRESHOLD, UPDATER_GATE_THRESHOLD
    from services.llm_config import effective_limits

    cfg = get_config()
    ai_cfg = cfg.get("ai") or {}
    llm_job = (cfg.get("jobs") or {}).get("llm") or {}
    try:
        limits = effective_limits(session, "rp")
    except Exception:
        limits = {}
    effective_sampler = limits.get("sampler") or {}
    return {
        "max_context_tokens": ai_cfg.get("maxContextTokens") or DEFAULT_MAX_TOKENS,
        "max_output_tokens": ai_cfg.get("max_output_tokens"),
        "temperature": ai_cfg.get("temperature"),
        "top_p": ai_cfg.get("top_p"),
        "frequency_penalty": ai_cfg.get("frequency_penalty"),
        "presence_penalty": ai_cfg.get("presence_penalty"),
        "effective_max_context_tokens": limits.get("context_budget"),
        "effective_max_output_tokens": limits.get("max_output_tokens"),
        "effective_temperature": effective_sampler.get("temperature"),
        "effective_top_p": effective_sampler.get("top_p"),
        "director_mode": "steered",
        "gate_threshold": UPDATER_GATE_THRESHOLD,
        "image_threshold": IMAGE_TRIGGER_THRESHOLD,
        "rag_enabled": ai_cfg.get("ragEnabled", True),
        "rag_max_distance": ai_cfg.get("ragMaxDistance", 0.6),
        "memory_extraction_enabled": ai_cfg.get("memoryExtractionEnabled", True),
        "tts_enabled": ai_cfg.get("ttsEnabled", True),
        "idle_sim_enabled": ai_cfg.get("idleSimEnabled", False),
        "idle_sim_interval_seconds": ai_cfg.get("idleSimIntervalSeconds", 600),
        "llm_timeout": llm_job.get("timeout"),
        "llm_max_retries": llm_job.get("max_retries"),
        "llm_stagger_delay": llm_job.get("stagger_delay"),
    }


class UpdateQuestionOverrideRequest(BaseModel):
    enabled: bool | None = None
    question: str | None = None
    options: dict[str, str] | None = None
    directive: str | None = None
    threshold: float | None = None


class CreateCustomQuestionRequest(BaseModel):
    key: str
    question: str
    directive: str
    threshold: float = 0.60
    enabled: bool = True


@router.get("/pipeline")
def get_chat_pipeline():
    """Return the declarative 6-stage chat pipeline manifest and stage limits."""
    from services.chat_pipeline import get_pipeline_manifest

    return get_pipeline_manifest()


@router.get("/questions")
def get_pipeline_questions(session: Session = Depends(get_session)):
    """Return all Laya questions across triage, audit, and chaining stages with active override status."""
    from services.laya_questions import list_all_pipeline_questions

    return list_all_pipeline_questions(session)


@router.put("/questions/{stage}/{key}")
def update_pipeline_question_override(
    stage: str,
    key: str,
    req: UpdateQuestionOverrideRequest,
    session: Session = Depends(get_session),
):
    """Enable/disable a question or update its wording, option hints, or thresholds."""
    from services.laya_questions import save_or_update_question_override

    updated = save_or_update_question_override(
        session,
        stage,
        key,
        enabled=req.enabled,
        question=req.question,
        options=req.options,
        directive=req.directive,
        threshold=req.threshold,
    )
    return {
        "id": updated.id,
        "stage": updated.stage,
        "key": updated.key,
        "enabled": updated.enabled,
        "question": updated.question,
        "options": updated.options,
        "directive": updated.directive,
        "threshold": updated.threshold,
        "is_custom": updated.is_custom,
    }


@router.post("/questions/{stage}/custom")
def create_pipeline_custom_question(
    stage: str,
    req: CreateCustomQuestionRequest,
    session: Session = Depends(get_session),
):
    """Author a new custom boolean question with an actor directive in LLM Studio."""
    from services.laya_questions import save_or_update_question_override

    created = save_or_update_question_override(
        session,
        stage,
        req.key,
        enabled=req.enabled,
        question=req.question,
        directive=req.directive,
        threshold=req.threshold,
        is_custom=True,
    )
    return {
        "id": created.id,
        "stage": created.stage,
        "key": created.key,
        "enabled": created.enabled,
        "question": created.question,
        "directive": created.directive,
        "threshold": created.threshold,
        "is_custom": True,
    }


@router.delete("/questions/{stage}/{key}")
def delete_pipeline_question_override(
    stage: str,
    key: str,
    session: Session = Depends(get_session),
):
    """Reset a built-in question to default or delete a user-authored custom question."""
    from services.laya_questions import delete_question_override

    success = delete_question_override(session, stage, key)
    return {"success": success}
