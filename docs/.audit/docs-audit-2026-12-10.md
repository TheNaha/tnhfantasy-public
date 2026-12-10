# Documentation audit — 2026-12-10

Branch `docs-audit-2026-12-10`. Baseline: `016678a2` (master HEAD). The
2026-12-09 docs pass (`4ee9f3d5`, baseline `c36a1547`) is the prior record.
The delta since `c36a1547` is three feature commits: per-field LLM
enrichment for card imports (`08d97413`, `bdcf65ee`) and macro display
chips across the vault (`f20b1d74`, `016678a2`), plus the maint 2026-12-09
P6 fixes that landed mid-audit on 12-09 (`7ad0a39d`).

Method: three read-only investigators (onboarding delta, macro delta,
12-09 §4 re-probe) plus direct verification reads and live probes by the
documenting agent. Only documentation and doc comments were changed; no
source, config or test files were touched (two stale docstring/header
corrections in `frontend_v2/src/utils/macroTokens.js` and
`frontend_v2/src/components/common/MacroTextarea.jsx` — comment-only).

This checkout also carries another session's large uncommitted WIP
(living-world routes, `services/living_world_service.py`, regenerated
`docs/api.md` at 324 paths). **Documented HEAD only**; the WIP is
untouched and unstaged. One item in it is flagged (§4.10) because it
would corrupt the committed record if committed as-is.

## 1. Stale or Incorrect

| # | Location | Claim → Truth | Evidence |
|---|---|---|---|
| S1 | `docs/frontend.md:121` Macros bullet | "a classification-only scanner… **Substitution stays server-side**; the frontend never expands macros" → the frontend **does** resolve fixed macros for display: `resolveMacroDisplay` substitutes char/user/persona/original/time/date/newline, `MacroText` chips show the resolved value with the raw token in the tooltip (rolled macros null-preview; unknown → red warning chip). **Prompt/storage substitution stays server-side** (`services/chat_utils.py substitute_tavern_vars`); stored values keep `{{char}}`. | `macroTokens.js:188-213`, `MacroText.jsx:53-60`, `macroTokens.test.js:82-85`; introduced by `f20b1d74`/`016678a2`. |
| S2 | `docs/frontend.md:121` file list | "(utils/macroTokens.js, components/common/MacroTextarea.jsx)" → also `components/common/MacroText.jsx` (read-only chip renderer) and `buildMacroCtx` (the shared display-ctx builder); the textarea is highlight + token-insert toolbar, its backdrop paints raw tokens not resolved values. | `MacroText.jsx`, `macroTokens.js:56-62`, `MacroTextarea.jsx:89,123`. |
| S3 | `docs/README.md:70` guard row | "Macro chips classify only; substitution stays server-side" → chips classify **and** resolve fixed macros for display; prompt substitution stays server-side. | `macroTokens.test.js` (`buildMacroCtx` describe block added by `f20b1d74`). |
| S4 | `docs/sillytavern-compatibility.md:71-79` (added by `08d97413`) | "one dedicated LLM call per field, budgeted from the resolved provider's output-token cap" → up to **two** calls per prose field (temp 0.4, retry 0.7; break at ≥120 chars); budget is `effective_limits.max_output_tokens` clamped to a floor/cap (2000 fallback), not the raw provider cap. Omits the blueprint compact-retry, the location atmosphere gate/parse, and lore `category/tags/secondary_keys` preservation. | `_run_field_text` (`world_onboarding_service.py:1304`), `_field_token_budget:1234`, gates `:1740-1821`, commit `:3322-3324` (bdcf65ee). |
| S5 | `docs/STATUS.md` header + Verified state; `AGENTS.md` Docs pointers | Newest docs audit → this record with measured counts (backend 4,745/7, frontend 2,224/262 at `016678a2`). The 12-09 measurement (4,733/7, 2,221/262 at `c36a1547`) kept as the prior pass. | §5 measurements here. |
| S6 | `docs/config.md:142` maxContextTokens row §4 cite | "see docs-audit-2026-12-09 §4" → §4 of this record (four-surface disagreement re-verified unchanged). | §4.4 below. |
| S7 | `frontend_v2/src/utils/macroTokens.js:1-8` header (doc comment) | "for CLASSIFICATION only — substitution still happens server-side" → the scanner classifies; `resolveMacroDisplay` additionally resolves fixed macros for **display**; prompt substitution remains server-side. **Comment-only fix applied.** | `resolveMacroDisplay:188`, `buildMacroCtx:56`. |
| S8 | `frontend_v2/src/components/common/MacroTextarea.jsx:9-14` docstring | "the resolved value shows inside the chip paint via a positioned overlay only when it fits" → no overlay exists; the backdrop paints the **raw token** (`{span.raw}`) so wrapping matches the textarea. **Comment-only fix applied.** | `MacroTextarea.jsx:89`. |

## 2. Missing Coverage

| # | Location | What's missing | Fix |
|---|---|---|---|
| M1 | `docs/backend.md` (no onboarding-enrichment section) | World Architect analyze enrichment: packed-description split (markers, caps), per-field gates (personality/scenario <120, world <300, location desc<180 or atmosphere<40, cap 6 rows), retry policy (0.4→0.7, break ≥120), blueprint compact retry (temp 0.1), `effective_limits` budgets (blueprint floor 2000/cap 12288; fields floor 800, location 600, lore 1200; fallback 2000), location desc cap 900 / atmosphere 300, lore synthesis + `category/tags/secondary_keys` at commit. | New subsection after "Timelines and tick clocks" + service-map row note. |
| M2 | `docs/api.md` (onboarding routes are a generated list only; no analyze/commit prose) | `POST /world-vault/onboarding/analyze-card` + `POST /world-vault/onboarding/commit` contract: blueprint shape (`locations[].atmosphere`, lore `category/tags/secondary_keys`), enrichment-only-fills-gaps rule, never-fails-the-import rule. | Prose bullets in §Worlds (adjacent to crossovers) — no route change, generated block untouched. |
| M3 | `docs/frontend.md` Macros bullet | Display-resolution architecture + empty-ctx fallback (raw token in chip, `{{user}}` → "User") + editor surfaces. | Rewrite S1/S2 bullet; keep one home — surface inventory lives in the component docstring, not restated. |
| M4 | `docs/config.md` system-prompt keys | `world_onboarding` prompt text changed (world 4-6 sentences, `extra_locations[].atmosphere` key) — the key list itself is unchanged and correct; no edit needed beyond confirming (see §5). | No change. |

## 3. Structural Problems

- None requiring reorganization. The onboarding material lands as one new
  `docs/backend.md` subsection (the canonical home for analyze behaviour)
  with a short `docs/api.md` bullet pointing at it; the macro rewrite
  stays inside the existing Core-features bullet. `STATE_MANAGEMENT.md`
  has no macro mention and needs none — macro ctx is derived display
  props from already-loaded entities, not query/store state.

## 4. Found While Documenting (code issues, NOT fixed)

1. **`advance_ticks`/`format_clock_tick` still raise `OverflowError` on
   `inf`** — live-probed at HEAD (`advance_ticks(minutes=inf)`,
   `tick=inf`, `day=inf`, `format_clock_tick(day=inf)` →
   `OverflowError: cannot convert float infinity to integer`). Carried
   from 12-09 §4.1, unchanged: `timeline_service.py:184,188,193,221,225,293`
   catch only `(TypeError, ValueError)`; `resolve_calendar` already
   catches `OverflowError` (`:46,89,113`).
2. **`fork_story_at_beat` still hardcodes `snapshot_approximate: False`**
   (`timelines.py:354`) even though `:332` computes `_anchor_snap` and
   discards it; rewind computes the flag (`:181`) and the chat fork twin
   is correct (`branches.py:395`). Carried from 12-09 §4.2.
3. **Spine cap still payload-only**: `_timeline_payload` (`timelines.py:50`)
   loads all commits (unbounded `commits_of`, `timeline_service.py:648`)
   then slices the newest 500 (`SPINE_COMMIT_LIMIT`) for the wire.
   Documented in `docs/backend.md`; carried from 12-09 §4.3.
4. **`maxContextTokens` ceilings still disagree across four surfaces**:
   global `config.py:1157` 32768 vs per-chat `chats.py:1294` 2000000
   (stale "Same bounds, same numbers" comment at `:1286` citing
   `config.py:767`) vs `LLMStudio.jsx:1691` slider 2000000 vs
   `ContextSlider.jsx:3` default 2000000. Unchanged from 12-09 §4.4.
5. **`_validate_tick_phases` vs band-shaped `phases` — real but LATENT**:
   the validator (`worlds.py:66-82`) compares string `tick_phases`
   entries against raw `calendar["phases"]`, which `resolve_calendar`
   and migration 128 produce as band dicts `{name,start_tick}` → spurious
   400. Nothing in `frontend_v2/src` sends `tick_phases` (probed: 0
   matches; `Worlds.jsx` sends resolved bands), so only API/script
   clients sending string labels against a migrated calendar hit it.
   Probe-verified at HEAD.
6. **`response_format` still silently dropped** on Modal, Anthropic and
   Beam LLM; honoured by OpenAI-compat, Google and Remote (inherited).
   Matrix re-verified unchanged (`llm_engine.py:688,860,1514,1960`;
   `worker_transport_engines.py:144,563`). Carried from 12-09 §4.7.
7. **Frontend carry-overs (documented behaviour, not fixed)**:
   `FeedCard.ensureMetadata` (FeedCard.jsx:178) early-returns warm-cache
   metadata with no staleness check, bypassing the 5-min `staleTime`;
   `useCollections.js` localStorage reads/writes unguarded (`:37,40,42`,
   caller catches at `App.jsx:252`). The realtime watermark reset is
   **confirmed fixed** (P6). All carried from 12-09 §4.8.
8. **Onboarding enrichment gaps (new, `08d97413`/`bdcf65ee`)**:
   (a) embedded-book lore metadata still dropped in the blueprint build
   (`world_onboarding_service.py:1725-1733` keeps only keys/content/
   enabled/constant) although commit now saves `category/tags/
   secondary_keys` (`:3322`) — preservation works only for synthesized
   entries and hand-edited payloads; (b) `_LORE_SYNTHESIS_PROMPT` never
   asks for tags/secondary_keys yet the code reads them (`:1806`) —
   almost always `[]`; (c) the 400-char location cap survives upstream
   of the new 900 cap (`_add_loc:843`, `extract_world_lore_section:2740`)
   so the "caps 400->900" commit message overstates; (d) location parse
   fragility — `ATMOSPHERE:` without `DESCRIPTION:` puts the atmosphere
   line into the description, multi-line descriptions lose continuation
   lines, atmosphere overwrites unconditionally (`:1767-1779`);
   (e) `commit_chat_to_world_canon:3889` and `fast_travel_chat:4607`
   still stamp `atmosphere=<time label>` — bdcf fixed only
   `commit_world_blueprint:3353`.
9. **Macro surface gaps (new, `f20b1d74`/`016678a2`)**: three pre-existing
   sites hardcode ctx objects instead of `buildMacroCtx`
   (`Characters.jsx:605` — also omits persona; `MessageItem.jsx:28`;
   `ChatContextPanel.jsx:212`, whose char fallback lacks MessageItem's
   `activeChat.character_name` fallback); missed plain-text surfaces:
   `Lorebooks.jsx:288,560` (the page's own editors while its display
   chips), `ScenariosMappingTab.jsx:237` (premise editor plain, sibling
   greeting converted), `WorldLinkRow.jsx:70`, `Personas.jsx:168`,
   `Scenarios.jsx:252,254`, `StoryReader.jsx:160`; `MacroTextarea`
   backdrop still uses `rgba()` arbitrary shadows (`:84-85`) — the form
   f20b1d74 removed from `MacroText` for Tailwind compilation
   (unverified broken, inconsistent); `MACRO_CATALOG` omits
   `{{original}}`/`{{pick}}` though both are known kinds.
10. **Uncommitted WIP in the main checkout**: `docs/api.md` carries 3
    stray log lines prepended above `# API Reference` (from a
    `generate_api_docs.py` run whose stderr was captured into the file);
    the regenerated block says 324 paths / 414 operations. Do not commit
    it as-is — regenerate cleanly on the host once that work lands.

## 5. Verification (measured at HEAD `016678a2`, clean worktree)

- `generate_api_docs.py`: 313 paths / 403 operations, **no diff**.
- Contract suites (`test_api_docs_contract`, `test_env_contracts`,
  `test_frontend_endpoint_paths`, `test_deployable_contract`,
  `test_provider_core_parity`): 68 passed / 1 skipped.
- Backend full suite (`python3 -m pytest -q -n 2`, host python3):
  **4,745 passed / 7 skipped** in 327s. No source/test files touched.
- Frontend `bun run test`: **2,224 passed / 262 files**. (First run
  reported 4 failed files with 0 test failures — a corrupted
  `node_modules` copy in this worktree; re-run clean: 262/262.)
- `ruff check .` clean from `backend_v2/` and `deployables/`.
- Link check over project markdown: 98 files, **0 broken**.
- Env surface: every `COMFY_*` var read by `config.py` appears in
  `.env.example`; `test_env_contracts` green (above).
- Not run: e2e, pgvector-gated suites (no `PGVECTOR_TEST_URL` here),
  container/live probes (containers run the other session's WIP mount —
  deliberately not probed).

## 6. Plan / checklist

Files to update (docs only, plus two comment corrections):

- [x] `docs/frontend.md` — S1, S2, M3 (Macros bullet rewrite).
- [x] `docs/README.md` — S3 (guard row).
- [x] `docs/sillytavern-compatibility.md` — S4 (enrichment paragraph).
- [x] `docs/backend.md` — M1 (onboarding enrichment subsection).
- [x] `docs/api.md` — M2 (analyze/commit prose bullets; generated block untouched).
- [x] `docs/config.md` — S6 (audit cite refresh).
- [x] `frontend_v2/src/utils/macroTokens.js` — S7 (header comment only).
- [x] `frontend_v2/src/components/common/MacroTextarea.jsx` — S8 (docstring only).
- [x] `docs/STATUS.md` — S5 pointers + verified-state refresh.
- [x] `AGENTS.md` — S5 pointers.
- [x] `CHANGELOG.md` — 2026-12-10 entry.
- [x] Validation: generate_api_docs no-diff, contract suites, link
      check, full suites (HEAD), ruff clean.
