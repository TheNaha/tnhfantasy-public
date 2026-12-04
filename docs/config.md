# Configuration reference — `config.json` settings leaves

`.env.example` is the canonical reference for every `COMFY_*` environment variable
(the infra/secrets layer, highest precedence). This page covers the second
layer: the leaves of `DEFAULT_CONFIG` in `backend_v2/config.py`, persisted to
`config.json`.

**Not every leaf is writable through the Settings UI.** `PUT /api/settings`
accepts exactly the sections declared on `SettingsUpdate` in
`backend_v2/api/routes/settings.py`: `worker`, `jobs`, `api`, `generator`, `ai`,
`image_processing`, `roleplay`, `jobs_cleanup`. `model_sync`, `downloads` and
`modal` are **not** on that model (and `modal` is marked `readonly` in
`GET /api/settings/schema`), so a PUT naming them is a 422. Change those by
editing `config.json` and restarting.

**Not every leaf is consumed, either.** `worker`, `model_sync`, `downloads`,
`modal` and `jobs_cleanup` each have getters, validation and persistence, but no
production code calls those getters — the queue's idle wait follows a fixed
ladder (`_IDLE_BACKOFF_SECONDS` in `services/job_queue.py`) rather than
`worker.poll_interval`, reconciliation uses
`IN_PROCESS_RECONCILE_INTERVAL_SECONDS` (7200) rather than
`model_sync.reconciliation_interval`, and the Modal deployables own their own
timeouts. `worker` and `jobs_cleanup` are on `SettingsUpdate`, so a PUT naming
them answers 200 and changes nothing at runtime; `model_sync`, `downloads` and
`modal` are not on the model, so a PUT naming them is a 422. The sections below
mark each leaf group accordingly; do not treat a value there as a knob until
something reads it. (`docs/maintenance/audit-2026-11-22.md` §6.3.)

## Precedence (highest to lowest)

1. `COMFY_*` environment variables — **only for the leaves a getter actually
   guards**, i.e. the entries of `ENV_VAR_OVERRIDES` in `backend_v2/config.py`
   (`jobs.timeout`, `jobs.max_retries`, `jobs.retry_base_delay`,
   `jobs.retry_max_delay`, `api.cors_origins`, `api.gzip_minimum_size`) plus
   `jobs.5xx_max_retries`. `worker.*`, `model_sync.*`, `downloads.*` and
   `modal.*` have **no** environment form.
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
`system_prompts` only. The other sections (`worker`, `jobs`, `model_sync`,
`roleplay`, `downloads`, `modal`, `api`, `jobs_cleanup`, `image_processing`)
range-check the keys they know about but deep-merge anything else — a
misspelled leaf there persists silently.

Range rules live in `_validate_config`. `null` clears an optional override;
`""` on `generator.default_checkpoint` means "unset" and falls back to
`DEFAULT_CHECKPOINT` (`sd_xl_base_1.0.safetensors`).

`jobs_cleanup.*` is a documented exception: the leaves exist, are validated and
persisted, but nothing consumes them — the `jobs` table is not pruned by any
scheduled job today. `run_data_cleanup()` prunes provider-state artifacts,
stale providers and orphaned models only, and stale-provider pruning is itself
a no-op until something writes `config["_server_last_seen_at"]`. See
`docs/maintenance/audit-2026-11-09.md` finding F1.

## Section: `worker`

| Leaf | Type | Default | Range / rule | Purpose |
|---|---|---|---|---|
| `poll_interval` | float | `0.3` | `> 0` | Seconds the job-queue worker loop sleeps between polls. |
| `retry_delay` | int | `5` | `>= 0` | Seconds between job-retry attempts. |
| `poll_limit` | int | `50` | `> 0` | Max jobs fetched per poll cycle. |

Env overrides: none of these have a `COMFY_*` form; they live only in
`config.json`. **None is consumed**: the queue's idle wait follows a fixed
ladder (`_IDLE_BACKOFF_SECONDS`, 1 → 2 → 4 → 5 s, in `services/job_queue.py`),
and `get_worker_poll_interval()` /
`get_worker_retry_delay()` / `get_worker_poll_limit()` have no production caller.

## Section: `jobs`

| Leaf | Type | Default | Range / rule | Purpose |
|---|---|---|---|---|
| `max_concurrent` | int | `5` | `> 0` | Max concurrent jobs the queue runs. Editable in Settings but enforced only through the job-runner; lowering it does not throttle a job already in flight. |
| `timeout` | int | `3600` | `> 0` | Client-side stream timeout for image jobs, seconds. Env override: `COMFY_JOB_TIMEOUT`. Do not set below the worker's own limit or a still-running workflow is abandoned. |
| `max_retries` | int | `3` | `>= 0` | Max retries for a failed job. Env override: `COMFY_JOB_MAX_RETRIES`. |
| `5xx_max_retries` | int | `1` | — | Max retries specifically for 5xx provider errors. Env override: `COMFY_5XX_MAX_RETRIES` (read by `get_jobs_5xx_max_retries`, but not listed in `ENV_VAR_OVERRIDES` and not exposed in the Settings schema). |
| `retry_base_delay` | float | `1.0` | `> 0` | Base seconds for the exponential backoff (`job_runner.maybe_retry_current_provider`). Env override: `COMFY_JOB_RETRY_BASE_DELAY`. |
| `retry_max_delay` | float | `60.0` | `> 0` | Cap on the backoff delay. Env override: `COMFY_JOB_RETRY_MAX_DELAY`. |

`jobs.llm` (per-task-type overrides, merged over the top-level job settings):

| Leaf | Type | Default | Range / rule | Purpose |
|---|---|---|---|---|
| `timeout` | int | `180` | `>= 1` | LLM job timeout. |
| `max_retries` | int | `2` | `>= 0` | LLM job max retries. |
| `stagger_delay` | float | `2.0` | `>= 0` | Stagger between LLM failover attempts. |

## Section: `model_sync`

Not writable through `PUT /api/settings`, and no `COMFY_*` variable reaches any
of these leaves — `get_model_sync_interval()` and friends read `config.json`
directly. **Nothing consumes them either**: the reconciliation timer uses
`IN_PROCESS_RECONCILE_INTERVAL_SECONDS` (7200) from
`services/in_process_reconciliation.py`, and the getters have no production
caller.

| Leaf | Type | Default | Range / rule | Purpose |
|---|---|---|---|---|
| `interval` | int | `300` | `> 0` | Model-sync interval, seconds. |
| `retry_delay` | int | `10` | `>= 0` | Retry delay after a sync failure. |
| `reconciliation_interval` | int | `120` | — | Model-reconciliation interval. |

## Section: `roleplay`

| Leaf | Type | Default | Purpose |
|---|---|---|---|
| `label_speakers` | bool | `true` | Prefix each speaking turn with the speaker's name; noise in single-character chats, the only turn discriminator in multi-character ones. |
| `narrator_prefix` | string | `"[Narration]"` | Prefix for narrator turns. Never sent as `role: "system"` (providers that concatenate system messages would bury narration at the end of instructions). |
| `image_prefix` | string | `"[Scene]"` | Prefix for image turns, kept in position so the model knows an illustration happened where it happened. |

## Section: `downloads`

Not writable through `PUT /api/settings`; no env override — `get_download_chunk_size()`
and `get_download_auto_remove_delay()` read `config.json`. **No production caller
reads either**, so the values are inert; downloads use their own constants in the
model-downloader engines.

| Leaf | Type | Default | Range / rule | Purpose |
|---|---|---|---|---|
| `chunk_size` | int | `8192` | `> 0` | Bytes per download chunk. |
| `auto_remove_delay` | int | `5` | `>= 0` | Seconds before a downloaded model file is auto-removed. |

## Section: `modal`

Read-only in the Settings schema (`GET /api/settings/schema` marks it
`readonly`), not accepted by `PUT /api/settings`, and with no env override —
`get_modal_timeout()` and friends read `config.json`. **Nothing consumes them**:
the Modal deployables own their own timeouts and container settings, and the
backend cannot import `deployables/`.

| Leaf | Type | Default | Range / rule | Purpose |
|---|---|---|---|---|
| `timeout` | int | `300` | `> 0` | Modal call timeout. |
| `max_containers` | int | `1` | `> 0` | Max concurrent Modal containers. |
| `scaledown_window` | int | `5` | `>= 0` | Modal scale-down window. |

The removed `modal.vllm` block (gpu_type / timeout_seconds / max_model_len) is
deliberately absent: nothing read it, and the LLM Modal engine reads its own
`MODAL_VLLM_*` environment variables instead.

## Section: `api`

Two leaves here are bound once at import, in `api/app_setup.py` (`CORSMiddleware`
and `GZipMiddleware`). `PUT /api/settings` accepts a change to either and
answers 200, but **nothing takes effect until the process restarts** — they are
listed in `RESTART_REQUIRED_PATHS` and the Settings UI surfaces that.

| Leaf | Type | Default | Range / rule | Purpose |
|---|---|---|---|---|
| `gzip_minimum_size` | int | `1000` | `>= 0` | Responses below this many bytes are not gzipped. Env override: `COMFY_GZIP_MINIMUM_SIZE`. |
| `cors_origins` | list of strings | six origins | — | Every origin the stack is reached on; port and scheme matter (e.g. `https://100.150.0.4` does not match `http://100.150.0.4:5174`). Omitting the frontend's direct origin makes socket.io return 400 and realtime stays dead while HTTP looks fine. Env override: `COMFY_CORS_ORIGINS`. The compose stack passes its own literal, which is the one that governs it — see `docs/deployment.md`. |

The default list:
`http://localhost:5174`, `http://localhost:8002`, `http://127.0.0.1:5174`,
`https://comfy.lan.thenaha.my.id`, `https://100.150.0.4`,
`http://100.150.0.4:5174`.

## Section: `jobs_cleanup`

| Leaf | Type | Default | Range / rule | Consumed? |
|---|---|---|---|---|
| `max_age_hours` | int | `24` | `> 0` | No (F1 — see above) |
| `auto_cleanup` | bool | `false` | boolean | No (F1 — see above) |
| `cleanup_interval` | int | `3600` | `> 0` | No (F1 — see above) |

These are validated and persisted through Settings but `run_data_cleanup()`
prunes provider-state artifacts, stale providers, and orphaned models only —
never old jobs. Flagged for operator decision because enabling consumption
deletes user data.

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
| `maxContextTokens` | int | `4096` | 1024–32768 | Global chat context budget. |
| `temperature` | float | `0.8` | 0–2 | Default sampling temperature. |
| `top_p` | float \| null | `null` | 0–1 | Nucleus sampling; `null` = engine default. |
| `max_output_tokens` | int \| null | `null` | 1–131072 | Output cap; `null` = engine default. |
| `frequency_penalty` | float \| null | `null` | −2–2 | Repetition penalty; `null` = engine default. |
| `presence_penalty` | float \| null | `null` | −2–2 | Topic-repetition penalty; `null` = engine default. |
| `idleSimEnabled` | bool | `false` | boolean | Idle simulation (autonomous character activity while away). Registration switch `COMFY_IDLE_SIM_ENABLED` checked at startup; interval overridden by `COMFY_IDLE_SIM_INTERVAL_SECONDS`. |
| `idleSimIntervalSeconds` | int | `600` | `>= 1` | Idle-simulation tick interval. |
| `ragEnabled` | bool | `true` | boolean | Whether RAG/semantic memory search is enabled. |
| `ragMaxDistance` | float | `0.6` | 0–2 | Cosine-distance cutoff for semantic retrieval (0 identical, 1.0 orthogonal, 2.0 opposite). Above this is noise. |
| `memoryExtractionEnabled` | bool | `true` | boolean | Whether a chat reply may enqueue the paid background memory-extraction call. |

The four sampler-override leaves (`top_p`, `max_output_tokens`,
`frequency_penalty`, `presence_penalty`) are **not present in
`DEFAULT_CONFIG`** — absent/`null` means "engine default", and the frontend
writes `null` to clear one. Frontend-only leaf: `ttsEnabled`.

## Section: `system_prompts`

Fixed system-prompt blocks the code looks up by name (allow-listed in
`SYSTEM_PROMPT_KEYS`). Each key maps to a prompt template string:

- Roleplay & Core Dialogue: `roleplay_default`, `narrator`,
  `suggest_instruction`, `chat_impersonate`, `chat_scene_illustrate`
- Story Sandbox: `story_continue_default`, `story_action_rewrite`,
  `story_action_expand`, `story_action_summarize`, `story_illustrate`,
  `story_parse`, `story_compile`
- Memory & World Vault: `memory_extraction`, `world_onboarding`,
  `world_lore_enrich`, `world_crossover`, `world_tick`, `vision_avatar_analysis`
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
- `backend_v2/config.py` — `DEFAULT_CONFIG`, `Settings`, `update_config`,
  `reset_config`, `SECTION_LEAF_ALLOW_LISTS`, `_validate_config`.
- `docs/deployment.md` — `COMFY_CONFIG_PATH` and the production config.json
  durability pitfall.
- `docs/maintenance/audit-2026-11-09.md` — finding F1 (`jobs_cleanup` never
  consumed) and F3 (`charGen*` prompts hardcoded/duplicated in the frontend).
