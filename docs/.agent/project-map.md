# TNHFantasy — Project Map

**Recorded commit:** `a419085d` (merge of `maint-pass-2026-12-05`)
**Commit date:** 2026-12-05
**Previous map:** `1079a568` (2026-11-19). Re-investigated every area changed by the 169 commits between them: LLM pipeline/structured output, job+model path, story pages, frontend shell/cache, infra/workers, World Vault CRUD. Unchanged claims were re-checked where cheap; anything not re-read is marked **unverified**.
**Working tree:** one modified file, `backend_v2/services/provider_client.py` (removes a shadowed `_LLMReducer`, passes the resolved model into the in-loop reducer; §8). Every other traced claim matches `a419085d`; the ~2,750-line WIP described in `audit-2026-12-05.md` is now committed as `f6f7803b`.

**Canonical live docs:** `docs/api.md` (generated route surface), `docs/backend.md` (job/LLM contracts), `docs/architecture.md`, `docs/maintenance/audit-2026-12-05.md` (newest audit). This map is a pointer table, not a guarantee. Paths are relative to the repo root.

---

## 1. What this is and who uses it

TNHFantasy is a self-hosted AI fantasy engine. One web app (frontend on port **5174**) over three pillars that share one data layer (the **World Vault**, PostgreSQL 16 + pgvector):

1. **Image generation** — ComfyUI workflows dispatched to a provider the load balancer picks (Modal, Beam, direct ComfyUI, remote agent).
2. **Roleplay chat** — SillyTavern-style messages with autonomous agentic turns: a director/triage layer, a statekeeper that edits world state, scene illustration, and multi-turn chaining.
3. **Story sandbox** — AI-Dungeon-style chapter/beat editor, AI continuations, branching, revisions, comic/webtoon export, public share links.

There is **no authentication**. The backend binds loopback or one named address (`COMFY_BACKEND_BIND`); never `0.0.0.0`. The user is a single owner running it on their own host/GPU rig.

Since the last map the biggest user-visible additions are: **streaming chat replies**, **structured LLM output** (`LLMResult`/`Usage`, JSON schemas for the Statekeeper and memory extraction), **Laya questions / Decision Trace** tabs in LLM Studio, **model autopopulate / batch resync**, **Image-to-Story**, **Batch Story**, **World Map**, **Relationship Timeline**, **Provider cost dashboard**, **Background Tasks** page, and error/retry states instead of silent empty screens.

---

## 2. Architecture overview

| Layer | Lives in | Technology | Role |
|---|---|---|---|
| Frontend | `frontend_v2/` | React 19, Vite, React Router 7, Zustand (UI/drafts), React Query (all server data + realtime writes), Socket.IO client | UI; bun only |
| Backend | `backend_v2/` | FastAPI, SQLModel, in-process provider engines, Socket.IO ASGI app | Only user-facing HTTP surface |
| Data | PostgreSQL 16 + pgvector | SQLModel tables, no ORM-level migrations | World Vault + jobs/providers/assets |
| Cloud workers | `deployables/` | Modal (`comfy-modal-stack`, `comfy-modal-tts`, `tnh-llm`) and 6 Beam deployments | Serverless inference; backend does not import this tree |
| Remote agent | `remote_agent/` | Standalone runtime for a Colab/ComfyUI host, `provider_core` | Optional GPU rig reached over HTTP/WebSocket |
| Scripts | `scripts/` | `preflight.sh`, `deploy.sh`, `generate_api_docs.py`, Colab notebook updater | Host operations |

**Communication:** browser ↔ backend over REST (`/api`, `/api/v2`) and Socket.IO (`/socket.io`). External workers attach on `/ws/worker/{provider_id}`. There is no SSE and no `download.*` event family; model download status is polled/emitted per job.

**Backend entry:** `backend_v2/api/main.py` (`lifespan` → `api/lifecycle.py::startup_application`, then `process_job` into the queue). `api/app_setup.py` mounts routers, CORS, gzip, security headers, exception handlers.

**Startup phases** (`startup_init phase=…` log lines are the source of truth): `database` (create_all + 116 `MigrationStep`s under an advisory lock) → `provider_state_cleanup` → `job_processor` → background `asset_migration` → `worker_pool` → provider-host reconciliation → `job_queue.start` → optional `warm_local_models` (`COMFY_WARM_LOCAL_MODELS`, skipped under pytest) → `provider_monitor` → `provider_telemetry` → `job_recovery` (`recover_post_processing_jobs` **before** `recover_pending_jobs`) → `scheduler` (host refresh 60 s, vacuum daily, preview prefetch, cleanup hourly, reaper 300 s, CivitAI resync, in-process reconcile) → `websocket` → `cross_process_dispatch` → `world_integration` → `startup_complete`. Shutdown reverses it; only SENT/CONNECTED/PRE_GENERATION/GENERATING jobs are re-queued.

**Route groups** (`api/routes/`): `gallery`, `jobs`, `generation`, `health`, `interrogate`, `models`, `models_external`, `nodes`, `prompts`, `providers`, `statistics`, `websocket`, `worker_ws`, `files`, `collections`, `settings`, `world_vault`.
World Vault registration (`api/routes/world_vault/__init__.py`) mounts: `/api/v2/characters`, `/chats` (plus branch routes under `/chats`), `/lorebooks`, `/memories`, `/scenarios`, `/personas`, `/worlds`, `/stories`, `/voices`, `/world-vault` (hub + timeline + graph + util), `/locations`, `/llm`, `/agents`, `/world-vault/onboarding`. LLM/agent routers are mounted **once** (not under `/world-vault`).

**Realtime:** in-process typed event bus (`core/events.py`); Socket.IO `AsyncServer` in `api/routes/websocket.py` re-broadcasts to rooms named after `EventType` prefixes. Cross-process fan-out is PostgreSQL `LISTEN/NOTIFY` on `tnhfantasy_job_events` (small origin-tagged payloads, reconnect backoff 1 s→30 s). Replay buffer 100; per-queue broadcast cap 500 dropping rather than blocking.

**Workers:** `api/routes/worker_ws.py` authenticates `?token=` against `provider.config["worker_token"]` (close 4001/4002), registers in memory + `provider_ws_connections`, and speaks the frame set declared in `infrastructure/worker_registry.py` (heartbeat, job_started/progress/completed/failed, get_pending_models; outbound job/cancel_job/...). Dispatch is a local future when possible, else an outbox row + `NOTIFY worker_dispatch` + wait on `worker_dispatch_result`. Heartbeat timeout 90 s.

**Frontend entry:** `frontend_v2/src/main.jsx` → `App.jsx`. One front door: `/` redirects to `/roleplay`. Routes are lazy; each is wrapped in an error boundary keyed so a crash resets on navigation; `/chat` and `/story` collapse param-only navigations so composers/modals survive. `GlobalHooks` owns job notifications, model-sync toasts, and the legacy-collection migration.

---

## 3. User-facing glossary

### Shell and navigation

- **Sidebar** — `components/Layout.jsx`. Groups and labels:
  - **Roleplay**: Home (`/roleplay`), Play (`/chat`), Stories (`/story`), World (`/worlds`), plus an **Expert tools** disclosure.
  - **Image generation**: Gallery (`/gallery`), Simple Generate (`/generate`), Batch Generate (`/batch-generate`), Prompt Library (`/prompts`), Img2Img (`/img2img`), Inpaint (`/inpaint`), Advanced (`/advanced`).
  - **Resources**: Installed Models, Discover Models, Providers, LLM Studio.
  - **System**: Background Tasks, Statistics. Footer: Quick search (⌘/Ctrl-K), Settings, Shortcuts.
  - **Expert tools** = `constants/navigation.js::EXPERT_TOOLS` (one shared list rendered by both the sidebar and the Roleplay front door): World Vault, World Architect, Characters, Personas, Activity, World Graph, Locations, Scenarios, Voices, Lorebooks, LLM Studio. A new entry must be added here, not hand-copied.
- **Command palette** — `components/GlobalCommandPalette.jsx`; `NAV_ITEMS` + `EXPERT_TOOLS` + quick actions. No `/worlds` row (see §8). Shortcuts in `hooks/useKeyboardShortcuts.js`.
- **Sidebar collapsed state** — localStorage key `tnh_sidebar_collapsed`.
- **Provider status panel** — footer/sidebar panel from `useProvidersPageData`; summarized by `utils/providerStatus.js`.

### Screens (`App.jsx` route → page), with alternate names

| URL | Page | What it is |
|---|---|---|
| `/roleplay` | `RoleplayWorkspace` | "Home", "Roleplay Home": launcher for chats and stories; hosts first-run onboarding; gallery-ish chat cards |
| `/gallery` | `Dashboard` | "Gallery", "dashboard": generated images, filters, sessions, queue/failure panels, lightbox |
| `/generate` | `SimpleGenerator` | "Simple Generate", "t2i" |
| `/img2img`, `/inpaint`, `/advanced` | corresponding generator pages | image-to-image, masked edit, raw/visual ComfyUI graph |
| `/batch-generate` | `BatchGenerate` | prompt-list batch generation, presets |
| `/chat`, `/chat/:chatId` | `ChatWorkspace` | "Play", chat workspace; send/stream logic lives in `contexts/ChatWorkspaceContext.jsx` + `hooks/useChatWorkspaceMutations.js`, not the page |
| `/story`, `/story/:id`, `/story/:id/chapter/:cid` | `StorySandbox` | "Stories", chapter/beat editor |
| `/read/story/:token` | `StoryReader` | public published-story reader (no nav) |
| `/characters` | `Characters` | cast, appearances, voices, lorebook links |
| `/personas` | `Personas` | "who you are": `{{user}}` name and global system prompt |
| `/lorebooks` | `Lorebooks` | lore entries injected into prompts |
| `/scenarios` | `Scenarios` | reusable starting situations |
| `/voices` | `Voices` (page title "Voice Models") | TTS/voice presets, narration voices |
| `/worlds` | `Worlds` | "World"/"Worlds"; renamed from Campaigns |
| `/world-architect` | `WorldArchitect` | onboarding/blueprint import: cards, PDFs, stories, crossovers, world tick |
| `/world-vault` | `WorldVaultHub` | "Search everything": counts, recent, relationships |
| `/world-graph` | `RelationshipGraph` | relationship graph |
| `/relationship-timeline` | `RelationshipTimeline` | two-character message chronology (URL-only) |
| `/world-map/:worldId?` | `WorldMap` | draggable pins on world map (URL-only) |
| `/locations` | `Locations` | places, imagery |
| `/activity` | `Activity` | renamed from "World Timeline": merged messages/chapters/memories/assets |
| `/image-to-story` | `ImageToStory` | one image → new Story + opening prose (URL-only) |
| `/batch-story` | `BatchStory` | one premise → N chapter openings (URL-only) |
| `/models/installed` | `InstalledModels` | "Model Manager", "Installed Models" |
| `/models/discover` | `DiscoverModels` | CivitAI/HF search and import |
| `/providers` | `Providers` | provider fleet dashboard |
| `/providers/cost` | `ProviderCostDashboard` | cost rollup (URL-only) |
| `/llm-studio` | `LLMStudio` | "LLM Studio": models, agents, pipeline, gates, traces |
| `/tasks` | `BackgroundTasks` | "Background Tasks", old `/settings/background-tasks` |
| `/statistics` | `Statistics` | usage stats |
| `/settings` | `Settings` | app/backend settings, system prompts, diagnostics |
| `/prompts` | `Prompts` | prompt library |

Aliases: `/avatar-gallery`→`/characters`, `/world-timeline`→`/activity`, `/campaigns`→`/worlds`, `/models`→`/models/installed`, `/settings/background-tasks`→`/tasks`.

### Chat concepts (what a user may call them)

- **Play / Chat** — message thread, composer, character/agent picker, branch switcher.
- **Director / Laya / System 1** — the pre-generation decision layer (`services/decision_service.py`, `laya_runner.py`). Its four-tier cascade: remote `/v1/decisions` → local CPU Laya → util-LLM JSON → heuristic.
- **Triage / Audit / Chaining** — pipeline stages. Triage runs before the reply, audit after, chaining decides another autonomous turn.
- **Gates / 16 Gates / Gate threshold** — the 16 statekeeper gate keys (`decision_schema.UPDATER_GATE_KEYS`); **55 %** is the updater gate threshold, **65 %** the illustration threshold, **40–60 %** the Laya uncertainty band where a syntax check decides.
- **Statekeeper / Updater** — LLM job that returns a gate-filtered state delta, applied to `Chat.state_snapshot`; sole writer of state, plus episodic memory extraction.
- **Illustrator Agent / autonomous images** — scene-image jobs triggered from the reply (max 2 per turn).
- **Autonomous turns / chaining** — up to 4; continuation attempts up to 4. Limits live only in `core/pipeline_limits.py`.
- **Agent / sub-variant / prompt variant** — `AgentProfile` (`/agents`) and `variant:<slug>` prompt/sampler bundles; selected per stage.
- **Decision Trace / Context Trace** — `DirectorTrace` rows and the message's `context_trace`; Studio's `traces` tab.
- **Laya questions / custom questions / directive** — `LayaQuestionOverride` rows editable in Studio; a custom question emits a `directive` crossing a threshold.
- **Narrate** — two different things: an LLM narrator turn (`request.narrate` / agent `narrator`) and a TTS narration of one message (`POST /chats/{id}/messages/{id}/narrate`).
- **Streaming reply** — Socket.IO `job.progress` deltas rendered by `hooks/useChatStreaming.js` (100 ms throttle, 300 s stall watchdog, phase labels from `JOB_STATUS`).

### Story concepts

- **Chapter, beat, prose** — beats are rows (`story_beats`); `story_chapters.beats` is a render cache, `content` is prose. Only `append_beat`/`write_beats`/`sync_from_rows`/`sync_chapter_prose` may write them.
- **Continue / retry / alternate** — Continue appends an LLM `story_continue` job; retry snapshots `pre_retry` and creates a new take in `alternates`; "select alternate" switches the active take.
- **Revision / restore** — manual snapshots (max 20/chapter); restore rewinds beats + prose.
- **Branch** — fork a new chapter at a beat anchor.
- **Export** — `ExportModal`: Markdown/JSON/EPUB, static comic/webtoon (PIL), and a **paid AI comic** job (`/export-comic` → CBZ/HTML with per-panel image generations). "Comic" is overloaded; see §8.
- **Publish / share link** — `POST /stories/{id}/publish` returns a `/read/story/:token` URL; public payload strips ids/beats/lorebooks.
- **World tick / compile to story** — in World Architect/onboarding: advance the world clock/character locations; compile a chat transcript into a Story.

### Model manager and providers

- **Installed** — `InstalledTab`: category strip, search, base-model/type/availability/NSFW/tag filters, storage breakdown, refresh, **Batch autopopulate**, **Resync all**, cleanup orphans, select-mode sync/delete, details modal with per-provider state and user tags.
- **Discover** — `DiscoverTab`: CivitAI/HF search, URL import, version picker, Install All.
- **Autopopulate** — match an installed file to a CivitAI model by sha256/filename and pull metadata/previews. **Resync** — re-apply CivitAI metadata in bulk (keeps user tags, deletes only `source='civitai'`).
- **Sync / install to provider** — per-provider model availability; `pending` then in-process download and reconciliation.
- **Providers page** — filters (All/Image/LLM/Voice/Hybrid/Needs Attention), search, transport sections, detail tabs Runtime / Active Jobs / Activity & Logs / Deploy Worker / Model Sync / Credentials / Diagnostics.
- **Cold / cooling / warm** — inferred Modal serverless lifecycle; "cold" does not mean dispatch is broken. **Needs attention** should not include `enabled:false` (owner-paused).

---

## 4. Key flows traced end to end

### A. Image generation (click → image in gallery)
1. Generator page (`SimpleGenerator`, `AdvancedGenerator`, …) reads its draft from `store/generatorStore.js` and calls `useGeneratorJob` → `useWorkflowBuilder(...)` / `useGenerationPreflight`.
2. `POST /api/generate` (`kind: guided|graph`, auto `Idempotency-Key`) → `api/routes/generation.py` compiles the workflow with `WorkflowBuilder` and calls `JobSubmissionService.create_and_enqueue_job`.
3. Submission resolves the provider, runs `ModelAvailabilityService.check_availability` (missing models → 400), `JobService.create_job` (PENDING, `JOB_CREATED`), then `queue_manager.enqueue` (`enqueued_at`, wakeup, `NOTIFY job_queue_wake`); the row is deleted if enqueue fails.
4. Pool claim: Postgres advisory lock + `FOR UPDATE SKIP LOCKED` + `queue_priority` ascending (0 interactive, 10 background, 100 keyless) + lease timeout.
5. `api/main.py::process_job` → `job_runner.execute_job` (FSM writes, retries with jitter/5xx cap, failover) → `engines/engine_factory` → `provider_client.call_in_process_image_provider` (`PRE_GENERATION`, `GENERATING`, progress).
6. `job_processing.finalize_successful_job` writes output + sidecar under `output/{user}/{workspace}/YYYY/MM/DD/`, then `finalize_persisted_job_outputs` → background `complete_when_ready`: `asset_reconciler.reconcile_asset` (thumbnail/blurhash/`assets` row) → `job.completed`.
7. Frontend `useJobsRealtime` → `invalidateGalleryAggregates`, `refetchNewestGalleryPage`, page-0 `setQueryData`, toast. Dashboard reads assets through `useGallery` (facet/search/sort/paginate) and renders via `utils/dashboardItems`.

### B. Model import, autopopulate, resync
1. Discover tab → `useCivitaiSearch` → `GET /api/v2/models/external/civitai`; import card → `POST /api/v2/models/` → `model_service`/`model_civitai_sync` create or add versions.
2. `ModelDownloader.trigger_download_to_providers` writes `pending` provider-version rows for model-managing in-process engines and starts `in_process_reconciliation`; its worker downloads under a semaphore and emits `MODEL_SYNC_*` (batch-scoped progress, not per-file bytes).
3. Autopopulate: `GET /models/autopopulate-pending` → per-model candidates (sha256 → filename id → filtered → unfiltered → progressive words) → `POST /models/{id}/autopopulate` or `/autopopulate-all`; >5 models runs in the background with `AUTOPOPULATE_PROGRESS`. Frontend invalidates `[MODELS]`, `['model-directory']`, pending list, installed-version key.
4. Resync: `POST /models/maintenance/resync-all` → background `RESYNC_PROGRESS` with 429 backoff. `useModelDirectories` truncates past 20 000 entries.

### C. Roleplay chat turn (send → stream → state → illustration)
1. `ChatWorkspace` → `ChatWorkspaceContext.handleSendMessage` → `useSendMessage` → `POST /api/v2/chats/{id}/messages` (`Idempotency-Key`) → `chats.py::add_message` (in-process dedup) → `_send_message` inserts the user row and loads context.
2. If the Director is enabled: `pipeline_runner.run_from("triage", ctx)` → `triage_stage` → `DecisionService.evaluate_pre_generation_triage` → Laya questions → 4-tier cascade → `record_director_decision` writes `Chat.state_snapshot` (tension/fate/`last_director_decision`), sets `director_directive`.
3. Actor resolution (`agent_variants.resolve_agent`) → `context_builder.build_context` (persona, RAG memories/lore, recent messages, `context_trace`) → `llm_workflow.build_chat_llm_workflow` with provider/model from `llm_router`/`llm_config` → `submit_llm_job`. HTTP returns `{user_message_id, job_id, director_decision, context_trace}`; the reply is **not** in the response.
4. Engine (OpenAI-compatible/Anthropic/Google/Modal-llama.cpp) streams deltas; `provider_client` publishes `job.progress` → Socket.IO → `api/websocket.js` → `useChatStreaming` → `MessageTimeline`.
5. `job_processing._finalize_llm_job` classifies the job type → `world_integration_service` writes the assistant message (`context_trace`, `token_usage`, `source_job_id`).
6. Post-reply pipeline: `audit_stage` (18 completion gates, continuation on `finish_reason=="length"`) → `illustrate_stage` (image budget, ≤2) → `update_stage` (Statekeeper schema) → `chain_stage` (budget + re-triage). Memory extraction is enqueued when the updater is idle and the durable-memory gate ≥0.55 (or audit failed).

### D. Story: create → continue → export
1. `POST /stories` creates the Story + empty Chapter 1. Chapters via `POST /stories/{id}/chapters`.
2. Editor autosaves (2 s debounce) to `PUT /chapters/{cid}`: changed prose snapshots a `manual` revision; `absorb_prose_edit` folds prose onto beats.
3. `POST /chapters/{cid}/continue` → `_enqueue_story_continuation`: context = up to 4 prior chapters + current beats + director preset, `build_llm_workflow(type_="story_continue")`, agentic image tool only if image budget and `max_agentic_depth`. Deliberately **no** Laya/audit/chain.
4. Tokens stream to the editor (`useStoryStreaming`); completion appends one NARRATOR beat (idempotent on `source_job_id`).
5. `GET /stories/{id}/export?format=md|json|epub|comic|webtoon` or `POST /chapters/{cid}/export-comic` (paid per-panel image jobs through `comic_exporter`, output under `OUTPUT_DIR/{user}/comics/comics/…`). Publish → `/read/story/:token`.

### E. Image-to-Story and Batch Story
- **ImageToStory**: multipart image → `Stories` + empty Chapter 1 → `image_to_story` LLM job → one NARRATOR beat; UI invalidates chapters and offers "Open Story".
- **BatchStory**: one `story_batch_generate` LLM job returns `### VARIANT N` prose; the page splits client-side. "Continue with Selected" posts a Story then a Chapter. **This currently fails with a 422** (see §8).

### F. Provider lifecycle
`services/provider_service.ProviderService` creates/updates providers; `config` is merged over the stored config (a null does not remove a key). `provider_lifecycle_service.setup_provider` requires an engine and waits up to 30 s. Health: Modal tiers (container state → management plane → config verdict) then remote/direct round-trip (`/vram/status`) then inferred warm window. `LoadBalancer` gates on `healthy`; `enabled:false` is intentional. Deploy: `bash scripts/deploy.sh {list,check,image,tts,llm,beam,all} [--dry-run]`, also reachable at `POST /api/v2/providers/deploy` only when the backend runs on a host with the vendor CLI.

### G. Deleting a file
`DELETE /api/files/{filename}` → `get_safe_path` → remove file + `.json` sidecar → `_delete_thumbnails` → `_soft_delete_assets` (stamp `deleted_at`; scrub `StoryChapter.image_paths`, `Message.image_path`, `CollectionImage`, session counters). All deletion paths funnel here; add new references to the scrub list here.

---

## 5. State and data

**Source of truth:** PostgreSQL 16 + pgvector. Core entities (`core/entities.py`): Character, Chat, Message, Story, StoryChapter, StoryChapterRevision, StoryBeat, Lorebook, LorebookEntry, Persona, World, Location, Scenario, VoiceModel, CharacterMemory, Provider, Job, Asset, Collection, DirectorTrace. Repositories in `infrastructure/repositories/`. Assets are also indexed in the `assets` table; output files exist on disk.

**Persisted config/state:**
- `Chat.state_snapshot` — world clock, tension/fate, last director decision, character state. Writers must start from `updater_service.snapshot_copy`; shallow copies share nested dicts and a flush can emit no UPDATE.
- `DATA_DIR/llm_config.json` (`services/llm_config.py`, atomic write, mtime cache) — `provider_id`, `model_id`, `active_rp`/`active_util`/`active_decisions`/`active_image`.
- `config.json` (`COMFY_CONFIG_PATH`) — runtime behavior (concurrency, timeouts, scheduler, image processing), UI-editable; env wins.
- localStorage — generator drafts, sidebar collapse, UI settings, `tnhfantasy_setup_complete`, `tnh_selected_template`; `utils/safeStorage.safeSetItem` swallows quota/private-mode throws on new writes.
- React Query cache — all server data; defaults `staleTime` 5 min, `gcTime` 30 min, `retry` 1 for queries and **0 for mutations**, no refocus refetch. UI settings can change stale/gc only.

**Frontend state rule:** Zustand holds UI/drafts (`useStore`, `generatorStore`, `settingsStore`, `worldVaultStore`, `confirmationStore`); React Query holds server data and realtime job/cache updates. Do not put server data in Zustand.

**Cache keys:** World Vault keys are `buildQueryKey(QUERY_KEYS.X)` → `['world_vault', X, …]` (`constants/queryKeys.js`). Non-vault namespaces are literals: `['gallery']`, `['providers-page']`, `['models']`, `['model-directory']`, `['llm']`, `['scheduler_status']`.
Composite invalidation: `useWorldVaultResource.invalidateVaultAggregates` (timeline/dashboard/search/entity), `invalidateWorldMembership` (whole `worlds`), entity-specific readers in `STATE_MANAGEMENT.md`; `utils/modelCacheInvalidation.invalidateModelCaches`; `useGallery.invalidateGalleryAggregates`; `useProvidersPageData.invalidateProviders`. A mutation that writes a story/character etc. without calling these leaves the sidebar/story lists stale for up to 5 min.

**Ephemeral:** query cache, streamed text, modal state, queue visualization, toasts, confirmation dialogs.

**Startup recovery:** PENDING/RUNNING jobs are re-enqueued (and POST_PROCESSING is completed, not re-run); preserve this when touching lifecycle code.

---

## 6. Config and external dependencies

**Env (`COMFY_*`, `.env.example*` canonical):** `COMFY_DATABASE_URL`, `OUTPUT_DIR`, `INPUT_DIR`, `COMFY_PREVIEW_CACHE_DIR`, `HF_TOKEN`, `CIVITAI_TOKEN`, `MODAL_TOKEN_ID/SECRET`, `BEAM_API_KEY`, `COMFY_CORS_ORIGINS` (`.env` beats compose's interpolated default), `COMFY_WORKER_BACKEND_URL`, `COMFY_BACKEND_BIND`, `COMFY_FRONTEND_BIND` (compose default `127.0.0.2`), `COMFY_WARM_LOCAL_MODELS`, DB pool vars, `COMFY_PROVIDER_TOKEN`. `PGVECTOR_TEST_URL` enables Postgres/pgvector tests.
**Runtime settings** (`config.json`): job concurrency/timeouts/retries, scheduler intervals, `ai.*` (max context, temperature, RAG/memory toggles, `default_llm_model`), prompt blocks.

**External services:** Modal (image, TTS, `tnh-llm` llama.cpp), Beam (GPU, storage, download, extractor, LLM, TTS), direct ComfyUI URL, remote agent, CivitAI API, HuggingFace. `modal_llm` alias `modal_vllm` is llama.cpp, not vLLM.

**When missing:** DB down → startup fails (migrations can't run). No Modal/Beam creds → only those providers fail; others still work. CivitAI/HF down → Discover/autopopulate/resync fail, generation unaffected. Missing required models → `POST /generate` returns 400 `MissingModelsError`, not a queued job. Engine absent → provider is `unavailable`/excluded, not crashed.

**Contracts pinned by tests:** `test_deployable_contract.py` (AST both directions), `test_provider_core_parity.py` (deliberate fork, do not unify), `test_api_docs_contract.py` + `scripts/generate_api_docs.py`, `test_env_contracts.py`, frontend `vaultQueryKeyInvariants` / `queryErrorInvariants`.

**Docker:** `docker-compose.yml` = `db` (pgvector/pg16) → `backend_v2` (mounts `./data:/data`, `./:/comfyui:ro`, loopback `8002` plus optional `COMFY_BACKEND_BIND`) → `frontend_v2` (nginx, `5174`). Dev override mounts `./backend_v2:/app` and enables uvicorn reload; without it edits do not reach the backend. `scripts/preflight.sh` creates the external `metrics`/`proxy` networks; compose fails with an unrelated error without them.

---

## 7. Symptom → suspect table

| User says | Look first (in order) |
|---|---|
| "The thing in the sidebar doesn't update" | React Query cache key/invalidation for that entity: `useWorldVaultResource`, `invalidateVaultAggregates`, `utils/modelCacheInvalidation`, `useGallery`; 5-min `staleTime` makes a missed invalidation look permanent; `EXPERT_TOOLS` for a nav mismatch |
| "That button does nothing" | Global mutation error toast (`MutationCache.onError`), a 422 validation (`extra='forbid'` fields — BatchStory), a disabled guard (`GuardedChat`/`GuardedStory`), a route not in the sidebar → check `App.jsx` and network tab; `RouteQueryGuard` redirects on 404 |
| "It feels slow after I import" | `in_process_reconciliation` downloads/semaphore, model sync toasts, `useModelDirectories` (20k cap), gallery page-0 refetch, `wait_for_gallery_outputs`, provider cold start (Modal `cold`) |
| "It's stuck / spinner forever" | pre-`c7599a5f` failed fetches rendered as loading/empty; now `QueryState.QueryErrorState`; check `isError`, backend route 500, `api/client.js` timeout (408) |
| "Chat stops mid-reply" | Socket.IO disconnect (reconnect 1→30 s), 300 s stream watchdog, `job.progress` throttle, provider timeout/`context_length` (prune-and-retry), notification origin filtering |
| "Chat reply has no images / Statekeeper did nothing" | image budget (`MAX_AGENTIC_IMAGES`, `gate_illustrate` 0.65), updater gate 0.55, provider dropped `response_format`, Director disabled suppresses memory extraction |
| "Images are missing after generation" | finalization/reconcile (`asset_reconciler`), `wait_for_gallery_outputs`, `POST_PROCESSING` recovery, asset soft-delete/scrub path |
| "Story I made from Batch doesn't open" | known `sequence` 422 in `BatchStory.handleContinue` vs `ChapterCreate(extra='forbid')` |
| "New story doesn't appear in sidebar" | missing `invalidateVaultAggregates`/STORIES invalidation in a raw-client create path |
| "Export/comic takes forever" | paid per-panel image jobs in `comic_exporter` (up to 3 concurrent, 300 s each); static comic is PIL only |
| "Provider shows offline but works" | telemetry polling misses, `enabled:false`, warm-window inference, `check_health` config-only; Modal "cold" is normal |
| "Job timer starts at minutes instead of 0" | `JobCard.ElapsedTime` now uses `serverNow()` (`api/client.js`), anchored to the HTTP `Date` header, so client clock skew no longer shifts it. If a number still looks wrong, compare `metadata_.client_submitted_at` (browser) with `metadata_.api_received_at` (server) on the job row. |
| "Settings don't stick / restart loses them" | `config.json` vs `.env` precedence; UI settings localStorage; `llm_config.json` atomic write |
| "Chat lost its world state / clock" | `snapshot_copy` rule, `MutableList` in-place mutation, updater gate filtering |
| "Voice presets don't apply" | `VoiceModelCreate/Update` omit `voice_preset` in `extra='ignore'` requests (see §8) |
| "Search returns nothing for a type" | type-filtered SQL search guard; `?type=` singular vocabulary; RAG distance config |

---

## 8. Fragile or surprising (verified unless marked)

- **Batch Story is broken**: `BatchStory.handleContinue` posts `{title, content, sequence: 1}`; `ChapterCreate` is `extra='forbid'` and has no `sequence`, so the chapter request 422s and the toast says "Failed to create story". Read in both files; not executed.
- **`story_batch_generate` has no classifier**: it falls through as `chat_reply` with no `chat_id`; variant prose exists only in the job output and is never persisted server-side.
- **Two different comics**: `?format=comic|webtoon` is a static PIL render of text+existing images; `/export-comic` is a paid AI panel generator writing under `comics/comics/…`.
- **Pipeline order contradiction**: `audit.next_stages` runs `illustrate` before `update`, while the manifest numbers and docstring say update=4, illustrate=5. Execution follows `next_stages`.
- **Triage writes no `DirectorTrace`**: `triage_stage` calls the evaluator without `chat_id`/turn, so Studio's "pre-generation triage" trace claim is only partly true.
- **Structured output is provider-dependent**: only OpenAI-compatible and Google engines honor `response_format`; `ModalLlamaCPPEngine` and `external_worker` drop it silently. No schema validator and no retry — the Statekeeper/memory parsers are lenient.
- **`DIRECTOR_TIER3_SCHEMA` has zero callers** (documented in `docs/backend.md` as well).
- **Director-off chats lost memory extraction**: the former `elif character_id` fallback in `_finalize_llm_job` is gone; with the Director disabled, no episodic memories are extracted.
- **Pagination headers are backend-only**: `X-Total-Count/Limit/Offset/Has-More` are written but no frontend code reads them; pages still fetch whole tables. `total_rows()` runs even when no page was requested.
- **Null guards are inconsistent**: `LorebookUpdate`/`EntryUpdate` lack `reject_explicit_null` (the 500-and-poisoned-session bug the helper exists for). Five other update models were fixed on 12-05.
- **Voice presets are unreachable**: `Voices.jsx` writes `voice_preset`, but `VoiceModelCreate/Update` omit it, and the default `extra='ignore'` drops it.
- **`useAgents` sends `include_disabled`; the route reads `enabled_only`** — ignored parameter.
- **Personas are global**, unlike every other vault member (`world_id` absent; not in `MEMBER_TABLES`).
- **Palette has no Worlds entry** although its comments claim `EXPERT_TOOLS` supplies one; `/worlds` is sidebar-only.
- **Unlinked routes**: `/world-map`, `/relationship-timeline`, `/image-to-story`, `/batch-story`, `/providers/cost` have no nav/palette entry.
- **Two update vocabularies**: `CharacterCreateRequest` forbids extras, `CharacterUpdateRequest` ignores them — a typo'd field returns 200 and does nothing.
- **`MutableList` + shallow-copied `state_snapshot`** loses in-place writes (see §5).
- **`_prior_chapter_messages` limits to 4 before breaking** on the current chapter, so a late chapter can get no prior context.
- **Worker heartbeats open a new psycopg2 connection each time** (`worker_registry.py`); only the NOTIFY publisher was pooled.
- **`prune_stale_providers` is a no-op**; nothing writes `config["_server_last_seen_at"]`.
- **`build_voice_clone_workflow` has no caller**; voice cloning is implemented but unreachable.
- **`llm_trace` is write-only**; `GET /api/v2/memories` and semantic reindex routes have no frontend consumers.
- **Uncommitted work in this checkout**: `backend_v2/services/provider_client.py` deletes a shadowed `_LLMReducer` and passes the resolved model into the reducer (small, intentional-looking).
- **Job elapsed time is server-anchored** (2026-12-05): `api/client.js` records the offset from the response `Date` header and exposes `serverNow()`; `JobCard` and `JobDetailsModal` pass it to `formatElapsed`. Before this, a browser clock 3m52 fast opened every new job card at "3m 52s". The same skew still makes `client_upload_seconds` negative, so `job_processing.py` skips that telemetry (`>= 0` guard) — the timer fix does not repair that server-side field.
- **`docs/api.md` is generated**; after router changes regenerate it or `test_api_docs_contract.py` fails.

---

## 9. How to run, build, test

```bash
# New host
bash scripts/preflight.sh
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -V -d
# Containers: tnhfantasy-backend, tnhfantasy-frontend, tnhfantasy-db
```

- Dev override mounts `./backend_v2:/app` and the repo at `/comfyui`; without it code edits do not reach the backend. Frontend **5174**; backend **8002** on loopback (optional named bind).
- Backend tests (prefer in-container): `docker exec tnhfantasy-backend python -m pytest -q tests/test_job_service.py`; single test with `::test_name`. `pytest.ini` sets `-n auto`; host OOM'd at 18 GB, so use targeted files and `-n 2` for a full run. Never run vitest concurrently with backend pytest.
- Test gotchas: override **both** `api.deps.get_session` and `infrastructure.database.get_session`; use the `session` fixture; repo-root lookups go through `tests/repo_paths.py`; Postgres/pgvector tests need `PGVECTOR_TEST_URL`.
- Lint: `cd backend_v2 && ruff check .` (F only, F401 on; deployables have their own `ruff.toml`; root ruff reports ~450 unrelated errors).
- Frontend: `cd frontend_v2 && bun run verify` (= lint → test → build); single file `bun run test -- src/path/file.test.jsx`; e2e `bun run test:e2e` (own server on 5174).
- Regenerate API docs after router changes: `cd backend_v2 && .venv/bin/python ../scripts/generate_api_docs.py`.
- Deploy workers from the host: `bash scripts/deploy.sh {list,check,image,tts,llm,beam,all} [--dry-run]`.
- Backend outside Docker: `cd backend_v2 && .venv/bin/uvicorn api.main:app --host 127.0.0.1 --port 8002 --reload`.

---

## 10. Unverified or unclear

- Exact runtime status codes/behavior for several claims above were read from code, not executed (no live API calls were made during this pass).
- Whether `ModelDetailsModal`'s sync payload always carries `file_id` (rows key on `file.name`); if absent it posts empty id lists.
- Actual provider behavior of `strict:false` JSON schemas, and `stream_options={"include_usage": true}` against Ollama/LM Studio.
- `worker_transport_engines`' two historical env knobs and their current wiring.
- Whether every raw `WorldMap` location write calls `invalidateLocationReaders` on every branch.
- Exact source of the random-sort mismatch (md5 keyset page ordering vs age-weighted client ordering); both were read, the interaction at page boundaries was not executed.
- Several UI paths (Provider detail live probe, telemetry refcount cleanup) were traced statically only.
- `docs/features/` planning drafts were not read; they may describe unfinished behavior.
