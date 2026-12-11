# TNHFantasy — Project Map

**Recorded commit:** `ac545af6` (feat(providers): per-job Fast mode GPU tiers + provider perf pass; includes docs-only `cb1e35ce`/merge `46a379be` Dec-11 audit)
**Commit date:** 2026-12-11
**Previous map:** `da983892` (2026-12-10). Delta since: 3 commits / 55 files — only `ac545af6` is behavioral (providers/engines/deployables + FastModeToggle); `cb1e35ce`+`46a379be` are docs-only (12 Markdown files, verified). Re-investigated with two read-only scouts (Fast-mode/provider delta; Dec-11 audit + api.md coverage). All other areas carried over, marked **unverified** where not re-traced.
**Canonical live docs:** `docs/api.md` (generated route surface), `docs/backend.md`, `docs/architecture.md`, `docs/maintenance/audit-2026-12-10.md` (newest maint audit), `docs/.audit/docs-audit-2026-12-11.md` (newest docs audit). This map is a pointer table, not a guarantee. Paths are relative to the repo root; no line numbers by design.

---

## 1. What this is and who uses it

TNHFantasy is a self-hosted AI fantasy engine. One web app (frontend on port **5174**) over three pillars that share one data layer (the **World Vault**, PostgreSQL 16 + pgvector):

1. **Image generation** — ComfyUI workflows dispatched to a provider the load balancer picks (Modal, Beam, direct ComfyUI, remote agent).
2. **Roleplay chat** — SillyTavern-style messages with autonomous agentic turns: a routing Director, a Statekeeper that edits world state, scene illustration, multi-turn chaining.
3. **Story sandbox** — AI-Dungeon-style chapter/beat editor, AI continuations, branching, revisions, comic/webtoon export, public share links.

Since the last map the cross-cutting change is the **living-world layer**: every Chat/Story now has a first-class **Timeline** of append-only tick commits, worlds have **calendars/clocks** (tick-authoritative), **membership gating** with crossover grants, **presence kinds/schedules/travel**, and a **World Hub** page. Also new: routing-only Director + `roleplay_default` charter prompt, `{{char}}` macro chips, per-field onboarding enrichment for card imports, V3-default card export with a real `tags` column, Instrument Sans font, story Statekeeper (`Story.state_snapshot`), and the Dec 9–10 maintenance fixes (§8 "fixed").

There is **no authentication**. The backend binds loopback or one named address (`COMFY_BACKEND_BIND`); never `0.0.0.0`. Single owner on their own host/GPU rig.

---

## 2. Architecture overview

| Layer | Lives in | Technology | Role |
|---|---|---|---|
| Frontend | `frontend_v2/` | React 19, Vite, React Router 7, Zustand (UI/drafts), React Query (all server data + realtime writes), Socket.IO client, `framer-motion` ^14.6.0 | UI; bun only. Self-hosted variable fonts (Instrument Sans / Fraunces / JetBrains Mono via Fontsource, wired in `main.jsx`/`index.css` `@theme` tokens) |
| Backend | `backend_v2/` | FastAPI, SQLModel, in-process provider engines, Socket.IO ASGI app | Only user-facing HTTP surface |
| Data | PostgreSQL 16 + pgvector | SQLModel tables, ordered `MigrationStep`s in `infrastructure/migrations/steps.py` (no Alembic) | World Vault + jobs/providers/assets |
| Cloud workers | `deployables/` | Modal (`comfy-modal-stack`, `comfy-modal-tts`, `tnh-llm`) and Beam deployments | Serverless inference; backend does not import this tree |
| Remote agent | `remote_agent/` | Standalone runtime for a Colab/ComfyUI host, `provider_core` | Optional GPU rig over HTTP/WebSocket |
| Scripts | `scripts/` | `preflight.sh`, `deploy.sh`, `generate_api_docs.py`, Colab notebook updater | Host operations |

**Communication:** browser ↔ backend over REST (`/api`, `/api/v2`) and Socket.IO (`/socket.io`). External workers attach on `/ws/worker/{provider_id}`. No SSE, no `download.*` event family; model-download status is polled/emitted per job.

**Backend entry:** `backend_v2/api/main.py` (`lifespan` → `api/lifecycle.py::startup_application`, then `process_job` into the queue). `api/app_setup.py` mounts routers, CORS, gzip, security headers, exception handlers.

**Startup phases** (`startup_init phase=…` log lines are the source of truth): `database` (create_all + `MigrationStep`s through **131** under an advisory lock; 001…131 with **093 absent** = **130 steps, verified by enumeration**; tail: 118 LLM capabilities + entity LLM targets (`chats/stories.llm_provider_id`+`llm_fallback_targets`), 119 `chats.director_mode`, 120 `characters.tags`, 121 world buckets/membership (shared bucket world, `personas.world_id`, scenario groups), 122 member `world_id` NOT NULL, 123 timelines + commits + `worlds.calendar` + backfilled timelines, 124 clock normalization, 125 `chats.active_branch_id`, 126 modernized built-in agent prompts (compare-and-swap, never overwrites user edits), 127 scenario primary owner, 128 tick clock (`start_tick`/`clock_tick`, calendar phase bands), 129 `characters.presence_kind`, 130 living-world enrichment/art columns, 131 `stories.state_snapshot`+`statekeeper_enabled`) → `provider_state_cleanup` → `job_processor` → background `asset_migration` → `worker_pool` → `reset_interrupted_reconciliations` (awaited, no phase marker) → `job_queue.start` → optional `warm_local_models` (`COMFY_WARM_LOCAL_MODELS` default on, skipped under pytest) → `provider_monitor` → `provider_telemetry` → `job_recovery` (`recover_post_processing_jobs` **before** `recover_pending_jobs`) → `scheduler` (provider-host refresh 60 s under explicit `provider_hosts` phase, vacuum daily, preview prefetch, `data_cleanup` hourly, job reaper 300 s, CivitAI resync, optional `idle_simulation` interval gated by `COMFY_IDLE_SIM_ENABLED` env else `ai.idleSimEnabled`) → `websocket` → `cross_process_dispatch` → `world_integration` → `startup_complete`. Shutdown: websocket → cross_process → monitor/telemetry → background tasks → scheduler → queue → `job_requeue` (only SENT/CONNECTED/PRE_GENERATION/GENERATING jobs, also clears claim/progress fields) → `engines` (`clear_engine_cache`) → guarded `http_client` close.

**Route groups** (`api/routes/`): `gallery`, `jobs`, `generation`, `health`, `interrogate`, `models`, `models_external`, `nodes`, `prompts`, `providers`, `statistics`, `websocket`, `worker_ws`, `files`, `collections`, `settings`, `world_vault`.
World Vault registration (`api/routes/world_vault/__init__.py`, all under `/api/v2`): `/characters`, `/chats` (plus a second `/chats` router for branches), `/lorebooks`, `/memories`, `/scenarios`, `/personas`, `/worlds`, `/stories`, `/voices`, `/locations`, `/world-vault` (hub + util), `/world-vault/graph-layout`, `/world-vault/graph-edges`, `/world-vault/onboarding`, `/llm` (mounted once), `/agents` (mounted once), and **two prefix-less routers**: `timeline.py` (`GET /api/v2/timeline`, the cross-entity Activity feed) and `timelines.py` (paths carried in handlers: `GET /chats/{id}/timeline`, `GET /stories/{id}/timeline`, `POST /timelines/{id}/rewind|time-jump|travel|merge[/preview]`, `POST /stories/{id}/branches`).

**Realtime:** in-process typed event bus (`core/events.py`); Socket.IO `AsyncServer` in `api/routes/websocket.py` re-broadcasts to rooms named after `EventType` prefixes. Cross-process fan-out is PostgreSQL `LISTEN/NOTIFY` on `tnhfantasy_job_events` (origin-tagged, reconnect backoff 1 s→30 s). Replay buffer 100; per-queue broadcast cap 500 dropping rather than blocking. Frontend `useJobsRealtime` keeps a sequence watermark (resets only after replay) and `cancelQueries`-guards patches (Dec-10 F-35).

**Workers:** `api/routes/worker_ws.py` authenticates `?token=` against `provider.config["worker_token"]` (close 4001/4002), registers in memory + `provider_ws_connections`, speaks the frame set in `infrastructure/worker_registry.py`. Dispatch is a local future when possible, else outbox row + `NOTIFY worker_dispatch` + wait on `worker_dispatch_result`. Heartbeat timeout 90 s.

**Frontend entry:** `frontend_v2/src/main.jsx` → `App.jsx`. `/` redirects to `/roleplay`. Routes are lazy, each wrapped in an error boundary keyed to reset on navigation; `/chat` and `/story` collapse param-only navigations so composers/modals survive. `GlobalHooks` owns job notifications, model-sync toasts, legacy-collection migration.

---

## 3. User-facing glossary

### Shell and navigation

- **Sidebar** — `components/Layout.jsx`. Groups: **Roleplay** (Home `/roleplay`, Play `/chat`, Stories `/story`, World `/worlds`, + **Expert tools** disclosure); **Image generation** (Gallery, Simple Generate, Batch Generate, Prompt Library, Img2Img, Inpaint, Advanced); **Resources** (Installed Models, Discover Models, Providers, LLM Studio); **System** (Background Tasks, Statistics). Footer: Quick search (⌘/Ctrl-K), Settings, Shortcuts, provider status panel.
- **Expert tools** — `constants/navigation.js::EXPERT_TOOLS` (one shared list for sidebar + Roleplay front door + palette): World Vault, World Architect, Characters, Personas, Activity, World Graph, Locations, Scenarios, Voices, Lorebooks, LLM Studio. **No Worlds or WorldHub entry** — `/worlds` is main-nav sidebar only; the palette comment claiming otherwise is stale (§8).
- **Four "world" pages people confuse**: `/worlds` = **Worlds list** (cards → `WorldDashboardModal` quick view; card button **World Hub**); `/worlds/:worldId` = **WorldHub** (single-world page: Atlas & Locations, Cast & Schedules, Timelines DAG, Lore & Rules; no nav entry, reached from list/pill); `/world-vault` = **WorldVaultHub** ("Search everything": global counts/recent/search, not one world); `/roleplay` = **RoleplayWorkspace** (world-first landing: resume hero, worlds grid with clock ribbons, bucket sorts last).
- **Command palette** — `components/GlobalCommandPalette.jsx`; `NAV_ITEMS` + `EXPERT_TOOLS` + quick actions. No `/worlds` row. Shortcuts in `hooks/useKeyboardShortcuts.js`.
- **Sidebar collapsed state** — localStorage `tnh_sidebar_collapsed`. **Accent tints** — per-item `accent` colour on `NavItem` (active = blue glow).

### Screens (`App.jsx` route → page), with alternate names

| URL | Page | What it is |
|---|---|---|
| `/roleplay` | `RoleplayWorkspace` | "Home": world-first landing — resume hero (latest session + clock), quick actions, worlds grid |
| `/worlds` | `Worlds` | world list; card opens dashboard modal (New Character/Location/Chat/Story, Timelines lanes, Crossovers w/ Revoke, calendar editor) |
| `/worlds/:worldId` | `WorldHub` | "world page / hub / atlas": cover+Generate Cover/Map, Atlas clock scrubber + SVG map w/ travel edges + presence, Cast schedules, Timelines DAG, Lore & Rules |
| `/gallery` | `Dashboard` | generated images, filters, sessions, queue/failure panels, lightbox |
| `/generate` | `SimpleGenerator` | "Simple Generate", "t2i" |
| `/img2img`, `/inpaint`, `/advanced` | generator pages | image-to-image, masked edit, raw/visual graph |
| `/batch-generate` | `BatchGenerate` | prompt-list batch generation, presets |
| `/chat`, `/chat/:chatId` | `ChatWorkspace` | "Play"; send logic in `contexts/ChatWorkspaceContext.jsx` + `hooks/useChatWorkspaceMutations.js`; context panel in `InspectorShell` (State/Timeline tabs) |
| `/story`, `/story/:id`, `/story/:id/chapter/:cid` | `StorySandbox` | chapter/beat editor |
| `/read/story/:token` | `StoryReader` | public published-story reader (no nav) |
| `/characters` | `Characters` | cast, appearances, voices, lorebook links, tags vs visual tags |
| `/personas` | `Personas` | "who you are": `{{user}}` name; each persona now has a home world (soft scope, never gated) |
| `/lorebooks` | `Lorebooks` | lore entries injected into prompts |
| `/scenarios` | `Scenarios` | reusable starting situations (grouped variants, one primary) |
| `/voices` | `Voices` ("Voice Models") | TTS/voice presets |
| `/world-architect` | `WorldArchitect` | onboarding/blueprint import (card/document/crossover tabs), enrichment settings, crossover launch |
| `/world-vault` | `WorldVaultHub` | "Search everything" global hub |
| `/world-graph` | `RelationshipGraph` | entity relationship graph (stored `WorldEdge`s) — not the timeline DAG |
| `/relationship-timeline` | `RelationshipTimeline` | two-character chronology (URL-only) |
| `/world-map/:worldId?` | `WorldMap` | draggable pins (URL-only) — not WorldHub Atlas |
| `/locations` | `Locations` | places, imagery, image prompts |
| `/activity` | `Activity` | merged messages/chapters/memories/assets feed (`GET /api/v2/timeline`) |
| `/image-to-story` | `ImageToStory` | image → new Story + prose (URL-only) |
| `/batch-story` | `BatchStory` | premise → N chapter openings (URL-only; save step broken, §8) |
| `/models/installed` | `InstalledModels` | "Model Manager" |
| `/models/discover` | `DiscoverModels` | CivitAI/HF search + import |
| `/providers` | `Providers` | provider fleet dashboard |
| `/providers/cost` | `ProviderCostDashboard` | cost rollup (URL-only) |
| `/llm-studio` | `LLMStudio` | models, agents, pipeline, gates, traces, role routing |
| `/tasks` | `BackgroundTasks` | job queue/health |
| `/statistics` | `Statistics` | usage stats |
| `/settings` | `Settings` | app settings, system prompts, diagnostics |
| `/prompts` | `Prompts` | prompt library |

Aliases: `/`→`/roleplay`, `/avatar-gallery`→`/characters`, `/world-timeline`→`/activity`, `/campaigns`+`/world`→`/worlds`, `/stories`→`/story`, `/models`→`/models/installed`, `/settings/background-tasks`→`/tasks`; catch-all → NotFound.

### Chat / timeline concepts (what a user may call them)

- **Timeline** — first-class lived trajectory (`timelines` row, `kind=chat|story`) through a World; exactly one per Chat/Story. The World is shared reference data and is never forked — the trajectory forks. Living on `Chat.timeline_id`/`Story.timeline_id`.
- **Tick commit / spine dot** — `timeline_commits` row: append-only, `seq` per timeline, `parent_commit_ids` (merge = two parents), kinds `system|chat_turn|story_beat|world_tick|travel|time_jump|merge`, clock day/phase/tick/location, `snapshot_after`, `summary`, `sealed_at`. Chat-turn commits append open and are **sealed by the Statekeeper**; story commits seal at append. The **TimelineSpine** (`components/chat/TimelineSpine.jsx`) renders commits left-to-right, HEAD ringed, newest 500 window + "Load earlier". Distinct from the old **Activity feed** and from **WorldTimelineGraph** (Git-lane DAG in WorldHub Timelines tab only).
- **Fork ("Fork from here")** — spine/graph action minting a **new Chat/Story row + new Timeline** copying up to the anchor commit; there is **no in-chat branch switching**. `Message.branch_id`/`Chat.active_branch_id` is invisible read plumbing (original thread = NULL; fork copies retagged). Spine fork button disabled on commits without `message_id`/`beat_id` (system/world_tick/travel/time_jump/merge).
- **Rewind ("Rewind to here")** — moves `head_commit_id` only (non-destructive; future commits survive as tip) and restores that commit's snapshot for chats. Story rewind is HEAD-only. Legacy commits may have no snapshot (`snapshot_approximate`) — HEAD moves, state doesn't.
- **Send-after-rewind auto-fork** — sending while HEAD≠tip silently forks ("After rewind") and the message lands in the new chat. Symptom: "I rewound, sent, and now I'm in a different chat".
- **Time jump ("Time jump…")** — sets the clock (any direction) without restoring/abandoning anything; refused while rewound. Spine form sends phase only; header pill (`WorldStagePill`) sends a tick.
- **Travel** — `POST /timelines/{id}/travel`: Dijkstra over location edges (`travel_ticks`, default 30; unreachable fallback 45 in backend, 30 in pill UI guess), advances clock, moves chat location. Strict same-world only; refused while rewound.
- **Merge ("Merge Parallel Timelines")** — WorldTimelineGraph only: preview + execute with `target_wins`/`source_wins` over a deterministic snapshot reconcile (unions inventory/quests/relationships, 8 scalar keys, clock; everything else silently target's); optional Canon Chronicle lorebook entry. Cross-world merge needs a crossover grant either direction; rewound target refused.
- **World tick** — three different things: (1) **manual LLM tick** (`POST /world-vault/onboarding/world-tick/{world_id}`, WorldArchitect "Simulate Destination World Tick" is preview-only with no chat → persists nothing); (2) **idle-simulation tick** (scheduler, dormant chats); (3) **phase-crossing tick commits** (no LLM, when a turn/travel lands on a `tick_phases` phase). With a target chat the tick advances its snapshot clock + `npc_whereabouts` and appends a sealed `world_tick` commit — never writes Character rows. Rewound tick forks first ("After rewind tick").
- **Clock / calendar** — `World.calendar` JSON (`day_noun` e.g. Bell/Day/Cycle, era, `hours_per_day`×`minutes_per_hour` = ticks/day, phase **bands** `{name,start_tick}`). **Tick (minute-of-day) is authoritative**; phase is derived. Stored as `Chat.state_snapshot.world_clock {day,tick,time_of_day,location,chronology_log≤50}` + `timeline_commits.clock_*`. Editors: `WorldClock` dial (drag-scrub), `CalendarStripEditor` (phase boundaries), `WorldStagePill` header pill. Display via `utils/worldClock.js` (`resolveCalendar/formatWorldClock`) mirroring backend `timeline_service.resolve_calendar`.
- **Director / Laya / System 1** — now **routing-only**: triage/audit/chain choose *who speaks, which variant, which gates fired, whether to chain*; they no longer steer prose. Cascade: remote `/v1/decisions` (+ Modal/Beam Laya) → local CPU Laya → util-LLM JSON → **fails closed** (`ServiceUnavailableError`; heuristic only when decisions role target is explicitly `disabled`). Send handler absorbs it → turn proceeds Director-less with only a log line. User's own per-turn `request.directive` still injects ("Player Turn Directive"); `director_directive` param is dead-but-live (never set by send path).
- **Charter / living-world prompt** — `roleplay_default` system-prompt block injected into every chat (~650 tokens; why `SYSTEM_TOKEN_FLOOR` is 1536). Companion narrator/suggest/impersonate/illustrate/memory/story blocks share "living world, continuous timeline, consequences persist" framing. Built-in agent templates modernized by migration 126.
- **Role targets / resolved source** — `role_targets.{rp,util,decisions} → {provider_id, model_id}` in `llm_config.json` (`PUT /api/v2/llm/role-targets`); precedence override > provider-carrying pin > model pin (provider = role target's) > role target > registry primary > fail naming the role; `resolved.source ∈ override|pin|role_target|registry`. Per-chat/story pins (`llm_model`, `llm_provider_id`, `llm_fallback_targets`) live on DB rows.
- **Triage / Audit / Chaining** — pipeline stages; audit also owns continuation (attempts ≤4 total) and gates. **Gates**: 16 statekeeper keys; updater threshold **0.55**, illustration **0.65**, Laya uncertainty band 40–60 %.
- **Statekeeper / Updater** — gate-filtered LLM delta applied to `Chat.state_snapshot` (and now `Story.state_snapshot` when `statekeeper_enabled`); HH:MM `story_time` derives tick on 60-min calendars. Sole *turn* writer, but rewind/time-jump/tick/travel/merge also write snapshots directly.
- **Illustrator** — autonomous scene images (cap 2/turn via shared image counter, gate ≥0.65) plus manual **Illustrate** button: empty prompt synthesises via a `scene_prompt` LLM job; overlapping illustration for same chat+branch → **400 duplicate guard**.
- **Presence kind** — `Character.presence_kind ∈ person|entity|place` (NULL=person): entity = ship AI/deity pinned to a station; place = world-bible card excluded from tick casts. Drives schedules + `[Present at …]` prompt section + `npc_whereabouts`.
- **Bucket world** — the single shared `Freeform / shared` World (`is_shared_bucket`): explicit "no world". Its name/description are suppressed from prompts but its lorebooks/locations/scenario still merge in (grant-filtered). Every member table's `world_id` is NOT NULL since migration 122; a `before_insert` listener buckets worldless inserts. Persona home world is soft scope only (offered everywhere, never gated).
- **Crossover grant** — directional `WorldEdge` (`relation_type="crossover"`, entity-world → scope-world) permitting foreign content in a scope; idempotent mint, bucket-as-scope still needs a grant *into* the bucket. Auto-granted at onboarding crossover genesis, WorldArchitect "New crossover timeline" (grant-then-mint), and context-panel gate dialog ("Crossover needed / Grant crossover") — but **not** offered in new-chat/story wizards (foreign items disabled even when a grant exists). Revoke: Worlds dashboard modal **Crossovers → Revoke**; chats keep working until next save fails the gate.
- **Macro chips** — `{{char}}`/`{{user}}`/… render as glowing chips (`utils/macroTokens.js`, `MacroText`/`MacroTextarea`); storage keeps raw tokens, server expands at prompt build (authoritative). Cyan chip = known macro, display ctx unresolved (cosmetic); red chip = unknown macro → sent verbatim to model. Known set mirrors backend `KNOWN_MACROS`.
- **Narrate** — LLM narrator turn (`request.narrate`) vs TTS narration of one message (`POST /chats/{id}/messages/{id}/narrate`).
- **Streaming reply** — Socket.IO `job.progress` deltas via `hooks/useChatStreaming.js` (100 ms throttle, per-job 300 s stall watchdog, phase labels).

### Story concepts

- **Chapter, beat, prose** — beats are rows (`story_beats`); `story_chapters.beats` is a render cache, `content` is prose. Only `append_beat`/`write_beats`/`sync_from_rows`/`sync_chapter_prose` may write them.
- **Continue / retry / alternate** — Continue appends a `story_continue` job; retry snapshots `pre_retry` into `alternates`; select-alternate switches take. Double-click retry now converges on one job (CAS claim + copy in one transaction, Dec-09 P5).
- **Revision / restore** — manual snapshots (max 20/chapter); restore rewinds beats + prose.
- **Fork** — spine "Fork from here" at a beat mints a **new Story + Timeline** (chapters/beats copied to anchor); there is no in-story chapter branch.
- **Export** — `ExportModal`: Markdown/JSON/EPUB, static comic/webtoon (PIL), and **paid AI comic** (`/export-comic` → CBZ/HTML per-panel image jobs). "Comic" is overloaded (§8).
- **Publish / share link** — `POST /stories/{id}/publish` → `/read/story/:token`; public payload strips ids/beats/lorebooks.
- **Compile to story** — WorldArchitect/onboarding: chat transcript → Story.
- **Batch Story / Image-to-Story** — URL-only pages; Batch generation works (client splits `### VARIANT N`) but "Continue with Selected" save still 422s (§8).

### Model manager and providers

- **Installed** — `InstalledTab`: filters, storage breakdown, refresh, **Batch autopopulate**, **Resync all**, cleanup orphans, select-mode sync/delete, details modal. **Discover** — CivitAI/HF search, URL import, version picker, Install All.
- **Autopopulate / Resync** — match installed files to CivitAI by sha256/filename and pull metadata/previews / re-apply metadata in bulk (keeps user tags).
- **Providers page** — filters (All/Image/LLM/Voice/Hybrid/Needs Attention), transport sections, detail tabs Runtime / Active Jobs / Activity & Logs / Deploy Worker / Model Sync / Credentials / Diagnostics. `enabled:false` = owner-paused, never "broken". "Cold" is normal Modal lifecycle.
- **LLM capabilities** — `llm_model_capabilities` table (migration 118): per-provider/model context window, tools/vision/json_schema/streaming support (NULL = unknown, gates nothing), pricing; feeds pickers + budget floors.
- **Beam tools** — Beam LLM now forwards `tools`/`tool_choice` (backend whitelist + app type guard, Dec-10 B-31 fixed); `response_format` still dropped there (and on Anthropic/Modal — §8 matrix).
- **Fast mode** — per-job GPU tier (`metadata.fast_mode`, default off). **FastModeToggle** (`components/generator/FastModeToggle.jsx`, amber checkbox) on Simple (both sub-modes) / Img2Img / Inpaint only — not Advanced (empty metadata), no provider-capability gating. State persists in shared generator draft (`generatorStore.fastMode`/`generator-storage`), so **Batch jobs inherit a persisted-on toggle with no toggle UI on that page**. Builder stamps `fast_mode` in metadata only (`useWorkflowBuilder`). Backend: only Modal/Beam image engines support it (`supports_fast_mode`); external-worker dispatch refuses fast up front (non-retryable); Direct/remote/hybrid refuse at dispatch; LoadBalancer is fast-unaware (can route a fast job onto an incapable provider → honest non-retryable failure, never silent downgrade **on the image path** — exceptions §8). Modal: `fast_mode_enabled` (row config only, no env fallback)+`fast_class_name` (default `ComfyUIFastStable`, A100-40GB class in same `comfy-modal-stack`); disabled+fast → fail "enable Fast Mode… deploy the fast class". Beam: `gpu_url_fast` (config→creds→`BEAM_FAST_GPU_URL`) dialed over WS, else fail naming `gpu_url_fast`; `comfy-gpu-fast` deployment (A100, keep-warm env not row-wired). `fast_gpu_type` on both is **deploy-only** (needs redeploy; registry labels say so). One redeploy publishes both tiers; toggling afterwards needs none. Alternate names users may use: "fast GPU", "A100 mode".

---

## 4. Key flows traced end to end

### A. Image generation (click → image in gallery) — carried over, unchanged in shape (**unverified** this pass except retry + Fast-mode notes)
Generator page → `useGeneratorJob`/`useWorkflowBuilder` → `POST /api/generate` → workflow compile → provider resolve + model-availability check (missing → 400) → `JobService.create_job` + enqueue (`NOTIFY job_queue_wake`) → pool claim (advisory lock, `SKIP LOCKED`, `queue_priority`) → `process_job` → in-process engine → `finalize_successful_job` writes output + sidecar → asset row upserted; thumbnail/blurhash enrichment deferred to a background task (`asset_enrich:{job_id}`) when finalize is not awaited (`asset_reconciler.reconcile_asset(defer_enrichment=…)`/`enrich_asset_thumbnails`, `job_processing`) → `job.completed` → `useJobsRealtime` invalidates gallery aggregates + toast. Fast mode rides `metadata.fast_mode` end-to-end (§3); dispatch failure is discovered at the engine, not pre-filtered by the load balancer. Retry is now atomic: `retry_failed_job` validates models *before* a CAS claim and inserts the copy in the same transaction; enqueue failure rolls both back; concurrent retries converge on the winner's job id.

### B. Model import, autopopulate, resync — carried over (**unverified** this pass except F-30)
Discover → Civitai search → import → `pending` provider-version rows → in-process reconciliation downloads (`MODEL_SYNC_*` events). Autopopulate matches by sha256→filename→progressive words; >5 models runs in background (`AUTOPOPULATE_PROGRESS`). Resync re-applies CivitAI metadata with 429 backoff. Dec-10: failed autopopulate approval no longer deletes the pending row locally (invalidation-only).

### C. Roleplay chat turn (send → stream → state/commit → illustration)
1. `ChatWorkspace` → `ChatWorkspaceContext.handleSendMessage` → `useSendMessage` → `POST /api/v2/chats/{id}/messages` (`Idempotency-Key` dedup) → `chats._send_message`. **Send-after-rewind auto-fork first** if HEAD≠tip.
2. Prep persists user row, loads past messages (cap 200). **Triage** (only if `director_enabled`, 20 s bound): Laya cascade picks agent+variant only (fail-closed → handler logs `send_message_director_eval_skipped`, turn proceeds with default character, no HTTP error). Actor = selected agent/variant overlay or forced narrator.
3. `context_builder.build_context`: charter → cards → variant overlay → persona → lorebook RAG → world-state → **living-world presence** → live snapshot (only when Director enabled) → opt-in fate → user directive; bucket name/description suppressed, foreign lorebooks grant-filtered; **tavern macros expanded last, server-side**.
4. `llm_workflow.build_chat_llm_workflow` stamps model/fallback chain once at submission (pin rules §3); `job_submission_service` validates provider serves model (400 on missing/disabled/cannot-serve; resolver failures warn-and-proceed — §8). Metadata carries `context_trace`, `autonomous_turn_count=1`, `branch_id`. `request.agentic` no longer attaches tools.
5. Engine streams deltas → `job.progress` → Socket.IO → `useChatStreaming` (throttle/watchdog; `stream_reset` on cross-provider fallback; background jobs never render as bubbles).
6. `_finalize_llm_job` → `world_integration_service` writes the Message row → **open `chat_turn` timeline commit appended** (pre-Statekeeper snapshot).
7. Post-turn pipeline (only if `director_enabled`, per-stage isolated): **audit** (completion + 16 gates; continuation inside audit halts the turn) → **illustrate** (gate ≥0.65, shared counter cap 2) → **update** (Statekeeper, gate ≥0.55; seals the commit with post-turn snapshot; phase-crossing may append `world_tick` commit) → **chain** (deferred to updater completion hook when an updater ran; else direct, probabilities strict 1.0/balanced 0.65/cinematic 0.50). Execution order follows `audit.next_stages`; stage numbers (update=4, illustrate=5) are labels only. Memory extraction runs only when no updater ran (audit unanswered or durable-memory gate ≥0.55); suppressed for swipe/regenerate.
8. Manual **Illustrate**: explicit prompt → direct image job; empty → scene-prompt LLM job (tools now actually stamped) → image job; duplicate active illustration (same chat+branch) → 400.

### D. Story: create → continue → export — carried over with timeline/statekeeper deltas
`POST /stories` (+ Chapter 1, now with own Timeline) → editor autosave (2 s) snapshots `manual` revisions → `POST /chapters/{cid}/continue`: context = prior chapters (now last-50 scan with token budget — Dec fixes) + beats + preset; stream to editor; completion appends one NARRATOR beat + sealed `story_beat` commit. Stories have `state_snapshot` (migration 131) so beats can run the unified Statekeeper; story rewind/tick asymmetries in §8. Export/publish as before.

### E. Onboarding enrichment (World Architect card import → world)
1. UI (`handleAnalyzeCard` / batch ≤3 workers) → `POST /world-vault/onboarding/analyze-card` → `analyze_card_for_onboarding`: deterministic unpack → avatar vision pass → **comprehensive blueprint LLM pass** (editable `world_onboarding` prompt block; trust order card → embedded lorebook → greetings → invention) → heuristic merge (presence kind, summary, location/time, curated locations) → **per-field enrichment** (depth≠fast; one `_run_field_text` call per sparse field — personality/scenario <120 chars, world <300, locations desc/atmosphere/image_prompt thresholds; keep-if-longer; failures degrade silently to heuristics with `provenance=fallback`) → calendar/schedule rescue → provenance/completeness. **No DB writes during analysis.**
2. Edit in UI: `CardSourceInspector` (raw card provenance), `ScenariosMappingTab` (Refine All / Enrich Greeting), `StatekeeperTurn0Tab` (tension, locked fields, tick clock editor). Granular re-runs: `extract-scenarios|extract-visual-tags|extract-statekeeper|extract-world-lore`, `enrich-field`, `enrich-stage`; "Auto-Architect All" chains them. Enrichment settings `ai.enrichmentDepth|Temperature|MaxOutputTokens|UseVision` in `config.json`; LLM mutations use a 300 s client timeout. Live kind is `world_onboarding` (`field_enrich` registration inert).
3. Commit (`POST .../commit`): world create-or-merge by name → lorebook (embedded mapped or synthesised) → locations (+edges with `travel_ticks` 5–240) → characters (tags normalized, schedule, avatar) → opt-in NPCs → persona → scenario/chat with seeded snapshot + Timeline. Crossover tab commit auto-grants then creates chat in target world. Plain `POST /characters/import/commit` with `scope=character|world` shares the same parser/blueprint; bundles adopt their world only when the character has no real world yet.
4. Symptom "needs a 2nd run": by design — timeouts are **not retried** (may already be billed), `fast` depth skips all field passes, ≥threshold fields count as card-authored, blueprint JSON truncation falls back to heuristics. Completeness/provenance panel is the tell; re-running analysis is safe (nothing committed).

### F. Timelines / world tick / travel / merge / crossover
- **Spine read**: `GET /chats/{id}/timeline` (or stories) → bounded payload (COUNT + newest-500 SQL window, `?before_seq=` older pages, `head_seq` separate lookup) → `TimelineSpine` / WorldHub DAG.
- **Fork/rewind**: spine dot → `POST /chats/{id}/branches` / `POST /stories/{id}/branches` / `POST /timelines/{id}/rewind` (confirm dialog) → `timeline_service.fork_timeline`/`snapshot_at` (first-parent walk to nearest snapshot; approximate fallback = source's current snapshot).
- **World tick (manual)**: `run_world_tick` prepare (presence-aware cast: place excluded, entity annotated) → LLM ≤4 events + optional `new_tick` → persist (chat-only snapshot, chronology cap 30 here vs 50 elsewhere, `npc_whereabouts` per actor) → sealed `world_tick` commit; rewound → fork first. No target chat → events only, nothing persists.
- **Travel**: `POST /timelines/{id}/travel` → `compute_travel_path` (Dijkstra) → clock advance + location move + commit. **Merge**: preview → execute (deterministic reconcile, §3) + optional Canon Chronicle entry + sealed 2-parent commit. **Crossover timeline**: `POST /worlds/crossovers/timeline` (grant either direction required) → new World inherits source calendar, genesis = merged latest lived snapshots → owner Chat/Story + Timeline.
### G. Provider lifecycle — updated for ac545af6
`ProviderService` CRUD (config merged, null doesn't remove keys; save-validation now merges `deploy_config`, update re-validates when present). `setup_provider` requires an engine, waits ≤30 s. Health: Modal tiers (probe target now always `ComfyUIStable` — snapshot-aware probing removed with the memory-snapshot helper, §8) → remote/direct `/vram/status` → inferred warm window; `LoadBalancer` gates on `healthy` (capability probes now parallel via `asyncio.gather`); `enabled:false` intentional. Deploy via `bash scripts/deploy.sh {list,check,image,tts,llm,beam,all} [--dry-run]` (beam = 7 deployments incl. `comfy-gpu-fast`) or `POST /api/v2/providers/deploy` (host CLI required; body now accepts `app_name`/`gpu_type`/`scaledown_window`; handler builds `deploy_env` from the row's deploy config — Beam `BEAM_GPU_TYPE`/`BEAM_FAST_GPU_TYPE`/`BEAM_GPU_KEEP_WARM`, Modal `MODAL_GPU_TYPE`/`MODAL_APP_NAME`/`MODAL_GPU_SCALEDOWN`/`MODAL_FAST_GPU_TYPE`, TTS `MODAL_TTS_SCALEDOWN` — request overrides win, threaded through `provider_deploy.run_deploy/stream_deploy/_child_env`; this makes a **second Modal deployment (new app name/GPU tier) creatable from the UI**). DeployTab shows app-name+GPU overrides only when target ≠ beam (no scaledown control despite the backend field). Perf pass: Beam WS open retries ×3 + 64 MB frame cap, history poll 0.25 s steps, `GPU_TIMEOUT` 600→3600; Modal conditional `/free` (unload only on stall/model-set change), deferred cadence restart, volume-reload skip on fresh containers, 0.25 s ready poll; progress writes throttled ~20 Hz for non-terminal frames. Unconfirmed main-file model delete from a provider → 502 with status untouched. Sleeping remote LLM `/models` returns empty list (no fabricated placeholder).

### H. Deleting a file — carried over
`DELETE /api/files/{filename}` → safe-path → file+sidecar removal → thumbnails → `_soft_delete_assets` (stamp `deleted_at`; scrub `StoryChapter.image_paths`, `Message.image_path`, `CollectionImage`, session counters). All deletion paths funnel here; register new file references there.

---

## 5. State and data

**Source of truth:** PostgreSQL 16 + pgvector. Core entities (`core/entities.py`): Character, Chat, Message, Story, StoryChapter, StoryChapterRevision, StoryBeat, Lorebook, LorebookEntry, Persona, World, Location, Scenario, VoiceModel, CharacterMemory, Provider, Job, Asset, Collection, DirectorTrace, **Timeline, TimelineCommit, LLMModelCapability**. Repositories in `infrastructure/repositories/`. Assets are also indexed in the `assets` table; output files exist on disk.

**World membership:** every member table (Character, Lorebook, Location, Scenario, VoiceModel, Story, Chat, Timeline, Persona — `world_ownership.MEMBER_TABLES`) has `world_id` NOT NULL; "no world" = the shared bucket row (cannot be deleted; world delete re-homes all members to it). Writes via `link_to_world`; forward gate `assert_world_compatible`, reverse move gate `assert_no_ungranted_references`. Persona `world_id` is home/soft scope only. `GET /worlds` returns per-world member `counts` (feeds `WorldLinkRow`).

**Persisted config/state:**
- `Chat.state_snapshot` / `Story.state_snapshot` — world clock (tick-authoritative), tension/fate, characters, inventory/quests/relationships, `locked_fields`, `chronology_log`. Writers: Statekeeper (via `updater_service.snapshot_copy` — shallow copies share nested dicts and can silently emit no UPDATE), rewind, time-jump, world tick, travel, merge, crossover genesis. `timeline_commits.snapshot_after` is the per-commit record (chat = full snapshot; story = thin `{memory, chapter_id, beat_id}` + nested `state_snapshot`). `Chat`/`Story.timeline_id`, `Timeline.head_commit_id` pointers.
- `DATA_DIR/llm_config.json` (`services/llm_config.py`, atomic write, mtime cache) — canonical `role_targets`; legacy `active_*` keys migration inputs only. `PUT /llm/default-provider` is gone (405).
- `config.json` (`COMFY_CONFIG_PATH`, prod = `/data/config.json`; env > file > `DEFAULT_CONFIG`). Notable: `jobs.5xx_max_retries=1`, `ai.maxContextTokens` (ceiling 32768, Dec-10 aligned UI slider), `ai.ragMaxDistance=0.6`, `ai.enrichmentDepth|Temperature|MaxOutputTokens|UseVision`, `ai.idleSimEnabled`, user `system_prompt_library`, `roleplay.{label_speakers,narrator_prefix,image_prefix}`. Shipped repo `config.json` is now a minimal override; its `generator.prompt_shortcuts` is outside the write allow-list (loader deep-merges regardless) — impact **unverified**.
- System prompts (`PUT /api/settings/system-prompts`): unknown keys → 400 nothing persisted; emptied known key removes override. 34 blocks incl. `world_*`/`onboarding_*`.
- localStorage — generator drafts, sidebar collapse, UI settings, `utils/safeStorage` try/catch guards on writes.
- **Frontend rule:** Zustand = UI/drafts only; React Query = all server data + realtime writes (staleTime 5 min, mutations retry 0). Vault keys `['world_vault', X, …]` via `buildQueryKey`; timelines use chats/stories-scoped keys (`useChatTimeline`/`useStoryTimeline` in `hooks/useTimeline.js` — same file also holds the Activity `useTimeline`). Composite invalidation via `invalidateVaultAggregates`/`invalidateWorldMembership`/`invalidateModelCaches`/`useGallery`; a mutation missing these leaves lists stale up to 5 min.
- **Startup recovery:** PENDING/RUNNING jobs re-enqueued; POST_PROCESSING completed not re-run. Preserve when touching lifecycle.

---

## 6. Config and external dependencies

**Env (`COMFY_*`, `.env.example*` canonical):** `COMFY_DATABASE_URL`, `OUTPUT_DIR`, `INPUT_DIR`, `COMFY_PREVIEW_CACHE_DIR`, `HF_TOKEN`, `CIVITAI_TOKEN`, `MODAL_TOKEN_ID/SECRET`, `BEAM_API_KEY`, `COMFY_CORS_ORIGINS`, `COMFY_WORKER_BACKEND_URL`, `COMFY_BACKEND_BIND`, `COMFY_FRONTEND_BIND`, `COMFY_WARM_LOCAL_MODELS` (default on), `COMFY_IDLE_SIM_ENABLED`/`COMFY_IDLE_SIM_INTERVAL_SECONDS` (lifecycle registration switch), `COMFY_UVICORN_RELOAD` (prod compose = 0), DB pool vars, `COMFY_PROVIDER_TOKEN`, upload/export caps, maintenance-sweep knobs (`COMFY_5XX_MAX_RETRIES` etc.). `PGVECTOR_TEST_URL` enables Postgres/pgvector tests. New reads in ac545af6: `BEAM_FAST_GPU_URL`, `BEAM_FAST_GPU_TYPE`, `WS_OPEN_ATTEMPTS` (×3), `WS_MAX_SIZE_MB` (20→64), `MODAL_FAST_GPU_TYPE`, `MODAL_FAST_GPU_SCALEDOWN`; `ENABLE_MEMORY_SNAPSHOT` now dead.

**Runtime settings:** see §5. Context budget: explicit caller budget wins (chats/stories: per-chat → `ai.maxContextTokens` → 4096); otherwise follows the resolved model's registry/capability window. Pipeline limits (`core/pipeline_limits.py`): autonomous turns 4, continuation attempts 4 total, agentic images 2/turn, act tokens 2048, gates 0.55/0.65, chain probabilities 1.0/0.65/0.50, Director 15 s, triage 20 s, job inactivity 600 s.

**External services:** Modal (image, TTS, `tnh-llm` llama.cpp), Beam (GPU/storage/download/extractor/LLM/TTS), direct ComfyUI, remote agent, CivitAI, HuggingFace. `modal_llm` alias `modal_vllm` is llama.cpp, not vLLM. **When missing:** DB down → startup fails. No Modal/Beam creds → only those providers fail. CivitAI/HF down → Discover/autopopulate/resync fail, generation unaffected. Missing models → 400 `MissingModelsError`, not a queued job. Engine absent → provider `unavailable`, not crashed.

**Contracts pinned by tests:** `test_deployable_contract.py` (Modal expectation now only `ComfyUIStable`), `test_provider_core_parity.py` (deliberate fork — do not unify), `test_api_docs_contract.py`, `test_env_contracts.py`, `test_crud_tails.py`/`test_update_null_guards.py`/`test_settings_exposure.py`, plus newer `test_timelines.py`, `test_timeline_merge.py`, `test_living_world_service.py`, `test_world_anchors.py`, `test_model_capabilities.py`, `test_llm_config_resolution.py` (now committed), `test_reset_roleplay_data.py`, `test_prompt_parity.py`; frontend `vaultQueryKeyInvariants`/`queryErrorInvariants`. The three `test_memory_snapshot*` files were deleted with the helper.

**Docker:** `docker-compose.yml` = `db` (pgvector/pg16) → `backend_v2` (mounts `./data:/data`, `./:/comfyui:ro`, publishes loopback `8002` + `${COMFY_BACKEND_BIND:-10.10.0.1}:8002`, `COMFY_CONFIG_PATH=/data/config.json`, `COMFY_UVICORN_RELOAD=0`, deliberate `PYTHONPATH=/data/modal_pkg`, `/api/ready` healthcheck) → `frontend_v2` (nginx, `5174`). Dev override mounts `./backend_v2:/app` + reload; without it edits don't reach the backend. `scripts/preflight.sh` creates external `metrics`/`proxy` networks. `backend_v2/scripts/reset_roleplay_data.py` wipes roleplay tables (maintenance script; behavior **unverified** this pass).

---

## 7. Symptom → suspect table

| User says | Look first (in order) |
|---|---|
| "The thing in the sidebar doesn't update" | React Query key/invalidation for that entity (`invalidateVaultAggregates`, model/gallery invalidators); 5-min staleTime makes a miss look permanent; nav mismatch → `EXPERT_TOOLS` |
| "That button does nothing" | Mutation error toast; 422 `extra='forbid'` (BatchStory §8); disabled guard; route not in nav → `App.jsx` + network tab; route-guard redirect on 404 |
| "It feels slow after I import" | `in_process_reconciliation` downloads, model-sync toasts, `useModelDirectories` 20k cap, gallery page-0 refetch, provider cold start |
| "It's stuck / spinner forever" | `QueryErrorState` (failed fetches), backend 500, `api/client.js` timeout (408) |
| "Chat stops mid-reply" | Socket.IO reconnect (1→30 s), 300 s per-job watchdog, provider timeout/`context_length` prune-retry, origin filtering |
| "Reply is flat / Director did nothing, no error" | **Expected-ish now:** Director is routing-only — check `context_trace.director_decision`/`selected_agent` + Studio traces; missing decision = `send_message_director_eval_skipped` (all Laya tiers down → fail-closed → default character). Prose quality = card + variant + charter |
| "Statekeeper did nothing / flat on Modal/Beam/Anthropic but fine on OpenAI-compat" | `response_format` dropped on Anthropic/Modal/Beam (§8 matrix); else updater gate 0.55, ungated keys dropped+logged, `locked_fields` |
| "No images in reply" | Illustration gate 0.65, image counter cap 2, `director_enabled=false` disables whole post-turn block |
| "Illustrate says already in progress (400)" | Duplicate guard found active `scene_prompt|scene_illustrate|chat_image` job for chat+branch (50-job scan); wait or check Background Tasks for stuck PENDING |
| "Clock wrong: header Day 1, spine Day 7 / Bell noun wrong / jumps to midnight" | Three stores (§3 clock): seeder inherited-snapshot short-circuit, legacy `clock_tick=null` band-start renders, updater phase-only reset to band start (`updater_service`, `timeline_service`, `worldClock.js`, `WorldStagePill`); migrations 124/128 applied? (needs DB) |
| "Literal `{{char}}` everywhere" | Cyan chip = display ctx gap (cosmetic; server still expands). Red chip = unknown macro → verbatim to model (fix token). Plain text = surface without `MacroText`. In reply text = backend verbatim tails (§8) |
| "Enrichment failed, second run worked" | Silent per-field degradation: timeout not retried, `fast` depth, ≥threshold treated as authored, JSON truncation → heuristics. Check provenance/completeness + depth + provider health (§4E) |
| "Tags ended up in image prompts / tags vanished on export" | Two fields: `tags` (card metadata) vs `visual_tags` (image). Check which `CharacterModal` input was edited |
| "Export says V3 but SillyTavern shows V2" | Default/v3 exports carry **both** `chara` (V2) and `ccv3` chunks; client picks one. Expected |
| "Bundle import didn't restore my world" | Adoption only when character has no real world; pack-shared world wins by design |
| "I rewound and sent — now I'm in a different chat" | Send-after-rewind auto-fork (§3) — by design; story fork only with prompt + beat HEAD |
| "Rewound but header/state didn't change" | Snapshot-less legacy commit (approximate, no restore) or story rewind (HEAD-only) |
| "Fork button greyed on spine" | Commit kind has no `message_id`/`beat_id` (system/world_tick/travel/time_jump/merge) |
| "World tick button did nothing / no tick dot" | No target chat (WorldArchitect destination tick = preview), `tick_phases` unset, seq-collision swallowed, or tick forked into `forked_chat_id` |
| "'crossover grant required' / foreign item blocked" | Exact strings: timeline mint `"crossover grant required before creating a crossover timeline"`; merge `"Cross-world merge requires an active crossover grant…"`; attach `"… belongs to world '…' — grant a crossover from that world first."`; move `"… still referenced by … without a crossover grant."` Also: grant direction reversed, bucket-as-scope still needs grant, wizards disable foreign items even when granted, travel strict same-world |
| "NPC not where tick/schedule said / present list empty" | `npc_whereabouts` dict-vs-string resolver mismatch (§8), schedule slot location_id/name mismatch, WorldHub preview scrubber defaults Day 1/first band |
| "Travel refused: rewound / different world" | `execute_world_travel` guards; pill advertises 30 ticks where backend unreachable = 45 |
| "Time jump blocked" | Rewound timeline (backend refusal toast; pill doesn't check client-side) |
| "Merged timelines lost whereabouts/mood/skills" | `_reconcile_snapshots` unions only inventory/quests/relationships + 8 scalars + clock; rest silently target's |
| "Images missing after generation" | Asset reconciler, `wait_for_gallery_outputs`, POST_PROCESSING recovery, soft-delete scrub path |
| "Story from Batch doesn't open / Failed to create story" | Known `sequence` 422 (§8) — verified still present |
| "New story doesn't appear in sidebar" | Missing vault invalidation on a raw-client create path |
| "Export/comic takes forever" | Paid per-panel jobs (≤3 concurrent, 300 s each); static comic is PIL only |
| "Provider shows offline but works" | Telemetry misses, `enabled:false` (paused), warm-window inference; Modal "cold" is normal |
| "Job timer starts at minutes instead of 0" | `serverNow()` (`api/client.js` Date-header anchor); compare `client_submitted_at` vs `api_received_at` on the row |
| "Settings don't stick" | `config.json` vs env precedence; `llm_config.json` atomic write; UI localStorage |
| "Chat lost world state/clock" | `snapshot_copy` rule, `MutableList` in-place mutation, gate filtering, Director-off snapshot omission |
| "Voice presets don't apply" | `voice_preset` saved + read before `voice_profile` (migration 110) |
| "Search returns nothing for a type" | Type-filter SQL guard; `?type=` singular vocab; `ai.ragMaxDistance` (0.6 default; 2.0 ≈ old unconditional) |
| "Wrong/default model answered" | Role-target resolution + compat fallbacks (§8): model-only pins take role provider; `resolve_fallback_chain` substitutes default model on resolver failure; submission warn-and-proceed |
| "Custom OpenAI-compat model isn't in picker" | `GET /llm/available-models` lists only the default provider's models; use Model Cluster free-text Model ID or provider-scoped picker |
| "Model delete from provider fails 502" | Confirm-before-flip: no engine / non-in-process / unconfirmed bytes → 502, status untouched |
| "Files list 400s on big limit" | `limit > 200` rejected 400 (output listing); page with `offset` |
| "Double-clicked retry / retry did nothing" | Fixed Dec-09: CAS claim + copy in one transaction converge on one job; missing models consume nothing |
| "Fast mode job failed immediately / Batch job failed for no reason" | Persisted toggle leaked to Batch (no UI there) or LB routed fast job onto Direct/remote/fast-disabled provider → honest non-retryable refusal at dispatch (§3 Fast mode). Check provider settings: Modal needs `fast_mode_enabled` + redeployed fast class; Beam needs `gpu_url_fast` |
| "I changed fast GPU type but nothing changed" | `fast_gpu_type` is deploy-only on Modal+Beam — needs redeploy; registry labels say so. Beam fast keep-warm has no row forwarding |
| "Remixed a fast job and it ran standard" | Gallery FeedCard `remixSnapshot` omits `fastMode` — silent downgrade gap (§8) |

---

## 8. Fragile or surprising (verified unless marked)

**Still broken (code-checked this pass):**
- **Batch Story save**: `BatchStory.handleContinue` posts `{title, content, sequence: 1}`; `ChapterCreate` is `extra='forbid'` without `sequence` → 422 "Failed to create story". Generation half was repaired (job polling + client-side split) — paid generation now succeeds, save still fails. Verified directly.
- **`story_batch_generate` has no classifier**: falls through as `chat_reply` (expects `chat_id`); variant prose never persisted server-side; frontend masks by reading job text.
- **Pipeline numbering contradiction**: stages numbered update=4/illustrate=5, execution illustrate→update via `audit.next_stages` (now documented, not resolved). Continuation-inside-audit halts illustrate/update/chain that turn.
- **Triage/chain write no `DirectorTrace`**: `triage_stage` omits `chat_id`; chaining has no `chat_id` param. Only audit traces — Studio's "pre-generation triage trace" claim is false.
- **`response_format` matrix**: forwarded by OpenAI-compat (`strict:false`) + Google + Remote/engine-proxy; **dropped by Anthropic, Modal-llama.cpp, Beam WS**. Schema-bound jobs (Statekeeper, memory) run unconstrained on those transports. No validator/retry; lenient parsers.
- **Fail-closed absorption**: send handler catches broad `Exception` → warning log only, Director-less turn, no user-visible flag. Compat residuals: `resolve_fallback_chain` → default model; submission `_resolve_and_validate` warns and proceeds with `target=None`; `llm_workflow` stamp failures warn-and-continue.
- **Director-off chats**: whole post-turn block (audit/illustrate/update/chain/memory) gated on `director_enabled`; snapshot also omitted from prompts. No `elif character_id` memory fallback.
- **Two comics**: static PIL `?format=comic|webtoon` vs paid `/export-comic` panel generator. Naming collision unchanged.
- **Pagination headers backend-only**: `X-Total-Count/Hasmore/Limit/Offset` written, never read by frontend; pages fetch whole tables.
- **`useAgents` mismatch (inverted)**: frontend sends `include_disabled`, route reads `enabled_only` — `include_disabled=false` silently still returns disabled agents.
- **Palette comment lies**: claims `EXPERT_TOOLS` supplies a Worlds row; `navigation.js` has none. `/worlds` sidebar-only; WorldHub navless (§3).
- **Unlinked routes**: `/world-map`, `/relationship-timeline`, `/image-to-story`, `/batch-story`, `/providers/cost`, `/worlds/:worldId` have no nav/palette entry.
- **Model-only pins don't pin provider**: `llm_provider_id` decides; model-only pin takes role target's provider. Provider-carrying pins now win end-to-end (changed).
- **Character update `extra=ignore` vs create `extra=forbid`**: typo'd fields on update 200-and-drop (own comment admits it); known fields (`group_greetings`/`creator`/`version`, `tags`/`visual_tags`/`presence_kind`) now round-trip.
- **`MutableList` + shallow `state_snapshot` copies** still lose in-place writes; convention holds in audited writers, mechanism unchanged (full sweep **unverified**).
- **Worker heartbeats** open a fresh psycopg2 connection per heartbeat (`worker_registry.py`, ~10 sites).
- **`prune_stale_providers` is a deliberate no-op** (nothing writes `_server_last_seen_at`); hardened/intentional in Dec-10.
- **Voice cloning unreachable**: `build_voice_clone_workflow` deleted (tombstone only); Voice Design/Speak is the live path.
- **`llm_trace` write-only** (no reader). Memories sub-claim changed: `useMemories` hook now exists (page surfacing **unverified**).
- **Persona (corrected)**: `world_id` mandatory NOT NULL + bucket-backed + in `MEMBER_TABLES` since 121/122 — but soft scope: offered everywhere, never gated ("a persona is the user"). Old map's "global" and the Dec-10 scout's "still global" are both wrong.
- **`npc_whereabouts` shape mismatch**: tick writer stores dicts, presence resolver coerces with `str(v)` → live overrides effectively never resolve (strong code evidence; runtime **unverified**).
- **Idle-sim on rewound chat**: refreshes original chat, ignores returned `forked_chat_id` → idle reply built pre-tick.
- **Story asymmetries**: rewind HEAD-only (no state restore), time-jump writes no live snapshot, manual tick via `timeline_id` persists nothing. Chat tick with no chat likewise persists nothing.
- **`append_commit` seq derives from HEAD**: callers forgetting the rewound guard collide on unique seq (tick fork-fallback deliberately relies on swallowed collision).
- **Merge partial-write silence**: canon entry + marker message failures swallowed; service commits internally.
- **Wizards disable foreign items even when a grant exists** (partition-based, no grant lookup). Generic graph-edge DELETE can delete a grant bypassing the dedicated revoke guard.
- **Clock display disagreements**: pill travel fallback 30 vs backend 45 unreachable ticks; WorldHub preview hard-coded Day 1/first band; chronology caps differ by writer (tick 30 vs updater/travel/merge 50); legacy `clock_tick=null` renders at band start.
- **Dead-but-live `director_directive`** param (never set by send path; pinned by parity test). **Duplicate-illustration guard** scans only 50 active jobs (Python-side match) — can miss under load; autonomous stage doesn't call it. **Bucket content unnamed**: bucket lore/locations inject grant-filtered while name/description suppressed. **Macro tails**: unknown/empty-persona/fixed-with-args/depth>4/scan>2000 reach model literally; `pick` not sticky per chat. **Hour-slip heuristic** in calendar normalization can scale legit tiny-tick calendars; genre-keyword fallback calendars brittle. **Two presence-kind heuristics** (plain import vs World Architect) can classify same card differently. **`_find_existing_world_by_name`** merge keying exact-name (normalisation **unverified**). **Empty-ctx macro surfaces** (`buildMacroCtx({})`) show raw `{{char}}` chips by design. **Load balancer** residual bare `except` in capability/engine probes (debug-logged only for cache probe). **TimelineSpine truncation text** may promise Load-earlier button the `has_older` gate hides (**unverified** combination). **Stale docstrings**: `TimelineCommit` "no merge endpoint", `Chat.world_id` "nullable" (both superseded by code).

- **Fast-mode exceptions to "never silently downgrade"** (ac545af6): (1) Gallery FeedCard `remixSnapshot()` omits `fastMode`/`meta.fast_mode` → remixing a fast job silently runs standard. (2) `BeamLLMEngine`/`BeamTTSEngine` (`worker_transport_engines.py`) inherit `supports_fast_mode=True` from `BeamEngine` but their `inference()` ignores `fast_mode` and dials the standard `gpu_url` — currently unreachable (LLM/TTS dispatch drops metadata) but a latent trap. Modal LLM/TTS correctly refuse. (3) LoadBalancer is fast-unaware: a fast job can land on Direct/remote or fast-disabled Modal and fail at dispatch instead of being pre-filtered.
- **Fast-mode config asymmetries**: Modal `fast_mode_enabled` is row-config only with bare `bool()` coercion (hand-edited string `"false"` reads enabled), no env/creds fallback — asymmetric with Beam's `gpu_url_fast` chain. `fast_gpu_type` deploy-only on both; Beam fast keep-warm env not row-wired. DeployTab hides all overrides for Beam (backend `gpu_type` override is API/script-only from UI) and has no scaledown control. Inert `use_snapshot` params remain across engine signatures (accepted, ignored).
- **Memory-snapshot helper deleted** (ac545af6): was a ComfyUI prestartup patch for CUDA-unavailable snapshot capture; `ComfyUISnapshot` removed from `modal_app.py` (snap hook only logged, restore cold-booted anyway), backend plumbing + 3 test files gone, contract expects only `ComfyUIStable`. Residue: `deployables/README.md` still names `ComfyUISnapshot`; rows with `enable_memory_snapshot:true` silently ignored (no migration); already-deployed Modal apps keep the old class until redeployed (backend never dispatches it).
- **Dec-11 audit still-broken** (`docs/.audit/docs-audit-2026-12-11.md` §4, at `da983892`; ac545af6 doesn't touch these paths): `enrichmentAutoGenerateArt` has no consumer (frontend writes, only a getter reads; schema copy claims commit-time art enqueue that never happens); onboarding writes `World.art_prompts.banner_prompt` but `generate_world_art` reads `cover_prompt` first → stored banner prompts silently fall back to template; travel/merge non-idempotent (repeat travel even cost-0 and re-executed merges append again, no `Idempotency-Key`); `bidirectional=false` edges ignored by Dijkstra (only `one_way` honoured; same-id travel returns reachable before existence checks); maint-audit overclaims (F-38 `['jobs']` narrowing not done; B-40a offloaded CivitAI reads only, `autopopulate_model` write loop still inline); frontend invalidation gaps (merge/graph rewind-fork refetch only the graph query → open readers stale; location `generate-image` invalidates nothing; merge/graph/WorldHub untested); `seed_registry_capabilities` callerless; `MACRO_CATALOG` omits `original`/`pick`; migration-129 partial-apply caveat (column present, index missing → returns without creating it); `reset_roleplay_data.py --reset-agents` never deletes `llm_model_capabilities`; `llm_config._global_ai_config` silent bare-except. **Caution:** unmerged branch `maint-pass-2026-12-11` claims fixes for several — not an ancestor of HEAD; do not mark fixed.
**Fixed Dec 9–10 (code-verified at sampled sites):** OverflowError coercion family + finite-float guards (samplers, map coords, config `_number`); migration-128 overflow; tick-phase band-name validation; atomic retry claim+create in one transaction; claim-time model validation consumes nothing; bounded spine payload (COUNT + SQL window) + Load-earlier UI; Beam `tools` forwarding + type guard; seeded templates (`api/templates_data/`, the container-path dir is gitignored); field-enrich via shared `_run_field_text` (kind registration inert); realtime sequence watermark + `cancelQueries` guards + termination catch-and-return; autopopulate failed-approval row deletion removed; storage-guard sites; `snapshot_approximate` from actual anchor; `start_day` bounds; Studio context slider capped 32768 matching backend; `_prior_chapter_messages` limit-4 starvation fixed (last-50 + budget); voice-clone dead code deleted; `prune_stale_providers` documented intentional.

**Deferred per audits (not re-verified — unverified):** two crossover pipelines (I-7), genesis atomicity, `_EVENT_DISPATCH` inline commits, story-fork O(beats), whole-table vault lists, `reference_cleanup` per-FK branches, `response_format` contract decision (I-11). (Server-side spine pagination is **done** — bounded loader shipped; an earlier deferred listing was stale.)

**Docs:** `docs/api.md` generated block current (324 paths; `ac545af6` added no route paths — decorator diff empty — so no regeneration needed; Fast-mode/deploy-field prose is undocumented, path-based contract can't see body fields). Audit counts at `da983892` (Dec-11 audit claims, not re-measured): backend 4,783 passed / 7 failed / 9 skipped; frontend 2,223 passed / 10 failed / 264 files. Counts shifted by unknown amount under `ac545af6` (provider tests changed, memory-snapshot tests deleted) — treat as **unverified** at HEAD.

---

## 9. How to run, build, test

```bash
bash scripts/preflight.sh   # creates external metrics/proxy networks
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -V -d
# Containers: tnhfantasy-backend, tnhfantasy-frontend, tnhfantasy-db
```

- Dev override mounts `./backend_v2:/app` and repo at `/comfyui`; without it edits don't reach the backend. Frontend **5174**; backend **8002** loopback (+ optional named bind). Backend outside Docker: `cd backend_v2 && .venv/bin/uvicorn api.main:app --host 127.0.0.1 --port 8002 --reload`.
- Backend tests (prefer in-container): `docker exec tnhfantasy-backend python -m pytest -q tests/test_job_service.py`; single test with `::test_name`. `pytest.ini` uses `-n auto` (host OOM'd) — targeted files, `-n 2` for full run; never run vitest concurrently with pytest. June-count baseline per audits: ~4.6–4.8k tests.
- Test gotchas: override **both** `api.deps.get_session` and `infrastructure.database.get_session`; use `session` fixture; repo-root lookups via `tests/repo_paths.py`; Postgres tests need `PGVECTOR_TEST_URL` (set in CI).
- Lint: `cd backend_v2 && ruff check .` (F only, F401 on; run from `backend_v2/`, root ruff reports ~450 unrelated errors).
- Frontend: `cd frontend_v2 && bun run verify` (= lint → test → build); single file `bun run test -- src/path/file.test.jsx`; e2e `bun run test:e2e` (own server on 5174; `test:e2e:ui`/`test:e2e:fullstack` splits exist).
- Regenerate API docs after router changes: `cd backend_v2 && .venv/bin/python ../scripts/generate_api_docs.py`.
- Deploy workers from host: `bash scripts/deploy.sh {list,check,image,tts,llm,beam,all} [--dry-run]`.
- Roleplay data wipe (maintenance): `backend_v2/scripts/reset_roleplay_data.py` (behavior verified only via its tests' existence — **unverified** here).
- CI is manual-only (`workflow_dispatch`); run checks locally.

---

## 10. Unverified or unclear

- Exact runtime status codes and live behavior were read from code, not executed (no live API/DB calls this pass); audit test counts are doc claims.
- Whether migrations 124/128 backfills fixed any specific user's clock rows (needs DB); HTTP status for `ValidationError` (frontend comments say 400); frontend navigation landing after send-after-rewind auto-fork; whether browser 300 s abort cancels server enrichment.
- `"timeout"` engine label plumbing in `_run_llm_text` (producer side); retry-concurrency under real multi-process load (pinned by construction, no harness); `field_enrich` kind registration is inert documentation only.
- `CardSourceInspector` search-filter wiring (state exists, sections read unconditional); `CalendarStripEditor` host page(s); `WorldStagePill` full popover labels; `StoryHeader` pill props; `MessageItem`/`TavernMessage` macroCtx construction at call sites.
- Whether `context_builder` injects `npc_whereabouts`/presence beyond the verified `[Present at …]` section; chat send `append_commit` call-site detail (inferred via `seal_commit` + grep); story updater phase-crossing parity (grep-level).
- `_find_existing_world_by_name` normalisation; `generator.prompt_shortcuts` shipped-vs-allowlist impact; `reset_roleplay_data.py` behavior; `world_hub.py` search endpoint detail. (`docs/api.md` regeneration: done Dec-11, 324 paths no-diff; `ac545af6` added no paths — see §8 Docs.)
- Whether any picker honours `is_placeholder` on available-models fallback; pinned-provider shortcut exploitability in submission; `ModelDetailsModal` sync payload `file_id` presence; `context_builder` presence injection completeness (above).
- Deferred audit items listed in §8 (I-7, B-25, B-40c, P-16, N-10, I-11) not re-verified this pass.
- Fast mode at runtime: no live Modal/Beam deploy or generation inspected this pass; whether deployed apps have actually been redeployed with the fast classes is unknown (fast + enabled on an un-redeployed Modal app would fail at dispatch). Whether `load_profiler_node` survives in the standard/fast Modal image after `image_snapshot` removal — unverified. Downstream consumption of newly factory-passed LLM defaults beyond the Beam worker-transport fill — not traced. `DirectTTSEngine.default_voice` consumption not found (stored only).
- Test counts at `ac545af6` (suites not run); api-docs contract pass is by inspection (path-shape), not execution. Whether `crud.py`'s non-formatting edits (registry-side validation, alias/deploy-config checks) altered request/response shapes beyond route paths — unverified.
- Carried-over areas not re-traced this pass (image pipeline internals, model-manager internals beyond F-30, provider lifecycle beyond Beam/tools, gallery internals): claims rest on the previous map + audit corroboration.
