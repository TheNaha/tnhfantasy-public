# Backend Documentation

The backend of TNHFantasy (`tnhfantasy-backend`) is built with **FastAPI** (Python 3.13), serving as the core engine for job queuing, orchestration, and communication between the frontend and inference providers.

## Key technologies

- **FastAPI:** high-performance web framework for APIs.
- **SQLModel / PostgreSQL 16 + pgvector:** relational store for jobs, providers, World Vault entities (characters, chats, stories, lorebooks, …), settings, and a filesystem-synced Asset index. pgvector powers semantic Lorebook and memory retrieval.
- **Socket.IO:** real-time bi-directional communication with the frontend for job status updates, mounted on `/socket.io`.
- **HTTPX:** asynchronous HTTP client for non-blocking requests to external providers.
- **Structlog:** structured logging.
- **Prometheus:** metrics exposed at `/metrics` via `prometheus_client`.
- **Retries:** hand-rolled equal-jitter exponential backoff in
  `services/job_runner.py` (`maybe_retry_current_provider`). `tenacity` is still
  listed in `requirements.txt` but nothing imports it.

## Architecture

The backend consists of several key modules, in a strict **routes → services → repositories** flow:

1. **API Routes (`backend_v2/api/routes/`):** REST endpoints for jobs, models (and `models_external`), providers, collections, generation, settings, statistics, health, files, websockets (and `worker_ws`), gallery, interrogate, nodes, prompts, and the World Vault (`/api/v2/*`). The World Vault routers are registered once in `api/routes/world_vault/__init__.py`.
2. **API infrastructure (`backend_v2/api/`):** app setup (`app_setup.py`), dependency injection (`deps.py`), error handlers (`error_handlers.py`), startup orchestration (`lifecycle.py`, `startup_helpers.py`), and the Socket.IO manager (`routes/websocket.py`).
3. **Services (`backend_v2/services/`):** business logic — job queue, job service, job runner, job submission, job processing (including the chat pipeline), load balancer, provider service, provider status/lifecycle/reconciliation/deploy/runtime, chat pipeline, pipeline runner/stages, the Director (`decision_service.py`, `laya_runner.py`), illustrator, updater, asset reconciler, LLM router, embedding service, RAG pipeline, world ownership/integration/onboarding, and more.
4. **Core (`backend_v2/core/`):** domain entities (`entities.py`), domain events (`events.py`), domain exceptions (`exceptions.py`), DTOs, pipeline limits, workflow builder/parser/postprocess, scene graph, provider capabilities.
5. **Infrastructure (`backend_v2/infrastructure/`):** database setup, migrations (`migrations/steps.py`, no Alembic), HTTP client, image processor, logging, metrics, request dedup, scheduler, background tasks, the worker registry + WS protocol + cross-process dispatch listener (`worker_registry.py`), and repositories.
6. **In-process engines (`backend_v2/services/engines/`):** Modal (image, LLM, TTS), Beam (image, LLM, TTS), Direct ComfyUI/remote-agent transports, the hybrid engine, Anthropic/Google direct LLM engines, and TTS engines, all implementing the `InProcessEngine` contract in `base.py`. The backend never runs ComfyUI itself — inference always goes to a worker.

### Service layer map

`backend_v2/services/` holds the business logic; the module docstring of each
file is its authoritative description. This table is a map for orientation — it
names the modules a newcomer cannot infer from the filename, grouped by the
workflow they serve. It is not exhaustive and not a substitute for the code.

| Workflow | Services |
|---|---|
| Job lifecycle | `job_submission_service` (resolve models → build workflow → validate → create → enqueue, one entry point), `job_service` (job rows and status), `job_queue` (polling worker pool and claim loop), `job_runner` (`execute_job`: provider selection, retry/failover, cancellation), `job_processing` (per-task completion, including persisting a chat reply and running post-turn stages), `job_metadata` (slims client-supplied model records), `job_boot_metrics` (`boot_seconds` on the first provider event) |
| Providers | `provider_service` (CRUD, credential encryption, worker-token minting), `provider_lifecycle_service` (setup/shutdown, reconcile triggers), `provider_status_service` (per-provider sync counters), `provider_reconciliation_service`, `provider_telemetry_service` (polling + per-provider status engine), `provider_runtime` (`in_process` vs `external_worker` target), `provider_client` (calls an engine, maps failures to `ProviderCallError`), `provider_deploy` (runs `scripts/deploy.sh` with DB credentials), `provider_probe`, `provider_utils` |
| Models | `model_service`, `model_downloader` (component downloads through engines), `model_reconciliation` (provider listing vs model table), `model_civitai_sync` (CivitAI metadata), `model_preview_service` (preview cache/prefetch), `model_availability_service` (pre-flight model check + LB filter), `in_process_reconciliation` (scheduled sweep), `checkpoint_recommendations` (checkpoint metadata/recommendations for `GET /api/models` and `llm-config`), `external_model_service` (CivitAI/HF lookups and tag rules), `model_capabilities` (persisted per-model context/output/feature registry — see "Model capability registry" below) |
| Chat & story pipeline | `chat_pipeline` (the stage manifest), `pipeline_runner` (walks it), `pipeline_stages` (stage executors), `context_builder` (lorebook injection, prompts, pruning), `llm_router` (rp/util role → model), `llm_config` (the role-target control plane: `resolve_llm_target` / `resolve_fallback_chain` / `can_provider_serve_model`), `decision_service` (the Director's stored pipeline; exhaustion fails closed), `decision_schema`, `laya_runner` + `laya_questions` (in-process Laya model), `agent_variants` (`variant:<slug>` overrides), `updater_service` (gated state deltas), `illustrator_service` (scene spec → image job), `image_submission`, `orchestrator_service`, `comic_exporter` |
| World Vault & memory | `world_ownership` (membership in both directions: mandatory `world_id`, the shared bucket, crossover grants + the ungranted-reference gate), `world_integration_service`, `world_onboarding_service`, `world_discovery`, `timeline_service` (the one home for all `timelines`/`timeline_commits` writes and the `Chat`/`Story.timeline_id` mirrors: calendar resolution, `create`/`append_commit`/`seal_commit`/`fork`, head/tip, `snapshot_at` — see "Timelines and tick clocks" below), `memory_extraction`, `rag_pipeline`, `embedding_service` (lazy sentence-transformers), `reference_cleanup` (scrub on delete), `character_portability` (card import/export boundaries), `agent_simulation` (opt-in idle simulation: autonomous character activity while the user is away) |
| Assets, metadata, gallery | `asset_reconciler` (filesystem → `assets` rows, thumbnails, blurhash), `asset_metadata_index`, `image_processing`, `statistics_service`, `tag_service`, `session_detector` (groups near-simultaneous generations), `wildcard_service` (prompt wildcards) |
| Cross-cutting | `credential_crypto` (provider credential encryption at rest; `COMFY_CREDENTIAL_SECRET`) |
| Selection & shared builders | `load_balancer` + `load_balancer_factory` (capability-filtered provider choice, per-modality runtime state), `llm_workflow`, `tts_workflow_builder`, `chat_utils` |

## Data storage strategy

- **Relational data:** jobs, providers, World Vault entities, and application settings live in PostgreSQL. The dev/local default in `config.py` is SQLite (`sqlite:///./data/db/comfy.db`) for host-only runs, but the Compose stack always uses Postgres — they are different databases, so data created in one is invisible in the other.
- **Files:** output images generated by ComfyUI are stored locally on the filesystem, partitioned under `data/output/{user_id}/{workspace}/YYYY/MM/DD/`. An `assets` DB table is maintained by `services/asset_reconciler.py` (thumbnails, blurhash, metadata extraction) and is the single source of truth for gallery listing, thumbnail serving, and statistics — the gallery index is never built by scanning the tree. The one sweep that does `os.walk` is the asset relocation migration, which runs off the startup path and no-ops once the output tree is partitioned.
- **No permanent checkpoints:** the backend does not permanently store large model checkpoints, keeping it lightweight.
- **Deleting a file is a multi-table write.** `api/routes/files._soft_delete_assets` is the single place that means "this output file is gone" (single delete, batch delete, thumbnail self-heal, move whose source vanished), and it also drops the path from `StoryChapter.image_paths` and `Message.image_path`, removes the `CollectionImage` rows and recomputes the generation sessions whose denormalised `image_count` / bounds / cover named it (`services/reference_cleanup.scrub_deleted_asset_paths`). A new reference to output files belongs in that function, not in a route. The scrub is the **default** because the delete routes need it, but a *read* path that calls the helper to self-heal the index must pass `scrub=False` (the thumbnail serve route and the two sibling read handlers do): a thumbnail the browser could not render must never cost the user those references, and the bytes are not known to be gone — the read may simply have failed to open a file that exists.
- **A background finaliser must not read the request's ORM object.** `finalize_persisted_job_outputs` snapshots `metadata_` / `workflow` / `task_type` into locals before it starts `complete_when_ready` as a background task (`await_completion=False`, the image/story/tts path). `mark_job_post_processing` → `JobService.update_job` calls `session.expire_all()`, and the request dependency then closes that session, so a later `job.metadata_` read raised `DetachedInstanceError` — which the handler turned into `FAILURE_FINALIZATION` on a job whose generation had already been paid for. Copy the fields the background task needs; do not hand it the request-bound row.
- **A Postgres-ism in a query needs a SQLite answer.** The host-only config runs on SQLite, which has no `md5` and no `concat`. `infrastructure/database.py` registers a per-connection `md5()` (hashlib) so `func.md5(...)` works in both dialects, and the gallery's `sort=random` concatenates with `||` (both dialects) rather than `func.concat` (SQLite lacks it). The cursor hashes `(id, seed)`, so the order is stable and seekable. A new SQL sort must build on SQLite too, or it is a 500 on the host config only — the failure production Postgres never shows.
- **`Chat.state_snapshot` writers copy with `updater_service.snapshot_copy`.** A `dict(...)` copy shares its nested dicts with the ORM's loaded value and `coerce_dict` returns the object it is given, so mutating a nested `world_clock` mutates the old value as well; the flush then compares the new dict equal to the old one and emits no UPDATE at all. That is how a world tick answered "Day 4" and left the clock at "Day 3".
- **OFFSET paging needs a total order.** A page query with `offset` must end its
  `ORDER BY` in a unique column, or rows that tie on the sort key appear twice or
  are skipped when they straddle a page boundary. `ModelRepositoryV2._directory_order`
  appends `ModelV2.id` to every directory sort for exactly that reason: `date_desc`
  orders by `updated_at`, and one folder import stamps every row with the same
  instant. The defect was latent until `useModelDirectories` started walking past
  page 1; keyset paging instead of `offset` would remove the requirement.
- **The ordering lives in the repository, not at the route.** The six World Vault
  repositories (`character`, `location`, `lorebook`, `persona`, `scenario`,
  `world`) each keep their own `select(...).order_by(...)` and hand it to
  `infrastructure/repositories/pagination.paginate`, which applies the page. The
  six copies of that helper had already started to drift; the rule they encode has
  to hold for all six or the one edited alone stops holding it.
- **A helper that catches a driver error must not leave the caller's session
  pending-rollback.** On Postgres a failed statement aborts the transaction, so
  the *next* statement in the request raises `PendingRollbackError`
  (`InFailedSqlTransaction`) and the 500 names a symptom. Use
  `infrastructure/db_recovery._rollback_if_poisoned(session)` in the `except`
  block: it rolls back unless the bind is SQLite, which stays usable after a
  failed SELECT (and `memory_extraction._near_duplicate_ids` depends on that,
  because its pgvector query is *expected* to raise there). `Session.is_active`
  is the wrong predicate — it reports the failed-*flush* state, and a failed
  SELECT leaves the transaction active.

### Timelines and tick clocks

Every Chat and Story owns one first-class `Timeline`
(`services/timeline_service.py`, the only writer of `timelines` /
`timeline_commits`; `Chat`/`Story.timeline_id` mirrors the pointer).
Timelines are **append-only and rewound by HEAD, never by deletion**:

- **Commits** are chat turns, story beats, or `world_tick` system
  commits. `append_commit` allocates `seq = head.seq + 1` under a
  `UniqueConstraint(timeline_id, seq)`; `seal_commit` preserves the
  append-time snapshot on the parent. A commit is sealed once its
  snapshot is final.
- **Rewind** (`POST /timelines/{id}/rewind`) moves `head_commit_id` to an
  ancestor and restores the nearest ancestor snapshot
  (`snapshot_at`, first-parent walk; `(None, None)` means the snapshot
  is approximate, not exact). The abandoned future keeps its commits and
  stays reachable as the tip; a SYSTEM marker message records the rewind
  in the transcript. Nothing is deleted.
- **Fork/branch mints new rows**: `POST /chats/{id}/branches` creates a
  new Chat + Timeline, `POST /stories/{id}/branches` a new Story +
  Timeline. There is no in-place branch switch. Sending from a rewound
  HEAD auto-forks for the same reason. (Message-level `branch_id` values
  still exist inside a chat — that is a different, older mechanism; see
  `docs/architecture.md`.)
- **The spine read is capped and bounded**: `GET /chats/{id}/timeline` and
  `GET /stories/{id}/timeline` return the newest `SPINE_COMMIT_LIMIT`
  (500) commits plus `total_commits`/`truncated` flags, computed as
  `COUNT(*)` + `ORDER BY seq DESC LIMIT 500` (reversed in Python; the
  12-09 payload-only cap is closed). `?before_seq=<seq>` pages strictly
  older commits; the payload then also carries `has_older`/`oldest_seq`,
  and `tip_*` always describes the whole timeline.

**Clocks are tick-authoritative.** `World.calendar` is client-writable
JSON (day noun, era/epoch, hours×minutes, phase bands
`{name, start_tick}`); `resolve_calendar` normalises it into comparable
bands and never raises (legacy string phases spread evenly;
`int(inf)`/`nan` inputs fall back to defaults — the coercion sites catch
`OverflowError` too, as do `advance_ticks`/`format_clock_tick`/
`advance_clock`, the updater's `coerce_int` (string branch included) and
delta/affinity ints, `llm_config._positive_int`,
`model_capabilities._as_int`, `chat_utils.history_row_limit`, and
migration 128's `_pos`; chat sampler/coordinate fields and config
`_number` reject non-finite values at the edge instead). The stored `world_clock.tick` is the
truth: the phase derives from the tick in `append_commit`/`seal_commit`
and in the updater (an `HH:MM` `story_time` label derives a tick the
same way), and `format_clock_tick(day, tick)` is the canonical display.
Two writers advance the clock:

- **Manual world tick** (`POST /world-vault/onboarding/world-tick/{world_id}`,
  `run_world_tick`): an LLM advances the clock, writes `npc_whereabouts`
  into the world snapshot (never into shared Character rows), and
  appends a sealed `world_tick` commit.
- **Silent phase-crossing tick** (the turn path, `updater_service`):
  when a turn lands on a `calendar.tick_phases` phase, a tick commit is
  appended with no LLM call.

A tick **never appends over a rewound HEAD**: the snapshot and clock
still advance, the commit append is skipped (a `seq` collision is caught
in a savepoint and logged `world_tick_commit_append_failed`, never
500ing the tick), and the next send auto-forks. Timeline rewind/fork and
world ticks emit **no events** — clients refresh by invalidation/poll.

## World Architect analyze enrichment

`world_onboarding_service._synthesize_card_blueprint` (behind
`POST /world-vault/onboarding/analyze-card` and
`analyze-existing-character`) never fails the import: every LLM pass keeps
its heuristic/empty fallback on failure. The deterministic packed-split
(`_split_packed_description`) runs first when personality or scenario is
empty — `personality`/`traits:`/`temperament:`/`demeanour:` label lines and
`[Scenario: …]` blocks are lifted into the dedicated fields (scenario kept if
≥20 chars, caps 2000; the description itself is kept whole). Per-field prose
passes (`_run_field_text`) then fill still-sparse fields, each with its own
prompt and a budget from `effective_limits(session, "world_onboarding")`
`max_output_tokens` clamped to floor/cap (≤0 or error → 2000):

- **Gates:** personality <120 chars (non-world cards only), scenario <120,
  world description <300, location row description <180 **or** atmosphere
  <40 (≤6 improved rows; the pass returns `DESCRIPTION:`/`ATMOSPHERE:` lines,
  description replaced only if longer, capped 900; atmosphere capped 300),
  `mes_example` empty. Replacements are capped at 3000 chars.
- **Retries:** prose passes run temp 0.4, retry once at 0.7 on an
  empty/thin reply, keeping the longest and breaking at ≥120 chars — but a
  **timeout is never retried** (the paid call may already be billed; the
  `"timeout"` engine label breaks the loop). The blueprint JSON retries
  once (temp 0.1, compact-output reminder) before degrading to heuristics.
  The lore-synthesis JSON pass does not retry. The individual-field route
  (`enrich-field`) now runs through the same `_run_field_text` helper
  (floor 800); the `field_enrich` role registration in `llm_router` is
  inert documentation — the live path uses `kind="world_onboarding"`.
- **Budgets:** `_field_token_budget` (overhaul) strictly follows the
  resolved model's `effective_limits().max_output_tokens` with **no
  artificial ceiling** unless a caller passes `cap:`; a zero/unresolved
  budget falls back to **16384**. The blueprint pass uses `floor=4096`;
  field floors are 800 (locations 600, stage visual 500, lore 1200,
  schedules 1000–2400) applied as `max(floor, budget)` (or
  `max(floor, min(budget, cap))` when a cap is passed). The
  `ai.enrichmentMaxOutputTokens` leaf is now a **pipeline-default
  sentinel** (default `0`; schema `min 0 / max 32768`, validation
  0–1048576) — the only backend reader now reads `depth`/`use_vision`/
  `temperature` from the enrichment settings, not the token leaf. Field
  temperatures come from `enrichmentTemperature` (default 0.35) except the
  `_run_field_text` 0.4/0.7 retry pair. Depth: `fast` skips the per-field
  fills and the dedicated schedules pass (the main blueprint pass still
  runs); `deep` additionally creates secondary-NPC character rows at
  commit. Structured calls run through `services/structured_llm.py`
  (`run_structured_json`, 180 s default timeout, 1 repair pass at temp
  0.15, previous output capped at 12000 chars) under a process-wide
  concurrency semaphore of 3 (`pipeline_limits.py`, 2026-12-14 A-2).
- **Lore synthesis** (only when the card carries no embedded book) creates a
  `"{world} Lorebook"` with up to 6 entries (content capped 1200) and keeps
  `category`/`tags`/`secondary_keys` through `commit_world_blueprint` into
  `LorebookEntry`. Caveat: the synthesis prompt only asks for
  keys/category/content, so `tags`/`secondary_keys` are almost always `[]`,
  and embedded-book metadata is still dropped in the blueprint build
  (`docs/.audit/docs-audit-2026-12-10.md` §4).

This enrichment is World Architect-only (analyze/commit flow); a plain
`POST /characters/import` stays deterministic-only. See
`docs/sillytavern-compatibility.md` for the card-boundary view.

## Living world: presence, travel, snapshots, merge

`services/living_world_service.py` (plus `timeline_service` additions)
makes a world's cast, places, and clocks queryable instead of implicit:

- **Presence** (`GET /worlds/{id}/presence`, `resolve_world_presence`):
  the query tick clamps to `[0, ticks_per_day)` (never errors), else the
  phase snaps to its tick, else the first calendar phase. Per character,
  precedence is (1) a live `state_snapshot["npc_whereabouts"][name]`
  override, (2) the first matching `schedule` slot — phase-name match wins
  outright, else a `start_tick`/`end_tick` range with overnight wrap
  (`start == end` = all day) — (3) `default_location` by name, else
  roaming. `presence_kind` is reported but never filters anyone out, and
  schedule `probability` is never read. The chat prompt injects a
  `world_presence` section (≤10 present characters; failures swallowed at
  debug) and an "Off-screen whereabouts" line from `npc_whereabouts`.
- **Travel** (`GET /worlds/{id}/travel-path`, `POST /timelines/{id}/travel`):
  Dijkstra over `WorldEdge(connects_to)` in one world. Edge cost is
  `max(1, int(edge_metadata.travel_ticks or 30))`; reverse edges are added
  unless `one_way` is truthy (`bidirectional` metadata written at commit is
  ignored here). Unreachable pairs return a flat 45-tick direct hop rather
  than an error, and executing travel to one still moves the clock.
  `execute_world_travel` resolves the from-location (owner `location_id` →
  head commit → timeline start, else a synthetic hop), advances the clock
  via `timeline_service.advance_ticks`, caps the owner's `chronology_log`
  at the last 50 entries, updates the chat (location/time/snapshot) or
  story (snapshot + `location_ids`), and appends a sealed `travel` commit
  — plus a sealed `world_tick` commit when the phase crossing lands on a
  `tick_phases` phase. A rewound timeline refuses (**400**). **Travel is
  idempotent at the tip** (overhaul): a repeat call when the timeline is
  already at the destination appends neither a commit nor a clock advance,
  and the route honours the optional `Idempotency-Key` header (deduped via
  `infrastructure.request_dedup`, scoped by timeline + destination).
  **Merge is not idempotent**: re-executing appends a fresh merge commit.
- **Time-jump** (`POST /timelines/{id}/time-jump`, `append_time_jump`):
  sets the clock in either direction (tick beats phase; neither keeps the
  head tick), refuses rewound timelines, and appends a sealed `time_jump`
  commit. Only **chat** timelines rewrite the owner's live
  `state_snapshot.world_clock` (and gain a SYSTEM transcript message);
  story timelines store `snapshot_after=None` and leave the Story row
  untouched — a story time-jump is a timeline fact, not a story-state fact.
- **Merge** (`merge/preview`, `merge`, `preview/execute_timeline_merge`):
  two-parent Git-style merge with `target_wins`/`source_wins`. Snapshot
  reconcile unions inventory, quests and relationships (case-insensitive
  dedupe; relationships conflict-free, `source_wins` replaces), resolves
  the 8 scalar keys (mood/activity/outfit/relationship_status/tone/
  condition/weather/social_status) by strategy with conflicts recorded,
  takes the source clock only under `source_wins`, dedupes chronology by
  `(day, event)` capped at 50 — and **drops every other source-only key**
  (the merged snapshot starts as a deepcopy of the target). Execute
  refuses a rewound target, optionally writes a canon `LorebookEntry`
  (`record_canon`; failure is swallowed to `journal_entry_id: null`), and
  appends the sealed `kind="merge"` commit with both parents. Cross-world
  merges require a crossover grant in either direction.
- **Graph** (`GET /worlds/{id}/timeline-graph`,
  `build_world_timeline_graph`): ≤100 timelines (oldest first), last N
  commits each (route clamps N to 10–300), fork edges from
  `forked_from_commit` and merge edges from `parent_commit_ids[1]`.
- **Story Statekeeper** (migration 131): stories carry `state_snapshot` +
  `statekeeper_enabled` like chats. On `story_continue` completion,
  `enqueue_story_state_updater_if_needed` gates on prose length + keyword
  patterns (`infer_story_beat_gates`) and enqueues a paid `state_updater`
  job (temp 0.2, ≤600 tokens); `apply_story_updater_result` applies
  location (auto-creating a tagged `Location` in the story's world), clock
  (`HH:MM` → tick only when `minutes_per_hour == 60`; positive day deltas
  only), 9 scalars (**only these respect `locked_fields`** —
  relationships/lore/location/clock ignore locks), inventory/quests,
  relationships (affinity clamped 0–100) and ≤3 auto-discovered lore
  entries, then stamps the head commit's nested snapshot and appends a
  phase-crossing `world_tick` commit. Stamp failure rolls back after the
  story row committed — partial state is possible. Chat↔story handoff
  deep-copies the snapshot in both directions; no story-rewind snapshot
  restore path was found at HEAD.
- **World tick cast**: `place` characters are excluded from the tick cast
  (first 8 actors; `[entity]`/`[place]` prompt suffixes), `entity`
  whereabouts persist as `{station, …}` instead of `{location, …}`, and a
  tick over a rewound timeline auto-forks the chat at the head commit
  (fork failure degrades to the old in-place advance with no commit;
  the response gains `forked_chat_id`).
- **Onboarding synthesis** (living-world half): presence kinds classify
  as `person|entity|place` (`_detect_presence_kind`: marker phrases force
  `entity`; LLM `place` downgrades to `person` without a world marker;
  long low-pronoun world-shaped text → `place`). Calendars normalise via
  `_normalize_blueprint_calendar` (hour-slip start_ticks scaled by
  `minutes_per_hour` when `minutes_per_hour ≥ 30`, then `resolve_calendar`;
  missing → genre seed). Location graphs get coordinates (primary at
  0.5/0.5, satellites on a clamped ring) and connections (`travel_ticks`
  clamped 5–240, default 25; isolated locations get hub edges). NPC
  schedules rotate locations by phase (entities everywhere at p=1.0,
  persons rotated at p=0.9; raw LLM probability ignored at build).
  `enrich_blueprint_stage` re-runs one stage on demand and recomputes the
  13-check `completeness`. Caveat: onboarding writes
  `art_prompts.banner_prompt` while `generate_world_art` reads
  `cover_prompt` first — stored banner prompts currently fall back to the
  template (`docs/.audit/docs-audit-2026-12-11.md` §4).

## Config

Precedence (highest to lowest): `COMFY_*` environment variables > `config.json` (runtime-editable via the Settings UI, written atomically) > `DEFAULT_CONFIG` in `config.py`.

`config.json` defaults to `backend_v2/config.json`; in Compose `COMFY_CONFIG_PATH=/data/config.json` points it at the durable bind mount so Settings UI changes survive recreates. The `.env` file with `COMFY_*` secrets lives at the **repository root**, not in `backend_v2/`.

## Migrations

Migrations run **automatically at backend startup** via the ordered steps runner in `infrastructure/migrations/steps.py`. Each step is a `MigrationStep(version=..., apply_fn=...)` entry, recorded in `schema_migrations`, and applied once. Add new migrations as new entries in that list — there is no Alembic. Do not introduce Alembic unless explicitly requested.

**A step must assert its effect, not trust its version row.** `schema_migrations`
and the schema it describes can disagree: a volume restored from a backup taken
before a step ran, while the version table came from after it, leaves the step
recorded and the change absent. `092_revisions_carry_beats` failed exactly this
way — `story_chapter_revisions.beats` was gone and every `SELECT` of
`StoryChapterRevision` raised `UndefinedColumn`. Repair steps check the table
(`_get_table_columns`), re-apply the change idempotently, and confirm it with
`_verify_required_columns` (see `115_repair_revisions_beats_column`). A step that
only names a version and runs SQL unconditionally reproduces the original bug on
a database it has already run against.

Recent steps (the tail of the list — always confirm against
`infrastructure/migrations/steps.py`, which is the single home for this
inventory): `118_llm_model_capabilities_and_entity_targets` creates the
`llm_model_capabilities` table (unique `(provider_key, model_id)`) and adds
`llm_provider_id` (nullable) + `llm_fallback_targets` (JSON, default `[]`)
to `chats` and `stories` — the ordered entity pin/fallback columns;
`119_chat_director_mode` adds `chats.director_mode TEXT NOT NULL DEFAULT
'steered'` (the field previously lived only inside `state_snapshot`, so the
header Narrative-mode select's PATCH was silently dropped);
`120_character_tags` adds `characters.tags` (JSON list) and backfills it
from `card_metadata.data.tags`, skipping malformed blobs;
`121_world_buckets_and_membership` creates the shared/freeform bucket
world (`worlds.is_shared_bucket`), adds `personas.world_id` and
`scenarios.group_id`/`variant_index`, and backfills every member's
`world_id` (inferred from links, else the bucket);
`122_world_membership_not_null` sets `world_id` NOT NULL on every member
table — membership is mandatory and the bucket is the explicit no-world
choice; `123_timelines` creates the first-class `timelines` +
`timeline_commits` tables, `World.calendar`, and `Chat`/`Story.timeline_id`
mirrors, backfilling one timeline per chat/story (commits per
message/beat, sealed; the chat snapshot only on the final commit);
`124_normalize_timeline_clocks` normalizes clocks/phases to each world's
calendar (unknown phase → the world's first phase) and ensures every
world has a calendar; `125_fork_branch_pointer` adds
`chats.active_branch_id` and nulls `branch_id` on messages of forked
chats so the default thread read sees their copied prefix;
`126_modernize_agent_prompts` compare-and-swaps built-in agent prompt
templates to the living-world doctrine (only rows still holding the
migration-102/104 seed text — user-edited templates are never
overwritten); `127_scenario_primary_owner` adds `scenarios.character_id`
+ `is_primary`, backfilled from `variant_index` 0 within each `group_id`;
`128_tick_clock` adds `timelines.start_tick` + `timeline_commits.clock_tick`
and normalizes world calendars to phase bands with a numeric day shape;
`129_character_presence_kind` adds the nullable `characters.presence_kind`
(`NULL` = legacy `person`) + index, no backfill; `130_living_world_enrichment_and_art`
adds `worlds.cover_image_path`/`map_image_path`/`art_prompts`,
`locations.image_prompt`, `characters.summary`/`schedule`,
`world_edges.edge_metadata` (per-column guards, re-runnable);
`131_story_state_snapshot` adds `stories.state_snapshot` (JSON, default
`{}`) + `stories.statekeeper_enabled` (default true);
`132_lorebook_entry_always_on` adds `lorebook_entries.always_on`
(`BOOLEAN DEFAULT FALSE`), backfilling entries whose `keys` are `'[]'`
to `TRUE` (column-guarded, re-runnable);
`133_scenario_bundles_and_transfer` adds 13 guarded `scenarios` columns
(`scenario_kind` default `'opening'`, cast/location/clock/lorebook/
persona/opening/snapshot/cover/source-lineage/handoff) + 3 indexes — the
Scenario bundle/Transfer-Scenario surface (`POST /scenarios/{id}/launch`,
`POST /timelines/{id}/transfer-scenario`);
`134_seed_chronicler_and_lorekeeper_agents` seeds the builtin
Chronicler/Lorekeeper `agent_profiles`;
`135_embedding_spaces_episodes_and_overseer` creates `embedding_spaces`
+ `embedding_vectors` + `timeline_episodes`, seeds the default spaces
and the Lore Overseer Judge agent — the RAG Studio / episodic-compression
surface;
`136_persona_avatar_path` adds `personas.avatar_path VARCHAR` (guarded).

## Background tasks and lifecycle

The lifespan (`api/main.py` → `api/lifecycle.py` `startup_application`) runs,
in this order (each phase logs a `startup_init` marker):

1. Database init + schema migrations; provider-state artifact cleanup; the
   job-processor resolver; the asset-migration relocation thread (off the
   startup path); worker-pool configuration; interrupted-reconciliation reset.
2. Publish the known-provider-host set (loaded off the loop), so the request
   path never does that I/O.
3. Job queue start; provider-monitor and provider-telemetry background tasks.
4. PENDING/RUNNING job recovery (post-processing jobs are finalised before the
   sweep re-enqueues active ones — ordering is load-bearing).
5. Scheduler registration — the interval jobs listed below (up to nine; the
   idle-simulation one is opt-in). The provider-
   host refresh timer is registered here, not with the priming in step 2.
6. Socket.IO broadcast + cross-process dispatch listener (one Postgres LISTEN
   thread handing claimed `worker_dispatch` rows to a bounded pool,
   `COMFY_DISPATCH_POOL_SIZE`, default 8).
7. World integration start.

Only step 5 is a scheduler job set: it appears in `GET /api/settings/scheduler`
and can be paused or run on demand. The provider monitor, telemetry, asset
migration, dispatch listener, WebSocket broadcast, world integration and the
local-model warm-up are `start_background_task` coroutines and have no scheduler
entry.

**The CPU models warm at startup, off the request path.**
`_warm_local_models` loads the embedding model and (when it is available) the
Laya Director in a thread, so the first chat reply and the first lorebook query
do not each pay a multi-second lazy load inside `asyncio.to_thread`. The
Laya model warmed is the one the `decisions` role target actually resolves
to (a fresh short-lived session via `get_session_sync`), not a hardcoded
sibling — warming `laya_multilingual` while the target was `laya_english`
left every first evaluate paying a fresh ~24s load inside the step's
timeout budget. It is
skipped under pytest (`PYTEST_CURRENT_TEST`) — the boot smoke test runs the real
lifespan and would otherwise download weights mid-test — and can be turned off
with `COMFY_WARM_LOCAL_MODELS=0` — the code default is on (`"1"`,
`lifecycle.py`), but the compose stack defaults it **off**
(`${COMFY_WARM_LOCAL_MODELS:-0}`, `docker-compose.yml:141`), and
`.env.example` still shows `=1` with no compose caveat: the three sources
disagree, compose governs in the stack. Failures log at `debug`
(`embedding_warm_failed` / `laya_warm_failed`): a missing optional dependency
must not fail startup.

**Claim order is interactive first.** The Postgres claim query orders by
`COALESCE(NULLIF(metadata_->>'queue_priority','')::int, 100)`, then
`created_at, id`. `llm_workflow` stamps `queue_priority` into job metadata
(`0` interactive, `10` background), so a chat reply is claimed ahead of memory
extraction or a batch story job; rows without the key (older jobs, non-LLM)
sort last at `100`. The key lives in the metadata JSON, so no migration is
needed, and `NULLIF` degrades a malformed value to the default instead of
failing the claim. The in-memory queue ignores priority.

Image jobs complete in the background: thumbnail generation, blurhash, and `assets` row upsert via `asset_reconciler.reconcile_asset` happen before the job transitions to `COMPLETED`, so the gallery is always consistent.

**An idle worker backs off its claim.** Every claim takes a pool-wide
`pg_advisory_xact_lock`, so N idle workers re-took it once a second each. After
consecutive empty claims `JobQueue._worker` grows the wait in
`_get_job_payload` along `_IDLE_BACKOFF_SECONDS` (1 → 2 → 4 → 5 s). The wait is
interruptible — a real enqueue or cross-process NOTIFY wakes it immediately — so
this slows only the idle poll cadence, never job pickup.

**A worker bounds how long one dispatch may run.** The worker loop wraps
`_processor(job_id, provider_id)` in `asyncio.wait_for` at the maximum
per-task-type timeout among the task types it claims (`config.get_job_timeout`,
default 3600 when unreadable — `worker_processor_timeout_unreadable` warning).
On expiry it logs `worker_job_timeout` and proceeds to claim release; the
`wait_for` cancels the processor coroutine. This is the worker's own bound,
distinct from the provider dispatch timeouts inside `provider_client`.

**The stale-job sweep has two rules.** `_stale_running_candidates` collects
active-status rows that are past their per-task runtime cap **or** silent:
`updated_at` unchanged for more than `JOB_INACTIVITY_TIMEOUT_SECONDS` (600s —
every repository write bumps it, so a provider frozen on an open socket
trips this while its runtime age is still far under the cap).
`fail_stale_running_jobs` stamps `failure_kind: "stale"` for runtime-cap
expiry and `"stalled"` (with `STALLED_JOB_ERROR`, "stalled: no progress for
600s") for inactivity. `POST_PROCESSING` is excluded from **both** rules —
it is writing outputs, and progress frames are not expected there.

## Event loop and async operations

The backend relies heavily on `asyncio`. Synchronous DB work is offloaded where it would block the loop; a few remaining sync handlers are documented technical debt. Provider calls go through `httpx.AsyncClient`. Retries use a hand-rolled equal-jitter exponential backoff (`services/job_runner.py`); 4xx is permanent, 5xx/429/408 transient.

`JobService._offload_read` (`services/job_service.py`) is the pattern for the
read-heavy routes: the query runs on the `run_db` offload pool with its own
isolated session when the pool can open one, so an `async def` route that awaits
it never stalls the event loop on a sync `Session.exec`. It backs `list_jobs`
(`GET /api/jobs`, the most-polled route in the app), `get_failed_jobs`,
`count_acknowledged_failed` and `get_metadata_key_counts`. Use it for any new
list/aggregate read reached from an awaited route rather than running the
repository call inline.

**A long-poll `async def` route must not drive the request's sync `Session`.**
`POST /api/v2/providers/{provider_id}/shutdown` polls for active jobs until they
finish (up to `COMFY_PROVIDER_SHUTDOWN_MAX_WAIT_SECONDS`, default 300) and used
to run each poll's `SELECT` on the event loop, stalling every other HTTP, SSE and
WebSocket request for the whole drain. It now opens a **fresh
`get_session_sync()` per poll** and runs it through `run_db`; handing the
request-scoped session to the pool would instead cross threads with a unit of
work the route still owns. The same shape applies to any awaited route that
sleeps between reads. Two further splits of the same discipline: the
Statekeeper's `_updater_read_phase` (`updater_service.py`) runs its read
phase off-loop via `await run_db(...)`, and CivitAI scored search
(`model_civitai_sync.py`) offloads its reads the same way — its
`autopopulate_model` **write loop still runs inline** (the code says so;
splitting it is deferred tech debt).

Image completion is tolerant of one bad panel: `services/image_processing.build_job_outputs` skips a base64 payload that does not decode (logging `image_data_undecodable`) instead of aborting the batch, so the other images in the same job still reach `assets`. When *no* payload decodes it raises instead, so the job fails honestly rather than completing with nothing in it.

LLM streaming is tolerant of one bad frame for the same reason. A proxy in front
of the upstream API can emit `{"choices":[null]}`, and a non-dict
`choices[0]`/`candidates[0]`/`tool_calls[i]`/`function` used to raise inside the
stream loop, which the outer handler turned into a `failed` event — discarding a
reply that had already been streamed to the user. Both dialects
(`OpenAICompatLLMEngine`, `GoogleLLMEngine`) skip the malformed element and keep
streaming.

### LLM results: usage, finish reason, and what the reducer records

The HTTP engines now build their terminal `completed`/`cancelled` event through
`services/engines/base.LLMResult`, which carries `content`, `tool_calls`,
`model`, `provider_id`, `finish_reason` and a normalized `Usage`
(`prompt_tokens` / `completion_tokens` / `total_tokens`, each `None` when the
provider did not report it — "not reported" is never turned into zero). The
three `usage_from_*` helpers translate the OpenAI, Anthropic and Google dialects;
`merge_usage` fills gaps, which is what Anthropic needs because it reports input
tokens at `message_start` and output tokens at `message_delta`. (The
generic-exception cancel path still builds its event with the older
`_cancelled_event` helper, which carries no usage.)

`provider_client._LLMReducer` reads those fields off the terminal event (or off
`outputs[0]`) and puts them on the job result: top-level `finish_reason`,
`usage` and `llm_trace`, plus `prompt_tokens` / `completion_tokens` /
`total_tokens` inside `metrics`. `token_count` stops being an SSE chunk count
and becomes `usage.completion_tokens` when the provider reported one.
`finish_reason` is what `pipeline_stages` reads for the length-continuation
check, so `finish_reason == "length"` now actually continues a truncated reply.

Two consumers read the new fields: `pipeline_stages` (continuation) and
`world_integration_service._write_chat_reply`, which stores
`outputs[0].usage.completion_tokens` as the message's `token_usage` instead of
the `estimate_tokens` fallback. `llm_trace` is currently **write-only** — nothing
in the backend or the frontend reads it (flagged in the audit).

### Structured output

`decision_schema` declares two JSON Schemas: `STATE_UPDATER_SCHEMA` (one
property per field the Updater may write, derived from `GATE_FIELD_MAP` so the
schema and the post-hoc filter cannot drift) and `MEMORY_EXTRACTION_SCHEMA`.
Both are passed as `response_format` when the Statekeeper or the
memory-extraction job is enqueued. (A third, `DIRECTOR_TIER3_SCHEMA`, had zero
callers and was deleted in the 2026-12-09 maintenance pass.)

`llm_workflow.build_llm_workflow` threads `response_format` into the workflow,
and `OpenAICompatLLMEngine` sends it as
`response_format: {type: "json_schema", json_schema: {…, strict: false}}`
together with `tool_choice: "none"`. `GoogleLLMEngine` sends
`responseSchema`. **The other transports drop it silently**:
`ModalLlamaCPPEngine`, `BeamLLMEngine` and `AnthropicLLMEngine` never
forward `response_format` (Modal's sampling dict carries only
temperature/top_p/max_output_tokens/penalties; Beam's payload is a
request-field whitelist). `RemoteLLMEngine` **honours** it — it
subclasses `OpenAICompatLLMEngine`, and the remote agent proxies the
request body verbatim. So the same background job is schema-constrained
or not depending on which provider the load balancer picks. Do not read
the schema as a guarantee. (Per-transport matrix:
`docs/provider-architecture.md` → "Structured output (`response_format`)". )

`OpenAICompatLLMEngine` also sends `stream_options={"include_usage": True}` on
every request, so an endpoint that supports it reports token usage.

### Context-length rejection, pruning and model fallback

A provider that rejects the prompt as too long now answers a `failed` event
carrying `error_code: "context_length"` (or a message matching
`base.is_context_length_error`). `provider_client` turns that into
`ContextLengthError` and, inside the same dispatch, prunes the conversation with
`context_builder.prune_context` (the same routine the pipeline uses, so
pinned/system protection is honoured) and re-dispatches — up to
`_CONTEXT_LENGTH_RETRIES` (2) times. If pruning changes nothing, or the budget
is exhausted, the job fails with a non-retryable `ProviderCallError`: the
generation was never billed and a retry would fail identically.

A *retryable* `ProviderCallError` (weights not loaded, model id unknown to the
endpoint) advances to the next model in `workflow["_llm_fallback_models"]` on
the **same** provider instead of burning the provider-retry budget on a model
that will fail the same way every time. The advance logs
`llm_model_fallback_advanced`. When the provider's own retry budget is spent
(or the provider errors retryably, or times out), `job_runner` advances
**across providers**: `next_fallback_action` returns the next entry of
`workflow["_llm_fallback_targets"]` only when it names a *different*
provider (same-provider advancement already happened inside
`provider_client`; re-dispatching it here would double-bill the same engine).
`_advance_cross_provider` stamps a `phase: "stream_reset"` progress event
(the client clears the partial bubble and re-arms its stall timer), rewrites
the workflow model and `llm_target_index`, and releases the failed provider;
it logs `llm_model_fallback`.

The model is resolved **once, at submission** — dispatch never re-resolves.
`llm_config.resolve_llm_target` returns an ordered target list, not a single
model: the primary plus its ordered `fallbacks` (each a
`ResolvedLLMTarget` with source `fallback`), carried by
`resolve_llm_targets`. Precedence is override > entity pin (a chat/story
`(model, provider, ordered fallbacks)` triple — see migration 118 below) >
chat/story `llm_model` pin > role target > registry primary > fail naming
the role. `resolve_fallback_chain` keeps the registry chain (≤8, primary
first, rotated to the resolved target) for registry-resolved jobs and
returns the ordered targets for every explicit resolution — the control
plane never substitutes a model nobody configured, but it does honour the
configured fallback order. With a session the builder stamps the concrete
head as `workflow["model"]` (only when the caller passed no concrete model),
`workflow["role"]`, `workflow["_llm_fallback_targets"]`, and metadata
`llm_model` / `llm_role` / `llm_target_source` / `llm_target_index` /
`llm_fallback_targets` / `preferred_provider_id`. Session-less builds
(tests, scripts) keep the router-only chain from
`llm_router.models_for_kind(type_)[:8]`. `provider_client` then reads
`workflow.get("model")` verbatim and hands it to the engine; placeholder
values (`"default"`, role names, GGUF ids) from legacy or session-less jobs
are remapped by the engine layer as a last resort only — the engine remap
is not a resolution step. At submit, `JobSubmissionService` trusts a
provider already stamped into the job metadata by the workflow builder (the
entity pin is the control plane's decision for this job) and only falls back
to resolving the role target when the workflow carries no provider of its
own; either way it then rejects an unregistered, disabled or unserving
provider with 400 before a job row exists, validates known model
capabilities (a known-`False` requirement — tools, json_schema, vision —
is a 400; an *unknown* capability only logs `llm_capability_unknown` at
debug, never gates), and sanitizes the fallback list (targets whose
provider is missing/disabled, cannot serve the model, or is
capability-`False` for a needed feature are dropped with a warning).
At dispatch, `JobRunner` passes the stamped model as a hard same-model
filter (`required_model_id`/`required_role`) into
`LoadBalancer.get_next_provider`, so provider failover only ever moves
between providers that can run that exact model, and exhaustion errors
name the role and model.

### Per-model context budgeting

`context_builder.default_context_budget(kind, session=…)` delegates to
`llm_config.effective_limits`, which answers context budget, output budget
and sampler defaults together with a `sources` map saying where each came
from. Precedence — context: entity override > provider explicit > the
model's **known window** (persisted capability registry, below) > global
`ai.maxContextTokens` > 4096, then clamped so at least 1024 prompt tokens
remain below the window (`min(desired, max(window − max(output, 2048),
1024))`). Output: entity > provider explicit > the model's published cap
(both a default and a ceiling) > registry role sampler (**registry models
only** — applying the rp finetune's 2048/temperature to an arbitrary direct
id is exactly the bug this replaced) > global `ai.*` > kind default (2048
for chat_reply/narrator, else 1024), clamped to the known cap. Sampler keys
follow entity > provider explicit (`provider_sampler_defaults` honours only
keys the user actually touched — `_explicit_sampler_keys`) > registry >
global. Unknown capabilities never cap anything. With a session, a failed
resolution returns `DEFAULT_MAX_TOKENS` (4096) rather than sizing to a
different (router-primary) model (`resolver_context_budget_failed` at
debug); session-less callers keep the router-primary read.
`build_chat_context_with_sections` passes its session, and
`chat_utils.resolve_context_tokens` takes the `effective_limits` path when
given one (per-chat `max_context_tokens` still wins as the entity override),
which covers both chat replies and story continuations.
`chat_utils.history_row_limit(budget)` decides how deep history is loaded:
200 rows at budgets ≤32768, else 5000 (`prune_context` remains the token
enforcer).

### Model capability registry

`services/model_capabilities.py` normalises what providers publish about
their models (OpenRouter's rich `/models`, a bare OpenAI-compat endpoint's
bare ids, the embedded registry's own models) into one stored row per
`(provider_key, model_id)` in `llm_model_capabilities` (migration 118):
context window, max output, tool/vision/json-schema/streaming support,
modalities, pricing. The rules that matter:

- **`None` means unknown.** An unreported field stays `None` and must never
  gate a request; only a known `False` may (see submission validation
  above, and `build_provider_status_card`'s consumers).
- **Hand-entered rows are authoritative.** `source="user"` rows (written by
  `PUT /llm/model-capabilities`) fill gaps on provider refresh but are never
  overwritten by it.
- **Lookup order** (`get_model_capability`): provider row → provider-agnostic
  `""` row → **model-only match under any provider** → registry synthesis.
  The model-only branch exists because override/pin targets resolve with
  `provider_id=None`, so their capability row — keyed under the serving
  provider — was unreachable and limits fell back to 1024/32768 for pinned
  models (every `story_continue` job). Registry syntheses are persisted on
  lookup (flush-only, inside a savepoint) so later reads are cheap.
  `seed_registry_capabilities` exists but has no production caller.
- Rows are refreshed by live provider model listings
  (`GET /llm/providers/{id}/models` upserts on a successful listing; a
  failed listing serves the cached rows).

TTS completion has no tolerant path, and no "empty is success" path either. If
the generation succeeded but none of its audio artefacts could be retrieved,
`finalize_successful_job` raises `TTSOutputUnavailableError` (`code:
TTS_OUTPUT_UNAVAILABLE`). The job ends `FAILED`: `job_runner` stores the
exception's message (which names the provider and how many files were expected)
with `error_type="unexpected"` (surfaced as diagnostics `error_type`); the
external-worker finalisation path records it as `job_finalization_failed`.
Completing `COMPLETED` with `outputs: []` looked like success while the paid
audio sat on the provider's volume. The error is deliberately **not** a
`ProviderCallError`, so `job_runner` does not retry it: the generation itself
worked, and a retry would re-bill. The check is on the retrieved list because
`_fetch_remote_tts_outputs` uses `[]` as its only failure signal — every cause
(no artefacts reported, engine unresolvable, every stream fetch failed, empty
body, oversize) logs its own `tts_output_*` line and contributes nothing.

### Job artefacts

One completion produces zero or one *artefact kind*, and that kind selects the
handler in `services/world_integration_service.py::_EVENT_DISPATCH`.
`services/job_processing.py::artifact_event_type` is the single table that
decides it, read both by the finaliser that builds the event and by the
reconciler that has to predict the same event when it replays a lost job — a
second copy of the table is how a replayed artefact lands in the wrong handler.
The decision order is load-bearing: `voice_preview` and `voice_design` win
outright; `character_avatar_animate` and `character_expression` are matched on
`metadata.source`; then chat-scoped jobs are TTS when they produced audio and an
image otherwise; the story branch comes last and overwrites, because the chapter
is the narrower scope.

`source: comic_panel` deliberately classifies to **no** event. The exporter
collects its own panel outputs; treating a panel as a chapter illustration
appended every panel to `chapter.image_paths` on every export and left the
reconciler reporting each one as a lost artefact forever.

`suggest_reply` is the third shape: it **is** in `_EVENT_DISPATCH`
(`_handle_suggest_reply`) and deliberately writes nothing. The entry exists so
the kind is dispatchable — without it a suggest job's `JOB_COMPLETED` fell
through every branch of the consumer — and returning early is what keeps it out
of `_RECONCILABLE_EVENT_TYPES` (nothing is ever stamped, so there is nothing to
replay). The suggestion reaches the caller through the job's
`outputs/content`, never as a `Message`.

Episodic memory extraction is gated on the Statekeeper. Both the updater and
`memory_extraction` used to fire on the same
`gate_durable_memory >= UPDATER_GATE_THRESHOLD`, so every memory turn paid for
two LLM calls and deduped the rows only after both had been generated. The
Statekeeper is the single writer now: extraction runs only when the updater did
**not** run — the audit stage did not answer, the gate declined, or the enqueue
returned nothing. A chat with the Director disabled therefore produces no
episodic memory extraction at all.

**The Director runs a stored, ordered pipeline and fails closed.**
`decision_service._evaluate` walks the cascade configured in
`llm_config` (`GET`/`PUT /llm/decision-pipeline`; the natural default is
synthesised from the legacy `decisions` target when nothing is stored).
Step kinds are `remote_laya`, `modal_laya`, `beam_laya`, `local_laya`,
`generative_json` (the util-JSON fallback on the resolved `tool_call`
target) and `remote_decisions` (a remote agent's `/v1/decisions` endpoint,
provider-required). The natural order for a Laya decisions model is
remote/Modal/Beam Laya (15s each) → `generative_json` on util (30s) →
`local_laya` last (timeout floored at 150s: warm inference on the full
evaluate union set measures ~100s in the backend container, cold load
24–45s). Normalisation caps the cascade at 12 steps, floors `local_laya`
at 150s and every other step at 60s, and sorts `generative_json` first
(it answers in ~8s where local Laya takes ~190s — keep local as the deep
fallback, not the gate every evaluate waits on). Two legacy targets
short-circuit the stored pipeline: `disabled` → no steps with
`on_exhausted: "heuristic"` (the keyword heuristic *is* the chosen
behaviour, `engine_used="heuristic"`), and `same_as_util` → a single
`generative_json` step. Otherwise exhaustion policy is data
(`on_exhausted: "fail"|"heuristic"`, default `"fail"`): on exhaustion the
evaluator either runs `heuristic_director_decision` or **raises
`ServiceUnavailableError`** ("Director unavailable at stage …: pipeline
exhausted (…) for model …") instead of silently substituting heuristic
routing. Every attempt is recorded (`pipeline_attempts`: kind, provider,
model, ok, latency, error) and the whole cascade runs under a deadline
(stored `deadline_seconds`, else 240s; a step that would start past the
deadline ends the walk with `director_pipeline_deadline_reached`). A
`model_override` rewrites only the Laya-kind steps' `model_id`. Callers
absorb the failure differently, and neither turns it into an HTTP error:
the chats send handler gives the synchronous triage a hard bound
(`asyncio.wait_for(..., timeout=TRIAGE_TIMEOUT_SECONDS)` — 20s; the local-Laya
tier runs on a worker thread that cannot be cancelled, so the bound limits
how long the *request* waits, not how long the thread keeps evaluating),
logs `triage_timeout` or `send_message_director_eval_skipped` at warning,
and the turn proceeds Director-less (a degraded reply with no visible cause
— check the log, not the response). The same handler degrades gracefully
twice more before dispatch: actor resolution failure falls back to the
character actor (`send_actor_resolve_failed`), and a context-build failure
falls back to a minimal context. What it does **not** tolerate is a failed
submission or a client disconnect: on `ComfyError`/generic submit failure
or `asyncio.CancelledError`, the just-committed user message is deleted
again (`_delete_message_sync`, cleanup failures logged) so a failed or
abandoned send leaves no orphan message behind. Post-turn,
`_run_pipeline_stages_isolated` in
`job_processing` logs `post_turn_pipeline_stage_failed` per stage and the
remaining stages still run. A failed *resolution* of the decisions target
falls back to `"laya_multilingual"` with a warning
(`director_decisions_target_resolve_failed`), which then fails closed like
any other unavailable model.

Kinds in `_PRECOMPLETION_PERSISTED_TYPES` (`chat_reply`, `narrator`,
`chat_image`, `chat_tts`, `story_continue`, `story_tts`, `image_to_story`,
`story_image`, `character_expression`) are written **before** the job reaches
COMPLETED and again when the event bus replays `JOB_COMPLETED`, so each handler
must be idempotent on `source_job_id` — or, like the expression copy, on a
deterministic destination path (`expressions/<emotion>.png` plus a reassigned
dict column). Replaying a handler is free by construction; anything that cannot
say that belongs in the event-bus-only path instead.

### Provider health verdicts

`check_health` on an engine returns a dict whose `status` is one of `healthy`,
`cold`, `unhealthy` (plus `ready`, `latency_ms`, and engine-specific fields).
Since 2026-12-03 the three Modal engines (`ModalEngine`,
`ModalLlamaCPPEngine`, `ModalTTSEngine`) also read the *measured* container
state and answer `status: "cold"` with `runners: 0` when no container is warm.
`ready` stays `True` for `cold`, so the load balancer and job submission treat
it as available — the next dispatch simply pays the cold start.

The count comes from `services/provider_probe.probe_modal_container_state`
(`modal.Function.get_current_stats()` — control-plane, no container spin-up, no
bill), cached per provider and refreshed by the telemetry poller for the
`modal` transport only. `forget_provider` drops that cache entry on delete, so a
re-created provider reusing the id cannot inherit the old count.

Where it surfaces: `POST /api/v2/providers/{provider_id}/test` returns the whole
health dict under `details` (`details.runners`, `details.container_state`).
`GET /api/v2/providers` does **not** — `provider_status_service` copies only
`detected_gpu` / `concurrency_policy` / `warm_workload` / `components` out of the
engine's last health, and the frontend lifecycle badge reads
`telemetry.lifecycle.state`, which is the *estimated* warm window, not the
measured count. (`COMFY_MODAL_CONTAINER_STATS`, default `0`, is a separate older
probe of an undocumented Modal REST endpoint; it is not this path.) Status
cards are bounded: each probe group (runtime+sync+reconciliation+deploy
gather, storage lookup, serverless lifecycle read) times out after
`PROVIDER_STATUS_TIMEOUT_SECONDS` (10s), and a whole record after 3× that —
a hung probe degrades to `build_provider_status_card_fallback` ("Provider
status timed out after 10s") so the providers list stays renderable; a
lifecycle-only timeout degrades to `lifecycle=None` instead of a fallback
card.

A missing API key is not always a failure. `llm_engine._is_local_endpoint`
treats loopback, any private address and `*.local` as local, so a keyless
Ollama or LM Studio endpoint is probed and can answer `healthy`; a keyless
**public** endpoint still answers `unhealthy` without a probe, because the
provider is unconfigured rather than local.

## Security posture

- **Bind the backend to loopback, never `0.0.0.0`.** The API has no authentication, so a wildcard bind exposes every route — including `DELETE /api/jobs` — to the LAN. Use `COMFY_BACKEND_BIND=<address>` to publish on one named address.
- Compose publishes `127.0.0.1:8002` and `${COMFY_BACKEND_BIND:-10.10.0.1}:8002` (the operator's mesh address), never a wildcard.

## Development setup

The venv is **`.venv`** (not `venv`). `setup_jules.sh` creates `backend_v2/.venv`; every documented command uses `.venv`.

1. Ensure Python 3.13+ is installed (CI runs 3.13).
2. Navigate to `backend_v2` and set up the environment:
   ```bash
   cd backend_v2
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
3. Copy `.env.example` to `.env` **at the repository root** and fill in the necessary tokens (`HF_TOKEN`, `CIVITAI_TOKEN`, provider credentials). `config.py` resolves `<repo-root>/.env`. A `backend_v2/.env` is gitignored and read by nothing.
4. Note that this path uses **SQLite**, not the Compose stack's PostgreSQL. `setup_jules.sh` and `cd backend_v2 && uvicorn` both resolve to `sqlite:///./data/db/comfy.db` (the `config.py` default), while Compose runs `postgresql://…@db/comfy`. They are different databases, so a character you create in one is invisible in the other.
5. Run the server (loopback only):
   ```bash
   .venv/bin/uvicorn api.main:app --host 127.0.0.1 --port 8002 --reload
   ```

Or run the full stack with Docker Compose:
```bash
bash scripts/preflight.sh
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -V -d
```

## Testing

- `pytest.ini` sets `addopts = -v --tb=short -n auto` (xdist, one worker per core). The full suite (~4,600 tests) has OOM'd this host at `-n auto` — run targeted files, or the full run at `-n 2`, and never run vitest at the same time as backend pytest.
- Postgres/pgvector tests run only when `PGVECTOR_TEST_URL` is set (as it is in CI). That set includes `test_migration_indexes_exist.py` (every recorded migration created its index) and `test_schema_column_drift.py` (every column a `table=True` model declares exists on the schema the app's own `create_all` + `run_migrations` produces).
- Tests that create DB sessions must override both `api.deps.get_session` and `infrastructure.database.get_session` — use the `session` fixture and never open your own session.
- `docs/api.md` is generated; after changing any router, run `scripts/generate_api_docs.py` or `test_api_docs_contract.py` fails.
- The two contract tests that read files outside `backend_v2` locate the checkout through `tests/repo_paths.py` (ancestors → `TNH_REPO_ROOT` → the `/comfyui` compose mount), so they work both from a checkout and inside the backend container. Verified 2026-11-19 in the container: both modules together, 16 passed / 1 skipped under `TNH_REPO_ROOT=/comfyui`.
- `ruff.toml` selects F only and F401 is on. Every `# noqa: F401` needs a stated reason. Run `ruff check .` from `backend_v2/` (the repo root reports ~450 unrelated errors).

## Hidden surface area (scripts, CLIs, background jobs)

### Host scripts (`scripts/`)

- `scripts/preflight.sh` — create external `metrics`/`proxy` networks; report config that silently disables features.
- `scripts/deploy.sh {list,check,image,tts,llm,beam,all} [--dry-run]` — ship cloud worker code. It is the interactive path, and the same script is what `POST /api/v2/providers/deploy` runs when the backend serves on a host that has the vendor CLI (`docs/scripts.md`).
- `scripts/generate_api_docs.py` — regenerate `docs/api.md` from `app.openapi()`.
- `scripts/launch_modal_worker.py`, `scripts/migrate_sqlite_to_pg.py`, `scripts/update_colab_notebooks.py` — maintenance helpers.

### Backend maintenance scripts (`backend_v2/scripts/`)

- `migrate_sqlite_to_postgres.py`, `migrate_output.py`, `migrate_unet_models.py` — data migrations.
- `reindex_asset_loras.py` — one-off maintenance. (`backfill_download_urls.py`, `clean_preview_cache.py`, `benchmark_statistics.py` were deleted as orphans in the 2026-12-06 pass-2 sweep.)
- `external_worker_client.py` — reference client for the `external_worker` transport (see `docs/scripts.md`).

### Flagged configuration (present but not fully wired)

- Five settings sections — `worker`, `model_sync`, `downloads`, `modal`,
  `jobs_cleanup` — were deleted on 2026-12-06 (pass-2 sweep, commit
  `23410d40`) with their getters (`get_worker_poll_*`, `get_model_sync_*`,
  `get_download_*`, `get_modal_*`, `get_jobs_cleanup_*`), validation
  branches, settings-schema entries and the one Settings UI group. Nothing
  read them (the queue idle-waits on its fixed ladder, reconciliation runs
  on `IN_PROCESS_RECONCILE_INTERVAL_SECONDS` = 7200, the jobs table is
  never pruned by a scheduler — the old F1 finding). A `config.json` still
  carrying those keys loads harmlessly unread; a PUT naming them now 422s
  via `extra="forbid"` on `SettingsUpdate`. See `docs/config.md`.
- `prune_stale_providers` (in `run_data_cleanup`) only trusts
  `config["_server_last_seen_at"]`, which nothing writes, and
  `provider_service` strips both liveness keys from client payloads. The pruning
  policy is therefore a no-op today; whether unused providers should be
  hard-deleted at all is an open product decision
  (`docs/maintenance/audit-2026-11-15.md` §4).
- `charGen*` prompts (8 of them) live in `DEFAULT_CONFIG` and are whitelisted in
  Settings, and the **frontend** reads them (`frontend_v2/src/components/characters/CharacterModal.jsx`
  via `constants/charGenPrompts.js` — the standalone Characters page was deleted
  in the roleplay overhaul and its editor lives on as the modal); no *backend*
  code reads them, so a server edit reaches the UI only through the settings
  fetch the frontend already makes.

### Error handling

All domain errors come from the `ComfyError` hierarchy in `core/exceptions.py` (`NotFoundError`, `ValidationError`, `ProviderError`, `JobError`, `TTSOutputUnavailableError`, `DownloadError`, `ConfigurationError`, `ServiceUnavailableError`, …), never from ad hoc `HTTPException`. Not every class in the hierarchy is an HTTP error: `TTSOutputUnavailableError` is raised by job finalisation and reaches the job row's failure state, not a route response, so it has no entry in the HTTP mapping below. Registered exception handlers (`api/error_handlers.py`) normalize the shape:

- `NotFoundError` → 404; domain `ValidationError` → 400; `UploadValidationError` → 400; `MissingModelsError` → 400; `ProviderError`/`ContainerError`/`DownloadError` → 502; `JobError`/`ConfigurationError` → 500; `ServiceUnavailableError` → 503; base `ComfyError` → 500. Bodies carry `{"error": "<message>", "code": "<CODE>"}` plus any exception-specific fields (e.g. `field`, `service`). A raised `StarletteHTTPException` (including FastAPI's own 404s) is normalized to `{"error": <detail>, "code": "HTTP_ERROR"}`.
- Request validation failure (FastAPI's `RequestValidationError`, handled in `api/main.py`) → HTTP 422 with
  `{"error": "Request validation failed", "code": "REQUEST_VALIDATION_ERROR", "detail": [{"field": "<loc>", "message": "<msg>"}]}`. The request body is neither logged nor echoed back, so user content never leaks through validation errors.
- Unhandled exceptions → 500 `{"error": "An unexpected error occurred", "code": "INTERNAL_SERVER_ERROR"}`; the handler logs `exc_info=True` (fixed after a ~22 s locals-rendering DoS in `infrastructure/logging.py`).
- `metadata` on Python models is stored as `metadata_` and aliased to `metadata` in API payloads.

Routes raise `ComfyError` subclasses; handlers do not catch-and-rethrow as `HTTPException`. `RequestValidationError → 422`; domain `ValidationError → 400`.

### Logging

The backend uses **structlog** (`infrastructure/logging.py`) for structured logging. Conventions:

- Log through the module logger; use keyword arguments for fields (`logger.info("msg", key=value)`), not f-strings, so fields stay queryable.
- Swallowed exceptions should at least emit `logger.debug(..., exc_info=True)` rather than `pass` (a repeated finding across the maintenance audits — see `docs/maintenance/audit-2026-11-14.md` §3).
- **A fallback that changes behaviour is a `warning`, not noise.** Per-request
  chatter stays at `debug`, but when a failed lookup silently substitutes a
  different value — the global LLM model standing in for a role's model, an
  engine resolved from empty provider fields after a DB failure, a "clean" model
  sweep fabricated from an unreadable body, a dropped World edge — the log line
  is the only place the substitution is visible. The same level applies when an
  optional side artefact fails and quietly disables a feature: a character
  memory created without its embedding is still a successful write, but
  `search_memories` can never return it, so `memory_embedding_failed` logs at
  warning. Name the fallback or the lost capability in the message (the
  2026-11-22 pass promoted six fallback sites; the 2026-11-24 pass promoted the
  memory embedding and agent-preview paths).
- Retries, provider calls, and job lifecycle emit at `info`/`warning`; per-request noise stays at `debug`.
- Every HTTP request is logged with `request_id`, method, path, status, and `duration_ms` by the `log_requests` middleware (`api/app_setup.py`); `/api/live`, `/api/ready`, and `/metrics` probes are skipped so orchestrator polling does not drown out real traffic. The same middleware emits Prometheus metrics via `infrastructure/metrics.py`.

### Remote agent (`remote_agent/`)

Separate stack with its own compose file, `agentctl.sh`/`agentctl.bat`, and binary build. See `remote_agent/README.md`.

### Background scheduler jobs (started in `api/lifecycle.py`)

The scheduler registers up to nine interval jobs at startup (the one set
`GET /api/settings/scheduler` shows and controls):

| Job | Interval | Source |
|---|---|---|
| `provider_host_refresh` | 60 s | constant (`_refresh_provider_hosts`) |
| `database_vacuum` | 24 h | literal in `api/lifecycle.py` |
| `preview_prefetch` | 300 s | `COMFY_PREVIEW_PREFETCH_INTERVAL_SECONDS` |
| `cleanup` (data cleanup) | 1 h | literal (prunes provider state, orphaned models — not jobs) |
| `job_reaper` | 300 s | constant |
| `idle_simulation` | `ai.idleSimIntervalSeconds` (600) | opt-in: `COMFY_IDLE_SIM_ENABLED` gate, `COMFY_IDLE_SIM_INTERVAL_SECONDS` |
| `civitai_resync_job` | 172800 s / 48 h | `COMFY_CIVITAI_FULL_RESYNC_INTERVAL_SECONDS` |
| `civitai_resync_random` | 300 s, batch 5 | `COMFY_CIVITAI_RANDOM_RESYNC_INTERVAL_SECONDS`, `COMFY_CIVITAI_RANDOM_RESYNC_BATCH_SIZE` |
| `in_process_reconcile` | 7200 s / 2 h | constant |

A separate set of background tasks is *not* on the scheduler and cannot be
paused or retriggered through it: provider telemetry polling, the provider
monitor, the WebSocket broadcast task, the asset-migration thread, the
cross-process dispatch listener, and world integration.

**The scheduler's advisory lock fails closed.** `_AdvisoryRunLock`
(`infrastructure/scheduler.py`) takes a Postgres `pg_try_advisory_lock` per job
so that only one process runs a tick. On any DB error it now closes the session
it opened and returns `False` (skip this tick) — it used to return `True`, which
means "granted", so with `UVICORN_WORKERS > 1` every process ran the same tick
(duplicated LLM spend for the two jobs that bill one) and each failure leaked a
pooled connection. The skip log distinguishes `lock_unavailable` (a DB error)
from `held_by_another_process`.

`GET /api/settings/scheduler` exposes status and run history, plus live worker pools, active background tasks, and the CivitAI resync snapshot. `POST /api/settings/scheduler/{job_id}/run` triggers an immediate run and `PATCH /api/settings/scheduler/{job_id}` adjusts the interval or pauses/resumes a job. The frontend owns the surface: the Settings Scheduled Tasks panel links to the **BackgroundTasks** control centre at `/tasks` (`frontend_v2/src/pages/BackgroundTasks.jsx`).

## Writing backend tests

The suite lives in `backend_v2/tests/`, runs under pytest with xdist
(`addopts = -v --tb=short -n auto` in `pytest.ini`, one worker per core), and
is the full backend test command:

```bash
cd backend_v2 && .venv/bin/python -m pytest -q
```

The full suite (~4,600 tests) has OOM'd this host at `-n auto` — run targeted files, or the full run at `-n 2`
(`docker exec tnhfantasy-backend python -m pytest -q tests/test_job_service.py`)
and never run vitest at the same time as backend pytest.

### Session fixtures (read this first)

Tests that create DB sessions must override **both** `api.deps.get_session`
and `infrastructure.database.get_session` (see `tests/conftest.py`). An autouse
fixture redirects `get_session_sync()` and rebinds it in every module that
already imported it. **Use the `session` fixture and never open your own
session**, or the test hits the real DB. Postgres/pgvector tests
(`test_migration_indexes_exist.py`, `test_schema_column_drift.py`,
`test_pgvector_integration.py`, …) run only when `PGVECTOR_TEST_URL` is set, as
it is in CI.

### Environment-contract and API-docs contract tests

`tests/test_env_contracts.py` fails if code reads a variable that appears in no
`.env.example*` file, so the env reference cannot silently fall behind the code.
`tests/test_api_docs_contract.py` checks `docs/api.md` against
`app.openapi()["paths"]`. `tests/test_frontend_endpoint_paths.py` resolves every
literal and template call site in `frontend_v2/src` — including const prefix
aliases — against `app.openapi()` and checks the verb too, so a renamed or
deleted route cannot leave a dead call in the UI. All three need the checkout
(they read files outside `backend_v2`), and they find it through
`tests/repo_paths.py`: ancestor directories first, then `TNH_REPO_ROOT`, then
`/comfyui` — which is where compose mounts the repo when `backend_v2` itself is
bind-mounted at `/app`. When no checkout is reachable they skip with a reason
instead of failing.

Tests that read files outside `backend_v2` (`docs/`, `frontend_v2/e2e/`,
`remote_agent/`) locate the repo root through `tests/repo_paths.py`:
ancestors, then `TNH_REPO_ROOT`, then `/comfyui`.

### Lint

`ruff.toml` selects `F` only, and F401 is on. Every `# noqa: F401` needs a
stated reason (a re-export, a star-import consumer, or a `patch()` string
target). Never blanket-ignore a rule. Run `ruff check .` from `backend_v2/`
(the repo root reports ~450 unrelated errors).
