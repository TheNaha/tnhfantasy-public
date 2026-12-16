# AGENTS.md

TNHFantasy is an AI fantasy engine with three pillars: **image generation** (ComfyUI run on serverless Modal/Beam workers), **roleplay chat** (SillyTavern-style, with agentic turns that can narrate scenes or generate images), and a **story sandbox**. All three share the **World Vault** data layer (Characters, Chats, Lorebooks, Stories, Personas) in PostgreSQL + pgvector. Design changes so they keep working across all three.

## Layout

- `backend_v2/`: FastAPI app (`api/main.py`). The flow is routes → services → repositories. Models and providers are in `services/engines/`, migrations in `infrastructure/migrations/steps.py`.
- `frontend_v2/`: React 19 + Vite + Zustand + React Query. Uses bun only.
- `deployables/`: the only source for the cloud workers (Modal `comfy-modal-stack`, `comfy-modal-tts`, `tnh-llm`, plus the Beam deployments). The backend does not import it. It has its own `ruff.toml`.
- `remote_agent/`: a separate worker runtime for Colab, remote ComfyUI, or a hosted agent. The backend reaches it through `external_worker`.
- `scripts/` (repo root): `preflight.sh`, `deploy.sh`, `generate_api_docs.py`. `backend_v2/scripts/` holds one-off maintenance and migration scripts.

## Commands

```bash
# New host: create the external `metrics`/`proxy` networks first, otherwise compose fails with an unrelated-looking error
bash scripts/preflight.sh
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -V -d
# Containers: tnhfantasy-backend, tnhfantasy-frontend, tnhfantasy-db. The dev override mounts ./backend_v2:/app and the repo at /comfyui.
# Without the dev override, code edits do NOT reach the running backend.

# Backend tests: prefer running them inside the container (it has the right deps, /comfyui mount and Postgres)
docker exec tnhfantasy-backend python -m pytest -q tests/test_job_service.py
docker exec tnhfantasy-backend python -m pytest -q tests/test_job_service.py::test_create_job_returns_job
# Lint on the host:
cd backend_v2 && ruff check .

# Frontend (from frontend_v2/)
bun run lint && bun run test && bun run build   # == `bun run verify`, the same order CI uses
bun run test -- src/path/to/file.test.jsx       # single file
bun run test:e2e                                 # Playwright; starts its own dev server on 5174

# Backend only, outside Docker (from backend_v2/)
.venv/bin/uvicorn api.main:app --host 127.0.0.1 --port 8002 --reload
```

- Bind the backend to loopback, never `0.0.0.0`. The API has no authentication, so a wildcard bind exposes `DELETE /api/jobs` and every other route to the LAN. Use `COMFY_BACKEND_BIND=<address>` to publish on one named address.
- The frontend runs on port **5174**, not 5173.
- The frontend is **bun only**. The preinstall guard (`scripts/enforce-bun.cjs`) rejects npm, pnpm and yarn.

## Testing gotchas

- `pytest.ini` sets `addopts = -v --tb=short -n auto` (xdist, one worker per core). The full suite (~4,600 tests, ~6 min at `-n 2`) has OOM'd this host at `-n auto`. Run targeted files, use `-n 2` for a full run, and never run vitest at the same time as backend pytest.
- Unit tests use in-memory SQLite. Postgres/pgvector tests (`test_migration_indexes_exist.py`, `test_schema_column_drift.py`, `test_pgvector_integration.py`, …) run only when `PGVECTOR_TEST_URL` is set, as it is in CI.
- Tests that create DB sessions must override **both** `api.deps.get_session` and `infrastructure.database.get_session` (see `tests/conftest.py`). An autouse fixture redirects `get_session_sync()` and rebinds it in every module that already imported it. Use the `session` fixture and never open your own session, or the test hits the real DB.
- Tests that read files outside `backend_v2` (`docs/`, `frontend_v2/e2e/`, `remote_agent/`) locate the repo root through `tests/repo_paths.py`: ancestors, then `TNH_REPO_ROOT`, then `/comfyui`.
- `docs/api.md` is **generated**, and `tests/test_api_docs_contract.py` checks it for drift. After you change any router, run `cd backend_v2 && .venv/bin/python ../scripts/generate_api_docs.py`.
- Contract tests that fail on purpose:
  - `test_deployable_contract.py` AST-checks `services/engines/` against `deployables/` in both directions.
  - `test_provider_core_parity.py` pins the fork between `deployables/provider_worker_core` and `remote_agent/provider_core`. Do **not** unify the two.
- Frontend `vi.mock` factories must list every hook the page imports. Page tests also need a `confirmationStore` mock.
- `ruff.toml` selects `F` only, and F401 is on. Each `# noqa: F401` needs a stated reason (a re-export, a star-import consumer, or a `patch()` string target). Per-file exemptions are limited to `__init__.py` (re-export surface) and `tests/**` (F811); do not widen them. Running ruff from the repo root reports ~450 unrelated style errors, so run it from `backend_v2/`.

## Backend conventions

- Services take a request-scoped `Session` and create their repositories internally. Routes get dependencies only through `api/deps.py`.
- Raise errors from the `ComfyError` hierarchy in `core/exceptions.py`, not ad hoc `HTTPException`. Emit events through `core/events.py` (`emit_job_event`). There is no `download.*` event family: model-download status is polled.
- Config precedence: `COMFY_*` env vars > `config.json` > `DEFAULT_CONFIG` in `config.py`.
- Python models use `metadata_`, which is aliased to `metadata` in API payloads.
- Migrations: there is no Alembic. Append a `MigrationStep(version=..., apply_fn=...)` in `infrastructure/migrations/steps.py`. Steps run once at startup and are recorded in `schema_migrations`.
- A new World Vault route must be registered in `api/routes/world_vault/__init__.py`.
- Request models like `UpdateStoryRequest` and `UpdateChatRequest` whitelist their fields explicitly. A field must be declared on the model **and** listed in the route's `allowed` set — an undeclared field is invisible to `model_dump(exclude_unset=True)` and an unlisted one is dropped, both silently. Sending `null` clears a nullable field; an explicit `null` for a NOT NULL column is a 422 (characters, scenarios, voices, personas) or ignored as "leave alone" (chats).
- In-place changes to a dict inside a `MutableList` do not persist. Reassign the column instead.
- A `Chat.state_snapshot` writer must start from `updater_service.snapshot_copy`, never `dict(chat.state_snapshot or {})`. The shallow copy shares its nested dicts with the ORM's loaded value, and `coerce_dict` / `coerce_dict_list` return the object they are given, so mutating a nested `world_clock` mutates the old value too: the new dict compares equal, the flush emits no UPDATE, and the write is silently lost (that is how a world tick answered "Day 4" while the clock stayed at Day 3).
- Deleting an output file is not only the file. `api/routes/files._soft_delete_assets` is the one choke point (single delete, batch delete, thumbnail self-heal, move-with-missing-source) and it also scrubs `StoryChapter.image_paths`, `Message.image_path`, `CollectionImage` rows and the sessions' denormalised count/cover. Add a new reference to the file there, not in a route.
- Startup re-enqueues PENDING and RUNNING jobs. Keep this behavior when you change lifecycle code.
- `LoadBalancer` keeps class-level state. Do not add more shared mutable globals, and do not fire off async tasks without tracking them.
- The chat pipeline is driven by a manifest: `services/chat_pipeline.py` (stages), `pipeline_runner.py`, `pipeline_stages.py`. Limits come only from `core/pipeline_limits.py`.

## Providers

- Execution is in-process only: `backend_v2/services/engines/` (contract in `base.py`). Never run ComfyUI inside the backend; inference always goes to a worker.
- Deploying a cloud worker is a host operation: `bash scripts/deploy.sh {list,check,image,tts,llm,beam,all} [--dry-run]` is the interactive path, and `POST /api/v2/providers/deploy` runs the same script synchronously (NDJSON when `stream: true`). Both need the vendor CLI and the script on the machine doing the deploy, so the API route is only usable when the backend runs on that host — never add a deploy path that shells out from a cloud-hosted backend.
- `modal_llm` (alias `modal_vllm`) runs llama.cpp, not vLLM.
- `enabled: false` on a provider means the user paused it on purpose (cost, billing, maintenance). Never treat it as broken, raise "needs attention" for it, or propose deleting it.
- Do not add a parallel provider cache or a standalone provider websocket hook. Provider data flows through `useProvidersPageData`.

## Frontend conventions

- Zustand holds UI state and drafts. React Query holds server data **and** realtime job/cache updates (`useJobsRealtime` writes `['jobs', …]`, provider events go through `useProvidersPageData`). Do not store server data in Zustand.
- Persist World Vault relationships (for example a Story's `character_ids` or `lorebook_ids`) through mutations like `updateStory.mutate`, not through transient UI state.
- Read `frontend_v2/STATE_MANAGEMENT.md` before changing state logic.
- In Docker, the Vite proxy target is `backend_v2`, not `localhost`. The fallback chain is `VITE_PROXY_TARGET` → `VITE_API_URL` → `http://localhost:8002`.

## CI

**Every workflow is manual only** (`workflow_dispatch`, started from the Actions tab). Nothing runs on `push`, `pull_request` or `release`, so no change can spend CI minutes automatically — this was deliberate, to stay off the Actions billing limit. Run the checks locally instead (`bun run verify`, `docker exec tnhfantasy-backend python -m pytest`). The workflows themselves are unchanged:

- `backend-tests.yml`: Python 3.13, ruff (backend + deployables), pytest, with a pgvector service. Formerly triggered by `backend_v2/**`, `docs/api.md`, `deployables/**`, `remote_agent/**`.
- `frontend-tests.yml`: lint, then vitest, then build. Formerly `frontend_v2/**`.
- `frontend-e2e.yml`: chromium + mobile-chromium Playwright. Formerly `frontend_v2/**`, `backend_v2/**`.
- `provider-tests.yml`: `compileall` of the remote agent plus the backend/frontend/agent image builds. Formerly `remote_agent/**`, `scripts/**`, `docker-compose*.yml`.
- `build-agent-binaries.yml`: matrix build of the standalone agent on Ubuntu and Windows. Formerly also on `release: published` and on `remote_agent/**`.
- `secret-scan.yml`: gitleaks. Formerly every PR and every push to `master`.

Never commit checkpoints, outputs, or `.env` / `.env.*` files. Only `.env.example*` is tracked. The repo root holds several real `.env.*` files with credentials, and gitignore is the only thing keeping them out.

## Docs

- `docs/STATUS.md` is the running status log; its newest measurements are from 2026-11-01 and the sections below that describe dated passes are historical. The newest code audit is `docs/maintenance/audit-2026-12-14.md` (the 12-13 audit file was deleted by the roleplay overhaul and survives only in git history; baseline/result in that file) — before it `docs/maintenance/audit-2026-12-10.md` (baseline `016678a2`, result backend 4,768 passed / 7 skipped; frontend 2,224 / 262 files; 313 paths at its HEAD, 324 after the living-world feature). The newest documentation audit is `docs/.audit/docs-audit-2026-12-16.md` (re-measured at HEAD `53e06a9e`: backend 4,816 passed / 9 skipped; frontend 2,157 passed / 259 files; 343 paths / 434 ops — the roleplay overhaul surface); the prior pass is `docs/.audit/docs-audit-2026-12-11.md` (4,783 passed / 7 failed / 9 skipped, frontend 2,223 passed / 10 failed / 264 files at `da983892`); before it `docs/.audit/docs-audit-2026-12-10.md` (4,745 passed / 7 skipped, frontend 2,224 / 262 files at `016678a2`); the pass before that is `docs/.audit/docs-audit-2026-12-09.md` (4,733 passed / 7 skipped, frontend 2,221 / 262 files at `c36a1547` — the 12-08 audit's 14 stale-test failures are fixed at that HEAD), before it `docs/.audit/docs-audit-2026-12-08.md` (4,660 passed / 14 failed / 7 skipped at `16adb6c8`; frontend 2,195 / 258 files), and before that `docs/.audit/docs-audit-2026-12-07.md` (4,621 / 7 failed / 7 skipped at `7e773d28`; frontend 2,187 / 257); the prior consolidated reference is `docs/audit-2026-11-02.md` (root `docs/audit-2026-11-*.md` and `docs/.audit/docs-audit-*`). Each audit supersedes the earlier ones for every item it marks fixed.
- Commit hashes cited by old audits often do not resolve: history was rewritten for the public remote. Treat them as labels, not references.
- `docs/audit-2026-11-*.md` (root) and `docs/maintenance/audit-2026-11-*.md` are historical audits; `docs/features/` holds planning drafts. There is no `docs/archive/` in this checkout.
- `.github/instructions/backend.instructions.md` holds backend rules scoped to `backend_v2/**`.
- `deployables/README.md` maps each deployable to its engine. `docs/provider-architecture.md` explains which tree runs where.
