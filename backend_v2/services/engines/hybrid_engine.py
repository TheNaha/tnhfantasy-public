"""
In-process execution engine for self-hosted Hybrid workers.

A hybrid worker runs ComfyUI (Image/TTS), the storage agent sidecar, and
llama-server (LLM) concurrently on a single GPU node (e.g. Google Colab Pro,
a local multi-modal GPU rig, or a dedicated instance).

Key Architectural Pillars:
1. Unified Node Identity: Single provider entry in the backend routing to
   ComfyUI (:8188), Agent (:8001), and LLM (:8003).
2. Hardware Capability Marker & Concurrency Policy:
   - "exclusive": Mutual exclusion lock on GPU tasks. ComfyUI yields VRAM
     via its /free endpoint after generation before LLM executes (ideal for
     L4 24GB / T4 16GB).
   - "semi_concurrent": Concurrent RP chat and ComfyUI, with mutual exclusion
     for secondary models (ideal for A100 40GB).
   - "concurrent": Full unconstrained parallel execution (ideal for A100 80GB).
   - "auto": Auto-detects policy from the worker's reported VRAM via /info.
3. Dual-Modality Dispatch: Transparently routes image graph workflows to
   DirectComfyEngine and chat completion requests to RemoteLLMEngine.
"""

from __future__ import annotations

import asyncio
import os
import time
import urllib.parse
from typing import Any, AsyncIterator, Dict, List, Optional

from infrastructure.logging import get_logger
from services.engines.base import InProcessEngine
from services.engines.direct_comfy_engine import DirectComfyEngine
from services.engines.worker_transport_engines import RemoteLLMEngine

logger = get_logger("hybrid_engine")


class HybridRemoteEngine(InProcessEngine):
    """Unified engine coordinating ComfyUI, Agent Storage, LLM, and TTS on a single node."""

    worker_mode = "hybrid"
    manages_model_files = True
    supports_discovery_reconcile = True

    def __init__(
        self,
        provider_id: str,
        base_url: str = "http://localhost",
        agent_token: str = "",
        comfy_url: Optional[str] = None,
        agent_url: Optional[str] = None,
        llm_url: Optional[str] = None,
        comfy_port: int = 8188,
        agent_port: int = 8001,
        llm_port: int = 8003,
        tts_port: Optional[int] = None,
        concurrency_policy: str = "auto",
        hf_token: Optional[str] = None,
        civitai_token: Optional[str] = None,
        default_model: str = "default",
        default_rp_model: str = "rp",
        default_util_model: str = "util",
        **kwargs: Any,
    ) -> None:
        super().__init__(provider_id)
        self.base_url = (base_url or "").strip().rstrip("/")
        self.agent_token = (agent_token or "").strip()
        self.concurrency_policy = (concurrency_policy or "auto").strip().lower()
        self.hf_token = hf_token or os.getenv("HF_TOKEN", "")
        self.civitai_token = civitai_token or os.getenv("CIVITAI_TOKEN", "")

        # Resolve endpoint URLs
        parsed = urllib.parse.urlparse(self.base_url)
        scheme = parsed.scheme or "http"
        host = parsed.hostname or self.base_url.replace("http://", "").replace("https://", "").split(":")[0]

        self.comfy_port = comfy_port
        self.agent_port = agent_port
        self.llm_port = llm_port
        self.tts_port = tts_port or agent_port

        self.comfy_url = (comfy_url or f"{scheme}://{host}:{comfy_port}").rstrip("/")
        self.agent_url = (agent_url or f"{scheme}://{host}:{agent_port}").rstrip("/")
        self.llm_url = (llm_url or f"{scheme}://{host}:{llm_port}").rstrip("/")
        self.tts_url = f"{scheme}://{host}:{tts_port}".rstrip("/") if tts_port and tts_port != 8004 else self.agent_url

        # Child delegate engines
        self.image_engine = DirectComfyEngine(
            provider_id=f"{provider_id}_image",
            comfy_url=self.comfy_url,
            agent_url=self.agent_url,
            agent_token=self.agent_token,
            hf_token=self.hf_token,
            civitai_token=self.civitai_token,
        )

        # On a unified hybrid worker, the authenticated storage agent on agent_url
        # is the gateway for /v1/chat/completions (proxying internally to loopback llama-server)
        # and manages model file storage. Raw llm_port is not directly reachable or authenticated.
        llm_target_url = self.agent_url
        if llm_url and llm_url.rstrip("/") != f"{scheme}://{host}:{llm_port}".rstrip("/"):
            llm_target_url = llm_url.rstrip("/")

        self.llm_engine = RemoteLLMEngine(
            provider_id=f"{provider_id}_llm",
            agent_url=llm_target_url,
            agent_token=self.agent_token,
            default_model=default_model,
            default_rp_model=default_rp_model,
            default_util_model=default_util_model,
        )

        self.default_model = default_model
        self.default_rp_model = default_rp_model
        self.default_util_model = default_util_model

        # GPU concurrency coordinator
        self._gpu_lock = asyncio.Lock()
        self._resolved_policy: Optional[str] = None
        self._detected_gpu: Optional[Dict[str, Any]] = None
        self._last_workload: Optional[str] = None

    def _is_util_workload(self, workflow: Any) -> bool:
        """Determine if an LLM workload targets the secondary/util model."""
        if not isinstance(workflow, dict):
            return False
        model = workflow.get("model")
        util_candidates = {
            "util",
            getattr(self, "default_util_model", "util"),
            getattr(self.llm_engine, "default_util_model", "util"),
        }
        if model in util_candidates:
            return True
        if isinstance(model, str) and ("util" in model.lower() or "heretic" in model.lower()):
            return True
        if workflow.get("role") == "util":
            return True
        kind = workflow.get("type") or workflow.get("kind")
        if kind:
            try:
                from services.llm_router import ROLE_BY_KIND

                if ROLE_BY_KIND.get(kind) == "util":
                    return True
            except Exception:
                pass
        return False

    @staticmethod
    def _is_tts_workflow(workflow: Dict[str, Any]) -> bool:
        """Determine if a workflow payload is a TTS generation graph."""
        if not isinstance(workflow, dict):
            return False
        # Check for TTS-specific node types from ComfyUI-QwenTTS
        tts_node_types = {"QwenTTSVoiceDesign", "QwenTTSSpeak", "QwenTTSVoiceClone"}
        # ComfyUI prompt graphs have node ID keys mapping to {"class_type": ...}
        if "prompt" in workflow:
            prompt = workflow["prompt"]
            if isinstance(prompt, dict):
                for node in prompt.values():
                    if isinstance(node, dict) and node.get("class_type") in tts_node_types:
                        return True
        # Also check top-level workflow structure
        for val in workflow.values():
            if isinstance(val, dict) and val.get("class_type") in tts_node_types:
                return True
        # Check workflow type field
        if workflow.get("type") == "tts":
            return True
        return False

    # ----------------------------------------------------------------------
    # Hardware Capability Marker & Policy Resolution
    # ----------------------------------------------------------------------

    async def _resolve_policy(self) -> str:
        """Resolve concurrency policy, probing remote worker's GPU if set to auto."""
        if self.concurrency_policy in ("exclusive", "semi_concurrent", "concurrent"):
            return self.concurrency_policy
        if self._resolved_policy is not None:
            return self._resolved_policy

        # Auto-detect from agent /info
        try:
            client = self.image_engine.get_agent_client()
            resp = await client.get("/info", timeout=1.5)
            if resp.status_code == 200:
                data = resp.json() or {}
                gpu = data.get("gpu") or {}
                self._detected_gpu = gpu
                vram_mb = gpu.get("vram_total_mb") or 0
                if vram_mb >= 70000:
                    self._resolved_policy = "concurrent"
                elif vram_mb >= 35000:
                    self._resolved_policy = "semi_concurrent"
                else:
                    self._resolved_policy = "exclusive"
                logger.info(
                    "hybrid_policy_auto_detected",
                    provider_id=self.provider_id,
                    gpu=gpu.get("name"),
                    vram_mb=vram_mb,
                    policy=self._resolved_policy,
                )
                return self._resolved_policy
        except Exception as exc:
            logger.warning(
                "hybrid_policy_auto_detection_failed",
                provider_id=self.provider_id,
                error=str(exc),
            )

        # Conservative fallback: exclusive mode (prevents OOM on budget GPUs like L4/T4)
        self._resolved_policy = "exclusive"
        return self._resolved_policy

    async def _free_comfy_vram(self) -> None:
        """Tell ComfyUI to unload models and free CUDA VRAM cache."""
        try:
            client = self.image_engine.get_http_client()
            await client.post(
                f"{self.comfy_url}/free",
                json={"unload_models": True, "free_memory": True},
                timeout=5.0,
            )
            logger.debug("hybrid_comfy_vram_freed", provider_id=self.provider_id)
        except Exception as exc:
            logger.debug("hybrid_comfy_vram_free_ignored", provider_id=self.provider_id, error=str(exc))

    async def _prepare_agent_vram(
        self,
        workload: str,
        model: Optional[str] = None,
        kv_cache_type: Optional[str] = None,
        context_tokens: Optional[int] = None,
    ) -> bool:
        """Notify remote agent's VRAM Arbiter to prepare GPU memory for workload.

        Returns whether the agent took a lease for this workload. The arbiter's
        contract is "exactly one acquire, exactly one release", and release
        decrements a GLOBAL in-flight counter without checking which workload
        owns it — so a release sent for a job that never acquired frees a lease
        another workload holds. The caller releases only when this is True.
        """
        try:
            client = self.image_engine.get_agent_client()
            payload: Dict[str, Any] = {"workload": workload, "model": model}
            if kv_cache_type:
                payload["kv_cache_type"] = kv_cache_type
            if context_tokens:
                payload["context_tokens"] = context_tokens
            response = await client.post(
                "/vram/prepare",
                json=payload,
                timeout=70.0,
            )
            logger.debug("hybrid_vram_prepare_notified", provider_id=self.provider_id, workload=workload)
            # `lease_acquired` is present on the constrained-GPU responses; the
            # multi-GPU / large-GPU early returns take the lease but omit the
            # key, so a missing field means "acquired".
            try:
                body = response.json()
            except Exception:
                return True
            if isinstance(body, dict):
                return bool(body.get("lease_acquired", True))
            return True
        except Exception as exc:
            logger.debug("hybrid_vram_prepare_ignored", provider_id=self.provider_id, error=str(exc))
            return False

    async def _release_agent_vram(self, workload: str) -> None:
        """Notify remote agent's VRAM Arbiter that workload execution has completed."""
        try:
            client = self.image_engine.get_agent_client()
            await client.post(
                "/vram/release",
                json={"workload": workload},
                timeout=5.0,
            )
            logger.debug("hybrid_vram_release_notified", provider_id=self.provider_id, workload=workload)
        except Exception as exc:
            logger.debug("hybrid_vram_release_ignored", provider_id=self.provider_id, error=str(exc))

    # ----------------------------------------------------------------------
    # Execution & Routing
    # ----------------------------------------------------------------------

    @staticmethod
    def _is_image_workflow(workflow: Dict[str, Any]) -> bool:
        """Determine if a workflow payload is an image generation graph."""
        if not isinstance(workflow, dict):
            return False
        # ComfyUI prompt graphs have node ID keys mapping to {"class_type": ...}
        # or contain "prompt"
        if "prompt" in workflow or "extra_data" in workflow:
            return True
        # If any value is a node dict with 'class_type'
        for val in workflow.values():
            if isinstance(val, dict) and "class_type" in val:
                return True
        return False

    async def _stream_child(
        self,
        child_engine: InProcessEngine,
        workflow: Dict[str, Any],
        job_id: Optional[str],
        use_snapshot: bool,
        timeout: float,
        **kwargs: Any,
    ) -> AsyncIterator[Dict[str, Any]]:
        """Stream from a child engine while tracking `job_id` in its active set."""
        if job_id:
            child_engine._cancelled_jobs.discard(job_id)
            child_engine._active_jobs.add(job_id)
            # A cancel that landed while this engine was resolving the GPU
            # policy or moving VRAM (up to tens of seconds) was stored on
            # `self._cancelled_jobs`, and nothing downstream consulted it: the
            # children had no active job yet, so their own `cancel_job`
            # answered False and the work went on to completion (and to the
            # bill). Now that the child holds the id, hand the flag over.
            if self.is_cancelled(job_id):
                await child_engine.cancel_job(job_id)
        try:
            async for event in child_engine.inference(
                workflow, job_id=job_id, use_snapshot=use_snapshot, timeout=timeout, **kwargs
            ):
                yield event
        finally:
            if job_id:
                child_engine._active_jobs.discard(job_id)
                child_engine._cancelled_jobs.discard(job_id)
                child_engine.register_abort(job_id, None)

    async def inference(
        self,
        workflow: Dict[str, Any],
        job_id: Optional[str] = None,
        use_snapshot: bool = True,
        timeout: float = 3600.0,
        **kwargs: Any,
    ) -> AsyncIterator[Dict[str, Any]]:
        """Dispatch inference to the proper engine under GPU policy coordination."""
        policy = await self._resolve_policy()
        is_tts = self._is_tts_workflow(workflow)
        is_image = not is_tts and self._is_image_workflow(workflow)

        if policy == "exclusive":
            # Strict mutual exclusion for single-GPU budget nodes (e.g. L4, T4)
            async with self._gpu_lock:
                if is_tts:
                    prepared = False
                    if self._last_workload != "tts":
                        prepared = await self._prepare_agent_vram("tts")
                    self._last_workload = "tts"
                    try:
                        async for event in self._stream_child(
                            self.image_engine, workflow, job_id, use_snapshot, timeout, **kwargs
                        ):
                            yield event
                    finally:
                        if prepared:
                            await self._release_agent_vram("tts")
                elif is_image:
                    prepared = False
                    if self._last_workload != "image":
                        prepared = await self._prepare_agent_vram("image")
                    self._last_workload = "image"
                    try:
                        async for event in self._stream_child(
                            self.image_engine, workflow, job_id, use_snapshot, timeout, **kwargs
                        ):
                            yield event
                    finally:
                        if prepared:
                            await self._release_agent_vram("image")
                else:
                    prepared = False
                    if self._last_workload != "llm":
                        # Yield VRAM from ComfyUI to system/LLM before running LLM on budget GPU
                        await self._free_comfy_vram()
                        prepared = await self._prepare_agent_vram(
                            "llm",
                            model=workflow.get("model") if isinstance(workflow, dict) else None,
                        )
                        self._last_workload = "llm"
                    try:
                        async for event in self._stream_child(
                            self.llm_engine, workflow, job_id, use_snapshot, timeout, **kwargs
                        ):
                            yield event
                    finally:
                        if prepared:
                            await self._release_agent_vram("llm")

        elif policy == "semi_concurrent":
            # A100-40GB profile: RP and ComfyUI co-exist, but Util or heavy swaps lock
            is_util = self._is_util_workload(workflow)
            if is_util:
                async with self._gpu_lock:
                    prepared = await self._prepare_agent_vram(
                        "llm",
                        model=workflow.get("model") if isinstance(workflow, dict) else None,
                    )
                    try:
                        async for event in self._stream_child(
                            self.llm_engine, workflow, job_id, use_snapshot, timeout, **kwargs
                        ):
                            yield event
                    finally:
                        if prepared:
                            await self._release_agent_vram("llm")
            else:
                if is_tts:
                    async for event in self._stream_child(
                        self.image_engine, workflow, job_id, use_snapshot, timeout, **kwargs
                    ):
                        yield event
                elif is_image:
                    async for event in self._stream_child(
                        self.image_engine, workflow, job_id, use_snapshot, timeout, **kwargs
                    ):
                        yield event
                else:
                    async for event in self._stream_child(
                        self.llm_engine, workflow, job_id, use_snapshot, timeout, **kwargs
                    ):
                        yield event

        else:
            # Concurrent mode (A100-80GB / H100): parallel pass-through
            if is_tts:
                async for event in self._stream_child(
                    self.image_engine, workflow, job_id, use_snapshot, timeout, **kwargs
                ):
                    yield event
            elif is_image:
                async for event in self._stream_child(
                    self.image_engine, workflow, job_id, use_snapshot, timeout, **kwargs
                ):
                    yield event
            else:
                async for event in self._stream_child(
                    self.llm_engine, workflow, job_id, use_snapshot, timeout, **kwargs
                ):
                    yield event

    async def cancel_job(self, job_id: str) -> bool:
        """Cancel an in-flight job on whichever engine holds it."""
        self._cancelled_jobs.add(job_id)
        cancelled_image = await self.image_engine.cancel_job(job_id)
        cancelled_llm = await self.llm_engine.cancel_job(job_id)
        return cancelled_image or cancelled_llm

    # ----------------------------------------------------------------------
    # Diagnostics & Health
    # ----------------------------------------------------------------------

    async def check_health(self) -> Dict[str, Any]:
        """Aggregate health probing ComfyUI, Agent, LLM, and TTS."""
        t0 = time.monotonic()
        policy_coro = self._resolve_policy()
        image_coro = self.image_engine.check_health()
        llm_coro = self.llm_engine.check_health()

        results = await asyncio.gather(policy_coro, image_coro, llm_coro, return_exceptions=True)

        policy = (
            results[0]
            if isinstance(results[0], str)
            else (
                self.concurrency_policy
                if self.concurrency_policy in ("exclusive", "semi_concurrent", "concurrent")
                else "exclusive"
            )
        )
        image_health = results[1] if isinstance(results[1], dict) else {"status": "unhealthy", "error": str(results[1])}
        llm_health = results[2] if isinstance(results[2], dict) else {"status": "unhealthy", "error": str(results[2])}

        comfy_ok = image_health.get("comfy_reachable", False) or (image_health.get("status") in ("healthy", "ok"))
        agent_ok = (
            image_health.get("agent_reachable", True)
            if ("agent_reachable" in image_health)
            else (image_health.get("status") in ("healthy", "ok"))
        )
        llm_ok = llm_health.get("ready", False) or (llm_health.get("status") in ("healthy", "ok"))
        # TTS uses the same ComfyUI instance, so it's healthy if ComfyUI is healthy
        tts_ok = comfy_ok

        is_healthy = comfy_ok or llm_ok
        status = "healthy" if (comfy_ok and llm_ok and agent_ok) else ("degraded" if is_healthy else "unhealthy")
        latency_ms = round((time.monotonic() - t0) * 1000, 2)

        ready_for: List[str] = []
        if comfy_ok:
            ready_for.extend(["image", "tts"])
        if llm_ok or agent_ok:
            # If sidecar agent is reachable, llama-server can be launched Just-In-Time
            ready_for.append("llm")

        result = {
            "status": status,
            "ready": is_healthy,
            "ready_for": ready_for,
            "engine": "remote_hybrid",
            "latency_ms": latency_ms,
            "concurrency_policy": policy,
            "detected_gpu": self._detected_gpu,
            "warm_workload": self._last_workload,
            "components": {
                "comfyui": {
                    "status": "healthy" if comfy_ok else "unhealthy",
                    "port": self.comfy_port,
                    "url": self.comfy_url,
                    "latency_ms": image_health.get("latency_ms", 0),
                },
                "agent": {
                    "status": "healthy" if agent_ok else "unhealthy",
                    "port": self.agent_port,
                    "url": self.agent_url,
                    "latency_ms": image_health.get("latency_ms", 0),
                },
                "llm": {
                    "status": "healthy" if llm_ok else "unhealthy",
                    "port": self.llm_port,
                    "url": self.llm_url,
                    "latency_ms": llm_health.get("latency_ms", 0),
                },
                "tts": {
                    "status": "healthy" if tts_ok else "unhealthy",
                    "port": self.agent_port,
                    "url": self.agent_url,
                    "workflow_port": self.comfy_port,
                    "workflow_url": self.comfy_url,
                    "latency_ms": image_health.get("latency_ms", 0),
                },
            },
        }
        self._last_health = result
        return result

    @property
    def detected_gpu(self) -> Optional[Dict[str, Any]]:
        return self._detected_gpu

    @property
    def warm_workload(self) -> Optional[str]:
        return self._last_workload

    async def free_vram(self) -> bool:
        """Purge model weights from VRAM/RAM and reset warm workload state."""
        async with self._gpu_lock:
            await self._free_comfy_vram()
            self._last_workload = None
            if hasattr(self, "_last_health") and isinstance(self._last_health, dict):
                self._last_health["warm_workload"] = None
            return True

    async def health(self) -> Dict[str, Any]:
        return await self.check_health()

    # ----------------------------------------------------------------------
    # Storage & Model Operations (Delegated to Sidecar Agent)
    # ----------------------------------------------------------------------

    async def list_models(self, directory: str = "") -> List[Dict[str, Any]]:
        # Handle LLM directory queries (models, llm, models/llm, gguf)
        if directory in ("llm", "models/llm", "models", "gguf") or (directory and directory.startswith("models/llm")):
            return await self.llm_engine.list_models("models")
        if not directory:
            # A partial listing must not be returned as if it were complete:
            # the reconciler records `list_errors` only when a call RAISES, and
            # a silently short list reads as "these models are gone".
            img_models = await self.image_engine.list_models("")
            llm_models = await self.llm_engine.list_models("models")
            return img_models + llm_models
        return await self.image_engine.list_models(directory)

    async def evaluate_decisions(
        self,
        model_id: str,
        context_text: str,
        questions: Any,
        timeout: float = 30.0,
    ) -> Dict[str, Any]:
        """Delegate to the hybrid worker's LLM engine (`/v1/decisions`).

        Parity with `ModalLlamaCPPEngine` and `BeamLLMEngine`: the hybrid
        worker's agent already serves the endpoint, so expose it here rather
        than forcing `decision_service` to special-case the transport.
        """
        return await self.llm_engine.evaluate_decisions(
            model_id=model_id,
            context_text=context_text,
            questions=questions,
            timeout=timeout,
        )

    async def list_voices(self) -> List[Dict[str, Any]]:
        """List voices from Qwen3-TTS library and designed voices on agent_url."""
        try:
            client = self.image_engine.get_agent_client()
            resp = await client.get("/v1/voices", timeout=10.0)
            if resp.status_code == 200:
                payload = resp.json() or {}
                return payload.get("voices") or []
        except Exception as exc:
            logger.warning("hybrid_list_voices_failed", provider_id=self.provider_id, error=str(exc))
        return []

    async def get_storage_stats(self) -> Dict[str, Any]:
        return await self.image_engine.get_storage_stats()

    async def get_object_info(self) -> Dict[str, Any]:
        return await self.image_engine.get_object_info()

    async def list_models_with_metadata(self, directory: str = "") -> List[Dict[str, Any]]:
        if directory in ("llm", "models/llm", "models", "gguf") or (directory and directory.startswith("models/llm")):
            return await self.llm_engine.list_models(directory="models")
        if not directory:
            img_models = await self.image_engine.list_models_with_metadata("")
            llm_models = await self.llm_engine.list_models(directory="models")
            return img_models + llm_models
        return await self.image_engine.list_models_with_metadata(directory)

    async def validate_models(
        self, directories: Optional[List[str]] = None, delete_invalid: bool = False
    ) -> Dict[str, Any]:
        return await self.image_engine.validate_models(directories=directories, delete_invalid=delete_invalid)

    async def validate_all_models(
        self, directories: Optional[List[str]] = None, delete_invalid: bool = False
    ) -> Dict[str, Any]:
        # Raise, never report a clean sweep. The only caller
        # (`in_process_reconciliation`) reads `total_invalid` as the number of
        # models to clean up, so returning zeros on a timeout or an unreachable
        # worker made a failed validation look like "every model is valid" —
        # exactly what that caller's own error branch exists to prevent.
        return await asyncio.wait_for(
            self.image_engine.validate_all_models(directories=directories, delete_invalid=delete_invalid),
            timeout=30.0,
        )

    async def download_file(
        self,
        download_url: str,
        storage_path: str,
        token: Optional[str] = None,
        timeout: float = 1800.0,
        preview_url: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return await self.image_engine.download_file(
            download_url, storage_path, token=token, timeout=timeout,
            preview_url=preview_url, metadata=metadata,
        )

    async def delete_model(self, path: str) -> bool:
        return await self.image_engine.delete_model(path)

    async def delete_file(self, path: str) -> bool:
        return await self.image_engine.delete_file(path)

    async def get_file_stream(self, path: str) -> AsyncIterator[bytes]:
        async for chunk in self.image_engine.get_file_stream(path):
            yield chunk

    async def setup_models(self) -> bool:
        return await self.image_engine.setup_models()

    async def close(self) -> None:
        await self.image_engine.close()
        await self.llm_engine.close()
