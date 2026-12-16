# `deployables/` — cloud worker source for the Modal and Beam providers

These are the **deploy sources** for the three Modal apps and the six Beam
deployments that the backend's in-process engines talk to. They are not imported
by the backend, not run by the backend suite (two contract tests do read both
trees statically), and not built by the repo's compose stack: each one is
uploaded to someone else's cloud, built there, and reached over the network
through the Modal SDK or a URL. The backend side is
`backend_v2/services/engines/`; this directory is what is on the other end of
those calls.

The tree was deleted in `3a1a1203` ("Remove containerized provider workers;
provider_core moves to remote_agent") along with the container workers whose
only reason to exist was a `worker.py` HTTP app between the backend and these
deployments. Nothing in `backend_v2/` imports these files, but the engines
still name every class and function in here, so the tree was un-deployable
while it was absent: a fix to a Modal function could not be written, because
there was nothing to write it in.

## What is here

| Path | Cloud artifact | Engine that talks to it |
| --- | --- | --- |
| `modal/image/modal_app.py` | Modal app **`comfy-modal-stack`** | `backend_v2/services/engines/modal_engine.py` (`ModalEngine`) |
| `modal/tts/modal_app.py` | Modal app **`comfy-modal-tts`** | `backend_v2/services/engines/modal_tts_engine.py` (`ModalTTSEngine`) |
| `modal/llm/app.py` | Modal app **`tnh-llm`** (llama.cpp) | `backend_v2/services/engines/llm_engine.py` (`ModalLlamaCPPEngine`) |
| `beam/beam_app.py` | Beam deployments `comfy-gpu`, `comfy-storage`, `comfy-download`, `comfyui-extractor` | `backend_v2/services/engines/beam_engine.py` (`BeamEngine`) |
| `beam/llm_tts_app.py` | Beam deployments `comfy-llm`, `comfy-tts` | `backend_v2/services/engines/worker_transport_engines.py` (`BeamLLMEngine`, `BeamTTSEngine`) |
| `provider_worker_core/` | `provider_core` modules the 2026-10-08 slimming deleted | imported by the Modal image app, the Modal TTS app, and `beam_app.py`; `modal/llm/app.py` imports `remote_agent/provider_core` instead, and `beam/llm_tts_app.py` imports neither |

`modal/llm/app.py` is the odd one: its registry (`registry.py` +
`models.json`) is shared with the backend's `llm_router` and with
`remote_agent/llama_server.py`, so the registry stayed in
`backend_v2/modal_llm/` and this file resolves it by walking up to the repo root
— the same bootstrap the image and beam apps use. `bash scripts/deploy.sh llm`
is the shortest path to it; see `backend_v2/modal_llm/README.md` for the roles.

Supporting files: `modal/image/load_profiler_node/` and
`modal/image/memory_snapshot_helper/` are ComfyUI custom nodes packaged into the
Modal image (`tnh_load_profiler`, `memory_snapshot_helper`); `beam/workflow_executor.py`
is the ComfyUI executor shared by the GPU deployment (its Modal twin is inlined
at the top of `modal/image/modal_app.py`); `beam/models_utils.py` is the
listing implementation behind `POST /list-models`.

Engines are selected by provider **type** in
`backend_v2/services/engines/registry.py` / `engine_factory.py` (`modal`,
`modal_tts`, `modal_llm`, …); the app names above (`comfy-modal-stack`,
`comfy-modal-tts`) are the default `app_name` values a provider row can
override, not provider types.

## The name contract — enforced, not asserted

This section used to be a hand-written table claiming "every name below was
checked against both sides… all ten exist, and no engine looks up a name that
is absent here." It was false, and false in the way that mattered: the
`ModalLlamaCPPEngine` performed seven lookups against `tnh-llm` and the app
published none of them, so every LLM job on a `modal_llm` provider failed at
first dispatch while `check_health` reported the provider healthy. The LLM
engine was simply absent from the table.

Prose with file:line citations in it looks exactly like a verification and is
not one. It was the only documentation of the contract, so when the engine
gained lookups the table did not notice — and nothing executed either side.

It is now a test: `backend_v2/tests/test_deployable_contract.py`. It AST-parses
each engine for every `modal.Cls.from_name` / `modal.Function.from_name` call
and every method reached through the class handle, AST-parses each deployable
for what it actually defines, and asserts the difference is empty in both
directions. It also derives the served route table from each FastAPI deployable
and checks it against what the URL-based engines dial, and it compares
`registry.py`'s `app_name` default against the name the deployable publishes —
the check that catches a UI-created provider pointing at an app that does not
exist. Both sides are read from the real source, so neither the test nor this
file can drift away from the code without CI going red.

| Path | Cloud artifact | Engine |
| --- | --- | --- |
| `modal/image/modal_app.py` | `comfy-modal-stack` | `modal_engine.py` (`ModalEngine`) |
| `modal/tts/modal_app.py` | `comfy-modal-tts` | `modal_tts_engine.py` (`ModalTTSEngine`) |
| `modal/llm/app.py` | `tnh-llm` | `llm_engine.py` (`ModalLlamaCPPEngine`) |
| `beam/beam_app.py` | `comfy-gpu`, `comfy-storage`, `comfy-download`, `comfyui-extractor` | `beam_engine.py` (`BeamEngine`) |
| `beam/llm_tts_app.py` | `comfy-llm`, `comfy-tts` | `worker_transport_engines.py` (`BeamLLMEngine`, `BeamTTSEngine`) |
| `remote_agent/server.py` | the `remote_agent` sidecar | `remote_agent_files.py`, `direct_comfy_engine.py`, `worker_transport_engines.py` (`RemoteLLMEngine`, `RemoteTTSEngine`), `hybrid_engine.py` (`RemoteHybridEngine`: `/info`, `/vram/prepare`, `/vram/release`) |

`beam/llm_tts_app.py` is separate from `beam_app.py` because its contract is a
socket rather than a ComfyUI graph. `@realtime` binds one handler at a
deployment root with no path routing — the one `comfy_gpu` docstring records —
so `/llm` and `/tts` are `@asgi` FastAPI deployments, and `GET /health` on the
same host is what makes those two engines' health check a real probe instead of
a restatement of their own config.

`provider_worker_core` is a deliberate fork of `remote_agent/provider_core` and
should stay one: separate containers, separate deploy targets, no shared
runtime. What must not drift is the semantics both copies share, which
`backend_v2/tests/test_provider_core_parity.py` pins — it exists because
`get_file_size_cap()` had already disagreed between the two about what `0`
means, and the Beam guard read the wrong one as "reject everything".

## Worker runtime contract

Beyond names, the apps share a runtime contract that the engines rely on:

- **Output collection reads `images`, `gifs` and `videos`.** `VHS_VideoCombine`
  (the avatar-animation graph) reports its `.webp` result under `gifs`, and some
  nodes use `videos`. Reading only `images` made a completed animation look like
  a job that produced nothing.
- **A completed workflow with nothing collectable is a retryable error.** When
  ComfyUI reports the prompt complete but every `/view` fetch failed, the file
  moved, or the graph writes an output key the collector does not read, the
  image workers and Modal TTS answer `{"status": "error", "retryable": true}`.
  Answering `success` with an empty list marked the job COMPLETED at 100%,
  retried nothing and improved the provider's health score for producing
  nothing; the Beam TTS twin already refused it.
- **An empty file is not a result.** The image, TTS and workflow workers refuse
  an empty collection; the Beam TTS command and the remote agent's
  `POST /synthesize` also check the produced clip's size, not just that the file
  exists. `TTS_COMMAND` that creates the output handle and exits 0 (`touch`, a
  CLI dying after `open`) used to answer `completed`/`ok` with a zero-byte clip,
  finalising the job green.
- **Uploads publish atomically, and honour the cap.** Every app that accepts
  uploads (Beam's storage app and all three Modal apps — image, TTS and LLM)
  writes `<path>.<hex>.uploading`, fsyncs and `os.replace`s. Writing at the
  destination truncates it first, and `validate_downloaded_file` only checks
  magic bytes, so an interrupted upload would leave a short file that still
  validated as good. Each app also enforces `get_upload_size_cap()`
  (`PROVIDER_UPLOAD_MAX_BYTES`, the container-side half of the contract in
  `backend_v2/services/engines/base.py`); a cap of `0` disables it.
- **`setup_models` reports what failed.** A seed download that errors is
  collected, not just logged: the Modal image app answers
  `{"status": "success" | "partial" | "failed", "downloaded": n, "errors":
  [{"path", "error"}]}`, the same vocabulary as the remote agent's `seed_errors`.
  An unconditional `{"status": "success"}` after logging a failure made
  `modal run …::setup_models` report a clean volume that had none of the
  required upscalers.
- **`/delete-model` refuses the storage root.** Containment alone accepts `"."`,
  `"./"` and `"models/.."` because the root contains itself, so the handler also
  `realpath`-compares the target against the root. Beam's storage app already
  did; the Modal image app, Modal TTS app and the Beam LLM/TTS deployment now
  do too.

The guards are pinned by the AST tests in
`backend_v2/tests/test_deployable_error_paths.py`, next to the name contract
above.

## Deploying

Use `scripts/deploy.sh`. It checks the preconditions for each target (CLI
present, credentials present) and then shells out to `modal deploy` /
`beam deploy`; this section is what it does, and why.

```bash
bash scripts/deploy.sh list            # what can be deployed from here
bash scripts/deploy.sh check           # preconditions only, deploy nothing
bash scripts/deploy.sh image --dry-run
```

There is also `POST /api/v2/providers/deploy`, which runs the same script from
the backend process when the backend serves on a host that has the vendor CLI.
`InProcessEngine.deploy()` itself is still a `{"status": "not_applicable",
"mode": "in_process"}` stub with no caller: the route shells out, it does not call
an engine. The route waits for the build (NDJSON progress with `stream: true`),
caps the output, allows one deploy at a time, and takes credentials from the
provider row named in the request — see `docs/scripts.md`. The `deploy_config` /
`deploy_state` JSON columns on a provider row remain a record of what is running,
not a trigger for it.

### Modal — image (`comfy-modal-stack`)

```bash
# Credentials: MODAL_TOKEN_ID / MODAL_TOKEN_SECRET, read from the provider's
# env file (.env.modal-<provider-id>) or the process environment. HF_TOKEN /
# CIVITAI_TOKEN are optional (gated model downloads).
modal deploy deployables/modal/image/modal_app.py
```

Deploy from the repository root: the app packages `remote_agent/provider_core`
and `deployables/provider_worker_core` into the image, and it finds them by
walking up to the repo root. Deploying from the app's own directory resolves
those paths the same way, so either works, but the repo root is the one to use.

The build reads `MODAL_GPU_TYPE` (default `L4`) for **both** the runtime classes
and the image's CUDA build steps; `MODAL_BUILD_GPU_TYPE` overrides only the
build. Timeouts, concurrency, scaledown and the volume name
(`MODAL_VOLUME_NAME`, default `comfy-storage`) are all read at deploy time —
see the `MODAL_*` configuration block near the end of `modal/image/modal_app.py`.

### Modal — TTS (`comfy-modal-tts`)

```bash
# Same Modal workspace as the image app; no new account.
MODAL_TTS_APP_NAME=comfy-modal-tts modal deploy deployables/modal/tts/modal_app.py
```

(`scripts/deploy.sh tts` runs this, honouring `MODAL_TTS_APP_NAME`.)

Knobs: `MODAL_TTS_APP_NAME`, `MODAL_TTS_GPU_TYPE`, `MODAL_TTS_SCALEDOWN`
(default 300s), `MODAL_TTS_TIMEOUT`, `MODAL_TTS_MODEL_DIR`
(`/mnt/data/models/TTS`), `MODAL_VOLUME_NAME`. The two apps deliberately share
the volume so a TTS model downloaded once is visible to both.

### Modal — LLM (`tnh-llm`)

```bash
# Required once per Modal workspace: the app reads LLAMA_API_KEY from this
# secret, and every request is checked against it.
modal secret create tnh-llm-key LLAMA_API_KEY=<long-random-string>
modal deploy deployables/modal/llm/app.py     # or: bash scripts/deploy.sh llm
```

The app is llama.cpp (`llama-server` per role), not vLLM. It exposes no HTTP
surface of its own — the backend reaches it through the Modal SDK (`from_name`
on `tnh-llm`), so a deploy without the `tnh-llm-key` secret produces a provider
that deploys and then fails at its first call. `scripts/deploy.sh llm` does not
create or check the secret. Knobs are read from the deploy environment; see the
constants near the top of `modal/llm/app.py`.

### Beam

```bash
# NOT INSTALLED in this environment: pip install beam-client, then `beam configure`.
beam deploy deployables/beam/beam_app.py:comfy_gpu
beam deploy deployables/beam/beam_app.py:comfy_storage
beam deploy deployables/beam/beam_app.py:comfy_download
beam deploy deployables/beam/beam_app.py:comfy_extractor
beam deploy deployables/beam/llm_tts_app.py:comfy_llm
beam deploy deployables/beam/llm_tts_app.py:comfy_tts
```

`scripts/deploy.sh beam` runs exactly these six. The LLM and TTS deployments live
in `llm_tts_app.py` because their contract is a websocket, not a ComfyUI graph:
`@realtime` binds one handler at a deployment root with no path routing, so
`/llm` and `/tts` have to be `@asgi` FastAPI apps.

Run them **from the repository root**, and read this before you do: unlike the
Modal apps, `beam_app.py` adds no source to its images (`gpu_image`/`cpu_image` in `beam_app.py` are built from commands and pip packages
only), and every one of the four decorators `beam_app.py` uses (`@realtime`,
`@asgi` ×2, `@rest_api`) syncs the local working directory into the container,
with `deployables/beam/.beamignore` deciding what is excluded. So
`workflow_executor.py`, `models_utils.py`, `provider_core` and
`provider_worker_core` all have to be inside the directory you deploy from;
`llm_tts_app.py` additionally imports `remote_agent/llama_server.py` by its
repo-relative path.

**This is a change from the 2026-08 procedure**, which was
`cd provider_containers/image_worker/engines/beam && beam deploy beam_app.py`.
That worked because `provider_core` was a sibling; it is not any more, and the
deleted tree's own docs recorded this exact failure
(`ModuleNotFoundError: No module named 'provider_core'`). Deploying from the
repo root restores it, at the cost of syncing the entire checkout — extend
`.beamignore` (`**/node_modules/**`, `.git`, `__pycache__` are already there) if
the sync is a problem. The `sys.path` bootstrap in `beam_app.py` then finds
both packages by their repo-relative location, and falls back to this file's own
directory when there is no repo at all.

The backend side needs `BEAM_API_KEY`, `BEAM_WORKSPACE_ID` and the four
image-engine deployment URLs the deploy publishes (`BEAM_GPU_URL`,
`BEAM_STORAGE_URL`, `BEAM_DOWNLOAD_URL`, `BEAM_EXTRACTOR_URL`); a `beam_llm` or
`beam_tts` provider row instead takes that deployment's own URL as its
`gpu_url`. See `.env.example.provider.engines`.

### Deploy-time tuning knobs

Every constant below is read from the **deploying shell's environment when the
app is imported by `modal deploy` / `beam deploy`**, so a change needs a
redeploy to take effect. They live in one block near the top of each file; the
table is a summary, and the code is the source of truth.

| App | Knobs (default) |

Shared HTTP client (`provider_worker_core/http_client.py`, all deployables and
`remote_agent`): `PROVIDER_HTTP_MAX_CONNECTIONS` (10),
`PROVIDER_HTTP_TIMEOUT_SECONDS` (30.0), `PROVIDER_HTTP_MAX_KEEPALIVE` (5),
`PROVIDER_HTTP_RETRY_ATTEMPTS` (3), `PROVIDER_HTTP_RETRY_MIN_WAIT` (1.0),
`PROVIDER_HTTP_RETRY_MAX_WAIT` (10.0) — read at first client construction
(`_env_int`/`_env_float`), so a change needs a worker restart/redeploy.
|---|---|
| `modal/image/modal_app.py` | `MODAL_APP_NAME` (`comfy-modal-stack`), `MODAL_VOLUME_NAME` (`comfy-storage`), `MODAL_GPU_TYPE` (`L4`), `MODAL_BUILD_GPU_TYPE` (follows `MODAL_GPU_TYPE`), `MODAL_GPU_CPU` (2), `MODAL_GPU_TIMEOUT` (3600), `MODAL_GPU_MAX_CONTAINERS` (1), `MODAL_GPU_SCALEDOWN` (40), `MODAL_COMFYUI_STALL_TIMEOUT_SECONDS` (300), `MODAL_COMFYUI_HEALTHCHECK_TIMEOUT_SECONDS` (180), `MODAL_COMFYUI_MAX_RUNS_BEFORE_RESTART` (10), `MODAL_COMFYUI_CAPTURE_STALL_DIAGNOSTICS` (true), `MODAL_COMFYUI_STALL_DIAGNOSTICS_TIMEOUT_SECONDS` (8), `MODAL_COMFYUI_STALL_DIAGNOSTICS_MAX_CHARS` (12000), `MODAL_DOWNLOAD_TIMEOUT` (3600), `MODAL_DOWNLOAD_MAX_CONTAINERS` (5), `MODAL_DOWNLOAD_CPU` (2.0), `MODAL_DOWNLOAD_HTTP_TIMEOUT` (follows `MODAL_DOWNLOAD_TIMEOUT`), `MODAL_STORAGE_TIMEOUT` (300), `MODAL_STORAGE_MAX_CONTAINERS` (1), `MODAL_STORAGE_SCALEDOWN` (5), `MODAL_VALIDATE_TIMEOUT` (600), `MODAL_VALIDATE_MAX_CONTAINERS` (1), `MODAL_VALIDATE_MAX_CONCURRENT` (16). Fast tier (overhaul): `MODAL_FAST_GPU_TYPE` (`A100-40GB`), `MODAL_FAST_GPU_SCALEDOWN` (120) — read at class-definition time, so changing them needs a redeploy. (`MODAL_GPU_SCALEDOWN_SNAPSHOT` was removed in the overhaul; it no longer exists.) |
| `modal/tts/modal_app.py` | `MODAL_TTS_APP_NAME` (`comfy-modal-tts`), `MODAL_VOLUME_NAME`, `MODAL_TTS_GPU_TYPE` (falls back to `MODAL_GPU_TYPE`, then `L4`), `MODAL_TTS_CPU` (falls back to `MODAL_GPU_CPU`, then 2), `MODAL_TTS_SCALEDOWN` (300), `MODAL_TTS_MAX_CONTAINERS` (1), `MODAL_TTS_MAX_RUNS_BEFORE_RESTART` (10), `MODAL_TTS_TIMEOUT` (1800), `MODAL_TTS_HEALTHCHECK_TIMEOUT` (180), `MODAL_TTS_PORT` (8199), `MODAL_TTS_MODEL_DIR` (`/mnt/data/models/TTS`) |
| `modal/llm/app.py` | `LLAMA_API_KEY` (from the `tnh-llm-key` Modal secret, required), `MODAL_LLM_APP_NAME`/`MODAL_LLM_CLASS` on the backend side (`tnh-llm`); tune the roles in the file itself |
| `beam/beam_app.py` | `BEAM_VOLUME_NAME` (`comfy-storage`), `BEAM_GPU_TYPE` (`RTX4090`), `BEAM_GPU_CPU` (2), `BEAM_GPU_MEMORY` (`16Gi`), `BEAM_GPU_TIMEOUT` (3600), `BEAM_GPU_KEEP_WARM` (40), `BEAM_GPU_CONCURRENT` (1), `BEAM_STORAGE_CPU` (3), `BEAM_STORAGE_MEMORY` (`4Gi`), `BEAM_STORAGE_TIMEOUT` (600), `BEAM_STORAGE_KEEP_WARM` (10), `BEAM_STORAGE_CONCURRENT` (10), `BEAM_STORAGE_MAX_CONTAINERS` (1), `BEAM_DOWNLOAD_CPU` (2), `BEAM_DOWNLOAD_MEMORY` (`4Gi`), `BEAM_DOWNLOAD_TIMEOUT` (1800), `BEAM_DOWNLOAD_HTTP_TIMEOUT` (follows `BEAM_DOWNLOAD_TIMEOUT`), `BEAM_DOWNLOAD_KEEP_WARM` (5), `BEAM_DOWNLOAD_CONCURRENT` (5), `BEAM_DOWNLOAD_MAX_CONTAINERS` (3). Fast tier: `BEAM_FAST_GPU_KEEP_WARM` (120). (`BEAM_GPU_TIMEOUT` was previously mislisted here as 600; the code default is `"3600"` — `beam_app.py:104`.) |
| `beam/llm_tts_app.py` | `BEAM_VOLUME_NAME`, `BEAM_LLM_DIR` (`llm`), `BEAM_TTS_DIR` (`tts`), `BEAM_GPU_TYPE` (`RTX4090`), `BEAM_GPU_CPU` (2), `BEAM_GPU_MEMORY` (`16Gi`), `BEAM_LLM_TIMEOUT` (1800), `BEAM_LLM_KEEP_WARM` (40), `BEAM_LLM_CONCURRENT` (1), `BEAM_TTS_TIMEOUT` (600), `BEAM_TTS_KEEP_WARM` (20), `BEAM_TTS_CONCURRENT` (4), `BEAM_TTS_MAX_INLINE_BYTES` (12 MiB) |

The Beam TTS deployment has no built-in synthesiser: it runs the operator's own
`TTS_COMMAND` (read at request time, with `TTS_TEXT`, `TTS_VOICE`,
`TTS_LANGUAGE` and `TTS_OUTPUT` in its environment), plus `TTS_DEFAULT_VOICE`,
`TTS_DEFAULT_LANGUAGE` and `TTS_COMMAND_TIMEOUT` (defaults to
`BEAM_TTS_TIMEOUT`). With `TTS_COMMAND` unset it rejects every request with a
permanent error rather than retrying.

**Beam TTS audio returns inline.** The synthesised clip is read back under a
bounded cap (`BEAM_TTS_MAX_INLINE_BYTES`, 12 MiB default) and sent to the
backend as base64 `data` in the `completed` event's outputs; the backend
engine passes it through and the job finaliser writes the bytes to disk
directly. There is no output path to fetch — the Beam engine's file-stream
getter stays `NotImplementedError` by design, and a clip over the cap (or a
missing file) fails the job rather than truncating.

`BEAM_API_KEY` is also read *inside* the deployed Beam apps as the credential
that authenticates their `@realtime`/`@asgi` handlers, so it must be present in
the Beam deployment's environment, not only on the backend.

## This is a CLOUD artifact: reviving the source does not redeploy it

The live `modal-zetsuke` provider is running a Modal app **deployed on
2026-08-12**, from a revision whose source was deleted with the container tree.
Restoring the files in this directory changed nothing about what is running.
A redeploy is a separate, deliberate act — and it is not a no-op, because the
deployed build and this source disagree on the wire:

> `FileStorage.file_exists()` and `FileStorage.get_file_size()` existed in the
> 2026-08-12 build and **do not exist here**. `FileStorage.file_size()` and
> `FileStorage.read_file_range()` did not exist then and **are what
> `ModalEngine.get_file` calls today**. The swap
> happened in `0ece3eb6` (2026-09-26, "perf(providers): stream model files
> instead of materialising them").
>
> So `get_file` against the old deployment raises a Modal "method not found",
> and the provider still reports **healthy**, because `ModalEngine.check_health`
> probes only `list_models_with_metadata`, which has the
> same signature in both revisions. The health check cannot see this; the first
> symptom is a `get_file` failure on the backend side.

Before redeploying, diff the surface you care about against what is live:

```bash
git show 3a1a1203^:provider_containers/image_worker/engines/modal/modal_app.py \
  | grep -nE '^class |^async def |^def '   # the last revision before the tree was deleted
```

Everything else the engine calls — `ComfyUIStable`, `ComfyUISnapshot`,
`ComfyUINodeExtractor`, `FileStorage.read_file/put_file/delete_file/
list_directory`, `download_model`, `validate_models`, `setup_models`,
`list_models_with_metadata` — is identical in both revisions, so a redeploy of
the image app carries thirteen revisions of behaviour fixes to that file (29
across it and the provider_core modules it imports: download validation, artifact
sweeps, VRAM lifecycle unification, partial-download classification) and no
contract change beyond those two methods.

The TTS app's history has the opposite shape: the 2026-09-29 "fix(tts): the TTS Modal app could not be imported, so it could
not be deployed" change means a
deployment from before that date could not have succeeded at all. Its source
here is the fixed revision.

## `provider_worker_core/`, and the drift it invites

The apps import `provider_core`, which now lives at
`remote_agent/provider_core/` — its only consumer is `remote_agent/server.py`,
and the 2026-10-08 slimming removed everything the deployables need:
`comfy_lifecycle` and `model_scan` were deleted outright, and the shared
`http_client` was cut down to a ~55-line stub holding `get_file_size_cap` while
`responses.outcome` was dropped.

`deployables/provider_worker_core/` restores exactly those, as of the revision
before `3a1a1203` (`3a1a1203^`), and
nothing else. Three of the four are whole modules the apps had no reason to
touch (`comfy_lifecycle`, `model_scan`, `http_client`); `responses.py` is a
fork of the live one that still exists upstream. **A bug fixed in
`remote_agent/provider_core/` is not fixed here.** The two copies no longer
share a test suite, so copy the change across deliberately. Do not grow this
package: anything the live `provider_core` still exports should be imported from
there instead.

This is not hypothetical: `model_scan.scan_model_directory` follows directory
symlinks (`entry.is_dir()`), so a looping link under the storage root recursed
until `RecursionError`. The deployed copy now visits each `realpath` once, which
breaks the cycle but still descends into a legitimately linked directory (the
`models/checkpoints -> /data/checkpoints` layout some installs use).

Each app resolves both packages explicitly at import time rather than assuming
they are siblings — see the bootstrap at the top of `modal/image/modal_app.py`,
`modal/tts/modal_app.py` and `beam/beam_app.py`. The deleted layout
required `provider_core` to sit next to the app file, and that assumption was
what made the tree un-deployable once the container layout changed. On Modal the
packages are copied into `/root` beside the uploaded module, which is why
`sys.path[0]` resolves them in the container and no `PYTHONPATH` is needed;
`image_download` (`modal/image/modal_app.py`) is the exception and keeps
`PYTHONPATH=/`.

## Lint

`deployables/ruff.toml` mirrors `backend_v2/ruff.toml`: pyflakes (`F`) only. The
single per-file exemption is `__init__.py` = `F401` (the package re-export
surface). `cd deployables && ruff check .` is clean.

## What is NOT here, and why

- **`provider_containers/llm_worker/engines/modal/modal_app.py` is not
  revived.** It was the vLLM LLM app and it is superseded: the LLM provider is
  now `deployables/modal/llm/app.py` (`tnh-llm`, llama.cpp, one `ChatLLM` class
  parametrized by model id) and lives in `deployables/modal/llm/` rather than
  inside `backend_v2/`. Nothing looks up the vLLM app name, class or
  functions any more. Do not resurrect it — see `backend_v2/modal_llm/README.md`.
- **`beam/client.py` is not revived.** It was the *backend-side* HTTP client for
  the Beam **container** worker; `backend_v2/services/engines/beam_engine.py` is
  its in-process replacement (it even documents itself as the "parity twin" of
  `client.py`). It also imports `provider_core.background` and
  `provider_core.base_client`, both deleted in `3a1a1203`.
- **`beam/worker.py` and `beam/Dockerfile` are not revived.** Both were the
  container deployment path and were already deleted upstream in
the 2026-08-01 "Remove unused Beam and Modal provider worker files" change; the same
  commit removed `image_worker/engines/modal/Dockerfile` and `modal/worker.py`.
  The cloud deployables are built by the SDK, not by a Dockerfile.
- **The image worker container's `worker.py`, its `Dockerfile`, and the
  `modal/`, `direct_url/`, `remote_comfy/` container clients are not revived.**
  All of it was the HTTP app between the backend and these deployments, replaced
  by `backend_v2/services/engines/` on 2026-10-08.
- **Everything deleted in `3a1a1203` for the same reason** — the provider
  router, background-task, deploy, SSE, ranged-read and model-scan modules that
  the container workers used. `model_scan` is the exception, and it is back
  above, because the deployables still call it.
- **`provider_containers/requirements-test.txt` and `provider_containers/tests/`
  are not revived.** They tested the container HTTP apps and the container
  clients, which are gone. The only test that still described a live contract
  (`tests/test_tts_modal_contract.py`) is now documentation: the table above.