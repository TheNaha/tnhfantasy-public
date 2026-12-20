"""
In-Process LLM Compute Engines.

Provides direct compute execution for LLM generation:
- OpenAICompatLLMEngine: Direct streaming client for OpenAI-compatible APIs (Ollama, OpenRouter, vLLM, LM Studio)
- AnthropicLLMEngine: Direct streaming client for Anthropic Messages API (Claude)
- GoogleLLMEngine: Direct streaming client for Google Gemini API
- ModalLlamaCPPEngine: Serverless llama.cpp execution directly on Modal cloud
"""

import asyncio
import base64
import ipaddress
import json
import os
import time
from typing import Any, AsyncIterator, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from config import env_positive_float
from infrastructure.logging import get_logger
from services.engines.base import (
    EngineAuthError,
    FileTooLargeError,
    InProcessEngine,
    LLMResult,
    clamp_timeout,
    get_file_size_cap,
    get_upload_size_cap,
    is_auth_error,
    is_context_length_error,
    iter_sse_data,
    normalize_validation_result,
    merge_usage,
    parse_sse_json,
    retryable_for_exception,
    retryable_for_status,
    usage_from_anthropic,
    usage_from_google,
    usage_from_openai,
)

logger = get_logger("llm_engine")


def _cancelled_event(job_id: Optional[str], partial_text: str) -> Dict[str, Any]:
    """The canonical `cancelled` TaskEvent, carrying what was streamed so far.

    Shared by the three streaming engines' catch-all handlers, which see the
    exception raised when the registered abort closes the response mid-read.
    """
    return {
        "event": "cancelled",
        "job_id": job_id,
        "message": "Job cancelled by user",
        "outputs": [
            {
                "role": "assistant",
                "content": partial_text,
                "cancelled": True,
            }
        ],
    }


try:
    import modal

    HAS_MODAL = True
except ImportError:
    modal = None  # type: ignore
    HAS_MODAL = False


def _health_probe_timeout(env_name: str, default: float = 1.5) -> float:
    """Read a per-engine health-probe timeout env var with a default.

    Mirrors the old container clients (each read its own
    ``*_HEALTH_PROBE_TIMEOUT`` env var, default 1.5s). Read at call time so
    tests can monkeypatch the environment. A bad value falls back to the
    default through the shared reader rather than raising here — the
    `float(os.getenv(...))` form crashes the process at import.
    """
    raw = os.getenv(env_name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _is_local_endpoint(url: str) -> bool:
    """Whether an LLM base URL is a local/private endpoint.

    A missing API key is normal for Ollama and LM Studio on loopback or a
    private LAN address. For a public hosted endpoint it means the provider is
    not configured, and probing it would only turn a clear config error into
    a 401.
    """
    try:
        host = (urlparse(url).hostname or "").strip().lower()
    except Exception:
        return False
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return host.endswith(".local")


def _is_modal_connection_error(exc: BaseException) -> bool:
    """True when ``exc`` is a Modal client connection error."""
    if HAS_MODAL and modal is not None:
        conn_err = getattr(getattr(modal, "exception", None), "ConnectionError", None)
        if isinstance(conn_err, type) and isinstance(exc, conn_err):
            return True
    return type(exc).__name__ == "ConnectionError" and "modal" in (type(exc).__module__ or "").lower()


def _parse_json_loose(value: Any) -> Any:
    """Best-effort parse of a JSON string; returns raw value on failure."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return value
    return value


def translate_tools_anthropic(tools: Any) -> List[Dict[str, Any]]:
    """Translate OpenAI-style tool definitions into Anthropic tool format."""
    if not tools:
        return []
    result = []
    for tool in tools:
        fn = tool.get("function", {}) if isinstance(tool, dict) else {}
        result.append(
            {
                "name": fn.get("name", ""),
                "description": fn.get("description", "") or "",
                "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
            }
        )
    return result


def translate_messages_anthropic(raw_messages: Any) -> tuple[List[Dict[str, Any]], str]:
    """Translate OpenAI-style messages into Anthropic message format.

    Assistant ``tool_calls`` become ``tool_use`` blocks; ``role == "tool"``
    results become ``tool_result`` blocks on a user turn. System turns are
    folded into a separate system prompt string.

    The result is normalised to Anthropic's alternating-role requirement *here*,
    not at the call site. OpenAI history permits consecutive same-role turns and
    SillyTavern produces them freely, but Anthropic rejects the first such pair
    with HTTP 400 — which `retryable_for_status(400)` does not mark retryable,
    so the job failed permanently on any history with two parallel tool results
    (two consecutive `tool` rows) or two adjacent user turns. All the
    `tool_result` blocks of one assistant `tool_use` turn also have to travel in
    a *single* user message, or the same 400 comes back.
    """
    system_prompt = ""
    messages: List[Dict[str, Any]] = []
    for m in raw_messages or []:
        if not isinstance(m, dict):
            continue
        if m.get("role") == "system":
            content = m.get("content", "")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        system_prompt += block.get("text", "") + "\n"
            elif isinstance(content, str):
                system_prompt += content + "\n"
            continue
        if m.get("role") == "assistant":
            content = m.get("content", "")
            tool_calls = m.get("tool_calls")
            if tool_calls:
                blocks = []
                if content:
                    blocks.append({"type": "text", "text": content})
                for tc in tool_calls:
                    fn = tc.get("function", {}) if isinstance(tc, dict) else {}
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc.get("id", "") if isinstance(tc, dict) else "",
                            "name": fn.get("name", ""),
                            "input": _parse_json_loose(fn.get("arguments")),
                        }
                    )
                messages.append({"role": "assistant", "content": blocks})
            else:
                messages.append({"role": "assistant", "content": content})
            continue
        if m.get("role") == "tool":
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": m.get("tool_call_id", ""),
                            "content": m.get("content", ""),
                        }
                    ],
                }
            )
            continue
        messages.append(_translate_user_content_anthropic(m))
    return _normalize_anthropic_messages(messages), system_prompt


def _translate_user_content_anthropic(message: Dict[str, Any]) -> Dict[str, Any]:
    """Rewrite an OpenAI multimodal user turn into Anthropic's image block.

    OpenAI sends ``{"type": "image_url", "image_url": {"url": "data:image/png;base64,…"}}``;
    Anthropic sends ``{"type": "image", "source": {"type": "base64", "media_type":
    "image/png", "data": "…"}}``. Passing the OpenAI shape through (which is what
    this translator did for every non-assistant, non-tool turn) is a 400 from
    Anthropic — the same class of failure the alternating-role normalisation
    above exists to prevent.

    A remote ``http(s)`` URL becomes Anthropic's ``{"type": "url"}`` form rather
    than being dropped: it is a reference the API can fetch itself.
    """
    content = message.get("content")
    if not isinstance(content, list):
        return message

    blocks: List[Dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") != "image_url":
            blocks.append(block)
            continue
        image = block.get("image_url")
        url = image.get("url") if isinstance(image, dict) else image
        if not isinstance(url, str) or not url:
            continue
        if url.startswith("data:"):
            # data:[<mediatype>][;base64],<data>
            header, _, data = url.partition(",")
            meta = header[5:]
            is_b64 = meta.endswith(";base64")
            media_type = meta[:-7] if is_b64 else meta
            if not is_b64 or not media_type or not data:
                # Anthropic only accepts base64 or a URL. An unparseable data
                # URI is dropped rather than sent as a broken block.
                continue
            blocks.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": media_type,
                        "data": data,
                    },
                }
            )
        elif url.startswith(("http://", "https://")):
            blocks.append({"type": "image", "source": {"type": "url", "url": url}})
    return {**message, "content": blocks}


def _normalize_anthropic_messages(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Coerce a translated message list to Anthropic's alternating-role contract.

    Three rules, all enforced by the API's 400 rather than by the transport:

    1. Consecutive same-role turns are merged. User turns concatenate their
       content blocks — which is how the `tool_result` blocks of one assistant
       `tool_use` turn end up in a single message — and assistant turns
       concatenate their text.
    2. The first message must be a user turn. A history that opens with
       `tool`/`assistant` (a resumed conversation, a tool result for a call from
       before the window) gets a placeholder user turn in front of it rather than
       being reordered: reordering tool results away from their assistant turn
       would fail the pairing instead.
    3. Empty turns are dropped, which Anthropic also rejects.

    Called from `translate_messages_anthropic` so every caller of the translator
    gets it; keeping it out of the per-engine loops is what stops the next engine
    copy from re-introducing the bug.
    """
    if not messages:
        return messages

    merged: List[Dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue
        content = msg.get("content")
        if content in (None, "", []):
            continue
        if merged and merged[-1]["role"] == role:
            previous = merged[-1]
            previous_content = previous.get("content")
            incoming = content if isinstance(content, list) else [{"type": "text", "text": content}]
            if isinstance(previous_content, list):
                previous_content.extend(incoming)
            elif previous_content is None:
                previous["content"] = incoming
            else:
                previous["content"] = [{"type": "text", "text": previous_content}] + incoming
            continue
        merged.append({"role": role, "content": content})

    if merged and merged[0]["role"] != "user":
        merged.insert(0, {"role": "user", "content": [{"type": "text", "text": "."}]})
    return merged


def translate_tools_google(tools: Any) -> List[Dict[str, Any]]:
    """Translate OpenAI-style tool definitions into Gemini tools format."""
    if not tools:
        return []
    declarations = []
    for tool in tools:
        fn = tool.get("function", {}) if isinstance(tool, dict) else {}
        declarations.append(
            {
                "name": fn.get("name", ""),
                "description": fn.get("description", "") or "",
                "parameters": fn.get("parameters") or {"type": "object", "properties": {}},
            }
        )
    return [{"functionDeclarations": declarations}]


def translate_messages_google(raw_messages: Any) -> tuple[List[Dict[str, Any]], str]:
    """Translate OpenAI-style messages into Gemini ``contents``.

    Assistant ``tool_calls`` become ``functionCall`` parts; ``role == "tool"``
    results become ``functionResponse`` parts. Returns ``(contents, system_prompt)``.
    """
    system_prompt = ""
    contents: List[Dict[str, Any]] = []
    for m in raw_messages or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role == "system":
            content = m.get("content", "")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        system_prompt += block.get("text", "") + "\n"
            elif isinstance(content, str):
                system_prompt += content + "\n"
            continue
        if role == "assistant":
            content = m.get("content", "")
            parts: List[Dict[str, Any]] = []
            if isinstance(content, str) and content:
                parts.append({"text": content})
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                        parts.append({"text": block["text"]})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {}) if isinstance(tc, dict) else {}
                args = _parse_json_loose(fn.get("arguments"))
                if not isinstance(args, dict):
                    args = {"value": args}
                parts.append(
                    {
                        "functionCall": {"name": fn.get("name", ""), "args": args},
                    }
                )
            contents.append({"role": "model", "parts": parts})
            continue
        if role == "tool":
            parsed = _parse_json_loose(m.get("content", ""))
            response = parsed if isinstance(parsed, dict) else {"result": str(parsed)}
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {"name": m.get("name", ""), "response": response},
                        }
                    ],
                }
            )
            continue
        content = m.get("content", "")
        parts: List[Dict[str, Any]] = []
        if isinstance(content, list):
            # A multimodal user turn is a list of blocks. Text blocks are
            # joined the way they always were; an image block becomes an
            # `inline_data` part. Dropping the image (which is what "keep only
            # text blocks" did) silently answered "write a story from this
            # picture" with no picture attached.
            texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
            if texts:
                parts.append({"text": " ".join(texts)})
            for b in content:
                if not isinstance(b, dict) or b.get("type") != "image_url":
                    continue
                image = b.get("image_url")
                url = image.get("url") if isinstance(image, dict) else image
                if not isinstance(url, str) or not url.startswith("data:"):
                    continue
                header, _, data = url.partition(",")
                meta = header[5:]
                if not meta.endswith(";base64") or not data:
                    continue
                parts.append(
                    {
                        "inline_data": {
                            "mime_type": meta[:-7],
                            "data": data,
                        }
                    }
                )
        else:
            parts.append({"text": content})
        g_role = "model" if role == "assistant" else "user"
        contents.append({"role": g_role, "parts": parts})
    return contents, system_prompt


def redact_api_key(text: str, secret: str) -> str:
    """Replace the key with a marker anywhere it appears in ``text``.

    Gemini error paths put ``str(e)`` into TaskEvents persisted on the job;
    httpx embeds the URL in exception text, so a key that ever reached a URL
    would land in the database. Defence in depth alongside the header form.
    """
    if not secret:
        return text
    return text.replace(secret, "***REDACTED***")


_KNOWN_INTERNAL_GGUF_MODELS = frozenset(
    {
        "artemis_31b_q4",
        "artemis_31b",
        "writers_31b_v2",
        "gemma4_31b_heretic",
        "sompoa_26b_a4b",
        "weirdcompound_24b",
        "magnum_diamond_24b",
        "dark_thoughts_v2_31b",
        "split_untied_31b",
        "goetia_26b_a4b",
        "styletune_v2_26b_a4b",
        "gemma4_31b_heretic_util",
        "gemma4_26b_a4b_heretic_util",
        "mistral_small_32_it",
        "gemma3_12b_heretic_util",
        "qwen2.5_14b",
        "gemma3_12b_heretic",
        "laya_multilingual",
        "laya_typed_decisions",
        "laya_english",
    }
)


def resolve_direct_llm_target_model(
    raw_model: Optional[str],
    default_model: str,
    default_rp_model: Optional[str] = None,
    default_util_model: Optional[str] = None,
    role: Optional[str] = None,
) -> str:
    """Last-resort remap of model placeholders for direct LLM providers.

    This is NOT a resolution step: the authoritative model decision is made
    once at submission (`llm_config.resolve_llm_target`, stamped into
    the workflow by `llm_workflow`). Concrete ids pass through verbatim.
    Only placeholder values (`'default'`, `'rp'`, `'util'`, `'decisions'`) and
    internal GGUF ids / `.gguf` filenames — which reach here only from
    legacy or session-less jobs that never got a stamped model — are remapped
    to this provider's configured API model for the relevant role (RP vs
    Utility). If you are adding a new resolution rule, it belongs in
    `llm_config`, not here.
    """
    model_str = (raw_model or "").strip()
    is_placeholder = not model_str or model_str in ("default", "rp", "util", "decisions")
    is_gguf = model_str.lower().endswith(".gguf") or model_str in _KNOWN_INTERNAL_GGUF_MODELS

    if not is_placeholder and not is_gguf:
        return model_str

    is_util = (role in ("util", "decisions")) or ("util" in model_str.lower())
    if is_util and default_util_model and default_util_model not in ("util", "default"):
        return default_util_model
    if default_rp_model and default_rp_model not in ("rp", "default"):
        return default_rp_model
    return default_model


class OpenAICompatLLMEngine(InProcessEngine):
    """In-process execution engine for OpenAI-compatible endpoints."""

    def __init__(
        self,
        provider_id: str,
        api_base: Optional[str] = None,
        api_key: Optional[str] = None,
        default_model: str = "default-model",
        base_url: Optional[str] = None,
        default_rp_model: Optional[str] = None,
        default_util_model: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        **kwargs: Any,
    ):
        super().__init__(provider_id)
        endpoint = base_url or api_base or "http://localhost:11434/v1"
        self.api_base = endpoint.rstrip("/")
        self.base_url = self.api_base
        self.api_key = (api_key or "").strip()
        self.default_model = default_model
        self.default_rp_model = default_rp_model
        self.default_util_model = default_util_model
        raw_effort = str(reasoning_effort or "").strip().lower()
        self.reasoning_effort = raw_effort if raw_effort in ("none", "low", "medium", "high") else None
        self._http: Optional[httpx.AsyncClient] = None

    def get_http_client(self) -> httpx.AsyncClient:
        """Lazily initialize or retrieve the shared httpx.AsyncClient."""
        if self._http is None or self._http.is_closed:
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            self._http = httpx.AsyncClient(
                base_url=self.api_base,
                timeout=120.0,
                headers=headers,
            )
        return self._http

    async def close(self) -> None:
        """Close HTTP connections."""
        if self._http and not self._http.is_closed:
            await self._http.aclose()

    async def get_info(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "type": "openai_compat",
            "engine": "openai_compat",
            "api_base": self.api_base,
            "default_model": self.default_model,
        }

    async def check_health(self) -> Dict[str, Any]:
        """Probe GET /models on the OpenAI-compatible endpoint."""
        t0 = time.monotonic()
        if not self.api_key and not _is_local_endpoint(self.api_base):
            return {
                "status": "unhealthy",
                "provider_id": self.provider_id,
                "ready": False,
                "latency_ms": round((time.monotonic() - t0) * 1000, 2),
                "engine": "openai_compat",
                "api_base": self.api_base,
                "error": "no API key configured (OPENAI_API_KEY)",
            }
        client = self.get_http_client()
        try:
            resp = await client.get(
                "/models",
                timeout=_health_probe_timeout("OPENAI_COMPAT_HEALTH_PROBE_TIMEOUT", _LLM_HEALTH_PROBE_TIMEOUT),
            )
            latency_ms = round((time.monotonic() - t0) * 1000, 2)
            if resp.status_code == 200:
                return {
                    "status": "healthy",
                    "provider_id": self.provider_id,
                    "ready": True,
                    "latency_ms": latency_ms,
                    "engine": "openai_compat",
                    "api_base": self.api_base,
                }
            return {
                "status": "unhealthy",
                "provider_id": self.provider_id,
                "ready": False,
                "latency_ms": latency_ms,
                "engine": "openai_compat",
                "error": f"HTTP {resp.status_code}",
                "retryable": resp.status_code in (408, 429) or resp.status_code >= 500,
            }
        except Exception as exc:
            latency_ms = round((time.monotonic() - t0) * 1000, 2)
            logger.warning("llm_health_probe_failed", provider_id=self.provider_id, error=str(exc))
            return {
                "status": "unhealthy",
                "provider_id": self.provider_id,
                "ready": False,
                "latency_ms": latency_ms,
                "engine": "openai_compat",
                "error": str(exc),
                "retryable": True,
            }

    async def list_models(self, directory: str = "") -> List[Dict[str, Any]]:
        """List models available on the upstream endpoint.

        A 401/403 raises EngineAuthError (like ModalLlamaCPPEngine) so a revoked
        key reads as unhealthy instead of an empty catalogue; any other
        failure still answers [] — an LLM endpoint with no /models route is
        common (e.g. bare Ollama) and must not fail discovery.
        """
        client = self.get_http_client()
        try:
            resp = await client.get("/models", timeout=10.0)
            if resp.status_code in (401, 403):
                raise EngineAuthError(
                    f"LLM endpoint rejected credentials for /models: HTTP {resp.status_code}",
                    status_code=resp.status_code,
                )
            if resp.status_code == 200:
                data = resp.json().get("data", [])
                return [
                    {**m, "name": m.get("name") or m.get("id"), "id": m.get("id"), "type": "llm"}
                    for m in data
                    if isinstance(m, dict) and m.get("id")
                ]
            return []
        except EngineAuthError:
            raise
        except Exception as exc:
            logger.warning("llm_list_models_failed", provider_id=self.provider_id, error=str(exc))
            if is_auth_error(exc):
                raise EngineAuthError(
                    f"LLM endpoint rejected credentials for /models: {exc}",
                ) from exc
            return []

    async def get_file_stream(self, path: str) -> AsyncIterator[bytes]:
        raise NotImplementedError("File streaming is not applicable for API-based LLM endpoints")

    async def delete_file(self, path: str) -> bool:
        return False

    async def inference(
        self,
        workflow: Dict[str, Any],
        job_id: Optional[str] = None,
        use_snapshot: bool = True,
        timeout: float = 120.0,
        **kwargs: Any,
    ) -> AsyncIterator[Dict[str, Any]]:
        """
        Stream chat completions SSE from OpenAI-compatible endpoint, yielding canonical TaskEvents.
        """
        messages = workflow.get("messages") or []
        tools = workflow.get("tools")
        model = resolve_direct_llm_target_model(
            workflow.get("model"),
            default_model=self.default_model,
            default_rp_model=self.default_rp_model,
            default_util_model=self.default_util_model,
            role=workflow.get("role"),
        )
        payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
        }
        if tools:
            payload["tools"] = tools
        for param in ("temperature", "top_p", "frequency_penalty", "presence_penalty"):
            if workflow.get(param) is not None:
                payload[param] = workflow[param]
        if workflow.get("max_output_tokens") is not None:
            payload["max_tokens"] = workflow["max_output_tokens"]
        effort = str(workflow.get("reasoning_effort") or self.reasoning_effort or "").strip().lower()
        if effort in ("none", "low", "medium", "high"):
            payload["reasoning_effort"] = effort

        # `stream_options` lets OpenAI-compatible endpoints that support
        # `include_usage` report usage; endpoints that ignore unknown keys keep
        # working. `response_format`/`tool_choice` are sent only when the
        # caller requested structured output, so a bare Ollama/LM Studio
        # endpoint still gets a plain stream and does not 400.
        payload["stream_options"] = {"include_usage": True}
        if workflow.get("response_format") is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "structured_result",
                    "schema": workflow["response_format"],
                    "strict": False,
                },
            }
            payload["tool_choice"] = "none"

        timeout = clamp_timeout(timeout, default=120.0)
        client = self.get_http_client()
        logger.info("llm_inference_start", provider_id=self.provider_id, job_id=job_id, model=model)

        yield {"event": "started", "job_id": job_id, "provider_id": self.provider_id}

        full_content = ""
        tool_calls: List[Dict[str, Any]] = []
        finish_reason: Optional[str] = None
        reasoning_chars = 0
        usage = None

        try:
            async with client.stream(
                "POST",
                "/chat/completions",
                json=payload,
                timeout=timeout,
            ) as response:
                # Closing the response terminates the HTTP request itself, which
                # is the only thing that actually stops the upstream generation —
                # and what stops it being billed. The flag the loop checks is a
                # *fallback* for the window before this registration and after the
                # stream closes; an idle stream (a provider thinking before its
                # first token) would otherwise sit there until the caller's
                # timeout. `aclose` is awaited by the base, not fired as a task.
                self.register_stream_abort(job_id, response)
                if response.status_code != 200:
                    err_text = await response.aread()
                    err_msg = f"LLM upstream returned {response.status_code}: {err_text.decode('utf-8', 'ignore')}"
                    logger.error("llm_inference_rejected", provider_id=self.provider_id, error=err_msg)
                    yield {
                        "event": "failed",
                        "job_id": job_id,
                        "message": err_msg,
                        "retryable": retryable_for_status(response.status_code),
                        **({"error_code": "context_length"} if is_context_length_error(err_text) else {}),
                    }
                    return

                async for data_str in iter_sse_data(response.aiter_lines()):
                    if job_id and job_id in self._cancelled_jobs:
                        self._cancelled_jobs.discard(job_id)
                        yield LLMResult(
                            job_id=job_id,
                            content=full_content,
                            tool_calls=tool_calls,
                            model=model,
                            provider_id=self.provider_id,
                            finish_reason=finish_reason,
                            usage=usage,
                            cancelled=True,
                        ).cancelled_event()
                        return
                    data = parse_sse_json(data_str)
                    if data is None:
                        continue

                    if data.get("usage"):
                        usage = usage_from_openai(data.get("usage"))

                    choices = data.get("choices", [])
                    if not choices:
                        continue

                    # `choices[0]` is not guaranteed to be a mapping: a proxy in
                    # front of the upstream API can emit `{"choices":[null]}`, and
                    # `.get` on that raised AttributeError, which the outer
                    # handler turned into a `failed` event — aborting a reply that
                    # had already streamed content instead of skipping the frame.
                    first_choice = choices[0]
                    if not isinstance(first_choice, dict):
                        continue
                    delta = first_choice.get("delta", {})
                    if not isinstance(delta, dict):
                        continue
                    content = delta.get("content")
                    reasoning_chunk = delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(reasoning_chunk, str) and reasoning_chunk:
                        reasoning_chars += len(reasoning_chunk)
                    delta_tool_calls = delta.get("tool_calls")
                    if first_choice.get("finish_reason"):
                        finish_reason = first_choice["finish_reason"]

                    if content:
                        full_content += content
                        yield {"event": "delta", "job_id": job_id, "text": content}

                    if delta_tool_calls:
                        for tc in delta_tool_calls:
                            # Same rule as the frame guard above: a malformed
                            # element is skipped, not fatal to a streaming reply.
                            if not isinstance(tc, dict):
                                continue
                            index = tc.get("index", 0)
                            while len(tool_calls) <= index:
                                tool_calls.append(
                                    {
                                        "id": "",
                                        "type": "function",
                                        "function": {"name": "", "arguments": ""},
                                    }
                                )
                            if tc.get("id"):
                                tool_calls[index]["id"] = tc["id"]
                            if tc.get("type"):
                                tool_calls[index]["type"] = tc["type"]
                            if isinstance(tc.get("function"), dict):
                                if tc["function"].get("name"):
                                    tool_calls[index]["function"]["name"] = tc["function"]["name"]
                                if tc["function"].get("arguments"):
                                    tool_calls[index]["function"]["arguments"] += tc["function"]["arguments"]

            if not (full_content or "").strip() and not tool_calls:
                logger.warning(
                    "llm_empty_stream_diagnostics",
                    provider_id=self.provider_id,
                    job_id=job_id,
                    model=model,
                    finish_reason=finish_reason,
                    reasoning_chars=reasoning_chars,
                    usage=usage,
                )

            yield LLMResult(
                job_id=job_id,
                content=full_content,
                tool_calls=tool_calls,
                model=model,
                provider_id=self.provider_id,
                finish_reason=finish_reason,
                usage=usage,
            ).completed_event()

        except TimeoutError:
            logger.warning("llm_inference_timeout", provider_id=self.provider_id, job_id=job_id)
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"LLM generation timed out after {int(timeout)}s",
                "retryable": True,
            }
        except httpx.TimeoutException:
            logger.warning("llm_inference_timeout", provider_id=self.provider_id, job_id=job_id)
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"LLM generation timed out after {int(timeout)}s",
                "retryable": True,
            }
        except httpx.HTTPStatusError as exc:
            logger.exception("llm_inference_error", provider_id=self.provider_id, job_id=job_id, error=str(exc))
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"LLM generation error: {exc}",
                "retryable": retryable_for_exception(exc),
            }
        except Exception as exc:
            # The abort that stops an upstream generation closes the response,
            # and the in-flight read then raises. That is the user's cancel
            # arriving, not a provider failure: yielding `failed` here let a
            # retryable classification move a cancelled job to RETRYING and
            # dispatch it again.
            if self.take_cancel(job_id):
                yield _cancelled_event(job_id, full_content)
                return
            logger.exception("llm_inference_error", provider_id=self.provider_id, job_id=job_id, error=str(exc))
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"LLM generation error: {exc}",
                "retryable": retryable_for_exception(exc),
            }


class ModalLlamaCPPEngine(InProcessEngine):
    """In-process execution engine for the llama.cpp app on Modal cloud.

    Named for what it actually runs. The engine was called `ModalLlamaCPPEngine`
    from the vLLM era and kept the name after the app moved to llama.cpp, so
    the class, the `modal_llm` provider type and the `VLLMEngine` remote class
    all described a runtime this project no longer serves.
    """

    #: Owns the ``models/`` tree on the Modal volume, so the in-process
    #: reconciliation runner drives downloads/validation through it — same
    #: role as the legacy llm_worker modal client (download_model,
    #: validate_models, setup_models, run_reconciliation).
    manages_model_files = True

    #: The vLLM Modal app only stores one tree; the generic reconciler fans
    #: out over MODEL_DIRECTORIES, so non-models dirs answer [] below.
    _MODEL_DIRS = ("models",)

    _GET_FILE_TIMEOUT_SECONDS = env_positive_float(os.getenv("MODAL_GET_FILE_TIMEOUT_SECONDS"), 3600.0)
    _RANGE_CHUNK_BYTES = 4 * 1024 * 1024

    def __init__(
        self,
        provider_id: str,
        token_id: str,
        token_secret: str,
        app_name: str = "tnh-llm",
        cls_name: str = "ChatLLM",
        default_model: str = "default-model",
        default_rp_model: str = "rp",
        default_util_model: str = "util",
        hf_token: Optional[str] = None,
        civitai_token: Optional[str] = None,
        **kwargs: Any,
    ):
        super().__init__(provider_id)
        self.token_id = token_id.strip()
        self.token_secret = token_secret.strip()
        # Download credentials for gated weights, mirroring ModalEngine:
        # without these, determine_download_token(url) had nothing to pick
        # from and gated HF/Civitai downloads failed auth on this transport
        # while the same URL worked via the image engine.
        self.hf_token = hf_token or os.getenv("HF_TOKEN", "")
        self.civitai_token = civitai_token or os.getenv("CIVITAI_TOKEN", "")
        self.default_model = default_model
        self.default_rp_model = default_rp_model
        self.default_util_model = default_util_model
        # The defaults are the names `deployables/modal/llm/app.py` declares
        # (`APP_NAME = "tnh-llm"`, class `ChatLLM`). They used to be
        # `vllm-modal-stack` / `VLLMEngine`, which is what the deleted
        # vLLM-era worker app published — so every default resolved an app and
        # a class that do not exist, and the failure surfaced only at first
        # dispatch, as a Modal lookup error naming a stranger's class.
        self.app_name = app_name or os.getenv("MODAL_LLM_APP_NAME") or "tnh-llm"
        self.cls_name = cls_name or os.getenv("MODAL_LLM_CLASS", "ChatLLM")
        self._client: Optional[Any] = None
        self._lock = asyncio.Lock()

    async def get_client_async(self) -> Any:
        if not HAS_MODAL or modal is None:
            raise RuntimeError("modal package is required for ModalLlamaCPPEngine")
        if self._client is None:
            async with self._lock:
                if self._client is None:
                    if hasattr(modal.Client.from_credentials, "aio"):
                        self._client = await modal.Client.from_credentials.aio(
                            token_id=self.token_id,
                            token_secret=self.token_secret,
                        )
                    else:
                        self._client = modal.Client.from_credentials(
                            token_id=self.token_id,
                            token_secret=self.token_secret,
                        )
        return self._client

    async def close(self) -> None:
        """Release the cached Modal client."""
        self._client = None

    async def check_health(self) -> Dict[str, Any]:
        # Config-only parity with container llm modal/client.py:86-124 — a
        # probe bills GPU time (VISION #4), so health only verifies config.
        # Missing app/token reads unhealthy non-retryable (config fault).
        t0 = time.monotonic()
        missing: list[str] = []
        if not self.app_name:
            missing.append("MODAL_LLM_APP_NAME")
        if not (self.token_id and self.token_secret):
            missing.append("MODAL_TOKEN_ID/SECRET")
        latency_ms = round((time.monotonic() - t0) * 1000, 2)
        if missing:
            return {
                "status": "unhealthy",
                "provider_id": self.provider_id,
                "ready": False,
                "latency_ms": latency_ms,
                "engine": "modal_llm",
                "error": f"provider is not configured (missing: {', '.join(missing)})",
                "retryable": False,
            }
        # Container state (Tier 1, control-plane, no spin-up, no bill).
        cstate = None
        try:
            from services.provider_probe import get_cached_container_state

            cstate = get_cached_container_state(self.provider_id)
        except Exception:
            cstate = None
        runners = (cstate or {}).get("runners")
        status = "cold" if runners == 0 else "healthy"
        return {
            "status": status,
            "provider_id": self.provider_id,
            "ready": True,
            "latency_ms": latency_ms,
            "engine": "modal_llm",
            "app_name": self.app_name,
            "cls_name": self.cls_name,
            "probed": False,
            "check": "config_only",
            "runners": runners,
            "container_state": cstate,
        }

    async def get_info(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "type": "modal_llm",
            "engine": "modal_llm",
            "app_name": self.app_name,
            "cls_name": self.cls_name,
        }

    async def list_models(self, directory: str = "") -> List[Dict[str, Any]]:
        """List models in a directory directly from the Modal volume.

        Raises on failure instead of returning []: reconciliation and the
        maintenance scan both catch per directory, and an empty success is
        exactly the clean-sweep misread the container probes fixed by
        raising on non-200. Directories outside the vLLM ``models/`` tree
        legitimately answer [] (the generic reconciler fans out over the
        image MODEL_DIRECTORIES).
        """
        if directory and directory not in self._MODEL_DIRS and not directory.startswith("models/"):
            return []
        if not HAS_MODAL or modal is None:
            raise RuntimeError("modal package is required for ModalLlamaCPPEngine")
        try:
            client = await self.get_client_async()
            func = modal.Function.from_name(self.app_name, "list_models_with_metadata", client=client)
            res = await asyncio.wait_for(func.remote.aio(directory), timeout=3600.0)
            return res if isinstance(res, list) else []
        except EngineAuthError:
            raise
        except Exception as exc:
            logger.error(
                "modal_llm_list_models_failed",
                provider_id=self.provider_id,
                error=str(exc),
            )
            if is_auth_error(exc):
                raise EngineAuthError(
                    f"Modal llama.cpp rejected credentials for /list-models ({directory!r}): {exc}",
                ) from exc
            raise RuntimeError(f"Modal llama.cpp list-models failed for {directory!r}: {exc}") from exc

    async def get_file_stream(self, path: str) -> AsyncIterator[bytes]:
        """Stream a volume file in ranged slices via FileStorage.

        Mirrors the legacy llm modal client's ranged get_file and the image
        ModalEngine: existence is probed before streaming (missing raises
        FileNotFoundError), over-cap fails fast, whole stream deadline-bound.
        """
        if not HAS_MODAL or modal is None:
            raise RuntimeError("modal package is required for ModalLlamaCPPEngine")
        client = await self.get_client_async()
        FileStorage = modal.Cls.from_name(self.app_name, "FileStorage", client=client)
        storage = FileStorage()
        total_size = await asyncio.wait_for(
            storage.file_size.remote.aio(path),
            timeout=self._GET_FILE_TIMEOUT_SECONDS,
        )
        if total_size is None or total_size < 0:
            raise FileNotFoundError(f"File not found on Modal volume: {path}")
        max_bytes = get_file_size_cap()
        if max_bytes and total_size > max_bytes:
            raise FileTooLargeError(path, size=total_size, cap=max_bytes)
        async with asyncio.timeout(self._GET_FILE_TIMEOUT_SECONDS):
            offset = 0
            while offset < total_size:
                chunk = await storage.read_file_range.remote.aio(path, offset, self._RANGE_CHUNK_BYTES)
                if not chunk:
                    raise RuntimeError(
                        f"Modal LLM read_file_range returned a short read for {path}: {offset} of {total_size} bytes"
                    )
                offset += len(chunk)
                yield chunk

            if offset < total_size:
                raise RuntimeError(f"Modal LLM streamed only {offset} of {total_size} bytes for {path}")

    async def delete_file(self, path: str) -> bool:
        if not HAS_MODAL or modal is None:
            return False
        try:
            client = await self.get_client_async()
            FileStorage = modal.Cls.from_name(self.app_name, "FileStorage", client=client)
            storage = FileStorage()
            return bool(await storage.delete_file.remote.aio(path))
        except Exception as exc:
            logger.warning("modal_llm_delete_failed", provider_id=self.provider_id, path=path, error=str(exc))
            return False

    def download_token_for_url(self, url: str) -> Optional[str]:
        from .base import determine_download_token

        return determine_download_token(url, self.hf_token, self.civitai_token)

    async def download_file(
        self,
        download_url: str,
        storage_path: str,
        token: Optional[str] = None,
        timeout: float = 3600.0,
        preview_url: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Download one model into the Modal volume, awaiting completion.

        Mirrors ModalEngine.download_file (awaited remote, error dict raises)
        instead of the container's spawn-and-report-queued: the in-process
        reconciler runs downloads under a semaphore in a background task, so
        awaiting keeps success/failure attribution exact.
        """
        if not HAS_MODAL or modal is None:
            raise RuntimeError("modal package is required for ModalLlamaCPPEngine")
        client = await self.get_client_async()
        func = modal.Function.from_name(self.app_name, "download_model", client=client)
        result = await asyncio.wait_for(
            func.remote.aio(
                url=download_url,
                path=storage_path,
                token=token if token is not None else self.download_token_for_url(download_url),
                preview_url=preview_url,
                metadata=metadata,
            ),
            timeout=timeout,
        )
        if isinstance(result, dict) and result.get("status") == "error":
            raise RuntimeError(result.get("message", "Download failed"))
        return result if isinstance(result, dict) else {"status": "ok"}

    def _vllm_dirs(self, directories: Optional[List[str]]) -> List[str]:
        if not directories:
            return list(self._MODEL_DIRS)
        kept = [d for d in directories if d in self._MODEL_DIRS or d.startswith("models/")]
        return kept or list(self._MODEL_DIRS)

    async def validate_models(self, directories: List[str], delete_invalid: bool = False) -> Dict[str, Any]:
        """Validate model integrity on the Modal volume (mirrors the worker)."""
        if not HAS_MODAL or modal is None:
            raise RuntimeError("modal package is required for ModalLlamaCPPEngine")
        target = self._vllm_dirs(directories)
        client = await self.get_client_async()
        try:
            func = modal.Function.from_name(self.app_name, "validate_models", client=client)
            result = await asyncio.wait_for(
                func.remote.aio(target, delete_invalid),
                # Matches the app's own `VALIDATE_TIMEOUT`. The two were chosen
                # independently and disagreed by 2x, so a long sweep was
                # abandoned here and reported as a validation failure — which
                # reads as "your models are broken", not "the scan was slow".
                timeout=600.0,
            )
            return normalize_validation_result(result, target)
        except EngineAuthError:
            raise
        except Exception as exc:
            logger.error("modal_llm_validate_failed", provider_id=self.provider_id, error=str(exc))
            if is_auth_error(exc):
                raise EngineAuthError(
                    f"Modal llama.cpp rejected credentials for /validate-models: {exc}",
                ) from exc
            raise

    async def validate_all_models(
        self,
        directories: Optional[List[str]] = None,
        delete_invalid: bool = False,
    ) -> Dict[str, Any]:
        """Single-call full-tree validation for reconciliation step 0."""
        return await self.validate_models(self._vllm_dirs(directories), delete_invalid)

    async def setup_models(self) -> bool:
        """Queue the Modal app's directory setup (mirrors the worker's spawn)."""
        if not HAS_MODAL or modal is None:
            return False
        try:
            client = await self.get_client_async()
            func = modal.Function.from_name(self.app_name, "setup_models", client=client)
            await func.spawn.aio()
            return True
        except Exception as exc:
            logger.error("modal_llm_setup_failed", provider_id=self.provider_id, error=str(exc))
            return False

    async def upload_file(self, filename: str, content_base64: str, directory: str = "") -> bool:
        if not HAS_MODAL or modal is None:
            return False
        from services.engines.base import encoded_upload_over_cap

        # Encoded-length pre-check first (parity with ModalEngine/BeamEngine
        # and the container router's 413): never base64-decode a body the
        # wire cap already rejects — decoding a multi-hundred-MB blob just
        # to reject it OOMs the backend first. A cap of 0 means *disabled*,
        # so the comparison must be gated on the cap being set.
        if encoded_upload_over_cap(len(content_base64)):
            logger.warning("modal_llm_upload_over_cap", provider_id=self.provider_id, path=filename)
            return False
        try:
            content = base64.b64decode(content_base64)
            cap = get_upload_size_cap()
            if cap and len(content) > cap:
                logger.warning(
                    "modal_llm_upload_over_cap",
                    provider_id=self.provider_id,
                    path=filename,
                    size=len(content),
                    cap=cap,
                )
                return False
            client = await self.get_client_async()
            FileStorage = modal.Cls.from_name(self.app_name, "FileStorage", client=client)
            storage = FileStorage()
            path = f"{directory}/{filename}" if directory else filename
            await storage.put_file.remote.aio(path=path, content=content)
            return True
        except Exception as exc:
            logger.error("modal_llm_upload_failed", provider_id=self.provider_id, path=filename, error=str(exc))
            return False

    async def get_object_info(self) -> Dict[str, Any]:
        return {"object_info": {}}

    async def get_storage_stats(self) -> Dict[str, Any]:
        if not HAS_MODAL or modal is None:
            return {"provider_id": self.provider_id, "total": 0, "by_directory": {}}
        try:
            entries = await self.list_models("models")
            return {"provider_id": self.provider_id, "total": len(entries), "by_directory": {"models": len(entries)}}
        except Exception as exc:
            logger.warning("modal_llm_storage_stats_failed", provider_id=self.provider_id, error=str(exc))
            return {"provider_id": self.provider_id, "total": 0, "by_directory": {}, "error": str(exc)}

    def _retryable_for_remote_error(self, data: Dict[str, Any]) -> bool:
        """Classify a failure the REMOTE reported, mirroring old modal/client.py.

        An explicit ``retryable`` bool wins; then an HTTP status (either key);
        with neither the failure is permanent (False) — the opposite of a
        hardcoded True, which re-ran permanently-failing requests across every
        provider in the pool.
        """
        marker = data.get("retryable")
        if isinstance(marker, bool):
            return marker
        for key in ("status_code", "http_status"):
            status = data.get(key)
            if isinstance(status, int):
                return retryable_for_status(status)
        return False

    async def evaluate_decisions(
        self,
        model_id: str,
        context_text: str,
        questions: Any,
        timeout: float = 60.0,
    ) -> Dict[str, Any]:
        """Evaluate typed decisions using Laya CPU function on Modal."""
        if not HAS_MODAL or modal is None:
            raise RuntimeError("modal package is required for ModalLlamaCPPEngine")
        client = await self.get_client_async()
        func = modal.Function.from_name(self.app_name, "evaluate_decisions", client=client)
        result = await asyncio.wait_for(
            func.remote.aio(
                model_id=model_id,
                context_text=context_text,
                questions=questions,
            ),
            timeout=timeout,
        )
        return result if isinstance(result, dict) else {}

    async def inference(
        self,
        workflow: Dict[str, Any],
        job_id: Optional[str] = None,
        use_snapshot: bool = True,
        timeout: float = 300.0,
        **kwargs: Any,
    ) -> AsyncIterator[Dict[str, Any]]:
        timeout = clamp_timeout(timeout, default=300.0)
        yield {"event": "started", "job_id": job_id, "provider_id": self.provider_id}
        full_content = ""
        try:
            client = await self.get_client_async()
            VLLMClass = modal.Cls.from_name(self.app_name, self.cls_name, client=client)
            instance = VLLMClass()

            # Remote signature is generate(model_id, messages, tools,
            # timeout_seconds, sampling) — see llm_worker/engines/modal/modal_app.py.
            # The workflow payload carries model/messages/tools plus flat sampling
            # keys (temperature/top_p/max_output_tokens/penalties); unpack them.
            model_id = workflow.get("model") or self.default_model
            if (
                model_id in ("rp", "default")
                and self.default_rp_model
                and self.default_rp_model not in ("rp", "default")
            ):
                model_id = self.default_rp_model
            elif model_id == "util" and self.default_util_model and self.default_util_model != "util":
                model_id = self.default_util_model
            messages = workflow.get("messages") or []
            tools = workflow.get("tools")
            sampling: Dict[str, Any] = {}
            for key in ("temperature", "top_p", "max_output_tokens", "frequency_penalty", "presence_penalty"):
                if workflow.get(key) is not None:
                    sampling[key] = workflow[key]

            def _cancelled_event() -> Dict[str, Any]:
                return {
                    "event": "cancelled",
                    "job_id": job_id,
                    "message": "Job cancelled by user",
                    "outputs": [
                        {
                            "role": "assistant",
                            "content": full_content,
                            "cancelled": True,
                        }
                    ],
                }

            async with asyncio.timeout(timeout):
                # Fetcher-task + queue + 2s poll parity with container llm modal
                # client (client.py:162-204) and image engines: cancel is observed
                # even mid-stall instead of parking until outer timeout.
                queue: asyncio.Queue = asyncio.Queue()

                async def _fetcher() -> None:
                    try:
                        async for _update in instance.generate.remote_gen.aio(
                            model_id, messages, tools, timeout, sampling or None
                        ):
                            if job_id and job_id in self._cancelled_jobs:
                                return
                            await queue.put(_update)
                        await queue.put(None)
                    except Exception as _exc:
                        await queue.put(_exc)

                _task = asyncio.create_task(_fetcher())
                # Interrupt the read on cancel, not just flag it: the flag is
                # checked between updates, so a vLLM run that is slow to stream
                # its first token kept generating after the user cancelled.
                # Cancelling the fetcher closes the remote generator.
                self.register_abort(job_id, _task.cancel)
                try:
                    while True:
                        if job_id and job_id in self._cancelled_jobs:
                            self._cancelled_jobs.discard(job_id)
                            yield _cancelled_event()
                            return
                        try:
                            update = await asyncio.wait_for(queue.get(), timeout=2.0)
                        except asyncio.TimeoutError:
                            continue
                        if update is None:
                            break
                        if isinstance(update, Exception):
                            raise update

                        if isinstance(update, str):
                            try:
                                update = json.loads(update)
                            except (json.JSONDecodeError, TypeError):
                                yield {
                                    "event": "failed",
                                    "job_id": job_id,
                                    "message": f"Malformed remote event: {update}",
                                    "retryable": False,
                                }
                                return
                        if not isinstance(update, dict):
                            yield {
                                "event": "failed",
                                "job_id": job_id,
                                "message": f"Malformed remote event: {update}",
                                "retryable": False,
                            }
                            return
                        event_kind = update.get("event")
                        if event_kind == "delta":
                            text = update.get("text", "")
                            full_content += text
                            yield {"event": "delta", "job_id": job_id, "text": text}
                            continue
                        elif event_kind == "completed":
                            outputs = update.get("outputs") or [{"role": "assistant", "content": full_content}]
                            first = outputs[0] if outputs and isinstance(outputs[0], dict) else {}
                            usage = usage_from_openai(update.get("usage") or first.get("usage"))
                            yield LLMResult(
                                job_id=job_id,
                                content=first.get("content", full_content),
                                tool_calls=first.get("tool_calls") or [],
                                model=model_id,
                                provider_id=self.provider_id,
                                finish_reason=update.get("finish_reason") or first.get("finish_reason"),
                                usage=usage,
                            ).completed_event()
                            return
                        elif event_kind == "failed":
                            retryable = update.get("retryable")
                            if retryable is None:
                                retryable = self._retryable_for_remote_error(update)
                            yield {
                                "event": "failed",
                                "job_id": job_id,
                                "message": update.get("message", "llama.cpp failed"),
                                "retryable": bool(retryable),
                            }
                            return
                        elif event_kind == "cancelled":
                            yield {
                                "event": "cancelled",
                                "job_id": job_id,
                                "message": update.get("message") or "Job cancelled by user",
                                "outputs": update.get("outputs")
                                or [
                                    {
                                        "role": "assistant",
                                        "content": full_content,
                                        "cancelled": True,
                                    }
                                ],
                            }
                            return
                        elif event_kind:
                            passthrough = dict(update)
                            passthrough.setdefault("job_id", job_id)
                            yield passthrough
                            continue

                        # Legacy {"type": ...} / {"status": ...} dialect from a
                        # remote deployed before the TaskEvent switch — translated
                        # locally so the backend always sees canonical events.
                        msg_type = update.get("type") or update.get("status")
                        if msg_type == "progress":
                            text = update.get("message") or update.get("text") or ""
                            full_content += text
                            yield {"event": "delta", "job_id": job_id, "text": text}
                        elif msg_type == "completed":
                            outputs = update.get("outputs")
                            first = (outputs or [{}])[0] if isinstance(outputs, list) and outputs else {}
                            cancelled = bool(update.get("cancelled")) or bool(
                                first.get("cancelled") if isinstance(first, dict) else False
                            )
                            if cancelled:
                                yield {
                                    "event": "cancelled",
                                    "job_id": job_id,
                                    "message": update.get("message") or "Job cancelled by user",
                                    "outputs": outputs,
                                }
                            else:
                                usage = usage_from_openai(update.get("usage") or first.get("usage"))
                                yield LLMResult(
                                    job_id=job_id,
                                    content=first.get("content", full_content),
                                    tool_calls=first.get("tool_calls") or [],
                                    model=model_id,
                                    provider_id=self.provider_id,
                                    finish_reason=update.get("finish_reason") or first.get("finish_reason"),
                                    usage=usage,
                                ).completed_event()
                            return
                        elif msg_type == "error":
                            yield {
                                "event": "failed",
                                "job_id": job_id,
                                "message": update.get("message", "Unknown error"),
                                "retryable": self._retryable_for_remote_error(update),
                            }
                            return
                        else:
                            passthrough = dict(update)
                            passthrough.setdefault("job_id", job_id)
                            yield passthrough
                finally:
                    _task.cancel()
                    try:
                        await _task
                    except (asyncio.CancelledError, Exception):
                        pass

            # The remote generator ended without a terminal event. The old
            # llm modal client emitted nothing here, so the backend reducer
            # raised a retryable ProviderCallError; yielding completed would
            # commit a truncated answer to the chat as if it were whole.
            logger.error("modal_llm_stream_truncated", provider_id=self.provider_id, job_id=job_id)
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": "Modal llama.cpp stream ended without a completed event",
                "retryable": True,
            }

        except (asyncio.TimeoutError, TimeoutError):
            logger.warning("modal_llm_inference_timeout", provider_id=self.provider_id, job_id=job_id)
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"Modal llama.cpp inference timed out after {int(timeout)}s",
                "retryable": True,
            }
        except Exception as exc:
            if _is_modal_connection_error(exc):
                logger.warning(
                    "modal_llm_connection_error", provider_id=self.provider_id, job_id=job_id, error=str(exc)
                )
                yield {
                    "event": "failed",
                    "job_id": job_id,
                    "message": f"Modal connection error: {exc}",
                    "retryable": True,
                }
            else:
                yield {
                    "event": "failed",
                    "job_id": job_id,
                    "message": f"Modal llama.cpp error: {exc}",
                    "retryable": retryable_for_exception(exc),
                }


ANTHROPIC_API_BASE = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2023-06-01"
GOOGLE_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
GOOGLE_API_KEY_HEADER = "x-goog-api-key"
_LLM_HEALTH_PROBE_TIMEOUT = 1.5


class AnthropicLLMEngine(InProcessEngine):
    """In-process execution engine for the Anthropic Messages API (Claude).

    Wire parity with llm_worker/engines/anthropic/client.py: x-api-key +
    anthropic-version headers, system prompt split, tool translation, SSE
    event parsing (content_block_start/delta), free GET /v1/models health
    probe, empty-list-on-failure list_models.
    """

    def __init__(
        self,
        provider_id: str,
        api_key: Optional[str] = None,
        default_model: str = "claude-3-5-sonnet-latest",
        default_rp_model: Optional[str] = None,
        default_util_model: Optional[str] = None,
        **kwargs: Any,
    ):
        super().__init__(provider_id)
        self.api_key = (api_key or "").strip()
        self.default_model = default_model or "claude-3-5-sonnet-latest"
        self.default_rp_model = default_rp_model
        self.default_util_model = default_util_model
        self._http: Optional[httpx.AsyncClient] = None

    def _headers(self) -> Dict[str, str]:
        return {
            "x-api-key": self.api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }

    def get_http_client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(timeout=120.0)
        return self._http

    async def close(self) -> None:
        if self._http and not self._http.is_closed:
            await self._http.aclose()

    async def get_info(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "type": "anthropic",
            "engine": "anthropic",
            "default_model": self.default_model,
        }

    async def check_health(self) -> Dict[str, Any]:
        t0 = time.monotonic()
        if not self.api_key:
            return {
                "status": "unhealthy",
                "provider_id": self.provider_id,
                "ready": False,
                "latency_ms": round((time.monotonic() - t0) * 1000, 2),
                "engine": "anthropic",
                "error": "no API key configured (ANTHROPIC_API_KEY)",
            }
        try:
            resp = await self.get_http_client().get(
                f"{ANTHROPIC_API_BASE}/v1/models",
                headers={"x-api-key": self.api_key, "anthropic-version": ANTHROPIC_VERSION},
                timeout=_health_probe_timeout("ANTHROPIC_HEALTH_PROBE_TIMEOUT", _LLM_HEALTH_PROBE_TIMEOUT),
            )
            latency_ms = round((time.monotonic() - t0) * 1000, 2)
            if resp.status_code >= 400:
                return {
                    "status": "unhealthy",
                    "provider_id": self.provider_id,
                    "ready": False,
                    "latency_ms": latency_ms,
                    "engine": "anthropic",
                    "error": f"GET /v1/models returned HTTP {resp.status_code}",
                    "retryable": retryable_for_status(resp.status_code),
                }
            return {
                "status": "healthy",
                "provider_id": self.provider_id,
                "ready": True,
                "latency_ms": latency_ms,
                "engine": "anthropic",
            }
        except Exception as exc:
            return {
                "status": "unhealthy",
                "provider_id": self.provider_id,
                "ready": False,
                "latency_ms": round((time.monotonic() - t0) * 1000, 2),
                "engine": "anthropic",
                "error": f"GET /v1/models failed: {exc}",
                "retryable": retryable_for_exception(exc),
            }

    async def list_models(self, directory: str = "") -> List[Dict[str, Any]]:
        if not self.api_key:
            return []
        try:
            resp = await self.get_http_client().get(
                f"{ANTHROPIC_API_BASE}/v1/models",
                headers={"x-api-key": self.api_key, "anthropic-version": ANTHROPIC_VERSION},
                timeout=10.0,
            )
            resp.raise_for_status()
            entries = [m for m in resp.json().get("data", []) if isinstance(m, dict) and m.get("id")]
            return [
                {**m, "name": m.get("name") or m.get("id"), "id": m.get("id"), "type": "llm"}
                for m in sorted(entries, key=lambda m: m["id"])
            ]
        except EngineAuthError:
            raise
        except Exception as exc:
            logger.warning("anthropic_list_models_failed", provider_id=self.provider_id, error=str(exc))
            if is_auth_error(exc):
                raise EngineAuthError(
                    f"Anthropic rejected credentials for /v1/models: {exc}",
                ) from exc
            return []

    async def get_file_stream(self, path: str) -> AsyncIterator[bytes]:
        raise NotImplementedError("File streaming is not applicable for hosted LLM endpoints")

    async def delete_file(self, path: str) -> bool:
        return False

    async def inference(
        self,
        workflow: Dict[str, Any],
        job_id: Optional[str] = None,
        use_snapshot: bool = True,
        timeout: float = 120.0,
        **kwargs: Any,
    ) -> AsyncIterator[Dict[str, Any]]:
        messages, system_prompt = translate_messages_anthropic(workflow.get("messages") or [])
        tools = translate_tools_anthropic(workflow.get("tools"))
        model = resolve_direct_llm_target_model(
            workflow.get("model"),
            default_model=self.default_model,
            default_rp_model=self.default_rp_model,
            default_util_model=self.default_util_model,
            role=workflow.get("role"),
        )
        payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
            "max_tokens": workflow.get("max_output_tokens") or 4096,
        }
        if tools:
            payload["tools"] = tools
        if workflow.get("temperature") is not None:
            payload["temperature"] = workflow["temperature"]
        if workflow.get("top_p") is not None:
            payload["top_p"] = workflow["top_p"]
        if system_prompt:
            sys_text = system_prompt.strip()
            if sys_text:
                payload["system"] = [
                    {
                        "type": "text",
                        "text": sys_text,
                        "cache_control": {"type": "ephemeral"},
                    }
                ]

        timeout = clamp_timeout(timeout, default=120.0)
        logger.info("llm_inference_start", provider_id=self.provider_id, job_id=job_id, model=model)
        yield {"event": "started", "job_id": job_id, "provider_id": self.provider_id}

        full_content = ""
        tool_blocks: Dict[int, Dict[str, str]] = {}
        finish_reason: Optional[str] = None
        usage = None
        try:
            async with self.get_http_client().stream(
                "POST",
                f"{ANTHROPIC_API_BASE}/v1/messages",
                headers=self._headers(),
                json=payload,
                timeout=timeout,
            ) as response:
                # See OpenAICompatLLMEngine: closing the response is the only
                # lever that stops the upstream generation and its billing; the
                # flag the loop checks is the fallback around this registration.
                self.register_stream_abort(job_id, response)
                if response.status_code != 200:
                    err_text = await response.aread()
                    err_msg = f"Anthropic returned {response.status_code}: {err_text.decode('utf-8', 'ignore')}"
                    yield {
                        "event": "failed",
                        "job_id": job_id,
                        "message": err_msg,
                        "retryable": retryable_for_status(response.status_code),
                        **({"error_code": "context_length"} if is_context_length_error(err_text) else {}),
                    }
                    return
                async for data_str in iter_sse_data(response.aiter_lines()):
                    if job_id and job_id in self._cancelled_jobs:
                        self._cancelled_jobs.discard(job_id)
                        yield LLMResult(
                            job_id=job_id,
                            content=full_content,
                            tool_calls=[
                                {
                                    "id": b["id"],
                                    "type": "function",
                                    "function": {"name": b["name"], "arguments": b["input_json"]},
                                }
                                for b in (tool_blocks[i] for i in sorted(tool_blocks))
                            ],
                            model=model,
                            provider_id=self.provider_id,
                            finish_reason=finish_reason,
                            usage=usage,
                            cancelled=True,
                        ).cancelled_event()
                        return
                    data = parse_sse_json(data_str)
                    if data is None:
                        continue
                    type_ = data.get("type")
                    if type_ == "message_start":
                        start_usage = (data.get("message") or {}).get("usage")
                        usage = merge_usage(usage, usage_from_anthropic(start_usage))
                    elif type_ == "message_delta":
                        delta = data.get("delta") or {}
                        stop_reason = delta.get("stop_reason")
                        if stop_reason:
                            finish_reason = "length" if stop_reason == "max_tokens" else stop_reason
                        usage = merge_usage(usage, usage_from_anthropic(data.get("usage")))
                    if type_ == "content_block_start":
                        block = data.get("content_block") or {}
                        if block.get("type") == "tool_use":
                            tool_blocks[data.get("index", 0)] = {
                                "id": block.get("id", ""),
                                "name": block.get("name", ""),
                                "input_json": "",
                            }
                    elif type_ == "content_block_delta":
                        delta = data.get("delta", {}) or {}
                        if delta.get("type") == "input_json_delta":
                            entry = tool_blocks.setdefault(
                                data.get("index", 0), {"id": "", "name": "", "input_json": ""}
                            )
                            entry["input_json"] += delta.get("partial_json", "")
                        else:
                            text = delta.get("text", "")
                            if text:
                                full_content += text
                                yield {"event": "delta", "job_id": job_id, "text": text}
            yield LLMResult(
                job_id=job_id,
                content=full_content,
                tool_calls=[
                    {"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": b["input_json"]}}
                    for b in (tool_blocks[i] for i in sorted(tool_blocks))
                ],
                model=model,
                provider_id=self.provider_id,
                finish_reason=finish_reason,
                usage=usage,
            ).completed_event()
        except httpx.TimeoutException:
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"LLM generation timed out after {int(timeout)}s",
                "retryable": True,
            }
        except asyncio.CancelledError:
            # A task cancellation here is the *timeout* carrier, not a user
            # cancel: `provider_client` wraps this stream in
            # `asyncio.timeout`, which delivers the deadline by cancelling
            # the task, and it only converts that into a TimeoutError if the
            # CancelledError actually reaches its `__aexit__`. Swallowing it
            # here disarms the deadline — the job finalises as
            # "cancelled by user" instead of timing out, and the retry the
            # timeout is allowed never happens.
            #
            # A genuine user cancel never reaches this handler: the SSE loop
            # below checks `self._cancelled_jobs` on every frame and yields
            # the cancelled event with the partial content, exactly as the
            # openai_compat and vLLM engines do.
            raise
        except Exception as exc:
            if self.take_cancel(job_id):
                yield _cancelled_event(job_id, full_content)
                return
            logger.exception("llm_inference_error", provider_id=self.provider_id, job_id=job_id, error=str(exc))
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"LLM generation error: {exc}",
                "retryable": retryable_for_exception(exc),
            }


class GoogleLLMEngine(InProcessEngine):
    """In-process execution engine for the Google Gemini API.

    Wire parity with llm_worker/engines/google/client.py: x-goog-api-key
    header (never query string), contents/systemInstruction/generationConfig
    payload, candidates.parts SSE parsing, key redaction on error paths,
    free GET /v1beta/models health probe.
    """

    def __init__(
        self,
        provider_id: str,
        api_key: Optional[str] = None,
        default_model: str = "gemini-2.0-flash",
        default_rp_model: Optional[str] = None,
        default_util_model: Optional[str] = None,
        **kwargs: Any,
    ):
        super().__init__(provider_id)
        self.api_key = (api_key or "").strip()
        self.default_model = default_model or "gemini-2.0-flash"
        self.default_rp_model = default_rp_model
        self.default_util_model = default_util_model
        self._http: Optional[httpx.AsyncClient] = None

    def get_http_client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(timeout=120.0)
        return self._http

    async def close(self) -> None:
        if self._http and not self._http.is_closed:
            await self._http.aclose()

    async def get_info(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "type": "google",
            "engine": "google",
            "default_model": self.default_model,
        }

    async def check_health(self) -> Dict[str, Any]:
        t0 = time.monotonic()
        if not self.api_key:
            return {
                "status": "unhealthy",
                "provider_id": self.provider_id,
                "ready": False,
                "latency_ms": round((time.monotonic() - t0) * 1000, 2),
                "engine": "google",
                "error": "no API key configured (GOOGLE_API_KEY)",
                "retryable": False,
            }
        try:
            resp = await self.get_http_client().get(
                f"{GOOGLE_API_BASE}/models",
                headers={GOOGLE_API_KEY_HEADER: self.api_key},
                timeout=_health_probe_timeout("GOOGLE_HEALTH_PROBE_TIMEOUT", _LLM_HEALTH_PROBE_TIMEOUT),
            )
            latency_ms = round((time.monotonic() - t0) * 1000, 2)
            if resp.status_code >= 400:
                return {
                    "status": "unhealthy",
                    "provider_id": self.provider_id,
                    "ready": False,
                    "latency_ms": latency_ms,
                    "engine": "google",
                    "error": f"GET /models returned HTTP {resp.status_code}",
                    "retryable": retryable_for_status(resp.status_code),
                }
            return {
                "status": "healthy",
                "provider_id": self.provider_id,
                "ready": True,
                "latency_ms": latency_ms,
                "engine": "google",
            }
        except Exception as exc:
            return {
                "status": "unhealthy",
                "provider_id": self.provider_id,
                "ready": False,
                "latency_ms": round((time.monotonic() - t0) * 1000, 2),
                "engine": "google",
                "error": f"GET /models failed: {exc}",
                "retryable": retryable_for_exception(exc),
            }

    async def list_models(self, directory: str = "") -> List[Dict[str, Any]]:
        if not self.api_key:
            return []
        try:
            resp = await self.get_http_client().get(
                f"{GOOGLE_API_BASE}/models",
                headers={GOOGLE_API_KEY_HEADER: self.api_key},
                timeout=10.0,
            )
            resp.raise_for_status()
            models = []
            for m in resp.json().get("models", []):
                name = m.get("name", "")
                if name.startswith("models/"):
                    name = name[7:]
                if "generateContent" in (m.get("supportedGenerationMethods") or []):
                    models.append({**m, "id": name, "name": m.get("displayName") or name, "type": "llm"})
            return sorted(models, key=lambda m: m["id"])
        except EngineAuthError:
            raise
        except Exception as exc:
            logger.warning(
                "google_list_models_failed", provider_id=self.provider_id, error=redact_api_key(str(exc), self.api_key)
            )
            if is_auth_error(exc):
                raise EngineAuthError(
                    "Google rejected credentials for /models",
                ) from exc
            return []

    async def get_file_stream(self, path: str) -> AsyncIterator[bytes]:
        raise NotImplementedError("File streaming is not applicable for hosted LLM endpoints")

    async def delete_file(self, path: str) -> bool:
        return False

    async def inference(
        self,
        workflow: Dict[str, Any],
        job_id: Optional[str] = None,
        use_snapshot: bool = True,
        timeout: float = 120.0,
        **kwargs: Any,
    ) -> AsyncIterator[Dict[str, Any]]:
        contents, system_prompt = translate_messages_google(workflow.get("messages") or [])
        tools = translate_tools_google(workflow.get("tools"))
        model = resolve_direct_llm_target_model(
            workflow.get("model"),
            default_model=self.default_model,
            default_rp_model=self.default_rp_model,
            default_util_model=self.default_util_model,
            role=workflow.get("role"),
        )
        payload: Dict[str, Any] = {"contents": contents}
        if tools:
            payload["tools"] = tools
        generation_config: Dict[str, Any] = {}
        if workflow.get("temperature") is not None:
            generation_config["temperature"] = workflow["temperature"]
        if workflow.get("top_p") is not None:
            generation_config["topP"] = workflow["top_p"]
        if workflow.get("max_output_tokens") is not None:
            generation_config["maxOutputTokens"] = workflow["max_output_tokens"]
        if workflow.get("frequency_penalty") is not None:
            generation_config["frequencyPenalty"] = workflow["frequency_penalty"]
        if workflow.get("presence_penalty") is not None:
            generation_config["presencePenalty"] = workflow["presence_penalty"]
        if workflow.get("response_format") is not None:
            generation_config["responseMimeType"] = "application/json"
            generation_config["responseSchema"] = workflow["response_format"]
        if generation_config:
            payload["generationConfig"] = generation_config
        if system_prompt:
            payload["systemInstruction"] = {"role": "user", "parts": [{"text": system_prompt.strip()}]}

        url = f"{GOOGLE_API_BASE}/models/{model}:streamGenerateContent?alt=sse"
        timeout = clamp_timeout(timeout, default=120.0)
        logger.info("llm_inference_start", provider_id=self.provider_id, job_id=job_id, model=model)
        yield {"event": "started", "job_id": job_id, "provider_id": self.provider_id}

        full_content = ""
        tool_calls: List[Dict[str, Any]] = []
        finish_reason: Optional[str] = None
        reasoning_chars = 0
        usage = None
        try:
            async with self.get_http_client().stream(
                "POST",
                url,
                headers={"Content-Type": "application/json", GOOGLE_API_KEY_HEADER: self.api_key},
                json=payload,
                timeout=timeout,
            ) as response:
                # See OpenAICompatLLMEngine: closing the response is the only
                # lever that stops the upstream generation and its billing.
                self.register_stream_abort(job_id, response)
                if response.status_code != 200:
                    err_text = await response.aread()
                    err_msg = redact_api_key(
                        f"Google returned {response.status_code}: {err_text.decode('utf-8', 'ignore')}", self.api_key
                    )
                    yield {
                        "event": "failed",
                        "job_id": job_id,
                        "message": err_msg,
                        "retryable": retryable_for_status(response.status_code),
                        **({"error_code": "context_length"} if is_context_length_error(err_text) else {}),
                    }
                    return
                async for data_str in iter_sse_data(response.aiter_lines()):
                    if job_id and job_id in self._cancelled_jobs:
                        self._cancelled_jobs.discard(job_id)
                        yield LLMResult(
                            job_id=job_id,
                            content=full_content,
                            tool_calls=tool_calls,
                            model=model,
                            provider_id=self.provider_id,
                            finish_reason=finish_reason,
                            usage=usage,
                            cancelled=True,
                        ).cancelled_event()
                        return
                    data = parse_sse_json(data_str)
                    if data is None:
                        continue
                    if data.get("usageMetadata"):
                        usage = usage_from_google(data["usageMetadata"])

                    # First candidate only (parity with the container Google
                    # client): extra candidates would emit duplicate deltas
                    # and duplicate tool_calls.
                    candidates = data.get("candidates", []) or []
                    if not candidates:
                        continue
                    # See the OpenAI-dialect loop above: a non-dict element is a
                    # malformed frame, not a reason to abort a partial reply.
                    first_candidate = candidates[0]
                    if not isinstance(first_candidate, dict):
                        continue
                    reason = first_candidate.get("finishReason")
                    if reason:
                        finish_reason = (
                            "length" if reason == "MAX_TOKENS" else ("stop" if reason == "STOP" else reason.lower())
                        )
                    candidate_content = first_candidate.get("content", {})
                    if not isinstance(candidate_content, dict):
                        continue
                    for part in candidate_content.get("parts", []) or []:
                        if not isinstance(part, dict):
                            continue
                        text = part.get("text", "")
                        if text:
                            full_content += text
                            yield {"event": "delta", "job_id": job_id, "text": text}
                        fn_call = part.get("functionCall")
                        if fn_call:
                            name = fn_call.get("name", "")
                            tool_calls.append(
                                {
                                    "id": name,
                                    "type": "function",
                                    "function": {
                                        "name": name,
                                        "arguments": json.dumps(fn_call.get("args") or {}),
                                    },
                                }
                            )
            if not (full_content or "").strip() and not tool_calls:
                logger.warning(
                    "llm_empty_stream_diagnostics",
                    provider_id=self.provider_id,
                    job_id=job_id,
                    model=model,
                    finish_reason=finish_reason,
                    reasoning_chars=reasoning_chars,
                    usage=usage,
                )

            yield LLMResult(
                job_id=job_id,
                content=full_content,
                tool_calls=tool_calls,
                model=model,
                provider_id=self.provider_id,
                finish_reason=finish_reason,
                usage=usage,
            ).completed_event()
        except httpx.TimeoutException:
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"LLM generation timed out after {int(timeout)}s",
                "retryable": True,
            }
        except asyncio.CancelledError:
            # See the twin comment on AnthropicLLMEngine: this is the timeout
            # carrier, not a user cancel. The loop above already yields the
            # cancelled event (with partial content) for a real cancel.
            raise
        except Exception as exc:
            if self.take_cancel(job_id):
                yield _cancelled_event(job_id, full_content)
                return
            message = redact_api_key(str(exc), self.api_key)
            logger.exception("llm_inference_error", provider_id=self.provider_id, job_id=job_id, error=message)
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"LLM generation error: {message}",
                "retryable": retryable_for_exception(exc),
            }
