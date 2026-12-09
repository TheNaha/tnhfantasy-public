# Architecture Overview

TNHFantasy is an **AI fantasy engine** with three pillars sharing one data layer:

1. **Image generation** — ComfyUI workflows dispatched to serverless workers (Modal, Beam) or a remote ComfyUI sidecar.
2. **Roleplay chat** — SillyTavern-style character chats with an agentic, multi-turn pipeline (triage → act → audit → update → illustrate → chain).
3. **Story sandbox** — an AI Dungeon–style interactive document editor (chapters, branches, illustrations).

All three share the **World Vault** data layer (Characters, Chats, Lorebooks, Stories, Personas, Worlds, Locations, Scenarios, Voices, Memories) in **PostgreSQL 16 + pgvector**. The design rule is that any change must keep working across all three pillars.

---

## Stack at a glance

| Layer | Lives in | Technology | Role |
|---|---|---|---|
| Frontend | `frontend_v2/` | React 19 + Vite + Zustand + React Query | UI, gallery, chat workspace, story sandbox, provider management |
| Backend | `backend_v2/` | FastAPI + SQLModel + Python 3.13 | Orchestrator: routes → services → repositories |
| In-process engines | `backend_v2/services/engines/` | Python (modal/beam SDKs, httpx) | Execute inference against provider workers; never run ComfyUI locally |
| Cloud worker source | `deployables/` | Modal apps + Beam deployments | What runs in Modal/Beam on the other end of the engine calls |
| Remote agent sidecar | `remote_agent/` | Python + ComfyUI host | Optional self-hosted GPU rig; backend reaches it over HTTP through the remote engines |
| Database | `data/pgdata` (compose `db` service) | PostgreSQL 16 + pgvector | The World Vault — jobs, providers, characters, chats, stories, assets |

The backend is the only **user-facing** HTTP surface. The remote agent is also a
FastAPI app (its own host, its own token) and the Beam deployables expose HTTP
and WebSocket endpoints, but nothing in this stack's UI talks to them: engines
call them from inside the backend. The Modal deployables have **no** HTTP surface
at all — they are invoked through the Modal SDK (`Function.from_name` /
`Cls.from_name`). The frontend is a static bundle plus a dev server that proxies
`/api`.

---

## The backend — request flow

The backend follows a strict layering:

```
Client (HTTP / Socket.IO)
    ↓
api/routes/*.py          — FastAPI routers, whitelisted request models
    ↓
api/deps.py              — Depends(get_session), service constructors
    ↓
services/*.py            — JobService, JobProcessing, ProviderService, etc.
    ↓
infrastructure/repositories/  — one SQLModel repo per domain table
    ↓
PostgreSQL + pgvector
```

Key conventions:

- **Services take a request-scoped `Session`** and build their repositories internally. Routes only get dependencies through `api/deps.py`.
- **Errors** come from the `ComfyError` hierarchy in `core/exceptions.py`, not ad hoc `HTTPException`.
- **Events** flow through `core/events.py` (`emit_job_event`) and reach the frontend over Socket.IO on `/socket.io`.
- **Config precedence:** `COMFY_*` env vars > `config.json` (runtime-editable via the Settings UI, written atomically) > `DEFAULT_CONFIG` in `config.py`.
- **No Alembic.** Migrations are appended as `MigrationStep(version=..., apply_fn=...)` in `infrastructure/migrations/steps.py`, run once at startup and recorded in `schema_migrations`.
- **Python models use `metadata_`**, aliased to `metadata` on the wire.
- **Multi-worker is supported.** `--workers N` (or `COMFY_UVICORN_WORKERS`/`WEB_CONCURRENCY`) no longer refuses to boot; the backend logs a warning instead. Job dispatch is safe under `FOR UPDATE SKIP LOCKED`, and WebSocket events cross processes via the Postgres NOTIFY bus (`tnhfantasy_job_events`), so each worker re-broadcasts to its local Socket.IO clients. Boot-time side effects (migrations, scheduler, recovery) run N times but are advisory-locked/idempotent. Single worker remains the documented default and the safest choice on small hosts.

### Startup sequence (`api/main.py` lifespan → `api/lifecycle.py` `startup_application`)

1. Initialize the database and run schema migrations; clean up provider-state artifacts. Set the job-processor resolver, start the asset-migration relocation thread (`asset_migration` runs off the startup path), configure the worker pool, and reset interrupted reconciliations.
2. Publish the known-provider-host set (used for outbound token attachment); its
   60 s refresh timer is registered with the scheduler in step 6, not here.
3. Start the job queue and the provider-monitor background task.
4. Start provider telemetry polling.
5. Recover PENDING/RUNNING jobs (handles restarts — ordering is load-bearing; post-processing jobs are finalised before the sweep re-enqueues active ones).
6. Start the scheduler: provider-host refresh (60 s), vacuum, preview prefetch, data cleanup, job reaper, idle simulation (opt-in), CivitAI full resync (172800s) + randomized incremental resync (300s, batch 5), in-process reconciliation (7200 s).
7. Start the Socket.IO broadcast task and the cross-process dispatch listener (one Postgres LISTEN thread that hands each claimed `worker_dispatch` row to a bounded pool of `COMFY_DISPATCH_POOL_SIZE` threads, default 8).
8. Start world integration.

The full phase list (with `startup_init` phase markers) is the source of truth in `api/lifecycle.py`; `backend.md` keeps the expanded version.

---

## The three pillars

### 1. Image generation

`POST /api/jobs` → `JobSubmissionService.create_and_enqueue_job`
(`services/job_submission_service.py`) → `JobService.create_job` →
`queue_manager.enqueue` → a worker coroutine claims the row → `execute_job()`
(`services/job_runner.py`) → `engine.inference` (an `InProcessEngine`) runs the
ComfyUI workflow over HTTP/WebSocket → results saved → `asset_reconciler` writes
thumbnails, blurhash, and the `assets` row → `job.status = COMPLETED` → WebSocket
event → frontend gallery refresh.

Retries are a hand-rolled equal-jitter exponential backoff in
`job_runner` (`maybe_retry_current_provider`), not tenacity. 4xx is permanent (no
retry); 5xx/429/408 are transient.

Provider engines are selected by provider type in `engine_factory.py`. Provider *selection* (which healthy provider gets a job) is the load balancer's job, filtered by capability (`provider.serves(task_type)`), not by category. Provider categories are `image`, `llm`, `tts`, and `hybrid` (a `hybrid` provider can serve several); execution shape is a separate axis — a provider's `transport` is one of `modal`, `beam`, `remote` or `direct`.

The backend never runs ComfyUI itself. Inference always goes to a worker. Cloud workers are usually deployed from the host CLI (`bash scripts/deploy.sh {image,tts,llm,beam,all}`); the same script is also reachable through `POST /api/v2/providers/deploy` (`stream: true` for NDJSON progress), which runs it synchronously on the host that serves the backend, taking credentials from a chosen provider row. Both paths require the vendor CLI and `scripts/deploy.sh` to exist on that machine.

### 2. Roleplay chat (the 6-stage pipeline)

The chat pipeline is **manifest-driven**, not hardcoded:

- `services/chat_pipeline.py` — the single source of truth. Six stages: **triage** → **act** → **audit** → **update** → **illustrate** → **chain**. Each stage names its owner (laya / actor / updater / illustrator / user), its executor, and its `next_stages`.
- `services/pipeline_runner.py` — walks the graph; nothing walks it by hand.
- `services/pipeline_stages.py` — the actual stage executors.
- `core/pipeline_limits.py` — every limit read by the code itself, so the LLM Studio manifest (`GET /api/v2/llm/pipeline`) cannot quote a number the pipeline doesn't enforce.

Limits (from `core/pipeline_limits.py`): `MAX_AUTONOMOUS_TURNS=4`, `MAX_CONTINUATION_ATTEMPTS=4`, `MAX_AGENTIC_IMAGES=2`, `MAX_ACT_OUTPUT_TOKENS=2048` (the Act stage's output cap — a default, so a chat/story sampler still wins), `MAX_AGENTIC_OVERRIDE=10` (the request-edge ceiling on the per-chat/per-story agentic budgets), `UPDATER_GATE_THRESHOLD=0.55`, `IMAGE_TRIGGER_THRESHOLD=0.65`, `DIRECTOR_TIMEOUT_SECONDS=15.0`, `DEFAULT_SCENE_GRAPH_BUDGET=4.0`.

Flow for one user message:

1. **Triage** (Laya, inline): picks the agent/variant, sets pacing, runs the Fate & Skill anti-godmoding check.
2. **Act** (actor, a job): the chosen persona generates the reply.
3. **Audit** (Laya, inline): completion check; truncated replies continue inline (continuation budget counts attempts).
4. **Update** (updater, a job): Statekeeper writes gated state deltas to the World Vault (mood, inventory, clock, location, relationships — only the gates that fired).
5. **Illustrate** (illustrator, optional job): the Illustrator agent authors a bounded scene spec (sampler, resolution, steps, LoRA, hires — not a raw ComfyUI graph) when a visual beat warrants it. Opt-in per chat.
6. **Chain** (Laya, deferred to the updater's completion hook): decides up to 4 autonomous turns or yields back to the user. Deferred so it reads the post-update snapshot.

The chat pipeline does **not** dispatch through the job queue for its Director
decisions — Laya calls its engines directly, out of band, with 15-second
timeouts. Its generative step (the stored pipeline's `generative_json` kind) does ask
the load balancer which LLM provider to use
(`get_next_provider(task_type="llm", track=False)`), but only as a routing
answer: it never dispatches a job and never occupies an in-flight slot.

### 3. Story sandbox

Chapters, branches, scenes, and illustrations built on the same World Vault entities as chat. Story actions (continue, rewrite, expand, summarize, illustrate, compile) go through the same LLM router and job system. `Chat.story_id` and `Story.chat_id` are nullable provenance columns — each direction is genuinely one-way.

Comic/webtoon export (`POST …/chapters/{chapter_id}/export-comic` → `services/comic_exporter.py`) is the one story action that is not a queued job: the route writes a job row purely for progress tracking (`metadata.source: comic_export`), returns `{job_id, status}`, and runs the pipeline in a background task with its own session. The pipeline splits the chapter into panels, submits one image job per panel, assembles `story.cbz` + `comic.yaml` + a `reader.html` that embeds its pages as `data:` URIs, registers the pages as assets, and finishes the job with a `download_url` on the `/api/view/{path}` file route (`output/` + the artefact path relative to `OUTPUT_DIR`). A worker-supplied **relative** panel path is untrusted input on a file the exporter opens and embeds, so it is contained with `core.upload_validation.resolve_path_within`; a path that escapes `OUTPUT_DIR` is dropped (warning `comic_panel_image_outside_output_dir`) and that page falls back to the placeholder. Absolute paths keep their documented meaning and are not rewritten. The panels are billed whether or not the assembly succeeds, so a failure here is a paid failure.

---

## Realtime

The backend mounts a Socket.IO ASGI app on `/socket.io`. Events from the `EventBus` (`core/events.py`) are broadcast into topic rooms derived from the event type's prefix — the closed set is `job`, `provider`, `model` and `reconciliation` (so `model.sync_*` shares the `model` room). The frontend joins rooms and writes into its React Query caches in realtime. See `docs/events.md` for the full taxonomy and the client/server protocol.

---

## Providers and engines

`backend_v2/services/engines/` is the **entire** provider layer now. The containerized provider workers were removed in the 2026-10-08 consolidation; `provider_core` relocated to `remote_agent/provider_core`, and `deployables/provider_worker_core` remains the copy the cloud apps import.

| Tree | Runs where | Imported by backend? | Deployed how |
|---|---|---|---|
| `backend_v2/services/engines/` | In-process, in the backend container | Yes — this *is* the provider layer | Nothing to deploy |
| `deployables/` | Modal and Beam cloud | Never | `bash scripts/deploy.sh <target>`, or `POST /api/v2/providers/deploy` |
| `remote_agent/` | Your own Docker host or Colab | Never | `docker compose` in that directory, or `agentctl.sh` |

The rule: **the backend never imports a deployable, and a deployable never imports the backend.** Everything crossing that line crosses it over the network. (The contract tests do read both trees — see `docs/provider-architecture.md`.)

Engine examples:
- `direct_url` + `remote_comfy` → `DirectComfyEngine`
- `openai_compat` + `ollama` → `OpenAICompatLLMEngine`
- `anthropic` / `google` → `AnthropicLLMEngine` / `GoogleLLMEngine`
- `modal_llm` (legacy alias `modal_vllm`) → `ModalLlamaCPPEngine` (runs **llama.cpp**, not vLLM)
- `beam_llm` / `beam_tts` / `remote_llm` / `remote_tts` →
  `worker_transport_engines.py` (Beam and remote-agent transports)
- `remote_hybrid` → `HybridRemoteEngine` (resolves a workload to a local or
  remote child engine per request)

Every LLM engine exposes `evaluate_decisions` (Modal, Beam, remote agent, and
the hybrid engine, which delegates to its LLM child), so `decision_service`'s
`hasattr` gate is meaningful on every transport rather than only on Modal and
Beam.

A contract test (`tests/test_deployable_contract.py`) AST-parses engines against deployables in both directions, so names can't drift. Another (`tests/test_provider_core_parity.py`) pins the deliberate fork between `deployables/provider_worker_core` and `remote_agent/provider_core` — do not unify them. `infrastructure/worker_registry.py` owns the other half of the provider picture: the worker WebSocket protocol, the in-memory/`provider_ws_connections` registry, and the cross-process dispatch listener.

### Backend ↔ external worker WebSocket (`external_worker` runtime)

A provider whose runtime resolves to `external_worker` (`services/provider_runtime.py`)
is served by a worker that connects **to** the backend — Colab, Kaggle or a
hosted agent — instead of being called over HTTP. The transport is
`GET /ws/worker/{provider_id}?token=…` in `api/routes/worker_ws.py`. The token is
the provider's `config["worker_token"]`, minted/rotated by
`POST /api/v2/providers/{provider_id}/worker-token` (returned once; minting again
invalidates the old one) and revoked by `DELETE` on the same path. It is compared
with `hmac.compare_digest`. A bad token closes the socket with code 4002, an
unknown provider with 4001.

Every frame is declared once in `infrastructure/worker_registry.py`, and both
halves of the socket build from those models:

| Direction | Frames |
|---|---|
| worker → backend | `heartbeat`, `job_started`, `job_progress`, `job_completed`, `job_failed`, `get_pending_models` |
| backend → worker | `connected`, `job`, `cancel_job`, `heartbeat_ack`, `pending_models`, `error` |

A frame the protocol does not declare is ignored rather than fatal. A worker
whose last heartbeat is older than `WORKER_HEARTBEAT_TIMEOUT_SECONDS` (90 s) is
treated as not connected; `is_worker_connected` also consults the shared
`provider_ws_connections` table so any process can answer for a socket held by a
sibling. On connect the backend pushes `pending_models` when the provider has
pending downloads, so a fresh worker does not wait for its first poll.

Dispatch crosses processes: the dispatcher writes a `worker_dispatch_outbox` row
and `NOTIFY`s the `worker_dispatch` channel; the process holding the socket
LISTENs, forwards the job, and writes the outcome to `worker_dispatch_result`.
The listener hands each claimed row to a bounded pool, `COMFY_DISPATCH_POOL_SIZE`
(default 8). Claiming the row is what stops any other process from taking the
job, so every failure after the claim must be reported, not skipped: a failed
worker lookup, slot claim or job-future tracking marks that job failed
(`worker_dispatch_result`), which the sender turns into a retryable
`ProviderCallError` immediately, and the listener moves on to the next
notification. A silent `continue` there used to leave the job claimed with
nothing dispatched (the sender polled out its full timeout), and a future-tracking
exception used to escape the per-job body and end the listener for every provider
the process holds. WebSocket routes are not in the OpenAPI schema, so the generated
index in `docs/api.md` cannot list this one.

---

## Data layer — the World Vault

One PostgreSQL database, no second store. Core entities, each with its own table, route and (where it has one) repository:

- `characters`, `chats`, `messages`, `lorebooks` + `lorebook_entries`,
  `stories` + `story_chapters` + `story_chapter_revisions` + `story_beats`,
  `personas`, `worlds` + `world_edges`, `locations`, `scenarios`,
  `voice_models`, `character_memories`, `agent_profiles`,
  `agent_prompt_variants`, `graph_layouts`

Message-level branches are not a table: a branch inside a chat is a `Message.branch_id`
value, with routes in `api/routes/world_vault/branches.py`. *Creating* a branch is a
fork, though: `POST /chats/{id}/branches` and `POST /stories/{id}/branches` mint a new
Chat/Story row plus a first-class `Timeline` (migrations 123–128;
`docs/backend.md` → "Timelines and tick clocks"). `agent_profiles` likewise has routes
but no repository of its own.

World membership is one indexed `world_id` on each member table (migration `090_world_membership_fks`), not arrays on the `worlds` row — one owner module, `services/world_ownership.py`. Membership is now **mandatory** (migrations 121/122): every member belongs to a world or to the one shared/freeform bucket world, which itself cannot be deleted. Cross-world references need a **crossover grant** (`world_ownership.py`): a `WorldEdge(relation="crossover")` between two worlds, enforced by the ungranted-reference gate on reads/writes (grant via `POST /worlds/{id}/crossovers`; deterministic genesis via `POST /worlds/crossovers/timeline` — see `docs/api.md` §Worlds).

`pgvector` powers semantic search over `LorebookEntry.embedding` (`Vector(384)`) and character memories. The database is not interchangeable with plain Postgres because of the extension.

Assets (output images) live on the filesystem under `data/output/{user_id}/{workspace}/YYYY/MM/DD/`; the `assets` table is the single source of truth for gallery listing, thumbnails, and statistics — the gallery is never built by scanning the tree. The one sweep that does `os.walk` (the asset relocation migration) runs off the startup path and no-ops once the output tree is partitioned.

---

## Conventions worth knowing (newcomer tripwires)

- **Whitelisted request models** (`UpdateStoryRequest`, `UpdateChatRequest`) — a field has to be declared on the model *and* added to the route's `allowed` set. Both misses are silent: `model_dump(exclude_unset=True)` cannot see an undeclared field, and an unlisted one is dropped after validation. `null` clears a nullable column; an explicit `null` for a NOT NULL column is a 422 on most World Vault update models (characters, scenarios, voices, personas, memories, locations, lorebooks, stories, worlds — `reject_explicit_null` in `api/routes/world_vault/update_guards.py`; the field lists are in `docs/api.md` → "Explicit null on update") and treated as "leave alone" on chats. `extra="forbid"` is set on several other models, so a misspelled field there is a 422, not a silent drop.
- **Bounded input** — batch id lists go through `core.upload_validation.require_batch_size` (400 `BATCH_TOO_LARGE`), list `limit` parameters declare `ge=1` (422 outside the range), and a nested list route for an unknown parent is a 404, not `[]`. The World Vault collection lists accept an optional `limit` (max `MAX_PAGE_SIZE` = 200) with `offset`, return the whole table when it is omitted, and answer 422 for `offset` without `limit`; truncation is advertised in `X-Total-Count`/`X-Has-More` headers, never by changing the array body (`api/routes/world_vault/list_pagination.py`). The contract is written down once in `docs/api.md` → "Input bounds and unknown parents" and "List pagination".
- **MutableList in-place dict mutation doesn't persist** — reassign the column instead.
- **ValidationError → 400**; `RequestValidationError` → 422 with `{error, code, detail}`.
- **A new World Vault route must be registered** in `api/routes/world_vault/__init__.py`.
- **Frontend state:** Zustand holds UI state and drafts; React Query holds server data *and* the realtime job/cache updates (`useJobsRealtime` writes the `['jobs', …]` caches). Don't store server data in Zustand. Persist World Vault relationships through mutations, not transient UI state. Read `frontend_v2/STATE_MANAGEMENT.md` before changing state logic.
- **Frontend is bun only** — the preinstall guard rejects npm, pnpm, and yarn. Dev port is **5174**, not 5173.
- **Backend binds loopback only** — never `0.0.0.0`. The API has no authentication.
- **`docs/api.md` is generated** — after changing any router, run `scripts/generate_api_docs.py` or `test_api_docs_contract.py` fails.
- **Ruff** selects F only (F401 on); every `# noqa: F401` needs a stated reason. Run `ruff check .` from `backend_v2/` (the repo root reports ~450 unrelated errors).
- **Never commit `.env*` files** — only `.env.example*` is tracked. Several real `.env.*` files with credentials exist at the repo root and are gitignored only by `.gitignore`.
- **Tests:** backend uses xdist (`-n auto`); the full suite has OOM'd this host — run targeted files and never run vitest concurrently with backend pytest. Postgres/pgvector tests need `PGVECTOR_TEST_URL`.

---

## Where to start

- **End-to-end flow:** `api/main.py` (lifespan + request flow) → `api/app_setup.py` (router mounting) → `api/routes/jobs.py` → `services/job_submission_service.py` / `services/job_service.py` / `services/job_processing.py` / `services/job_runner.py` → `services/engines/base.py` (engine contract).
- **Chat pipeline:** `services/chat_pipeline.py` (manifest), `services/pipeline_runner.py`, `services/pipeline_stages.py`, `core/pipeline_limits.py`; the Director is `services/decision_service.py` + `services/laya_runner.py`.
- **Worker connection:** `infrastructure/worker_registry.py` (WS protocol, registry, dispatch pool).
- **World Vault route:** `api/routes/world_vault/__init__.py` (where to register), matching repo in `infrastructure/repositories/`, service in `services/`.
- **Provider engine:** `services/engines/engine_factory.py` + an engine file (`modal_engine.py`, `beam_engine.py`, `worker_transport_engines.py`, …) + the deployable it talks to in `deployables/`.
- **Frontend:** `src/api/client.js` (how it reaches the backend), `src/store/useStore.js` / `worldVaultStore.js` (Zustand), `src/pages/` (React Query pages).

**Commands:**
- Backend lint: `cd backend_v2 && ruff check .`
- Backend tests: `docker exec tnhfantasy-backend python -m pytest -q <file>`
- Frontend: `cd frontend_v2 && bun run lint && bun run test && bun run build` (== `bun run verify`)
- Backend outside Docker: `cd backend_v2 && .venv/bin/uvicorn api.main:app --host 127.0.0.1 --port 8002 --reload`
