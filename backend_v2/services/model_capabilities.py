"""Persisted model capability registry.

Providers describe their models very unevenly: OpenRouter publishes context
lengths, modalities, supported parameters and pricing; a bare
OpenAI-compatible endpoint may publish only ids; the embedded registry knows
its own models exactly. This module normalises all three shapes into one
stored row per (provider_key, model_id) so budget resolution — not guesswork —
decides how much context and output a model gets.

Rules that matter:
- ``None`` means unknown. A field the provider did not report stays ``None``
  and must never gate a request; only a known ``False`` may.
- Rows entered by hand (``source="user"``) are authoritative: a later
  provider refresh fills their gaps but never overwrites their values.
- ``provider_key=""`` rows are provider-agnostic (registry-synthesised or
  hand-entered without a provider) and are consulted after provider rows.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, select

from core.entities import LLMModelCapability
from infrastructure.logging import get_logger

logger = get_logger("model_capabilities")

_MERGE_FIELDS = (
    "context_window",
    "max_output_tokens",
    "supports_tools",
    "supports_vision",
    "supports_json_schema",
    "supports_streaming",
    "input_modalities",
    "output_modalities",
    "pricing",
    "raw",
)

_CONTEXT_PATHS = (
    "context_length",
    "context_window",
    "input_token_limit",
    "max_input_tokens",
    "max_context_length",
    "max_context_tokens",
    "limits.context_length",
    "limits.input_token_limit",
    "limits.max_input_tokens",
    "meta.llm.context_length",
    "top_provider.context_length",
    "capabilities.context_length",
)

_OUTPUT_PATHS = (
    "max_output_tokens",
    "max_completion_tokens",
    "limits.max_output_tokens",
    "top_provider.max_completion_tokens",
)

_VISION_MODALITIES = {"image", "vision", "input_image", "image_url"}


def _dig(raw: dict, dotted: str) -> Any:
    cur: Any = raw
    for part in dotted.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _first_present(raw: dict, paths: tuple[str, ...]) -> Any:
    for path in paths:
        value = _dig(raw, path)
        if value is not None:
            return value
    return None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _as_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _as_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(v) for v in value if v is not None]


def _supported_params(raw: dict) -> list[str]:
    value = raw.get("supported_parameters")
    return [str(v) for v in value] if isinstance(value, list) else []


def _cap_bool(raw: dict, *names: str) -> bool | None:
    caps = raw.get("capabilities")
    if isinstance(caps, dict):
        for name in names:
            value = _as_bool(caps.get(name))
            if value is not None:
                return value
    for name in names:
        value = _as_bool(raw.get(name))
        if value is not None:
            return value
    return None


def parse_capability_entry(provider_id: str, raw: Any) -> dict | None:
    """Normalise one upstream model-list entry into a capability dict.

    Accepts a bare string id or a provider ``/models`` dict. Unreported
    fields come back ``None``/empty — never guessed.
    """
    provider_key = (provider_id or "").strip()
    if isinstance(raw, str):
        model_id = raw.strip()
        if not model_id:
            return None
        return {
            "model_id": model_id,
            "provider_key": provider_key,
            "context_window": None,
            "max_output_tokens": None,
            "supports_tools": None,
            "supports_vision": None,
            "supports_json_schema": None,
            "supports_streaming": None,
            "input_modalities": [],
            "output_modalities": [],
            "pricing": None,
            "raw": {"id": model_id},
            "source": "provider",
        }
    if not isinstance(raw, dict):
        return None
    model_id = raw.get("id") or raw.get("path") or raw.get("name")
    if not model_id:
        return None
    model_id = str(model_id)

    params = _supported_params(raw)
    input_modalities = _as_str_list(_dig(raw, "architecture.input_modalities")) or _as_str_list(
        raw.get("input_modalities")
    )
    output_modalities = _as_str_list(_dig(raw, "architecture.output_modalities")) or _as_str_list(
        raw.get("output_modalities")
    )

    supports_tools = _cap_bool(raw, "tools", "supports_tools")
    if supports_tools is None and params:
        supports_tools = "tools" in params or "function_calling" in params

    supports_json = _cap_bool(raw, "json_schema", "supports_json_schema", "response_format")
    if supports_json is None and params:
        supports_json = "response_format" in params or "json_schema" in params

    supports_vision = _cap_bool(raw, "vision", "supports_vision")
    if supports_vision is None and input_modalities:
        supports_vision = any(m in _VISION_MODALITIES for m in input_modalities)

    pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else None

    return {
        "model_id": model_id,
        "provider_key": provider_key,
        "context_window": _as_int(_first_present(raw, _CONTEXT_PATHS)),
        "max_output_tokens": _as_int(_first_present(raw, _OUTPUT_PATHS)),
        "supports_tools": supports_tools,
        "supports_vision": supports_vision,
        "supports_json_schema": supports_json,
        "supports_streaming": _as_bool(_first_present(raw, ("supports_streaming", "capabilities.streaming"))),
        "input_modalities": input_modalities,
        "output_modalities": output_modalities,
        "pricing": pricing,
        "raw": raw,
        "source": "provider",
    }


def _registry_entry(model_id: str) -> dict | None:
    """Synthesise a capability dict from the embedded model registry."""
    try:
        from services.llm_router import get_router

        entry = get_router().registry.models.get(model_id)
    except Exception as exc:
        logger.warning("capability_registry_lookup_failed", model_id=model_id, error=str(exc))
        return None
    if entry is None:
        return None
    sampler = entry.sampler or {}
    return {
        "model_id": entry.id,
        "provider_key": "",
        "context_window": _as_int(entry.ctx),
        "max_output_tokens": _as_int(sampler.get("max_output_tokens") or sampler.get("max_tokens")),
        "supports_tools": None,
        "supports_vision": bool(entry.has_vision),
        "supports_json_schema": None,
        "supports_streaming": None,
        "input_modalities": ["text", "image"] if entry.has_vision else ["text"],
        "output_modalities": ["text"],
        "pricing": None,
        "raw": {"id": entry.id, "ctx": entry.ctx},
        "source": "registry",
    }


def row_to_dict(row: LLMModelCapability) -> dict[str, Any]:
    fetched = row.fetched_at
    return {
        "provider_key": row.provider_key,
        "model_id": row.model_id,
        "context_window": row.context_window,
        "max_output_tokens": row.max_output_tokens,
        "supports_tools": row.supports_tools,
        "supports_vision": row.supports_vision,
        "supports_json_schema": row.supports_json_schema,
        "supports_streaming": row.supports_streaming,
        "input_modalities": list(row.input_modalities or []),
        "output_modalities": list(row.output_modalities or []),
        "pricing": row.pricing,
        "raw": row.raw,
        "source": row.source,
        "fetched_at": fetched.isoformat() if isinstance(fetched, datetime) else fetched,
    }


def _is_set(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, list) and not value:
        return False
    return True


def upsert_capabilities(session: Session, provider_key: str, entries: list[Any]) -> int:
    """Merge capability entries into the registry. Flushes; caller commits.

    ``entries`` are parsed dicts (see :func:`parse_capability_entry`) or raw
    upstream entries. A ``source="user"`` row keeps its set fields against
    provider/registry refreshes; hand-entered rows always win.
    """
    provider_key = (provider_key or "").strip()
    now = datetime.now(timezone.utc)
    count = 0
    for entry in entries or []:
        parsed = (
            entry if isinstance(entry, dict) and "model_id" in entry else parse_capability_entry(provider_key, entry)
        )
        if not parsed:
            continue
        model_id = str(parsed["model_id"])
        key = str(parsed.get("provider_key") or provider_key)
        row = session.exec(
            select(LLMModelCapability).where(
                LLMModelCapability.provider_key == key,
                LLMModelCapability.model_id == model_id,
            )
        ).first()
        incoming_source = str(parsed.get("source") or "provider")
        if row is None:
            row = LLMModelCapability(provider_key=key, model_id=model_id, source=incoming_source, fetched_at=now)
            for field in _MERGE_FIELDS:
                if field in parsed:
                    setattr(row, field, parsed[field])
            session.add(row)
        else:
            user_owned = row.source == "user" and incoming_source != "user"
            for field in _MERGE_FIELDS:
                incoming = parsed.get(field)
                if not _is_set(incoming):
                    continue
                if user_owned and _is_set(getattr(row, field, None)):
                    continue
                setattr(row, field, incoming)
            if not user_owned:
                row.source = incoming_source
            row.fetched_at = now
            row.updated_at = now
        count += 1
    session.flush()
    return count


def list_capabilities(session: Session, provider_key: str) -> list[dict[str, Any]]:
    rows = session.exec(
        select(LLMModelCapability).where(LLMModelCapability.provider_key == (provider_key or "").strip())
    ).all()
    return [row_to_dict(r) for r in rows]


def get_model_capability(
    session: Session | None, provider_id: str | None, model_id: str | None
) -> dict[str, Any] | None:
    """Known capability for a model: provider row, then agnostic row, then
    a registry synthesis (persisted on lookup so later reads are cheap)."""
    if not model_id:
        return None
    model_id = str(model_id).strip()
    if not model_id:
        return None
    provider_key = (provider_id or "").strip()
    if session is not None:
        keys = [provider_key, ""] if provider_key else [""]
        for key in dict.fromkeys(keys):
            row = session.exec(
                select(LLMModelCapability).where(
                    LLMModelCapability.provider_key == key,
                    LLMModelCapability.model_id == model_id,
                )
            ).first()
            if row is not None:
                return row_to_dict(row)
        if not provider_key:
            # Override/pin targets carry provider_id=None (resolve_llm_target
            # :728), so their capability row — keyed under the serving
            # provider — was unreachable and limits fell back to 1024/32768
            # for pinned models (every story_continue job). Model ids are
            # provider-namespaced, so a model-only match is unambiguous
            # enough: take the first row for this model under any provider.
            row = session.exec(select(LLMModelCapability).where(LLMModelCapability.model_id == model_id)).first()
            if row is not None:
                return row_to_dict(row)
    synthesized = _registry_entry(model_id)
    if synthesized is None:
        return None
    if session is not None:
        # Flush-only write-through inside a savepoint: committing here would
        # persist unrelated pending caller changes, and rolling back would
        # discard them. The savepoint confines failure to this row.
        try:
            with session.begin_nested():
                upsert_capabilities(session, "", [synthesized])
        except Exception as exc:  # lookup must not fail on the write-through
            logger.debug("capability_registry_write_failed", model_id=model_id, error=str(exc))
    return synthesized


def seed_registry_capabilities(session: Session) -> int:
    """Persist agnostic rows for every embedded-registry model."""
    try:
        from services.llm_router import get_router

        models = list(get_router().registry.models.values())
    except Exception:
        return 0
    entries = []
    for entry in models:
        synthesized = _registry_entry(entry.id)
        if synthesized is not None:
            entries.append(synthesized)
    return upsert_capabilities(session, "", entries)
