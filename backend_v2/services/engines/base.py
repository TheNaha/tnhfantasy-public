"""
Base In-Process Engine Interface.

Defines the contract for in-process compute providers (Modal, Direct ComfyUI, etc.),
allowing backend_v2 to dispatch inference, stream progress, query models, and retrieve
output files directly without requiring separate container microservices.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, AsyncIterator, Dict, List

import base64
import inspect
import logging
import os

import httpx

logger = logging.getLogger(__name__)


#: The OpenAI-style end-of-stream sentinel, compared against the payload.
SSE_DONE = "[DONE]"


def sse_payload(line: str) -> str | None:
    """Payload of one ``data:`` SSE line, or None. Port of
    provider_core.sse.sse_payload: accepts ``data:``, ``data:{..}``,
    ``data:  {..}``, ``data: [DONE]``; keeps the payload tail intact."""
    candidate = line.rstrip("\r\n").lstrip()
    if not candidate.startswith("data:"):
        return None
    return candidate.removeprefix("data:").lstrip()


async def iter_sse_data(lines) -> AsyncIterator[str | None]:
    """Yield each ``data:`` frame's payload from an aiter_lines() source.

    Port of provider_core.sse.iter_sse_data (minus the job-tracker probe):
    a frame is one or more data lines dispatched by a blank line; ``[DONE]``
    flushes any buffered frame then ends the stream; a frame still buffered
    at EOF is flushed rather than dropped (the trailing-newline loss).
    """
    buffer: list[str] = []
    async for raw_line in lines:
        if raw_line.strip():
            one = sse_payload(raw_line)
            if one is None:
                continue
            if one == SSE_DONE:
                if buffer:
                    trailing = "\n".join(buffer)
                    buffer.clear()
                    if trailing.strip():
                        yield trailing
                return
            buffer.append(one)
            continue
        if not buffer:
            continue
        payload = "\n".join(buffer)
        buffer.clear()
        if payload.strip():
            yield payload
    if buffer:
        payload = "\n".join(buffer)
        buffer.clear()
        if payload.strip():
            yield payload


def retryable_for_status(status_code: int, detail: Any = None) -> bool:
    """Mirror provider_core.responses.retryable_for_status.

    4xx is permanent (re-dispatching reproduces the failure on every
    provider for the same money), except 408/429 which invite a retry;
    5xx is transient. A dict detail with an explicit ``retryable`` marker
    wins. Kept here so every engine shares one rule without importing
    provider_core.
    """
    if isinstance(detail, dict) and detail.get("retryable") is not None:
        return bool(detail["retryable"])
    if status_code in (408, 429):
        return True
    return status_code >= 500


def retryable_for_exception(exc: BaseException) -> bool:
    """Mirror provider_core.responses.retryable_for_exception.

    httpx.HTTPStatusError maps via its status; Timeout/Connect errors are
    transient; anything else (parse bugs, programming errors) is permanent.
    """
    marker = getattr(exc, "retryable", None)
    if isinstance(marker, bool):
        return marker
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        return retryable_for_status(status)
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return retryable_for_status(status)
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError)):
        return True
    # Fallback: engine RuntimeErrors embed the upstream status as
    # "HTTP {code}" without a typed status_code (direct/beam/modal list,
    # validate, get-file, download). A 5xx/408/429 there is transient and
    # must not read as permanent clean-sweep material.
    import re

    m = re.search(r"http\s+(\d{3})", str(exc), re.IGNORECASE)
    if m:
        try:
            return retryable_for_status(int(m.group(1)))
        except ValueError:
            pass
    return False


def clamp_timeout(value: Any, default: float = 3600.0) -> float:
    """Coerce an inference timeout to a positive float.

    Mirrors the container clients' ``max(1.0, ...)`` guard: ``asyncio.timeout``
    with ``<= 0`` expires instantly (or raises ValueError), so a garbage or
    zero timeout must never reach it.
    """
    try:
        clamped = float(value if value else default)
    except (TypeError, ValueError):
        return default
    return max(1.0, clamped)


def is_auth_error(exc: BaseException) -> bool:
    """Whether this exception looks like rejected credentials (401/403).

    Auth failures are permanent: re-dispatching to another provider (or the
    same one after failover) reproduces the failure while spending a retry,
    so they must surface with ``retryable: False`` like the container
    clients' marker-less failure.
    """
    if isinstance(exc, EngineAuthError):
        return True
    for holder in (exc, getattr(exc, "response", None)):
        status = getattr(holder, "status_code", None)
        if status in (401, 403):
            return True
    text = f"{type(exc).__name__}: {exc}".lower()
    # NOTE: no bare "401"/"403" substring match — a size, count or port
    # containing those digits (e.g. "4010 bytes", "port 4031") is not an
    # auth rejection. Match word-boundary HTTP statuses and phrases only.
    import re

    if re.search(r"\b401\b|\b403\b", text):
        return True
    return any(
        marker in text
        for marker in (
            "unauthorized",
            "unauthenticated",
            "invalid credentials",
            "invalid token",
            "forbidden",
            "access denied",
        )
    )


def parse_sse_json(data_str: str) -> dict[str, Any] | None:
    """Parse one SSE data frame into a dict, or None when skippable.

    Non-dict JSON (list/str) and decode failures return None so the caller skips
    the frame instead of raising AttributeError on ``.get``. Catches
    ValueError+TypeError, not just JSONDecodeError, so a malformed UTF-8 frame
    is skipped rather than killing the stream.
    """
    import json

    try:
        data = json.loads(data_str)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def get_file_size_cap() -> int:
    """Ceiling for streamed get-file bodies, mirroring provider_core.

    Override with ``PROVIDER_GET_FILE_MAX_BYTES``. Zero or negative disables
    the cap (same semantics as the container side).
    """
    import os

    default = 512 * 1024 * 1024
    raw = os.getenv("PROVIDER_GET_FILE_MAX_BYTES", "").strip()
    if not raw:
        return default
    try:
        cap = int(raw)
    except (TypeError, ValueError):
        return default
    return cap if cap > 0 else 0


def _files_from(payload: Any) -> List[Dict[str, Any]]:
    """Accept the storage app's dict dialect or a bare JSON array.

    Mirrors provider_core.responses.files_from: the agent answers a dict with
    a ``files`` key today, but a proxy in front of it may answer a bare JSON
    array — accept either, and degrade to [] rather than raising.
    """
    if isinstance(payload, list):
        files = payload
    elif isinstance(payload, dict):
        files = payload.get("files", [])
    else:
        return []
    if not isinstance(files, list):
        return []
    return [f for f in files if isinstance(f, dict)]


class EngineAuthError(RuntimeError):
    """Upstream rejected our credentials (HTTP 401/403 or equivalent).

    Raised by reconcile-probe methods (list/validate) instead of degrading
    to an empty success: a 401 that reads as "no files, nothing invalid"
    is the clean-sweep regression the container clients fixed by raising
    on non-200 (beam/client.py:493-497, remote_comfy/client.py:479-484).
    Callers that fan out per directory (maintenance scans, reconciliation)
    already catch Exception per directory, so this surfaces in their error
    lists instead of silently passing.
    """

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class FileTooLargeError(ValueError):
    """A provider file exceeds the get-file/streaming ceiling.

    Subclasses ValueError so existing ``except ValueError`` sites keep
    catching it, but carries the byte counts so a future HTTP route can map
    it to 413 (like the containers' ``HTTPException(413)``) instead of the
    500 an unmapped ValueError would produce. Raised for over-cap reads in
    every engine's ``get_file_stream``; job_processing treats it like any
    other fetch failure (skip that artifact, not the job).
    """

    def __init__(self, path: str, size: int | None = None, cap: int | None = None):
        self.path = path
        self.size = size
        self.cap = cap
        detail = f"'{path}'"
        if size is not None and cap is not None:
            detail += f" is {size} bytes; limit is {cap} bytes"
        elif cap is not None:
            detail += f" exceeds the {cap}-byte limit"
        super().__init__(f"File {detail}")


def get_upload_size_cap() -> int:
    """Ceiling for uploaded file bodies, mirrored by every container.

    The containers enforce the SAME knob (env ``PROVIDER_UPLOAD_MAX_BYTES``,
    default 512 MiB, zero or negative disables) on their side:

    * ``deployables/beam/beam_app.py`` ``upload_file`` (decoded bytes),
    * ``deployables/modal/image/modal_app.py`` ``FileStorage.put_file``,
    * ``remote_agent/server.py`` ``upload_file`` (encoded length via
      ``UPLOAD_MAX_BYTES_ENCODED``, same env, legacy alias
      ``REMOTE_AGENT_UPLOAD_MAX_BYTES``),

    each reading ``get_upload_size_cap()`` from its own copy of
    ``provider*_core/http_client.py`` — the copies are a deliberate fork,
    pinned together by ``tests/test_provider_core_parity.py``. The backend's
    own pre-check in ``api/routes/files.py`` is the route-local half.
    """
    import os

    default = 512 * 1024 * 1024
    raw = os.getenv("PROVIDER_UPLOAD_MAX_BYTES", "").strip()
    if not raw:
        return default
    try:
        cap = int(raw)
    except (TypeError, ValueError):
        return default
    return cap if cap > 0 else 0


#: Encoded (base64) counterpart of the upload cap, mirroring
#: provider_core.models.UPLOAD_MAX_BYTES_ENCODED = (n//3)*4 + 4096.
def get_upload_max_bytes_encoded() -> int:
    cap = get_upload_size_cap()
    return (cap // 3) * 4 + 4096 if cap else 0


def encoded_upload_over_cap(encoded_len: int) -> bool:
    """Is a base64 body over the upload cap?

    The one place the encoded-length verdict is made. `get_upload_size_cap`
    answers 0 for *disabled*, so a bare `encoded_len > cap` is true for every
    non-empty body — which is how four engines came to refuse all uploads for
    an operator who set PROVIDER_UPLOAD_MAX_BYTES=0 to turn the cap off.
    """
    cap = get_upload_max_bytes_encoded()
    return bool(cap) and encoded_len > cap


#: Model directories every image engine reconciles, mirroring
#: provider_core.models.MODEL_DIRECTORIES. Kept here (not imported from
#: provider_containers) so the backend never depends on the containers it
#: is deprecating.
def determine_download_token(url: str, hf_token: str | None = None, civitai_token: str | None = None) -> str | None:
    """Single source of truth for which registry token authenticates a download URL.

    Replaces the four drifted copies that lived on the engines. Instance tokens
    (passed in) take precedence; env tokens are the fallback so hosted/LLM
    engines that carry no instance credentials still resolve.
    """
    lowered = (url or "").lower()
    if "huggingface.co" in lowered:
        return hf_token or os.getenv("HF_TOKEN", "") or None
    if "civitai.com" in lowered or "civitai.red" in lowered:
        return civitai_token or os.getenv("CIVITAI_TOKEN", "") or None
    return None


MODEL_DIRECTORIES = [
    "models/checkpoints",
    "models/loras",
    "models/vae",
    "models/controlnet",
    "models/unet",
    "models/clip",
    "models/upscale_models",
    "models/embeddings",
    "models/hypernetworks",
    "models/aesthetics",
    "models/poses",
    "models/wildcards",
    "models/ultralytics/bbox",
    "models/ultralytics/seg",
    "models/motion_modules",
    "models/clip_vision",
    "models/ipadapter",
]

#: Canonical TaskEvent kinds, mirroring
#: provider_core.utils._TASK_EVENT_KINDS. A payload carrying one of these
#: in ``event`` is already translated and must pass through untouched —
#: never be misread as a legacy ``{"status": ...}`` update.
CANONICAL_EVENT_KINDS = frozenset(
    {
        "started",
        "progress",
        "delta",
        "node",
        "cached_nodes",
        "completed",
        "failed",
        "cancelled",
        "preview",
    }
)


@dataclass(frozen=True)
class Usage:
    """Token accounting reported by an upstream LLM endpoint.

    Four dialects report the same three facts under different names; this is
    the one shape the reducer and the cost dashboard read. A field the
    provider omitted stays ``None`` — "not reported" is not zero tokens.
    """

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cached_tokens: int | None = None
    cache_creation_tokens: int | None = None

    def to_dict(self) -> dict[str, int | None]:
        out: dict[str, int | None] = {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }
        if self.cached_tokens is not None:
            out["cached_tokens"] = self.cached_tokens
        if self.cache_creation_tokens is not None:
            out["cache_creation_tokens"] = self.cache_creation_tokens
        return out

    @property
    def is_empty(self) -> bool:
        return (
            self.prompt_tokens is None
            and self.completion_tokens is None
            and self.total_tokens is None
            and self.cached_tokens is None
        )


def _int_or_none(value: Any) -> int | None:
    """An upstream count as an int, or None. A bool is not a token count."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def usage_from_openai(data: Any) -> Usage | None:
    """Normalize an OpenAI-compatible ``usage`` object (including DeepSeek / OmniRoute / OpenRouter cache fields)."""
    if not isinstance(data, dict):
        return None
    prompt = _int_or_none(data.get("prompt_tokens"))
    completion = _int_or_none(data.get("completion_tokens"))
    total = _int_or_none(data.get("total_tokens"))
    if total is None and (prompt is not None or completion is not None):
        total = (prompt or 0) + (completion or 0)
    details = data.get("prompt_tokens_details") if isinstance(data.get("prompt_tokens_details"), dict) else {}
    cached = (
        _int_or_none(details.get("cached_tokens"))
        if details
        else None
    )
    if cached is None:
        cached = (
            _int_or_none(data.get("cached_tokens"))
            or _int_or_none(data.get("prompt_cache_hit_tokens"))
            or _int_or_none(data.get("cache_read_input_tokens"))
        )
    cache_creation = _int_or_none(data.get("cache_creation_input_tokens")) or _int_or_none(
        data.get("cache_creation_tokens")
    )
    usage = Usage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        cached_tokens=cached,
        cache_creation_tokens=cache_creation,
    )
    return None if usage.is_empty else usage


def usage_from_anthropic(data: Any) -> Usage | None:
    """Normalize Anthropic's ``usage`` object (input/output + prompt cache read/creation tokens)."""
    if not isinstance(data, dict):
        return None
    prompt = _int_or_none(data.get("input_tokens"))
    completion = _int_or_none(data.get("output_tokens"))
    cached = _int_or_none(data.get("cache_read_input_tokens"))
    cache_creation = _int_or_none(data.get("cache_creation_input_tokens"))
    total = None if prompt is None and completion is None else (prompt or 0) + (completion or 0)
    usage = Usage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        cached_tokens=cached,
        cache_creation_tokens=cache_creation,
    )
    return None if usage.is_empty else usage


def usage_from_google(data: Any) -> Usage | None:
    """Normalize Gemini's ``usageMetadata`` object (including cachedContentTokenCount)."""
    if not isinstance(data, dict):
        return None
    prompt = _int_or_none(data.get("promptTokenCount"))
    completion = _int_or_none(data.get("candidatesTokenCount"))
    total = _int_or_none(data.get("totalTokenCount"))
    cached = _int_or_none(data.get("cachedContentTokenCount"))
    if total is None and (prompt is not None or completion is not None):
        total = (prompt or 0) + (completion or 0)
    usage = Usage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        cached_tokens=cached,
    )
    return None if usage.is_empty else usage


def merge_usage(base: Usage | None, extra: Usage | None) -> Usage | None:
    """Combine two partial usage reports, preferring the non-None fields.

    Anthropic reports input tokens at ``message_start`` and output tokens at
    ``message_delta``, so neither frame carries the whole count. This fills
    the gaps without turning an omitted field into a zero.
    """
    if base is None:
        return extra
    if extra is None:
        return base
    prompt = extra.prompt_tokens if extra.prompt_tokens is not None else base.prompt_tokens
    completion = extra.completion_tokens if extra.completion_tokens is not None else base.completion_tokens
    total = extra.total_tokens if extra.total_tokens is not None else base.total_tokens
    cached = extra.cached_tokens if extra.cached_tokens is not None else base.cached_tokens
    cache_creation = (
        extra.cache_creation_tokens if extra.cache_creation_tokens is not None else base.cache_creation_tokens
    )
    if total is None and (prompt is not None or completion is not None):
        total = (prompt or 0) + (completion or 0)
    merged = Usage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        cached_tokens=cached,
        cache_creation_tokens=cache_creation,
    )
    return None if merged.is_empty else merged


@dataclass(frozen=True)
class LLMResult:
    """The canonical result of one LLM generation, built by every engine.

    Engines used to yield a bare ``{"event": "completed", "outputs": [...]}``
    and drop ``finish_reason``/``usage`` on the floor, so the pipeline's
    length-continuation check read a field nothing populated and the reducer
    counted SSE chunks as tokens. This carries what the provider actually
    reported, in one shape, so the pipeline and the UI read the same facts.
    """

    job_id: str | None
    content: str
    tool_calls: list[dict[str, Any]]
    model: str
    provider_id: str
    finish_reason: str | None = None
    usage: Usage | None = None
    cancelled: bool = False

    def output(self) -> dict[str, Any]:
        output: dict[str, Any] = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            output["tool_calls"] = self.tool_calls
        if self.finish_reason is not None:
            output["finish_reason"] = self.finish_reason
        if self.usage is not None:
            output["usage"] = self.usage.to_dict()
        if self.cancelled:
            output["cancelled"] = True
        return output

    def completed_event(self) -> dict[str, Any]:
        event: dict[str, Any] = {
            "event": "completed",
            "job_id": self.job_id,
            "provider_id": self.provider_id,
            "model": self.model,
            "outputs": [self.output()],
        }
        if self.finish_reason is not None:
            event["finish_reason"] = self.finish_reason
        if self.usage is not None:
            event["usage"] = self.usage.to_dict()
        return event

    def cancelled_event(self, message: str = "Job cancelled by user") -> dict[str, Any]:
        event = self.completed_event()
        event["event"] = "cancelled"
        event["message"] = message
        event["outputs"][0]["cancelled"] = True
        return event


class ContextLengthError(RuntimeError):
    """Upstream rejected the prompt because it exceeds the model's context window."""

    def __init__(self, message: str, *, provider_id: str | None = None) -> None:
        super().__init__(message)
        self.provider_id = provider_id


#: Substrings upstream APIs use when the prompt, not the credentials or the
#: request shape, is what they rejected. Kept deliberately narrow: "max_tokens"
#: alone is often an invalid *output* limit, which retrying with a shorter
#: context would never fix.
_CONTEXT_LENGTH_MARKERS = (
    "context length",
    "context window",
    "maximum context",
    "exceeds the maximum",
    "too many tokens",
    "prompt is too long",
    "input is too long",
)


def is_context_length_error(detail: Any) -> bool:
    """Whether an upstream failure message reports an over-long prompt."""
    if not isinstance(detail, str):
        detail = str(detail or "")
    text = detail.lower()
    return any(marker in text for marker in _CONTEXT_LENGTH_MARKERS)


#: Events that end a job's stream — used by every engine's fetcher loop to know
#: when to stop listening. Centralised here so a new terminal kind (e.g.
#: ``"timeout"``) updates all three engines at once instead of being silently
#: missed in one of them — the old per-engine tuple drift let a ``cancelled``
#: frame be reported as ``completed`` by beam but correctly as ``cancelled``
#: by modal, because beam_engine omitted ``cancelled`` from its inline set.
TERMINAL_EVENTS = frozenset({"completed", "failed", "cancelled"})

#: Legacy statuses that carry no progress and translate to nothing,
#: mirroring provider_core.utils.comfy_status_to_task_event.
_QUIET_LEGACY_STATUSES = frozenset({"execution_interrupted", "execution_start", "queued"})


def translate_legacy_image_update(update: Any, job_id: str | None) -> dict[str, Any] | None:
    """Translate one legacy ComfyUI ``{"status": ...}`` dict into a canonical event.

    Port of provider_core.utils.comfy_status_to_task_event, returning plain
    dicts instead of TaskEvent models. Canonical ``{"event": ...}`` payloads
    pass through with ``job_id`` filled in; anything without meaningful
    progress returns None.
    """
    if not isinstance(update, dict):
        return None
    event_kind = update.get("event")
    if event_kind in CANONICAL_EVENT_KINDS:
        return {**update, "job_id": job_id}
    status = (update.get("status") or "").lower()
    data = update.get("data") or {}

    if status == "success":
        # Only a terminal success promotes to completed. A progress update
        # carrying image previews must not (parity with
        # provider_core.utils.comfy_status_to_task_event which requires
        # status=="success").
        # ComfyUI returns images as a list of {"data": base64, ...} or
        # {"filename": ..., "subfolder": ..., "type": ...}. The canonical
        # artifact keeps the storage ``type`` as ``image_type`` and marks
        # base64 payloads so the reducer decodes them instead of treating
        # them as already-on-disk files.
        raw_images = update.get("images") or data.get("images") or []
        if isinstance(raw_images, dict):
            raw_images = [raw_images]
        artifacts = []
        for img in raw_images:
            if not isinstance(img, dict):
                continue
            data = img.get("data")
            if isinstance(data, bytes):
                # Modal remotes hand back raw bytes objects; the wire and
                # the reducer only speak base64 text (or filenames).
                data = base64.b64encode(data).decode("utf-8")
            artifact = {
                "type": "image",
                "data": data,
                "filename": img.get("filename"),
                "subfolder": img.get("subfolder", ""),
                "image_type": img.get("type"),
            }
            if img.get("_base64_encoded") or img.get("data"):
                artifact["_base64_encoded"] = True
            artifacts.append(artifact)
        return {"event": "completed", "job_id": job_id, "outputs": artifacts}

    if status == "error":
        # Preserve the app's own retryable marker verbatim (may be None):
        # the reducer coerces a missing marker to non-retryable, which is
        # exactly what the container path produced. modal_app sets True on
        # stall/1006/timeout yields and False on websocket_error.
        return {
            "event": "failed",
            "job_id": job_id,
            "message": update.get("message") or "Image generation failed",
            "retryable": update.get("retryable"),
        }

    if status == "cancelled":
        return {"event": "cancelled", "job_id": job_id, "message": update.get("message")}

    if status == "executing":
        raw_node = update.get("node")
        return {
            "event": "node",
            "job_id": job_id,
            "node": None if raw_node is None else str(raw_node),
        }

    if status in _QUIET_LEGACY_STATUSES:
        return None

    if status == "execution_cached":
        raw_nodes = update.get("nodes") or data.get("nodes") or []
        return {
            "event": "cached_nodes",
            "job_id": job_id,
            "nodes": [str(n) for n in raw_nodes] if isinstance(raw_nodes, (list, tuple)) else None,
        }

    value = update.get("value")
    max_v = update.get("max") or 0
    if value is not None and max_v:
        # A (value, max) PAIR is a fraction by construction: dividing is the only
        # way to get a percentage out of it, so this branch is always right.
        value = round(value / max_v * 100)
    elif value is None:
        progress = update.get("progress")
        if isinstance(progress, dict):
            p_max = progress.get("max") or 0
            p_cur = progress.get("value") or 0
            value = round(p_cur / p_max * 100) if p_max else None

    # A bare `value` with no `max` is taken at face value as a percent.
    #
    # This used to be followed by `elif value is not None and value <= 1: value =
    # round(value * 100)`, "defensive: legacy workers may emit a 0..1 fraction".
    # That branch is why the declared unit below is a lie: it is a heuristic, and
    # for a canonical percent producer `value == 1` — one percent done — became
    # 100, in the same frame the reducer reads `value_unit == "percent"` and
    # takes at face value. The single most-watched number in the UI jumped to
    # full on the first render step.
    #
    # The branch was also unreachable in its own terms: the only way to reach it
    # was `value is not None and not max_v`, i.e. a frame with no `max` at all,
    # which is exactly the shape a percent producer sends and a fraction producer
    # cannot disambiguate. A real fraction is declared — `value_unit: "fraction"`
    # is the wire contract and the reducer honours it — not guessed at.
    return {"event": "progress", "job_id": job_id, "value": value, "value_unit": "percent"}


def normalize_validation_result(result: Any, directories: list[str] | None = None) -> dict[str, Any]:
    """Normalize an upstream validation answer to the totals contract.

    Reconciliation step 0 reads ``total_invalid``/``total_partial``; some
    upstreams answer per-directory file lists instead of totals. Fill both
    shapes so either dialect feeds the reconciler.
    """
    if not isinstance(result, dict):
        result = {"status": "ok", "result": result}
    normalized = dict(result)
    valid = normalized.get("valid")
    invalid = normalized.get("invalid")
    partial = normalized.get("partial")
    if not isinstance(valid, list):
        valid = []
        normalized["valid"] = valid
    if not isinstance(invalid, list):
        invalid = []
        normalized["invalid"] = invalid
    if not isinstance(partial, list):
        partial = []
        normalized["partial"] = partial
    if not isinstance(normalized.get("by_directory"), dict):
        normalized["by_directory"] = {}
    normalized.setdefault("status", "ok")
    for key, bucket in (
        ("total_valid", valid),
        ("total_invalid", invalid),
        ("total_partial", partial),
    ):
        try:
            total = int(normalized.get(key, len(bucket)) or 0)
        except (TypeError, ValueError):
            total = len(bucket)
        normalized[key] = total
    try:
        normalized["total_indeterminate"] = int(normalized.get("total_indeterminate", 0) or 0)
    except (TypeError, ValueError):
        normalized["total_indeterminate"] = 0
    if directories:
        normalized.setdefault("directories", list(directories))
    return normalized


#: job_id -> engine currently running it. Cancellation resolves through this
#: registry first so a cancel reaches the instance actually streaming the job
#: even after the factory cache rebuilt or evicted it (cache TTL < job TTL).
_ACTIVE_JOB_ENGINES: "dict[str, InProcessEngine]" = {}


def find_engine_for_job(job_id: str | None) -> "InProcessEngine | None":
    if not job_id:
        return None
    return _ACTIVE_JOB_ENGINES.get(job_id)


class InProcessEngine(ABC):
    """Abstract base class for all in-process execution engines."""

    #: True when the engine owns a model tree that participates in model
    #: reconciliation (Modal, Beam, Direct-with-agent). LLM and TTS engines
    #: leave this False — they have no model files to download or validate.
    manages_model_files: bool = False

    def __init__(self, provider_id: str):
        self.provider_id = provider_id
        self._active_jobs: set[str] = set()
        self._cancelled_jobs: set[str] = set()
        # Per-job upstream abort, registered by each engine's inference loop when
        # it opens its stream and dropped when the stream closes. See
        # `register_abort`. Cancel without this only sets the promise of a flag,
        # which a parked stream cannot observe — see `_on_cancel`.
        self._job_aborts: dict[str, Any] = {}

    def register_abort(self, job_id: str | None, abort: Any) -> None:
        """Publish the callable that stops THIS job's upstream work.

        Every engine's inference loop is a stream, and a user cancel has to
        interrupt the *read*, not wait for the next item to arrive. Without a
        registered abort a cancel only sets `_cancelled_jobs`, which the loop
        checks between items — so a provider that is quiet (a long denoise
        step, a model still loading, an LLM idle between tokens) keeps
        generating, and billing, until the next frame or the caller's timeout.
        Only one abort per job; registering again replaces the previous one.
        """
        if not job_id:
            return
        if abort is None:
            self._job_aborts.pop(job_id, None)
        else:
            self._job_aborts[job_id] = abort

    def register_stream_abort(self, job_id: str | None, response: Any) -> None:
        """Register a stream response's `aclose` as this job's upstream abort.

        Closing the response terminates the HTTP request itself, which is the only
        thing that actually stops an upstream generation — and what stops it being
        billed. The flag the inference loop checks is the *fallback* either side of
        this registration; an idle stream (a provider thinking before its first
        token) would otherwise sit there until the caller's timeout, which is the
        whole defect this closes.

        Registered defensively: `aclose` is read through `getattr` rather than
        resolved eagerly, because `register_abort(job_id, response.aclose)`
        evaluates the attribute at the call and would take the whole inference
        down if it is missing. `_abort_job` already swallows a failing abort, but
        not a failing attribute access while registering one.
        """
        aclose = getattr(response, "aclose", None)
        if aclose is None:
            return
        self.register_abort(job_id, aclose)

    def _abort_job(self, job_id: str | None) -> Any:
        """Invoke the registered abort, swallowing anything it raises.

        Returns whatever the abort returned so the caller can await it — the
        sync form (`task.cancel`) and the async form (`response.aclose`, for a
        stream that has to be torn down over the network) both live in this one
        registry. A failing abort is never allowed to fail the cancel call the
        user made: the flag still stops the loop, so this is an optimisation on
        top of a correct baseline.
        """
        if not job_id:
            return None
        abort = self._job_aborts.get(job_id)
        if abort is None:
            return None
        try:
            return abort()
        except Exception:
            return None

    async def run_inference(
        self,
        workflow: dict[str, Any],
        job_id: str | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        """Run ``inference`` with job tracking, mirroring provider_core's
        JobCancellationTracker (background.py start_job/end_job).

        A stale cancel flag from an aborted earlier attempt is cleared on
        entry, so a retry on the same engine is never born cancelled, and
        both the flag and the active marker are dropped on every exit path.
        The inner generator is always closed, so remote streams and
        ``asyncio.timeout`` scopes are torn down deterministically.
        """
        import contextlib

        if job_id:
            self._cancelled_jobs.discard(job_id)
            self._active_jobs.add(job_id)
            _ACTIVE_JOB_ENGINES[job_id] = self
        # Fast mode is per-job and never silently downgraded: an engine
        # without a fast tier (Direct, remote worker) must refuse the job
        # here rather than run it on whatever GPU it happens to have.
        _metadata = kwargs.get("metadata") if isinstance(kwargs.get("metadata"), dict) else {}
        if bool(kwargs.get("fast_mode", _metadata.get("fast_mode", False))) and not self.supports_fast_mode:
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"Fast mode was requested, but provider {self.provider_id!r} has no fast GPU tier. Turn Fast mode off, or use a Modal/Beam provider with Fast enabled.",
                "retryable": False,
            }
            return
        try:
            async with contextlib.aclosing(self.inference(workflow, job_id=job_id, **kwargs)) as stream:
                async for event in stream:
                    yield event
        finally:
            if job_id:
                self._active_jobs.discard(job_id)
                self._cancelled_jobs.discard(job_id)
                self.register_abort(job_id, None)
                if _ACTIVE_JOB_ENGINES.get(job_id) is self:
                    _ACTIVE_JOB_ENGINES.pop(job_id, None)
            # If this engine was invalidated mid-job (credentials rotated, provider
            # PATCHed), its close was deferred to here — closing it earlier would
            # have aborted the stream on a connection the provider had already been
            # paid for. Import is local: base must not import engine_factory, which
            # imports base.
            if not self._active_jobs:
                try:
                    from services.engines.engine_factory import drain_pending_engine_closes

                    drain_pending_engine_closes(self)
                except Exception as exc:
                    logger.debug(
                        "drain_pending_engine_closes_failed", extra={"provider_id": self.provider_id, "error": str(exc)}
                    )

    #: A rig the engine cannot write to (plain Direct ComfyUI) still gets a
    #: reconciliation pass: list what is loadable and mark those registry
    #: rows ready, without validation or downloads. Mirrors the legacy
    #: direct_url run_reconciliation register-discovered path.
    supports_discovery_reconcile: bool = False

    #: Whether this engine can honor a per-job ``fast_mode`` request (a
    #: faster GPU class/deployment behind the same provider). Engines that
    #: cannot must fail a fast-mode job honestly in ``run_inference``
    #: instead of silently running it on the standard GPU.
    supports_fast_mode: bool = False

    def is_job_active(self, job_id: str | None) -> bool:
        return bool(job_id) and job_id in self._active_jobs

    def is_cancelled(self, job_id: str | None) -> bool:
        return bool(job_id) and job_id in self._cancelled_jobs

    def take_cancel(self, job_id: str | None) -> bool:
        """Consume a pending user cancel for `job_id`, clearing the flag.

        Used by inference loops that check the flag *outside* their normal
        frame loop — notably a catch-all that sees the exception raised when a
        registered abort closes the HTTP response mid-read. That exception is
        the cancel arriving, not a provider failure, and reporting it as
        `failed` let `job_runner` see a retryable classification and move a
        user-cancelled job to RETRYING (a second paid dispatch).
        """
        if bool(job_id) and job_id in self._cancelled_jobs:
            self._cancelled_jobs.discard(job_id)
            return True
        return False

    async def _on_cancel(self, job_id: str) -> None:
        """Hook for engines that can interrupt the upstream (e.g. ComfyUI)."""
        return None

    @abstractmethod
    async def check_health(self) -> dict[str, Any]:
        """Check connection health and upstream availability."""
        raise NotImplementedError

    @abstractmethod
    async def inference(
        self,
        workflow: dict[str, Any],
        job_id: str | None = None,
        use_snapshot: bool = False,
        timeout: float = 3600.0,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        """
        Execute an inference workflow, yielding TaskEvent dictionaries:
        - {"event": "started", "job_id": ...}
        - {"event": "node", "node": ...}
        - {"event": "progress", "value": ..., "max": ...}
        - {"event": "completed", "outputs": [...]}
        - {"event": "failed", "message": ...}
        """
        raise NotImplementedError

    @abstractmethod
    async def list_models(self, directory: str) -> list[dict[str, Any]]:
        """List model files available in the specified directory on provider storage."""
        raise NotImplementedError

    @abstractmethod
    async def get_file_stream(self, path: str) -> AsyncIterator[bytes]:
        """Stream a file from provider storage (e.g. generated image or checkpoint)."""
        raise NotImplementedError

    @abstractmethod
    async def delete_file(self, path: str) -> bool:
        """Delete a file from provider storage."""
        raise NotImplementedError

    async def cancel_job(self, job_id: str) -> bool:
        """Best-effort cancellation of a running job.

        Only jobs currently streaming through ``run_inference`` are flagged,
        like the container's /cancel-job which answered ``not_found`` for an
        inactive job. Flagging an inactive id would poison the next attempt.

        The abort runs *before* `_on_cancel`, and is awaited: an LLM stream is
        stopped by closing its HTTP response, which is I/O and cannot be a
        fire-and-forget task. Engines that keep a fetcher task register
        `task.cancel` instead. Without either, a cancel only sets a flag the
        loop checks between items — so a provider that is quiet keeps
        generating, and billing, until the next frame or the caller's timeout.
        """
        if not self.is_job_active(job_id):
            return False
        self._cancelled_jobs.add(job_id)
        try:
            result = self._abort_job(job_id)
            if inspect.isawaitable(result):
                await result
        except Exception:
            # Never let the abort path fail the cancel the user asked for.
            pass
        await self._on_cancel(job_id)
        return True

    async def validate_models(self, directories: list[str], delete_invalid: bool = False) -> dict[str, Any]:
        """Validate integrity of models in specified directories."""
        return {"status": "ok", "valid": True}

    async def setup_models(self) -> bool:
        """Initialise provider storage directories. False when unsupported."""
        return False

    async def upload_file(self, filename: str, content_base64: str, directory: str = "") -> bool:
        """Upload a small file to provider storage. False when unsupported."""
        return False

    async def deploy(self) -> dict[str, Any]:
        """No-op deploy: in-process engines need no container deploy.

        Present for parity with legacy container clients (`modal deploy` /
        `beam deploy` of the worker app) so callers probing the method get
        the `not_applicable` vocabulary the lifecycle route serves.
        """
        return {"status": "not_applicable", "mode": "in_process", "provider_id": self.provider_id}

    async def get_object_info(self) -> dict[str, Any]:
        """Extract ComfyUI node definitions. Raises when unsupported."""
        raise NotImplementedError

    async def get_info(self) -> dict[str, Any]:
        """Return provider info (engine type, provider_id). Override for richer shapes."""
        return {"provider_id": self.provider_id, "engine": type(self).__name__}

    async def get_storage_stats(self) -> dict[str, Any]:
        """Return model counts by directory by listing all MODEL_DIRECTORIES.

        Mirrors the container's `/provider-stats` shape. Engines that do not
        manage model files (LLM, TTS) override to return an empty payload.
        """
        if not getattr(self, "manages_model_files", False):
            return {"provider_id": self.provider_id, "total": 0, "by_directory": {}}
        by_directory: dict[str, int] = {}
        total = 0
        for directory in MODEL_DIRECTORIES:
            try:
                entries = await self.list_models(directory)
            except Exception as exc:
                logger.warning(
                    "engine_list_models_failed", provider_id=self.provider_id, directory=directory, error=str(exc)
                )
                entries = []
            count = len([e for e in entries if isinstance(e, dict) and e.get("name")])
            by_directory[directory] = count
            total += count
        return {"provider_id": self.provider_id, "total": total, "by_directory": by_directory}

    async def download_file(
        self,
        download_url: str,
        storage_path: str,
        token: str | None = None,
        timeout: float = 3600.0,
    ) -> dict[str, Any]:
        """Download one model into provider storage, awaiting completion."""
        raise NotImplementedError
