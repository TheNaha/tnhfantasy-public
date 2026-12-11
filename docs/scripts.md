# Host scripts

Scripts at the repository root that operators run from the host. Most are CLI
tools with a documented purpose, preconditions, and exit behaviour; two are the
exception to the "host only" rule — `deploy.sh` is also executed by
`POST /api/v2/providers/deploy` inside the backend (which is containerised in
the compose stack), and `generate_api_docs.py` runs wherever a checkout and the
backend's dependencies exist.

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
  names nothing useful. An absent `tnhfantasy` network is only a note (compose
  creates that one).
- **Leftover provider env files** — notes the specific files
  `.env.modal-zetsuke`, `.env.modal-hp196`, `.env.modal-stepmania`,
  `.env.llm-local`, `.env.tts-modal-hp196`, `.env.direct-url` and
  `.env.remote-comfy` as safe to delete (containerized providers were removed on
  2026-10-09; engines now resolve credentials from provider rows +
  `COMFY_PROVIDER_ENV_PATH`). The list is fixed; another `.env.<provider_id>` is
  not reported.
- **Auth tokens** — verifies `COMFY_PROVIDER_TOKEN` is non-empty in `.env`. The
  backend attaches it as `X-Provider-Token` to outbound calls to known provider
  hosts and logs `provider_token_unset` when it is missing (the provider then
  answers 401); the remote agent enforces its **own** `REMOTE_AGENT_TOKEN`, and
  worker registration authenticates with the per-provider `worker_token`, not
  this value. The check reads the file only: a value exported solely in your
  shell is invisible to it, while compose does honour it. Also flags stale
  `PROVIDER_WORKER_TOKEN` / `COMFY_DISCOVERY_TOKEN` lines from the two-token
  era. A missing `.env` itself is a failure, so run the `.env` setup before this
  script, not after.
- **Network exposure** — fails on `COMFY_FRONTEND_BIND=0.0.0.0` or
  `COMFY_BACKEND_BIND=0.0.0.0` (the unauthenticated API on every interface).
  Also verifies `COMFY_BACKEND_BIND` is an address this host actually owns, so
  compose does not die with an opaque bind error.
- **Provider state** — reads providers from inside the backend container and
  reports how many are disabled and whether any LLM provider is enabled (chat
  is non-functional without one). This check needs a **running** backend, so a
  first run before `docker compose up` reports it as a failure and the script
  exits non-zero — that is expected, run it again after the stack is up.
- **Autostart path** — notes a leftover `HOST_BACKEND_PATH` (nothing reads it
  since containerized providers were removed) and a `COMFY_DATABASE_URL` line in
  `.env` (compose sets `POSTGRES_HOST=db`, which wins over it, so the file and
  the running backend disagree).
- **Feature gates** — reports `COMFY_IDLE_SIM_ENABLED`,
  `COMFY_LB_HEALTH_CHECKS_ENABLED`, `COMFY_ASSET_MIGRATION_FORCE`,
  `COMFY_DB_POOL_SIZE/MAX_OVERFLOW/POOL_TIMEOUT`, `COMFY_WORKER_HOSTS`,
  `COMFY_DISCOVERY_ALLOWED_HOSTS`, `COMFY_UVICORN_WORKERS` and what each
  costs when unset. Two of those are deliberately honest about the backend:
  `COMFY_DISCOVERY_ALLOWED_HOSTS` is labelled **NOT enforced** because nothing
  reads it (provider registration does not check hostnames), and the
  `COMFY_UVICORN_WORKERS` line says `>1` is supported — `api/main.py` logs a
  `multiple_uvicorn_processes` warning only, because dispatch uses
  `FOR UPDATE SKIP LOCKED` and events cross processes on the Postgres NOTIFY bus
  (`docs/architecture.md` → "Multi-worker").

Exit code is non-zero on any `FAIL`.

## `scripts/deploy.sh` — deploy cloud workers

The supported way to ship new code to Modal/Beam deployables, and the script
that `POST /api/v2/providers/deploy` runs when you ask the API instead. Run it on
the host; it `cd`s to the repo root itself, so it works from anywhere.

```bash
bash scripts/deploy.sh                      # no arguments is the same as `list`
bash scripts/deploy.sh list                 # what can be deployed
bash scripts/deploy.sh --help               # usage — the header comment (source lines 2–30)
bash scripts/deploy.sh check [target]       # preconditions only; no target checks image, tts, llm and beam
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
  editing the app and the provider row. The app needs the Modal secret
  `tnh-llm-key` (with `LLAMA_API_KEY`); nothing creates or checks it, so a
  deploy without it produces a provider that fails at its first call.
- `beam` → `deployables/beam/beam_app.py` + `deployables/beam/llm_tts_app.py` → 6 Beam deployments

The Modal apps find `remote_agent/provider_core` and
`deployables/provider_worker_core` by walking up to the repo root, and Beam syncs
the working directory into its containers — which is why the script normalizes
the working directory rather than trusting the caller's.

`check`/deploy resolves credentials in this order: already-exported
`MODAL_TOKEN_ID` + `MODAL_TOKEN_SECRET` (Modal) or `BEAM_API_KEY` (Beam), then a
`.env.<provider_id>` file when `PROVIDER_ID` is set, then `.env.modal-*` /
`.env.beam-*`, then `.env` — each candidate is sourced and the first file that
fills the pair wins. The Modal check fails when the pair is missing; the
Beam check fails when the `beam` CLI is missing **or** no key resolves —
neither `BEAM_API_KEY` nor a token in the CLI config
(`${BEAM_CONFIG_PATH:-~/.beam/config.ini}`) — so `check beam` exits non-zero
without credentials. `list` prints `beam -> 6 deployments` (four from `beam_app.py`,
two from `llm_tts_app.py`), matching what the `beam` target ships.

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
modal run scripts/launch_modal_worker.py::jupyter
modal run scripts/launch_modal_worker.py::worker \
  --token "$COMFY_PROVIDER_TOKEN" --backend-url http://<host>:8002
```

`::jupyter` opens a sandbox with a notebook server; `::worker` registers a
provider worker against the backend and takes `--netbird-setup-key` for the mesh
VPN. The GPU is pinned in each `@app.function` (`gpu="A10G"`) — there is no
`--gpu` flag; change the decorator to change the card. The app and volume names
come from `MODAL_APP_NAME` / `MODAL_VOLUME_NAME`. The agent is run with
`check=True`, so a non-zero agent exit (for example a missing
`REMOTE_AGENT_TOKEN` without `ALLOW_INSECURE`, which raises at startup) fails the
Modal function instead of returning success from a sandbox that serves nothing.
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
a usage error. A table whose SQLite source is non-empty is truncated
(`TRUNCATE … CASCADE`) and replaced; a table whose source is empty is skipped
and the PostgreSQL rows are left alone. `--yes` is the confirmation for the
replacement, not a formality.

**The table list is fixed** (`TABLES_TO_MIGRATE`): `providers`,
`load_balancing_config`, `load_balancer_state`, `jobs`, `models_v2`,
`model_versions`, `model_tags`, `model_files`, `model_images`,
`provider_version_status`, `prompts`, `collections`, `collection_images`. It
does **not** include the World Vault (`characters`, `chats`, `lorebooks`,
`stories`, `personas`, `worlds`, …), so this is a job/provider/model/prompt
migration, not a vault migration. Not part of normal operation.

## `scripts/update_colab_notebooks.py` — notebook sync

Regenerates the two canonical Colab notebooks under `remote_agent/` from the
code in the script itself:

- `remote_agent/TNHFantasy_Colab_Worker.ipynb` and
  `remote_agent/TNHComfy_Colab_Worker.ipynb` (the copies the Colab badge in
  `remote_agent/README.md` links to). The duplicate root copies were deleted
  on 2026-12-06 (`a18d6c4a`); the generator writes only this pair now.

`main()` seeds any missing copy from whichever exists, then rewrites the seven
(environment/storage/GPU detection, config, clone, dependencies, launch/sync,
RAM dashboard, audio keep-alive). **Never edit the `.ipynb` files by hand** —
regeneration overwrites those cells. `backend_v2/tests/test_notebook_paths.py`
loads the generator by path (`importlib.util.spec_from_file_location`) and calls
its `build_cell_*` functions, failing if a notebook drifts from them.

## `setup_jules.sh` — host-only dev run

Starts the backend and frontend without Docker, in one foreground process pair:
creates `backend_v2/.venv`, installs `backend_v2/requirements.txt`, runs
`bun install --frozen-lockfile` in `frontend_v2/`, sources the root `.env`, then
runs uvicorn on `${COMFY_BACKEND_BIND:-127.0.0.1}:8002` and
`bun run dev -- --host 0.0.0.0 --port 5174`, killing both on exit. `--reload` is
passed only when `COMFY_UVICORN_RELOAD` is exactly `1` (the default) — `0`,
`true` or an empty value all leave it off. This path uses the SQLite default
database, not the Compose Postgres. See `docs/backend.md` for the manual
equivalent.

> The frontend is started with `--host 0.0.0.0`. Because it proxies `/api` to
> the backend, that publishes the unauthenticated API on every interface the
> host has — the same exposure `COMFY_FRONTEND_BIND` exists to prevent. Use it
> on a machine you trust, or run the Compose stack instead. Flagged in
> `docs/.audit/docs-audit-2026-11-14.md`.

## Backend maintenance scripts (`backend_v2/scripts/`)

One-off maintenance and migration scripts, run from `backend_v2/`. None are part
of the request path or the deploy path.

### Data migrations

- `migrate_sqlite_to_postgres.py` — Migrates a SQLite job/provider/model database
  into PostgreSQL (the fixed `TABLES_TO_MIGRATE` list; the World Vault is not
  included).
  Takes `--sqlite-url` and `--pg-url` (or the `COMFY_SQLITE_DATABASE_URL` /
  `COMFY_DATABASE_URL` env vars); both are required. Tables with a non-empty
  source are truncated and replaced; empty source tables are skipped and their
  PostgreSQL rows left intact. Use `--dry-run` to see the plan.
- `migrate_output.py` — Data migration for generated outputs. Steps are flags:
  `--delete-thumbs`, `--delete-medium`, `--regenerate-thumbnails`,
  `--reorganize-images`, `--restore-mtime`, `--embed-metadata`,
  `--delete-sidecar`; `--all` turns every step on and `--dry-run` previews. The
  output root comes from `OUTPUT_DIR`. `--delete-sidecar` is **not** an
  independent step: it only runs inside the `--embed-metadata` pass, for images
  whose sidecar was embedded, so passing it alone prints usage and changes
  nothing. Inside the pass it deletes only the sidecars that actually embedded:
  an image whose embed failed keeps its sidecar, and the run prints how many it
  kept.
- `migrate_unet_models.py` — Data migration for UNET models. Runs immediately;
  it parses no arguments.

### One-off maintenance

- `reindex_asset_loras.py` — Reindexes asset LoRA metadata. Flags:
  `--batch-size`, `--limit`, `--after-id` (resume from an id), `--from-png`
  (first re-read asset metadata from PNG files, then reindex the refreshed DB
  rows), `--output-dir` (the PNG tree; read only together with `--from-png`),
  `--database-url`, `--dry-run`.
- `reset_roleplay_data.py` — **Roleplay-only reset** (added with the
  living-world feature). With **no arguments it is a dry run**: it counts
  rows and writes nothing. `--confirm` performs the wipe; `--reset-agents`
  additionally deletes `agent_profiles` / `agent_prompt_variants` /
  `laya_question_overrides` (engine-config tables are otherwise protected;
  note `--reset-agents` still never deletes `llm_model_capabilities`).
  It deletes the 20 roleplay tables in FK-safe order (director traces →
  worlds), preserves assets/sessions/collections/jobs/providers/models/
  prompts and the shared bucket world (re-seeded after the wipe, collections
  unlinked rather than deleted), counts the protected tables before **and**
  after (any drift ⇒ rollback + `RuntimeError`), and removes the avatar
  cache only if the directory passes `_is_safe_avatar_dir` (name-whitelisted,
  never the output dir). Run it inside the backend container:
  `python scripts/reset_roleplay_data.py [--dry-run|--confirm] [--reset-agents]`.
(The `backfill_download_urls.py`, `clean_preview_cache.py` and
`benchmark_statistics.py` one-offs were deleted in the 2026-12-06
pass-2 sweep — orphaned, referenced from nothing.)

### Undocumented helper with a CLI

- `backend_v2/infrastructure/image_processor.py` — has a `__main__`: `python
  infrastructure/image_processor.py <image-or-directory>` processes one image or
  every image in a directory and prints the thumbnail/blurhash result. It is a
  debugging tool, not part of the request or deploy path, and parses no flags.

### Remote-agent helper

- `external_worker_client.py` — Reference client for the `external_worker`
  provider mode: connects to `/ws/worker/{provider_id}`, heartbeats, reports
  progress and answers dispatched `job` frames, doing no inference by default —
  the handler is the built-in `_default_handler`, which logs
  `no_handler_configured_echoing_job` and returns an empty output list
  (`{"outputs": []}`), so a job "completes" with nothing in it. Adapt this file
  (or import it) to run real work. Flags: `--backend`
  (`ws://localhost:8002`), `--provider-id` (required), `--token` (required),
  `--heartbeat` (30 s), `-v`. Needs a token from
  `POST /api/v2/providers/{provider_id}/worker-token`; see
  `docs/architecture.md` for the protocol.

`migrate_unet_models.py`
ignores arguments and runs immediately on invocation (no `--help`); the others
parse arguments through `argparse` and print `--help`.