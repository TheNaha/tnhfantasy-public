# Configuration reference — `config.json` settings leaves

`.env.example` is the canonical reference for every `COMFY_*` environment variable
(the infra/secrets layer, highest precedence). This page covers the second
layer: the leaves of `DEFAULT_CONFIG` in `backend_v2/config.py`, persisted to
`config.json`.

**Not every leaf is writable through the Settings UI.** `PUT /api/settings`
accepts exactly the six sections declared on `SettingsUpdate` in
`backend_v2/api/routes/settings.py`: `jobs`, `api`, `generator`, `ai`,
`image_processing`, `roleplay`. A PUT naming any other section is a 422
(`extra="forbid"`).

Five sections that used to exist — `worker`, `model_sync`, `downloads`,
`modal` and `jobs_cleanup` — were removed on 2026-12-06 (pass-2 sweep,
commit `23410d40`) together with their getters, validation branches,
settings-schema entries and the one Settings UI group. Nothing in
production read them: the queue's idle wait follows the fixed
`_IDLE_BACKOFF_SECONDS` ladder in `services/job_queue.py`,
`IN_PROCESS_RECONCILE_INTERVAL_SECONDS` (7200) drives reconciliation, and
the Modal deployables own their own timeouts. A `config.json` that still
carries those keys keeps loading (the loader deep-merges over
`DEFAULT_CONFIG` and nothing reads the leftovers); a PUT naming them 422s.
The old per-section tables are gone because the leaves are gone — the
historical record is in `docs/.audit/docs-audit-2026-11-22.md` §6.3 and
`docs/maintenance/audit-2026-11-09.md` finding F1 (`jobs_cleanup` was never
consumed; `run_data_cleanup()` prunes provider-state artifacts, stale
providers and orphaned models only, never old jobs).

## Precedence (highest to lowest)

1. `COMFY_*` environment variables — **only for the leaves a getter actually
   guards**, i.e. the entries of `ENV_VAR_OVERRIDES` in `backend_v2/config.py`
   (`jobs.timeout`, `jobs.max_retries`, `jobs.retry_base_delay`,
   `jobs.retry_max_delay`, `api.cors_origins`, `api.gzip_minimum_size`) plus
   `jobs.5xx_max_retries`.
2. `config.json` — runtime-editable via the Settings UI for the sections above,
   written atomically
3. `DEFAULT_CONFIG` in `backend_v2/config.py` — compiled-in fallback

The loader deep-merges `config.json` over `DEFAULT_CONFIG`, so a file that
omits a leaf keeps the compiled-in default. `config.json` defaults to
`backend_v2/config.json`; `COMFY_CONFIG_PATH` overrides it (Compose sets
`/data/config.json`, on the durable bind mount, so Settings UI changes survive
container recreates — without the override the container's own writable layer is
used and every change is lost on recreate).

## How validation works

An unknown **section** in `PUT /api/settings` is a 422 (`SettingsUpdate` sets
`extra="forbid"`; pydantic's default would have dropped it and answered 200).
Inside a section, an unknown **leaf** becomes a domain `ValidationError` → 400.

Leaf allow-listing against `SECTION_LEAF_ALLOW_LISTS` is enforced by
`_reject_unknown_leaves`, which runs for `jobs.llm`, `ai`, `generator` and
`system_prompts` only. The other sections (`jobs`, `roleplay`, `api`,
`image_processing`) range-check the keys they know about but deep-merge
anything else — a misspelled leaf there persists silently.

Range rules live in `_validate_config`. `null` clears an optional override;
`""` on `generator.default_checkpoint` means "unset" and falls back to
`DEFAULT_CHECKPOINT` (`sd_xl_base_1.0.safetensors`).

## Section: `jobs`

| Leaf | Type | Default | Range / rule | Purpose |
|---|---|---|---|---|
| `max_concurrent` | int | `5` | `> 0` | Max concurrent jobs the queue runs. Editable in Settings but enforced only through the job-runner; lowering it does not throttle a job already in flight. |
| `timeout` | int | `3600` | `> 0` | Client-side stream timeout for image jobs, seconds. Env override: `COMFY_JOB_TIMEOUT`. Do not set below the worker's own limit or a still-running workflow is abandoned. |
| `max_retries` | int | `3` | `>= 0` | Max retries for a failed job. Env override: `COMFY_JOB_MAX_RETRIES`. |
| `5xx_max_retries` | int | `1` | — | Max retries specifically for 5xx provider errors. Env override: `COMFY_5XX_MAX_RETRIES` (read by `get_job_5xx_max_retries`, but not listed in `ENV_VAR_OVERRIDES` and not exposed in the Settings schema). |
| `retry_base_delay` | float | `1.0` | `> 0` | Base seconds for the exponential backoff (`job_runner.maybe_retry_current_provider`). Env override: `COMFY_JOB_RETRY_BASE_DELAY`. |
| `retry_max_delay` | float | `60.0` | `> 0` | Cap on the backoff delay. Env override: `COMFY_JOB_RETRY_MAX_DELAY`. |

`jobs.llm` (per-task-type overrides, merged over the top-level job settings):

| Leaf | Type | Default | Range / rule | Purpose |
|---|---|---|---|---|
| `timeout` | int | `180` | `>= 1` | LLM job timeout. |
| `max_retries` | int | `2` | `>= 0` | LLM job max retries. |
| `stagger_delay` | float | `2.0` | `>= 0` | Stagger between LLM failover attempts. |

## Section: `roleplay`

| Leaf | Type | Default | Purpose |
|---|---|---|---|
| `label_speakers` | bool | `true` | Prefix each speaking turn with the speaker's name; noise in single-character chats, the only turn discriminator in multi-character ones. |
| `narrator_prefix` | string | `"[Narration]"` | Prefix for narrator turns. Never sent as `role: "system"` (providers that concatenate system messages would bury narration at the end of instructions). |
| `image_prefix` | string | `"[Scene]"` | Prefix for image turns, kept in position so the model knows an illustration happened where it happened. |

## Section: `api`

Two leaves here are bound once at import, in `api/app_setup.py` (`CORSMiddleware`
and `GZipMiddleware`). `PUT /api/settings` accepts a change to either and
answers 200, but **nothing takes effect until the process restarts** — they are
listed in `RESTART_REQUIRED_PATHS` and the Settings UI surfaces that.

| Leaf | Type | Default | Range / rule | Purpose |
|---|---|---|---|---|
| `gzip_minimum_size` | int | `1000` | `>= 0` | Responses below this many bytes are not gzipped. Env override: `COMFY_GZIP_MINIMUM_SIZE`. |
| `cors_origins` | list of strings | six origins | — | Every origin the stack is reached on; port and scheme matter (e.g. `https://100.150.0.4` does not match `http://100.150.0.4:5174`). Omitting the frontend's direct origin makes socket.io return 400 and realtime stays dead while HTTP looks fine. Env override: `COMFY_CORS_ORIGINS`. Compose passes
`${COMFY_CORS_ORIGINS:-[…]}` — an interpolated default — so a value set in
`.env` **wins** over the compose literal (`10.10.0.1` list); the two lists
name a different mesh address, which is why the governed one matters. See
`docs/deployment.md`. |

The default list:
`http://localhost:5174`, `http://localhost:8002`, `http://127.0.0.1:5174`,
`https://comfy.lan.thenaha.my.id`, `https://100.150.0.4`,
`http://100.150.0.4:5174`.

## Section: `image_processing`

`thumbnail_format` and `thumbnail_directory` are **not** in
`GET /api/settings/schema` and nothing in the frontend reads them — set those two
by editing `config.json`.

| Leaf | Type | Default | Range / rule | Purpose |
|---|---|---|---|---|
| `thumbnail_sizes` | object | `{"medium": 512}` | object | Thumbnail size presets. |
| `thumbnail_format` | string | `"webp"` | non-blank string | Thumbnail image format. |
| `thumbnail_quality` | int | `90` | 1–100 | Thumbnail JPEG/WebP quality. |
| `thumbnail_directory` | string | `"thumb"` | non-blank string | Subdirectory for thumbnails under the asset output tree. |
| `output_date_hierarchy` | bool | `true` | boolean | Partition output images under `YYYY/MM/DD/`. |
| `embed_metadata_in_png` | bool | `true` | boolean | Embed generation metadata in PNG sidecars. An editable Settings toggle the PNG writer consults. |
| `blurhash_components_x` | int | `4` | 1–9 | Blurhash X components. |
| `blurhash_components_y` | int | `3` | 1–9 | Blurhash Y components. |
| `blurhash_resize_max` | int | `64` | `> 0` (schema 16–1000) | Blurhash resize max dimension. |

## Section: `generator`

| Leaf | Type | Default | Purpose |
|---|---|---|---|
| `default_checkpoint` | string | `sd_xl_base_1.0.safetensors` | Default ComfyUI checkpoint. `""` means unset → falls back to `DEFAULT_CHECKPOINT`. Env: none; resolved through `resolve_default_checkpoint()`. |
| `preview_method` | string | `"auto"` | `"auto"` for live preview, `"none"` for max speed, `"taesd"` for the tiny autoencoder. |
| `live_preview` | bool | `true` | Whether live preview is enabled (overridden by `preview_method == "none"`). |

## Section: `ai`

| Leaf | Type | Default | Range / rule | Purpose |
|---|---|---|---|---|
| `maxContextTokens` | int | `4096` | 1024–32768 (`config.py` validation; the settings schema and the LLM Studio slider agree at 32768 since 2026-12-10 B-37). The **per-chat** `max_context_tokens` bound remains 1024–2000000 (`chats.py`) — the two bounds differ by design (global default vs per-chat override); see `docs/.audit/docs-audit-2026-12-11.md` §4 | Global chat context budget. |
| `temperature` | float | `0.8` | 0–2 | Default sampling temperature. |
| `top_p` | float \| null | `null` | 0–1 | Nucleus sampling; `null` = engine default. |
| `max_output_tokens` | int \| null | `null` | 1–131072 | Output cap; `null` = engine default. |
| `frequency_penalty` | float \| null | `null` | −2–2 | Repetition penalty; `null` = engine default. |
| `presence_penalty` | float \| null | `null` | −2–2 | Topic-repetition penalty; `null` = engine default. |
| `idleSimEnabled` | bool | `false` | boolean | Idle simulation (autonomous character activity while away). Registration switch `COMFY_IDLE_SIM_ENABLED` checked at startup; interval overridden by `COMFY_IDLE_SIM_INTERVAL_SECONDS`. |
| `idleSimIntervalSeconds` | int | `600` | `>= 1` | Idle-simulation tick interval. |
| `ragEnabled` | bool | `true` | boolean | Whether RAG/semantic memory search is enabled. |
| `ragMaxDistance` | float | `0.6` | 0–2 | Cosine-distance cutoff for semantic retrieval (0 identical, 1.0 orthogonal, 2.0 opposite). Above this is noise. Note the code-level fallback when the config read itself fails is tighter: `0.48` (`rag_pipeline._RAG_MAX_DISTANCE_FALLBACK`). |
| `memoryExtractionEnabled` | bool | `true` | boolean | Whether a chat reply may enqueue the paid background memory-extraction call. |
| `enrichmentDepth` | string | `"balanced"` | `fast` \| `balanced` \| `deep` | World Architect card-enrichment depth: `fast` skips per-field fills and the dedicated schedules pass; `deep` also creates secondary-NPC character rows at commit. |
| `enrichmentTemperature` | float | `0.35` | 0–2 | Temperature for enrichment LLM calls (the `_run_field_text` 0.4/0.7 retry pair is exempt). |
| `enrichmentMaxOutputTokens` | int | `0` | 0–1048576 (`config.py` validation); settings schema `min 0 / max 32768` ("0 = pipeline default") | Pipeline-default sentinel since the overhaul: enrichment budgets now derive from the resolved model's `effective_limits().max_output_tokens` (fallback 16384, blueprint floor 4096), not from this leaf. The only remaining backend reader reads `depth`/`use_vision`/`temperature` (`world_onboarding_service._get_enrichment_settings`). The schema-vs-validation max disagreement (32768 vs 1048576) is unverified intent — flagged in `docs/.audit/docs-audit-2026-12-16.md` §4. |
| `enrichmentUseVision` | bool | `true` | boolean | AND-ed with the caller's vision flag for card-import enrichment. |
| `enrichmentAutoGenerateArt` | bool | `false` | boolean | Exposed in the settings schema but **has no consumer at HEAD** (re-verified 2026-12-16: returned by `_get_enrichment_settings`, never read) — art generation is manual via the world's generate-art / location generate-image endpoints. |
| `rerankerEnabled` | bool | `true` | boolean | CPU Cross-Encoder reranker for RAG retrieval (overhaul). Written only via `PATCH /api/v2/rag-studio/reranker` — **not** in the `PUT /api/settings` schema. |
| `rerankerModel` | string | `"cross-encoder/ms-marco-MiniLM-L-6-v2"` | allow-list (`AVAILABLE_CPU_RERANKERS` in `services/reranker_service.py`) | Reranker model id; an arbitrary string would become a download target, hence the allow-list (2026-12-14 B-10). Unknown model → `ValidationError` on PATCH. |
| `rerankerMinScore` | float | `-2.0` | −15–15 (PATCH clamp; `inf`/`nan` → 400) | Minimum cross-encoder score for a retrieved hit to survive reranking. |

The four sampler-override leaves (`top_p`, `max_output_tokens`,
`frequency_penalty`, `presence_penalty`) are **not present in
`DEFAULT_CONFIG`** — absent/`null` means "engine default", and the frontend
writes `null` to clear one. Frontend-only leaf: `ttsEnabled`.

## Section: `system_prompts`

Fixed system-prompt blocks the code looks up by name (allow-listed in
`SYSTEM_PROMPT_KEYS`). Each key maps to a prompt template string.
**Not writable through `PUT /api/settings`** (422): `system_prompts` and
`system_prompt_library` have their own routes
(`api/routes/settings.py` — blocks at `:539-570`, library CRUD at
`:608-685`); the six-section PUT above covers everything else.

- Roleplay & Core Dialogue: `roleplay_default`, `narrator`,
  `suggest_instruction`, `chat_impersonate`, `chat_scene_illustrate`
- Story Sandbox: `story_continue_default`, `story_action_rewrite`,
  `story_action_expand`, `story_action_summarize`, `story_illustrate`,
  `story_parse`, `story_compile`
- Memory & World Vault: `memory_extraction`, `world_onboarding`,
  `onboarding_personality`, `onboarding_scenario`, `onboarding_world_description`,
  `onboarding_location_detail`, `onboarding_mes_example`,
  `onboarding_lore_synthesis`, `world_schedules_enrich`, `world_lore_enrich`,
  `world_crossover`, `world_tick`, `vision_avatar_analysis`,
  `onboarding_scenario_enrich`, `world_art_studio`, `chronicler_handoff`,
  `lorekeeper_consolidate`, `lore_overseer_audit`, `deep_lorebook_domain`,
  `episodic_compress` (41 keys total in `SYSTEM_PROMPT_KEYS`; the last
  seven arrived with the roleplay overhaul)
- Prompt Studio & Expansion: `magic_prompt`
- Character Generator Templates: `charGenDescriptionPrompt`,
  `charGenPersonalityPrompt`, `charGenScenarioPrompt`,
  `charGenFirstMesPrompt`, `charGenMesExamplePrompt`,
  `charGenSystemPromptPrompt`, `charGenVisualTagsPrompt`,
  `charGenEnrichPrompt`

These are fixed keys; the set cannot grow through config. To add a prompt
block, use `system_prompt_library` below.

## Section: `system_prompt_library`

A list (default `[]`) of `{"key", "label", "category", "prompt"}` entries.
The key is what the system looks a block up by; entries are merged into
`get_system_prompt_blocks()` alongside the fixed `system_prompts` keys. This
is the extensible replacement for the old fixed-set design: add, edit, remove
without touching the schema.

## Related

- `.env.example` — every `COMFY_*` env var, code-cited (infra/secrets layer).
- Provider-engine env vars live in `.env.example.provider.engines`, including
  the overhaul additions `BEAM_FAST_GPU_URL` / `BEAM_FAST_GPU_TYPE` (Beam
  fast-tier endpoint/type fallbacks, `engine_factory.py`) and
  `WS_OPEN_ATTEMPTS` (Beam websocket-connect retries, default 3,
  `beam_engine.py`). Deployable-side vars (`MODAL_FAST_GPU_TYPE`,
  `BEAM_GPU_TIMEOUT`, …) are inventoried in `deployables/README.md`.
- `backend_v2/config.py` — `DEFAULT_CONFIG`, `Settings`, `update_config`,
  `reset_config`, `SECTION_LEAF_ALLOW_LISTS`, `_validate_config`.
- `docs/deployment.md` — `COMFY_CONFIG_PATH` and the production config.json
  durability pitfall.
- `docs/maintenance/audit-2026-11-09.md` — finding F1 (`jobs_cleanup` never
  consumed; the section was deleted in the 2026-12-06 pass-2 sweep) and
  F3 (`charGen*` prompts hardcoded/duplicated in the frontend).
