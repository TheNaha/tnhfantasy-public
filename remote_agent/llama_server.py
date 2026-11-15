"""Read the model registry, and know how to launch llama.cpp from it.

The registry is `backend_v2/modal_llm/models.json`, and it is deliberately ONE
file read by both sides: the Modal app (`deployables/modal/llm/app.py`) launches
llama-server from it, and the backend (`services/llm_router.py`) resolves
job-kind -> role -> model from the same text. That is what keeps the two from
disagreeing about which model serves `rp` — a second copy of the list in either
place is the drift the registry exists to prevent.

So this worker reads that file too, and it is what makes a `remote_llm` provider
genuinely the same thing as `modal_llm` rather than a lookalike:

  * Modal: one container, one llama-server per role, on adjacent loopback ports,
    reachable only through the Modal SDK.
  * Remote: one container, one llama-server per role, on adjacent loopback
    ports, reachable through the sidecar's authenticated `/v1/chat/completions`.

No HTTP surface on Modal's side at all — plain `@modal.method()` rather than
`modal.web_server()`, because a `web_server` leaves unauthenticated public URLs
where llama-server's API key is the only thing between the internet and the
model. The sidecar's token check is the same protection for the remote transport,
which is why the proxy exists rather than publishing the ports.

`LLM_UPSTREAM_BASE` still works, and is now the OPT-OUT: set it to front a
llama.cpp or vLLM you already run, leave it unset to let this worker serve the
weights it manages. The default is what makes the managed tree the served tree,
which is the whole parity claim.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

#: Where the registry lives inside a built image. The Dockerfile adds the
#: backend's `modal_llm/` directory here, so there is exactly one file.
BUNDLED_REGISTRY = Path("/app/modal_llm/models.json")

#: The paths tried in order. Bundled first, then beside this file, then beside
#: the repo root, then the operator's explicit override.
#
#: Beside-this-file covers a bare `python3 server.py` on a GPU box; the repo-root
#: candidate covers running from a checkout without a build step; the env var
#: wins everything so an operator can point at their own edit.
_CANDIDATES = (
    Path(os.getenv("LLM_REGISTRY_PATH", "")) if os.getenv("LLM_REGISTRY_PATH") else None,
    BUNDLED_REGISTRY,
    Path(__file__).resolve().parent / "models.json",
    Path(__file__).resolve().parent.parent / "backend_v2" / "modal_llm" / "models.json",
)

PORT = 8080

#: Base port for the first llama-server. Adjacent, fixed and never published, so
#: there is nothing to configure — the same scheme the Modal app uses.
SERVER_PORT_BASE = 8081

#: How long a model gets to load. The Modal app's measured figure is ~18s for a
#: 23.5 GB GGUF off a volume; 600 leaves room for a slower first pull.
MODEL_LOAD_TIMEOUT_SECONDS = 600


def _terminate_and_reap(process: Any, timeout: float = 5.0) -> bool:
    """Stop a child and WAIT for it, so it cannot keep holding VRAM.

    `terminate()` alone is not a stop: llama.cpp handles SIGTERM deferred, so
    a server mid-prefill can take seconds to honour it, and a `Popen` that is
    never `wait()`ed leaves a zombie holding its CUDA context until the parent
    exits. The escalation is terminate -> poll -> kill -> wait.
    """
    try:
        if process.poll() is None:
            process.terminate()
            deadline = time.time() + timeout
            while time.time() < deadline and process.poll() is None:
                time.sleep(0.1)
            if process.poll() is None:
                process.kill()
        try:
            process.wait(timeout=5.0)
        except Exception:
            pass
        return process.poll() is not None
    except Exception as exc:
        print(f"terminate_and_reap failed: {exc}", file=sys.stderr, flush=True)
        return False


@dataclass(frozen=True)
class Model:
    """One registry entry, resolved."""

    id: str
    role: str
    repo: str
    gguf: str
    engine_type: str = "gguf"
    mmproj: Optional[str] = None
    mmproj_repo: Optional[str] = None
    dir: Optional[str] = None
    ctx: int = 32768
    parallel: int = 1
    kv: Optional[str] = None
    gpu: str = "L40S"
    sampler: Dict[str, Any] = field(default_factory=dict)
    extra_args: List[str] = field(default_factory=list)
    enabled: bool = True
    #: Declared and carried, though a self-hosted box neither scales to zero nor
    #: imposes a startup budget: the fields exist so this parser accepts the
    #: SAME models.json the Modal app reads. Dropping them here would mean
    #: editing the registry to add them back for the remote transport, which is
    #: the drift the shared file exists to prevent.
    idle: int = 300
    startup: int = 600
    note: Optional[str] = None

    @property
    def volume_dir(self) -> str:
        """The folder holding this model's weights.

        A `util` twin sharing an `rp` entry's weights declares no `dir` and falls
        back to the id it shares with — that is how one download serves two
        servers, and why the launcher launches by DISTINCT model rather than by
        role.
        """
        return self.dir or self.id

    @property
    def has_vision(self) -> bool:
        return bool(self.mmproj)

    def llama_args(self, models_dir: str, ram_path: Optional[str] = None) -> List[str]:
        """The llama-server flags this model needs, in order.

        Order is not cosmetic: `-m` must precede the model path, and the KV-cache
        flags must not appear twice when a model declares `extra_args`. The same
        rule `modal_llm/registry.py:llama_args` documents, mirrored here because
        the sidecar cannot import from backend_v2.
        """
        model_path = ram_path or f"{models_dir}/{self.volume_dir}/{self.gguf}"
        ngl = 99
        try:
            import torch
            if torch.cuda.is_available() and os.path.exists(model_path):
                total_vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024**3)
                weight_gb = os.path.getsize(model_path) / (1024**3)
                # Reserve 5.0 GB for KV cache, CUDA driver/runtime, and compute scratch buffers
                safe_budget_gb = max(0.0, total_vram_gb - 5.0)
                if weight_gb > safe_budget_gb > 0:
                    ngl = max(20, min(56, int(64 * (safe_budget_gb / weight_gb))))
        except Exception:
            ngl = 50

        # The context window is the registry's `ctx` times the parallel slots —
        # the same expression `backend_v2/modal_llm/registry.py:llama_args`
        # uses for the Modal twin, from the same models.json. This used to be
        # `min(ctx * parallel, 8192)`, which silently clamped every model to 8k
        # on this transport alone: replies truncated a quarter as far as the
        # same model on Modal, with nothing in any log saying why.
        #
        # A ceiling is still available for a box that cannot afford the KV
        # cache: REMOTE_AGENT_MAX_CTX=8192 restores the old behaviour
        # explicitly. 0 (the default) means "honour the registry".
        context = self.ctx * self.parallel
        try:
            ceiling = int(os.getenv("REMOTE_AGENT_MAX_CTX", "0") or 0)
        except (TypeError, ValueError):
            ceiling = 0
        if ceiling > 0:
            context = min(context, ceiling)

        args = [
            "-m", model_path,
            "--alias", self.id,
            "-ngl", str(ngl),
            "-c", str(context),
            "--parallel", str(self.parallel),
            "--jinja",
        ]
        if self.mmproj:
            args += ["--mmproj", f"{models_dir}/{self.volume_dir}/{self.mmproj}"]
        if self.kv:
            args += ["--cache-type-k", self.kv, "--cache-type-v", self.kv]
        args += list(self.extra_args)
        return args


@dataclass(frozen=True)
class Registry:
    """The parsed registry: models plus per-role fallback order."""

    models: Dict[str, Model]
    fallback: Dict[str, List[str]]

    def role_order(self, role: str) -> List[str]:
        return [m for m in self.fallback.get(role, []) if m in self.enabled_ids()]

    def enabled_ids(self) -> List[str]:
        return [mid for mid, m in self.models.items() if m.enabled]

    def enabled_for(self, role: str) -> List[Model]:
        return [self.models[mid] for mid in self.role_order(role) if mid in self.models]

    def get(self, model_id: str) -> Model:
        try:
            return self.models[model_id]
        except KeyError:
            raise KeyError(
                f"model {model_id!r} is not in the registry; known ids: "
                f"{sorted(self.models)}"
            ) from None

    def primary(self, role: str) -> Model:
        ordered = self.enabled_for(role)
        if not ordered:
            raise LookupError(f"role {role!r} has no enabled model in the registry")
        return ordered[0]

    @property
    def roles(self) -> List[str]:
        return sorted(self.fallback)

    def distinct_primaries(self) -> List[Model]:
        """One GGUF Model per distinct weight set across every role's primary.

        A role per model, not a role per server: when `rp` and `util` resolve to
        the same weights — which is the whole point of the shared-model setting —
        one server serves both and the second is never started. Launching the
        same GGUF twice would double the VRAM for no gain. This is the rule
        `ChatLLM.start` documents, applied here. Non-GGUF models (such as System 1
        Laya CPU models) are skipped.
        """
        distinct: List[Model] = []
        for role in self.roles:
            try:
                model = self.primary(role)
            except LookupError:
                continue
            if model.engine_type != "gguf":
                continue
            if not any(d.volume_dir == model.volume_dir for d in distinct):
                distinct.append(model)
        return distinct


def _registry_candidates() -> List[Path]:
    return [c for c in _CANDIDATES if c is not None]


def resolve_registry_path() -> Optional[Path]:
    """The models.json that exists, preferring the bundled one."""
    for candidate in _registry_candidates():
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def load(path: Optional[Path] = None) -> Optional[Registry]:
    """Parse the registry, or return None when there is nothing to serve.

    None rather than an error, because `WORKER_MODE=llm` with no registry is a
    legitimate configuration — the operator is fronting an existing `LLM_UPSTREAM`
    and wants no local model. An empty registry is a different state and is
    reported, not swallowed.
    """
    registry_path = Path(path) if path else resolve_registry_path()
    if registry_path is None or not registry_path.is_file():
        return None

    raw = json.loads(registry_path.read_text(encoding="utf-8"))
    models_raw: Dict[str, Any] = raw.get("models") or {}
    if not models_raw:
        raise ValueError(f"{registry_path} declares no models")

    defaults: Dict[str, Any] = {
        "engine_type": "gguf", "mmproj": None, "mmproj_repo": None, "dir": None, "ctx": 32768,
        "parallel": 1, "kv": None, "sampler": {}, "extra_args": [], "enabled": True,
    }
    meta_keys = {"role", "_note", "_comment"}

    models: Dict[str, Model] = {}
    for model_id, spec in models_raw.items():
        merged = {**defaults, **{k: v for k, v in spec.items() if k not in meta_keys}}
        role = spec.get("role")
        if not role:
            raise ValueError(f"model {model_id!r} declares no role")
        merged.pop("role", None)
        models[model_id] = Model(id=model_id, role=role, **merged)

    fallback: Dict[str, List[str]] = {}
    for role, spec in (raw.get("roles") or {}).items():
        order = [m for m in list(spec.get("fallback") or []) if m in models]
        if order:
            fallback[role] = order
    return Registry(models=models, fallback=fallback)


class LaunchedServer:
    """A running llama-server plus the handle needed to notice it died.

    Keeping the `Popen` matters: without it a container whose model process exits
    after becoming healthy answers every subsequent call with a connection error
    until it scales down, which reads as "the model is broken" rather than "the
    process is gone". Same reason as `deployables/modal/llm/app.py:_LaunchedServer`.
    """

    def __init__(self, process, port: int, model_id: str):
        self.process = process
        self.port = port
        self.model_id = model_id

    @property
    def alive(self) -> bool:
        return self.process.poll() is None


class LlamaStack:
    """One llama-server per distinct primary, and the routing between them.

    The model id the backend sends in the payload is what picks the port: the
    registry's `--alias` means llama-server answers `/v1/chat/completions` for
    that name, so routing by id is exact and a request for a model this worker
    does not hold is a clear non-retryable error rather than a silent fallback to
    whatever happens to be loaded.
    """

    def __init__(self, models_dir: str):
        self.models_dir = models_dir
        self.servers: Dict[str, LaunchedServer] = {}
        self.unavailable: Dict[str, str] = {}
        self.registry: Optional[Registry] = None

    # ------------------------------------------------------------------
    def launch(self, registry: Registry) -> Dict[str, int]:
        """Start one llama-server per distinct primary, in registry order.

        Blocking is required: a `Popen` that returned would let the caller move
        on while the model is still loading, and the first request would arrive
        at a server that is not up yet. The wait is where the load is paid — on
        the worker's own clock, before the first call rather than inside it.

        A model that FAILS TO LAUNCH does not take the worker down with it.

        `_spawn` raises on a bad GGUF, a taken port, or a load that never
        becomes healthy, and `launch` used to let that propagate. The caller
        is MODULE-LEVEL code (`server.py`), so the exception killed the import:
        `uvicorn.run` never executed and the process exited. With
        `restart: unless-stopped` that is a crash loop, and every iteration
        launched another llama-server that briefly allocated VRAM before dying
        — so a single bad model file escalated into a GPU OOM and then a
        host-level OOM kill of ComfyUI.

        The model is recorded as unavailable instead, and the worker starts and
        serves everything else. The failure is reported through `unavailable`,
        which `resolve()` already turns into a clear, non-retryable error.
        """
        self.registry = registry
        started: Dict[str, int] = {}
        for index, model in enumerate(registry.distinct_primaries()):
            port = SERVER_PORT_BASE + index
            if not self._weights_present(model):
                self.unavailable[model.id] = (
                    f"{model.id!r} has no weights in {self.models_dir}/{model.volume_dir}; "
                    "use /download-model to fetch them"
                )
                continue
            try:
                self._spawn(model, port)
                started[model.id] = port
            except Exception as exc:
                self.unavailable[model.id] = (
                    f"llama-server for {model.id!r} failed to start: {exc}"
                )
                print(
                    f"[{model.id}] launch failed, continuing without it: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
        return started

    def stop(self, timeout: float = 5.0) -> int:
        """Stop every llama-server this stack started, and reap them.

        The stack had NO stop path at all: `llama_server.py` contained exactly
        one process-control call. So the servers on :8081+ held their VRAM for
        the lifetime of the agent, were never stopped when the agent exited,
        and on the next start collided with the same fixed ports — which the
        launch then reported as a failure, which used to kill the worker.

        Returns the number of servers stopped.
        """
        stopped = 0
        for model_id, server in list(self.servers.items()):
            process = getattr(server, "process", None)
            if process is None:
                continue
            try:
                if process.poll() is None:
                    process.terminate()
                    deadline = time.time() + timeout
                    while time.time() < deadline and process.poll() is None:
                        time.sleep(0.1)
                    if process.poll() is None:
                        process.kill()
                    try:
                        process.wait(timeout=5.0)
                    except Exception:
                        pass
                stopped += 1
            except Exception as exc:
                print(
                    f"[{model_id}] stop failed: {exc}", file=sys.stderr, flush=True
                )
        self.servers.clear()
        return stopped

    def _spawn(self, model: Model, port: int) -> None:
        # Loopback only: nothing outside the container can reach these ports, and
        # the proxy is what the token check protects.
        #
        # `/app/llama-server` first, because that is where the llama.cpp image
        # puts it — it is NOT on PATH there, so the plain name exits 127 and the
        # launcher reports "exited 127" with nothing pointing at the cause. The
        # PATH lookup covers a bare `python3 server.py` on a rig that has its own
        # llama-server installed.
        binary = self._llama_binary()
        ram_path = None
        try:
            from ram_manager import get_ram_manager
            mgr = get_ram_manager()
            # `resolve_entry` — not `is_cached` plus `entries[model.id]`.
            #
            # `is_cached` could answer True for an entry that is not keyed by
            # `model.id` (its substring fallback), and then `entries[model.id]`
            # raised a KeyError, which this handler swallowed — so the prewarm
            # was skipped entirely and the model loaded from the slow volume
            # while the cache believed it was cached. The only trace was the
            # "RAM pre-warming notice" line.
            #
            # The RAM cache is also opt-in: when it is disabled, the model
            # must load straight from the volume rather than being copied
            # into a cache that will not be used.
            entry = mgr.resolve_entry(model.id)
            if entry is not None and mgr.is_cached(model.id):
                ram_path = entry.ram_path
            elif getattr(mgr, "cache_in_ram", True):
                disk_path = f"{self.models_dir}/{model.volume_dir}/{model.gguf}"
                if os.path.isfile(disk_path):
                    ram_path = str(mgr.ensure_in_ram(disk_path, model_id=model.id, role=model.role, is_anchor=True))
        except Exception as exc:
            print(f"[{model.id}] RAM pre-warming notice: {exc}", flush=True)

        cmd = [binary] + model.llama_args(self.models_dir, ram_path=ram_path) + [
            "--host", "127.0.0.1",
            "--port", str(port),
        ]
        cuda_dirs = [
            "/usr/local/llama.cpp",
            "/usr/local/lib",
            "/usr/local/cuda/lib64",
            "/usr/local/cuda-12/lib64",
            "/usr/lib64-nvidia",
            "/usr/lib/x86_64-linux-gnu",
        ]
        import glob
        for pat in [
            "/usr/local/lib/python*/dist-packages/nvidia/*/lib",
            f"{sys.prefix}/lib/python*/dist-packages/nvidia/*/lib",
        ]:
            cuda_dirs.extend(glob.glob(pat))
        cuda_dirs = [p for p in list(dict.fromkeys(cuda_dirs)) if os.path.isdir(p)]
        ld_path = ":".join(cuda_dirs) + ":/usr/local/llama.cpp:/usr/local/lib:" + os.environ.get("LD_LIBRARY_PATH", "")
        env = dict(os.environ, LD_LIBRARY_PATH=ld_path, PYTHONUNBUFFERED="1")

        print(f"[{model.id}] launching on :{port}", flush=True)
        process = subprocess.Popen(cmd, env=env)
        launched_at = time.time()
        deadline = launched_at + MODEL_LOAD_TIMEOUT_SECONDS
        while time.time() < deadline:
            if process.poll() is not None:
                # Reap it. `poll()` reaps only when the child has already been
                # waited on; an exited-but-unwaited Popen is a zombie, and its
                # CUDA context is not confirmed released before the next launch
                # tries to allocate the same VRAM.
                _terminate_and_reap(process)
                raise RuntimeError(
                    f"llama-server exited {process.returncode} for {model.id} "
                    f"after {time.time() - launched_at:.1f}s"
                )
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/health", timeout=2
                ) as response:
                    if response.status == 200:
                        self.servers[model.id] = LaunchedServer(process, port, model.id)
                        print(
                            f"[{model.id}] healthy on :{port} after "
                            f"{time.time() - launched_at:.1f}s",
                            flush=True,
                        )
                        return
            except Exception:
                pass
            time.sleep(1)
        # The child is killed AND REAPED. It used to be only `terminate()`d,
        # with no `kill()` fallback and no `wait()`, so a llama-server that did
        # not honour SIGTERM stayed alive holding its VRAM — and the agent
        # could not kill it either. A half-loaded server squatting on 19 GB
        # while the next launch tried to allocate the same 19 GB is the
        # OOM.
        _terminate_and_reap(process)
        raise RuntimeError(
            f"llama-server for {model.id} did not become healthy within "
            f"{MODEL_LOAD_TIMEOUT_SECONDS}s"
        )

    # ------------------------------------------------------------------
    #: Where the llama.cpp image puts llama-server. The Modal app uses the same
    #: path (`/app/llama-server`), so the two transports launch the same binary.
    _LLAMA_SERVER_PATHS = ("/app/llama-server", "llama-server")

    def _llama_binary(self) -> str:
        import shutil

        for path in self._LLAMA_SERVER_PATHS:
            if os.path.isabs(path):
                if os.access(path, os.X_OK):
                    return path
            elif shutil.which(path):
                return path
        return "llama-server"

    def _weights_present(self, model: Model) -> bool:
        """Is the model's GGUF (and projector) on disk?"""
        from pathlib import Path as _Path

        for pattern in filter(None, [model.gguf, model.mmproj]):
            try:
                hits = sorted(_Path(self.models_dir, model.volume_dir).glob(pattern))
            except OSError:
                return False
            if len(hits) != 1:
                return False
        return True

    def resolve(self, model_id: str) -> int:
        """The port serving `model_id`, or a clear non-retryable error.

        Not retryable on purpose: an unknown or unserved model is a configuration
        state, so a caller should fail rather than back off.
        """
        resolved = model_id
        if not resolved or resolved in ("default", ""):
            if self.registry and "rp" in self.registry.roles:
                resolved = self.registry.primary("rp").id
            elif self.servers:
                resolved = next(iter(self.servers))
        elif resolved in ("rp", "util"):
            if self.registry and resolved in self.registry.roles:
                resolved = self.registry.primary(resolved).id

        server = self.servers.get(resolved)
        if server is None or not server.alive:
            reason = self.unavailable.get(resolved) or self.unavailable.get(model_id)
            if reason:
                raise RuntimeError(reason)
            raise RuntimeError(
                f"{model_id!r} is not served by this worker; it serves "
                f"{sorted(self.servers)}"
            )
        return server.port

    def health(self, registry: Registry) -> Dict[str, Any]:
        """Per-role reachability, including the roles not loaded.

        A role with no weights answers `not_downloaded` with its reason rather
        than raising, so a caller polling health sees an actionable state instead
        of a crash-loop it has to infer from retries.
        """
        out: Dict[str, Any] = {"servers": {}, "roles": {}}
        for model_id, server in self.servers.items():
            out["servers"][model_id] = {
                "port": server.port,
                "alive": server.alive,
            }
        for role in registry.roles:
            try:
                model = registry.primary(role)
            except LookupError as exc:
                # A role whose every model is `enabled: false` is a deliberate
                # operator pause, not a broken worker: report it instead of
                # letting `/info` answer 500 to the backend's status poll.
                out["roles"][role] = {"status": "disabled", "reason": str(exc)}
                continue
            if model.engine_type != "gguf":
                continue
            if model.id in self.unavailable:
                out["roles"][role] = {
                    "status": "not_downloaded",
                    "model_id": model.id,
                    "reason": self.unavailable[model.id],
                }
                continue
            server = self.servers.get(model.id)
            if server is None:
                out["roles"][role] = {"status": "unknown", "model_id": model.id}
                continue
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{server.port}/health", timeout=5
                ) as response:
                    out["roles"][role] = {
                        "status": "ok" if response.status == 200 else "unhealthy",
                        "model_id": model.id,
                        "port": server.port,
                    }
            except Exception as exc:
                out["roles"][role] = {
                    "status": "unhealthy",
                    "model_id": model.id,
                    "reason": str(exc),
                }
        return out
