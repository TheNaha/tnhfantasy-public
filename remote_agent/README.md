# Remote Agent (standalone executable)

The **Remote Agent** is the local file/storage daemon that the backend's
`remote_comfy` engine talks to. It must run on the **machine that hosts ComfyUI**
(i.e. inside the GPU rig / your Comfy Desktop install). The provider worker
downloads models, downloads sidecars, validates storage, and uploads results
*through* this agent instead of hitting ComfyUI directly — giving the same
storage semantics as the Modal/Beam workers.

A standalone executable (`tnhfantasy-agent` on Linux, `tnhfantasy-agent.exe` on
Windows) is provided so you do **not** need Docker or Python installed on the
ComfyUI host.

## Quick start (no Python, no Docker)

1. **Get the binary**
   - **Linux**: grab the `linux` artifact from a CI run of
     `build-agent-binaries.yml`, or build it yourself:
     ```bash
     cd remote_agent
     pip install -r build-requirements.txt
     pip install -r requirements.txt
     pyinstaller --noconfirm --distpath ./dist --workpath ./build tnhcomfy-agent.spec
     ```
     → `dist/tnhfantasy-agent`
   - **Windows**: grab the `windows` artifact from the same workflow (the
     workflow builds natively on a `windows-2022` runner; PyInstaller does not
     cross-compile). To build locally on Windows: install Python 3.13,
     `pip install -r build-requirements.txt` and the runtime pins, then run the
     same `pyinstaller` command → `dist\tnhfantasy-agent.exe`.

2. **Configure**
   ```bash
   cp remote_agent/.env.example remote_agent/.env
   # — then edit .env — set DATA_DIR to your ComfyUI repo root (see below)
   ```

3. **Run**
   - Linux: `./agentctl.sh start` (foreground) or `./agentctl.sh start &`
   - Windows: `agentctl.bat` (double-click to run in a console, or
     `start "" agentctl.bat` to run backgrounded)

   `start` is the default and `run` is an accepted alias, so a bare
   `./agentctl.sh` does the same thing; `-h`, `--help` and `help` print the usage
   block. There is
   **no `stop` subcommand**: the script neither daemonises nor writes a pidfile,
   so it cannot stop anything it did not start. Ctrl-C stops a foreground run;
   for a detached one, use your own supervisor (systemd, tmux, Task Scheduler).
   Any other subcommand is rejected with a usage message rather than ignored.

4. **Verify**
   ```bash
   curl http://localhost:8001/health
   ```

## Running under Docker on the GPU rig

`remote_agent/docker-compose.yml` is a separate stack from the orchestrator's.
It is the only supported way to run the agent in a container.

```bash
cd remote_agent
cp .env.agent.example .env.agent
# edit .env.agent and set a real REMOTE_AGENT_TOKEN

# DATA_DIR goes to COMPOSE, not into .env.agent:
DATA_DIR=/home/user/ComfyUI docker compose up -d
```

`DATA_DIR` is read by compose at **parse** time to build the bind mount, so it
has to be in compose's own environment (a prefix on the command line, the
exported shell environment, or a `.env` file *next to the compose file*). Putting
it in `.env.agent` has no effect: `env_file:` populates the container
environment, and by then the mount has already been resolved. The compose file
fails fast with a message saying so rather than mounting a placeholder path.

### The RAM cache needs a sized `/dev/shm`

The RAM cache is the reason this worker can share one 24 GB card between
ComfyUI, the prose model, the utility model and Laya: the weights are staged
in system RAM, so a reload is a RAM→VRAM copy rather than a re-read from a
volume.

`/dev/shm` is tmpfs — RAM-backed — and **Docker sizes it to 64 MB by
default**. The agent cannot change that: `mount -o remount,size=…` needs
`CAP_SYS_ADMIN`, which it does not have. So the compose file declares it:

```yaml
shm_size: ${AGENT_SHM_SIZE:-8gb}
```

Raise it to roughly the largest model you intend to stage — 8 GB is a
reasonable default on a 32 GB box, and a 19.5 GB GGUF wants more. Without it
the cache silently cannot hold anything, the agent streams from the volume
instead, and every model load pays the full disk cost. The agent's
`/ram-cache/status` reports the store's real capacity against the budget, so
a mismatch is visible rather than inferred.

## Storage roots — a different tree per worker

An image worker exposes a ComfyUI **repo root** (`models/`, `output/`, `input/`
live under it). An LLM worker usually wants a plain weights directory with no
ComfyUI structure in it at all, and a TTS worker is typically back on a ComfyUI
rig because it shares one. So the root is selected by `WORKER_MODE`, one variable
per mode, each falling back to `DATA_DIR`:

| `WORKER_MODE` | variable read | falls back to |
|---|---|---|
| `model` (default) | `DATA_DIR` | `./data` |
| `llm` | `LLM_DATA_DIR` | `DATA_DIR` |
| `tts` | `TTS_DATA_DIR` | `DATA_DIR` |
| `hybrid` | `DATA_DIR` | `./data` |
| `storage` | `DATA_DIR` | `./data` |

```bash
# image worker on its ComfyUI rig — unchanged
DATA_DIR=/opt/ComfyUI docker compose up -d

# LLM worker: under compose, DATA_DIR IS the mount, so point it at the weights tree
WORKER_MODE=llm DATA_DIR=/opt/llm-weights docker compose up -d

# TTS worker, deliberately back on a ComfyUI rig
WORKER_MODE=tts DATA_DIR=/opt/ComfyUI docker compose up -d
```

`LLM_DATA_DIR` / `TTS_DATA_DIR` are read by `server.py`, but the shipped compose
file builds its single bind mount from `DATA_DIR` and forwards no per-mode root,
so under compose the mount is `DATA_DIR`. Use the per-mode variables when you run
the binary or the image directly (`LLM_DATA_DIR=… ./agentctl.sh start`), or add
the variable to the compose service's `environment:` yourself.

The root is the container's storage **root**, not a `models/` subdirectory, so
setting `LLM_DATA_DIR=/opt/llm-weights` puts the LLM worker's models tree at
`/opt/llm-weights/models` and leaves the ComfyUI tree alone.

`/setup`, `/list-models`, `/download-model`, `/validate-models`, `/delete-model`,
`/get-file`, `/upload-file` and `/delete-file` all resolve against the root for
the mode — in **every** mode, not just `model`. That is what makes a `remote_llm`
or `remote_tts` provider able to manage files the same way a `remote_comfy` one
can, and what makes the remote transport 1-to-1 with `modal` per category.

### Storage-only mode (`WORKER_MODE=storage`)

Setting `WORKER_MODE=storage` turns the agent into a **model manager with no
inference**: it still serves the storage endpoints above, reports
`inference_enabled: false` from `/info`, and returns **HTTP 503** from the
inference endpoints that belong to a mode (`/setup` for generation,
`/download-model` for inference weights, and the LLM/TTS routes). `/v1/decisions`
is the exception: it has no storage-mode guard and answers from Laya. Use storage
mode on a CPU box that only stages weights for a GPU worker elsewhere. The
backend's `remote_*` engines treat a 503 as "not available for this task type"
rather than a transport failure, so a storage-only node is never silently picked
for a job.

## `WORKER_MODE=llm` serves its own weights

An LLM worker is not a proxy by default. It reads the model registry
(`backend_v2/modal_llm/models.json`), launches **one llama-server per distinct
model** on loopback ports, and routes by the model id in the payload — the same
thing Modal's app (`deployables/modal/llm/app.py`) does, from the same file. That
is what makes a `remote_llm` provider the same thing as `modal_llm` rather than a
lookalike: the tree the worker manages is the tree that answers, and there is
nothing to reconcile.

```bash
CUDA_RUNTIME=runtime-llama WORKER_MODE=llm \
    DATA_DIR=/mnt/llm-weights docker compose up -d --build
```

The registry is one file read by all three sides — the Modal app, this worker, and
the backend's `services/llm_router.py` — so a role's model cannot disagree between
transports. Both roles resolving to the same weights is the shared-model setting,
and `distinct_primaries()` collapses it to one launch: the same 24.7 GB GGUF is
not started twice to double the VRAM for nothing.

With no weights present the worker starts healthy and `/info` reports each role
`not_downloaded` with its reason — the shape Modal's `health` answers, so polling
either side shows an actionable state instead of a crash-loop to infer from
retries. A role whose every model is `enabled: false` answers
`{"status": "disabled", "reason": …}` rather than 500: `enabled: false` is a
deliberate pause, not a broken worker. `/info` is authenticated, unlike
`/health`.

## `WORKER_MODE=hybrid` runs Image + LLM + TTS concurrently

A hybrid worker runs ComfyUI (`:8188`), the storage agent (`:8001`), and `llama-server` (`:8003`) on a single hardware node (such as Google Colab Pro, a local multi-modal workstation, or a dedicated GPU server).

The backend's `remote_hybrid` engine inspects the node's GPU capabilities via the `/info` endpoint and schedules jobs according to the chosen hardware concurrency policy:
- **`exclusive`**: Cooperative VRAM mutual exclusion. Ideal for budget 16-24GB cards (L4, T4). ComfyUI calls `/free` after image generation to flush CUDA cache before LLM tasks execute.
- **`semi_concurrent`**: Co-locates RP chat and ComfyUI image tasks simultaneously; utility tasks swap exclusively (ideal for A100 40GB).
- **`concurrent`**: Unconstrained parallel multi-modal processing (ideal for A100 80GB and H100).
- **`auto`**: Auto-detects the GPU via `/info` and applies the policy based on reported VRAM.

Fetch a model's weights, by registry id (repo and destination both come from
`models.json`, so a typo cannot land a file where llama-server will not find it):

```bash
curl -X POST -H "Authorization: Bearer $REMOTE_AGENT_TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"model_id": "artemis_31b"}' \
     http://localhost:8001/download-model
```

then recreate the container so the new model loads.

**Two builds, one Dockerfile.** `llm` needs a GPU and a llama-server binary, and
it uses the *same* llama.cpp image the Modal app does, so the two transports run
the same llama-server from the same GGUFs. `model` and `tts` use the default
build and carry no CUDA runtime. Note that the shipped compose file still
reserves one NVIDIA device for every mode (`deploy.resources.reservations`), so a
`model`/`tts` `docker compose up` on a host without an NVIDIA runtime fails at
container start; run those modes without that reservation, or use the binary.

```bash
docker build -f remote_agent/Dockerfile -t tnhfantasy-agent ..            # model / tts
docker build -f remote_agent/Dockerfile \
    --build-arg CUDA_RUNTIME=runtime-llama -t tnhfantasy-agent-llm ..     # llm
```

Two notes on the CUDA base, both found by building rather than by reading: it
ships no `pip` and no `ensurepip` module (Debian splits it out), so `apt-get
install python3-pip` is the one spelling that works; and it ships no `passwd`
package, so `useradd` exits 4 and the llama image runs as root. Both are guarded
in the Dockerfile with comments.

`LLM_UPSTREAM_BASE` still works and is now the **opt-out**: set it to front a
llama.cpp or vLLM you already run, and the worker becomes an authenticated proxy
instead of a model server.

### Two things the sidecar deliberately does not copy from `backend_v2`

`backend_v2` uses `logger.info("msg", key=value)` everywhere. This sidecar
imports nothing from `backend_v2` and gets a plain stdlib `Logger`, which does
not accept keyword fields — so `key=value` raises `TypeError` at the **first**
log line on a worker at INFO, which is every deployment. Use `extra={...}` here.

`backend_v2/modal_llm/registry.py` is not imported either; `llama_server.py`
carries the ~40 lines of parsing that shape needs. The *file* is shared (one
`models.json`, mounted or copied in) — a second copy of the registry is what
would drift, a second copy of the parser is not.

## Google Colab

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/TheNaha/tnhfantasy-public/blob/master/remote_agent/TNHFantasy_Colab_Worker.ipynb)

A ready-to-use Jupyter Notebook is provided at [`remote_agent/TNHFantasy_Colab_Worker.ipynb`](TNHFantasy_Colab_Worker.ipynb) (and copied to repo root [`TNHFantasy_Colab_Worker.ipynb`](../TNHFantasy_Colab_Worker.ipynb)). It provides a graphical Colab Form with step-by-step cells for:
1. **Google Drive Persistence & GPU Detection**: Mounts `/content/drive/MyDrive` to persist NetBird configuration, bearer tokens, and model directories.
2. **Private Repository Access**: Clones the private TNHFantasy repository using your GitHub Personal Access Token (`GITHUB_TOKEN` from form or Colab Secrets).
3. **NetBird by Default with Static IP**: Saves `/var/lib/netbird` to Google Drive upon initial setup so the setup key is only required **once**. On subsequent runs, it reconnects automatically with the **same static WireGuard IP** without burning peer licenses.
4. **Google Drive ComfyUI Integration**: Directly mounts and runs your existing ComfyUI workspace from Google Drive (`/content/drive/MyDrive/comfyui` copied from Modal). All checkpoints, LoRAs, VAEs, and custom nodes are immediately available without re-downloading.
5. **Multi-Model LLM Parity**: Serves curated roleplay (`rp`) and utility/tool (`util`) models matching `backend_v2/modal_llm/models.json` via CUDA-accelerated `llama-server`.
6. **Zero Duplicate Secrets**: `HF_TOKEN` and `CIVITAI_TOKEN` are resolved from the Colab form, the environment, or Colab Secrets (in that order), and passed to the backend once when the notebook registers its provider row. The agent reads them from its own environment at start-up.
7. **Connection Card & Keep-Alive**: Renders a styled HTML card with connection parameters, and includes an inaudible audio context keep-alive to prevent Colab idle timeouts.
8. **Automatic provider registration**: The notebook creates (or updates) the
   provider row on your backend itself, using a provider id from the form
   (`PROVIDER_ID`, default `colab_worker`), so re-running the cell updates the
   same row rather than accumulating duplicates. The credentials are still
   printed, because the backend may be unreachable from the notebook and the
   manual path has to remain.

**One owner per GPU.** In `llm` mode the agent's stack serves the LLM — one
`llama-server` per registry primary on adjacent loopback ports — and the
notebook does not start a second one. The VRAM arbiter also stands down when
something else is already serving, so the same 19.5 GB of weights are never
loaded twice onto one 24 GB card. The agent's `/info` reports which models
are live, and the notebook's health check reads it rather than assuming.

Alternatively, if you prefer running via a direct bash script in a single cell:
`colab_start.sh` runs the agent directly in a notebook runtime — no Docker, no
Python, no GPU-adjacent host required — and exposes it through a Cloudflare quick
tunnel so the backend can reach it:

```python
!bash remote_agent/colab_start.sh llm
```

It prints the address, the service token and the storage root, plus the exact
`type` / `agent_url` / `agent_token` to put on a provider row. Keep the cell
running: it is the process supervisor, and ending it stops the agent and the
tunnel. A runtime recycle loses the storage root and the address; the token file
(`/content/.agent-token`) survives, so re-running against a fresh runtime only
needs `agent_url` updated.

Reachability is **NetBird by default**: the worker joins your WireGuard mesh and
gets a `100.x.x.x` address, which is what you put in `agent_url`. Private, stable,
and nothing is published.

```python
from google.colab import userdata   # add NETBIRD_SETUP_KEY as a Colab SECRET
!bash remote_agent/colab_start.sh llm
```

`PUBLIC_MODE=cloudflared` is the fallback for when you have no key: a public
`*.trycloudflare.com` URL with a new random hostname on every run. Prefer NetBird
— the quick tunnel puts an authenticated model server on the open internet with
no TLS, and its address changes on every recycle.

### Three NetBird-specific things worth knowing

**The key is a network-level credential**, which is why the script reads
`NETBIRD_SETUP_KEY` from the environment and not from an argument you type into a
cell — a cell lands in a notebook, the notebook is often shared, and a setup key
in a shared notebook is a credential keyed to your whole network. Add it as a
Colab secret, which injects it into the runtime's environment.

**Every runtime is a new peer.** Colab's filesystem resets, so NetBird's state
under `/var/lib/netbird` goes with it and each run re-registers. NetBird Cloud's
free tier caps peers (5 as of writing), so a runtime you recycle ten times burns
ten. A self-hosted management server removes the cap; otherwise clean up dead
peers in the dashboard. The peer is named
`comfy-agent-<mode>-<8 hex of your service token>` so its identity is stable and
recognizable even as it re-registers.

**A peer that joins may need approving.** NetBird and any policy gating peer
groups hold new peers until a human approves them, so a key that works can still
join invisibly. If `netbird status` never reaches "connected", look there before
the firewall.

Three Colab-specific behaviours are deliberate and commented in the script: the
token is **generated** rather than typed (a cell is often shared, and a shared
secret is the failure mode), the startup wait is a `/health` loop rather than a
fixed sleep (a cold runtime takes variable time to import uvicorn), and the LLM
worker takes port **8003** so a runtime can host more than one mode side by side.

## Environment variables (`.env`)

| Key | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `./data` | **Storage root** that contains `models/`, `output/`, `input/`. Point this at your **ComfyUI repo root** (e.g. `C:\ComfyUI` or `/opt/ComfyUI`), **not** its `models/` subfolder. |
| `HOST` | `0.0.0.0` | Listen address. Honoured as given when a token is set. With `REMOTE_AGENT_ALLOW_INSECURE` set **and** a non-loopback address, the bind is **clamped to `127.0.0.1`**; the insecure flag is for loopback dev and never widens an unauthenticated writer. |
| `PORT` | `8001` | Listen port. |
| `REMOTE_AGENT_TOKEN` | *(no default — the agent refuses to start without it)* | Shared secret the worker must send as `Authorization: Bearer <token>`. |
| `REMOTE_AGENT_ALLOW_INSECURE` | `0` | Set to `1`/`true`/`yes` to start with **no authentication at all**. It does not widen the bind: with a non-loopback `HOST` the agent still clamps to `127.0.0.1` (see the `HOST` row). |
| `HF_TOKEN` | *(from env)* | HuggingFace token for model downloads. |
| `CIVITAI_TOKEN` | *(from env)* | CivitAI token (`?token=`) for model downloads. |
| `DOWNLOAD_TIMEOUT` | `1800` | Per-download seconds. |
| `REMOTE_AGENT_SEED_MAX_CONCURRENT` | `3` | Concurrent `/setup` seed downloads. |
| `REMOTE_AGENT_DOWNLOAD_MAX_CONCURRENT` | `1` | Concurrent `/download-model` requests (1 protects FUSE/network mounts). |
| `REMOTE_AGENT_THREAD_MAX_CONCURRENT` | `32` | Ceiling on off-loop `asyncio.to_thread` work across the process. |
| `PROVIDER_GET_FILE_MAX_BYTES` | `536870912` (512 MiB) | Largest body one `/get-file` call may relay, in any format (the WebP branch is capped too). `0` disables the cap. |
| `PROVIDER_UPLOAD_MAX_BYTES` | `536870912` (512 MiB) | Largest decoded `/upload-file` body. The alias `REMOTE_AGENT_UPLOAD_MAX_BYTES` still works; `0` disables the cap. |
| `REMOTE_AGENT_THREAD_TIMEOUT_SECONDS` | `DOWNLOAD_TIMEOUT + 600` | Per-call ceiling on off-loop `asyncio.to_thread` work. `0` disables it. |
| `REMOTE_AGENT_MAX_CTX` | `0` (no ceiling) | Upper bound on the llama-server context an LLM worker will request; raise it to permit large-window models. |
| `BACKEND_URL` | *(empty)* | Backend base URL for `POST /reconcile-backend`; unset answers 400. |
| `PROVIDER_DOWNLOAD_FREE_SPACE_MARGIN_BYTES` | `67108864` (64 MiB) | Free space the downloader insists remains on the target volume. |
| `PROVIDER_DOWNLOAD_SCRATCH_DIR` | *(empty → target directory)* | Where a download stages its temp file before the atomic rename. |

### `REMOTE_AGENT_TOKEN` is REQUIRED — there is no "empty means open" mode

`server.py` runs this at **import**, before the app is even constructed:

```python
TOKEN = os.getenv("REMOTE_AGENT_TOKEN", "").strip()
ALLOW_INSECURE = os.getenv("REMOTE_AGENT_ALLOW_INSECURE", "").lower() in {"1", "true", "yes"}
if not TOKEN and not ALLOW_INSECURE:
    raise RuntimeError("REMOTE_AGENT_TOKEN must be set unless REMOTE_AGENT_ALLOW_INSECURE=1")
```

So an empty `REMOTE_AGENT_TOKEN=` does **not** give you an open agent. It gives
you an agent that raises during import and a container that crash-loops, with the
`RuntimeError` in the logs and nothing serving on 8001. The only two states that
start are: a real token, or `REMOTE_AGENT_ALLOW_INSECURE=1` and no auth at all.

The freeze is deliberate: this process is single-purpose and mostly unauthenticated
by default in most agents of this shape, and `/delete-model`, `/delete-file` and
`/get-file` are all reachable by anything that can reach the port. Set a token.
`python3 -c "import secrets; print(secrets.token_urlsafe(32))"` is enough.

## Windows — after installing Comfy Desktop / ComfyUI

1. Run the agent once to create the storage layout and confirm the port is
   reachable:
   ```bat
   cd remote_agent
   agentctl.bat
   curl http://localhost:8001/health
   ```
2. **Windows Defender Firewall** — allow `tnhfantasy-agent.exe` (or port 8001) on
   *Private* networks so the backend machine can reach it.
3. On the **backend** machine, create/update the `remote_comfy` provider row
   (Providers UI, or `POST /api/v2/providers`) so its agent URL and token point
   at your Windows host. The equivalent credential variables are documented in
   `.env.example.provider.engines`; a per-provider `.env.<provider_id>` also works:
   ```ini
   REMOTE_AGENT_URL=http://<WINDOWS_HOST_LAN_IP>:8001
   REMOTE_AGENT_TOKEN=your-secret-token-here
   CIVITAI_TOKEN=...
   HF_TOKEN=hf_...
   COMFYUI_URL=http://<WINDOWS_HOST_LAN_IP>:8188
   ```
4. (Optional) Make the agent start automatically: run it as a background task
   via Task Scheduler (run whether user is logged on / run with highest
   privileges) or pin `agentctl.bat` to your shell-startup folder.

## Endpoint parity with Modal/Beam

| Operation | Agent endpoint | Matches |
|---|---|---|
| Download a model (blocking, validated, `.downloading` → atomic rename) | `POST /download-model` | Modal `download_model_to_path` / Beam `download-model` |
| List models (sidecars + dotfiles excluded) | `POST /list-models` | `list_models` |
| Validate storage (magic bytes / min size; `.downloading`→partial) | `POST /validate-models`, `POST /validate-all-models` | Modal/Beam model validation |
| Delete a model + sidecars | `POST /delete-model` / `POST /delete-file` | `delete_downloaded_file` |
| Read any file the worker needs | `GET /get-file/{path}` | `get_file` (provider side proxies ComfyUI `/view` → now the agent) |
| Upload a file (atomic: temp file + `os.replace`, base64 validated before publish) | `POST /upload-file` | Modal `FileStorage.put_file` / Beam `upload-file` |
| Seed default models + create dirs | `POST /setup` | `setup_models` |

All file paths are routed through `provider_core.utils.get_safe_path` and reject
path-traversal attempts with HTTP 403.

Neither `/validate-models` nor `/list-models` follows directory symlinks
(`os.walk` without `followlinks`). They used to, and the validator runs with
`delete_invalid=True` from reconciliation on a timer — so a directory link
anywhere under `DATA_ROOT` made every file beneath it "validate" and then
`os.remove` unlinked files **outside** the storage root, and a link loop recursed
forever. Beam's validator never followed links; the agent now matches it. A
symlinked *models* directory is therefore no longer walked at all: mount it
instead.

Two destructive routes are narrower than the parity table suggests.
`/delete-model` refuses a path that resolves to the storage root itself —
`"."`, `"./"` and `"models/.."` all pass the containment check because the root
contains itself, and the handler `rmtree`s what it is given — so the resolved
path is also `realpath`-compared against the root. `/delete-file` refuses a
directory and points at `/delete-model`; it no longer answers "Deleted <path>"
for a folder it walked past.

`/delete-model` answers **404 only when there is nothing left to sweep**: the
weights, the `.json` / `.preview.png` / `.sha256` sidecars and any pending
download must all be absent. Weights already gone with sidecars behind is a
normal interrupted delete, and answering 404 before the sweep orphaned those
files permanently (the validators skip sidecars by design).

### Other endpoints

The table above covers the storage parity surface only. The agent also serves its
runtime modes; routes belonging to a different `WORKER_MODE` answer 404 (or 503 in
`storage` mode, where inference is disabled by design), and every route except
`/health` requires the bearer token (or no auth at all under
`REMOTE_AGENT_ALLOW_INSECURE`).

| Endpoint | Mode | Purpose |
|---|---|---|
| `GET /health` | any (unauthenticated) | Liveness; no auth, no detail. |
| `GET /info` | any (token) | Mode, `inference_enabled`, storage roots, model-role status. |
| `POST /v1/chat/completions` | `llm`, `hybrid` | OpenAI-compatible completion: the worker's own llama-server, or `LLM_UPSTREAM_BASE` when set. |
| `GET /v1/models`, `GET /models` | `llm`, `hybrid` | Model catalogue (same registry the Modal app reads). |
| `POST /v1/decisions` | any (token) | Laya System 1 typed questions; 503 if the `laya` package is absent. This route has no storage-mode guard. |
| `GET /v1/voices` | `tts`, `hybrid` | Voice catalogue. |
| `POST /synthesize` | `tts`, `hybrid` | Speech synthesis. |
| `GET /ram-cache/status` | any (token) | RAM cache capacity against its budget. |
| `POST /ram-cache/prewarm` / `POST /ram-cache/evict` | any (token) | Stage a model into RAM / drop it. |
| `POST /vram/prepare`, `/vram/release`, `/vram/stop-llm`; `GET /vram/status` | any (token) | VRAM lease arbitration used by the `hybrid` engine (see `vram_manager.py`). |
| `POST /reconcile-backend` | any (token) | Ask the backend to reconcile this provider's models; needs `BACKEND_URL`. |
| `POST /shutdown` | any (token) | Stop the child processes this agent started (llama stack/server); the backend still owns the provider row. |
