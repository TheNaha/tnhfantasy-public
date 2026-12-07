# Documentation audit — 2026-12-07

Baseline: `7e773d28` (master; the 2026-12-06 LLM control-plane series —
`784611cd` precedence, `87ca183a` Director fail-closed, `925abd0f`
submission stamping, `2dafd269` context budget, `7ad1c7bd` per-role pins,
`7e773d28` pickers/target-validation/settings-ownership — plus the
server-clock fix `0f46d205`, root Colab-notebook deletion `a18d6c4a`,
provider-core fork audit `e36d7b25`, EmptyState chat state `4571697a`,
self-hosted fonts `a681b8e4`, sidebar accents `d197ab9f`, framer-motion
consolidation `95179d9f`). Previous documentation pass:
`docs/.audit/docs-audit-2026-12-06.md` (baseline `0a657b82`).

**The main checkout is dirty with another session's uncommitted WIP**
(including a modified `docs/api.md`). This pass documents committed HEAD
(`7e773d28`) from a clean worktree on branch `docs-audit-2026-12-07`,
stages explicit paths only, and does not touch that WIP — same discipline
as 12-06 §4.9.

Scope: whole repo. Method: diff-first against the 12-06 baseline
(`13799d20..HEAD`, 16 commits), then verify every affected doc claim
against the code. No source, config or test file was changed.

## 0. Verification (measured here)

| Check | Result |
|---|---|
| `python3 scripts/generate_api_docs.py` | **304 paths / 391 operations written, no diff** — `docs/api.md`'s generated block matches the live routers at HEAD |
| Backend `pytest -q -n 2` (host `python3`, clean worktree at HEAD) | **4,621 passed, 7 failed, 7 skipped** (288 s); 4,635 collected — failures are §4.1–4.3, all stale test doubles/counts from the control-plane series, not production code |
| Frontend `bun run test` (clean HEAD worktree) | **2,187 passed / 257 files** (165 s) |
| `tests/test_env_contracts.py` + `tests/test_api_docs_contract.py` | **16 passed, 1 skipped** |
| `ruff check .` | not re-run; no source touched this pass |

Pgvector-gated skips apply as usual (7 skipped). The `tnhfantasy-*`
containers are not running on this host, so every `docker exec` command in
the docs is unverified here, as in prior passes.

## 1. Stale or Incorrect

1. **`docs/api.md` documents a `PUT /api/v2/llm/default-provider` that does
   not exist.** The LLM Config prose (line 423) says "Set the default LLM
   provider", but `llm_config.py` registers only
   `@router.get("/default-provider")` — verified against the live OpenAPI
   (`['get']` only). The GET is a read-only shim: it returns the configured
   `rp` role target (with the provider row's `default_rp_model` /
   `default_util_model` surfaced), or `200 null` when no `rp` target is
   configured — never a 404 and never a registry primary masquerading as a
   configured default. Editing goes through `PUT /llm/role-targets` (§2.1).
   → Rewrite both bullets; delete the PUT bullet.
2. **`docs/api.md` Providers intro still says "31 paths".** Line 556:
   "the generated index at the end of this file is the complete surface
   (31 paths, including the lifecycle, credential, diagnostics and deploy
   groups added below)". The live surface is **304 paths / 391
   operations** (generated block, line 753). This is the same class of
   stale prose count the 12-01/12-06 passes removed elsewhere.
   → Drop the parenthetical count; point at the generated block.
3. **`docs/provider-architecture.md` Tier-3 rationale is now wrong.**
   "selects its provider through the load balancer
   (`get_next_provider(task_type="llm")`) so that a dead default provider
   does not silently degrade the Director to its keyword heuristic" — since
   `87ca183a` there is no heuristic degradation path: when every tier
   fails, `_evaluate` raises `ServiceUnavailableError("Director
   unavailable at stage …")` (§2.4). The load-balancer pick still happens,
   but the stated consequence is gone, and the selector is no longer
   "retries the configured default" — it resolves
   `resolve_llm_target("tool_call", session)` and `can_provider_serve_model`
   gates the fallback row.
   → Rewrite the Tier-3 paragraph.
4. **`docs/STATUS.md` route-count parenthetical (line 216)** still reads
   "(302 paths / 390 operations as of 2026-11-14)". The generated block is
   the single home for the live count; the dated figure is now two route
   additions behind. → Drop the dated numbers, keep the drift-check story.

## 2. Missing Coverage

1. **The LLM control plane has no prose home.** `docs/api.md`'s LLM Config
   section lists endpoints but never explains the resolver; `docs/backend.md`
   still describes chain building as "`llm_workflow` builds that chain from
   `llm_router.models_for_kind(type_)[:8]`, rotated to start at a pinned
   model" with no session, no `role_targets`, and no mention that dispatch
   no longer re-resolves. The behaviour (all in
   `backend_v2/services/llm_config.py`):
   - Roles: `rp` / `util` / `decisions` (`ROLE_NAMES`); kind→role via
     `_role_for_kind` (`director`→`decisions`, else router, else `rp`).
   - `resolve_llm_target(kind, session, *, override, chat_model,
     story_model)` precedence: **override > chat/story pin > role target >
     registry primary > fail naming the role** (`ServiceUnavailableError`,
     `service="llm:<role>"`). `ResolvedLLMTarget.source` ∈
     `override|pin|role_target|registry`. Explicit pins/targets honour
     arbitrary ids verbatim — no registry/served gate.
   - `role_targets` live in `DATA_DIR/llm_config.json`
     (`{rp,util,decisions} → {provider_id?, model_id}`), written atomically
     under `_write_lock` by `set_role_target` (empty `model_id` clears;
     `disabled` legal only for `decisions`). The first write migrates:
     legacy keys (`provider_id`, `model_id`, `active_rp`, `active_util`,
     `active_decisions`) are seeded from `_effective_role_targets` and
     dropped. The un-migrated read path resolves in memory: provider pin
     (`default_rp_model`/`default_util_model` for every type, plus
     `model`/`default_model` for direct types only) > `active_*`
     (`same_as_rp`/`same_as_util` resolved to the aliased model) > legacy
     `model_id`; `active_decisions` outranks the provider pin so a
     rules-only Director stays rules-only.
   - `resolve_fallback_chain`: registry-resolved jobs keep the registry
     chain (≤8, primary first, rotated to the target); every explicit
     pin/target collapses to exactly `[model]`. On
     `ServiceUnavailableError` it returns `[get_default_llm_model()]`.
   - `can_provider_serve_model(provider, model_id)`: placeholder/`disabled`
     ids pass everywhere; direct types
     (`openai_compat`, `ollama`, `anthropic`, `google`, `direct_url`)
     serve any concrete id; registry types
     (`modal_llm`, `modal_vllm`, `beam_llm`, `beam_vllm`) serve declared or
     enabled-registry models; other workers serve what their config
     declares, and an undeclared worker is not excluded.
   - `resolve_default_provider` survives only as the legacy fallback
     (stored `provider_id`/`model_id` override verified against enabled
     llm/hybrid rows, else priority-ordered auto-select) feeding
     `/available-models`, `/providers` `is_default`, and the migration
     seed — it is **not** the routing decision any more.
   → One control-plane paragraph cluster in `docs/api.md` (LLM Config) and
   the corrected chain paragraph in `docs/backend.md`.
2. **Submission-time stamping and submit validation undocumented.**
   `build_llm_workflow(..., session=…)` stamps `workflow["model"]` (chain
   head when unpinned), `workflow["role"]`, `workflow["_llm_fallback_models"]`,
   and metadata `llm_model` / `llm_role` / `llm_target_source` /
   `preferred_provider_id`. Session-less builds (tests, scripts) keep the
   router-only chain. `provider_client` dispatch reads
   `workflow.get("model")` verbatim and never re-resolves; the engine-layer
   placeholder remap (`llm_engine._remap_…` family) is last-resort only for
   legacy/session-less jobs. `JobSubmissionService.create_and_enqueue_job`
   resolves the target once (`resolve_llm_target(workflow["type"])`), the
   control plane outranks a caller `preferred_provider_id`, and a resolved
   provider that is missing/disabled or cannot serve the stamped model
   raises `ValidationError` → **400 before a job row exists**.
   `JobRunner` reads `required_model_id`/`required_role` from the stamped
   job and `LoadBalancer.get_next_provider(..., required_model_id=…)` hard-
   filters by `can_provider_serve_model`; exhaustion errors name the
   role/model (`lb_no_provider_serves_model`, "No available providers can
   serve model … for role …").
   → `docs/backend.md` chain paragraph + dispatch note; `docs/api.md`
   submit-validation bullet.
3. **`GET /api/v2/llm/providers/{provider_id}/models` has no prose.**
   It returns the models one provider advertises (`[{id, name}]`) for the
   shared picker; unlike `/available-models` it never invents the
   `{"id": "default", "is_placeholder": true}` row — empty/failure is `[]`
   (logged `llm_provider_models_failed`). Unknown/non-LLM provider → 404
   (`_llm_provider_row`). `GET /llm/routing` and `PUT /llm/role-targets`
   also lack prose bullets (routing: per-role `resolved`/`configured`/
   `source`/`context_budget` + registry chains; PUT: one-role upsert,
   empty clears, `disabled` decisions-only, provider must exist + be
   enabled + serve `llm`, else 400; returns `{status, role_targets}`).
   `GET /llm/catalog`'s `active` now reports effective targets.
   → Bullets in the LLM Config section.
4. **Director fail-closed has no prose home.** `docs/backend.md` line 40
   still says "the Director's 4-tier cascade" with nothing about Tier 4.
   Behaviour (`decision_service._evaluate`): `disabled` decisions target →
   `heuristic_director_decision`, `engine_used="disabled"`; Tier 1 remote
   agent → Modal → Beam Laya (skipped when `active_model == "same_as_util"`),
   Tier 2 local `LayaRunner`, Tier 3 util-JSON via the resolved
   `tool_call` target; **all tiers failing raises
   `ServiceUnavailableError`** — the heuristic is *not* substituted. Callers
   absorb it differently: the chats send handler catches it around
   `run_from("triage", …)`, logs `send_message_director_eval_skipped` at
   warning, and the turn proceeds Director-less (degraded reply, no HTTP
   error); post-turn stages run under
   `job_processing._run_pipeline_stages_isolated`, which logs
   `post_turn_pipeline_stage_failed` per stage and continues.
   `_active_decisions_model` falls back to `"laya_multilingual"` on resolve
   failure (warning `director_decisions_target_resolve_failed`).
   → `docs/backend.md` Director paragraph; fix the service-map cell.
5. **Context budget follows the resolved model — prose half-stale.**
   `docs/backend.md` "Per-model context budgeting" says
   `default_context_budget(kind)` "reads the registry model's `ctx`" and
   that "the registry-derived number applies only when no caller supplies
   one". Since `2dafd469`/`7ad1c7bd`: with a `session`,
   `default_context_budget(kind, session=…)` resolves via
   `resolve_llm_target` and sizes to *that* model's registry `ctx`
   (`max(ctx − 2048, 1024)`); an unregistered direct id or a failed
   resolution returns `DEFAULT_MAX_TOKENS` (4096) rather than inheriting
   another model's window (`resolver_context_budget_failed` at debug).
   Session-less callers keep the router-primary read.
   `build_chat_context_with_sections` passes its session, so the chat path
   *does* get the resolved-model budget when no explicit budget is given.
   The two explicit-budget paths are unchanged:
   `chat_utils.resolve_context_tokens` (per-chat `max_context_tokens` →
   `ai.maxContextTokens`/`ai.max_context_tokens` → 4096) for chat replies,
   and its story delegate (`stories._resolve_context_tokens(None)`) for
   continuations.
   → Rewrite the budgeting paragraph.
6. **Frontend LLM surface undocumented.** No doc names `ModelPicker`,
   `EffectiveRuntimePanel`, `useSetRoleTarget`, or `serverNow`:
   - `components/llm/ModelPicker.jsx`: one free-text combobox
     (`<input list>` + datalist suggestions, never a gate) used by LLM
     Studio role cards + agent override, `ChatContextPanel` (per-chat pin,
     "Model pin only — the provider is the RP role target") and
     `StoryContextPanel`. `onChange` commits on blur/Enter, not per
     keystroke. Losing a typed id only on unmount/blur is by design.
   - `components/llm/EffectiveRuntimePanel.jsx` (Model Cluster tab,
     read-only): per-role resolved model/source/provider/context_budget/
     fallback length from `GET /llm/routing`, Director-mode label
     (`disabled`→rules-only, `same_as_util`→util JSON, else Laya cascade),
     and runtime-default stats.
   - `hooks/useLLMProviderStatus.js`: `useSetRoleTarget` is the only
     editable routing write (`PUT /llm/role-targets`; invalidates
     `LLM_ROUTING_KEY`, `LLM_DEFAULT_KEY`, `LLM_CATALOG_KEY`);
     `useLLMProviderModels(providerId)` reads the new per-provider endpoint
     (`LLM_PROVIDER_MODELS_KEY`); `LLM_RUNTIME_DEFAULTS_KEY` is invalidated
     by LLM Studio's `ai.*` save.
   - `ai.*` ownership: **LLM Studio → Inference & Runtime is the single
     editor** (`handleSaveAiSettings` writes all twelve `ai` leaves, then
     invalidates `['settings_config']` + `LLM_RUNTIME_DEFAULTS_KEY` and
     mirrors `updateCategory('ai', …)` into `settingsStore`). Settings →
     AI/LLM keeps links, the live cluster summary and System Prompt Blocks;
     `jobs.llm` timeout/retries/stagger stay under Settings → Backend.
   → `docs/frontend.md` LLM paragraph; `frontend_v2/STATE_MANAGEMENT.md`
   settingsStore note.
   - **Server-anchored clock** (`api/client.js`): `noteServerClock` reads
     the response `Date` header (1 s resolution), keeps the offset unless
     it moves >2000 ms, and `serverNow()` falls back to the local clock
     until synced. `JobCard`/`JobDetailsModal` pass it to
     `formatElapsed`, so a fast browser clock no longer opens a new job at
     "4m 0s". The server-side `client_upload_seconds` telemetry is
     *not* repaired by this (still `api_received_at − client_submitted_at`,
     skipped when negative) — a skewed client makes it silently absent.
     → `docs/frontend.md` API-client bullet.
   - **Chat empty state** (`ChatWorkspace.jsx`): with no active chat and no
     messages, `EmptyState type="roleplay"` ("Welcome to Roleplay", New
     chat → new-chat modal, Browse scenarios → `/scenarios`) plus up to
     three character chips that also open the new-chat modal. The
     `roleplay` type has no default action by design (it used to fall
     through to the gallery CTA). → One line in `docs/frontend.md`
     empty-states section.
   - **Self-hosted fonts + sidebar accents**: `@fontsource-variable/{inter,
     fraunces,jetbrains-mono}` imported in `main.jsx` before `index.css`;
     `--font-sans/-serif/-mono/-display` tokens drive Tailwind's
     `font-sans/-serif/-mono/-display` utilities; `font-display` is on the
     sidebar + mobile wordmark. `NavItem`'s `accent` prop tints inactive
     icons (Roleplay/Image-generation groups; Resources/System stay gray).
     `framer-motion` is the single animation dependency (`^14.6.0`); the
     `motion` package is gone. → `docs/frontend.md` Key technologies /
     Styling.
7. **Provider-core fork audit is undiscoverable.** `docs/provider-core-fork-audit-2026-12-06.md`
   exists but nothing links to it (`docs/provider-architecture.md` and
   `docs/README.md` TOC never name it), and the envelope-clobber invariant
   it added (`test_extra_keys_cannot_clobber_the_envelope`: caller extras
   cannot overwrite `success`/`status`/`files` in either `responses` copy)
   is not described anywhere outside the audit.
   → TOC entry in `docs/README.md` + one sentence in
   `docs/provider-architecture.md` pointing at the audit and the pin.
8. **Guard-table rows missing** (`docs/README.md`): the LLM resolution
   suites (`test_llm_config_resolution.py`,
   `test_llm_default_provider_pins.py`, `test_llm_effective_config.py`,
   `test_llm_provider_models.py`), `clientClock.test.js`, and the
   `ModelPicker`/`EffectiveRuntimePanel` component tests pin invariants no
   doc row names.
   → Rows for resolution/stamping, per-provider models, and the
   server-anchored clock.

## 3. Structural Problems

None requiring reorganisation. Two link-surface fixes only: the fork
audit needs a TOC entry (§2.7), and `docs/scripts.md`'s Colab section
still describes the deleted root notebooks' role (§4.4) — the generator
now writes only the canonical `remote_agent/` pair, so the section's
"Regenerates both Colab notebooks" framing (which reads as root +
remote_agent copies) should say both *remote_agent* copies explicitly.

## 4. Found While Documenting (code, not fixed)

1. **Backend suite is red at HEAD — 7 failures, all stale test doubles
   from the control-plane series; no production defect found.**
   - `test_orchestrator_service.py` (4): `925abd0f` added
     `session=getattr(job_service, "session", None)` to the follow-up
     `build_llm_workflow` call in `orchestrator_service.py`, but the test's
     `fake_build_llm_workflow` signature was never updated →
     `TypeError: … unexpected keyword argument 'session'`. Production code
     is correct; the fake is stale.
   - `test_chat_pipeline_execution.py::TestDirectorGenerativeFallback` (2):
     both tests `monkeypatch.setattr("services.llm_config.model_for_kind",
     …)`, but `model_for_kind` was replaced by `resolve_llm_target` in
     `784611cd`/`7e773d28` → `AttributeError: module has no attribute
     'model_for_kind'`. The Tier-3 code under test now resolves via
     `resolve_llm_target("tool_call", …)`.
   - `test_app_boot_smoke.py::test_app_serves_requests_after_boot` (1):
     asserts `len(spec["paths"]) == 303` / `391` ops; HEAD is 304/391 —
     the deliberate new `GET /llm/providers/{id}/models` route was never
     bumped in the test.
   Fix belongs to a code pass: update the fake's signature, repoint the
   Tier-3 patches at `resolve_llm_target`, bump the route count to
   304/391 with the usual comment.
2. **`docs/.agent/project-map.md` §8 still describes the compat wrappers
   as live.** "Compat wrappers (`resolve_model_for_kind`,
   `resolve_chat_reply_model`, `resolve_fallback_chain`) still fall back
   to `get_default_llm_model()`" — `7e773d28` removed the wrappers ("Remove
   dead _llm_preferred_provider_id and compat resolver wrappers", verified:
   no `def resolve_model_for_kind` / `resolve_chat_reply_model` in the
   tree). The one true residue is inside `resolve_fallback_chain` itself,
   which returns `[get_default_llm_model()]` when the target resolution
   raises `ServiceUnavailableError`. The map is already flagged
   unmaintained in `docs/README.md`; left untouched here, recorded so
   nobody quotes it as current.
3. **`llm_workflow` swallows resolver failure to a role-only stamp.**
   In the session branch, a `resolve_llm_target` exception is caught and
   only `workflow["role"]` is stamped from the router — no log line names
   the failure, and `workflow["model"]` keeps whatever the caller passed
   (possibly `None`/placeholder). Submission-time
   `JobSubmissionService` re-resolves and validates regardless, so the
   user-visible effect is a model that resolves at submit but a workflow
   whose stamped chain may be absent. Flagged, not fixed (logging-only
   change; behaviour is the submission path's to fix).
4. **`docs/scripts.md` Colab section wording.** The generator
   (`scripts/update_colab_notebooks.py:4115-4140`) writes only
   `remote_agent/TNHFantasy_Colab_Worker.ipynb` and
   `remote_agent/TNHComfy_Colab_Worker.ipynb` (seeding either from the
   other); the root copies were deleted in `a18d6c4a`. The scripts.md
   section is accurate about the two remote_agent files but its header
   framing ("Regenerates both Colab notebooks") invites the old
   root+agent reading. → Wording fix in §5; generator's own docstring
   ("Update TNHFantasy_Colab_Worker.ipynb and remote_agent/…") is likewise
   stale but is code, left alone.
5. **Carried, unchanged (verified still true at HEAD):**
   `DIRECTOR_TIER3_SCHEMA` has no caller (`decision_schema.py`, defined
   only); `response_format` honoured by the OpenAI-compat and Google
   transports, dropped by `ModalLlamaCPPEngine` and the `external_worker`
   runtime (docs already say so, `docs/backend.md` Structured output);
   `remote_agent/provider_core/utils.py::get_safe_path` docstring says
   "Returns the resolved absolute path" but returns the *logical* path
   after realpath containment (code comment at the return says so);
   leftover `"QwenTTSVoiceClone"` in `hybrid_engine.py`'s `tts_node_types`;
   stale `downloads.auto_remove_delay` comment in `Settings.jsx`;
   `llm_trace` write-only; `/metrics` collectors registered with the ten
   recording methods deleted; `comics/comics` output-path duplication and
   `reader.html` data-URI size; `useModelDirectories` 40-page (20,000-row)
   ceiling; failed newest-gallery refresh is only a `console.warn`;
   project-map unmaintained.
   Closed since 12-06 (do not re-flag): the server-clock WIP is committed
   (`0f46d205`); root Colab duplicates deleted (`a18d6c4a`); compat
   resolver wrappers removed (`7e773d28` — see §4.2 for the map's stale
   residue).

## 5. Plan

| File | Action | Why |
|---|---|---|
| `docs/.audit/docs-audit-2026-12-07.md` | create | this record |
| `docs/api.md` | edit (prose only) | default-provider GET-only rewrite; role-targets/routing/provider-models/runtime-defaults bullets; Providers "31 paths"; submit-validation note (§1.1, §1.2, §2.1–2.3) |
| `docs/backend.md` | edit | control-plane + stamping paragraphs; Director fail-closed; context-budget rewrite; service-map cell (§2.1, §2.2, §2.4, §2.5) |
| `docs/provider-architecture.md` | edit | Tier-3 paragraph rewrite; fork-audit pointer + envelope pin (§1.3, §2.7) |
| `docs/frontend.md` | edit | ModelPicker/EffectiveRuntime/ai.* ownership; server clock; chat empty state; fonts/framer-motion/accents (§2.6) |
| `frontend_v2/STATE_MANAGEMENT.md` | edit | settingsStore `ai` mirror note (§2.6) |
| `docs/scripts.md` | edit | Colab generator wording (§3, §4.4) |
| `docs/README.md` | edit | fork-audit TOC entry; guard rows (§2.7, §2.8) |
| `docs/STATUS.md` | edit | route-count parenthetical (§1.4) |
| `AGENTS.md` | edit | audit pointers + measured counts (§0) |
| `CHANGELOG.md` | edit | 2026-12-07 section |
| `docs/api.md` generated block | none | regenerated: 304 paths / 391 ops, no diff |

## 6. Progress

- [x] Audit (this file)
- [x] Audit (this file)
- [x] `docs/api.md`
- [x] `docs/backend.md`, `docs/provider-architecture.md`
- [x] `docs/frontend.md`, `frontend_v2/STATE_MANAGEMENT.md`, `docs/scripts.md`
- [x] `docs/README.md`, `docs/STATUS.md`, `AGENTS.md`, `CHANGELOG.md`
- [x] Re-run `generate_api_docs.py`, contract tests, link check; commit on a local branch and merge to master (no push)

## 7. Result

All planned edits applied. Documentation only — no source, config or test
file was changed.

| Check | Result |
|---|---|
| `generate_api_docs.py` | 304 paths / 391 operations, **no generated-block diff** (prose-only edits) |
| Contract set (api_docs, env, deployable, frontend paths, provider_core) | **68 passed, 1 skipped** |
| Project `.md` links | 66 files, **0 broken** |
| Backend full suite | 4,621 passed / 7 failed / 7 skipped at HEAD (clean worktree; §0, §4.1) |
| Frontend `bun run test` | 2,187 passed / 257 files (clean worktree; §0) |
| `ruff check .` | not re-run — no source touched |

### Flagged for a decision, not fixed

§4.1: the backend suite is red at HEAD (7 stale-test failures from the
control-plane series — fake signature, removed `model_for_kind` patch
target, un-bumped 303 route count). §4.2–4.5: stale project-map wrapper
claim, silent resolver-failure stamp in `llm_workflow`, generator
docstring, and the carried code/doc drifts.
