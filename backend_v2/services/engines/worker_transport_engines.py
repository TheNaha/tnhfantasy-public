"""
Beam and self-hosted-container engines for the LLM and TTS categories.

These four cells were empty in the provider matrix before this module existed.
The Beam integration only ever spoke the ComfyUI WebSocket protocol, and the
container path for LLM/TTS was folded in-process on 2026-10-08 — which left
"Beam LLM", "Beam TTS", "self-hosted LLM container" and "self-hosted TTS
container" as cells that nothing could fill, so nothing offered them either.

The design keeps each engine as small as its protocol allows:

* ``BeamLLMEngine`` / ``BeamTTSEngine`` reuse ``BeamEngine``'s websocket
  plumbing wholesale and differ only in the frame dialect they speak. Both are
  subclasses, not copies — a second websocket client for the same provider
  transport is exactly the duplication that made the old flat registry
  ambiguous.
* ``RemoteLLMEngine`` subclasses ``OpenAICompatLLMEngine`` — our own LLM
  container speaks the OpenAI protocol (that is the point of deploying it),
  so the only real difference is where the credentials come from: a remote_agent
  service token instead of a hosted API key.
* ``RemoteTTSEngine`` talks plain REST to the TTS container, which is what a
  synthesis request actually is — a POST with no streaming progress worth
  relaying frame by frame.

Both remote engines mix in :class:`RemoteAgentFileMixin`. That is what makes the
`remote` transport 1-to-1 with `modal` per category: the sidecar registers
``/list-models``, ``/download-model``, ``/delete-model``, ``/validate-models``,
``/get-file``, ``/upload-file``, ``/delete-file`` and ``/setup`` in *every*
``WORKER_MODE``, so the capability was always there and neither engine called it.
``RemoteLLMEngine`` overrode only ``__init__`` and reported
``manages_model_files: False`` — it inherited OpenAI-compatible inference and
nothing else, while ``modal_llm`` overrides thirteen methods and owns a models
volume. The mixin closes that gap for all three remote engines at once.

Protocol notes for the deployed containers (see ``remote_workers/``):
* Beam realtime handlers answer ``{"token", <payload>}`` with the same
  ``{"event": ...}`` TaskEvent frames the ComfyUI and LLM engines already
  emit. Nothing new to learn on either side.
* The remote containers authenticate with the ``Authorization: Bearer
  <service-token>`` header that ``remote_agent/provider_core`` already
  validates, so a container reused for image agents works unchanged.
"""

import asyncio
import json
import os
from typing import Any, AsyncIterator, Dict, Optional

import httpx
import websockets

from infrastructure.logging import get_logger
from services.engines.base import (
    TERMINAL_EVENTS,
    EngineAuthError,
    FileTooLargeError,
    InProcessEngine,
    clamp_timeout,
    get_file_size_cap,
    is_auth_error,
    normalize_validation_result,
)
from services.engines.beam_engine import BeamEngine
from services.engines.llm_engine import OpenAICompatLLMEngine
from services.engines.remote_agent_files import (
    SERVICE_TOKEN_HEADER,
    RemoteAgentFileMixin,
)

logger = get_logger("worker_transport_engines")


def _beam_envelope_ok(resp) -> bool:
    """Did a Beam HTTP handler accept the request, in its body as well as its status?

    The deployment answers ``{"status": "success", ...}`` on the happy path and
    reports failures in the body (``{"status": "error", ...}``) as well as with a
    non-200. Reading only ``status_code == 200`` is how a refused delete or
    download reads as done; the Beam image engine and the remote-agent mixin
    both read the envelope, so this keeps the third transport in line.
    """
    if resp.status_code != 200:
        return False
    if not resp.content:
        return True
    try:
        body = resp.json()
    except Exception:
        return True
    if not isinstance(body, dict):
        return True
    return body.get("status") != "error"


#: The remote container's ports, when the defaults are not overridden. The two
#: workers are separate images with separate health contracts, so they listen on
#: different ports rather than sharing one compose service.
LLM_DEFAULT_PORT = 8001
TTS_DEFAULT_PORT = 8002
# `SERVICE_TOKEN_HEADER` now comes from `remote_agent_files`, the
# single home for the sidecar's auth header. This module used to define its
# own copy with the same value, which is how two stop agreeing.

# Nothing here bounds the wait for the first byte or the audio body size: the
# job's own timeout governs the stream end-to-end, and `get_file_stream` bodies
# are capped by `PROVIDER_GET_FILE_MAX_BYTES` in the engine that serves them.
# Two env knobs once claimed those jobs here — `REMOTE_LLM_STREAM_TIMEOUT_SECONDS`
# and `REMOTE_TTS_MAX_BODY_BYTES` — but neither constant was ever read, so an
# operator setting either saw nothing change.


class _BeamLLMEngineBase(BeamEngine):
    """Shared plumbing for the two Beam LLM/TTS engines.

    ``BeamEngine`` already owns everything worth owning here: the websocket
    dial (with its two header-kwarg spellings for version drift), the
    fetcher-task + queue + 2 s poll loop, the cancellation abort, the retryable
    classification and the auth-error mapping. What the LLM/TTS dialects need is
    a different *payload* and a different *frame reader* — so those are the two
    hooks this class exposes, and nothing else is reimplemented.

    The ComfyUI image engine's ``inference`` is a separate method rather than a
    shared base because its frame set (``executing`` / ``progress`` /
    ``executed``) is genuinely unrelated to a chat delta stream. Sharing the
    loop would take more branches than it would save; sharing the *plumbing* is
    what removes the duplication.
    """

    #: The websocket endpoint on the Beam app: ``/llm`` or ``/tts``. Beam's
    #: realtime handler routes on the path, so this is the whole difference
    #: between the two engines.
    ws_path: str = "/llm"

    #: Keys the container needs in the request payload beyond ``token``.
    #: Overridden per engine so the payload is declarative.
    request_fields: tuple[str, ...] = ("messages",)

    def _ws_target(self) -> str:
        """The full websocket URL for this dialect."""
        if self.ws_path == "/":
            return self.gpu_url
        return f"{self.gpu_url.rstrip('/')}{self.ws_path}"

    def _payload(self, workflow: Dict[str, Any]) -> Dict[str, Any]:
        """Build the request payload, carrying only the dialect's fields."""
        payload: Dict[str, Any] = {"token": self.api_key}
        if getattr(self, "wants_tts_request", False):
            payload.update(_tts_request_from_workflow(workflow))
        for field in self.request_fields:
            if field in workflow:
                payload[field] = workflow[field]
        # Sampling and voice settings pass through verbatim: the container owns
        # its own contract for them and a filtered-envelope approach here would
        # need updating every time a model added a sampler. TTS payloads skip
        # tool_choice (verifier, 2026-12-14): the shared pass-through would
        # otherwise leak an LLM-only key into BeamTTS requests.
        _tts = bool(getattr(self, "wants_tts_request", False))
        for field in (
            "temperature",
            "top_p",
            "max_output_tokens",
            "frequency_penalty",
            "presence_penalty",
            "model",
            "voice",
            "speed",
            "stream",
            # I-3: tool_choice must travel with tools — the app forwards
            # it (defaulting "auto"), but the whitelist was dropping it,
            # so forced/"none" tool_choice was unreachable on Beam. This
            # is a pass-through key, NOT in request_fields: BeamTTS must
            # not send it (its request_fields guard the LLM fields).
            # Restored 2026-12-14 (audit B-7).
            "tool_choice",
        ):
            if _tts and field == "tool_choice":
                continue
            if workflow.get(field) is not None:
                payload[field] = workflow[field]
        # Row defaults fill gaps the workflow left (never override a
        # per-request value): model routing mirrors the LLM engines'
        # rp/util placeholder resolution; voice mirrors RemoteTTSEngine.
        if not payload.get("voice") and getattr(self, "default_voice", ""):
            payload["voice"] = self.default_voice
        if not payload.get("model"):
            model = (workflow.get("model") or "").strip() if isinstance(workflow.get("model"), str) else ""
            chosen = ""
            if model == "util" and getattr(self, "default_util_model", ""):
                chosen = self.default_util_model
            elif model in ("rp", "default", "") and getattr(self, "default_rp_model", ""):
                chosen = self.default_rp_model
            elif getattr(self, "default_model", ""):
                chosen = self.default_model
            if chosen:
                payload["model"] = chosen
        return payload

    def _connect(self, timeout: float):
        """Open the websocket for this dialect.

        Pulled out of the loop only so the two header-kwarg spellings live once;
        ``BeamEngine.inference`` has the same fallback for the same reason
        (websockets names the kwarg `additional_headers` in some builds and
        `extra_headers` in others).
        """
        headers = {"Authorization": f"Bearer {self.api_key}"}
        target = self._ws_target()
        try:
            return websockets.connect(
                target,
                max_size=self.ws_max_size_mb * 1024 * 1024,
                additional_headers=headers,
                open_timeout=self.ws_open_timeout,
            )
        except TypeError:
            return websockets.connect(
                target,
                max_size=self.ws_max_size_mb * 1024 * 1024,
                extra_headers=headers,
                open_timeout=self.ws_open_timeout,
            )

    async def inference(
        self,
        workflow: dict[str, Any],
        job_id: Optional[str] = None,
        use_snapshot: bool = True,
        timeout: float = 1800.0,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream TaskEvents from the Beam app over the dialect's websocket.

        Same loop as ``BeamEngine.inference``: fetcher + queue, 2 s poll so a
        cancel is observed during a stall, and the abort registered so the
        websocket actually closes rather than being left to the caller's timeout.
        """
        _ = use_snapshot
        logger.info(
            "beam_dialect_inference_start",
            provider_id=self.provider_id,
            job_id=job_id,
            dialect=self.ws_path,
        )
        yield {"event": "started", "job_id": job_id, "provider_id": self.provider_id}

        timeout = clamp_timeout(timeout, default=1800.0)
        queue: asyncio.Queue = asyncio.Queue()

        async def _fetcher() -> None:
            try:
                ws_ctx = self._connect(timeout)
                async with ws_ctx as ws:
                    await ws.send(json.dumps(self._payload(workflow)))
                    async for message in ws:
                        await queue.put(message)
                    await queue.put(None)
            except Exception as exc:
                await queue.put(exc)

        task = asyncio.create_task(_fetcher())
        self.register_abort(job_id, task.cancel)
        try:
            async with asyncio.timeout(timeout):
                while True:
                    if job_id and job_id in self._cancelled_jobs:
                        self._cancelled_jobs.discard(job_id)
                        yield {"event": "cancelled", "job_id": job_id, "message": "Job cancelled"}
                        return
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=2.0)
                    except asyncio.TimeoutError:
                        continue
                    if item is None:
                        break
                    if isinstance(item, Exception):
                        raise item

                    payload = item.decode("utf-8") if isinstance(item, bytes) else item
                    try:
                        event = json.loads(payload)
                    except (json.JSONDecodeError, TypeError):
                        continue
                    if not isinstance(event, dict):
                        continue
                    event.setdefault("job_id", job_id)
                    yield event
                    if event.get("event") in TERMINAL_EVENTS:
                        return
        except asyncio.TimeoutError:
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"Beam {self.ws_path.lstrip('/')} timed out after {int(timeout)}s",
                "retryable": True,
            }
        except asyncio.CancelledError:
            raise
        except EngineAuthError:
            raise
        except Exception as exc:
            if is_auth_error(exc):
                raise
            text = f"{type(exc).__name__}: {exc}".lower()
            if "unauthorized" in text or "401" in text or "403" in text:
                raise EngineAuthError(f"Beam {self.ws_path} rejected credentials: {exc}") from exc
            logger.warning(
                "beam_dialect_inference_failed",
                provider_id=self.provider_id,
                job_id=job_id,
                dialect=self.ws_path,
                error=str(exc),
            )
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"Beam {self.ws_path.lstrip('/')} stream error: {exc}",
                "retryable": True,
            }
        finally:
            self.register_abort(job_id, None)
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

    # ------------------------------------------------------------------
    # Model lifecycle. A hosted LLM/TTS endpoint has no model tree, so these
    # answer honestly instead of pretending to manage files on the app's volume.
    # ------------------------------------------------------------------
    manages_model_files: bool = False

    async def list_models(self, directory: str) -> list[dict[str, Any]]:
        """No model tree: the container owns its weights, not the backend."""
        return []

    async def get_file_stream(self, path: str) -> AsyncIterator[bytes]:
        """Beam hosts no object storage for these dialects."""
        raise NotImplementedError(
            f"{type(self).__name__} has no file storage; generated audio is "
            "delivered in the `completed` event's outputs"
        )

    async def delete_file(self, path: str) -> bool:
        return False

    async def check_health(self) -> dict[str, Any]:
        """Probe the deployment that serves this dialect.

        The original reason this reported config only was that a *websocket*
        dial is a bad health probe — it either blocks for the open timeout or
        gets scored as a failure on a healthy provider. That reason no longer
        applies, because `/llm` and `/tts` are `@asgi` deployments with a plain
        `GET /health` on the same host (`deployables/beam/llm_tts_app.py`).

        Which matters, because the config-only version was the reason
        `beam_llm` and `beam_tts` looked fine while dialling paths nothing
        served: `check_health` returned `healthy` for a deployment that did not
        exist, so the load balancer kept dispatching paid jobs to a provider
        that 404'd every one.
        """
        result = await self._probe_deployment()
        result.setdefault("provider_id", self.provider_id)
        result.setdefault("engine", type(self).__name__)
        result.setdefault("gpu_url_configured", bool(self.gpu_url))
        return result

    async def _probe_deployment(self) -> dict[str, Any]:
        """GET `{gpu_url}/health` — the deployment that serves this dialect.

        The `/llm` and `/tts` sockets are on the same `@asgi` deployment as a
        plain `GET /health`, so reachability is a cheap round trip and there is
        no excuse for answering from config alone.

        Absolute URL on `get_http_client()`, which is how every other Beam REST
        call here is made: `BeamEngine.get_http_client` builds a client with no
        `base_url` and callers pass `f"{self.storage_url}/..."`.
        """
        if not self.gpu_url:
            return {
                "status": "rejected",
                "healthy": False,
                "probed": False,
                "error": f"{self.ws_path} provider has no gpu_url",
            }
        url = f"{self.gpu_url.rstrip('/')}/health"
        try:
            client = self.get_http_client()
            resp = await client.get(url, timeout=float(self.ws_open_timeout))
        except Exception as exc:
            return {
                "status": "unhealthy",
                "healthy": False,
                "probed": True,
                "error": f"{type(exc).__name__}: {exc}",
                # A transport failure is worth a retry; a 4xx from the
                # deployment means the credentials are wrong and it is not.
                "retryable": not is_auth_error(exc),
            }
        if resp.status_code == 200:
            body = resp.json() if resp.content else {}
            return {
                "status": "healthy",
                "healthy": True,
                "probed": True,
                "check": "deployment_health",
                "topology": body if isinstance(body, dict) else None,
            }
        if resp.status_code in (401, 403):
            return {
                "status": "unauthorized",
                "healthy": False,
                "probed": True,
                "retryable": False,
                "error": f"{self.ws_path} deployment rejected the credentials (HTTP {resp.status_code})",
            }
        return {
            "status": "unhealthy",
            "healthy": False,
            "probed": True,
            "retryable": resp.status_code >= 500,
            "error": f"{self.ws_path} deployment /health returned HTTP {resp.status_code}",
        }

    async def setup_models(self) -> bool:
        """Nothing to initialise: the container owns its weights."""
        return True

    async def get_object_info(self) -> Dict[str, Any]:
        return {"object_info": {}}

    async def get_storage_stats(self) -> Dict[str, Any]:
        return {"provider_id": self.provider_id, "total": 0, "by_directory": {}}

    async def upload_file(self, filename: str, content_base64: str, directory: str = "") -> bool:
        """No shared volume to write into for a hosted LLM/TTS endpoint."""
        return False

    async def get_info(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "type": "beam",
            "category": "llm" if self.ws_path.startswith("/llm") else "tts",
            "engine": type(self).__name__,
            "gpu_type": self.gpu_type,
            "gpu_url_configured": bool(self.gpu_url),
        }


class BeamLLMEngine(_BeamLLMEngineBase):
    """Beam serverless LLM (a llama.cpp or vLLM endpoint behind the handler)."""

    ws_path = "/llm"
    # `tools` must ride along: every LLM dispatch puts tools in the workflow
    # payload, and the Beam app forwards them upstream (llama.cpp emits
    # tool_calls it already parses). Without this, agentic turns routed to
    # beam_llm silently degrade to plain prose (2026-12-10 B-31).
    request_fields = ("messages", "tools")
    manages_model_files = True
    _MODEL_DIRS = ("models",)

    def _http_url(self, path: str) -> str:
        base = (self.gpu_url or "").rstrip("/")
        return f"{base}/{path.lstrip('/')}"

    async def list_models(self, directory: str = "") -> list[dict[str, Any]]:
        if not self.gpu_url:
            return []
        client = self.get_http_client()
        resp = await client.post(self._http_url("/list-models"), json={"directory": directory}, timeout=15.0)
        if resp.status_code in (401, 403):
            raise EngineAuthError(
                f"Beam LLM rejected credentials for /list-models: HTTP {resp.status_code}",
                status_code=resp.status_code,
            )
        if resp.status_code != 200:
            raise RuntimeError(f"Beam LLM /list-models failed: HTTP {resp.status_code} {resp.text[:200]}")
        data = resp.json()
        return data if isinstance(data, list) else []

    async def download_file(
        self,
        download_url: str,
        storage_path: str,
        token: Optional[str] = None,
        timeout: float = 3600.0,
        preview_url: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        client = self.get_http_client()
        resp = await client.post(
            self._http_url("/download-model"),
            json={
                "url": download_url,
                "path": storage_path,
                "token": token,
                "preview_url": preview_url,
                "metadata": metadata,
            },
            timeout=timeout,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Beam LLM download failed: HTTP {resp.status_code} {resp.text}")
        return resp.json()

    async def validate_models(self, directories: list[str], delete_invalid: bool = False) -> Dict[str, Any]:
        client = self.get_http_client()
        resp = await client.post(
            self._http_url("/validate-models"),
            json={"directory": directories, "delete_invalid": delete_invalid},
            # 600, matching the Modal engines and the Modal app's own
            # VALIDATE_TIMEOUT. The sweep stats every model in every directory;
            # a 60s budget abandoned it and reported a validation failure for a
            # scan that was still running.
            timeout=600.0,
        )
        if resp.status_code in (401, 403):
            raise EngineAuthError(
                f"Beam LLM rejected credentials for /validate-models: HTTP {resp.status_code}",
                status_code=resp.status_code,
            )
        if resp.status_code != 200:
            raise RuntimeError(f"Beam LLM /validate-models failed: HTTP {resp.status_code} {resp.text[:200]}")
        # Normalized to the totals contract reconciliation reads, like the Modal
        # and Direct engines. Returning the raw body let a payload without
        # top-level totals read as "0 invalid" — a clean sweep over a corrupt tree.
        return normalize_validation_result(resp.json(), directories)

    async def validate_all_models(
        self, directories: Optional[list[str]] = None, delete_invalid: bool = False
    ) -> Dict[str, Any]:
        # Beam stores its LLM tree directly under MODELS_ROOT, so the whole-tree
        # sweep is the root itself ("" — the same key `/list-models` uses). The
        # generic reconciler calls this with the IMAGE model directories, none
        # of which exist here.
        return await self.validate_models(directories or [""], delete_invalid)

    async def delete_file(self, path: str) -> bool:
        try:
            client = self.get_http_client()
            resp = await client.post(self._http_url("/delete-model"), json={"path": path}, timeout=10.0)
            # Read the envelope, like the Beam image engine and the remote-agent
            # mixin: the handler answers 200 with `status: success`. Reading only
            # the status line drifts from both as soon as an error is reported in
            # the body.
            return _beam_envelope_ok(resp)
        except Exception:
            return False

    async def evaluate_decisions(
        self,
        model_id: str,
        context_text: str,
        questions: Any,
        timeout: float = 30.0,
    ) -> Dict[str, Any]:
        client = self.get_http_client()
        resp = await client.post(
            self._http_url("/v1/decisions"),
            json={"model": model_id, "context": context_text, "questions": questions},
            timeout=timeout,
        )
        if resp.status_code == 200:
            return resp.json()
        raise RuntimeError(f"Beam evaluate_decisions failed: HTTP {resp.status_code} {resp.text}")


class BeamTTSEngine(_BeamLLMEngineBase):
    """Beam serverless speech synthesis."""

    ws_path = "/tts"
    # Speech is a flat request rather than a ComfyUI graph, so this engine reads
    # the graph the app builds and sends the extracted text — see
    # `_tts_request_from_workflow`.
    request_fields = ()
    wants_tts_request = True

    async def list_voices(self) -> list[dict[str, Any]]:
        """Query the Beam TTS deployment's /v1/voices endpoint."""
        if not self.gpu_url:
            return []
        try:
            client = self.get_http_client()
            resp = await client.get(f"{self.gpu_url.rstrip('/')}/v1/voices", timeout=15.0)
            if resp.status_code == 200:
                data = resp.json()
                return data.get("voices", []) if isinstance(data, dict) else []
            return []
        except Exception as exc:
            logger.warning("beam_tts_list_voices_failed", provider_id=self.provider_id, error=str(exc))
            return []


class RemoteLLMEngine(RemoteAgentFileMixin, OpenAICompatLLMEngine):
    """The self-hosted TNHFantasy LLM container.

    Speaks the OpenAI protocol — that is why the container is deployable
    anywhere and fronted by llama.cpp or vLLM — so this is
    ``OpenAICompatLLMEngine`` with a different credential envelope rather than a
    second HTTP client. The URL and token are read from the remote_agent config
    keys so a provider row written for the image agent sidecar points at the
    same container with no renaming.

    The mixin is the parity half. The sidecar serves the model-file routes in
    ``llm`` mode exactly as it does in ``model`` mode, so before this class
    mixed it in a ``remote_llm`` provider could generate and nothing else — no
    listing, no download, no validation, no setup, ``manages_model_files`` False —
    while ``modal_llm`` owned a models volume and overrode thirteen methods.
    That was never a sidecar gap, only an engine one.
    """

    #: The one models tree a vLLM/llama.cpp worker has, mirroring
    #: ``ModalLlamaCPPEngine._MODEL_DIRS`` exactly.
    #:
    #: This is the last piece of behavioural parity. Without it, a `remote_llm`
    #: provider answered the generic reconciler's six image directories against
    #: a plain weights root — so `get_storage_stats` reported five empty
    #: directories and `validate_models` hashed a tree that does not exist.
    #: `modal_llm` has narrowed to `("models",)` all along, which is what this
    #: matches.
    _MODEL_DIRS = ("models",)

    #: The mixin reports which storage root a provider resolved. The engine does
    #: not own a models tree the way `modal_llm` does — the weights belong to
    #: whatever `LLM_UPSTREAM_BASE` points at — but it CAN list, download into,
    #: validate and delete from the agent's root, which is what parity means.
    worker_mode = "llm"

    def __init__(
        self,
        provider_id: str,
        agent_url: str,
        agent_token: str,
        default_model: str = "default",
        default_rp_model: str = "rp",
        default_util_model: str = "util",
        **kwargs: Any,
    ) -> None:
        self.agent_url = (agent_url or "").strip().rstrip("/")
        self.agent_token = (agent_token or "").strip()
        base_url = self.agent_url
        if base_url and not base_url.endswith("/v1"):
            base_url = f"{base_url}/v1"
        super().__init__(
            provider_id=provider_id,
            base_url=base_url,
            api_key=self.agent_token,
            default_model=default_model,
            **kwargs,
        )
        # The two-model router's per-kind defaults. Kept on the engine rather
        # than resolved at dispatch so a provider can pin `util` to a smaller
        # quantisation without touching the router's table.
        self.default_rp_model = default_rp_model or "rp"
        self.default_util_model = default_util_model or "util"

    def _headers(self) -> Dict[str, str]:
        """The service token, in the header the container validates.

        Bearer rather than a bespoke ``X-Service-Token`` because
        ``remote_agent/provider_core`` already validates
        ``Authorization: Bearer`` — a second scheme would need the container
        changed for no gain.

        Unused: `OpenAICompatLLMEngine.get_http_client` builds its own headers
        from `self.api_key`, which `__init__` sets to the same agent token, so
        the two agree. Kept because the mixin's `get_agent_client` needs exactly
        this shape and inheriting it is less surprising than not having it.
        """
        return {
            "Content-Type": "application/json",
            SERVICE_TOKEN_HEADER: f"Bearer {self.api_key}",
        }

    async def close(self) -> None:
        """Close both HTTP clients this engine owns.

        Unlike `RemoteTTSEngine`, which aliases `get_http_client` onto the
        mixin's client and therefore only ever has one, this engine genuinely
        holds two: `_http` for `/v1/chat/completions` (built by
        `OpenAICompatLLMEngine`) and `_agent_http` for the mixin's file routes.
        They are separate attributes precisely because their base URLs differ
        (`agent_url` vs `agent_url + "/v1"`). Closing only the first leaks the
        second's connection pool for the lifetime of the engine.
        """
        for attr in ("_http", "_agent_http"):
            client = getattr(self, attr, None)
            if client is None:
                continue
            setattr(self, attr, None)
            if client.is_closed:
                continue
            try:
                await client.aclose()
            except Exception as exc:
                # Teardown must never fail a job finalisation path.
                logger.warning(
                    "remote_llm_client_close_failed",
                    provider_id=self.provider_id,
                    attribute=attr,
                    error=str(exc),
                )

    async def evaluate_decisions(
        self,
        model_id: str,
        context_text: str,
        questions: Any,
        timeout: float = 30.0,
    ) -> Dict[str, Any]:
        """Dispatch to the remote agent's `/v1/decisions` on CPU/RAM.

        Parity with `ModalLlamaCPPEngine` and `BeamLLMEngine`: every LLM
        engine exposes this so `decision_service`'s `hasattr` gate is
        meaningful on every transport, not just Modal and Beam. The remote
        agent already serves the endpoint (`remote_agent/server.py`); this
        just routes through the agent-scoped client.
        """
        client = self.get_agent_client()
        resp = await client.post(
            "/v1/decisions",
            json={"model": model_id, "context": context_text, "questions": questions},
            timeout=timeout,
        )
        if resp.status_code == 200:
            return resp.json()
        raise RuntimeError(f"Remote evaluate_decisions failed: HTTP {resp.status_code} {resp.text}")


def _tts_request_from_workflow(workflow: dict) -> dict:
    """Extract a TTS request from either workflow shape.

    The app builds ONE shape — a ComfyUI graph with the text buried at
    `prompt["<node>"]["inputs"]` — because `build_voice_speak_workflow` is shared
    with the ComfyUI-based TTS engines. The engines that speak a plain HTTP
    protocol (`remote_tts`, `beam_tts`) must read the same document, not a
    hypothetical flat one.

    Reading `workflow["text"]` instead made those two transports refuse every
    real narration with "TTS request carried no text", after the job had already
    been routed and paid for. Both shapes are accepted here so a caller that
    does have a flat workflow still works.
    """
    text = (workflow or {}).get("text")
    voice = (workflow or {}).get("voice")
    language = (workflow or {}).get("language")

    prompt = (workflow or {}).get("prompt")
    if isinstance(prompt, dict):
        for node in prompt.values():
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs") or {}
            if not isinstance(inputs, dict):
                continue
            text = text or inputs.get("text")
            voice = voice or inputs.get("voice") or inputs.get("speaker")
            language = language or inputs.get("language")

    # CRIT-2: voice-design graphs link `voice` to another node, so the
    # value is a [node_id, slot] list, and `.strip()` on it raised
    # AttributeError. Flat transports cannot speak design graphs; fail
    # legibly instead. Non-string text/language degrade to empty/None.
    # Restored 2026-12-14 (audit B-7).
    voice_value = voice if isinstance(voice, str) else None
    if isinstance(voice, (list, tuple)):
        from core.exceptions import ValidationError

        raise ValidationError(
            "This TTS transport cannot render a voice-design graph; "
            "route voice-design jobs to a graph-capable engine (Modal TTS)."
        )
    return {
        "text": (text.strip() if isinstance(text, str) else ""),
        "voice": (voice_value.strip() or None) if voice_value else None,
        "language": (language.strip() or None) if isinstance(language, str) else None,
    }


class RemoteTTSEngine(RemoteAgentFileMixin, InProcessEngine):
    """The self-hosted TNHFantasy TTS container.

    A synthesis request is not a progress stream: it is a POST whose useful
    signal is the clip that comes back, so this engine yields exactly the three
    events a caller can act on — ``started``, ``completed`` with the stored
    path, or ``failed`` — rather than relaying frame-by-frame progress that
    would have to be invented somewhere in the container.

    The clip is fetched through ``get_file_stream`` on the same
    ``remote_agent`` HTTP shape the image agent path uses, so file addressing and
    the service-token auth are identical across both.

    The mixin is why this class is now much smaller than it was: it owned a
    private HTTP client and its own copies of ``list_models``, ``upload_file``,
    ``delete_file``, ``get_file_stream``, ``setup_models``, ``check_health``,
    ``get_object_info`` and ``get_storage_stats`` — the same eight methods the
    agent protocol defines, differing from ``DirectComfyEngine``'s copies only by
    which URL they were built on. One implementation now serves all three remote
    engines, and ``remote_tts`` gained `validate_models` and `download_file` it
    never had.
    """

    #: No models tree at all, which is what ``ModalTTSEngine.list_models``
    #: encodes by returning ``[]`` unconditionally. An empty tuple makes the
    #: mixin's `_directory_allowed` false for every directory and its
    #: `list_models` answer ``[]``, so the two engines agree without a second
    #: override. TTS voices are selected inside the TTS app, not from storage.
    _MODEL_DIRS = ()

    async def setup_models(self) -> bool:
        """False, and on purpose — this is what makes it 1-to-1 with `modal_tts`.

        `_SUPPORTS_SETUP` means "owns storage needing initialisation", and neither
        TTS engine does: a TTS worker's root holds audio clips, written on demand
        by `/synthesize`, and `MODEL_DIRECTORIES` is a ComfyUI concept
        (checkpoints, loras, vae, controlnet, unet, clip). `ModalTTSEngine`
        inherits the base's `False`; this engine overrides the mixin's `/setup`
        call to match, rather than claiming a setup it has nothing to do.

        `remote_llm` keeps the mixin's real setup, because an LLM worker's root
        really does hold weights that need a directory to exist first — which is
        what `modal_llm` does and why that pair matches.
        """
        return False

    #: The mixin supplies `manages_model_files: True`; this engine sets it back
    #: to False, deliberately, to stay 1-to-1 with `modal_tts`.
    #:
    #: "Model files" is a ComfyUI concept — `MODEL_DIRECTORIES` is
    #: checkpoints/loras/vae/controlnet/unet/clip — and a TTS worker's storage
    #: root holds audio clips, not any of those. Leaving it True would make
    #: `get_storage_stats` walk six ComfyUI directories against a root that has
    #: none of them and report five zeros, which is the base class's own
    #: "engines that do not manage model files" empty-payload path suppressed by
    #: one wrong flag.
    #:
    #: The file *surface* — list, upload, stream, delete, setup — is still the
    #: mixin's, and that is the parity that matters.
    manages_model_files: bool = False
    worker_mode = "tts"
    #: Discovery reconcile is a model-reconciliation concept, not a storage one.
    #: A TTS worker has no model tree to reconcile a ComfyUI rig against, so it
    #: stays off — `manages_model_files` is about *storage*, this is about
    #: *reconciliation*, and conflating them was what made the distinction easy
    #: to miss.
    supports_discovery_reconcile: bool = False

    def __init__(
        self,
        provider_id: str,
        agent_url: str,
        agent_token: str,
        default_voice: str = "",
        timeout: float = 1800.0,
    ) -> None:
        super().__init__(provider_id)
        self.agent_url = (agent_url or "").strip().rstrip("/")
        self.agent_token = (agent_token or "").strip()
        self.default_voice = default_voice or os.getenv("TTS_DEFAULT_VOICE", "")
        self.timeout = float(timeout)
        self._http: Optional[httpx.AsyncClient] = None

    # ------------------------------------------------------------------
    # HTTP client, the same shape DirectComfyEngine uses for its agent.
    # ------------------------------------------------------------------
    def get_http_client(self) -> httpx.AsyncClient:
        """The agent client, shared with the mixin's file routes.

        One client, not two. This engine used to build its own with the same
        base URL and the same bearer header the mixin uses, which meant an
        inference call and a `get_file_stream` call could hold separate
        connections to the same container — and that the timeout for one was
        `self.timeout` while the other was the mixin's fixed 600s.
        """
        return self.get_agent_client()

    async def close(self) -> None:
        # The mixin's client is the one in use, so that is the one to close.
        client = getattr(self, "_agent_http", None)
        self._agent_http = None
        if client is not None and not client.is_closed:
            try:
                await client.aclose()
            except Exception as exc:
                # Teardown must never fail a job finalisation path.
                logger.warning(
                    "remote_tts_client_close_failed",
                    provider_id=self.provider_id,
                    error=str(exc),
                )

    def _auth_failure(self, exc: Exception) -> Optional[dict[str, Any]]:
        """An auth failure, or None when `exc` is not one."""
        if not is_auth_error(exc):
            return None
        return {
            "event": "failed",
            "job_id": None,
            "message": f"TTS container rejected the service token: {exc}",
            "retryable": False,
        }

    # ------------------------------------------------------------------
    # The engine contract.
    # ------------------------------------------------------------------
    async def inference(
        self,
        workflow: dict[str, Any],
        job_id: Optional[str] = None,
        use_snapshot: bool = True,
        timeout: float = 1800.0,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        """Synthesise speech on the self-hosted container.

        The request carries the text, the voice and any sampling knobs the
        workflow dict happens to have. The response is a small JSON descriptor,
        not the audio itself — the clip is retrieved through get_file_stream, so
        the size cap that governs every other download governs it too.
        """
        _ = use_snapshot
        yield {"event": "started", "job_id": job_id, "provider_id": self.provider_id}

        if job_id and job_id in self._cancelled_jobs:
            self._cancelled_jobs.discard(job_id)
            yield {"event": "cancelled", "job_id": job_id, "message": "Job cancelled"}
            return

        request = _tts_request_from_workflow(workflow)
        text = request["text"]
        voice = request["voice"] or self.default_voice
        language = request["language"]
        if not text:
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": (
                    "TTS request carried no text; the workflow must put it in "
                    "`prompt[<node>][inputs][text]` or at the top level"
                ),
                "retryable": False,
            }
            return

        payload: Dict[str, Any] = {"text": text}
        if voice:
            payload["voice"] = voice
        if language:
            payload["language"] = language
        for field in ("speed", "format", "sample_rate"):
            if workflow.get(field) is not None:
                payload[field] = workflow[field]

        timeout = clamp_timeout(timeout or self.timeout, default=1800.0)
        # A `/synthesize` call can run for minutes. Without an abort registered,
        # `cancel_job` only set a flag nothing read until *after* the response
        # arrived — so a user cancel reported success while the container
        # finished the clip and billed it, and the job then finalised as
        # completed. The POST runs as a task whose `cancel` is the job's abort.
        synth_task: Optional[asyncio.Task] = None
        try:
            client = self.get_http_client()
            synth_task = asyncio.create_task(client.post("/synthesize", json=payload, timeout=timeout))
            self.register_abort(job_id, synth_task.cancel)
            try:
                response = await synth_task
            except asyncio.CancelledError:
                if job_id and job_id in self._cancelled_jobs:
                    self._cancelled_jobs.discard(job_id)
                    yield {"event": "cancelled", "job_id": job_id, "message": "Job cancelled by user"}
                    return
                raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            auth = self._auth_failure(exc)
            if auth is not None:
                yield {**auth, "job_id": job_id}
                return
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"TTS container request failed: {type(exc).__name__}: {exc}",
                "retryable": True,
            }
            return
        finally:
            self.register_abort(job_id, None)
            # A caller that closes this generator (run_inference's `aclosing`)
            # before the first yield gets GeneratorExit out of `await
            # synth_task`; without this the POST keeps running on the container
            # and bills a clip nobody will collect.
            if synth_task is not None and not synth_task.done():
                synth_task.cancel()
                # Cancel AND reap, like every sibling engine. A bare `cancel()`
                # leaves the httpx POST to tear down at GC time, and if it had
                # already raised, the exception is never retrieved.
                try:
                    await synth_task
                except asyncio.CancelledError:
                    # Either the inner POST was cancelled (the expected case) or
                    # this generator is being cancelled as it closes; both mean
                    # "stop", and the original cancellation keeps propagating.
                    pass
                except Exception as exc:
                    # A failed POST is exactly the swallowed failure this series
                    # is removing; the user already left, so debug is enough.
                    logger.debug(
                        "tts_synthesize_drain_failed",
                        job_id=job_id,
                        error=str(exc),
                    )

        if job_id and job_id in self._cancelled_jobs:
            # A cancel that arrived after the response did: the clip exists but
            # the user does not want it, so do not report a completed job.
            self._cancelled_jobs.discard(job_id)
            yield {"event": "cancelled", "job_id": job_id, "message": "Job cancelled by user"}
            return

        if response.status_code != 200:
            if response.status_code in (401, 403):
                yield {
                    "event": "failed",
                    "job_id": job_id,
                    "message": f"TTS container rejected the service token ({response.status_code})",
                    "retryable": False,
                }
                return
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"TTS container returned {response.status_code}: "
                f"{response.text[:200] if response.text else ''}",
                "retryable": False,
            }
            return

        try:
            body = response.json()
        except (ValueError, TypeError) as exc:
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": f"TTS container returned a non-JSON response: {exc}",
                "retryable": False,
            }
            return

        # The container answers in the agent's canonical envelope:
        # `{"status": "success", "message": ..., "result": {...}}`. Reading the
        # top level alone finds nothing and turns a synthesised clip into
        # "no file path" — the failure this fallback used to hit end to end.
        payload = body.get("result") if isinstance(body.get("result"), dict) else body
        path = payload.get("path") or payload.get("storage_path") or payload.get("filename")
        filename = payload.get("filename")
        duration = payload.get("duration")
        if not path:
            # A 200 with no address is a success that cannot be fetched, which
            # is worse than a failure: the caller would persist a job with
            # nothing to download. Reported as one rather than as a green job.
            yield {
                "event": "failed",
                "job_id": job_id,
                "message": "TTS container returned no file path for the clip",
                "retryable": True,
            }
            return

        yield {
            "event": "completed",
            "job_id": job_id,
            "outputs": [
                {
                    "filename": filename or path,
                    "path": path,
                    "type": "audio",
                    "duration": duration,
                    # The container echoes its own voice back when it substituted a
                    # default, which is what the UI should show rather than the
                    # request's.
                    "voice": payload.get("voice") or voice,
                }
            ],
        }

    async def get_file_stream(self, path: str) -> AsyncIterator[bytes]:
        """Fetch a synthesised clip from the container.

        Bounded by the shared read cap, so a path that resolves to something
        enormous is refused rather than streamed into the caller — the same
        ceiling the ComfyUI `/view` and agent branches enforce.
        """
        import urllib.parse

        cap = get_file_size_cap()
        client = self.get_http_client()
        url = f"/get-file/{urllib.parse.quote(path, safe='/')}"
        async with client.stream("GET", url, timeout=120.0) as response:
            if response.status_code == 404:
                raise FileNotFoundError(f"TTS container has no file at {path}")
            if response.status_code != 200:
                raise RuntimeError(f"TTS container /get-file returned {response.status_code} for {path}")
            declared = response.headers.get("content-length")
            if cap and declared and declared.isdigit() and int(declared) > cap:
                raise FileTooLargeError(path, size=int(declared), cap=cap)

            total = 0
            async for chunk in response.aiter_bytes(65536):
                total += len(chunk)
                if cap and total > cap:
                    raise FileTooLargeError(path, size=total, cap=cap)
                yield chunk

    async def delete_file(self, path: str) -> bool:
        """Delete a clip. `True` means the path is gone afterwards.

        `POST /delete-file` with a JSON body — the protocol the agent already
        defines for every other artefact — rather than a path-shaped URL: a path
        in the URL has to be re-encoded, and the agent's own containment check
        (`_data_path`) is what makes a body path safe.
        """
        if not path:
            return False
        client = self.get_http_client()
        try:
            response = await client.post("/delete-file", json={"path": path}, timeout=30.0)
            if response.status_code >= 400:
                # 404 means the clip is already gone, which is success for a
                # delete. Anything else is a real failure and must not read as
                # one — a false True here is how a caller ends up believing a
                # file it still has is gone.
                if response.status_code == 404:
                    return True
                logger.warning(
                    "remote_tts_delete_rejected",
                    provider_id=self.provider_id,
                    path=path,
                    status=response.status_code,
                )
                return False
            return True
        except Exception as exc:
            logger.warning(
                "remote_tts_delete_failed",
                provider_id=self.provider_id,
                path=path,
                error=str(exc),
            )
            return False

    async def list_models(self, directory: str = "voices") -> list[dict[str, Any]]:
        """The container's voice catalogue.

        A hosted TTS service cannot enumerate its voices over the API, so an
        empty answer means "ask the container" — reported as an empty list the
        voice picker renders as its default rather than as an error the user has
        to dismiss.
        """
        return []

    async def list_voices(self) -> list[dict[str, Any]]:
        """Query the container's /v1/voices endpoint for available voices."""
        if not self.agent_url:
            return []
        try:
            client = self.get_http_client()
            resp = await client.get("/v1/voices", timeout=15.0)
            if resp.status_code == 200:
                data = resp.json()
                return data.get("voices", []) if isinstance(data, dict) else []
            return []
        except Exception as exc:
            logger.warning("remote_tts_list_voices_failed", provider_id=self.provider_id, error=str(exc))
            return []

    async def check_health(self) -> dict[str, Any]:
        """Config validity first, then a real round trip.

        No round trip before the config check, because a misconfigured container
        would read unhealthy-and-unreachable, and the dispatch-time failure streak
        would take it out of rotation over a missing URL rather than a cold one.

        This is the mixin's `check_health` (a real `/health` probe) wrapped, not
        a replacement for it — the standalone "config validity" dict this engine
        used to return satisfied neither the load balancer nor the provider page.
        """
        if not (self.agent_url and self.agent_token):
            return {
                "status": "unhealthy",
                "ready": False,
                "provider_id": self.provider_id,
                "engine": "RemoteTTSEngine",
                "url_configured": bool(self.agent_url),
                "token_configured": bool(self.agent_token),
                "error": "Remote agent URL or token not configured",
            }
        return await super().check_health()


__all__ = [
    "BeamLLMEngine",
    "BeamTTSEngine",
    "RemoteLLMEngine",
    "RemoteTTSEngine",
    "LLM_DEFAULT_PORT",
    "TTS_DEFAULT_PORT",
]
