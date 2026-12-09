# Documentation audit — 2026-12-09

Branch `maint-pass-2026-12-09`. Baseline: `16adb6c8` (2026-12-08 docs pass)
through `7ad0a39d` (maint 2026-12-09 P6, landed mid-audit). Method: four
read-only investigators (backend, frontend, config/scripts, providers)
plus direct verification reads and live probes by the documenting agent.
Only documentation and doc comments were changed; no source, config or
test files were touched.

The delta since `16adb6c8` is large: timelines/living-worlds
(`187b40ef`, `0b27d8e0`, `68093f36`, `4621357d`), the 2026-12-07/08
dogfood+card fixes, and maint P1–P5 (`52ba4d44`, `fe308987`, `199f461b`,
`a7bb7168`, `c36a1547`). The 12-08 audit's 14 stale-test failures are
fixed at HEAD (suite green, §5).

## 1. Stale or Incorrect

| # | Location | Claim → Truth | Evidence |
|---|---|---|---|
| S1 | `docs/config.md` `ai.maxContextTokens` row | 1024–2000000 → **1024–32768** (default 4096 unchanged). `30a22332` reversed the ceiling after the 12-08 pass. | `config.py` `_check_range(..., maximum=32768)`; settings schema agrees. Per-chat bound is still 2000000 — flagged in §4. |
| S2 | `.env.example` `COMFY_UVICORN_RELOAD` comment | "default is enabled" → container/tests default **off** (`${COMFY_UVICORN_RELOAD:-0}`), compose base pins `0`, dev pins `1`; `setup_jules.sh` is the on-by-default path. | `backend_v2/Dockerfile`, `docker-compose.yml`, `docker-compose.dev.yml` |
| S3 | `docs/STATUS.md` header + "Where things live" table | Newest maintenance audit → `audit-2026-12-09.md` (was 12-06). | File exists in `docs/maintenance/`. |
| S4 | `AGENTS.md` Docs pointers | Code-audit pointer → `audit-2026-12-09.md` with measured counts; 12-08 docs-audit counts kept as prior pass. | §5 measurements here. |
| S5 | `docs/backend.md` migrations tail | Stopped at 120 → appended 121–128. | `infrastructure/migrations/steps.py` tail. |
| S6 | `docs/backend.md` structured-output paragraph | "ModalLlamaCPPEngine and the external_worker runtime ignore `response_format`" → also dropped by **Anthropic** and **Beam LLM**; **Remote honours it** (inherits the OpenAI-compat sender; the agent proxies the body verbatim). | `llm_engine.py` (OpenAI-compat `:688`, Google `:1960`; Anthropic class has no `response_format` read); `worker_transport_engines.py` (`RemoteLLMEngine` subclass `:563`, Beam `_payload` whitelist `:144`); `remote_agent/server.py` proxy. |
| S7 | `docs/architecture.md` explicit-null bullet | Four-resource 422 list → most World Vault update models (`update_guards.py`); chats stay "leave alone". | `reject_explicit_null` call sites across characters/locations/lorebooks/memories/personas/scenarios/stories/voices/worlds. |
| S8 | `frontend_v2/STATE_MANAGEMENT.md` §5 | "`QUERY_KEYS.CHATS` (prefix match)" shorthand → `buildQueryKey(QUERY_KEYS.CHATS)`; bare keys match nothing and are now test-banned. Same shorthand at the lorebook-entry bullet. | `constants/queryKeys.js`; `vaultQueryKeyInvariants.test.js` bare-key ban (C-9). |
| S9 | `docs/sillytavern-compatibility.md` "Cannot carry" | "world membership and its locations" → a card cannot **name/join an existing** world, but import **mints/homes** one (bundle import adopts the bundle world over a bucket/sole-member world); locations still cannot be carried. | `characters.py` `_resolve_import_world`, `link_to_world`; `9b44931c`. |
| S10 | `openspec/specs/director-laya/spec.md` | Four-tier cascade, "Director never fails" → stored ordered pipeline (kinds, ≤12 steps, deadline), fail-closed per `on_exhausted`. | `decision_service.py` `get_decision_pipeline`; `docs/provider-architecture.md`. |
| S11 | `openspec/specs/provider-system/spec.md` health gating | "healthy only when status is healthy" / dispatch "only healthy" → eligible iff `ready` or status `healthy|ok`; `cold` (ready, 0 runners) is eligible. | `load_balancer.py` ready/status predicate. |
| S12 | `docs/llm-provider-handoff.md` §3/§5 | Mistral picks + "rp entry is a placeholder" → superseded: rp/util both resolve to Artemis-31B Q4_K_M (shared-model experiment). | `backend_v2/modal_llm/models.json` roles. Historical brief otherwise; header kept. |
| S13 | `docker-compose.dev.yml` comment | Says base default `${COMFY_BACKEND_BIND:-100.150.0.4}` → base file's default is `10.10.0.1`. **Comment-only fix applied** (no publish change). | `docker-compose.yml` backend publishes. Not a doc file but a wrong literal in a comment; recorded here. |
| S14 | `docs/backend.md` + `docs/frontend.md` (P5, `c36a1547`) | Maintenance P5 already corrected the Tier-3 deletion note and the `isLoadBalancerLoading` sentence — verified accurate at HEAD, no edit needed. | `git show c36a1547`. |

## 2. Missing Coverage

| # | Location | What's missing | Fix |
|---|---|---|---|
| M1 | `docs/backend.md` (no Timelines section) | Append-only timelines: HEAD-only rewind (snapshot restore, SYSTEM marker, never deletes), fork mints new Chat/Story+Timeline, send-from-rewound auto-forks; tick-authoritative clocks (`resolve_calendar` bands, `world_clock.tick` truth, phase derives from tick); manual world tick + silent phase-crossing tick both append sealed `world_tick` commits; tick never appends over a rewound HEAD; savepoint guard on tick append. | New subsection after "Data storage strategy" (or adjacent), plus `timeline_service` in the service map. |
| M2 | `docs/api.md` §Timeline | First-class spine reads have no prose: `GET /chats/{id}/timeline`, `GET /stories/{id}/timeline` (payload incl. `total_commits`/`truncated`), `POST /timelines/{id}/rewind`, `POST /stories/{id}/branches`; spine cap = newest 500 (`SPINE_COMMIT_LIMIT`). | Sibling subsection "Timelines (first-class timelines)". |
| M3 | `docs/api.md` §Worlds | `calendar` field (+ `tick_phases` 400 rule), bucket world undeletable (400), four crossover routes (grant/list/revoke, `POST /crossovers/timeline` deterministic genesis; bad kind/same world → 422, no grant → 400). | Bullets under Worlds. |
| M4 | `docs/api.md` §Jobs retry bullet | Atomic claim: concurrent retries converge on one job; loser receives winner's `new_job_id`; claim+copy commit together (P5); only FAILED (400 otherwise). | Expand bullet (keep one line if the section style demands). |
| M5 | `docs/api.md` §Scenarios | `group_id` on create; primary-with-group demotes siblings on create and update (B-22 fix). | One bullet. |
| M6 | `docs/architecture.md` Data layer | Branches sentence incomplete post-`0b27d8e0`; membership mandatory (bucket, migrations 121/122); crossover grants are `WorldEdge(relation="crossover")` + ungranted-reference gate. | Rewrite the two sentences. |
| M7 | `docs/frontend.md` + `STATE_MANAGEMENT.md` §5 | Timeline spine invalidations (rewind/fork prefix keys, send + chapter-write spine invalidation I-9); world-first landing + preseed contract; inspector shell (`z-40` rail/sheet); realtime sequence watermark (F-24); provider patch `cancelQueries` (F-25); asset-metadata 5-min staleTime, never invalidated (F-26); guarded-storage convention (`safeStorage`, F-27); tick invalidation breadth (F-29). Macros + worldClock are present in `frontend.md`? No — see M8. | §5 bullets + short Core-features lines. |
| M8 | `docs/frontend.md` | `worldClock.js` canonical formatter (backend-mirror parity), `macroTokens.js` classification-only scanner (substitution server-side). | Two short bullets. |
| M9 | `docs/README.md` guard table | Rows for `worldClock.test.js`, `macroTokens.test.js`, `safeStorage.test.js`, `TimelineSpine.test.jsx`; vault-key row underdescribes the bare-key ban. | Add rows / extend row. |
| M10 | `docs/provider-architecture.md` | `response_format` per-transport table (the capability matrix the maint audit proposed); Remote subclass note. | Add table under "Which engine owns which provider". |
| M11 | `openspec/specs/world-vault/spec.md` | Gated membership / bucket / Timeline entity absent (not contradicted — never claimed). | Add one requirement citing `world_ownership.link_to_world`. |
| M12 | `docs/events.md` | Optional: timeline rewind/fork and world ticks emit no events (clients poll/refetch). | One line. |

## 3. Structural Problems

- None requiring reorganization. The timeline/tick material lands as one
  new `docs/backend.md` subsection (it is the canonical home for the
  append-only/HEAD rules) with `api.md` bullets pointing at the routes;
  frontend material extends the existing `STATE_MANAGEMENT.md` §5
  bullets rather than a new page. `openspec/` specs are design records —
  only their two contradicted requirements were rewritten (S10/S11),
  not restated wholesale.

## 4. Found While Documenting (code issues, NOT fixed)

1. **`advance_ticks`/`format_clock_tick` still raise `OverflowError` on
   `inf`** — verified live (`advance_ticks(W, minutes=inf)` →
   `OverflowError`). P1 fixed the three `resolve_calendar` coercions;
   five sibling sites (`timeline_service.py:184,188,193,221,225,293`)
   catch only `(TypeError, ValueError)`. The "family never raises"
   promise is therefore still false for the tick helpers.
2. **`fork_story_at_beat` hardcodes `snapshot_approximate: False`** even
   when the anchor has no snapshot (`timelines.py` fork path), unlike
   rewind's computed flag. Clients cannot tell an approximate fork
   snapshot from an exact one.
3. **Spine cap is payload-only**: `_timeline_payload` loads all commits
   (`commits_of`, unbounded) then slices to the newest 500 for the wire.
   DB/memory load still grows forever; only the response is capped.
4. **`maxContextTokens` ceilings disagree across four surfaces**:
   global `config.py` 32768 vs per-chat `chats.py` 2000000 (stale
   "same bounds" comment + stale cite) vs `LLMStudio.jsx` slider 2000000
   vs `ContextSlider` default 2000000. A global value >32768 400s on
   settings save but is reachable per-chat/UI. `30a22332`'s commit
   message claims the surfaces match; they do not. Docs now state the
   global leaf truth (S1) and flag the rest here for a decision.
5. **Retry loser-detection was a newest-50 scan** — **fixed by P6**
   (`7ad0a39d`, landed mid-audit): `_find_existing_retry` now uses a
   dialect-aware JSON extraction on the diagnostics stamp; visibility
   no longer expires with job volume.
6. **`_validate_tick_phases` compares against raw `phases`** — if a
   client sends band dicts (`{name, start_tick}`, the shape
   `resolve_calendar`/migration 128 produce), every `tick_phases` entry
   fails validation → spurious 400. Suspected; needs a frontend-shape
   trace before calling it a bug.
7. **`response_format` silently dropped** on Anthropic and Beam LLM as
   well as Modal (docs corrected S6/M10). Schema-constrained jobs are
   unconstrained depending on LB pick; the capability gate only blocks
   known-`False`. Contract change to fix — flagged, not changed.
8. **Frontend carry-overs (documented behaviour, not fixed here)**:
   `FeedCard.ensureMetadata` early-returns warm-cache metadata without a
   staleness check, bypassing the F-26 5-min staleTime (GC-bound, not
   time-bound); `useCollections.js` localStorage unguarded (caller
   catches). (The realtime watermark reset was **fixed by P6** —
   `7ad0a39d` resets it after replay completes; the STATE_MANAGEMENT
   note above reflects that.) P6 also added `head_seq` to the spine
   payload (rewound head outside the 500-cap rendered `#undefined`).

## 5. Verification (measured at HEAD `c36a1547` unless noted)

- `generate_api_docs.py`: 313 paths / 403 operations, **no diff**.
- Contract suites (`test_api_docs_contract`, `test_env_contracts`,
  `test_frontend_endpoint_paths`, `test_deployable_contract`,
  `test_provider_core_parity`): 68 passed / 1 skipped.
- Backend full suite at P4 `a7bb7168` (host python3, `-n 2`): **4,733
  passed / 7 skipped**. P5 touched `job_submission_service.py` only;
  its targeted suites re-run green at HEAD (51 passed / 1 skipped
  incl. docs/env contracts). Full suites re-run at HEAD `c36a1547` (P5); P6 targeted suites
  re-run green after the amend (below).
- Frontend `bun run test` at P4: **2,221 passed / 262 files**. P5 did
  not touch `frontend_v2/` code (docs only), so this stands.
- Link check over project markdown: 0 broken.
- P6 (`7ad0a39d`) landed mid-audit: docs-contract + retry/tick suites
  (27 passed/1 skipped incl. `test_world_tick_and_compile`) and realtime/
  spine frontend tests (12 passed) re-run green; the generated block was
  regenerated with no further diff. Three §4 flags were fixed by P6 and
  are marked as such.
- Not run: full backend/frontend suites at P6 HEAD (deltas are targeted
  fixes with green targeted suites), e2e, pgvector-gated suites (no
  `PGVECTOR_TEST_URL` here), container/live probes.

## 6. Plan / checklist

Files to update (docs only, plus two comment/literal corrections):

- [x] `docs/config.md` — S1 (maxContextTokens range + per-chat note).
- [x] `.env.example` — S2 (UVICORN_RELOAD wording).
- [x] `docker-compose.dev.yml` — S13 (comment literal only).
- [x] `docs/backend.md` — S5, S6, M1 (timelines section + service map).
- [x] `docs/api.md` — M2, M3, M4, M5, D1 precision (optional).
- [x] `docs/architecture.md` — S7, M6.
- [x] `docs/frontend.md` — M7/M8 (spine, tick, macros, worldClock,
      inspector, landing; F-24/F-25/F-26 notes where they belong).
- [x] `frontend_v2/STATE_MANAGEMENT.md` — S8, M7 §5 bullets, F-27 convention.
- [x] `docs/provider-architecture.md` — M10 (response_format table).
- [x] `docs/sillytavern-compatibility.md` — S9.
- [x] `docs/llm-provider-handoff.md` — S12 (superseded notes).
- [x] `openspec/specs/director-laya/spec.md` — S10.
- [x] `openspec/specs/provider-system/spec.md` — S11.
- [x] `openspec/specs/world-vault/spec.md` — M11.
- [x] `docs/events.md` — M12 (one line).
- [x] `docs/README.md` — M9 guard rows.
- [x] `docs/STATUS.md` — S3 pointers + verified-state refresh.
- [x] `AGENTS.md` — S4 pointers.
- [x] `CHANGELOG.md` — 2026-12-09 entry.
- [x] Validation: generate_api_docs no-diff, contract suites, link
      check, full suites (HEAD), ruff/lint untouched (docs only).
