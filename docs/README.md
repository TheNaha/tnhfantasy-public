# TNHFantasy Documentation

## Table of contents

1. [Architecture Overview](architecture.md)
2. [Backend Documentation](backend.md)
3. [Frontend Documentation](frontend.md)
4. [Deployment Guide](deployment.md)
5. [Configuration Reference](config.md) — the `config.json` leaves, their ranges, and which are Settings-writable
6. [Real-time Events](events.md) — `EventType`, rooms, cross-process NOTIFY, and the Socket.IO protocol
7. [API Reference](api.md) (generated from `app.openapi()`)
8. [Provider Architecture](provider-architecture.md) — which tree runs where, and why it is split
9. [Provider-core fork audit (2026-12-06)](provider-core-fork-audit-2026-12-06.md) — the three `provider_core` trees: capability matrix, keep-both verdicts, envelope invariants (decision record, not a guide)
10. [Roleplay Coherence](roleplay-coherence.md) — World Vault ownership and prompt reachability
11. [SillyTavern Card Compatibility](sillytavern-compatibility.md)
12. [LLM Provider Handoff](llm-provider-handoff.md) — llama.cpp design brief
13. [Status and open work](STATUS.md) — a running log; current numbers live in the newest audit
14. [Host scripts](scripts.md) — preflight.sh, deploy.sh, generate_api_docs.py, and the backend maintenance scripts
15. [Audits](.audit/) — documentation audits; [maintenance/](maintenance/) — codebase maintenance audits
16. [Agent project map](.agent/project-map.md) — an internal, commit-pinned map for coding agents (re-verified 2026-11-19; still a map, not a maintained description)
17. [Feature drafts](features/) — earlier planning documents, kept for provenance
18. [Remote Agent](../remote_agent/README.md) — standalone worker runtime for Colab, remote ComfyUI, or a hosted agent
19. [Deployables](../deployables/README.md) — cloud worker source for Modal and Beam providers
20. [Frontend e2e](../frontend_v2/e2e/README.md) — the Playwright suite, its tags and its report
21. [CHANGELOG](../CHANGELOG.md) — maintenance-pass history
22. [OpenSpec](../openspec/) — the published behaviour specs (world vault, chat pipeline, provider system, …)

Not in the list above because it is a one-off security note rather than a
guide: [`rclone-tf-removed.md`](rclone-tf-removed.md) records that
`rclone_tf.py` was deleted for leaking live credentials and must not be
restored.

## Introduction

TNHFantasy is an AI fantasy engine with three pillars — image generation, roleplay chat, and a story sandbox — sharing the World Vault data layer (Characters, Chats, Lorebooks, Stories, Personas, Worlds, Locations, Scenarios, Voices, Memories) in PostgreSQL + pgvector.

The backend is FastAPI + SQLModel with no Alembic (migrations are ordered steps in `infrastructure/migrations/steps.py`). The frontend is React 19 + Vite, bun only, on port 5174. Inference runs in-process via `backend_v2/services/engines/`; cloud workers are deployed only with `scripts/deploy.sh`.

## Conventions that matter

- Backend binds loopback only (`127.0.0.1` / one named address). The API has no authentication.
- Frontend dev port is **5174**, not 5173.
- `docs/api.md` is generated; run `scripts/generate_api_docs.py` after changing a router.
- `.env.example` is the canonical reference for every backend `COMFY_*` variable;
  `.env.example.provider.engines` holds engine credentials and fallbacks (the
  template for per-provider `.env.<provider_id>` files); `.env.example.provider`
  is legacy and read by nothing.
- `openspec/specs/` records the behaviour contracts written when the World Vault
  and the pipelines were built (world-vault, chat-pipeline, director-laya,
  image-generation, story-sandbox, provider-system, agent-variants). They are
  design records, not a status register — `docs/STATUS.md` and the newest audit
  say what is live.

## Keeping these docs true

Some facts are checked by tests; the rest are checked by whoever changes the
code. Know which is which:

| Fact | Enforced by |
|---|---|
| Every route in `docs/api.md` | `tests/test_api_docs_contract.py` (generated block only; run `scripts/generate_api_docs.py` after a router change) |
| Every env var the code reads | `tests/test_env_contracts.py` against `.env.example*` |
| Engine ↔ deployable names | `tests/test_deployable_contract.py` |
| `provider_core` fork semantics | `tests/test_provider_core_parity.py` |
| Every literal/template frontend call site → a live route and verb | `tests/test_frontend_endpoint_paths.py` |
| Every model column exists on the migrated schema | `tests/test_schema_column_drift.py` (needs `PGVECTOR_TEST_URL`) |
| Event vocabulary (frontend mirror) | `frontend_v2/src/test/eventContractInvariants.test.js` |
| Vault query-key shape (incl. the bare-`QUERY_KEYS.X` / `undefined`-segment ban), the aggregate-invalidation keys, and the timeline-spine invalidations | `frontend_v2/src/test/vaultQueryKeyInvariants.test.js`, `frontend_v2/src/hooks/useVaultAggregateInvalidation.test.js`, `frontend_v2/src/components/chat/TimelineSpine.test.jsx` |
| The frontend world-clock formatter mirrors the backend calendar (tick-authoritative) | `frontend_v2/src/utils/worldClock.test.js` |
| Macro chips classify and resolve fixed macros for display; prompt substitution stays server-side | `frontend_v2/src/utils/macroTokens.test.js`; the FE/BE macro-kind sets agree (`tests/test_chat_utils_macros.py`) |
| Living-world presence/travel, timeline merge/time-jump/graph, Story Statekeeper, world anchors, card presence classification, roleplay reset | `tests/test_living_world_service.py`, `tests/test_timeline_merge.py`, `tests/test_story_statekeeper.py`, `tests/test_world_anchors.py`, `tests/test_tavern_cards_enrichment.py`, `tests/test_reset_roleplay_data.py` |
| Guarded browser storage (`safeGetItem`/`safeSetItem`) | `frontend_v2/src/utils/safeStorage.test.js` |
| The model-catalogue invalidator covers both caches | `frontend_v2/src/utils/modelCacheInvalidation.test.js` |
| The gallery aggregate invalidator covers the rail and the three counts | `frontend_v2/src/hooks/useGallery.test.jsx` |
| Request-supplied image paths stay inside `OUTPUT_DIR` and name regular files | `tests/test_upload_path_guards.py`, `tests/test_reverse_vision_path_guard.py` |
| The cross-process NOTIFY relay reconnects after a lost connection | `tests/test_ws_notify_reconnect.py` |
| Startup and live provider resize size the worker pools identically | `tests/test_worker_pool_sizing.py` |
| Worker storage guards: no symlink walk, atomic uploads, empty clip/setup failures, sidecar-aware delete | `tests/test_deployable_error_paths.py` |
| A malformed LLM stream frame is skipped, not fatal | `tests/test_in_process_engines.py` |
| Deleting an output file scrubs the chapter/message/album/session references to it | `tests/test_asset_reference_scrub.py` |
| Calendar FE↔BE parity (the parity test the overhaul deleted and 2026-12-14 restored) | `tests/test_calendar_parity.py` |
| Request-edge numeric bounds (finite samplers, PG-int ranges, BG-6 field bounds) restored after the overhaul dropped them | `tests/test_validation_boundaries_2026_12_13.py` |
| Timeline state contract (`timeline_state` domain gates) | `tests/test_timeline_state_contract.py` |
| RAG overseer + roleplay overhaul backend contracts (spaces, reranker, episodes, transfer/promote) | `tests/test_rag_overseer_contract.py`, `tests/test_roleplay_overhaul_backend.py` |
| The two model-directory allowlists agree, and a custom import cannot name an arbitrary path | `tests/test_model_directory_allowlist.py` |
| A world tick's clock survives the flush, and an onboarding helper's behaviour | `tests/test_world_tick_and_compile.py` |
| Every directory sort builds, and OFFSET paging is a total order | `tests/test_model_repo_v2.py` |
| The six World Vault repositories page identically | `tests/test_vault_repository_pagination.py` |
| A client cannot set an agent's `avatar_path` (arbitrary file read) | `tests/test_agent_profiles.py` |
| A failed statement cannot leave the caller's session pending-rollback | `tests/test_db_recovery.py` |
| The scheduler lock does not fail open or leak its session | `tests/test_scheduler.py` |
| A failed asset-index lookup on a DELETE never reaches the recursive basename glob | `tests/test_files_helpers.py` |
| A preview upstream outage is a 503, not a cached 404 | `tests/test_models_v2_preview_cache.py` |
| A failed query never renders as an empty list (and every exemption is justified) | `frontend_v2/src/test/queryErrorInvariants.test.jsx` |
| Every request-making `queryFn` in `hooks/`+`components/`+`pages/` forwards the React Query `AbortSignal` (two named no-request exemptions; signal-pending table empty) | `frontend_v2/src/test/querySignalInvariants.test.js` |
| The chat stall watchdog is per job, not per hook | `frontend_v2/src/hooks/useChatStreaming.test.js` |
| A gallery `sort=random` page answers 200 on SQLite, and the same seed gives the same order | `tests/test_assets_random_sort.py` |
| Cross-process NOTIFY reuses one connection, and a broken one reconnects | `tests/test_event_notify_reuse.py` |
| A `?type=`-filtered world-vault search issues one query, not eight | `tests/test_world_vault_hub.py` |
| A `null` prompt in job metadata renders as `""` instead of 500ing the queue route | `tests/test_jobs_extended.py` |
| A keyless local LLM endpoint is probed, and a keyless public one is unhealthy | `tests/test_in_process_engines.py`, `tests/test_llm_engine_direct_parity.py` |
| An LLM result normalizes `finish_reason` and `usage` instead of counting SSE chunks | `tests/test_llm_engine_direct_parity.py` |
| LLM role resolution honours the precedence (override > pin > role target > registry primary > fail), ordered fallback targets are stamped and dispatch trusts them | `tests/test_llm_config_resolution.py`, `tests/test_llm_workflow.py`, `tests/test_llm_router.py`, `tests/test_job_submission_service.py` |
| Role targets round-trip through `PUT /llm/role-targets` (incl. the legacy-key migration seed and the `disabled` sentinel), the per-provider models route never invents a placeholder, and routing exposes per-role context budgets | `tests/test_llm_default_provider_pins.py`, `tests/test_llm_provider_models.py`, `tests/test_llm_effective_config.py` |
| The capability registry never gates on unknown (`None` ≠ `False`), user rows win over provider refresh, and provider-less (pin/override) lookups still find the serving provider's row | `tests/test_model_capabilities.py`, `tests/test_llm_effective_config.py` |
| The Director pipeline normalizes (≤12 steps, local-Laya floor), walks in order under its deadline, and fails closed / falls to the heuristic per `on_exhausted` | `tests/test_decision_pipeline.py`, `frontend_v2/src/components/llm/DecisionPipelineEditor.test.jsx` |
| Story prose/beat drift rebases to the visible prose, beatless prose seeds as a narrator beat, and an empty `story_continue` completion fails the job | `tests/test_story_prose_authorship.py` |
| Chat create/PATCH promotes the first roster entry to primary, failed sends leave no orphan message, and triage is time-bounded | `tests/test_world_vault_routes.py` |
| A silent active job is reaped as `stalled` (600s `updated_at` silence), distinct from runtime-cap expiry | `tests/test_job_diagnostics.py` |
| A timed-out provider probe degrades to a fallback status card, never a frozen list | `tests/test_provider_status_service.py` |
| Job elapsed times ignore client clock skew (server `Date`-header anchor, resync threshold, local-clock fallback) | `frontend_v2/src/api/clientClock.test.js` |

Everything else — the prose in `docs/`, `AGENTS.md`, the READMEs — is **not**
enforced. So:

- Cite paths and symbols, not line numbers; line numbers drift on every
  refactor and a wrong one reads like a verified claim.
- Change a route, config leaf, script flag, provider type or service name? Grep
  the docs for the old name before you finish.
- `docs/.audit/` and `docs/maintenance/` are dated records of what was verified
  in a given pass. Read the newest one for current findings; never treat an
  older one as a description of today's code.
- `docs/STATUS.md` is a running log. Its header says which parts are current and
  which are historical.
