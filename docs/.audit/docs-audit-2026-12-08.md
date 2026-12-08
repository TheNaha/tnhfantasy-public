# Documentation audit — 2026-12-08

Baseline: `16adb6c8` (master; the 2026-12-07 dogfood reliability pass
`451c56a2`, roleplay illustrations `9dd5e6d8`, card fidelity `16adb6c8`,
on top of the 12-07 LLM control-plane series). Previous documentation
passes: `docs/.audit/docs-audit-2026-12-07.md` (baseline `7e773d28`,
cherry-picked into this branch as `f050dcbf` and re-verified here) and
`docs/.audit/docs-audit-2026-12-06.md`.

**The main checkout is dirty with another session's uncommitted WIP**
(crossover routes + `timeline_service.py` + workspace frontend files,
including a modified generated block in `docs/api.md`). This pass
documents committed HEAD (`16adb6c8`) from a clean worktree on branch
`docs-audit-2026-12-08`, stages explicit paths only, and does not touch
that WIP — same discipline as 12-06 §4.9 / 12-07.

Scope: whole repo. Method: re-verify the cherry-picked 12-07 pass against
current HEAD (it predates three commits), then audit the delta
`7e773d28..16adb6c8` (dogfood reliability, roleplay illustrations, card
fidelity) claim by claim. Every finding below was verified against the
code in this worktree, not the commit messages alone. No source, config
or test file was changed.

## 0. Verification (measured here)

| Check | Result |
|---|---|
| `python3 scripts/generate_api_docs.py` | **306 paths / 395 operations, no generated-block diff** — `docs/api.md`'s generated block matches the live routers at HEAD (the working-tree WIP's "308 paths / 398 operations" is uncommitted crossover routes, §4.7) |
| Backend `pytest -q -n 2` (host `python3`, clean worktree at HEAD) | **4,660 passed, 14 failed, 7 skipped** (335 s; 4,681 collected) — failures are §4.1, all stale tests against the dogfood/card changes, not production defects |
| Frontend `bunx vitest run` (clean HEAD worktree; `bun run test` script's `node_modules/.bin` shim is absent in a fresh worktree — `bun install` there trips the enforce-bun preinstall guard, so the suite was run via `bunx vitest run` after install) | **2,195 passed / 258 files** (244 s) |
| Contract set (`test_api_docs_contract`, `test_env_contracts`, `test_deployable_contract`, `test_provider_core_parity`, `test_frontend_endpoint_paths`) | **68 passed, 1 skipped** |
| Project `.md` links | 96 files, **0 broken** (after this pass's edits) |

Pgvector-gated skips apply as usual (7). The `tnhfantasy-*`
containers are not running on this host, so every `docker exec` command
in the docs is unverified here, as in prior passes.

## 1. Stale or Incorrect

1. **`ai.maxContextTokens` range 1024–32768 → 1024–2000000**
   (`docs/config.md:142`). `config.py:1003` validate
   `minimum=1024, maximum=2000000`; per-chat `max_context_tokens`
   1024–2000000 (`chats.py:1139`); LLM Studio input `max="2000000"`.
   → Fix the range cell; note the per-chat ceiling in `docs/api.md`
   Input bounds / chats section.
2. **`docs/backend.md` "Per-model context budgeting" arithmetic is
   superseded.** It says `default_context_budget` subtracts
   `CONTEXT_OUTPUT_HEADROOM` (2048) from the registry `ctx`, that an
   unregistered model gets `DEFAULT_MAX_TOKENS` (4096), and that both
   chat and story paths use `resolve_context_tokens` global values.
   Since `451c56a2`: with a session it delegates to
   `llm_config.effective_limits` (precedence entity > provider explicit
   > known capability window > global `ai.*` > 4096, clamped to leave
   ≥1024 prompt tokens; output precedence entity > provider > model
   cap > registry role sampler — registry models only — > global >
   kind default), and `chat_utils.resolve_context_tokens` takes the
   `effective_limits` path when a session is passed. `history_row_limit`
   (200 rows ≤32768 budget, else 5000; `prune_context` stays the token
   enforcer) is also undocumented. → Rewrite the section (§2.1).
3. **Submission precedence in `docs/backend.md` is inverted.** "the
   control plane outranks a caller's `preferred_provider_id`" — since
   `451c56a2`, a provider stamped into job metadata by the workflow
   builder (entity pin) wins and the role re-resolution is skipped
   (`job_submission_service.py:97-100`). Submission also now validates
   known capabilities (known-`False` → 400; unknown → debug log only)
   and sanitizes the fallback-target list before a job row exists.
   → Rewrite the paragraph (§2.3). Same inversion in `docs/api.md`'s
   Generation note ("the control plane outranks a caller-supplied
   `preferred_provider_id`").
4. **"Every explicit pin collapses to exactly `[model]`" is false.**
   `resolve_llm_target` now carries ordered `fallbacks`
   (sources `override|pin|role_target|registry`, plus `fallback`
   entries); `resolve_fallback_chain` returns the ordered targets for
   non-registry resolutions; `llm_workflow` stamps
   `_llm_fallback_targets` + metadata `llm_target_index` /
   `llm_fallback_targets`. `docs/backend.md:258` and
   `docs/api.md:437-450` still describe the pin-only model. → Rewrite
   both (§2.2, §2.3).
5. **Director cascade prose describes the pre-`451c56a2` fixed tiers.**
   The cascade is now a stored, ordered pipeline
   (`GET/PUT /llm/decision-pipeline`): step kinds `remote_laya`,
   `modal_laya`, `beam_laya`, `local_laya`, `generative_json`,
   `remote_decisions`; natural default order per legacy target
   (`disabled` → no steps + `on_exhausted: heuristic`; `same_as_util`
   → single `generative_json`; else remote/modal/beam Laya 15s →
   `generative_json` util 30s → `local_laya` floored at 150s), ≤12
   steps, overall deadline (default 240s), `on_exhausted: fail|heuristic`
   as data. The heuristic stamps `engine_used="heuristic"`, **not**
   `"disabled"` as `docs/backend.md` claims. `provider-architecture.md`'s
   Tier-3 paragraph (rewritten by the 12-07 pass) needs the stored-pipeline
   framing. → Rewrite (§2.4).
6. **`GET /llm/runtime-defaults` contract changed** (`docs/api.md:490-495`).
   Base keys are now the raw global `ai.*` values (nullable — no
   `or 2048`/`or 1.0` fallbacks); the model-aware answers moved to
   `effective_max_context_tokens`, `effective_max_output_tokens`,
   `effective_temperature`, `effective_top_p` from
   `effective_limits(session, "rp")`. There is **no** server-side
   `degraded` key — `degraded` is derived client-side in
   `useLLMProviderStatus`. → Rewrite the bullet (§2.5).
7. **`GET /llm/providers/{id}/models` is no longer `[{id, name}]` with
   `[]` on failure.** Items now carry capability fields
   (`context_window`, `max_output_tokens`, `supports_*`, modalities,
   `pricing`, `capability_source`, `capability_fetched_at`); a live
   listing upserts capability rows; a failed/empty listing serves
   cached rows; `?refresh=false` answers from the registry only.
   `docs/api.md`'s bullet ("a failed listing answers `[]`") is wrong
   for the cached case — the 12-07 text needs correcting, not just
   extending. → §2.5.
8. **`docs/api.md` illustrate bullet inverted for prompt-less calls**
   (`docs/api.md:340`). Non-empty `image_prompt` → direct image job
   (`job_id` is the image job). Omitted/empty → scene-prompt
   (`chat_scene_illustrate` / Illustrator) LLM job (`job_id` is the LLM
   job; the image job is chained at completion). A second illustration
   for the same chat+branch while one is in flight is refused **400**
   `VALIDATION_ERROR` "An illustration is already in progress for this
   chat". The 12-07-era "queues an image-generation task" description
   covers only the explicit path. → §2.6.
9. **Export-format grouping stale** (`docs/api.md:421`;
   `docs/sillytavern-compatibility.md:79-87`). `default` now pins the
   ccv3 chunk to canonical V3 (`CARD_SPEC_V3`) like `v3`; filename
   suffix `_v3.png` for everything except explicit `v2`; the legacy
   `chara` chunk is still written. `v2` keeps the character's own spec
   string in ccv3. → Regroup (§2.7).
10. **`data.tags` is a mapped column, not residual**
    (`docs/sillytavern-compatibility.md` buckets table). New
    `Character.tags` column (migration `120_character_tags`, backfill
    from `card_metadata.data.tags`); import maps `data.tags` → `tags`
    (never `visual_tags`), export writes the column back (residual
    copy only as fallback). Precision: "vault search includes tags"
    holds only for the Characters-page local filter — backend unified
    search still matches characters on name/description only. → §2.7.
11. **Fonts**: `docs/frontend.md` "Self-hosted fonts" still names
    `@fontsource-variable/inter`; the sans face is now Instrument Sans
    (`9dd5e6d8`). Fraunces/JetBrains Mono unchanged. → §2.8.
12. **"This is the only routing write"** (`docs/api.md` role-targets
    bullet, from the 12-07 pass) is now false twice over:
    `PUT /llm/decision-pipeline` and `PUT/DELETE /llm/model-capabilities`
    are also writes. → §2.5.
13. **Route/count citations from the cherry-picked 12-07 pass**
    (304 paths / 391 operations at `7e773d28`; AGENTS.md/STATUS.md counts
    4,621/7-failed, 2,187/257) are superseded by HEAD's 306/395 and
    today's measurements. → §7 pointers.

## 2. Missing Coverage

1. **The persisted model-capability registry** (`services/model_capabilities.py`,
   `llm_model_capabilities` table, migration 118): `None` means unknown
   and never gates a request — only a known `False` may; hand-entered
   `source="user"` rows are authoritative over provider refreshes;
   lookup order provider row → provider-agnostic `""` row →
   **model-only match under any provider** (exists because
   override/pin targets resolve with `provider_id=None`, so their
   capability row was unreachable and limits fell back to 1024/32768 —
   every `story_continue` job) → registry synthesis persisted via
   savepoint. `seed_registry_capabilities` has no production caller
   (tests only) — write-through on lookup does the persisting.
   → New subsection in `docs/backend.md` (§2.1).
2. **Ordered entity pins**: `chats`/`stories` gain `llm_provider_id` +
   `llm_fallback_targets` (≤5, deduped by pair, validated 400);
   `_pin_target` in `llm_config.py` resolves provider pins
   (`default_rp_model`/`default_util_model` for every type,
   `model`/`default_model` for direct types only) above `active_*`
   (`same_as_rp`/`same_as_util` aliased), `active_decisions` outranking
   the provider pin so a rules-only Director stays rules-only;
   first `role_targets` write migrates legacy keys and drops them.
   → `docs/api.md` LLM Config + chats/stories field lists; ctl-plane
   paragraph in `docs/backend.md` (§2.2).
3. **Submission-time validation/sanitization**: stamped
   `preferred_provider_id` wins over role re-resolution;
   `_validate_capabilities` (known-False → 400 `VALIDATION_ERROR` before
   a job row; unknown → `llm_capability_unknown` debug only);
   `_sanitize_fallback_targets` drops targets whose provider is
   missing/disabled, cannot serve the model, or is capability-False
   for a needed feature, rewriting `workflow["_llm_fallback_targets"]`
   + metadata (`llm_fallback_provider_invalid` /
   `_model_unserved` / `_capability_unsupported` warnings).
   → `docs/backend.md` + `docs/api.md` Generation note (§2.3).
4. **Cross-provider fallback advancement**: same-provider model
   advance in `provider_client` (`llm_model_fallback_advanced`) is
   only half the mechanism. `job_runner.next_fallback_action` advances
   only to a **different** provider (same-provider advance would
   double-bill); `_advance_cross_provider` stamps a `phase:
   "stream_reset"` progress event and `llm_model_fallback` log,
   rewrites workflow model + `llm_target_index`, releases the slot.
   Frontend clears the bubble and re-arms the stall timer on
   `stream_reset`. → `docs/backend.md` + one line in `docs/events.md`.
5. **New/changed LLM routes need prose**: `GET/PUT /llm/decision-pipeline`
   (shape `{steps:[{kind,provider_id,model_id,target,path,enabled,
   timeout_seconds}], on_exhausted, deadline_seconds}`; each step's
   provider validated); `PUT/DELETE /llm/model-capabilities`
   (hand-entered override wins over refresh; DELETE 404 when absent,
   refresh may recreate); `_routing_payload` gained per-role
   `resolved.fallbacks`, `fallbacks`, `capability` (minus
   `raw`/`pricing`), `effective`, and top-level `decision_pipeline`.
   → `docs/api.md` LLM Config bullets (§2.5).
6. **Chat send resilience** (`docs/api.md:334` + `docs/backend.md`
   Director paragraph): triage bounded at 20s
   (`TRIAGE_TIMEOUT_SECONDS`; `triage_timeout` warning — the local-Laya
   thread cannot be cancelled, so this bounds the wait, not the work);
   actor-resolution failure → character-actor fallback
   (`send_actor_resolve_failed`); context-build failure → fallback
   context; submit failure or client disconnect deletes the
   just-committed user message (`_delete_message_sync`) — no orphan.
   Primary-character promotion (`_promote_primary_if_missing`): on
   create and on PATCH, the first roster entry becomes `character_id`
   when primary is missing, including the standalone-clear case.
   Chat-create world inheritance: no requested `world_id` → inherit
   the primary character's world. `director_mode` is now a column
   (`steered|wild|manual`, default `steered`, migration 119), validated
   and mirrored into `state_snapshot`. → §2.6.
7. **Story prose/beat integrity**: visible prose wins over beats —
   `_rebase_drifted_prose` rebuilds rows as one narrator beat
   (`chapter_prose_beats_drifted_rebased`); absorb of a non-foldable
   edit rebases instead of keeping stale beats; append/alternate stamp
   rebase drift first, and a beatless hand-written prose is seeded as
   a **narrator** beat (a user seed would render as a blockquote);
   select-alternate is refused (no write) while drifted; continuation
   appends a user-terminal cue when the last turn isn't the user;
   prior-chapter window `PRIOR_CHAPTER_LIMIT = 50` with token-budget
   selection; an empty `story_continue` completion raises
   (`story_continue_empty_completion`) so the job FAILS retryably
   instead of COMPLETED-with-no-beat (event-bus replay with
   `session=None` stays a no-op). NB the commit message's "Memory
   field persisted" was already true before `451c56a2` (field +
   `allowed` entry pre-existed) — no doc change for `memory`.
   → `docs/api.md` stories prose (§2.6).
8. **Job watchdogs**: (a) inactivity sweep — active-status rows whose
   `updated_at` is silent >600s (`JOB_INACTIVITY_TIMEOUT_SECONDS`) fail
   with `failure_kind: "stalled"` + `STALLED_JOB_ERROR`, distinct from
   runtime-cap `failure_kind: "stale"`; `POST_PROCESSING` excluded from
   both rules. (b) worker-loop bound — `_processor` wrapped in
   `asyncio.wait_for` at the max claimed task-type timeout (default
   3600, `worker_processor_timeout_unreadable` on unreadable config);
   on timeout logs `worker_job_timeout` and proceeds to claim release.
   (c) provider status — 10s per probe group
   (`PROVIDER_STATUS_TIMEOUT_SECONDS`), 30s per record; timeout →
   `build_provider_status_card_fallback` ("Provider status timed out
   after 10s"); lifecycle timeout degrades to `lifecycle=None`.
   → `docs/backend.md` jobs + provider-status sections (§2.3).
9. **Frontend LLM surface additions**: `DecisionPipelineEditor.jsx`
   (step reorder/enable/timeout, on-exhaustion + deadline controls) and
   `FallbackTargetsEditor.jsx` (ordered ≤5, provider + `ModelPicker`)
   in LLM Studio decisions card, `ChatContextPanel`, `StoryContextPanel`;
   `ModelPicker` labels append a capability suffix; ProviderModal
   persists sampler keys only when user-touched
   (`_explicit_sampler_keys`; `provider_sampler_defaults` honours only
   marked keys); `useSetDecisionPipeline` is a second routing write;
   `useLLMProviderStatus` returns `degraded` on runtime-defaults error
   (fabricated fallback values flagged, AI save disabled in LLM Studio —
   never presented as resolved policy); `EffectiveRuntimePanel` gained
   Context/Output/Caps-chips/Fallback-chain columns. The "model pin
   only — provider is the rp role target" caption is now false for
   chats/stories carrying a provider pin. → `docs/frontend.md`,
   `frontend_v2/STATE_MANAGEMENT.md` (§2.8).
10. **Frontend realtime/picker behaviour**: reconnect/refocus refresh
    (`refreshServerState`) now also invalidates provider page keys +
    `['llm','runtime-defaults']` + `['llm','routing']` (mounted-only);
    provider loading split — `isLoading` = providers query only,
    `isLoadBalancerLoading` separate (currently no JSX consumer — flag,
    don't delete) and Layout pill states (loading "Checking
    providers…" / error "Providers unavailable" / counts);
    `useModelDirectories.errorsByKey` → picker `modelsError` (error
    shown only when the list is empty); chat stall watchdog armed on
    POST-seeded placeholders (send/regenerate/impersonate/swipe),
    cleared on terminal `JOB_UPDATED`, re-armed on `stream_reset`;
    client timeouts 120s (send) / 300s (director evaluate);
    `useUpdateChatStateSnapshot` optimistic merge + rollback.
    → `docs/frontend.md`, `frontend_v2/STATE_MANAGEMENT.md` (§2.8).
11. **Card fidelity surface**: migration 120 tags column (§1.10);
    plain-import deterministic enrichment fills only empty
    `visual_tags` (real appearance terms only — the neutral
    `["character portrait"]` fallback is not written) /
    `default_location` (plausibility-gated) / `default_time`; LLM/vision
    tiers remain World Architect-only; world-bible cards flagged
    (`looks_like_world` warning + top-level key; ≥1500-char description
    + world markers/headings rule; import still succeeds; UI offers
    World Architect); `group_only_greetings` accepted alongside
    `group_greetings`/`group_greeting`, exported under
    `group_greetings`; narration-only `mes_example` blocks survive as
    one assistant message (unlabelled lines inside a labelled block are
    still skipped); inert-field split — `insertion_order` *behaves
    differently* (never written to `depth`), `position`/`priority`/
    `use_regex`/`group` ignored, `id` preserved on export only.
    → `docs/sillytavern-compatibility.md` + `docs/api.md` (§2.7).
12. **Migrations 118/119/120 inventory** and the two new app redirects
    (`/stories` → `/story`, `/stories/:storyId` → `/story/:storyId`,
    `/world` → `/worlds`). → `docs/backend.md` migrations paragraph;
    `docs/frontend.md` routes inventory (§2.3, §2.8).

## 3. Structural Problems

None requiring reorganisation. The 12-07 pass already placed the fork
audit in the TOC and the guard table; this pass only extends them.

## 4. Found While Documenting (code, not fixed)

1. **Backend suite is red at HEAD — 14 failures, all stale tests against
   the dogfood/card changes; no production defect found** (4,660 passed /
   7 skipped, 4,681 collected). Root causes, each reproduced individually:
   - `test_orchestrator_service.py` (4): `fake_build_llm_workflow` lacks the
     `session` kwarg the production follow-up call passes (`925abd0f`).
   - `test_chat_pipeline_execution.py::TestDirectorGenerativeFallback` (2):
     patches `services.llm_config.model_for_kind`, removed in `784611cd`
     (now `resolve_llm_target`).
   - `test_app_boot_smoke.py` (1): asserts 303 paths; HEAD is 306/395.
   - `test_director_and_updater.py` (1): asserts the disabled target stamps
     `model_id == "disabled"`; the stored pipeline stamps `"heuristic"`.
   - `test_decision_pipeline.py` (1): expects a 60s clamp; `local_laya` is
     now floored at 150s.
   - `test_settings_exposure.py` (1): sends `maxContextTokens: 65536` as
     out-of-range junk; the ceiling is now 2,000,000, so it is accepted.
   - `test_llm_default_provider_pins.py` (1): persisted `role_targets`
     entries now carry `"fallbacks": []`.
   - `test_world_vault_audit_2026_09_29b.py` (1): expects the global
     32000 budget; `effective_limits` resolves 30720 for the fixture model.
   - `test_world_vault_images.py` (2): continuation budget assertion moved
     with `effective_limits`; `test_add_beat_assigns_ids_and_parent`
     expects 2 beats/no parent — the drift rebase now seeds + appends
     (3 beats, parent set).
   Fix belongs to a code pass: update the fakes/patch targets/counts and
   the superseded expectations.
2. **`seed_registry_capabilities` has no production caller** (tests
   only). Harmless — `get_model_capability` persists registry rows on
   lookup via savepoint — but the seeding helper is dead weight a
   future pass may delete with its test.
3. **`_REBUILT_DATA_KEYS` comment stale** (`character_cards.py:129-130`):
   says the residual `data.tags` copy "must win"; since migration 120
   the column wins and the residual is only a fallback. Code comment,
   left alone.
4. **`isLoadBalancerLoading` has no JSX consumer** (hook-only). Flagged
   in `docs/frontend.md` as-is; consolidation is a code decision.
5. **12-07 §4.3 carried**: `llm_workflow` swallows a resolver failure
   to a role-only stamp with no log naming the failure (submission
   re-resolves and validates regardless). Still true at HEAD (the
   `except Exception: pass` around the session branch) — unchanged.
6. **Carried, unchanged (verified still true at HEAD)**: `DIRECTOR_TIER3_SCHEMA`
   has no caller (`decision_schema.py:216`, defined only);
   `response_format` honoured by the OpenAI-compat and Google
   transports, dropped by `ModalLlamaCPPEngine` and the `external_worker`
   runtime (docs already say so, `docs/backend.md` Structured output);
   `remote_agent/provider_core/utils.py::get_safe_path` docstring says
   "resolved absolute path" but returns the *logical* path after realpath
   containment (code comment at the return says so);
   leftover `"QwenTTSVoiceClone"` in `hybrid_engine.py`'s `tts_node_types`;
   stale `downloads.auto_remove_delay` comment in `Settings.jsx`;
   `llm_trace` write-only; `/metrics` collectors registered with the ten
   recording methods deleted; `comics/comics` output-path duplication and
   `reader.html` data-URI size; `useModelDirectories` 40-page (20,000-row)
   ceiling; failed newest-gallery refresh is only a `console.warn`;
   project-map unmaintained (still describes the removed compat wrappers —
   12-07 §4.2). The dated `docs/roleplay-coherence.md` (2026-09 record)
   still quotes the old 1024–32768 range — historical text, deliberately
   left as-is.
   Closed since 12-07 (do not re-flag): nothing new verified closed
   beyond the 12-07 list.
7. **Uncommitted WIP in the main checkout is not HEAD**: crossover
   routes (`GET/POST /worlds/{id}/crossovers`,
   `DELETE .../crossovers/{edge_id}`), `timeline_service.py`,
   `crossoverGate.js`, `worldScope.js`, and a regenerated `docs/api.md`
   block claiming 308 paths / 398 operations. None of it is documented
   here — when that work commits, the next docs pass regenerates
   `docs/api.md` and documents the crossover contract then. The
   generated block in this pass stays at HEAD's 306/395.

## 5. Plan

| File | Action | Why |
|---|---|---|
| `docs/.audit/docs-audit-2026-12-08.md` | create | this record |
| `CHANGELOG.md` | edit | 2026-12-08 section |
| `docs/api.md` | edit (prose only) | §1.1–1.9, §2.2, §2.5–2.7, §2.11: pins/fallbacks, decision-pipeline + model-capabilities bullets, runtime-defaults/provider-models corrections, chats/stories fields, illustrate contract, send resilience, story prose integrity, export regrouping, tags/world-bible import keys |
| `docs/backend.md` | edit | §1.2–1.5, §2.1–2.4, §2.6, §2.8: effective_limits rewrite + capability registry, ordered targets + cross-provider fallback, submission validation/sanitization, stored Director pipeline, watchdogs, migrations 118–120 inventory, warm-target note |
| `docs/config.md` | edit | `maxContextTokens` range (§1.1) |
| `docs/events.md` | edit | `stream_reset` phase on `JOB_PROGRESS` |
| `docs/frontend.md` | edit | §2.9–2.10, §1.11: editors, degraded runtime-defaults, provider loading split + pill states, stall watchdog arming, errorsByKey, fonts, redirects |
| `frontend_v2/STATE_MANAGEMENT.md` | edit | reconnect invalidation keys, degraded derivation, errorsByKey flow, snapshot optimistic pattern |
| `docs/provider-architecture.md` | edit | Tier-3 paragraph → stored pipeline |
| `docs/sillytavern-compatibility.md` | edit | §1.9–1.10, §2.11: tags column, V3 pinning, inert split, enrichment, world-bible flag, greetings spellings, mes_example |
| `docs/README.md` | edit | guard rows (§2 items with suites) |
| `docs/STATUS.md`, `AGENTS.md` | edit | pointers + measured counts (§7) |
| `docs/api.md` generated block | none | 306 paths / 395 ops, no diff |

## 6. Progress

- [x] Audit (this file)
- [x] `docs/api.md`, `docs/backend.md`, `docs/config.md`, `docs/events.md`
- [x] `docs/frontend.md`, `frontend_v2/STATE_MANAGEMENT.md`
- [x] `docs/provider-architecture.md`, `docs/sillytavern-compatibility.md`
- [x] `docs/README.md`, `docs/STATUS.md`, `AGENTS.md`, `CHANGELOG.md`
- [x] Re-run generator, contract tests, link check; commit on a local branch and merge to master (no push)

## 7. Result

All planned edits applied. Documentation only — no source, config or test
file was changed.

| Check | Result |
|---|---|
| `generate_api_docs.py` | 306 paths / 395 operations, **no generated-block diff** (prose-only edits; the diff is prose lines only) |
| Contract set (api_docs, env, deployable, provider_core, frontend paths) | **68 passed, 1 skipped** |
| Project `.md` links | 96 files, **0 broken** |
| Backend full suite | 4,660 passed / 14 failed / 7 skipped at HEAD (clean worktree; §0, §4.1) |
| Frontend `bunx vitest run` | 2,195 passed / 258 files (clean worktree; §0) |
| `ruff check .` | not re-run — no source touched |

### Flagged for a decision, not fixed

§4.1: the backend suite is red at HEAD (14 stale-test failures against
the dogfood/card changes — fake signature, removed `model_for_kind`,
un-bumped 303 route count, 65536-now-valid payload, superseded
budget/clamp/beat-count expectations). §4.2–4.6: callerless
`seed_registry_capabilities`, stale `_REBUILT_DATA_KEYS` comment,
consumerless `isLoadBalancerLoading`, the silent resolver-failure stamp
in `llm_workflow`, and the carried drifts.
