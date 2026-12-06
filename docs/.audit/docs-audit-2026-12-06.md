# Documentation audit — 2026-12-06

Baseline: `0a657b82` (master; includes the merged 2026-12-06 maintenance
passes 1+2 — contracts C1–C7, B-13, N-2/N-3, dead-code and inert-config
deletions). Previous documentation pass:
`docs/.audit/docs-audit-2026-12-05.md`.

**The working tree is not clean, and that is another session's.** Uncommitted:
`backend_v2/services/provider_client.py`, `docs/.agent/project-map.md`,
`frontend_v2/src/api/client.js`, `frontend_v2/src/components/dashboard/JobCard.jsx`,
`JobDetailsModal.jsx`, plus untracked `frontend_v2/src/api/clientClock.test.js`.
This pass documents committed HEAD (`0a657b82`), stages explicit paths only,
and does not touch that WIP. The WIP itself is described in §4.9 so nobody
mistakes it for shipped behaviour.

Scope: whole repo. Method: read the docs against the code; four read-only
investigators covered (a) API contracts, (b) config/env/settings, (c) scripts
and deployables, (d) frontend docs. Every claim below was verified by reading
the module or running the check.

## 0. Verification (measured here)

| Check | Result |
|---|---|
| `python3 scripts/generate_api_docs.py` | **303 paths written, no diff** — `docs/api.md`'s generated block matches the live routers at HEAD |
| Backend `pytest -q -n 2` (host `python3`, clean worktree at HEAD) | **4,588 passed, 7 skipped, 0 failed** (319 s); 4,595 collected |
| Frontend `bun run test` (clean HEAD worktree) | **2,174 passed / 254 files** (183 s) |
| Frontend `bun run test` (main tree, with the other session's WIP) | 2,177 passed / 255 files — the delta is the untracked `clientClock.test.js` |
| `tests/test_env_contracts.py` | **13 passed** — the 12-05 `PYTEST_CURRENT_TEST` failure is fixed (allowlist `_ALLOWLISTED_UNDOCUMENTED`, not `THIRD_PARTY`) |
| Project `.md` links | 58 files scanned, **0 broken** |
| `ruff check .` | not re-run; no source touched this pass |

Pgvector-gated tests skips apply as usual (7 skipped). The `tnhfantasy-*`
containers are not running on this host, so every `docker exec` command in the
docs is unverified here, as in prior passes.

**Count discrepancy, recorded honestly:** `docs/maintenance/audit-2026-12-06.md`
§5 records "4,651 passed / 7 skipped" after its pass-2 follow-ups. This pass
measures **4,588 passed / 7 skipped** (4,595 collected) at the same HEAD
`0a657b82`, in both a clean worktree and the main tree (collection identical).
The 63-test delta is unexplained: either the maintenance audit counted a tree
that still held the tests its dead-code deletions removed, or it counted
differently. Both numbers claim HEAD; they cannot both be the collection
size. This audit records **4,588/4,595** as measured and flags the maintenance
audit's figure as unverified (§4.8). Frontend likewise: 2,174/254 measured
here vs 2,182/254 in the maintenance audit §5.

## 1. Stale or Incorrect

1. **`docs/config.md` documents five settings sections that no longer exist.**
   Commit `23410d40` (2026-12-06 pass 2) removed `worker`, `model_sync`,
   `downloads`, `modal` and `jobs_cleanup` from `DEFAULT_CONFIG`, their 14
   getters (`get_worker_poll_*`, `get_model_sync_*`, `get_download_*`,
   `get_modal_*`, `get_jobs_cleanup_*`), `SECTION_LEAF_ALLOW_LISTS` entries,
   `_validate_config` branches, the `SettingsUpdate` fields for `worker` and
   `jobs_cleanup`, the settings-schema entries, the `config.json` keys, and
   the Settings UI's `jobs_cleanup` group. Current `SettingsUpdate`
   (`api/routes/settings.py`) accepts exactly six sections: `jobs`, `api`,
   `generator`, `ai`, `image_processing`, `roleplay`; a PUT naming any of the
   five removed sections is now a **422** (`extra="forbid"`), where the docs
   said `worker`/`jobs_cleanup` answered 200.
   → Rewrite the intro (lines 8–27), precedence note, validation paragraph,
   and delete the five section headings/tables; keep one removal note.
2. **`docs/config.md`'s CORS row still inverts precedence.** "`api.cors_origins` …
   The compose stack passes its own literal, which is the one that governs it"
   — compose uses `${COMFY_CORS_ORIGINS:-[…]}`, an interpolated default, so a
   `.env` value wins (fixed in `.env.example` and `docs/deployment.md` last
   pass; this row was missed).
   → Fix the sentence.
3. **`docs/api.md` provider model-delete prose (C1).** "``status`` is
   `"success"` when the request was handled, not when the engine confirmed
   the unlink" — since pass 2 (`api/routes/providers/lifecycle.py`,
   `remove_model_from_provider`), the DB row flips only after a confirmed
   `delete_file`; non-in-process mode, a missing engine, an engine exception
   and a falsy delete all answer **502** with the status unchanged.
   → Rewrite the bullet.
4. **`docs/api.md` files clamp (C4).** "the effective page size is clamped
   to 200 rows" — since pass 2 (`api/routes/files.py`,
   `MAX_ASSETS_PAGE_SIZE = 200`), an output listing with `limit > 200` is
   rejected **400** (`field: "limit"`); the `models/<type>` branch still
   pages to 500.
   → Rewrite.
5. **`docs/api.md` clear-all jobs (C-4).** "`DELETE /api/jobs`: Delete all
   jobs." — `job_service.clear_all_jobs` now refuses (400) while any
   PENDING/active job exists and deletes terminal rows only.
   → Rewrite the bullet.
6. **`docs/api.md` dated route counts.** The header paragraph still says
   "(as of 2026-11-19: 302 paths / 390 operations)" while the generated block
   says 303/391 (confirmed by `tests/test_app_boot_smoke.py`, which pins
   303 paths / 391 operations for `/api/jobs/stats/costs`).
   → Drop the dated parenthetical.
7. **`docs/scripts.md` beam check.** "the Beam check only fails on a missing
   `beam` CLI … so `check beam` can exit 0 without credentials" — since C3
   (`scripts/deploy.sh::check_beam`), the check also fails when no
   `BEAM_API_KEY` resolves and no token exists in the beam CLI config.
   → Rewrite.
8. **`docs/backend.md` "Flagged configuration"** still presents the five
   removed sections as "present but not fully wired" (lines 414–418).
   → Replace with a removal note (what was removed, PUT now 422s, leftover
   `config.json` keys load harmlessly unread).
9. **Audit pointers stale.** `AGENTS.md` and `docs/STATUS.md` name
   `audit-2026-12-04.md` as the newest maintenance audit and 2,179/253
   frontend; `docs/STATUS.md`'s "Verified state" still carries the 12-05
   numbers (4,610/7 with an env-contract failure that no longer exists).
   → Point at `audit-2026-12-06.md` + this audit; restate measured numbers.

No edit needed (verified correct): `max_agentic_narrations` removal note
(C6, migration 117); orphan script-trio deletion notes (`8534e378` scrubbed
scripts.md/backend.md); `.env.example` defaults fixed last pass
(`COMFY_DB_POOL_RECYCLE=3600`, `COMFY_MODEL_AVAILABILITY_TTL_SECONDS=5.0`,
`COMFY_PROVIDER_CAPABILITY_CACHE_TTL_SECONDS=1800.0` all match code);
`get_job_5xx_max_retries` naming; `deploy.sh --help` header lines 2–30 in
`docs/scripts.md`; dead frontend trio references; KV-cache/smart-continuation
docs (no doc ever described them).

## 2. Missing Coverage

1. **`GET /api/jobs/stats/costs` has no prose.** The generated index lists
   it; the Jobs prose lists only `/stats/summary`, and there is no
   `?by=provider` parameter on summary (shipped shape is the sibling
   endpoint: per-provider `{jobs, completed, failed, cost_cents, timed,
   duration_seconds}` over the whole table plus `totals`).
   → Bullet in the Jobs section.
2. **Voices `voice_preset` field undocumented.** `VoiceModelCreate` /
   `VoiceModelUpdate` accept it (Qwen3 preset timbre, e.g. `friendly`);
   create previously 422'd (`extra="forbid"`), update silently dropped it.
   The Voices page round-trips it in the edit form.
   → Prose in the Voices section + one line in `docs/frontend.md`.
3. **Lorebook entries pagination undocumented.** `GET …/entries` now takes
   `offset` (default 0) alongside `limit` (default 1000, 1–2000, over-limit
   is a 422 not a clamp); entries past 2000 are reachable via `offset`.
   → Expand the bullet.
4. **`PUT /api/settings/system-prompts` semantics undocumented (B-13).**
   Unknown block keys → **400** listing dropped and accepted keys (nothing
   persisted); an explicit empty value clears the block to its default;
   the success response includes `cleared`.
   → Prose in the Settings section.
5. **Asset move/copy refusal undocumented (B-7).**
   `POST /api/v2/assets/{id}/move` (and `copy_file: true`) now refuse with
   **400** when the destination exists and is not the source itself, instead
   of truncating/overwriting.
   → Prose in the Assets section.
6. **Explicit-null guard list incomplete.** `docs/api.md` names character,
   scenario, voice, persona; guards now also cover stories, worlds,
   memories, locations, lorebooks (`name`), lorebook entries
   (`keys`/`content`), prompts (`name`/`text`/`category`/`favorite` —
   `tags: null` is stored, nullable JSON), collections (`name`/`color`).
   → Expand the list.
7. **`querySignalInvariants` guard row missing** from `docs/README.md`.
   The sweep covers `hooks/`, `components/`, `pages/` (not whole `src/`;
   `api/`, `store/`, `utils/`, `constants/` unswept) with two named
   no-request exemptions and an empty signal-pending table.
   → Guard-table row.
8. **Beam TTS inline-audio flow undocumented (C-1).** The Beam deployable
   bounded-reads the clip (12 MiB default) and returns base64 `data`; the
   engine passes it through in `completed` outputs and the backend writes
   it to disk directly. The deploy-time knob table omits
   `BEAM_TTS_MAX_INLINE_BYTES`.
   → One paragraph in `deployables/README.md` + knob row. (Live Beam run
   unverified — no credentials here; code + unit test only.)

## 3. Structural Problems

None. No reorganisation proposed; the existing page split still matches the
code. (`docs/.agent/project-map.md` remains unmaintained and untouched —
see §4.7.)

## 4. Found While Documenting (code, not fixed)

1. **`DIRECTOR_TIER3_SCHEMA` still has zero callers**
   (`services/decision_schema.py`). Carried from 12-05 §4.1; unchanged.
2. **`response_format` honoured by 2 of 4 LLM transports.** OpenAI-compat
   and Google send it; `ModalLlamaCPPEngine` and the `external_worker`
   runtime drop it silently. Carried; unchanged.
3. **`remote_agent/provider_core/utils.py::get_safe_path` docstring
   contradicts the code.** The docstring says "Returns the resolved
   absolute path"; after `0a657b82` the function returns the *logical* path
   after realpath containment checks on both sides. A doc-comment fix is in
   scope for a code pass, not this one. (The carried "logical-only
   containment" item is closed: containment is now `os.path.realpath`-based
   on both sides, C7.)
4. **Leftover code references to deleted voice-clone support:**
   `hybrid_engine.py` still lists `"QwenTTSVoiceClone"` in `tts_node_types`;
   `modal_tts_engine.py` carries a matching comment. `build_voice_clone_workflow`
   itself is deleted (`8534e378`).
5. **Stale comment in `frontend_v2/src/pages/Settings.jsx`** referencing
   "`downloads.auto_remove_delay` in config.json" — the `downloads` section
   no longer exists. Code comment, flagged, not fixed here.
6. **MetricsManager collectors persist on `/metrics`** with no recording
   callers for ten families (the ten recording methods were deleted in
   `1b26650f`; the collectors remain registered at import). Docs make only
   generic `/metrics` claims, so nothing is stale in prose; recorded here
   because the 12-05 formulation ("ten methods have zero callers") is now
   inaccurate as phrased.
7. **`docs/.agent/project-map.md` is unmaintained and now carries WIP**
   (modified in the working tree by the other session; line 269 still says
   `build_voice_clone_workflow` "has no caller" — it is deleted). Already
   flagged unmaintained in `docs/README.md`; left untouched.
8. **Suite-count disagreement between audits.** Maintenance audit 12-06 §5
   claims 4,651 backend / 2,182 frontend at HEAD; this pass measures
   4,588 (4,595 collected) / 2,174 at the same HEAD. One of the counts was
   taken on a different tree. Flagged for the maintainer; docs here use the
   measured numbers.
9. **Another session's uncommitted WIP (not documented as shipped).**
   `client.js`: server-anchored clock (`noteServerClock` parses the HTTP
   `Date` header, `serverNow()` exported, resync threshold 2000 ms);
   `JobCard.jsx`/`JobDetailsModal.jsx` switched elapsed-time rendering to
   it; `clientClock.test.js` (untracked, 3 tests). At committed HEAD elapsed
   times use the local clock. Also `provider_client.py` is modified — not
   inspected by this pass beyond noting it must not be swept into a docs
   commit.
10. **Carried, unchanged:** `comics/comics` output-path duplication;
    `reader.html` data-URI size; `GET /api/files` models-branch behaviour;
    `useModelDirectories` truncates past 20,000 entries; failed
    newest-gallery refresh is only a `console.warn`; `llm_trace` write-only;
    `default_context_budget` not reached on the two main paths;
    `stream_options={"include_usage": True}` sent unconditionally;
    `tool_choice: "none"` whenever `response_format` is present; no tests
    for `queue_priority` claim order, `_llm_fallback_models` advancement, or
    the context-length retry loop.

Closed since 12-05 (do not re-flag): `COMFY_WARM_LOCAL_MODELS` in
`.env.example`; `PYTEST_CURRENT_TEST` env-contract failure (allowlisted);
`deploy.sh check beam` exit-0 (C3); remote `/models` fabricated
`{"id": "default"}` (C2 — the backend `available-models` placeholder at
`docs/api.md` is a different endpoint and unchanged); `DELETE
/providers/{id}/models` success-on-failure (C1); `GET /api/files` silent
clamp (C4); `max_agentic_narrations` (C6, migration 117); lorebook entries
1,000 cap with no offset (I-5); inert settings groups (deleted, `23410d40`);
orphan script trio + voice-clone builder (deleted, `8534e378`);
`get_safe_path` logical-only containment (C7); ten MetricsManager recording
methods (deleted, `1b26650f`).

## 5. Plan

| File | Action | Why |
|---|---|---|
| `docs/.audit/docs-audit-2026-12-06.md` | create | this record |
| `docs/config.md` | edit | remove five deleted sections; acceptance list; CORS row (§1.1, §1.2) |
| `docs/api.md` | edit (prose only) | C1, C4, C-4 bullets; dated counts; `/stats/costs`; `voice_preset`; entries `offset`; system-prompts 400/clear; asset-move refusal; null-guard list (§1.3–1.6, §2.1–2.6) |
| `docs/scripts.md` | edit | `check beam` failure behaviour (§1.7) |
| `docs/backend.md` | edit | "Flagged configuration" removal note (§1.8) |
| `docs/frontend.md` | edit | one Voices/`voice_preset` line (§2.2) |
| `docs/README.md` | edit | `querySignalInvariants` guard row (§2.7) |
| `deployables/README.md` | edit | Beam TTS inline audio + `BEAM_TTS_MAX_INLINE_BYTES` knob (§2.8) |
| `AGENTS.md` | edit | audit pointers + measured counts (§1.9) |
| `docs/STATUS.md` | edit | newest-audit pointers + Verified-state numbers (§1.9) |
| `CHANGELOG.md` | edit | 2026-12-06 section |
| `docs/api.md` generated block | none | regenerated: 303 paths, no diff |

## 6. Progress

- [x] Audit (this file)
- [x] `docs/config.md`
- [x] `docs/api.md`
- [x] `docs/scripts.md`, `docs/backend.md`, `docs/frontend.md`, `docs/README.md`, `deployables/README.md`
- [x] `AGENTS.md`, `docs/STATUS.md`, `CHANGELOG.md`
- [x] Re-run `generate_api_docs.py`, contract tests, link check; commit on a local branch and merge to master (no push)

## 7. Result

All planned edits applied. Documentation only — no source, config or test
file was changed.

| Check | Result |
|---|---|
| `generate_api_docs.py` | 303 paths, **no generated-block diff** (prose-only edits) |
| Contract set (api_docs, env, deployable, frontend paths, provider_core) | **67 passed, 1 skipped** |
| Project `.md` links | 58 files, **0 broken** |
| Backend full suite | 4,588 passed / 7 skipped (clean HEAD worktree; §0) |
| Frontend `bun run test` | 2,174 passed / 254 files (clean HEAD worktree; §0) |
| `ruff check .` | not re-run — no source touched |

### Flagged for a decision, not fixed

§4.1–4.10: `DIRECTOR_TIER3_SCHEMA` callerless; `response_format` dropped by
2 of 4 transports; `get_safe_path` docstring contradicts the realpath code;
leftover `QwenTTSVoiceClone` node-type string; stale `downloads.*` comment
in `Settings.jsx`; `/metrics` collectors with no recording callers; the
unmaintained project-map (carrying the other session's WIP); the 4,651 vs
4,588 suite-count disagreement (§4.8); the other session's uncommitted
WIP (§4.9); and the carried list in §4.10.
