# Host scripts

Scripts at the repository root that operators run from the host — never from
inside a container and never from an HTTP route. Each one is a CLI tool with a
documented purpose, preconditions, and exit behaviour.

## `scripts/preflight.sh` — pre-deploy checks

Run before `docker compose up`, on a new host or whenever you want to verify the
stack will start cleanly.

```bash
bash scripts/preflight.sh          # check and create what is missing
bash scripts/preflight.sh --check  # report only, create nothing
```

What it does:

- **Docker networks** — creates the `metrics` and `proxy` networks if missing.
  `docker-compose.yml` declares both as `external: true`, so compose fails at
  network creation for every service if they are absent — with an error that
  names nothing useful.
- **Leftover provider env files** — notes `.env.modal-*`, `.env.llm-local`,
  `.env.tts-modal-hp196`, `.env.direct-url`, `.env.remote-comfy` as safe to
  delete (containerized providers were removed on 2026-10-09; engines now
  resolve credentials from provider rows + `COMFY_PROVIDER_ENV_PATH`).
- **Auth tokens** — verifies `COMFY_PROVIDER_TOKEN` is non-empty in `.env`.
  Both the backend and remote agents fail closed without it. The check reads the
  file only: a value exported solely in your shell is invisible to it, while
  compose does honour it. Also flags stale `PROVIDER_WORKER_TOKEN` /
  `COMFY_DISCOVERY_TOKEN` lines from the two-token era.
- **Network exposure** — fails on `COMFY_FRONTEND_BIND=0.0.0.0` or
  `COMFY_BACKEND_BIND=0.0.0.0` (the unauthenticated API on every interface).
  Also verifies `COMFY_BACKEND_BIND` is an address this host actually owns, so
  compose does not die with an opaque bind error.
- **Provider state** — reads providers from inside the backend container and
  reports how many are disabled and whether any LLM provider is enabled (chat
  is non-functional without one). This check needs a **running** backend, so a
  first run before `docker compose up` reports it as a failure and the script
  exits non-zero — that is expected, run it again after the stack is up.
- **Feature gates** — reports `COMFY_IDLE_SIM_ENABLED`,
  `COMFY_LB_HEALTH_CHECKS_ENABLED`, `COMFY_ASSET_MIGRATION_FORCE`,
  `COMFY_DB_POOL_SIZE/MAX_OVERFLOW/POOL_TIMEOUT`, `COMFY_WORKER_HOSTS`,
  `COMFY_DISCOVERY_ALLOWED_HOSTS`, `COMFY_UVICORN_WORKERS` and what each
  costs when unset.

Exit code is non-zero on any `FAIL`.

## `scripts/deploy.sh` — deploy cloud workers

The supported way to ship new code to Modal/Beam deployables, and the script
that `POST /api/v2/providers/deploy` runs when you ask the API instead. Run it on
the host; it `cd`s to the repo root itself, so it works from anywhere.

```bash
bash scripts/deploy.sh list                 # what can be deployed
bash scripts/deploy.sh check [target]       # preconditions only
bash scripts/deploy.sh image [--dry-run]    # Modal app comfy-modal-stack
bash scripts/deploy.sh tts [--dry-run]      # Modal app comfy-modal-tts
bash scripts/deploy.sh llm [--dry-run]      # Modal app tnh-llm (llama.cpp)
bash scripts/deploy.sh beam [--dry-run]     # all Beam deployments
bash scripts/deploy.sh all [--dry-run]      # every target whose check passes
```

Targets:

- `image` → `deployables/modal/image/modal_app.py` → Modal app `comfy-modal-stack`
- `tts` → `deployables/modal/tts/modal_app.py` → Modal app `comfy-modal-tts`
  (override with `MODAL_TTS_APP_NAME`)
- `llm` → `deployables/modal/llm/app.py` → Modal app `tnh-llm`. The name is
  hardcoded in that file (`APP_NAME = "tnh-llm"`); `MODAL_LLM_APP_NAME` only
  changes the name `deploy.sh` prints, so renaming a deployment also means
  editing the app and the provider row.
- `beam` → `deployables/beam/beam_app.py` + `deployables/beam/llm_tts_app.py` → 6 Beam deployments

The Modal apps find `remote_agent/provider_core` and
`deployables/provider_worker_core` by walking up to the repo root, and Beam syncs
the working directory into its containers — which is why the script normalizes
the working directory rather than trusting the caller's.

`POST /api/v2/providers/deploy` takes `{target, dry_run, provider_id, timeout,
stream}`. It resolves credentials from the provider row you name (or the first
enabled one whose transport matches), passes them to the child process through
the environment only, runs one deploy at a time process-wide, and caps the
output. With `stream: true` it returns NDJSON progress; otherwise it waits and
returns the result. It needs the vendor CLI and this script on the machine that
serves the backend, so a Modal-hosted backend cannot deploy. There is also
`GET /api/v2/providers/deploy/targets` and `GET /api/v2/providers/{provider_id}/logs` for
the last outcome.

See `deployables/README.md` for the name contract (enforced by
`tests/test_deployable_contract.py`) and `docs/provider-architecture.md` for
which tree runs where.

## `scripts/generate_api_docs.py` — regenerate the API reference

Regenerates the exhaustive route index in `docs/api.md` from the live
OpenAPI schema (`app.openapi()["paths"]`).

```bash
cd backend_v2 && .venv/bin/python ../scripts/generate_api_docs.py
```

The script writes `docs/api.md`, and the compose mount of the repo into the
backend container is **read-only** (`./:/comfyui:ro`), so run it on the host (or
copy the regenerated file out).

Run **after changing any router**. `tests/test_api_docs_contract.py` fails if
the documented surface drifts from the live one (every documented path must
exist, and coverage must not fall below 65%). The script replaces everything
between `<!-- BEGIN GENERATED ROUTE INDEX -->` and
`<!-- END GENERATED ROUTE INDEX -->` markers and leaves hand-written prose
untouched.

## `scripts/launch_modal_worker.py` — interactive Modal sandbox

Not part of the deploy path. It is run **through the Modal CLI**, not with
`python` (executing it directly only prints the module docstring):

```bash
modal run scripts/launch_modal_worker.py::jupyter --gpu A10G
modal run scripts/launch_modal_worker.py::worker  --gpu T4 \
  --token "$COMFY_PROVIDER_TOKEN" --backend-url http://<host>:8002
```

`::jupyter` opens a sandbox with a notebook server; `::worker` registers a
provider worker against the backend and takes `--netbird-setup-key` for the mesh
VPN. The app and volume names come from `MODAL_APP_NAME` / `MODAL_VOLUME_NAME`.
Use `scripts/deploy.sh` for deployments.

## `scripts/migrate_sqlite_to_pg.py` — data migration

A thin shim over `backend_v2/scripts/migrate_sqlite_to_postgres.py` (it inserts
`backend_v2` on `sys.path`). Both URLs are required:

```bash
python scripts/migrate_sqlite_to_pg.py \
  --sqlite-url sqlite:////abs/path/data/db/comfy.db \
  --pg-url postgresql://user:pass@host:5432/comfy [--dry-run] [--yes]
```

`--sqlite-url` falls back to `COMFY_SQLITE_DATABASE_URL` and `--pg-url` to
`COMFY_DATABASE_URL` (as the *target*); with either unset the script exits with
a usage error. Destination tables are truncated (`TRUNCATE … CASCADE`) before
the copy, so `--yes` is the confirmation, not a formality. Not part of normal
operation.

## `scripts/update_colab_notebooks.py` — notebook sync

Regenerates both Colab notebooks from the code in the script itself:

- `TNHFantasy_Colab_Worker.ipynb` and `TNHComfy_Colab_Worker.ipynb`, each written
  twice — at the repo root and under `remote_agent/` (four files).

`main()` seeds any missing copy from whichever exists, then rewrites cells 1–7
wholesale (environment/storage/GPU detection, config, clone, dependencies,
launch/sync, RAM dashboard, audio keep-alive). **Never edit the `.ipynb` files by
hand** — regeneration overwrites those cells. `backend_v2/tests/test_notebook_paths.py`
imports the generator's `build_cell_*` functions and fails if a notebook drifts
from them.

## `setup_jules.sh` — host-only dev run

Starts the backend and frontend without Docker, in one foreground process pair:
creates `backend_v2/.venv`, installs `backend_v2/requirements.txt`, runs
`bun install --frozen-lockfile` in `frontend_v2/`, sources the root `.env`, then
runs uvicorn on `${COMFY_BACKEND_BIND:-127.0.0.1}:8002` (with `--reload` unless
`COMFY_UVICORN_RELOAD=0`) and `bun run dev -- --host 0.0.0.0 --port 5174`,
killing both on exit. This path uses the SQLite default database, not the
Compose Postgres. See `docs/backend.md` for the manual equivalent.

> The frontend is started with `--host 0.0.0.0`. Because it proxies `/api` to
> the backend, that publishes the unauthenticated API on every interface the
> host has — the same exposure `COMFY_FRONTEND_BIND` exists to prevent. Use it
> on a machine you trust, or run the Compose stack instead. Flagged in
> `docs/.audit/docs-audit-2026-11-14.md`.

## Backend maintenance scripts (`backend_v2/scripts/`)

One-off maintenance and migration scripts, run from `backend_v2/`. None are part
of the request path or the deploy path.

### Data migrations

- `migrate_sqlite_to_postgres.py` — Migrates a SQLite World Vault into PostgreSQL.
  Takes `--sqlite-url` and `--pg-url` (or the `COMFY_SQLITE_DATABASE_URL` /
  `COMFY_DATABASE_URL` env vars); both are required and the run truncates the
  destination tables first. Use `--dry-run` to see the plan.
- `migrate_output.py` — Data migration for generated outputs.
- `migrate_unet_models.py` — Data migration for UNET models. Runs immediately;
  it parses no arguments.

### One-off maintenance

- `reindex_asset_loras.py` — Reindexes asset LoRA metadata.
- `backfill_download_urls.py` — Backfills download URLs. Its SQLite source
  defaults to `sqlite:///./data/comfy.db`, a latent inconsistency with
  `backend_v2/config.py`'s `sqlite:///./data/db/comfy.db` — pass the URL
  explicitly.
- `clean_preview_cache.py` — Scans the preview cache (`COMFY_PREVIEW_CACHE_DIR`,
  default `backend_v2/data/preview_cache`) and deletes corrupted image files.
  Runs immediately (no arguments).
- `benchmark_statistics.py` — Times detailed-statistics generation over a
  synthetic 200-job fixture in a temp directory, then removes it. Runs
  immediately (no arguments).

### Remote-agent helper

- `external_worker_client.py` — Reference client for the `external_worker`
  provider mode: connects to `/ws/worker/{provider_id}`, heartbeats, reports
  progress and answers dispatched `job` frames, doing no inference by default
  (`--handler` points at your own callable). Needs a token from
  `POST /api/v2/providers/{provider_id}/worker-token`; see
  `docs/architecture.md` for the protocol.

`migrate_unet_models.py`, `clean_preview_cache.py` and `benchmark_statistics.py`
ignore arguments and run immediately on invocation (no `--help`); the others
parse arguments through `argparse` and print `--help`.