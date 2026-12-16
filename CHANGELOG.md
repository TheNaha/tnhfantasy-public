# Changelog

All notable changes to TNHFantasy are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased] — 2026-12-16

Documentation pass. Detail lives in `docs/.audit/docs-audit-2026-12-16.md`.
No source, config-code or test files were changed — documentation only
(prose/comment/value corrections in `docs/*`, `frontend_v2/STATE_MANAGEMENT.md`,
`deployables/README.md` and the `.env.example*` files, plus the gitignored
audit record, force-added). Baseline is HEAD `53e06a9e`, which adds the
roleplay overhaul (`4b983f5c`: RAG overseer, timeline state, World Hub
consolidation, page deletions), Fast-mode GPU tiers (`ac545af6`), compose
memory tuning (`eec315df`), the 2026-12-13 and 2026-12-14 maintenance
passes, and the 2026-12-16 P0 baseline repairs on top of the 12-11 docs
state (31 commits, 215 files).

### Fixed
- **`docs/api.md` generated-block marker restored.** `9a9b4dde` deleted the
  `END GENERATED ROUTE INDEX` line, so `generate_api_docs.py` appended a
  second index on every run instead of replacing; the contract test checked
  path existence/coverage but not marker pairing, so it stayed green.
  Marker restored; regeneration is now a no-op at 343 paths / 434 ops.
- **Travel idempotency corrected.** Timeline travel honours
  `Idempotency-Key` and no-ops at the destination tip (overhaul) — api.md
  said "not idempotent, no header handling". Merge remains non-idempotent.
- **RAG Studio documented** (`docs/api.md` §RAG & Embeddings Studio,
  `docs/config.md` reranker leaves, `docs/frontend.md` EmbeddingsRerankerTab):
  spaces CRUD/activate/rebuild (incl. `"partial"`), active-space delete
  refusal, reranker PATCH allow-list + finite-score clamp, live retrieval
  test. Overhaul world actions (re-enrich, art-studio suggest/batch,
  lorekeeper consolidate, NPC promote, transfer-scenario, promote-to-canon,
  scenario launch, episodes/compress) and Fast mode (never silently
  downgraded) documented likewise.
- **Frontend overhaul documented.** Six deleted vault pages → `/worlds`
  redirects, nav trim (11→5 expert tools), World Hub six tabs + Lore
  Overseer/Full Reroll, `EnterWorldModal`, `DiscoveredNpcsCard`,
  FastModeToggle/`fastMode`. STATE_MANAGEMENT: jobs example now matches the
  reverted bare `['jobs']` reality; BatchResyncModel, WorldMap, pill-presence
  and Characters.jsx-unmount claims corrected; `notifyVaultChanged` entries.
- **Config/env corrections.** `enrichmentMaxOutputTokens` default 0
  (pipeline-default sentinel; budgets now derive from `effective_limits`);
  7 new prompt keys (41 total); `BEAM_FAST_*`/`WS_OPEN_ATTEMPTS` pointers;
  compose literals (`MALLOC_*`, pool 10+10, warm-models 0) in deployment.md;
  `.env.example*` wrong defaults fixed (`WS_MAX_SIZE_MB` 20→64,
  object-info TTL 30→600, embedding-model comment, dead
  `ENABLE_MEMORY_SNAPSHOT` prose); deployables knob table (`BEAM_GPU_TIMEOUT`
  3600, removed `MODAL_GPU_SCALEDOWN_SNAPSHOT`, `PROVIDER_HTTP_*` family).
- **Pointers refreshed**: STATUS/AGENTS → the 2026-12-16 audit (backend
  4,816 passed / 9 skipped; frontend 2,157 / 259 files at HEAD `53e06a9e`).
  `docs/README.md` guard rows for the restored/new contract suites.

## [Unreleased] — 2026-12-11

Documentation pass. Detail lives in `docs/.audit/docs-audit-2026-12-11.md`.
No source, config or test files were changed — documentation only (plus the
gitignored audit record, force-added). Baseline is HEAD `da983892`, which
adds the 2026-12-10 maintenance pass and the living-world feature
(`0bf1b455`) on top of the 12-10 docs state.

### Fixed
- **Living world documented** (`docs/api.md`, `docs/backend.md`,
  `docs/frontend.md`, `frontend_v2/STATE_MANAGEMENT.md`): presence
  resolution, Dijkstra travel (flat-45 unreachable fallback), timeline
  merge/time-jump/travel contracts (non-idempotent), Story Statekeeper,
  World Hub route + stage-pill/merge/graph invalidation facts, migrations
  129–131, dashboard expansion, fork/`require_anchor` create fields.
- **Stale claims corrected**: spine read is a bounded query with
  `?before_seq=` paging (api.md said "no pagination params yet");
  `maxContextTokens` LLM-Studio slider capped at 32768 (owned by the
  per-chat 1024–2000000 bound by design); World Architect budgets now
  derive from the `ai.enrichment*` leaves; `useCollections` is guarded.
- **Config/scripts**: 5 `enrichment*` leaves + 7 prompt keys (34 total) in
  `docs/config.md`; `reset_roleplay_data.py` in `docs/scripts.md`; Beam
  `tools` forwarding in `docs/provider-architecture.md`.
- **Pointers refreshed**: STATUS/AGENTS → the 2026-12-11 audit (backend
  4,783 passed / 7 failed / 9 skipped; frontend 2,223 / 10 failed / 264
  files at HEAD `da983892`).

## [Unreleased] — 2026-12-10

Documentation pass. Detail lives in `docs/.audit/docs-audit-2026-12-10.md`.
No source, config or test files were changed — documentation only (plus two
doc-comment corrections, and the gitignored audit record, force-added).
Baseline is HEAD `016678a2`, which adds per-field LLM enrichment for card
imports (`08d97413`, `bdcf65ee`) and macro display chips across the vault
(`f20b1d74`, `016678a2`) on top of the 12-09 code state.

### Fixed
- **Macro docs corrected** (`docs/frontend.md`, `docs/README.md`): macros
  are no longer "classification-only" — fixed macros resolve for display
  via `MacroText`/`buildMacroCtx` (raw token in the tooltip, rolled
  macros dice-icon null-preview, unknown macros red warning chips);
  prompt substitution stays server-side and storage keeps `{{char}}`.
  Two stale comments in `macroTokens.js` / `MacroTextarea.jsx` corrected.
- **World Architect enrichment documented** (`docs/backend.md` →
  "World Architect analyze enrichment", `docs/api.md` §Worlds,
  `docs/sillytavern-compatibility.md`): packed-split markers and caps,
  per-field gates (120/120/300 chars; location 180+atmosphere-40, ≤6
  rows), the 0.4→0.7 retry and blueprint compact-retry, `effective_limits`
  budgets, lore `category/tags/secondary_keys` preservation.
- **Pointers refreshed**: STATUS/AGENTS → the 2026-12-10 audit (backend
  4,745/7, frontend 2,224/262 at HEAD `016678a2`); config.md
  maxContextTokens §4 cite → the 12-10 record (four-surface disagreement
  re-verified unchanged).

## [Unreleased] — 2026-12-09

Documentation pass. Detail lives in `docs/.audit/docs-audit-2026-12-09.md`.
No source, config or test files were changed — documentation only (plus
comment/literal corrections in `.env.example` and `docker-compose.dev.yml`,
and the gitignored audit record, force-added). Baseline is HEAD
`c36a1547`, which includes the timelines/living-worlds series
(`187b40ef`, `0b27d8e0`, `68093f36`, `4621357d`), the prompt-modernisation
pass (`e956e9ad`), bundle-world adoption (`9b44931c`) and maintenance
P1–P5 (`52ba4d44`, `fe308987`, `199f461b`, `a7bb7168`, `c36a1547`). The
12-08 audit's 14 stale-test failures are fixed at this HEAD.

### Fixed
- **`ai.maxContextTokens` range corrected back to 1024–32768** in
  `docs/config.md` (the 12-08 entry below claimed 1024–2000000; `30a22332`
  lowered the global leaf to 32768 after that pass). The per-chat bound
  (2000000) and the LLM Studio slider still disagree — flagged in the
  audit §4, not resolved here.
- **Timelines/tick clocks documented for the first time**
  (`docs/backend.md` → "Timelines and tick clocks", `docs/api.md` →
  "Timelines (first-class)"): append-only commits, HEAD-only rewind,
  fork-mints-new-rows, the 500-commit spine cap, tick-authoritative
  clocks, and the manual + silent phase-crossing tick writers.
  Migrations 121–128 inventoried in `docs/backend.md`.
- **Crossovers documented** (`docs/api.md` §Worlds, `docs/architecture.md`):
  the four grant/list/revoke/genesis routes, the 422/400 validation
  split, the mandatory-membership/bucket rule, and that the bucket world
  cannot be deleted.
- **Job retry atomic claim documented** (`docs/api.md` §Jobs): concurrent
  retries converge on one job (loser receives the winner's `new_job_id`);
  claim + copy commit together (maint P5).
- **`response_format` matrix corrected** (`docs/backend.md`,
  `docs/provider-architecture.md`): dropped by Modal, Beam LLM **and**
  Anthropic; honoured by OpenAI-compat, Google and Remote (the previous
  text named only Modal + external_worker).
- **Card-import world membership corrected**
  (`docs/sillytavern-compatibility.md`): a card cannot name/join an
  existing world, but import mints/homes one (bundle import adopts the
  bundle world); send-time lorebook injection is world-gated.
- **Frontend surfaces documented**: timeline-spine invalidations and the
  bare-key ban (`STATE_MANAGEMENT.md` §5), realtime sequence watermark,
  provider `cancelQueries`, asset-metadata 5-min bound, guarded-storage
  convention, world tick invalidation breadth; `worldClock.js`, macros,
  world-first landing and the inspector shell in `docs/frontend.md`.
- **OpenSpec contradictions fixed**: `director-laya` now specifies the
  stored ordered pipeline (fail-closed), and `provider-system` eligibility
  is `ready`/healthy/ok (cold-but-ready stays eligible); `world-vault`
  gained gated-membership and append-only-timeline requirements.
- **Stale literals**: `.env.example` `COMFY_UVICORN_RELOAD` default wording
  (off in containers), `docker-compose.dev.yml` backend-bind comment
  (10.10.0.1). STATUS/AGENTS pointers → the 2026-12-09 audits with counts
  measured at HEAD.

## [Unreleased] — 2026-12-08

Documentation pass. Detail lives in `docs/.audit/docs-audit-2026-12-08.md`.
No source, config or test files were changed — documentation only (plus the
gitignored audit record, force-added). Baseline is HEAD `16adb6c8`, which
includes the 2026-12-07 dogfood reliability pass (`451c56a2`: persisted
model-capability registry, ordered fallback targets, stored Director
pipeline, job watchdogs, story prose/beat integrity), the roleplay
illustration synthesis (`9dd5e6d8`) and the character-card fidelity pass
(`16adb6c8`). The cherry-picked 2026-12-07 documentation pass was
re-verified against this HEAD; committed HEAD only, from a clean worktree —
the main checkout's uncommitted crossover WIP is not documented here.

### Fixed
- **`ai.maxContextTokens` range corrected to 1024–2000000** in
  `docs/config.md` (was 1024–32768), matching `config.py` validation, the
  per-chat `max_context_tokens` bound and the LLM Studio input.
- **`docs/backend.md` budgeting section rewritten around
  `effective_limits`** (entity > provider explicit > known capability
  window > global > 4096 for context; entity > provider > model cap >
  registry role sampler — registry models only — > global > kind default
  for output) and gains a "Model capability registry" subsection: `None`
  means unknown and never gates, hand-entered `user` rows win over provider
  refresh, and the provider-less (pin/override) lookup order that fixes
  pinned-model budgets (`story_continue`).
- **Ordered fallback targets replace the "collapses to exactly `[model]`"
  prose** in `docs/backend.md` and `docs/api.md`: entity pins carry
  `(model, provider, ordered fallbacks)`; submission trusts a stamped
  provider over role re-resolution, validates known capabilities
  (known-`False` → 400, unknown → debug log only) and sanitizes the
  fallback list. Cross-provider advancement (`stream_reset`) documented in
  `docs/backend.md` and `docs/events.md`.
- **Director prose now describes the stored pipeline**
  (`GET`/`PUT /llm/decision-pipeline`, six step kinds, deadline,
  `on_exhausted` as data) in `docs/backend.md` and
  `docs/provider-architecture.md`; the heuristic stamps
  `engine_used="heuristic"`, not `"disabled"`.
- **API contracts corrected/added** (`docs/api.md`): runtime-defaults base
  keys are raw nullable globals with model-aware `effective_*` keys (no
  server `degraded` flag); per-provider models carry capability fields and
  serve cached rows on listing failure; decision-pipeline and
  model-capabilities bullets; chats gain world inheritance, primary
  promotion, `director_mode` column and the bounded-triage/no-orphan send
  behaviour; illustrate's prompt-less path synthesises via the
  scene-prompt LLM job with a duplicate-in-flight 400; stories gain
  pin/fallback fields and the prose-wins drift-rebase beats rules; export
  regrouped (`v3`/`default` pin canonical V3).
- **Card fidelity documented** (`docs/sillytavern-compatibility.md`): the
  `tags` column (migration 120), deterministic empty-field enrichment, the
  world-bible `looks_like_world` flag, greetings spellings, narration-only
  `mes_example` survival and the inert-field split
  (`insertion_order` behaves differently; `position`/`priority`/`use_regex`/
  `group` ignored; `id` export-only).
- **Frontend surfaces documented** (`docs/frontend.md`,
  `STATE_MANAGEMENT.md`): `DecisionPipelineEditor`/
  `FallbackTargetsEditor`, the client-side runtime-defaults `degraded`
  derivation, provider-loading split and sidebar pill states,
  reconnect invalidation of provider/LLM keys, `errorsByKey` picker
  propagation, the stall-watchdog arming on POST-seeded placeholders,
  Instrument Sans fonts, and the `/stories` + `/world` redirects.

### Flagged (code, not fixed)
- Backend suite is red at HEAD: **14 failed / 4,660 passed / 7 skipped** —
  all stale tests against the dogfood/card changes (see the audit §7 for
  the per-test classification). No production defect found.

## [Unreleased] — 2026-12-07

Documentation pass. Detail lives in `docs/.audit/docs-audit-2026-12-07.md`.
No source, config or test files were changed — documentation only (plus the
gitignored audit record, force-added). Baseline is HEAD `7e773d28`, which
includes the 2026-12-06 LLM control-plane series (role-target resolution,
submission-time model stamping, Director fail-closed, per-role context
budgets, unified pickers/settings ownership) and the server-anchored client
clock; this pass documents committed HEAD only from a clean worktree and
does not touch the main checkout's uncommitted WIP.

### Fixed
- **`docs/api.md` documented a `PUT /api/v2/llm/default-provider` that does
  not exist.** Only the GET shim remains (the configured `rp` target, or
  `200 null`); routing is edited solely through `PUT /llm/role-targets`.
  The LLM Config section now carries the control-plane precedence,
  `/routing`, `/catalog`, the per-provider `/providers/{id}/models`
  endpoint (no placeholder invention, unlike `/available-models`), and the
  submit-time 400 validation — and the Providers intro's stale "31 paths"
  parenthetical is gone (live surface: 304 paths / 391 operations).
- **`docs/backend.md` chain/context prose caught up with the control
  plane.** The fallback chain is built by `resolve_fallback_chain` at
  submission (pins/targets collapse to `[model]`; dispatch trusts the
  stamp and never re-resolves; the engine remap is last-resort only), and
  `default_context_budget(kind, session=…)` sizes to the *resolved*
  model's window. The Director section now states Tier 4 fails closed
  (heuristic only under an explicit `disabled` decisions target) and how
  the send handler / post-turn isolation absorb it.
- **`docs/provider-architecture.md` Tier-3 rationale was inverted.**
  Tier 3 resolves `resolve_llm_target("tool_call", …)` and the balancer
  only tie-breaks among providers serving that exact model; all tiers
  failing raises instead of degrading. The same page now links the
  provider-core fork audit and its envelope-clobber pin.
- **Frontend LLM surface documented** (`docs/frontend.md`,
  `STATE_MANAGEMENT.md`): one free-text `ModelPicker` for role/chat/story/
  agent pins, the read-only `EffectiveRuntimePanel`, LLM Studio as the
  single `ai.*` editor (Settings keeps links/summary/system prompts),
  `useSetRoleTarget` invalidations, the server-anchored job clock
  (`serverNow`, `Date`-header offset with a 2000 ms resync threshold),
  the chat `EmptyState type="roleplay"` + character chips, self-hosted
  Fontsource variable fonts, sidebar accent tints, and framer-motion as
  the single animation dependency.
- **Audit pointers and suite numbers** in `AGENTS.md` / `docs/STATUS.md`
  now name `docs-audit-2026-12-07.md` with counts measured at HEAD here
  (backend 4,621 passed / 7 failed / 7 skipped — the failures are stale
  test doubles flagged in the audit §4.1; frontend 2,187 passed / 257
  files). `docs/scripts.md`'s Colab section now says the generator writes
  only the canonical `remote_agent/` pair (root duplicates deleted).

### Added
- Guard-table rows in `docs/README.md` for the LLM resolution suites, the
  per-provider models route, and the server-anchored client clock; a TOC
  entry for `docs/provider-core-fork-audit-2026-12-06.md`.

## [Unreleased] — 2026-12-06

Documentation pass. Detail lives in `docs/.audit/docs-audit-2026-12-06.md`.
No source, config or test files were changed — documentation only (plus the
gitignored audit record, force-added). Baseline is HEAD `0a657b82`, which
includes the merged 2026-12-06 maintenance passes; this pass documents
committed HEAD only and does not touch the working tree's uncommitted WIP
(server-clock `client.js`, provider-client reducer, project-map).

### Fixed
- **`docs/config.md` documented five settings sections that no longer
  exist.** The pass-2 sweep (`23410d40`) deleted `worker`, `model_sync`,
  `downloads`, `modal` and `jobs_cleanup` with their getters and Settings
  surface; the reference still presented them as present-but-inert and said
  a PUT naming `worker`/`jobs_cleanup` answered 200. They now 422
  (`extra="forbid"`); the page says so, keeps one removal note, and drops
  the five tables. The same page's CORS row got the precedence correction
  the 12-05 pass applied to `.env.example` and `docs/deployment.md` but
  missed there.
- **Contract prose caught up with the pass-2 behaviour changes.**
  `DELETE /providers/{id}/models` is strict-502 on an unconfirmed unlink
  (C1), not success-on-failure; `GET /api/files` rejects an output
  `limit > 200` with 400 instead of clamping (C4); `DELETE /api/jobs`
  refuses while PENDING/active jobs exist (C-4); `check beam` fails without
  a resolvable key or CLI token (C3). The dated "302 paths / 390
  operations" header in `docs/api.md` is gone (live: 303/391).
- **Audit pointers and suite numbers** in `AGENTS.md` / `docs/STATUS.md`
  now name `audit-2026-12-06.md` and this audit, with counts measured at
  HEAD here (backend 4,588 passed / 7 skipped; frontend 2,174 / 254 files).
  The maintenance audit's 4,651 figure disagrees with HEAD's 4,595
  collected tests and is flagged unreconciled rather than repeated.

### Added
- **Prose for endpoints the generated index already listed**:
  `GET /api/jobs/stats/costs` (whole-table per-provider aggregation; no
  `?by=` on `/stats/summary`), `voice_preset` on voice create/update,
  lorebook-entries `offset`, `PUT /api/settings/system-prompts` 400-on-
  unknown/clear-on-empty semantics, asset move/copy destination refusal,
  and the full explicit-null guard list.
- **Beam TTS inline audio** and the `BEAM_TTS_MAX_INLINE_BYTES` knob in
  `deployables/README.md`; a Voices note in `docs/frontend.md`; a
  `querySignalInvariants` guard row in `docs/README.md`.

## [Unreleased] — 2026-12-05

Documentation pass. Detail lives in `docs/.audit/docs-audit-2026-12-05.md`.
No source, config or test files were changed; the only non-`.md` edit is
`.env.example` and one correcting doc comment in `services/job_queue.py`.

### Fixed
- **The env reference was missing a variable the code reads.** The
  work-in-progress `api/lifecycle.py` startup warm-up gates on
  `COMFY_WARM_LOCAL_MODELS` (default on), which appeared in no
  `.env.example*`, so `tests/test_env_contracts.py` failed on this tree. The
  variable is documented now, with its default and its pytest gate.
- **Three `.env.example` defaults disagreed with the code**:
  `COMFY_DB_POOL_RECYCLE` (1800 → 3600), `COMFY_MODEL_AVAILABILITY_TTL_SECONDS`
  (300 → 5.0) and `COMFY_PROVIDER_CAPABILITY_CACHE_TTL_SECONDS` (60 → 1800.0).
  No compose file overrides any of them, so each was pure doc drift.
- **The CORS precedence claim was backwards.** `.env.example` and
  `docs/deployment.md` said a compose literal beats `.env`; compose actually
  passes `${COMFY_CORS_ORIGINS:-[…]}`, an interpolated default, so `.env` wins.
  Both now say which list governs, and note that the two lists name a different
  mesh address.
- **`COMFY_FRONTEND_BIND` unset was documented as `127.0.0.1`**; compose's
  default is `127.0.0.2`.
- **`backfill_download_urls.py`'s SQLite default was documented as a latent
  inconsistency** (`data/comfy.db`); the script now defaults to
  `data/db/comfy.db` and says it must match `config.py`. The note is gone from
  `docs/scripts.md` and `docs/backend.md`.
- **`docs/config.md` named a function that does not exist**
  (`get_jobs_5xx_max_retries` → `get_job_5xx_max_retries`), and three pages
  quoted `pytest.ini`'s `addopts` as `-n auto` when it is
  `-v --tb=short -n auto`.
- **The job-queue claim-order comment contradicted the code.** It said
  interactive work is `queue_priority` 10; the builder writes 0 for interactive
  and the `ORDER BY` is ascending, so interactive is claimed first. Only the
  comment changed.

### Added
- **`docs/backend.md` documents the LLM result contract**: `LLMResult` and the
  normalized `Usage` (a provider that reported nothing stays `None`, never
  zero), what `_LLMReducer` puts on the job result (`finish_reason`, `usage`,
  `llm_trace`, `metrics.*_tokens`), and the two consumers that read it
  (`pipeline_stages` continuation and the message's `token_usage`).
- **Structured output**: the three JSON Schemas in `decision_schema`, how
  `response_format` reaches OpenAI-compatible and Google requests, and the fact
  that the Modal and `external_worker` transports drop it — so a schema is not
  a guarantee.
- **Context-length handling**: the `error_code: "context_length"` failure, the
  prune-and-retry loop (`_CONTEXT_LENGTH_RETRIES`), and the model-fallback chain
  (`_llm_fallback_models`) that advances on the same provider.
- **Per-model context budgeting** (`default_context_budget`,
  `CONTEXT_OUTPUT_HEADROOM`) and the note that the two main paths still pass an
  explicit budget.
- **The startup warm-up task** (`warm_local_models`) in the "not on the
  scheduler" list, and **claim order** (`queue_priority`) in "Background tasks
  and lifecycle".
- **The keyless-local-endpoint health rule** in "Provider health verdicts", and
  **the Statekeeper-as-single-writer rule** for episodic memory extraction in
  "Job artefacts".
- `docs/frontend.md` gains the two missing Playwright scripts and
  `page-probe.mjs`; `docs/scripts.md` gains `image_processor.py`'s CLI;
  `docs/README.md` links the e2e README and gains two guard rows.

## [Unreleased] — 2026-12-04

Maintenance pass. Detail lives in `docs/maintenance/audit-2026-12-04.md`.

### Fixed
- **A thumbnail the browser could not render scrubbed the user's references.**
  The thumbnail serve route self-heals the asset index by soft-deleting a
  missing file, but it used the delete routes' default `scrub=True`, so one
  missing thumbnail also dropped the path from `StoryChapter.image_paths`,
  `Message.image_path`, every `CollectionImage` naming it and the generation
  sessions' counters. A read path passes `scrub=False` now, as its two sibling
  read handlers already did.
- **A paid job could be marked failed after it completed.** The background
  finaliser read `job.metadata_` / `workflow` / `task_type` off the request's
  ORM object; `mark_job_post_processing` expires that object and the request
  dependency then closes the session, so the read raised
  `DetachedInstanceError` and the handler recorded
  `FAILURE_FINALIZATION` on an already-billed generation. The three fields are
  snapshotted into locals before the background task starts.
- **`GET /api/jobs/queue` 500'd on a null prompt.** `metadata_.get("prompt",
  "")[:50]` only defaults when the key is absent, so a free-form
  `{"prompt": null}` metadata blob raised `TypeError` in the route the
  dashboard polls. It renders as `""` now.
- **The gallery's `sort=random` was a 500 on the host-only SQLite config.**
  The query used `func.concat` (absent in SQLite) and `func.md5` (also absent);
  it concatenates with `||` and hashes with `md5`, which
  `infrastructure/database.py` registers per SQLite connection. Production
  Postgres is unaffected.
- **A malformed LLM reply could escape the story-parse handler.** A non-dict
  element in `lorebooks` / `characters` / `locations`
  (`{"lorebooks": ["foo"]}`) raised `AttributeError` before the handler's
  `try`. Each list skips non-dict entries now.
- **A partial inline TTS result dropped the paid clips.** The inline shortcut
  fired when *any* artefact carried bytes, discarding the referenced ones; it
  fires only when every artefact is inline.
- **A Civitai lookup on the scored-search path never enriched community
  images.** `ExternalModelService` was constructed inside two `if` branches, so
  the community-images call at the end of the function hit an unbound local,
  swallowed at `debug`. One instance is hoisted above the first branch.
- **A mutating caller could corrupt the 30 s histogram cache.**
  `_cached_date_histogram` handed out the stored dict by reference; it
  deep-copies on return.

### Changed
- **An idle install stops re-claiming the job queue every second.** Each claim
  takes a pool-wide `pg_advisory_xact_lock`, so every idle worker re-took it
  once a second per worker. After consecutive empty claims a worker's
  (interruptible) wait grows 1 → 2 → 4 → 5 s; a real enqueue or NOTIFY still
  wakes it immediately, so job pickup is unchanged.
- **Cross-process NOTIFY reuses one Postgres connection.** `_notify_sync` opened
  and closed a psycopg2 connection per event, and `update_job` emits per
  progress frame (60 Hz per stream) — ~60 TCP connects + auth + teardown per
  second per streaming reply. One module-level autocommit connection is kept
  behind a lock; a broken one is dropped and reconnected.
- **A type-filtered world-vault search runs one query, not eight.** The unified
  search ran all eight ILIKE scans and discarded the rows whose type did not
  match, on a debounced per-keystroke request. A `?type=` filter skips the
  other seven entirely.

## [Unreleased] — 2026-12-03

Maintenance pass. Detail lives in `docs/maintenance/audit-2026-12-03.md`.

### Security
- **Arbitrary local file read through `AgentProfile.avatar_path`.** The field was
  client-writable and `GET /agents/{id}/avatar` served the stored string with
  `FileResponse` after only an existence check, so any caller could read any file
  the backend process could read. The field is server-owned now (`POST …/avatar`
  is its only writer, `extra="forbid"` makes sending it a 422), and both avatar
  routes prove containment at serve time as defence in depth.
- **A transient asset-index failure deleted an arbitrary file.** `_resolve_asset_path`
  logged the DB error and returned `None`, and both DELETE paths fell through to a
  recursive basename glob that removed the first same-named file anywhere under
  OUTPUT_DIR. The delete paths are strict now (503, or a `failed` batch entry);
  read/export paths keep the lenient answer.

### Fixed
- **Every sorted model-directory listing was a 500-or-silent-fallback.** The
  ORDER BY tuple was passed as one argument; the route now declares the
  filesystem degradation (`degraded: true`) instead of silently changing shape.
- **A failed statement poisoned the caller's session.** Four helpers returned an
  empty answer with the session left pending-rollback; new
  `db_recovery._rollback_if_poisoned` rolls back unless the bind is SQLite.
- **The scheduler lock failed open and leaked its connection.** It returns
  `False` on a DB error now, and the skip log says `lock_unavailable`.
- **A Civitai outage answered a cached 404 for model previews.** An upstream
  failure is a 503; 404 is reserved for a confirmed not-found.
- **A shutdown read crossed threads with the request's session.** The initial
  `session.get` opens a fresh short-lived session through `run_db`.
- **Deleting a member left it in the open world dashboard.** Delete and update
  hooks call `invalidateWorldMembership` unconditionally.
- **`useSessions` could request the same page forever**, **infinite scroll could
  latch off permanently**, and **the chat stall watchdog was one timer per hook,
  not per job** (a stalled reply in one chat went undetected while another
  streamed, and a success toasted "No reply was saved" 300 s later).
- **Four panels rendered a failed fetch as empty content**
  (`QueueVisualization`, `DecisionTraceTab`, `LayaQuestionsTab`, provider
  `SyncTab`); they use `QueryErrorState` now.
- **The LLM "Test Connection" panel was defined and never rendered**, so an LLM
  provider had no connection test in the Runtime tab.
- **A deleted provider's container state was readable forever**;
  `forget_provider` drops it.
- **Six byte-identical `list_page` copies** became one `paginate` helper.

### Changed
- **Modal health reports measured container state.** The three Modal engines
  answer `status: "cold"` with `runners` / `container_state` when nothing is
  warm (`ready` stays true, so dispatch is unaffected). Visible today only
  through `POST /providers/{id}/test` → `details`.
- **Every LLM engine exposes `evaluate_decisions`** (remote agent and hybrid
  included), so the Director's `hasattr` gate is meaningful on every transport.
- **The model selector's and gallery's "Random" sort is an age-weighted
  deterministic shuffle** (`createWeightedSorter(seed, cycleId)`): oldest first,
  new items append without reshuffling, re-roll bumps the cycle.

## [Unreleased] — 2026-12-01

Maintenance pass. Detail lives in `docs/maintenance/audit-2026-12-01.md`.

### Fixed
- **A world tick reported a clock it never saved.** `state_snapshot` writers
  copied the top level only, and `coerce_dict` returns the object it is given, so
  mutating the nested `world_clock` mutated the ORM's loaded value too: the new
  dict compared equal, the flush emitted no UPDATE, and `run_world_tick` answered
  "Day 4" while `state_snapshot.world_clock` stayed at "Day 3" — the HUD clock and
  the header date disagreed permanently. New `updater_service.snapshot_copy`
  deep-copies; all seven snapshot writers use it.
- **Deleting a gallery file left four tables naming it.** `StoryChapter.image_paths`,
  `Message.image_path`, `CollectionImage` and the sessions' denormalised
  count/bounds/cover kept a soft-deleted path alive, so a deleted image kept
  rendering as a broken `<img>` in the chat thread, the chapter's illustration
  tab, every album and the dashboard's session strip. `_soft_delete_assets` now
  scrubs all of them.
- **`POST /providers/models/custom` validated nothing.** Its `directory` reached
  `models/{directory}/{filename}`, the path a worker is asked to write; it is
  allowlisted against the engine's model-tree list (plus `models/llm`) now.
- **`POST /api/batch/delete` kept its own copy of that list**, three entries
  behind: `clip_vision`, `ipadapter` and `ultralytics/seg` model files could be
  downloaded and never deleted.
- **A failed avatar commit poisoned the onboarding session**
  (`PendingRollbackError` on every later statement), and a failed asset-timings
  write logged at `debug` with no rollback.
- **`POST narrate` answered 500 for an empty message or chapter**, which is
  client state reachable from the button. It is a 400 now.

### Changed
- **Every create refreshes world membership.** `GET /worlds/{id}/dashboard`
  resolves membership from the member tables; the update and delete hooks called
  `invalidateWorldMembership`, no create did.
- **`WorldMap`'s raw create/delete share `invalidateLocationReaders`** with the
  `useLocations` hooks (a location delete nulls `chat.location_id` and scrubs
  `story.location_ids`).
- **A failed newest-gallery-page refresh resolves instead of rejecting.** Three
  call sites fire it without awaiting, so a backend restart produced an
  unhandled rejection and the new image never appeared.
- **The model-directory pickers page to `total`** instead of silently stopping at
  500 entries.

## [Unreleased] — 2026-11-29

Maintenance and documentation pass. Detail lives in
`docs/maintenance/audit-2026-11-29.md` and
`docs/.audit/docs-audit-2026-11-29.md`.

### Security
- **`/validate-models` and `/list-models` on the remote agent followed directory
  symlinks.** Reconciliation runs the validator with `delete_invalid=True`, so a
  link under `DATA_ROOT` made files beneath it "validate" and then `os.remove`
  unlinked them **outside** the storage root; a link loop recursed until
  `RecursionError`. Both walks now use the default `followlinks=False`, matching
  Beam. A relative comic panel path is also contained in `OUTPUT_DIR` now.

### Fixed
- **Modal LLM storage uploads truncated their destination and ignored the size
  cap.** `FileStorage.put_file` now publishes `.<hex>.uploading` + fsync +
  `os.replace` and enforces `get_upload_size_cap`, like the image and TTS apps.
- **A zero-byte TTS clip finalised green** in the Beam TTS app and the remote
  agent: existence was the whole test, so a `TTS_COMMAND` that created the file
  and exited 0 answered `completed`/`ok`. Empty is a failure now.
- **Model sidecars were written in place after the weights were published**, so a
  reader could observe a truncated `.json` or `.preview.png`. Both are published
  atomically.
- **One malformed SSE frame aborted an already-streaming LLM reply.** A proxy
  emitting `{"choices":[null]}` raised `AttributeError` and the outer handler
  turned it into `failed`; both dialects skip a non-dict
  choice/candidate/part/tool-call frame instead.
- **`POST /providers/{id}/shutdown` blocked the event loop for the whole drain**
  (up to 300 s) by driving the request's sync session on the loop. It opens a
  fresh short-lived session per poll through `run_db`.
- **`cancel_job` could not report an unknown job accurately** (`get_job` raises
  `NotFoundError`, so the `if not job` branch was dead), and `subscribe` /
  `unsubscribe` / `cancel_job` raised on a `null` payload.
- **`/delete-model` answered 404 while sidecars survived a partial delete**,
  orphaning them permanently; 404 now means nothing is left to sweep. A
  model-scan symlink loop no longer recurses, and `/upload-file` no longer blocks
  the loop on `makedirs`.
- **Modal `setup_models` reported success after failed seed downloads**; it
  returns `partial`/`failed` with `errors` now. `launch_modal_worker.py` fails
  when the agent exits non-zero.
- **A custom model name could escape its directory** (`name.split("/")[-1]` let a
  backslash path and `..` through).
- **Frontend:** a designed voice, a finished avatar animation, a persona or chat
  delete, an LLM Studio system-prompt save, a story delete and every world-member
  write now refresh the readers they change (see `STATE_MANAGEMENT.md` §5).

### Documentation
- `docs/api.md`: `X-Has-More` is `offset + returned < total`, with the four
  header names written once.
- `docs/backend.md`: the long-poll offload rule and streaming-frame tolerance;
  `docs/architecture.md`: comic panel path containment; `deployables/README.md`
  and `remote_agent/README.md`: the 11-29 worker and agent contracts.

## [Unreleased] — 2026-11-28

Maintenance and documentation pass. Detail lives in
`docs/maintenance/audit-2026-11-28.md` and `docs/.audit/docs-audit-2026-11-28.md`.

### Security
- **`POST /delete-model {"path": "."}` wiped the storage volume** on the remote
  agent and both Modal apps (Beam's storage app already refused it). Containment
  accepts the root because the root contains itself; all four now also
  `realpath`-compare against it.
- **`/delete-file` reported success while deleting nothing** on the remote agent
  when the path was a directory. It refuses a directory now.
- **A request-body `image_path` was a read-any-file, unbounded primitive** in
  interrogate and reverse vision. Paths must resolve inside `OUTPUT_DIR` (or the
  avatar dir for reverse vision) and name a regular file, and reads are capped.

### Fixed
- **A completed workflow with nothing collectable finalised green** in the Beam
  and Modal image workers and Modal TTS. Empty collection is a retryable error
  now, and collectors read `images`, `gifs` and `videos` (VHS writes under
  `gifs`).
- **Cloud uploads truncated their destination before writing.** Every storage
  twin publishes via a `.uploading` temp file, fsync and `os.replace`.
- **Every comic export discarded its panels**: the bare `filename` was used as a
  page path, so the CBZ held only `comic.yaml` and no page reached the gallery.
  Panels also no longer classify as chapter illustrations, and are enqueued
  once, not twice.
- **Expression Studio stored nothing**: generated images landed in the gallery
  while `Character.expressions` stayed empty. A `character_expression` artefact
  now copies each emotion to a deterministic path and writes the map.
- **A voice delete left chats and characters on a dead voice; a world or story
  delete refreshed none of the rewritten readers.** All are invalidated.
- **The cross-process NOTIFY relay died once and never reconnected**; it now
  retries with 1 s→30 s backoff.
- **Live provider resize disagreed with startup sizing** (hybrid fan-out, LLM
  pool size). One `compute_pool_sizing` implements both.
- **A failed asset commit poisoned the shared session** on the migration path;
  it rolls back and reports failure.
- **The hybrid engine released VRAM leases it never acquired.**
- **Model download on an engine-less provider was an uncoded 500** (now 502
  `PROVIDER_ERROR`), an autopopulate upstream failure was a 400 (now 500), and
  the gallery listing had no page clamp (now 200).
- **`migrate_output --delete-sidecar` deleted unembedded sidecars**, including
  the only copy of the workflow for images whose embed failed.
- **A partial voice-design result copied voice A's preview to every later
  voice**, and multiple thumbnail sizes overwrote each other.
- **Frontend:** an image completion is still announced when gallery auto-refresh
  is off; a transient load failure is no longer reported as a deleted chat; chat
  attachments use `UPLOAD_LIMITS.file`.

### Documentation
- `docs/api.md`: expression endpoints, avatar animation, the interrogate
  contract, the comic `download_url`'s `output/` segment, the gallery page clamp,
  and the model download/autopopulate status codes.
- `docs/backend.md`: job artefact dispatch and pre-completion idempotency.
  `docs/events.md`: the NOTIFY relay's reconnect. `docs/scripts.md`:
  `--delete-sidecar` scope. `docs/frontend.md`: attachment limits.
  `deployables/README.md` and `remote_agent/README.md`: the worker runtime and
  delete guards.

## [Unreleased] — 2026-11-27

Maintenance pass. Detail lives in `docs/maintenance/audit-2026-11-27.md`.

### Fixed
- **Every comic export failed at its last step, after paying for every panel image**
  (`services/comic_exporter.py`): `_register_comic_assets` awaited a synchronous
  `reconcile_asset` and passed a `chapter_id` it does not take, so the job was
  marked FAILED after all panels had been generated. It also indexed the pages
  relative to the chapter folder, so every page's gallery URL resolved inside
  `pages/`. Both are fixed; the export now indexes against `OUTPUT_DIR` in a
  worker thread.
- **The comic download link was the gallery listing, and ignored the format**
  (`api/routes/world_vault/stories.py`): it pointed at
  `/api/files?directory=output&file=…` (a route with no `file` parameter) and
  always named `story.cbz`. It now links `/api/view/output/<relative path>` for
  the requested `cbz`/`html` artifact. The HTML reader embeds its pages as
  `data:` URIs, so the file it downloads actually renders on its own.
- **Deleting a story chapter left its beats behind**
  (`api/routes/world_vault/stories.py`): `story_beats.chapter_id` is a real FK, so
  the delete raised `IntegrityError` (a 500 on every generated chapter) — or, on a
  migrated volume without the FK, orphaned the rows. The route now deletes them,
  as the story-delete path already did.
- **Deleting a character left its images tagged to it, and hard-deleted its albums**
  (`services/reference_cleanup.py`, `core/entities.py`): `Asset.character_id` is now
  nulled like `Asset.story_id`, and `Character.collections` no longer cascades
  `delete-orphan` — albums survive as unscoped, the same policy chats already had.
- **An autonomous chained turn was prompted from 8 messages while a direct reply
  gets 200** (`services/pipeline_stages.py`): the Director's short decision window
  was also used as the model transcript, and the same list fed reply continuations
  (where the truncated reply was then appended twice). Both now load the full
  context window; the decision services keep the short one.
- **A lorebook reindex counted embeddings whose commit was rolled back**
  (`services/rag_pipeline.py`): the route answered `reindexed: N` while the rows
  were still `NULL`. The counter now advances only after the commit.
- **Freeing VRAM reported "successfully purged" when the engine returned False**
  (`api/routes/providers/lifecycle.py`, `RuntimeTab.jsx`): the message and the
  toast now agree with `freed`, so an operator is not told a model was unloaded
  when it was not.

### Changed (frontend cache invalidation)
- Character delete, lorebook-entry writes, global system-prompt saves, location
  and scenario writes now refresh the chat readers they change; `useApplyScenario`
  no longer uses `exact: true` (it never reached the prompt preview); and
  `invalidateVaultAggregates` also refreshes the vault search and mention-card
  queries, which had no invalidator at all.

## [Unreleased] — 2026-11-24

Maintenance pass on the working tree. Detail lives in
`docs/maintenance/audit-2026-11-24.md`; this is the summary.

### Fixed
- **A TTS job whose audio could not be retrieved completed green with no output**
  (`services/job_processing.py`): every failure mode of the remote-audio fetcher
  returned `[]`, and finalization completed the job on that. The job now fails
  with `TTSOutputUnavailableError` naming the provider and the expected count —
  deliberately not a retryable provider error, since the generation succeeded and
  a retry would re-bill rather than fix the transport. The fetcher also honours a
  worker-reported `path` (`remote_tts` and `beam_tts` report `audio/…` /
  `tts/…` with no subfolder): reading only `subfolder` asked for a bare filename
  the worker does not serve, which is why those two transports never produced a
  playable clip.
- **A memory created without a vector was silently unsearchable**
  (`api/routes/world_vault/memories.py`): the embedding failure logged at debug
  (and with a `None` id). It now logs at warning and identifies the row by
  character.
- **`remote_llm` never listed the agent's models**
  (`services/engines/remote_agent_files.py`): `_directory_allowed("")` was False,
  so `/llm/available-models` always fell back to the `"default"` placeholder and
  `/test` and the aggregate health route returned `models: []` with no error. An
  empty directory now means the engine's own tree, matching the Modal engine's
  rule. `GET /providers/{id}/models/discovered` also no longer calls
  `list_models()` bare (a `TypeError` the remote-agent mixin could not absorb).
- **A remote agent that cannot serve the provider reported healthy**
  (same file): `/health` answers `status: healthy` unconditionally. The check now
  compares the agent's `worker_mode` / `ready_for` with the capability the engine
  needs, so a storage-mode agent behind `remote_llm` is unhealthy instead of
  green-until-the-job-fails. Such an agent still reports `agent_reachable: true`
  — the node answers, it just cannot do inference; use a `remote_agent`
  file-only provider for a storage node.
- **`BeamLLMEngine.delete_file` trusted only the HTTP status** — it now reads the
  handler's envelope like every sibling transport. Beam's `/v1/voices` was also
  the one inference-adjacent HTTP route without the token dependency (`/health`
  stays open by design, as on every app).
- **Frontend model deletes left the directory pickers stale**
  (`InstalledTab`): the comment claimed `[models]` covered "the generator
  pickers' directories"; it does not, they read `['model-directory', <dir>]` with
  a 5-minute staleTime. Deletes, autopopulate, tag edits, metadata resync and the
  default-version PUT now share `invalidateModelCaches()`.
- **The date rail never refreshed** (`hooks/useGallery.js`): a deleted image
  stayed counted and a generated one was missing for up to an hour.
  `invalidateGalleryAggregates()` now covers the rail, collection counts, session
  membership and statistics on both deletes and completions.
- **A character edit left the chat system-prompt preview stale** — the
  character writes now invalidate the chat namespace, as lorebook deletes do.
- **`['nodes','capabilities']` was invalidated by nothing** — after a redeploy
  that changed the custom-node set, the Enhancements panel offered a control the
  provider lacked until its cache lapsed.
- **Two maintenance scripts targeted paths that do not exist**
  (`backfill_download_urls.py`, `clean_preview_cache.py`), so each was a silent
  no-op.

### Changed
- A failed chat TTS now toasts `Speech generation failed: <error>` instead of
  `AI response failed`, which pointed at a reply that was already in the thread.
- Five provably unreferenced helpers were deleted (see the audit, X1).

## [Unreleased] — 2026-11-23

Maintenance pass on the working tree. Detail lives in
`docs/maintenance/audit-2026-11-23.md`; this is the summary.

### Fixed
- **A failed model listing read as "this provider serves no models"**
  (`api/routes/world_vault/llm_config.py`): both `POST /llm/providers/{id}/test`
  and the aggregate `GET /llm/providers/health` swallowed the fetch error,
  returning `models: []` with `error: null` while `healthy: true`. They now
  record `"Model list failed: …"` in the field that exists for it, and log at
  warning.
- **A directory failure in the discovered-models `all` scan was silent**
  (`api/routes/providers/crud.py`): one broken or unauthorised directory was
  indistinguishable from an empty one, so the route returned a partial catalogue
  with no signal. Each failure now logs at warning; the response shape is
  unchanged.
- **A claimed cross-process dispatch could strand a job for the full timeout**
  (`infrastructure/worker_registry.py`): when the worker lookup or worker-slot
  claim raised, the listener did a silent `continue` and left the outbox row
  `claimed` with nothing dispatched, so the sender polled out its whole timeout.
  Both paths now mark the job failed, which the sender turns into a retryable
  `ProviderCallError` immediately.
- **One bad job could end the whole cross-process dispatch listener**
  (`infrastructure/worker_registry.py`): a failure creating the job's future
  escaped the per-notification body into the outer handler, which stops the
  listener for every provider this process holds. It now fails that one job,
  releases its worker slot, and keeps listening; a malformed outbox payload or
  a shut-down dispatch pool is handled the same way instead of raising.
- **Every successful cross-process dispatch leaked its outbox row**
  (`infrastructure/worker_registry.py`): the sender deleted `worker_dispatch_outbox`
  only on its own timeout, so each dispatched job left a `claimed` row with its
  `job_data` JSON behind forever. The row is now dropped on any terminal result.
- **Five frontend write paths left server caches stale**: `ModelImportCard`
  (install), `BatchAutopopulateModal` (batch apply, all three completion paths),
  `WorldMap` (raw location create/delete), `ImageToStory` (story + chapter) and
  the `TriggerBox` default-version switch each updated the server without
  invalidating the queries that read it. They now invalidate `[models]`,
  `['model-directory']`, `installedVersionsKey`, or `invalidateVaultAggregates`
  as the sibling paths already did.

### Removed
- `services/world_ownership.detach_entity` — proven unused, and two docstrings
  that claimed it runs on member delete are corrected (a member's `world_id`
  goes away with its own row).

## [Unreleased] — 2026-11-22

Maintenance pass on the working tree. Detail lives in
`docs/maintenance/audit-2026-11-22.md`; this is the summary.

### Fixed
- **Restored volumes lost `story_chapter_revisions.beats`**
  (`infrastructure/migrations/steps.py`): migration `092` could be recorded as
  applied while the column was absent (a volume restored from mixed snapshots,
  or a hand-run `DROP COLUMN`), and every `SELECT` of `StoryChapterRevision`
  then raised `UndefinedColumn`. New migration `115` re-adds the column,
  idempotently, and asserts it with `_verify_required_columns`. New
  `tests/test_schema_column_drift.py` asserts every model column against a real
  migrated Postgres so the next drift fails in CI.
- **Behaviour-changing fallbacks were silent**: six sites logged at `debug` or
  swallowed the error while substituting a different value — the engine factory
  (wrong engine cached for the TTL), role-model resolution (global model billed
  instead), a non-JSON 200 from a model sweep (reported as clean), a dropped
  World edge, an unreadable claim-lease timeout, an unresolvable default
  provider. All now log at `warning` with the fallback named.
- **A `200` with a non-JSON body reported a clean model sweep**
  (`services/engines/remote_agent_files.py`): an HTML proxy page or truncated
  body normalised to `total_invalid: 0`. It now returns an indeterminate result.
- **`ImageUploader` rejected images the API accepts**: a hardcoded 20 MB check
  contradicted `UPLOAD_LIMITS.input` (50 MB). It validates through
  `filesApi.uploadInput` and renders the real limit.
- **Deleting a model left other cached lists stale** (`InstalledTab`): the
  whole `['models']` namespace is invalidated, not just the mounted query, so
  the generator pickers stop offering a deleted model.
- **Fire-and-forget outcomes reaped**: cancellation now awaits the task in
  `RemoteTTSEngine` and its reconcile/targeted-download done-callbacks retrieve
  exceptions instead of letting asyncio drop them.
- **Director timeout single-sourced**: the pipeline manifest derives its
  millisecond budget from `core.pipeline_limits.DIRECTOR_TIMEOUT_SECONDS`
  instead of a parallel literal.

### Tests
- New `test_schema_column_drift.py` (Postgres-gated) and cases in
  `test_database.py`, `test_remote_modal_parity.py`. The audit also removed two
  unreachable service methods and their tests. Full suite 4,432 passed /
  8 skipped; frontend 2,131 passed.

## [Unreleased] — 2026-11-21

Full-repo maintenance pass. Detail lives in `docs/maintenance/audit-2026-11-21.md`;
this is the summary.

### Fixed
- **`POST /api/v2/stories/image-to-story` failed on every call**
  (`api/routes/world_vault/stories.py`): the workflow was built with keywords
  `build_llm_workflow` does not accept (400 on every request), the image never
  reached the model, and the completion was unclaimed. The story and its empty
  first chapter are now written before the job is queued, the turn is
  multimodal, and `world_integration_service._handle_image_to_story` is the
  single writer of the opening. `POST /stories/batch-generate` had the same
  workflow bug and waited for a `variants` response that never existed.
- **Batch delete reported failures as deletions** (`api/routes/files.py`):
  `deleted` now excludes entries whose unlink failed or that matched a
  directory, and `status` is `"partial"` when anything did not happen. The same
  honesty applies to `DELETE /api/files/{filename}` and `cleanup-inputs`.
- **Provider logs reported a failed query as "no failures"**: the route returns
  `query_error` and the tab says the lookup failed.
- **`/api/v2/llm/available-models`** flags its fabricated `default` entry with
  `is_placeholder` instead of presenting it as a real model.
- **React Query cache gaps**: chapter illustrations/retries, model metadata
  after a background resync, settings config after enabling TTS, and the story
  list after image-to-story are invalidated.
- **Two fire-and-forget tasks dropped their outcome** (reconcile progress
  monitor, `external_worker_client`).

### Changed
- **World Vault collection lists accept optional `limit`/`offset`**
  (`api/routes/world_vault/list_pagination.py`): nine lists return the whole
  table by default and at most `MAX_PAGE_SIZE` (200) when a limit is passed,
  advertising `X-Total-Count`/`X-Limit`/`X-Offset`/`X-Has-More`. `chats` and
  `stories` now advertise their totals too. The array body shape is unchanged,
  so no frontend change is required.
- Two inert engine env knobs (`REMOTE_LLM_STREAM_TIMEOUT_SECONDS`,
  `REMOTE_TTS_MAX_BODY_BYTES`) were removed; the example file says they do
  nothing.

### Tests
- New: `test_image_to_story_route.py`, `test_provider_logs_query_error.py`,
  `test_vault_list_pagination.py`, `test_frontend_endpoint_paths.py` (every
  frontend call site resolved against `app.openapi()`, verb included). Full
  suite 4,424 passed / 6 skipped; frontend 2,130 passed.

## [Unreleased] — 2026-11-20

Full-repo maintenance pass. Detail lives in `docs/maintenance/audit-2026-11-20.md`;
this is the summary.

### Fixed
- **Validation errors on the frontend (`src/api/client.js`)**: a 422 was
  reported as "Request validation failed (REQUEST_VALIDATION_ERROR)" because
  `error` matched before `detail`. The per-field `detail[]` messages are joined
  now (`field: message`, both our `{field,message}` envelope and FastAPI's
  `{loc,msg}`, capped at five fields), so the message names what to fix.
- **Preview metadata timeout (`services/model_preview_service.py`,
  `services/external_model_service.py`)**: `COMFY_PREVIEW_METADATA_TIMEOUT_SECONDS`
  was read and never applied; the CivitAI lookup hardcoded 15 s. It is passed
  through now, so the fetch honours the knob's 10 s default — set the knob to 15
  to recover the old budget.
- **Voices route (`api/routes/world_vault/voices.py`)**: `list_voices` re-queried
  what `VoiceModelRepository.list` already expresses; it calls the repo.

### Removed (proven unused)
- Nine repository methods with no caller (`character_repo`/`location_repo`/
  `lorebook_repo.get_by_ids`, `prompt_repo.search_prompts`, `session_repo.count`,
  `story_beat_repo.delete`, `job_repo.create`, `character_memory_repo.list`);
  five unreferenced Modal deployable helpers; `POPULAR_VAE_OPTIONS` in
  `core/entities.py`; `STALE_JOB_TIMEOUT_SECONDS` and
  `FAILURE_PROVIDER_UNAVAILABLE` in the job service.

### Changed (internal)
- `config.py`'s `env_positive_int`/`env_positive_float` alias the single
  `core/config_utils` implementation instead of duplicating it.
- The `recover_jobs` docstring and the job-service comment now name the live
  recovery floor, `_min_recover_timeout_seconds()` (`MIN_RECOVER_TIMEOUT_SECONDS`
  = 180 s), not the deleted 300 s constant.

### Tests
- `test_external_model_service.py`: the preview timeout default (15) and an
  explicit forwarded value. `src/api/client.test.js`: the 422 envelope, the
  FastAPI-default shape and the five-field cap. Full suite 4,363 passed /
  6 skipped; frontend 2,120 passed.

## [Unreleased] — 2026-11-19

Full-repo maintenance pass. Detail lives in `docs/maintenance/audit-2026-11-19.md`;
this is the summary.

### Fixed
- **Cancelled dispatch (`infrastructure/worker_registry.py`)**:
  `_dispatch_to_local_worker` cleaned up only on `TimeoutError`. A
  `CancelledError` left a `pending_job_futures` entry and `worker.current_job`
  set, so the provider rejected every later dispatch as "busy" for the life of
  the connection. Cleanup is now `try/finally`.
- **Agentic budgets (`core/pipeline_limits.py`, `world_vault/{chats,stories}.py`)**:
  `max_agentic_depth`, `max_agentic_images` and `max_agentic_narrations` were
  unbounded integers, and every later turn honoured the stored value, so one
  PATCH could raise a chat's paid-inference ceiling without limit. They are
  bounded at the request edge to `MAX_AGENTIC_OVERRIDE` (10), **422** outside it.
- **Story context tokens (`world_vault/stories.py`)**: a continuation read only
  `ai.maxContextTokens`; a config using `max_context_tokens` silently fell back
  to 4096 while chats used the configured value. It delegates to
  `chat_utils.resolve_context_tokens` now, like every chat path.
- **Provider deletion (`services/in_process_reconciliation.py`,
  `services/provider_service.py`)**: the previous-orphans ledger outlived the
  provider. `forget_orphan_tracking` drops it with the provider row.
- **Resync status (`api/routes/models/maintenance.py`)**: the status route
  shallow-copied `_RESYNC_STATE`, so callers observed later mutations. `results`
  and its `errors` list are copied into the snapshot.
- **Cancelled job (`services/job_runner.py`)**: `CancelledError` escaped before
  `release_job`, leaving the provider's connection count permanently high.

### Changed (internal)
- One `message_repo.thread_scope(branch_id)` replaces five copies of the
  original-vs-branch predicate (branch resolution had drifted once before).
- One `world_vault/pagination.py::set_pagination_headers` replaces two copies of
  the four `X-Total-Count`/`X-Limit`/`X-Offset`/`X-Has-More` headers.

### Tests
- `tests/test_agentic_budget_bounds.py` (14 cases) plus one regression test each
  for the cancelled dispatch, the orphan ledger and the resync snapshot.
- `test_worker_ws.py::test_dispatch_rejects_stale_worker_connection` was
  order-dependent under xdist (it fell back to the shared provider table); it now
  pins its own inputs.

## [Unreleased] — 2026-11-18

Full-repo maintenance pass. Detail lives in `docs/maintenance/audit-2026-11-18.md`;
this is the summary.

### Removed
- Ten proven-unused definitions: `character_cards.expression_assets_to_card`,
  `characters.ExpressionUpdateRequest`, `stories._world_prompt_parts` /
  `_scenario_prompt_template`, `schemas.UpdateProviderStatusRequest`,
  `migrations/steps._ensure_index`, `model_repo_v2.get_provider_statuses_for_files`
  / `garbage_collect_auto_discovered`, `story_beat_repo.count_by_chapter`, and
  `SessionPanel.SessionsToolbar` (the controls live in `DashboardHeaderToolbar`).

### Verified clean
- Route shadowing (390 operations), frontend↔backend method+path parity,
  timezone handling, swallowed exceptions, blocking I/O, N+1 / commit-in-loop,
  and per-module test coverage — no defects found.

### Tests
- Moved seven `vi.hoisted`/`vi.mock` calls in
  `test/failedFetchEmptyStates.test.jsx` out of `describe` bodies to module scope
  (Vitest warns today, fails in a future major).

### Docs
- Marked the LLM provider handoff and roleplay-coherence documents historical
  (both describe design passes, not today's code).

## [Unreleased] — 2026-11-17

Full-repo maintenance pass. Detail lives in `docs/maintenance/audit-2026-11-17.md`;
this is the summary.

### Fixed
- **Voice presets (`api/routes/world_vault/voices.py`)**: `GET /voices/presets`
  was declared after `GET /voices/{voice_id}` and Starlette matches in
  registration order, so the preset picker's only request answered 404.
- **Statekeeper state (`services/updater_service.py`,
  `services/world_onboarding_service.py`)**: `state_snapshot` is client-writable
  through `PATCH /chats/{id}/state-snapshot`, and `int(world_clock.day)` /
  `dict(snapshot["world_clock"])` raised on a non-numeric or non-object value —
  on every later turn of that chat. All reads go through coercers now.
- **LLM JSON shape (`services/*onboarding*`, `updater_service.py`)**: a model
  answering `"character_skills": "A, B"` where an array was asked for stored one
  CHARACTER per item; greeted the same way for greetings, tags, inventory and
  lorebook keys.
- **Director (`services/decision_service.py`, `decision_schema.py`)**: a
  `{"probability": null}` answer raised `TypeError` out of the cascade; and
  `bool` being an `int` subclass made the deliberate 0.85/0.15 branch dead, so a
  bare `true` gate answer read as certainty.
- **Updates (`world_vault/{characters,scenarios,voices,personas,chats}.py`)**:
  an explicit `null` for a NOT NULL column reached `commit()` and 500'd on four
  resources; chats only stripped two hand-picked columns. One shared guard.
- **`GET /api/jobs` and siblings (`services/job_service.py`)**: four list and
  aggregate reads ran sync SQL on the event loop; they use the offload pool with
  an isolated session, as `get_job` already did.
- **Image persistence (`services/image_processing.py`)**: one undecodable
  payload aborted `build_job_outputs`, losing every other image in the batch.
- **Status codes (`api/routes/{files,prompts,sessions,collections}.py`)**: an
  unknown `directory` no longer 200s as an empty library, a `magic` failure is a
  502, a blank session name is a 422, and the character-collections batch is
  bounded.
- **World integration (`services/world_integration_service.py`)**: a job with
  `metadata: null` raised before the handler's `try` and the consumer dropped the
  event — a paid chained reply lost.
- **Provider delete (`services/provider_service.py`)**: `forget_provider` had no
  caller, so VRAM history and liveness for a deleted provider were retained.
- **Tags (`services/tag_service.py`)**: concurrent adds of one tag 500'd on
  `uq_asset_tag`; the loser now returns the existing row.
- **Workers**: Beam's TTS image was missing `aiofiles`/`requests` (every `/tts`
  call died in `_token_ok` with no error frame), Beam's storage routes 500'd on a
  missing `path`, `?token=` is no longer accepted in a URL, the agent's upload
  publishes atomically with `validate=True`, and Modal's validation sweep is
  bounded.
- **Frontend**: every `error.response.*` read was dead (the app's one error
  class carries `status`/`data`), so 422s could not name a field, the lorebook
  importer always said "Import failed", and one 404 branch contradicted itself.
  `useLLMRuntimeDefaults` no longer resolves fabrications on a cancellation, and
  moving an asset refreshes the gallery date rail.


Full-repo maintenance pass. Detail lives in `docs/maintenance/audit-2026-11-16.md`;
this is the summary.

### Fixed
- **Comic export (`services/comic_exporter.py`)**: `get_job` raises, so the
  "missing job" guard was dead; a deleted panel job aborted the whole chapter.
  The panel wait catches it and the gather is exception-isolated.
- **Job diagnostics (`services/job_service.py`, `api/routes/jobs.py`)**: the
  reserved `diagnostics` block is client-writable, and `int()` on a malformed
  `attempt_count` made every job list a permanent 500. Values are coerced.
- **Statistics (`services/statistics_service.py`)**: groups that clean to one
  label were overwritten instead of summed, so charts stopped totalling; an
  unknown `timeRange` now returns a 400 instead of silently meaning "all time".
- **Queue position (`infrastructure/repositories/job_repo.py`)**: counts only
  rows with `enqueued_at`, matching the claim query; event carriers no longer
  inflate positions.
- **Input bounds (`world_vault/{memories,lorebooks,stories}.py`,
  `collections.py`, `models/crud.py`)**: `ge=1` on the memory limits,
  `require_batch_size` on three unbounded id lists, 404 for an unknown parent.
- **Engines (`services/engines/engine_factory.py`)**: a `TTLCache` expiry dropped
  an engine without closing its client; the TTL is enforced in `get_engine`
  through the idle-aware close path.
- **Embeddings (`services/embedding_service.py`)**: the batch path encoded blank
  text as real text; both paths now return a zero vector.
- **Availability (`services/model_availability_service.py`)**:
  `can_trigger_download` honours `ModelVersion.is_enabled`.
- **Workers**: `/ram-cache/{evict,prewarm}` no longer block the agent's loop;
  `get_file`'s WebP branch enforces the size cap; `/v1/chat/completions` handles
  `llm_launch_failed`; TTS guards its timeout env and removes partial output;
  `ram_manager` resolves a role from the registry's filename; Beam
  `/delete-model` returns a failure status and sweeps artifacts; Beam
  `/download-model` preserves the downloader's retryable/code; Beam validation
  buckets stat errors; the Laya load is locked; list/validate scans and TTS polls
  moved off the loop.
- **Frontend (`pages/Characters.jsx`, `hooks/useJobsRealtime.jsx`,
  `pages/Dashboard.jsx`)**: the avatar blob URL is actually revoked; the session
  view refreshes when an image completes; Clear History reports failure.

### Changed
- The backend suite is host-independent: the 14 failures in the project's own
  container were tests reading the host env / operator config, and are now
  pinned (`4,298 passed, 6 skipped, 0 failed` there).
- Removed provably unused helpers: `_agent_unavailable`,
  `LLMRouter.fallback_chain`, `_registry_download_path`, `relay_bytes`,
  `RamModelManager.touch`, `TaskEvent.to_ndjson`, `_detect_shm_capacity_bytes`.

### Internal
- Batched the per-row queries in the portability panel, lost-artifact sweep,
  idle simulation and model-path iterator.

## [Unreleased] — 2026-11-15

Full-repo maintenance and documentation pass. Detail lives in
`docs/maintenance/audit-2026-11-15.md` and
`docs/.audit/docs-audit-2026-11-15.md`; this is the summary.

### Fixed
- **RAM cache (`remote_agent/ram_manager.py`)**: the rescan registered the alias
  symlink instead of the cached file, so eviction unlinked the link, reported the
  bytes as freed, and left the real copy on disk. Rescan now resolves aliases and
  eviction removes the copy and its aliases.
- **Model reconciliation (`api/routes/models/maintenance.py`,
  `services/in_process_reconciliation.py`, `services/engines/hybrid_engine.py`,
  `services/engines/remote_agent_files.py`)**: one semaphore per request instead
  of one per provider; a failed validation or listing now propagates instead of
  reading as "every model is valid"; a 200 with a non-JSON body is a failure, not
  an installed model.
- **Provider errors (`api/routes/providers/{reconciliation,lifecycle}.py`)**:
  `ProviderError` keeps its 502/`PROVIDER_ERROR` instead of being re-wrapped into
  a 500.
- **Worker lifecycle (`remote_agent/server.py`, `deployables/beam/llm_tts_app.py`,
  `deployables/modal/llm/app.py`, `remote_agent/vram_manager.py`,
  `remote_agent/llama_server.py`)**: TTS timeouts kill the whole process group;
  eviction reports `llama_server_stop_failed` instead of claiming reclaimed VRAM;
  a role whose models are all `enabled: false` reports `disabled` rather than
  500-ing the status poll; the Modal llama launcher escalates terminate → kill.
- **Backend (`api/routes/prompts.py`, `api/routes/models/autopopulate.py`,
  `api/routes/jobs.py`, `services/checkpoint_recommendations.py`,
  `services/provider_deploy.py`)**: `/magic` no longer pins a pooled DB session
  across its 60 s wait; batch autopopulate is size-guarded; a negative job
  `offset` is clamped; checkpoint metadata resolves in one batched query; the
  deploy task is strongly referenced and its vendor CLI child is killed on
  cancel.
- **Frontend (`InstalledTab.jsx`, `RuntimeTab.jsx`, `ProviderCostDashboard.jsx`,
  `SyncTab.jsx`, `FeedCard.jsx`, `store/generatorStore.js`)**: cache
  invalidations point at keys that are read; the cost dashboard keys its jobs
  query; download spinners clear on success; the LoRA update no longer mutates
  the previous Zustand snapshot.
- **Tests**: contract tests that read the checkout now go through
  `tests/repo_paths.py`, so they run inside the container; three router tests
  restore `infrastructure.database.engine`; new
  `tests/test_prompt_magic_session.py`.

### Docs
- 2026-11-14 documentation audit corrections applied across `docs/`, the
  READMEs and `AGENTS.md`; 2026-11-15 pass adds the worker WebSocket protocol,
  a backend service-layer map, and current numbers/pointers.

## [Unreleased] — 2026-11-13

### Fixed
- **Comic Export Lifecycle (`backend_v2/api/routes/world_vault/stories.py`)**:
  - Awaited `JobService.update_job` directly in `_run_export` instead of discarding an unawaited coroutine through `asyncio.to_thread`.
  - Snapshotted `job.id`, `job.metadata_`, and `chapter.chapter_number` before spawning background export, eliminating `DetachedInstanceError` reads on closed request sessions.
- **Cross-Process Worker Registry (`backend_v2/infrastructure/worker_registry.py`)**:
  - Converted `_provider_has_ws_connection` from `async def` to synchronous `def` with parameterized SQL intervals.
  - Caught exceptions on `future.result()` in `_run_notify_listener` to write failed outbox results and prevent listener thread crashes.
  - Added `threading.Event` shutdown flag to stop the notification listener loop cleanly on process termination.
- **Model Metadata Resync (`backend_v2/api/routes/models/maintenance.py`)**:
  - Converted `resync_all` to `async def` so `start_background_task` runs on the active event loop.
  - Added `bg_session.rollback()` on model commit failures in `run_background_resync` to prevent `PendingRollbackError` cascades.
- **Worker WebSocket Lifecycle (`backend_v2/api/routes/worker_ws.py`)**:
  - Resolved pending job futures with `ProviderCallError` on output validation or finalization failure.
  - Moved `register_worker` inside `try...finally` so handshake failures always unregister cleanly.
- **In-Process Engine & Reconciliation Lifecycle (`backend_v2/services/`)**:
  - Replaced dead `token`/`status` TaskEvent checks in `world_onboarding_service.py` with canonical `delta`/`completed` event parsing.
  - Tracked active job IDs on child engines in `HybridRemoteEngine` so `cancel_job` propagates aborts and interrupts to ComfyUI/LLM workers.
  - Isolated thread-scoped database sessions for concurrent status updates in `in_process_reconciliation.py`.
  - Synchronized `_ENGINE_CACHE` writes under lock and cached `GoogleLLMEngine` to avoid connection leaks.
  - Awaited `chat_reply` and `narrator` message persistence before running post-turn memory/director stages in `job_processing.py`.
  - Propagated errors in `BeamLLMEngine.list_models` and `validate_models` instead of swallowing failures as empty volumes.
  - Enforced `serves()` and capability filtering on `preferred_provider_id` in `LoadBalancer`.
  - Awaited cancelled fetcher tasks in `BeamEngine.inference`.
  - Normalized naive and aware timestamps using `as_utc()` in `job_service.py` and `lifecycle.py`.
- **Worker Runtimes & Cloud Deployables (`remote_agent/`, `deployables/`)**:
  - Configured `remote_agent` hybrid mode to allow JIT `llama-server` startup on `:8003`.
  - Tracked `lease_acquired` in `vram_manager.py` and ensured clean lease release and client close on `CancelledError`.
  - Concurred and offloaded model downloads in `deployables/modal/llm/app.py` with correct kwargs and volume commit.
  - Confined paths in `remote_agent` and `deployables/beam` storage operations and mapped invalid paths to HTTP 400.
  - Enforced upload size caps and pipeline artifact cleanup across modal and beam deployables.
- **Frontend Reliability & Lifecycle (`frontend_v2/src/`)**:
  - Passed `createEdge.mutateAsync` to `LinkDialog` in `RelationshipGraph.jsx`, fixing edge creation failures.
  - Handled parameter-reuse failures with error toasts in `Dashboard.jsx`.
  - Added `onError` error toasts across `useWorldVaultSearch`, `useAssetTags`, `useLLMProviderStatus`, `useChats`, `useLorebooks`, and `useFavorites`.
  - Revoked `blob:` preview URLs in `ImageToStory.jsx`, `LLMStudio.jsx`, and `Characters.jsx`.
  - Cleaned up reconnect timers in `websocket.js` and transient feedback/ping timers across components.
  - Cached source image instances and added unmount/error guards in `InpaintCanvas.jsx`.
  - Routed image interrogation through `api.post` in `pngInfoReader.js`.

### Changed
- Deduplicated `llm_config` model listing and pre-fetched agent prompt variants to eliminate N+1 queries.
- Switched `core/workflow_builder.py` and `core/workflow_postprocess.py` session imports from `api.deps` to `infrastructure.deps`.

## [2.1.0] — 2026-11-13

### Fixed
- **Database Migrations (`backend_v2/infrastructure/migrations/steps.py`)**:
  - Restored severed column addition and claim indexing in `_migration_add_jobs_claimed_at` (025).
  - Removed unreachable duplicate DDL statements accidentally spliced inside `_migration_099_world_edges`.
  - Added dialect guard to `_migration_087_asset_seed_bigint` so SQLite environments no longer fail on Postgres-only `ALTER COLUMN TYPE` statements.
- **Event Loop Concurrency (`backend_v2/api/routes/settings.py`)**:
  - Converted synchronous scheduler routes (`run_scheduler_job`, `patch_scheduler_job`) from `async def` to `def`, allowing FastAPI to dispatch them to threadpools without blocking the server event loop.
- **Query Performance (`backend_v2/services/checkpoint_recommendations.py`)**:
  - Appended `.limit(1)` to LoRA model query to enforce bounded query execution.
- **Engine Stream Management (`backend_v2/services/engines/worker_transport_engines.py`)**:
  - Added `finally` cleanup to cancel background fetcher tasks and unregister abort handles on stream termination.
- **Job Service Safety (`backend_v2/services/job_service.py`)**:
  - Guarded against `None` return on concurrent job deletions in `update_job`.
  - Normalized naive and timezone-aware timestamps using `as_utc()` before duration arithmetic.
- **WebSocket Job Cancellation (`backend_v2/api/routes/websocket.py`)**:
  - Allowed cancellation of active jobs running across worker boundaries or claimed via PostgreSQL skip-locked queues.
- **Frontend Lifecycle Hygiene (`frontend_v2/src/`)**:
  - Added unmount cleanups for LLM title generation in `StorySandbox.jsx`.
  - Cleaned up timeouts in `BatchAutopopulateModal.jsx` and `ContextMenu.jsx`.
  - Integrated `AbortController` in `DeployTab.jsx` to abort active deploy streams on navigation.
  - Satisfied `exhaustive-deps` in `InstalledTab.jsx` by including `queryClient`.

### Changed
- Synchronized contract test assertions in `test_app_boot_smoke.py` (updated route count for `/api/v2/models/storage-breakdown`) and `test_job_submission_service.py`.

## [2.0.0] — 2026-11-10

### Added
- Comprehensive library storage analytics and category breakdown in Model Manager.
- Telemetry, sampling speed, and transfer metrics in Gallery lightbox modal.

### Fixed
- Deduplicated `charGen*` prompts into shared constants module.
- Mutation error reporting across `useCollections` and `useJobRecovery`.
