# API Reference

TNHFantasy exposes REST and WebSocket APIs for job lifecycle, model management, providers, and runtime state.

> **The full route index below is generated from the live OpenAPI schema; it**
> **is the source of truth.** The generated block states the live count and is
> rewritten on every regeneration — read it there rather than in this
> paragraph. Regenerate with
> `scripts/generate_api_docs.py` after changing any router;
> `tests/test_api_docs_contract.py` fails on drift. Read `/openapi.json` (or
> `/docs`) for the whole surface.
>
> Every entry in the generated index was checked against `app.openapi()["paths"]` on 2026-11-09,
> after this file was found to carry 26 endpoints that do not exist — two whole
> sections under the wrong URL prefix, plus invented model routes. A green test
> suite says nothing about whether a document matches the code; that check is
> this line, and it is the reason the note is here. The hand-written prose in
> this file is **not** drift-checked (the test only reads the generated block
> between the markers), which is how a stale path count and two phantom socket
> events survived several regenerations.

## Paginated list endpoints

Some list endpoints paginate with `limit`/`offset` query params and return
a `total` count (e.g. `GET /api/v2/chats/{chat_id}/episodes` — default
`limit=100`, max `500`). When a `total` field is present, page through with
increasing `offset` until `offset + returned == total`; the first page is
not the whole list.

## Base URL

The backend is **published on two host addresses, and neither is a wildcard**:
`127.0.0.1:8002` (loopback) and `${COMFY_BACKEND_BIND:-10.10.0.1}:8002` — the
operator's own VPN/LAN address, which is a mesh address on this host. `10.10.0.1`
is the compose default; a `.env` line for `COMFY_BACKEND_BIND` overrides it.

> This paragraph used to say "the backend has **no host port**" and that
> `http://localhost:8002` answers `000`. That was false as of `7a1f1e93`, which
> added the two publishes above, and the doc kept asserting the opposite for
> days. A document that describes a port that is not there is worse than no
> document: it sends the reader looking for a missing service, and it hides a
> real exposure. The *intent* was always right — never publish `0.0.0.0` — and
> it is still enforced: a bare `8002:8002` publishes the entire
> unauthenticated API on every interface the host has, which is how a probe
> deleted 154 rows of job history on 2026-10-01. The publishes are named
> addresses, not wildcards. Verify with `docker compose ps`.

Reach it one of these ways:

| context | base URL |
|---|---|
| browser, through the frontend | `/api` on the frontend's own origin (`http://localhost:5174`, or `https://comfy.lan.thenaha.my.id`) — the Vite/Nginx frontend proxies `/api` to the backend in-process |
| a shell on the host | `http://127.0.0.1:8002`, or `http://${COMFY_BACKEND_BIND}:8002` |
| a shell inside the container | `http://localhost:8002` from `docker compose exec backend_v2`, or from any container on the `tnhfantasy` network |
| a dedicated API hostname | `https://comfy-backend.lan.thenaha.my.id` (Traefik router `comfyui-api`, on the external `proxy` Docker network) |

Which of those is reachable from where is governed by the NetBird ACL on the
reverse proxy. `docs/deployment.md` has the router table.

## Authentication
TNHFantasy is designed for trusted/self-hosted environments. If exposed publicly, enforce authentication at the reverse-proxy layer.

That mitigation is in effect for the shipped compose file, in the sense that
the backend is published only on named addresses — `127.0.0.1:8002` and
`${COMFY_BACKEND_BIND:-10.10.0.1}:8002` — never on a wildcard, and Traefik
reaches it on the `proxy` Docker network under an ACL the reverse proxy
enforces. If you add a host port or a public router, the whole API becomes
unauthenticated and reachable — `PATCH /api/v2/providers/{provider_id}` and
`DELETE /api/jobs` included.

## Idempotency-Key

These endpoints accept an optional `Idempotency-Key` header (nothing else does):

- `POST /api/jobs`
- `POST /api/generate`
- `POST /api/generate/batch`
- `POST /api/v2/chats/{chat_id}/messages`
- `POST /api/v2/chats/{chat_id}/messages/{message_id}/narrate`
- `POST /api/v2/stories/{story_id}/chapters/{chapter_id}/narrate`
- `POST /api/v2/timelines/{timeline_id}/travel` (overhaul) — scoped by
  `(timeline_id, destination_location_id)`; the durable guard is semantic
  (a retry at the destination tip no-ops even after the dedup window
  closes), so the header only collapses concurrent retries.

Behavior:

- The key is scoped by the endpoint — `infrastructure/request_dedup.make_key`
  prefixes it with a literal per route (`"generate"`, `"create_job"`,
  `"narrate_message"`, …) and, for the narrate routes, the chat/chapter and
  message id. The same header value on two endpoints is therefore independent,
  and narrating a *different* message is never collapsed into the first
  request.
- A repeated key inside the deduplication window reuses the first response
  instead of starting a second job. The window is an in-process TTL cache, 3
  seconds by default (`COMFY_REQUEST_DEDUP_TTL_SECONDS`), which covers a double
  click, not a retry minutes later. There is no client-side guard on the narrate
  buttons, and a second TTS job writes the same `audio_path` again, so the cost
  is invisible in the UI.
- When the header is omitted, every request is a new submission.

## Input bounds and unknown parents

These are shared by the routes that need them; the generated index cannot show
query validation, so they are recorded once here.

- **Batch arrays** — `POST /api/v2/collections/move` (`images`),
  `POST /api/v2/lorebooks/{lorebook_id}/entries/bulk-delete` (`entry_ids`) and
  `POST /api/v2/models/check-installed/batch` (`civitai_model_ids`) go through
  `core/upload_validation.require_batch_size`, capped at
  `COMFY_MAX_BATCH_ITEMS` (default 1000), and answer **400** with
  `code: "BATCH_TOO_LARGE"` above it. The cap exists because the ids go straight
  into an `IN (...)`; an unbounded list hits the database's bind-parameter limit
  as an unmapped 500. The files family uses the same cap and the same error:
  `POST /api/batch/delete` (`files`) and `POST /api/files/metadata/batch`
  (`paths`).
- **Archive exports** — `POST /api/files/batch-download` caps the request at
  `COMFY_MAX_EXPORT_FILES` (default 500, **400** `EXPORT_TOO_MANY_FILES`), each
  file at `COMFY_MAX_EXPORT_FILE_MB` and the archive at
  `COMFY_MAX_EXPORT_TOTAL_MB`. The byte budget is checked before zipping, so an
  over-budget request fails fast instead of filling the temp volume; names that no
  longer resolve are reported in `X-Missing-Count` / `X-Missing-Files`, and if
  none resolve the request fails rather than returning an empty archive.
- **Bounded id lists** — `GET /api/v2/collections/by-characters` takes a
  comma-separated `ids` query parameter with `max_length=2000` (a UUID is 36
  characters, so about 55 ids) and answers **422** above it. It is a GET, so it
  does not go through `require_batch_size`; the character ceiling is what bounds
  its `IN (...)` clause.
- **Bounded bodies** — `POST /api/prompts/magic` caps `prompt` at 800 characters
  (`MAX_SEARCH_LENGTH * 4`). Each call is one paid LLM completion on an
  unauthenticated route, so a longer body is a **422** before any job is enqueued.
- **Bounded query parameters** — `limit` on the two memory list routes declares
  `ge=1` (and a `le` ceiling), so an out-of-range value is a FastAPI **422**.
  `PATCH /api/v2/sessions/{session_id}` likewise rejects a blank or explicit-null
  `name` with **422**; omitting `name` leaves it alone.
- **Agentic budgets** — `max_agentic_depth` and `max_agentic_images` on the
  chat and story create/update models (`POST`/`PATCH /api/v2/chats…` and
  `/api/v2/stories…`) accept `0`–`10`
  (`MAX_AGENTIC_OVERRIDE`, the widest the UI sliders offer) and answer **422**
  outside it. Both are read by the orchestrator (the agentic-loop bound) and
  the image-spend gate, so the bound at the request edge is what stops one
  PATCH from raising a chat's paid inference ceiling; `0` still means "off"
  for the image budget.
  `max_agentic_narrations` was removed (migration 117): narrate_scene was
  never a costed tool, so the column guarded nothing, and "Allow narration"
  is the real switch.
- **Finite floats and PG-int bounds** — Chat sampler fields (`temperature`,
  `top_p`, `frequency_penalty`, `presence_penalty`) and `Location.map_x` /
  `map_y` reject `inf`/`nan` at the request edge with **422** (`allow_inf_nan`
  is off on those fields; sampler values otherwise copy verbatim into the
  workflow and `json.dumps` would emit `Infinity` to providers). The same
  finite-sampler guard covers **story** sampler overrides (`stories.py`)
  and **agent** sampler fields (`agents.py`) — the overhaul dropped the
  story guard and 2026-12-14 B-2 restored it. `word_count_goal` is bounded
  to the PG `INTEGER` range on story create (`Field(ge=0, le=2147483647)`)
  and by a range validator on update. World/scenario/timeline numeric
  fields (`start_day`, scenario variant/group indices) reject non-finite
  and out-of-range values at the edge (2026-12-14 B-6). Config
  numeric leaves reject non-finite values the same way (`config.py` `_number`).
  `CreateChatRequest.start_day` is bounded to the Postgres `INTEGER` range
  (`le=2147483647`); a larger value used to pass validation and overflow on
  insert (**500** against Postgres, masked by SQLite).
- **Upstream failure vs bad request** — `POST /api/prompts/magic` answers **502**
  (`ProviderError`) when the LLM job fails upstream (timeout, provider gone) and
  **422** on a malformed body. A bare `ComfyError` here used to answer 500, which
  claims the request was wrong when the provider was. The same rule applies to
  `GET /api/v2/models/{model_id}/autopopulate-candidates`: a CivitAI outage, a
  timeout or a DB error is **500** (`ComfyError`) and only an unknown model id is
  **404**; wrapping the upstream failure as `ValidationError` made an outage read
  as "your request was invalid".
- **Unknown parent** — `GET /api/v2/stories/{story_id}/chapters` and
  `GET /api/v2/lorebooks/{lorebook_id}/entries` answer **404** for a missing
  story/book, not an empty list, so a client can tell "deleted" from "empty".
- **Unknown enumeration** — `GET /api/files?directory=…` accepts `output`,
  `output/<subpath>` or `models/<type>`; anything else is **400**
  (`field: "directory"`), not `200 {"files": [], "total": 0}` — that shape cannot
  be told apart from "there is nothing here", and a `?directory=outpt` typo used
  to render an empty gallery with no error.
- **Explicit null on update** — character, scenario, voice, persona, story,
  world, memory and location updates, lorebook `name`, lorebook-entry
  `keys`/`content`, prompt `name`/`text`/`category`/`favorite`, and
  collection `name`/`color` answer **422** for an explicit `null` on a
  NOT NULL column (`api/routes/world_vault/update_guards.reject_explicit_null`;
  memory guards `content`+`importance`, scenario guards
  `name`+`prompt_template`+`is_primary` — the two newest additions;
  prompt `tags: null` is the exception — nullable JSON, stored as-is).
  `PATCH /api/v2/chats/{chat_id}` drops such a null and reads it as "leave
  alone". `null` still clears a nullable column, and an omitted field is
  always "leave alone".

## List pagination

List routes come in three shapes, and none of them wraps a bare array in an
envelope — every frontend caller iterates the array directly:

- **Wrapper objects with a `limit`/`offset` or cursor**: `/api/jobs` (returns
  `jobs` plus `next_cursor` when a cursor was used), `/api/v2/assets` (cursor),
  and the memory search routes — the page and its continuation live in named
  fields, so no headers are involved.
- **Bare arrays that page by default**: `GET /api/v2/chats` (`limit` default 50),
  `GET /api/v2/stories` (default 100), `GET /api/v2/chats/{chat_id}/branches`
  (default 500) and `GET /api/v2/memories` (default 200) — each capped at its own
  maximum and each advertising the total in headers.
- **Bare arrays that page only on request**: the nine World Vault collection
  lists — `/api/v2/characters`, `/api/v2/lorebooks`, `/api/v2/personas`,
  `/api/v2/locations`, `/api/v2/scenarios`, `/api/v2/worlds`, `/api/v2/voices`,
  `/api/v2/agents` and `/api/v2/collections`. Omitting `limit` returns the whole
  table, which is the historical (and still default) behaviour; passing it
  returns at most `MAX_PAGE_SIZE` (200) rows.

Truncation is advertised in headers rather than in the body:

| Header | Meaning |
|---|---|
| `X-Total-Count` | rows matching the filter before `limit`/`offset` |
| `X-Limit` | the applied page size |
| `X-Offset` | the applied offset |
| `X-Has-More` | `"true"` when more rows follow the page, else `"false"` |

`X-Has-More` is `offset + returned < total`, i.e. it asks whether any row is
left after the rows this response actually contains — a last page shorter than
`limit` is not reported as having more. For a full page that is the same
answer as the total arithmetic; the difference only shows on a short page. The
collection lists send the four headers **only when `limit` is present** —
`X-Has-More: false` on an unpaginated response would describe a page that does
not exist — and they answer **422** for `offset` without `limit`, because
silently returning the whole table from row 0 makes every page look identical.

The four header names and the predicate are written once, in
`api/routes/world_vault/list_pagination.py::set_page_headers`.
`api/routes/world_vault/pagination.py::set_pagination_headers` (branches,
memories) is a shim that derives `returned` from `total`/`limit`/`offset` and
delegates, so the two families cannot drift.

The collection list metrics come from `list_pagination.paginate`/`total_rows`,
so `X-Total-Count` is a real `count(*)` over the same filter as the list, not
the length of the page. The frontend does not pass `limit` on these lists yet;
the parameters exist so a page can adopt paging without a response-shape change.

Branch pagination is **message-level**, so one branch (its root plus its
alternates) can straddle a page boundary and appear in more than one page;
`limit`/`offset` page messages, not branches.

## Core Endpoints

### Jobs (`/api/jobs`)

- `GET /api/jobs`: List jobs (supports pagination via `limit` and `offset`).
- `POST /api/jobs`: Create and enqueue one job from a workflow payload.
- `GET /api/jobs/{job_id}`: Fetch one job.
- `DELETE /api/jobs/{job_id}`: Delete one job record.
- `DELETE /api/jobs`: Delete all terminal jobs. Answers **400** while any
  PENDING or active job exists — cancel those first; the delete is
  status-predicated (terminal rows only) in the same statement, so a job
  claimed between the check and the delete is never wiped underneath the
  queue.
- `POST /api/jobs/{job_id}/retry`: Retry a failed job. The retry is
  **atomically claimed**: claim + copy INSERT commit in one transaction,
  so a double-click (or two tabs) converges on one job — the loser
  receives the winner's `new_job_id` instead of enqueueing a second paid
  copy. Only FAILED jobs retry (400 otherwise); the model is
  re-validated (400). Loser detection uses a dialect-aware JSON lookup
  on the diagnostics stamp, so visibility does not expire with job
  volume.
- `POST /api/jobs/validate`: Pre-flight validation for provider/model availability.
- `GET /api/jobs/active`: List active (non-terminal) jobs.
- `GET /api/jobs/queue`: Queue status and ETA hints.
- `GET /api/jobs/stats/summary`: Aggregate job statistics.
- `GET /api/jobs/stats/costs`: Per-provider job/cost totals over the whole
  jobs table (`{providers, totals}`, each entry carrying `jobs`, `completed`,
  `failed`, `cost_cents`, `timed`, `duration_seconds`). This is what the cost
  dashboard reads — server-side aggregation, not a client-side reduction of
  the newest page (which silently summed at most 200 jobs while labelled
  global totals). There is no `?by=provider` parameter on `/stats/summary`;
  the grouping lives on this sibling endpoint.

### Generation (`/api`)

- `POST /api/generate`: Submit a single generation workflow.
- `POST /api/generate/batch`: Submit multiple workflows in one request.
- **Fast mode (`fast_mode`, per-job):** a boolean in the job metadata
  (or the `fast_mode` kwarg) requesting the provider's fast GPU tier.
  Only Modal and Beam engines declare `supports_fast_mode`; the tier
  itself is provider configuration (`fast_mode_enabled`,
  `fast_class_name` default `ComfyUIFastStable`, `fast_gpu_type` on
  Modal; `gpu_url_fast` + `fast_gpu_type` on Beam) — there is no tier
  enum on the request. Fast mode is **never silently downgraded**: a
  fast job on an engine without a fast tier, a Modal provider with
  `fast_mode_enabled=false`, or a Beam provider with an empty
  `gpu_url_fast` **fails non-retryably** rather than running on the
  standard GPU. The generator UI exposes it as the persisted
  `generatorStore.fastMode` draft ("Fast mode" toggle, mounted in the
  Simple/Img2Img/Inpaint generators).

Every LLM submission goes through `JobSubmissionService`
(`services/job_submission_service.py`). A provider already stamped into the
job metadata by the workflow builder (the entity pin — the control plane's
decision for this job) wins; only when the workflow carries no provider of
its own does submission resolve the role target for the workflow's `type`
once, stamping `llm_model` / `llm_role` / `llm_target_source` /
`preferred_provider_id` into the job metadata. If the resolved provider is
unregistered, disabled, or cannot serve the stamped `workflow["model"]`
(`llm_config.can_provider_serve_model`: direct types serve any concrete
id, registry workers serve declared/enabled models, placeholders pass
everywhere), submission answers **400 `VALIDATION_ERROR` before any job
row exists** — a misconfigured role target fails at submit, not at
dispatch. Submission also validates the model's known capabilities
(tools/json_schema/vision: a known `False` is a 400; an *unknown*
capability only logs `llm_capability_unknown` at debug and never gates)
and sanitizes the fallback list (targets whose provider is
missing/disabled, cannot serve the model, or is capability-`False` for a
needed feature are dropped). Resolution itself failing is logged
(`llm_role_target_resolve_failed`) and the job proceeds unstamped; the
load balancer's same-model filter is the backstop.
- `POST /api/generate/interrogate`: Read the prompt/tags an image carries.
  Form-encoded, one of `file` (upload), `image_path` or base64 `image_data`;
  returns `{prompt, negative_prompt, tags, source, metadata}` where `source` is
  `embedded_metadata` (an A1111 `parameters` chunk or a ComfyUI `prompt` chunk)
  or `heuristics` (aspect/format fallback). Input is bounded at
  `COMFY_MAX_INPUT_SIZE_MB` (50 MB default), and a client-supplied `image_path`
  must resolve inside `OUTPUT_DIR` and name a regular file — an oversized,
  non-regular or unreadable path is **400**, not a silent heuristic answer.
  There is no `mode` field; the old Pydantic body beside the form parameters was
  never populated by FastAPI and was erased.

### Models V2 (`/api/v2/models`)

- `POST /api/v2/models`: Import a model/version selection.
- `PUT /api/v2/models/{model_id}/default-version`: Set model default version.
- `DELETE /api/v2/models/{model_id}`: Delete model and associated status rows.
- `GET /api/v2/models/{model_id}/versions`: List versions for a model.
- `GET /api/v2/models/preview/{model_id}`: Get the model preview image. The `preview` segment comes **before** the id — it is a static prefix, not a sub-resource of the model. Answers **503** (`SERVICE_UNAVAILABLE`) when the upstream preview provider (Civitai) is unreachable, and **404** only when the model genuinely has no preview; the two used to be the same cached 404.
- `PUT /api/v2/models/versions/{version_id}/toggle`: Enable/disable a version. There is no bare update and no delete on a version:

  ```
  PUT /api/v2/models/versions/{version_id}     (does not exist)
  DELETE /api/v2/models/versions/{version_id}  (does not exist)
  ```

Maintenance (`/api/v2/models/maintenance`) — separate verbs on the same models, not a versioned resource:

- `POST /api/v2/models/maintenance/cleanup-orphans`: Remove models that have **no versions** (left behind by a failed import).
- `POST /api/v2/providers/cleanup-orphaned-statuses`: Clean up orphaned provider status records. The `models`-side reverse-reconciliation endpoint that used to sit beside this line was removed on 2026-10-09: it was an unguarded destructive sweep with no caller in the repository.
- `POST /api/v2/models/maintenance/{model_id}/resync`: Re-reconcile one model.
- `POST /api/v2/models/maintenance/{model_id}/check-dependencies`: Report dependents before a delete.
- `POST /api/v2/models/maintenance/resync-all` / `POST /api/v2/models/maintenance/backfill-statuses`: Bulk reconciliation.
- `GET /api/v2/models/maintenance/{model_id}/tags`: List tags for a model.
- `POST /api/v2/models/maintenance/{model_id}/tags`: Add tags to a model.
- `DELETE /api/v2/models/maintenance/{model_id}/tags/{tag}`: Remove a tag. The path parameter is the tag **string**, not a tag id.

Not endpoints, despite having been documented as such here — versions are created by import and by provider sync, not by an explicit create call:

```
POST /api/v2/models/{model_id}/versions          (does not exist)
POST /api/v2/models/provider-sync                (does not exist)
GET|POST /api/v2/models/versions/{version_id}/files  (does not exist)
```

### External Models (`/api/v2/models/external`)

- `POST /api/v2/models/external/parse`: Parse a model URL from CivitAI or HuggingFace.
- `GET /api/v2/models/external/civitai`: Search CivitAI.
- `GET /api/v2/models/external/civitai/enums`: CivitAI model-type / base-model enums for the search UI.
- `GET /api/v2/models/external/civitai/tags`: CivitAI tag list.
- `GET /api/v2/models/external/huggingface`: Search HuggingFace.

## World Vault v2 (`/api/v2`)

The World Vault is the single PostgreSQL + pgvector index for TNHFantasy's three fantasy pillars — **Image Generation** (assets), **Roleplay Chat** (chats), and **Story Sandbox** (stories) — plus characters, lorebooks, and scenarios. All endpoints return JSON. Read filters (`workspace`, `character_id`, `story_id`) let the three pillars stay visually/logically separate while sharing one index.

### Assets (`/api/v2/assets`)

DB-backed gallery index (replaces the old in-memory `GalleryIndexer`). The asset's `workspace` (`main` / `roleplay` / `story`) is derived from its source generator at save time by `asset_reconciler._derived_workspace()`.

- `GET /api/v2/assets` — List assets. Query: `limit` (24), `cursor` (keyset pagination), `workspace` (`main|roleplay|story`), `character_id`, `story_id`, `search` (matches `filename` or JSON `metadata_`). Each item carries `id`, `filename`, `relative_path`, `workspace`, `character_id`, `story_id`, `thumbnail` (a ready-to-use image URL served by `GET /api/thumbnail/{size}/{filename}`, e.g. a `medium` thumbnail of `cat.png`), `file_url` (`/api/v2/assets/{id}/file`), `thumb_url` (`/api/v2/assets/{id}/thumb` when a thumbnail exists), `metadata`, dimensions, `blurhash`, `created_at`.
- `GET /api/v2/assets/{asset_id}/file` — Serve the full asset file.
- `GET /api/v2/assets/{asset_id}/thumb` — Serve the asset's (pre-generated) thumbnail; falls back to `/file` when no thumbnail exists.
- `POST /api/v2/assets/{asset_id}/move` — Move (or, with `copy_file: true`, copy) the asset to a new path. Refuses with **400** when the destination already exists and is not the source itself — previously a copy truncated the destination and a move overwrote it, destroying that file's bytes and its asset row's metadata.

### Chats (`/api/v2/chats`) — Roleplay pillar

- `GET /api/v2/chats` — List chats. Query: `workspace=roleplay` selects roleplay chats (`chat_type == workspace`); `character_id=<id>` selects the chats a character is in, as the primary character or as one of the additional cast.
- `POST /api/v2/chats` — Create a chat. Body: `{character_id, title?,
  chat_type?, world_id?, llm_model?, llm_provider_id?, llm_fallback_targets?}`;
  auto-creates a root message. When no `world_id` is requested the chat
  inherits the **primary character's world**. When `character_id` is missing
  but `additional_character_ids` is given, the first roster entry is
  promoted to primary (and removed from the roster) — the same promotion
  applies on PATCH whenever the primary is missing, including a
  standalone clear of `character_id`. `director_mode` (`steered` | `wild` |
  `manual`, default `steered`) is a real column, validated against that set
  and mirrored into `state_snapshot`. Anchor fields: `start_day` /
  `start_phase` / `start_tick` seed the timeline's opening clock, and
  `fork_from_commit_id` forks the new chat's timeline at an existing commit
  (inheriting that commit's snapshot) instead of starting fresh — unknown
  commit **404**, a `world_id` different from the source timeline's world
  **400**. `require_anchor: true` refuses to create unless a resolved day
  plus (tick or phase) plus (location id or label) can be determined (**400**
  otherwise); stories accept the same fields (see §Stories).
- `GET /api/v2/chats/{chat_id}` — Fetch a chat + its character.
- `PATCH /api/v2/chats/{chat_id}` — Update chat-level fields (title, chat type,
  the per-chat budgets, `llm_model` / `llm_provider_id` /
  `llm_fallback_targets` (≤5, deduped by provider+model pair, each provider
  validated — **400** otherwise), `director_mode`, and
  `scene_graph_enabled` / `scene_graph_budget` — whether the
  Illustrator may author a scene's generation PARAMETERS as well as its prompt, and how
  much scene authoring this chat may spend). Per-chat `max_context_tokens`
  must be 1024–2000000 (**400** outside).
- `DELETE /api/v2/chats/{chat_id}` — Delete a chat (cascades messages).
- `GET /api/v2/chats/{chat_id}/messages` — All messages (DB-backed conversation; `metadata_` JSON + `tool_calls` columns).
- `POST /api/v2/chats/{chat_id}/messages` — Append a user message; server-side context assembled by `context_builder` (backend-owned, per VISION #7) → enqueues an LLM task and returns the created message. The synchronous Director triage is bounded at 20s (`TRIAGE_TIMEOUT_SECONDS`; timeout is logged at warning and the turn proceeds Director-less); actor-resolution or context-build failures likewise degrade to fallbacks with a warning. On submit failure or client disconnect the just-committed user message is deleted again, so a failed send leaves no orphan.
- `DELETE /api/v2/chats/{chat_id}/messages/{message_id}` — Delete a message.
- `GET /api/v2/chats/{chat_id}/system-prompt` — Resolved system prompt (character card + active lorebook context).
- `POST /api/v2/chats/{chat_id}/impersonate` — Generate an assistant turn without a user message (`no_reply`).
- `GET /api/v2/chats/{chat_id}/episodes?limit=&offset=` — Compressed rolling episodic summaries (`TimelineEpisode`, ~1 per 12 turns). Paginated (2026-12-14 A-4): `limit` default **100**, le **500**; returns `{chat_id, episodes, total, limit, offset}` ordered by `turn_start`. **404** unknown chat.
- `POST /api/v2/chats/{chat_id}/compress-episodes` — Force-compress the chat's turns into TimelineEpisode summaries now (the automatic pass runs post-turn every 12 turns, keeping the newest 10; failures are non-fatal — logged `episodic_compress_failed`, no job failure). **404** unknown chat.
- `POST /api/v2/chats/{chat_id}/suggest` — Suggest a user reply (RAG over lorebooks).
- `POST /api/v2/chats/{chat_id}/scene` — Generate the next scene/continuation.
- `POST /api/v2/chats/{chat_id}/illustrate` — Illustrate the current turn.
  Two paths, one response shape (`{job_id, status: "queued", message}`):
  an explicit non-empty `image_prompt` goes straight to the image model
  (`job_id` is the image job — raw reply prose is never fed to the image
  model as a prompt); an omitted/empty prompt enqueues the scene-prompt
  (Illustrator / `chat_scene_illustrate`) LLM job instead (`job_id` is the
  LLM job; it synthesises a structured prompt and chains the image job at
  completion). A second illustration for the same chat+branch while one is
  in flight is refused **400** `VALIDATION_ERROR` ("An illustration is
  already in progress for this chat"). Unknown chat is **404**; image
  generation disabled for the chat, or (prompt-less path) no messages to
  base a scene on, is **400**.
- `GET /api/v2/chats/{chat_id}/images` — Gallery of images attached to this chat's messages.
- `GET /api/v2/chats/{chat_id}/jobs` — List jobs tied to a chat.
- `POST /api/v2/chats/{chat_id}/messages/{message_id}/narrate` — Narrate one
  message (TTS). Enqueues a TTS job and answers `{message_id, job_id}`; the audio
  is attached to the message by the job handler (`_handle_chat_tts`). An empty
  message body is **400** (`ValidationError`) — it is client state reachable from
  the narrate button, and a bare `ComfyError` used to answer 500 — and a provider
  without TTS capability is a **400** before the job is accepted. Body
  (`NarrateRequest`, optional): `voice_id` and `language`. Voice resolution is
  explicit `voice_id` → `chat.tts_voice_id` → the character's voice → the
  scenario default; an explicit `voice_id` that does not exist is **404**.
  Accepts `Idempotency-Key`; without it a double click is two paid TTS jobs.
  `POST /api/v2/chats/{chat_id}/messages` takes a `narrate: true` flag for the
  same job on send, gated by `chat.allow_narration` (**400** "Narration is
  disabled for this chat" when it is off).
- `POST /api/v2/chats/{chat_id}/messages/{message_id}/swipe` — Swipe to a regenerated variant (returns `Message`).
- `POST /api/v2/chats/{chat_id}/rollback` — Rollback the conversation to a prior message.
- `POST /api/v2/chats/{chat_id}/regenerate` — Regenerate the last assistant turn.
- `GET /api/v2/chats/{chat_id}/director-traces` — The Laya System 1 decision trace for every turn of this chat.
- `POST /api/v2/chats/{chat_id}/director/evaluate` — Run one Director decision (triage, audit or chaining) against the chat's current state and return it.
- `PATCH /api/v2/chats/{chat_id}/state-snapshot` — **Shallow-merge** into the chat's `state_snapshot`: a nested `state_snapshot` dict is merged key-by-key (not replaced), every other field of the body is set over the merged dict, `story_location` / `story_time` also write `world_clock.location` / `world_clock.time_of_day`, and `statekeeper_updated_at` is stamped. Values are free-form JSON and are coerced on read (`updater_service.coerce_*`), so a malformed value is accepted here and normalised on the next turn.
- `POST /api/v2/chats/{chat_id}/export-story` — Create a story from this chat. The new story records `chat_id`, so the two stay linked.

> Agentic mode: the orchestrator (`MAX_AGENTIC_DEPTH = 5`) exposes one tool, `generate_image`. A chat turn may issue tool calls that fan out to image jobs; remaining depth is surfaced in the transcript. The tool is offered only when the job's metadata says `agentic` — the swipe and scene routes stamp that, and the plain send path does not, because the Laya pipeline routes the turn instead of letting the model reach for a tool.
>
> `chat.story_id` records that a chat was started FROM a story, and `story.chat_id` that a story was exported FROM a chat. Each direction is one-way and the pair is never linked both ways: starting a chat from a story and exporting it back produces a NEW story, not a cycle.

### Stories (`/api/v2/stories`) — Story pillar

- `GET /api/v2/stories` — List stories.
- `POST /api/v2/stories` — Create a story. Body: `{title, description, genre?}`.
  Living-world fields: `fork_from_commit_id` + `require_anchor` (same
  contract as chat create above), `start_location_id` / `start_location_label`,
  and the **Story Statekeeper** pair — `statekeeper_enabled` (bool, default
  `true`) and `state_snapshot` (free-form dict, migration 131). When enabled,
  completing a `story_continue` job enqueues a background `state_updater` LLM
  job that applies clock/location/mood/inventory changes to the story's
  snapshot and stamps the timeline commit; `state_snapshot` is also writable
  via `PUT /{story_id}` and is copied (deep-copied) by chat↔story handoff.
  The optional persona triple (`persona_id` / `persona_name` /
  `persona_description`) is accepted on create as well as update; an unknown
  `persona_id` is **404**.
- `POST /api/v2/stories/image-to-story` — Create a story from an uploaded image (multipart `image`, optional `prompt`, `title`, `genre`). The story and an **empty first chapter** are written before the LLM job is queued, and the response is `{job_id, story_id}`, so the page can open the story immediately and poll the job for the opening prose. The image is described with the multimodal turn (`[{type: text}, {type: image_url}]`, the same shape `world_onboarding_service` uses) when the provider supports vision, otherwise the `prompt` seeds it. `world_integration_service._handle_image_to_story` is the only writer of that chapter — do not write the opening anywhere else or it lands twice.
- `POST /api/v2/stories/batch-generate` — Queue one LLM job that writes N (1–10, default 3) variant openings for a `premise` (≤2000 chars; `extra="forbid"`). Body: `{premise, count}`. It returns `{job_id, status, count, premise}` — the variants are split client-side from the job's reply (`BatchStory.jsx`), not returned by the route.
- `GET /api/v2/stories/{story_id}` — Fetch a story.
- `PUT /api/v2/stories/{story_id}` — Update a story: title, description, genre, world, `character_ids` / `lorebook_ids` / `location_ids`, scenario, `llm_model`, `llm_provider_id`, `llm_fallback_targets` (≤5, deduped, validated — **400** otherwise), `memory`, persona triple (`persona_id` / `persona_name` / `persona_description`), sampling overrides (`temperature`, `top_p`, `max_output_tokens`, `frequency_penalty`, `presence_penalty`), per-story agentic budgets, `pov`, `word_count_goal`, `is_archived`, plus the Story Statekeeper pair `statekeeper_enabled` / `state_snapshot` (the snapshot is written through `snapshot_copy`, so nested edits persist). A field missing from `UpdateStoryRequest` or from the route's `allowed` set is silently dropped (200, no effect), so add new fields to both.
- `DELETE /api/v2/stories/{story_id}` — Delete (cascades chapters + assets).
- `GET /api/v2/stories/{story_id}/chapters` — List chapters (ordered).
- `POST /api/v2/stories/{story_id}/chapters` — Create a chapter (server-side context assembled by `context_builder` → LLM task).
- `GET /api/v2/stories/{story_id}/chapters/{chapter_id}` — Fetch a chapter.
- `PUT /api/v2/stories/{story_id}/chapters/{chapter_id}` — Update a chapter.
- `DELETE /api/v2/stories/{story_id}/chapters/{chapter_id}` — Delete a chapter, its revisions and its beats (the route deletes the beats itself; on a schema where `story_beats.chapter_id` carries a real foreign key the delete used to raise 500).
- `POST /api/v2/stories/{story_id}/chapters/{chapter_id}/continue` — Continue the story (enqueues LLM continuation; `metadata_["workspace"] == "story"`). The prompt window is the last 50 chapters by token budget, plus a user-terminal cue appended when the last turn isn't the user's. An empty completion **fails the job** (retryable) instead of completing with no beat (`story_continue_empty_completion`); event-bus replay stays a no-op.
- `POST /api/v2/stories/{story_id}/chapters/{chapter_id}/beats` — Add a story beat. Beat rows and the chapter's visible prose can drift (a hand edit of `content`); the **visible prose always wins**: on drift the rows are rebuilt as one narrator beat (`_rebase_drifted_prose`, logged `chapter_prose_beats_drifted_rebased`) before the append, and beatless prose is seeded as a narrator beat (a user seed would render as a blockquote). Absorbing a non-foldable prose edit rebases the same way, and selecting a beat alternate is refused (no write) while drifted.
- `POST /api/v2/stories/{story_id}/chapters/{chapter_id}/branch` — Branch the chapter from a message index (returns the new `StoryChapter`).
- `GET /api/v2/stories/{story_id}/images` — Gallery of images across the story's chapters (workspace-scoped).
- `POST /api/v2/stories/{story_id}/chapters/{chapter_id}/illustrate` — Generate a chapter illustration (queues an image-generation task).
- `POST /api/v2/stories/{story_id}/chapters/{chapter_id}/narrate` — Narrate the whole chapter (TTS). Answers `{job_id, chapter_id, story_id}`. An empty chapter is **400** (`ValidationError`), as on the chat route; the story and chapter are resolved first, so a missing one is **404**, and a provider without TTS capability is a **400** before any job is accepted (`tts_workflow_builder._require_tts_capable`). The voice comes from the story's **first character**, falling back to the scenario default — there is no per-story voice column. Accepts `Idempotency-Key` — this is the longest TTS job in the app, so a double click is its most expensive retry.
- `POST /api/v2/stories/{story_id}/chapters/{chapter_id}/export-comic` — Start a comic/webtoon export (`services/comic_exporter.py`). Body `{format}`: `cbz` (default) or `html`; `page_size` is accepted but reserved — there is no multi-panel layout yet. Returns `{job_id, status: "queued", story_id, chapter_id, format, message}` at once; the export then splits the prose into panels and submits one image job per panel (same seed + `visual_tags` per character, so a character looks the same in every panel), with a 30-minute background budget (`start_background_task(..., timeout=1800)`). On completion the job's metadata and the `JOB_COMPLETED` payload carry `cbz_path`, `html_path`, `cbz_relative_path`, `html_relative_path`, `page_count` and `download_url`, naming the format the caller asked for. `download_url` is the `/api/view/{path}` file route with an `output/` segment followed by the artefact's path relative to `OUTPUT_DIR`; that segment is what selects the output tree (a bare relative path is looked up in the preview cache and 404s). `reader.html` embeds its pages as `data:` URIs so the single downloaded file renders without a `pages/` directory beside it, and the pages are registered as `Asset` rows under the `comics` workspace so they appear in the gallery. Panels are deliberately **not** chapter illustrations: `artifact_event_type` returns no event for `source: comic_panel`, so `chapter.image_paths` is untouched (and the reconciler does not report each panel as a lost artefact). A panel whose image generation fails becomes a placeholder page instead of failing the export. The panel generations are paid even if the export later fails.

### Lorebooks (`/api/v2/lorebooks`)

pgvector-backed semantic knowledge entries (`LorebookEntry.embedding` is `Vector(384)`).

- `GET /api/v2/lorebooks` — List lorebooks.
- `POST /api/v2/lorebooks` — Create a lorebook.
- `GET /api/v2/lorebooks/{lorebook_id}` — Fetch a lorebook.
- `PUT /api/v2/lorebooks/{lorebook_id}` — Update a lorebook.
- `DELETE /api/v2/lorebooks/{lorebook_id}` — Delete (cascades entries).
- `GET /api/v2/lorebooks/{lorebook_id}/search` — **Semantic search** (pgvector cosine similarity over `embedding`); query `q` + optional `top_k`.
- `GET /api/v2/lorebooks/{lorebook_id}/entries` — List entries. Query: `limit` (default 1000, 1–2000; above the ceiling is a **422**, not a clamp) and `offset` (default 0) — entries past 2000 are reachable only by paging with `offset`.
- `POST /api/v2/lorebooks/{lorebook_id}/entries` — Create an entry (embedding computed server-side).
- `PUT /api/v2/lorebooks/{lorebook_id}/entries/{entry_id}` — Update an entry.
- `DELETE /api/v2/lorebooks/{lorebook_id}/entries/{entry_id}` — Delete an entry.

### Characters (`/api/v2/characters`)

- `GET /api/v2/characters` — List characters.
- `POST /api/v2/characters` — Create a character (character-card JSON).
- `POST /api/v2/characters/import` — Import a character card (PNG, JSON, CHARX) or a TNHComy bundle. Re-importing a card this app exported UPDATES that character — the card carries the character's id in `data.extensions.tnhfantasy`, which SillyTavern preserves — instead of creating a second one. A plain import deterministically enriches only the fields the card left empty (`visual_tags` from appearance terms, `default_location`, `default_time`); card values are never overwritten, and the LLM/vision enrichment tiers stay World Architect-only. A long, world-shaped description is flagged (`looks_like_world: true` in the report, with a World Architect callout) — the import still succeeds as a character. `data.tags` maps to the character's own `tags` column (never `visual_tags`); see `docs/sillytavern-compatibility.md`.
- `POST /api/v2/characters/import/analyze` — What importing this card would do: the fields it holds, whether it matches a character that already exists, and the scopes on offer. **Writes nothing.**
- `POST /api/v2/characters/import/commit` — Import, with the scope and the match already chosen. Form: `scope` (`character` or `world`), `match_action` (`auto`, `update` or `create`).
- `GET /api/v2/characters/{character_id}` — Fetch a character.
- `PUT /api/v2/characters/{character_id}` — Update a character.
- `DELETE /api/v2/characters/{character_id}` — Delete a character.
- `POST /api/v2/characters/{character_id}/avatar` — Upload/set an avatar.
- `GET /api/v2/characters/{character_id}/avatar` — Serve the avatar.
- `POST /api/v2/characters/{character_id}/avatar/animate` — Enqueue an AnimateDiff video job for the character's avatar (`AnimateAvatarRequest`: `prompt`, `negative_prompt`, `checkpoint`; the prompt is built from the stored character columns when omitted). Submission runs through `submit_job`, so a missing motion model is a 400 `MISSING_MODELS` before a job exists, not a worker-side failure. Returns `{message, job_id}`.
- `GET /api/v2/characters/{character_id}/expressions` — The character's expression map `{emotion: image path}` plus `expressions_lora`.
- `POST /api/v2/characters/{character_id}/expressions/generate` — **Expression Studio**: enqueue one image job per emotion (`emotions` defaults to `neutral, happy, angry, blushing, sad, serious`; optional `base_prompt`, `negative_prompt`, `checkpoint`, `lora`, `seed`). One seed is shared so the set looks like one character, and each job carries `source: character_expression_generate` plus the emotion in its metadata. Returns `{message, job_ids, emotions, seed}`. Each completed job is copied to `<character_avatar_dir>/<id>/expressions/<emotion>.png` and written into `Character.expressions` — the map the avatar strip and expression picker render — by the `character_expression` artefact handler. The old `POST`/`PUT`/`DELETE …/expressions` sub-routes are gone; generation and card import are the only writers.
- `POST /api/v2/characters/{character_id}/clone` — Clone a character (returns `Character`).
- Living-world fields on create/update: `presence_kind` (`person` | `entity` | `place`; migration 129 — `NULL` reads as `person`, the legacy default), `summary`, and `schedule` (list of `{phase|start_tick, end_tick, location, activity, probability}` slots; `probability` is stored but never read by presence resolution). Update validates `presence_kind` against the enum (**422** otherwise; explicit `null` detaches to legacy); create relies on the entity-level validator at flush. On card import an unset kind is inferred (`infer_presence_kind`: world-bible shape → `place`, ship/god/AI/spirit markers → `entity`, else `person`, stored as `NULL`). Presence kinds drive World Architect synthesis, world-tick cast exclusion (`place` cards never act; `entity` whereabouts use `station`), and the World Hub badges. See `docs/backend.md` → "Living world".
- `GET /api/v2/characters/{character_id}/export` — Export a character. `format`: `v3`/`default` (canonical V3 PNG — the `ccv3` chunk is pinned to `CARD_SPEC_V3`, the legacy `chara` chunk is still written), `v2` (legacy V2 PNG, `ccv3` carrying the character's own spec), `json`, `charx`, or `bundle` (the TNHComy bundle, which carries what a card cannot). `include` names the bundle's optional sections: `expressions`, `voice`, `generation`, `world`, `lorebooks`, `chat`.
- `GET /api/v2/characters/{character_id}/export/preview` — What an export of this character can and cannot carry. The export is a PNG or an archive, so it has nowhere to say this; the export menu asks here first.

### Scenarios (`/api/v2/scenarios`)

- `POST /api/v2/scenarios/{scenario_id}/launch` `{mode?: "chat"|"story", name?, persona_id?, persona_name?, character_ids?, location_id?, lorebook_ids?, start_day?: 1–2147483647, start_tick? ≥0}` — 1-click launch of a chat/story from a Scenario bundle (body optional). **404** unknown scenario.

- `GET /api/v2/scenarios` — List scenarios.
- `POST /api/v2/scenarios` — Create a scenario.
- `GET /api/v2/scenarios/{scenario_id}` — Fetch a scenario.
- `PUT /api/v2/scenarios/{scenario_id}` — Update a scenario.
- `DELETE /api/v2/scenarios/{scenario_id}` — Delete a scenario.
- `group_id` groups greeting variants (create and update). Setting `is_primary` with a `group_id` demotes the group's current primary — on create as well as update; exactly one primary per group holds. Explicit `null` primary on update → **422** (see "Explicit null on update").

### LLM Config (`/api/v2/llm`)

The prefix is `/llm`, not `/llm-config`; this file used to document both, and the wrong one.

Routing is one control plane (`services/llm_config.py`): every LLM job kind
resolves to a role — `rp`, `util` or `decisions` — and
`resolve_llm_target(kind, session)` picks the (provider, model) pair with
this precedence, highest first: explicit caller override > entity pin (a
chat/story `(llm_model, llm_provider_id, llm_fallback_targets)` triple) >
chat/story `llm_model` pin > the role's configured target (`role_targets` in
`DATA_DIR/llm_config.json`, `{rp,util,decisions} → {provider_id?, model_id,
fallbacks?}`) > the registry primary for the role > fail loudly naming
the role (503 `SERVICE_UNAVAILABLE`, `service: "llm:<role>"`). A resolution
is an **ordered target list**, not a single model: the primary plus its
ordered `fallbacks` (`resolve_llm_targets`); registry-resolved jobs keep
the registry chain (≤8, primary first, rotated to the resolved target).
Explicit pins and targets honour arbitrary model ids verbatim — there is
no registry/served gate on them. `disabled` is a legal model id only for
`decisions` (the rules-only Director); `same_as_util` there means the
util-JSON fallback tier. Engines only execute what submission stamped; a
placeholder id (`default`, a role name) reaching an engine from a legacy
or session-less job is remapped there as a last resort, not resolved.
On the read side, a provider row's `default_rp_model` / `default_util_model`
pins (plus `model` / `default_model` for direct types only) outrank the
legacy `active_*` keys (`same_as_rp` / `same_as_util` resolve to the aliased
model), and `active_decisions` outranks the provider pin so a rules-only
Director stays rules-only; the first `role_targets` write migrates those
legacy keys into `role_targets` and drops them.

- `GET /api/v2/llm/routing` — The editable-routing read surface (LLM Studio):
  per role, the resolved `{model_id, provider_id, source, fallbacks}`, the
  configured target and its `fallbacks`, the per-role `context_budget`, the
  capability row (minus `raw`/`pricing`) and the `effective` limits
  `{context_budget, max_output_tokens, sources}`, plus the registry fallback
  chains, the kind→role table behind them, and the top-level
  `decision_pipeline`. A role with nothing configured and no registry
  primary reports `source: "unconfigured"` with the resolver's error,
  instead of failing the whole payload.
- `PUT /api/v2/llm/role-targets` — Upsert one role's target
  (`{role, model_id, provider_id?, fallbacks?}` — `fallbacks` is an ordered
  list of `{model_id, provider_id?}`); an empty/null `model_id` clears it.
  Free-text model ids are accepted verbatim. A named provider (including
  each fallback's) must exist, be enabled and serve `llm`, otherwise **400**
  before anything is written; the first write also migrates
  `llm_config.json` (legacy `provider_id` / `model_id` / `active_*` keys
  are seeded into `role_targets` from the effective legacy resolution,
  then dropped). Returns `{status: "success", role_targets}`.
- `GET`/`PUT /api/v2/llm/decision-pipeline` — The Director's ordered
  cascade: `steps` (`{kind, provider_id, model_id, target, path, enabled,
  timeout_seconds}`; kinds `remote_laya`, `modal_laya`, `beam_laya`,
  `local_laya`, `generative_json`, `remote_decisions`), `on_exhausted`
  (`fail` | `heuristic`) and `deadline_seconds`. With nothing stored, GET
  synthesises the natural order from the `decisions` target (`disabled` →
  no steps + heuristic; `same_as_util` → one `generative_json` step; else
  remote/Modal/Beam Laya → generative JSON → local Laya). PUT validates
  every step's provider (**400** for an unregistered/disabled/non-LLM one);
  steps are capped at 12, `local_laya` timeouts floored at 150s.
- `PUT`/`DELETE /api/v2/llm/model-capabilities` — Hand-entered model
  capability overrides (`source: "user"` — authoritative over provider
  refreshes, which fill gaps but never overwrite). PUT takes
  `{provider_id?, model_id, context_window?, max_output_tokens?,
  supports_tools?, supports_vision?, supports_json_schema?,
  supports_streaming?, input_modalities?, output_modalities?}`;
  `context_window`/`max_output_tokens` must be positive (**400**).
  DELETE (`?provider_id=&model_id=`) removes one row (**404** when absent);
  a later provider refresh may recreate it.
- `GET /api/v2/llm/default-provider` — Read-only shim for the chat/story
  pickers: the configured `rp` target as `{provider_id, model_id,
  default_rp_model, default_util_model}` (the two pins are read off that
  provider row's config), or `200 null` when no `rp` target is configured —
  never a 404, and never a registry primary dressed up as a configured
  default. There is no PUT here any more; routing is edited only via
  `PUT /llm/role-targets` above.
- `GET /api/v2/llm/catalog` — The model catalogues, per-role
  primary/chain, and the effective `active` selections (configured targets
  where present, else registry primaries; legacy `active_*` keys are read
  only through `llm_config.get_role_targets`).
- `GET /api/v2/llm/providers/{provider_id}/models` — The models one LLM
  provider currently advertises, for the shared model picker. Items carry
  capability fields (`id`, `name`, `context_window`, `max_output_tokens`,
  `supports_*`, modalities, `pricing`, `capability_source`,
  `capability_fetched_at`) when the capability registry knows them. Unlike
  `/available-models` it never invents a placeholder row: a live listing
  refreshes the capability registry, a failed/empty listing serves the
  cached rows, and `?refresh=false` answers from the registry only — with
  nothing cached that is `[]` (logged `llm_provider_models_failed`), and
  the picker still accepts free text. An unknown or non-LLM provider is a
  404.
- `GET /api/v2/llm/available-models` — Models exposed by the configured LLM provider. When the provider's model list cannot be fetched, the route returns a single `{"id": "default", "name": "<provider> (default)", "is_placeholder": true}` entry instead of pretending it is a real model; the pickers disable it while flagged.
- `GET /api/v2/llm/providers` — Available LLM providers for chat/story narration.
- `GET /api/v2/llm/providers/health` — Aggregate health of every LLM/hybrid provider, probed in parallel. Returns `{providers, healthy_count, total_count}`.
- `POST /api/v2/llm/providers/{provider_id}/test` — **Test Connection**: instantiates the provider's in-process engine (or calls the worker's `/health` and model list remotely) and returns `{healthy, models, error, worker_url}`. Health and listing are separate probes: a provider that answers the health check still returns `healthy: true` when its model list cannot be fetched, with `models: []` and the reason in `error` (`"Model list failed: …"`). Read `error` before concluding the provider serves no models.
- `GET /api/v2/llm/agents/with-variants` — Every agent profile with its prompt variants and its resolved active variant, in one response. The Agent tab uses this instead of one request per agent.
- `GET /api/v2/llm/pipeline` — The roleplay chat pipeline manifest: the stages, their order, their executors and their limits. The numbers come from `core/pipeline_limits`, which the code also imports, so this cannot quote a limit the pipeline does not enforce.
- `GET /api/v2/llm/director/gates` — The canonical Statekeeper gate registry: the categories, the gates, the fields each gate unlocks, and the activation threshold. The chat panel renders this rather than a hand-copied list.
- `POST /api/v2/llm/decisions/evaluate` — Evaluate a Director decision against a supplied context.
- `GET /api/v2/llm/runtime-defaults` — The sampling/token defaults the
  panels display. The base keys (`max_context_tokens`, `max_output_tokens`,
  `temperature`, `top_p`, penalties, RAG cutoff, memory extraction, job
  timeouts/retries/stagger) are the raw global `ai.*` / `jobs.llm` config
  values and may be **null** when unset — consumers fall back themselves.
  The model-aware answers are the `effective_*` keys
  (`effective_max_context_tokens`, `effective_max_output_tokens`,
  `effective_temperature`, `effective_top_p`): the resolved `rp` model's
  limits from `llm_config.effective_limits`. There is no server-side
  `degraded` flag; the frontend derives one client-side when this query
  errors (see `docs/frontend.md`). `max_context_tokens` (the global) stays
  on purpose: the chat slider uses it as the inherit target when it PATCHes
  a chat, and per-chat `max_context_tokens` / the role budgets still win
  over it.

### Agents (`/api/v2/agents`)

Agent profiles are the Laya routing targets: the Character, Narrator, Updater, Illustrator, Continuation and custom agents, each with a system prompt and a set of prompt variants.

- `GET /api/v2/agents` — List agent profiles. Query: `include_disabled`.
- `POST /api/v2/agents` — Create an agent profile.
- `GET /api/v2/agents/{agent_id}` — Fetch one agent profile.
- `PUT /api/v2/agents/{agent_id}` — Update an agent profile.
- `DELETE /api/v2/agents/{agent_id}` — Delete an agent profile.
- `GET`, `POST` `/api/v2/agents/{agent_id}/avatar` — Fetch or upload an agent's avatar. The column is `agent_profiles.avatar_path`, and `POST` is its **only** writer: the field is server-owned and is rejected (422) by `POST`/`PUT /api/v2/agents` if a client sends it. It used to be client-writable while `GET` served the stored string with `FileResponse` after only an existence check, which made any file the backend process could read retrievable by any caller. `GET` answers **404** when the path is unset, gone, or (defence in depth) resolves outside the avatar directory.
- `GET`, `POST` `/api/v2/agents/{agent_id}/variants` — List and create prompt variants.
- `GET`, `PUT`, `DELETE` `/api/v2/agents/{agent_id}/variants/{variant_id}` — Read, update and delete a variant.
- `POST /api/v2/agents/{agent_id}/variants/{variant_id}/activate` — Make a variant the active one.
- `POST /api/v2/agents/simulate` — Run a workflow simulation against an agent.

A variant may carry two scopes, and they are what make the sub-variant system
answer to "a different prompt for a different LLM" and "a prompt for the mood
that just changed":

- `model_scope` — the model (or model **role**, e.g. `rp`) the variant is
  FOR. `null` means "any model". A scoped variant is only offered to Laya
  when the agent it belongs to will actually answer with that model, and it
  is applied automatically when it matches — the scope IS its activation.
  An unscoped, inactive variant is never auto-applied: the built-in
  sub-variants are seeded that way on purpose, as examples Laya picks by
  name.
- `gate_scope` — the Statekeeper gate the variant is FOR. `null` means "any
  gate". The Updater's *schema* was already gate-specific — an unfired
  gate's field is absent from the JSON the model is shown, and anything
  smuggled in is dropped on the way back. This is the prompt half: the
  extractor is told in words what shifted.

A variant with no `selection_hint` and no `description` is never offered to
Laya, so it can only be used by naming it. The LLM Studio marks those.

### Worlds (`/api/v2/worlds`)

- `GET /api/v2/worlds` — List worlds.
- `POST /api/v2/worlds` — Create a world.
- `GET /api/v2/worlds/{world_id}` — Fetch a world.
- `PUT /api/v2/worlds/{world_id}` — Update a world.
- `DELETE /api/v2/worlds/{world_id}` — Delete a world.
- `GET /api/v2/worlds/{world_id}/dashboard` — Aggregate dashboard payload for one world (counts and recent activity across the pillars it contains). The living-world expansion adds per-character `presence_kind` / `summary` / `schedule` / `default_location` / `default_time`, per-location `image_path` / `image_prompt` / `map_x` / `map_y`, per-chat/story `timeline_id`, and a top-level `location_edges` list (`connects_to` edges with `travel_ticks`, default **30** when the edge metadata lacks it) — this is the payload the World Hub renders.
- `GET /api/v2/worlds/{world_id}/timelines` — Timeline lanes for every timeline in the world, newest `updated_at` first, hard-capped at **200** (`_WORLD_TIMELINE_LIMIT`). Each lane carries its head/tip commit briefs, `commit_count`, and start anchor (day/phase/tick/location). 404 for an unknown world.
- `GET /api/v2/worlds/{world_id}/presence?tick=&phase=` — Who is where right now (`living_world_service.resolve_world_presence`): per character, a live `npc_whereabouts` override wins, then the first matching `schedule` slot (phase name, or tick range with overnight wrap), then `default_location`, else roaming. Returns `{world_id, tick, phase, by_location, roaming}`; `presence_kind` is reported but never excludes anyone. **404** unknown world.
- `GET /api/v2/worlds/{world_id}/travel-path?from_location_id=&to_location_id=` — Dijkstra shortest path over `connects_to` edges; edge cost is `edge_metadata.travel_ticks` (invalid/missing → **30**), reverse edges exist unless `one_way` is set (`bidirectional` metadata is ignored). Unreachable pairs never soft-lock: the answer is a flat 45-tick direct hop (`reachable: false`). Same from/to returns cost 0 before existence checks. **404** if either location is not in this world; missing params **422**.
- `GET /api/v2/worlds/{world_id}/timeline-graph?commits_per_timeline=` — Bounded multi-lane graph payload (up to 100 timelines, oldest first, last N commits each; `commits_per_timeline` clamped 10–300, default 120) with fork/merge edges — what the World Hub timeline graph renders.
- `POST /api/v2/worlds/{world_id}/generate-art` `{art_kind: "cover"|"map", prompt?, width?, height?}` — Queue one image job for the world's cover or map art; the prompt resolves request → `World.art_prompts` → a built-in template from name+description. Returns `{job_id, world_id, art_kind, prompt}` (no `status`); completion writes `cover_image_path` / `map_image_path` via the `world_art` artefact handler. Bad `art_kind` **400**, unknown world **404**. `width`/`height` are unbounded at the edge.
- `PUT /api/v2/worlds/{world_id}` additionally accepts `cover_image_path`, `map_image_path`, `art_prompts` (update-only fields).
- Location art: `POST /api/v2/locations/{location_id}/generate-image` `{prompt?, checkpoint?}` (body optional) queues one image job for the location; the prompt resolves request → `Location.image_prompt` → a composed fallback (name + description/atmosphere excerpts + tags), the checkpoint request → the resolved default. Returns `{job_id, status: "queued", location_id, prompt}`; completion writes `Location.image_path` via the `location_image` artefact handler. `image_prompt` is a create/update field on locations. **404** unknown location.
- `calendar` on create/update: an optional dict (`day_noun`, era/epoch, `hours_per_day`, `minutes_per_hour`, `phases` bands `{name, start_tick}`, optional `tick_phases`). Every `tick_phases` entry must be one of the calendar's phase names — otherwise **400**. The calendar normalises server-side (`resolve_calendar`); the tick is authoritative (see `docs/backend.md` → "Timelines and tick clocks").
- The shared/freeform **bucket world** cannot be deleted (**400**); every other member table's `world_id` is NOT NULL (migrations 121/122), so a worldless entity reads as bucket membership, not as a missing FK.
- Crossovers: `POST /api/v2/worlds/{id}/crossovers` grants a crossover `WorldEdge`; `GET /api/v2/worlds/{id}/crossovers` lists edges (`direction`, `other_world_id`, `other_world_name`); `DELETE /api/v2/worlds/{id}/crossovers/{edge_id}` revokes. A duplicate grant racing the unique constraint returns the **existing** edge (200) rather than failing. `POST /api/v2/worlds/crossovers/timeline` mints a **new** World + timeline seeded by a deterministic snapshot merge (source clock wins, no LLM merge, newest-200 sealed-commit scan): bad `kind` or identical source/target worlds → **422**; no grant in either direction → **400**.
- `POST /api/v2/world-vault/onboarding/analyze-card` — Analyse a card for World Architect commit: builds a blueprint by splitting packed personality/scenario text out of the description and filling still-sparse fields (personality, scenario, world description, location rows incl. `atmosphere`, lorebook entries, example dialogue) with one budgeted LLM call per field; authored card text is never rewritten and a failed field keeps its heuristic value — the pass never fails the import. `POST /api/v2/world-vault/onboarding/commit` then commits the blueprint; synthesized lore entries keep `category`/`tags`/`secondary_keys` into `LorebookEntry`. Full gate/budget/retry contract: `docs/backend.md` → "World Architect analyze enrichment".
- Living-world blueprint additions (same two routes): the blueprint now also carries `presence_kind` classification, a synthesised `calendar`, location `coordinates` + `location_connections` (`travel_ticks` clamped 5–240), per-character NPC schedules, and art prompts (`world_banner_prompt` / `world_map_prompt`, per-location `image_prompt`); commit accepts `secondary_npcs` and `location_connections` and writes them as real rows/edges. `POST /api/v2/world-vault/onboarding/enrich-stage` `{stage, blueprint}` runs one enrichment stage on demand (`calendar` | `schedules` | `locations` share one schedules call; `visual_prompts` per-location; `lore` synthesis capped at 8 entries) and returns `{blueprint, stage, engine_used}` — unknown stage **400**. Depth/temperature/budget come from the `ai.enrichment*` config leaves (`docs/config.md`).
- `GET /api/v2/world-vault/onboarding/archetypes` — Seed templates for new worlds; reads `api/templates_data/` (3 files: `cyberpunk`, `high_fantasy`, `space_opera`).
- `POST /api/v2/worlds/{world_id}/overseer/audit` — Run the Lore Overseer (World Judge) agent on an existing world: audits livability and fills concrete gaps. Synchronous LLM pass (no job row; job-enqueue deferred). **404** unknown world.
- `POST /api/v2/worlds/{world_id}/reroll` — Full reroll of an existing world from scratch (uncapped 3-wave Architect, 30–45-entry encyclopedia lorebook). Synchronous; an empty deep-lore wave **commits** waves 1–6 rather than rolling back (`a9d66318`). **404** unknown world. Frontend: World Hub "Full Reroll" button — refetches the dashboard only, so open chat/story readers stay stale until remount.
- `POST /api/v2/worlds/{world_id}/re-enrich` — Synchronous in-place enrichment upgrade of an existing world (no request body). **404** unknown world.
- `POST /api/v2/worlds/{world_id}/art-studio/suggest-prompts` `{model_family?: "illustrious", style_hint?, targets?: [{kind, target_id?}]}` — Suggest per-target art prompts for the Art Studio; targets capped at 24, unknown `model_family` falls back to `illustrious`. Returns `{model_family, preset, prompts}`.
- `POST /api/v2/worlds/{world_id}/art-studio/batch-generate` `{model_family?, checkpoint?, lora?, style_hint?, negative_prompt?, steps?: 1–150, cfg?: 0–30, sampler_name?, scheduler?, items: [{kind, target_id?, prompt, negative_prompt?, width?: 64–4096, height?: 64–4096}]}` — Queue one image job per item (`WorldArtStudioModal`); empty `items` → **400**. Returns `{queued_count, jobs}`.
- `POST /api/v2/worlds/{world_id}/lorekeeper/consolidate` — Run the Lorekeeper consolidation over per-character memories (window 40, characters with <4 memories skipped). Synchronous.
- `POST /api/v2/worlds/{world_id}/npcs/promote` `{name, summary?, default_location?, chat_id?}` — Promote an emergent NPC (discovered during roleplay) into a full cast Character: creates-or-reuses by case-insensitive name within the world (`name[:80]`, `summary[:300]`); empty name **400**. Frontend: `DiscoveredNpcsCard` in the chat workspace; the write also invalidates the chat detail + CHARACTERS + world dashboard (`STATE_MANAGEMENT.md` §5).

### RAG & Embeddings Studio (`/api/v2/rag-studio`)

The embedding-space registry and CPU reranker behind RAG retrieval (overhaul). No authentication. Frontend: `EmbeddingsRerankerTab.jsx` (LLM Studio "embeddings" tab).

- `GET /api/v2/rag-studio/spaces` — List registered embedding spaces (active first, then oldest) with live coverage stats: corpus counts are SQL `COUNT`s (lore entries + character memories + timeline episodes) and per-space vector counts are JOINs against the entity tables, so orphaned vectors never inflate the ratio past 100%. Also returns the reranker config and the providers available for `openai_compatible` spaces.
- `POST /api/v2/rag-studio/spaces` `{name, model_name, backend?: "openai_compatible"|"local_sentence_transformers", provider_id?, id?, probe?: true}` — Register a space; the id is slugified (≤64 chars) from `id` or `<provider>-<model>`. `openai_compatible` requires `provider_id`. Bad backend / empty name or model / duplicate id → **400** (`ValidationError`). `probe: true` probes the embedding dimension at registration.
- `DELETE /api/v2/rag-studio/spaces/{space_id}` — Delete a non-active space and its stored vectors (`{"deleted": true, "space_id"}`). Deleting the **active** space is refused (**400** "Cannot delete the currently active embedding space. Activate another space first."). **404** unknown space.
- `POST /api/v2/rag-studio/spaces/{space_id}/activate` `{role?: "active"|"fallback"}` — Switch the primary (or standby fallback) space in real time; deactivates every other space for that role. Bad role **400**, unknown space **404**.
- `POST /api/v2/rag-studio/spaces/{space_id}/rebuild` `{sync?: false}` — Rebuild all vectors for the space. Default: background task, returns `{"queued": true, progress}`. `sync: true` runs inline and returns the rebuild result. A completed-with-errors rebuild reports status `"partial"` (`rag_spaces_service`). **404** unknown space.
- `GET /api/v2/rag-studio/spaces/{space_id}/rebuild-status` — `{space_id, status, dimensions, vector_count, last_error, progress}`. **404** unknown space.
- `PATCH /api/v2/rag-studio/reranker` `{enabled?, model?, min_score?}` — Update the CPU Cross-Encoder reranker in `config.json` via `update_config` (lock + validation + persist; a prior version called a nonexistent `save_config` and every PATCH 500'd — fixed 2026-12-14 B-0). `model` must be in the allow-list (`AVAILABLE_CPU_RERANKERS`); unknown → **400**. `min_score` must be finite (**400** on `inf`/`nan`), clamped to −15–15. Returns the resolved reranker config. The leaves are `ai.rerankerEnabled` / `ai.rerankerModel` / `ai.rerankerMinScore` (`docs/config.md` §4) — note they are **not** in the `PUT /api/settings` schema; this PATCH is the only writer.
- `POST /api/v2/rag-studio/test-retrieval` `{query, world_id?, space_id?, limit?: 6}` — Live hybrid-RRF + rerank test against World Vault lorebooks; `limit` clamped 1–15, empty query **400**. Runs off-loop via `asyncio.to_thread` on a fresh session.

### Personas (`/api/v2/personas`)

- `GET /api/v2/personas` — List personas.
- `POST /api/v2/personas` — Create a persona.
- `GET /api/v2/personas/{persona_id}` — Fetch a persona.
- `PUT /api/v2/personas/{persona_id}` — Update a persona.
- `DELETE /api/v2/personas/{persona_id}` — Delete a persona.

### Voices (`/api/v2/voices`)

TTS voices. Synthesis and voice design are `task_type="tts"` jobs routed to the `tts-*` provider; the CRUD here is the catalogue they are chosen from. Create/update accept `voice_preset` (the Qwen3 preset timbre, e.g. `friendly`, read by the speak paths before the voice's own prompt fields) — previously a create carrying it 422'd (`extra="forbid"` without the field) and an update silently dropped it. A TTS job whose generation succeeded but whose audio could not be retrieved ends `FAILED` (its `error` names the provider and the expected file count; the job's diagnostics report `error_type: "unexpected"`), not `COMPLETED` with an empty `outputs` list — poll the job status and read `error`, not only the output count. The failure is not retried, because the generation itself succeeded and a retry would re-bill. See `backend.md`.

- `GET /api/v2/voices` — List voices.
- `POST /api/v2/voices` — Create a voice record.
- `GET /api/v2/voices/{voice_id}` — Fetch a voice.
- `PUT /api/v2/voices/{voice_id}` — Update a voice.
- `PATCH /api/v2/voices/{voice_id}` — Partial update.
- `DELETE /api/v2/voices/{voice_id}` — Delete a voice.
- `POST /api/v2/voices/{voice_id}/preview` — Get a voice preview clip.
- `POST /api/v2/voices/design` — Generate new voice designs (enqueues a TTS job).

  There is no `POST /api/v2/voices/speak`. It duplicated
  `POST /api/v2/voices/{voice_id}/preview`, which is the route the frontend
  calls, and it was removed on 2026-10-21.

### Timeline (`/api/v2/timeline`)

- `GET /api/v2/timeline` — Chronological events across the World Vault.

  There is no `/api/v2/timeline/timeline`. This file previously documented one and
  offered a reason for it ("the router mounts at `/api/v2/timeline` and the route
  itself is `/timeline`") which was simply false: `world_vault/__init__.py`
  includes `timeline_router` with no prefix, and `app.openapi()` lists only
  `/api/v2/timeline`. `e2e/activity.spec.js` then requested the doubled path,
  404'd, and threw. One wrong belief here, one broken test there — which is why
  `tests/test_e2e_endpoint_contract.py` now checks every endpoint the specs
  request against the real route table.

### Timelines (first-class)

Distinct from the Activity feed above: every Chat and Story owns one
first-class append-only `Timeline` (commits = turns/beats/`world_tick`
system commits; `docs/backend.md` → "Timelines and tick clocks").

- `GET /api/v2/chats/{chat_id}/timeline` and `GET /api/v2/stories/{story_id}/timeline` — Spine payload: `{timeline{…calendar fields}, commits, forks, head_commit_id, head_seq, tip_commit_id, total_commits, truncated, has_older, oldest_seq}`. `commits` is the **newest 500** (`SPINE_COMMIT_LIMIT`) computed with a bounded query (`COUNT(*)` + ordered `LIMIT`, never a full materialisation); `total_commits`/`truncated` say when the list is partial. Page backwards with `?before_seq=<oldest seq>` — the window is strictly older than that seq, `has_older`/`oldest_seq` drive the next page, and the no-cursor response is unchanged. 404 when the chat/story (or its timeline) is unknown.
- `POST /api/v2/timelines/{timeline_id}/rewind` `{commit_id}` — Move `head_commit_id` to that commit and restore its snapshot. Returns `{timeline_id, head_commit_id, snapshot_approximate}` (`snapshot_approximate` true when no exact ancestor snapshot existed — computed, not hardcoded; story-beat forks report it the same way). Rewind is **never destructive**: the abandoned future stays reachable as the tip, and a SYSTEM marker records the rewind in the transcript. Sending from a rewound HEAD auto-forks.
- `POST /api/v2/timelines/{timeline_id}/time-jump` `{day, tick?, phase?, location_id?, location_label?, summary?}` — **Set** the clock (any direction, tick wins over phase) and append a sealed `time_jump` commit; a rewound timeline refuses (**400**), as do out-of-range ticks and unknown phases. Chat timelines rewrite the live `state_snapshot.world_clock` and append a SYSTEM transcript message; **story timelines store no snapshot on the commit and leave the Story row untouched**. Returns `{timeline_id, commit_id, seq, kind, clock_day, clock_phase, clock_tick, summary}`.
- `POST /api/v2/timelines/{timeline_id}/travel` `{destination_location_id}` — Travel along the `connects_to` graph (`living_world_service.execute_world_travel`): advances the clock by the Dijkstra cost (flat 45 ticks when unreachable — the destination is travelled to regardless), bounds the owner's `chronology_log` to the last 50 entries, updates the chat/story location, appends a sealed `travel` commit (plus a `world_tick` commit when the phase crossing lands on a tick phase), and answers `{timeline_id, commit_id, destination, route, clock, present_characters}`. **Idempotent at the tip**: a repeat call (even cost-0) when the timeline is already at the destination appends neither a commit nor a clock advance (`execute_world_travel` semantic guard), and the optional `Idempotency-Key` header collapses concurrent retries in the dedup window. Rewound timeline or cross-world destination **400**; unknown timeline/destination **404**.
- `POST /api/v2/timelines/{timeline_id}/merge/preview` and `POST /api/v2/timelines/{timeline_id}/merge` `{source_timeline_id, source_commit_id?, strategy: "target_wins"|"source_wins", summary?, record_canon: true}` — Two-parent Git-style merge. Preview writes nothing and returns the would-be `merged_snapshot`, a `diff` (`added_inventory` / `added_quests` / `updated_fields` / `merged_relationships`) and `conflicts`; execute appends the merge commit (`parent_commit_ids=[target_head, source_commit]`), optionally writes a canon `LorebookEntry` (`record_canon`, failures swallowed with `journal_entry_id: null`), and updates the target chat/story snapshot. Reconcile: inventory/quests/relationships union (case-insensitive dedupe), 8 scalar keys conflict-recorded and resolved per strategy, source clock wins only under `source_wins`; all other source-only snapshot keys are **dropped**. Cross-world merges need a crossover grant either way (**400** without); self-merge, bad strategy, empty timelines and a rewound target (execute only) are **400**. **Not idempotent.**
- `POST /api/v2/stories/{story_id}/branches` `{beat_id, branch_name?}` — Fork a story at a beat: mints a **new Story row** + timeline continuing from that beat, reporting a truthful `snapshot_approximate` (**true** when the fork carries no exact ancestor snapshot). (Chat forks live under Chats, §Chats above; commit-anchored chat forks walk to the nearest ancestor carrying a message when the anchor is a genesis/`world_tick`/phase marker.)
- `POST /api/v2/timelines/{timeline_id}/transfer-scenario` `{commit_id?, name?, description?, handoff_summary?, launch_mode?: "chat"|"story", persona_id?}` — Mint a reusable Transfer Scenario bundle at a commit (migration 133), optionally launching a chat/story from it immediately. Bad `launch_mode` **400** (`field: "launch_mode"`); unknown timeline/commit **404**.
- `POST /api/v2/timelines/{timeline_id}/promote-to-canon` `{commit_id?, update_primary_scenario?: true, update_character_defaults?: true}` — Write the timeline head snapshot (clock, location, NPC whereabouts) back onto the World's primary opening Scenario and Character default locations/times — the explicit bridge from a per-timeline universe into base-World canon. **404** unknown timeline.

### Gallery

There is no `GET /api/v2/gallery`. It was a second URL for the gallery
listing — byte-identical to `GET /api/files`, which the frontend calls — and
it existed for exactly one reason: it called the gallery route handler as a
plain Python call, so FastAPI never resolved the callee's
`Query(..., ge=1, le=MAX_BATCH_ITEMS)` default and `?limit=100000000`
materialised the whole assets table. The alias was removed on 2026-10-21; the
paginated, filterable, DB-backed listing is `GET /api/v2/assets`.

## Files & Media

- `GET /api/view/{path:path}` — Serve a source/output file (URL-decoded server-side).
- `GET /api/thumbnail/{size}/{filename:path}` — Serve a pre-generated thumbnail (`size=medium`); falls back to the full image.

## WebSocket / Socket.IO (`/socket.io`)

Real-time job lifecycle, reconciliation, model and provider status (replaces SSE
for these streams). The full taxonomy, rooms and client protocol are in
`docs/events.md`.

- `job.created` / `job.updated` / `job.progress` / `job.post_processing` /
  `job.completed` / `job.failed` / `job.cancelled` — per-`job_id` updates
  (primary transport for `useJobStatus` / `useLLMJobResult`; JS polling
  fallback). These are the members that exist; there is no `download.*` family.
- `provider.status` — live provider health/connection changes.
- `provider.stats_update` — Modal stats and sync counts.
- `model.status_update`, `model.sync_*` — per-provider model state and
  download/reconcile progress.
- `reconciliation.started` / `.progress` / `.completed` / `.failed` — model
  reconciliation. There is no `reconciliation.update`.

Separate from this client socket, external workers attach on
`/ws/worker/{provider_id}` (the `external_worker` runtime mode) to receive jobs
and stream results back. It is not part of the OpenAPI schema, so the generated
route index cannot list it; the protocol, token and cross-process dispatch are
documented in `docs/architecture.md`.

### Providers (`/api/v2/providers`)

The list below is a summary of the main operations; the generated index at the
end of this file is the complete surface, including the lifecycle,
credential, diagnostics and deploy groups added below.

- `GET /api/v2/providers`: List all configured providers.
- `POST /api/v2/providers`: Register a new provider.
- `GET /api/v2/providers/{provider_id}`: Get provider details.
- `PUT /api/v2/providers/{provider_id}`: Update provider config/credentials.
- `PATCH /api/v2/providers/{provider_id}`: Update provider (alias for PUT).
- `DELETE /api/v2/providers/{provider_id}`: Remove provider.
- `GET /api/v2/providers/schemas`: Per-type credential/config schema. The Providers UI is rendered entirely from it.
- `POST /api/v2/providers/test-connection`: Probe credentials before saving a row.
- `GET|PUT /api/v2/providers/{provider_id}/credentials` and `DELETE …/credentials/{key}`: Read (masked), set, and remove individual credential keys.
- `POST /api/v2/providers/{provider_id}/worker-token` / `DELETE`: Issue or revoke a worker token for a remote-agent provider.
- `GET …/diagnostics`, `GET …/live-metrics`, `POST …/ping`, `POST …/test`,
  `POST …/free-vram`, `POST …/vram-refresh`, `POST …/shutdown`: liveness and
  VRAM probes for one provider. `POST …/test` returns the engine's whole
  `check_health` dict under `details`, so the serverless container state added
  in 2026-12-03 is visible there (`details.runners`, `details.container_state`,
  and `details.status: "cold"` when no container is warm — `ready` stays true,
  so a cold provider is not unhealthy). `GET /api/v2/providers` does **not**
  carry `runners`: the status card copies only GPU/policy/warm/component fields
  out of the engine's last health, and the UI lifecycle badge reads the
  *estimated* warm window, not the measured count.
- `GET /api/v2/providers/deploy/targets`: What this host can deploy, and whether `scripts/deploy.sh` is present.
- `POST /api/v2/providers/deploy`: Run `scripts/deploy.sh` for one target (`stream: true` for NDJSON). See `docs/scripts.md`.
- `GET /api/v2/providers/{provider_id}/logs`: Latest deploy, recent job errors and diagnostics for one provider. A failed query returns `query_error` with the reason; `recent_failures: []` without it means the query genuinely found none, so the UI can say "lookup failed" instead of "nothing failed".
- `GET /api/v2/providers/config/load-balancing`: Current load-balancer configuration with stats.
- `PUT /api/v2/providers/config/load-balancing`: Update load-balancer configuration.
- `POST /api/v2/providers/{provider_id}/reconcile`: Trigger model sync for a provider.
- `GET /api/v2/providers/{provider_id}/reconciliation-status`: Get reconciliation status for a provider.
- `POST /api/v2/providers/{provider_id}/reconciliation-event`: Trigger a reconciliation event.
- `GET /api/v2/providers/{provider_id}/modal-stats`: Provider storage/model counts (cached 30s).
- `GET /api/v2/providers/{provider_id}/sync-status`: V2-backed sync counts for a provider.
- `GET /api/v2/providers/{provider_id}/models`: Provider models grouped by directory.
- `GET /api/v2/providers/{provider_id}/models/discovered`: Files found on the provider but not yet in the model table. A failed discovery returns `{models: [], count: 0, error: "…"}` — read `error`, not `count`. With `directory=all` the route reads each scan directory separately: one that cannot be read is logged (`provider_discovered_models_dir_failed`) and contributes nothing while the response keeps its normal shape, so an unexpectedly short list can mean a partial scan rather than an empty directory.
- `POST /api/v2/providers/{provider_id}/models/sync` and `…/models/download`: Start a manifest sync or a single-file download. A provider with no reachable in-process engine (direct/remote) answers **502 `PROVIDER_ERROR`** from `…/models/download`, not an uncoded 500.
- `DELETE /api/v2/providers/{provider_id}/models`: Delete a model file from a provider. **Strict**: the database row flips only after the engine confirms the unlink; a non-in-process provider, a missing engine, an engine exception, or a falsy confirmation answers **502** with the row's status unchanged (sidecar failures remain log-only), so `status: "success"` now means the file is actually gone. A caller that needs certainty can still poll `sync-status`.
- `POST /api/v2/providers/models/custom`: Create a custom model entry and trigger downloads.
  `directory` is allowlisted against the engine's model-tree list (plus
  `models/llm`, where GGUF weights live), in either spelling (`loras` or
  `models/loras`); anything else is a 400. It becomes `ModelV2.directory` and
  then `models/{directory}/{filename}`, the path the worker is asked to write,
  so it is the same list `POST /api/batch/delete` accepts.
- `POST /api/v2/providers/{provider_id}/setup`: Run provider setup (initialize directories).
- `POST /api/v2/providers/cleanup-orphaned-statuses`: Clean up orphaned provider status records.
- `POST /api/v2/providers/state/cleanup`: Maintenance cleanup for provider state.

### Collections (`/api/v2/collections`)

The prefix is `/api/v2/collections`. This file previously documented `/api/collections`, which does not exist — every entry in the section 404'd.

- `GET /api/v2/collections`: List all collections.
- `POST /api/v2/collections`: Create a new collection.
- `GET /api/v2/collections/{collection_id}`: Get collection details.
- `PUT /api/v2/collections/{collection_id}`: Update a collection.
- `DELETE /api/v2/collections/{collection_id}`: Delete a collection.
- `POST /api/v2/collections/{collection_id}/images`: Add images to a collection.
- `DELETE /api/v2/collections/{collection_id}/images`: Remove images from a collection.
- `POST /api/v2/collections/move`: Move images between collections.
- `GET /api/v2/collections/by-character/{character_id}`: Get the collection for one character.
- `GET /api/v2/collections/by-characters`: Batch lookup for several characters at once.
- `POST /api/v2/collections/import`: Import collections.
- `GET /api/v2/collections/export`: Export collections.

The Characters, Chats, Lorebooks, Scenarios, Stories and LLM Config sections above cover those families; this file used to carry a second, thinner copy of each one further down, with a different prefix for two of them. The duplicates were removed and their three unique entries folded into the sections above (`PATCH /api/v2/chats/{chat_id}`, `POST …/chapters/{chapter_id}/illustrate`, and the fourth LLM endpoint).

### Prompts (`/api/prompts`)

- `GET /api/prompts`: List prompts (supports search, pagination).
- `POST /api/prompts`: Create a prompt.
- `GET /api/prompts/{prompt_id}`: Get a prompt.
- `PUT /api/prompts/{prompt_id}`: Update a prompt.
- `DELETE /api/prompts/{prompt_id}`: Delete a prompt.
- `POST /api/prompts/{prompt_id}/use`: Increment usage count.
- `POST /api/prompts/import`: Import prompts.
- `GET /api/prompts/categories`: List prompt categories.
- `GET /api/prompts/favorites`: List favorite prompts.
- `GET /api/prompts/most-used`: List most-used prompts.

### Settings (`/api/settings`)

`PUT /api/settings` accepts exactly the six sections declared on
`SettingsUpdate` (`jobs`, `api`, `generator`, `ai`, `image_processing`,
`roleplay`); a PUT naming any other section — including the five removed on
2026-12-06 (`worker`, `model_sync`, `downloads`, `modal`, `jobs_cleanup`) —
is a **422**. See `docs/config.md`.

- `GET /api/settings`: Read runtime settings.
- `PUT /api/settings`: Persist runtime settings.
- `PUT /api/settings/system-prompts`: Update system-prompt blocks. An
  unknown block key is a **400** listing the dropped keys and the accepted
  ones (nothing is persisted); an explicit empty value clears that block's
  override back to its default. The success response reports which keys it
  `cleared`.
- `GET /api/settings/schema`: Get settings JSON schema.
- `POST /api/settings/reset`: Reset settings to defaults.
- `GET /api/settings/branding`: Get branding configuration.
- `POST /api/settings/branding`: Update branding configuration.
- `GET /api/settings/session`: Get current session info.
- `POST /api/settings/session`: Update session info.
- `GET /api/settings/presets`: List saved presets.

### Statistics (`/api/statistics`)

- `GET /api/statistics`: Retrieve usage and metadata statistics.
- `GET /api/statistics/detailed`: Detailed statistics. Query: `timeRange` —
  one of `24h`, `7d`, `30d`, or `all` (default), the same values the Statistics
  page offers. Any other value is **400** (`field: "timeRange"`); it used to
  fall through to lifetime totals behind a chart labelled "last 7 days".
- `GET /api/statistics/summary`: Summary statistics.

### Files

- `GET /api/files`: List files in a directory. `directory` accepts `output`,
  `output/<subpath>` or `models/<type>` (anything else is 400). For output
  listings, `limit` above 200 is rejected with **400** (`field: "limit"`),
  not clamped: every item carries its whole `metadata_` jsonb blob, so a
  page is a payload budget, and a silent clamp made a client paging against
  `total` believe it had the whole set. The `models/<type>` branch still
  pages up to 500 rows per request.
  Parameters: `limit` (default 20, `1..MAX_BATCH_ITEMS`), `offset`, `sort`
  (default `date_desc`), `search` and `tags` (both substring/ILIKE terms over the
  metadata blob, each length-bounded), `model_type`, `base_model`, `show_nsfw`,
  `workspace`, `character_id`, `story_id`. The answer is `{files, total}`, where
  `total` is a real `count(*)` over the same filter — that is what a client pages
  against (`useModelDirectories` walks the model directories 500 rows at a time
  until `files.length >= total`). Accepted `sort` values for a model directory:
  `name_asc`/`name_desc`, `size_desc`, `date_asc`/`date_desc`, `date_added_asc`/
  `date_added_desc`, `date_updated_asc`/`date_updated_desc`, `rating_desc`. An
  unknown `sort` is not validated at the route edge: the repository raises
  `ValueError`, the models branch catches it and re-tries the filesystem scan,
  and answers **200** with `{"source": "filesystem_fallback", "degraded": true}`
  — a declared degradation, not a silent one. Only if that scan also fails is it
  a **503**. The `output` branch has no fallback: any query failure is a 503.
- `DELETE /api/files/{filename}`: Delete one file. A directory is **not** deleted
  (its rows are soft-deleted, the directory stays) and the response says so.
  A delete is not only the file: the same path is dropped from
  `StoryChapter.image_paths`, `Message.image_path` and every
  `CollectionImage` naming it, and the `image_count` / date bounds / cover of
  the generation sessions it belonged to are recomputed. The gallery deletes by
  basename, so the references are matched against the *indexed* rows the request
  resolved to, not against the string the client sent.
- `GET /api/view/{path}`: Serve an output image by relative path.
- `GET /api/thumbnail/{size}/{filename}`: Serve a thumbnail by size and filename.
- `POST /api/upload`: Upload an image file (up to 500 MB).
- `POST /api/upload/input`: Upload an input file (up to 50 MB,
  `COMFY_MAX_INPUT_SIZE_MB`).
- `POST /api/upload/mask`: Upload a mask file (same 50 MB cap).
- `POST /api/batch/delete`: Batch delete files. The response reports
  `deleted` (count), `failed` and `skipped` (filename lists) separately, and
  `status` is `"partial"` whenever anything failed or was skipped — including a
  matched directory, a model row whose file is already gone, and a blocked
  path traversal. `deleted: 20, status: "success"` while two files are still on
  disk is the response this used to send.
- `POST /api/files/cleanup-inputs`: Delete temporary masks and orphaned uploads
  older than `max_age_days` (1–365, default 7).
- `POST /api/files/batch-download`: Batch download as an archive.
- `POST /api/files/metadata/batch`: Get metadata for multiple files in batch.

There is no provider file proxy. This file documented one; no such route exists, and provider files are reached through `GET /api/v2/assets/{asset_id}/file` instead.

```
GET /api/files/proxy/{provider_id}/{path}    (does not exist)
```



### Health

- `GET /api/live`: Liveness — the process is up. Checks nothing else, by design.
- `GET /api/ready`: Readiness — includes a database query (`SELECT 1`).

This was three endpoints: `/api/health` was a second name for the constant that
`/api/live` returns, with no callers outside a test, while the provider workers
exposed `/live` and the compose healthcheck used `/api/ready`. The provider

### Metrics

- `GET /metrics`: Prometheus metrics endpoint.

### WebSocket

- Endpoint: the socket.io path on the same origin as the frontend —
  `ws://localhost:5174/socket.io` locally, `wss://comfy.lan.thenaha.my.id/socket.io`
  through Traefik. The backend also answers `ws://127.0.0.1:8002/socket.io` on
  the host (see "Base URL"), but the frontend always connects through its own
  origin.
- Clients subscribe to job/provider events and receive real-time updates (created, progress, completed, failed, cancelled).

---

## Route index (generated)

<!-- BEGIN GENERATED ROUTE INDEX -->

<!-- Generated by scripts/generate_api_docs.py. Do not edit by hand. -->

The live surface is **358 paths / 450 operations**. Everything below is
derived from `app.openapi()`, so it cannot name a route that does not exist.

### Characters

- `GET`, `POST` `/api/v2/characters`
- `POST` `/api/v2/characters/import`
- `POST` `/api/v2/characters/import/analyze`
- `POST` `/api/v2/characters/import/commit`
- `POST` `/api/v2/characters/reorder`
- `GET`, `PUT`, `PATCH`, `DELETE` `/api/v2/characters/{character_id}`
- `GET`, `POST` `/api/v2/characters/{character_id}/avatar`
- `POST` `/api/v2/characters/{character_id}/avatar/animate`
- `POST` `/api/v2/characters/{character_id}/clone`
- `GET` `/api/v2/characters/{character_id}/export`
- `GET` `/api/v2/characters/{character_id}/export/preview`
- `GET` `/api/v2/characters/{character_id}/expressions`
- `POST` `/api/v2/characters/{character_id}/expressions/generate`

### Chats

- `GET`, `POST` `/api/v2/chats`
- `POST` `/api/v2/chats/import`
- `GET`, `PATCH`, `DELETE` `/api/v2/chats/{chat_id}`
- `GET`, `POST` `/api/v2/chats/{chat_id}/branches`
- `POST` `/api/v2/chats/{chat_id}/compress-episodes`
- `GET` `/api/v2/chats/{chat_id}/director-traces`
- `POST` `/api/v2/chats/{chat_id}/director/evaluate`
- `GET` `/api/v2/chats/{chat_id}/episodes`
- `GET` `/api/v2/chats/{chat_id}/export`
- `POST` `/api/v2/chats/{chat_id}/export-story`
- `POST` `/api/v2/chats/{chat_id}/illustrate`
- `GET` `/api/v2/chats/{chat_id}/images`
- `POST` `/api/v2/chats/{chat_id}/impersonate`
- `GET` `/api/v2/chats/{chat_id}/jobs`
- `GET`, `POST` `/api/v2/chats/{chat_id}/messages`
- `PATCH`, `DELETE` `/api/v2/chats/{chat_id}/messages/{message_id}`
- `GET` `/api/v2/chats/{chat_id}/messages/{message_id}/alternates`
- `POST` `/api/v2/chats/{chat_id}/messages/{message_id}/generate-swipe`
- `POST` `/api/v2/chats/{chat_id}/messages/{message_id}/narrate`
- `PATCH` `/api/v2/chats/{chat_id}/messages/{message_id}/pin`
- `POST` `/api/v2/chats/{chat_id}/messages/{message_id}/swipe`
- `POST` `/api/v2/chats/{chat_id}/narrative-beat`
- `POST` `/api/v2/chats/{chat_id}/regenerate`
- `POST` `/api/v2/chats/{chat_id}/rollback`
- `POST` `/api/v2/chats/{chat_id}/scene`
- `PATCH` `/api/v2/chats/{chat_id}/state-snapshot`
- `POST` `/api/v2/chats/{chat_id}/suggest`
- `GET` `/api/v2/chats/{chat_id}/suggested-actions`
- `GET` `/api/v2/chats/{chat_id}/system-prompt`
- `GET` `/api/v2/chats/{chat_id}/timeline`

### Stories

- `GET`, `POST` `/api/v2/stories`
- `POST` `/api/v2/stories/batch-generate`
- `POST` `/api/v2/stories/image-to-story`
- `POST` `/api/v2/stories/parse`
- `GET` `/api/v2/stories/published/{token}`
- `GET` `/api/v2/stories/published/{token}/export`
- `GET`, `PUT`, `DELETE` `/api/v2/stories/{story_id}`
- `POST` `/api/v2/stories/{story_id}/adopt-worldbuilding`
- `POST` `/api/v2/stories/{story_id}/branches`
- `GET`, `POST` `/api/v2/stories/{story_id}/chapters` — List a story's chapters.
- `POST` `/api/v2/stories/{story_id}/chapters/reorder` — Reorder the chapter list.
- `GET`, `PUT`, `DELETE` `/api/v2/stories/{story_id}/chapters/{chapter_id}` — Read or replace one chapter.
- `POST` `/api/v2/stories/{story_id}/chapters/{chapter_id}/ai-action`
- `POST` `/api/v2/stories/{story_id}/chapters/{chapter_id}/beats`
- `PATCH`, `DELETE` `/api/v2/stories/{story_id}/chapters/{chapter_id}/beats/{beat_id}`
- `POST` `/api/v2/stories/{story_id}/chapters/{chapter_id}/beats/{beat_id}/select-alternate`
- `POST` `/api/v2/stories/{story_id}/chapters/{chapter_id}/branch`
- `POST` `/api/v2/stories/{story_id}/chapters/{chapter_id}/continue`
- `POST` `/api/v2/stories/{story_id}/chapters/{chapter_id}/discover-worldbuilding`
- `POST` `/api/v2/stories/{story_id}/chapters/{chapter_id}/export-comic`
- `POST` `/api/v2/stories/{story_id}/chapters/{chapter_id}/illustrate`
- `POST` `/api/v2/stories/{story_id}/chapters/{chapter_id}/narrate`
- `POST` `/api/v2/stories/{story_id}/chapters/{chapter_id}/retry-last`
- `GET`, `POST` `/api/v2/stories/{story_id}/chapters/{chapter_id}/revisions`
- `POST` `/api/v2/stories/{story_id}/chapters/{chapter_id}/revisions/{revision_id}/restore`
- `GET` `/api/v2/stories/{story_id}/export`
- `GET` `/api/v2/stories/{story_id}/images`
- `POST` `/api/v2/stories/{story_id}/publish` — Publish a story to a token URL.
- `POST` `/api/v2/stories/{story_id}/start-chat`
- `GET` `/api/v2/stories/{story_id}/timeline`
- `POST` `/api/v2/stories/{story_id}/unpublish`

### Worlds

- `GET`, `POST` `/api/v2/worlds`
- `POST` `/api/v2/worlds/crossovers/timeline`
- `GET`, `PUT`, `DELETE` `/api/v2/worlds/{world_id}`
- `POST` `/api/v2/worlds/{world_id}/art-studio/batch-generate`
- `POST` `/api/v2/worlds/{world_id}/art-studio/suggest-prompts`
- `GET`, `POST` `/api/v2/worlds/{world_id}/crossovers`
- `DELETE` `/api/v2/worlds/{world_id}/crossovers/{edge_id}`
- `GET` `/api/v2/worlds/{world_id}/dashboard`
- `POST` `/api/v2/worlds/{world_id}/fill-missing-art`
- `POST` `/api/v2/worlds/{world_id}/generate-art`
- `POST` `/api/v2/worlds/{world_id}/generate-starter-art`
- `POST` `/api/v2/worlds/{world_id}/lorekeeper/consolidate`
- `POST` `/api/v2/worlds/{world_id}/npcs/promote`
- `POST` `/api/v2/worlds/{world_id}/overseer/audit`
- `GET` `/api/v2/worlds/{world_id}/overseer/audit/{audit_job_id}`
- `GET` `/api/v2/worlds/{world_id}/presence`
- `POST` `/api/v2/worlds/{world_id}/re-enrich`
- `POST` `/api/v2/worlds/{world_id}/reroll`
- `GET` `/api/v2/worlds/{world_id}/timeline-graph`
- `GET` `/api/v2/worlds/{world_id}/timelines`
- `GET` `/api/v2/worlds/{world_id}/travel-path`

### World Vault (aggregates)

- `GET` `/api/v2/world-vault/entities`
- `POST` `/api/v2/world-vault/estimate-tokens`
- `GET`, `POST` `/api/v2/world-vault/graph-edges`
- `DELETE` `/api/v2/world-vault/graph-edges/{edge_id}`
- `GET`, `PUT`, `DELETE` `/api/v2/world-vault/graph-layout/`
- `POST` `/api/v2/world-vault/onboarding/analyze-card`
- `POST` `/api/v2/world-vault/onboarding/analyze-character/{character_id}`
- `POST` `/api/v2/world-vault/onboarding/analyze-document`
- `POST` `/api/v2/world-vault/onboarding/analyze-story-text`
- `GET` `/api/v2/world-vault/onboarding/archetypes`
- `POST` `/api/v2/world-vault/onboarding/batch-start`
- `GET` `/api/v2/world-vault/onboarding/batch/{batch_id}`
- `POST` `/api/v2/world-vault/onboarding/commit`
- `POST` `/api/v2/world-vault/onboarding/commit-canon/{chat_id}`
- `POST` `/api/v2/world-vault/onboarding/compile-story/{chat_id}`
- `POST` `/api/v2/world-vault/onboarding/crossover-preview`
- `POST` `/api/v2/world-vault/onboarding/enrich-field`
- `POST` `/api/v2/world-vault/onboarding/enrich-stage`
- `POST` `/api/v2/world-vault/onboarding/extract-scenarios`
- `POST` `/api/v2/world-vault/onboarding/extract-statekeeper`
- `POST` `/api/v2/world-vault/onboarding/extract-visual-tags`
- `POST` `/api/v2/world-vault/onboarding/extract-world-lore`
- `POST` `/api/v2/world-vault/onboarding/fast-travel/{chat_id}`
- `POST` `/api/v2/world-vault/onboarding/ingest-story-chained`
- `POST` `/api/v2/world-vault/onboarding/reverse-vision/{chat_id}`
- `GET` `/api/v2/world-vault/onboarding/templates`
- `POST` `/api/v2/world-vault/onboarding/visualize-item/{chat_id}`
- `POST` `/api/v2/world-vault/onboarding/world-tick/{world_id}`
- `GET` `/api/v2/world-vault/relationships`
- `GET` `/api/v2/world-vault/search`

### Lorebooks

- `GET`, `POST` `/api/v2/lorebooks`
- `GET`, `PUT`, `DELETE` `/api/v2/lorebooks/{lorebook_id}`
- `GET`, `POST` `/api/v2/lorebooks/{lorebook_id}/entries`
- `POST` `/api/v2/lorebooks/{lorebook_id}/entries/bulk-delete`
- `PUT`, `DELETE` `/api/v2/lorebooks/{lorebook_id}/entries/{entry_id}`
- `GET` `/api/v2/lorebooks/{lorebook_id}/export`
- `POST` `/api/v2/lorebooks/{lorebook_id}/import`
- `POST` `/api/v2/lorebooks/{lorebook_id}/reindex`
- `GET` `/api/v2/lorebooks/{lorebook_id}/search`

### Locations

- `GET`, `POST` `/api/v2/locations`
- `GET` `/api/v2/locations/search`
- `GET`, `PUT`, `PATCH`, `DELETE` `/api/v2/locations/{location_id}`
- `POST` `/api/v2/locations/{location_id}/generate-image`
- `POST` `/api/v2/locations/{location_id}/image`

### Sessions

- `GET`, `POST` `/api/v2/sessions` — List generation sessions.
- `POST` `/api/v2/sessions/detect`
- `GET`, `PATCH`, `DELETE` `/api/v2/sessions/{session_id}`
- `GET`, `POST` `/api/v2/sessions/{session_id}/assets`
- `DELETE` `/api/v2/sessions/{session_id}/assets/{asset_id}`
- `POST` `/api/v2/sessions/{session_id}/merge`
- `POST` `/api/v2/sessions/{session_id}/split`

### Timeline

- `GET` `/api/v2/timeline`
- `POST` `/api/v2/timelines/{timeline_id}/commit-story-chapter`
- `POST` `/api/v2/timelines/{timeline_id}/merge`
- `POST` `/api/v2/timelines/{timeline_id}/merge/preview`
- `POST` `/api/v2/timelines/{timeline_id}/open-chat`
- `POST` `/api/v2/timelines/{timeline_id}/open-story`
- `POST` `/api/v2/timelines/{timeline_id}/promote-to-canon`
- `GET` `/api/v2/timelines/{timeline_id}/promote-to-canon/preview`
- `POST` `/api/v2/timelines/{timeline_id}/pulse`
- `POST` `/api/v2/timelines/{timeline_id}/rewind`
- `POST` `/api/v2/timelines/{timeline_id}/time-jump`
- `POST` `/api/v2/timelines/{timeline_id}/transfer-scenario`
- `POST` `/api/v2/timelines/{timeline_id}/travel`

### Memories

- `GET`, `POST` `/api/v2/memories`
- `GET` `/api/v2/memories/character/{character_id}`
- `POST` `/api/v2/memories/reindex` — Re-embed every memory. Expensive.
- `GET` `/api/v2/memories/search/semantic`
- `GET`, `PUT`, `DELETE` `/api/v2/memories/{memory_id}`

### Collections

- `GET`, `POST` `/api/v2/collections`
- `GET` `/api/v2/collections/by-character/{character_id}`
- `GET` `/api/v2/collections/by-characters`
- `GET` `/api/v2/collections/export`
- `POST` `/api/v2/collections/import`
- `POST` `/api/v2/collections/move`
- `GET`, `PUT`, `DELETE` `/api/v2/collections/{collection_id}`
- `POST`, `DELETE` `/api/v2/collections/{collection_id}/images`

### Assets

- `GET` `/api/v2/assets`
- `POST` `/api/v2/assets/auto-tag`
- `GET` `/api/v2/assets/dates`
- `GET` `/api/v2/assets/facet`
- `GET` `/api/v2/assets/{asset_id}/file`
- `POST` `/api/v2/assets/{asset_id}/move`
- `GET` `/api/v2/assets/{asset_id}/thumb`

### Models

- `POST` `/api/v2/models/`
- `POST` `/api/v2/models/autopopulate-all`
- `POST` `/api/v2/models/autopopulate-candidates/batch`
- `GET` `/api/v2/models/autopopulate-pending`
- `GET` `/api/v2/models/autopopulate-status`
- `GET` `/api/v2/models/catalog`
- `POST` `/api/v2/models/check-installed/batch`
- `GET` `/api/v2/models/check-installed/{civitai_model_id}`
- `GET` `/api/v2/models/directory/{directory}`
- `GET` `/api/v2/models/external/civitai`
- `GET` `/api/v2/models/external/civitai/enums`
- `GET` `/api/v2/models/external/civitai/tags`
- `GET` `/api/v2/models/external/huggingface`
- `POST` `/api/v2/models/external/parse`
- `POST` `/api/v2/models/maintenance/backfill-statuses`
- `POST` `/api/v2/models/maintenance/cleanup-orphans`
- `POST` `/api/v2/models/maintenance/resync-all`
- `POST` `/api/v2/models/maintenance/{model_id}/check-dependencies`
- `POST` `/api/v2/models/maintenance/{model_id}/resync`
- `GET`, `POST` `/api/v2/models/maintenance/{model_id}/tags`
- `DELETE` `/api/v2/models/maintenance/{model_id}/tags/{tag}`
- `GET` `/api/v2/models/preview/{model_id}`
- `DELETE` `/api/v2/models/providers/{provider_id}/reset-status`
- `GET` `/api/v2/models/providers/{provider_id}/sync-manifest`
- `GET` `/api/v2/models/search`
- `GET` `/api/v2/models/search/tag/{tag}`
- `GET` `/api/v2/models/storage-breakdown`
- `GET` `/api/v2/models/sync-manifest`
- `PUT` `/api/v2/models/versions/{version_id}/toggle`
- `GET`, `DELETE` `/api/v2/models/{model_id}`
- `POST` `/api/v2/models/{model_id}/autopopulate`
- `GET` `/api/v2/models/{model_id}/autopopulate-candidates`
- `GET` `/api/v2/models/{model_id}/autopopulate-search`
- `PUT` `/api/v2/models/{model_id}/default-version`
- `GET` `/api/v2/models/{model_id}/generation-info`
- `GET` `/api/v2/models/{model_id}/versions`

### Providers

- `GET`, `POST` `/api/v2/providers/`
- `POST` `/api/v2/providers/cleanup-orphaned-statuses`
- `GET`, `PUT` `/api/v2/providers/config/load-balancing`
- `POST` `/api/v2/providers/deploy`
- `GET` `/api/v2/providers/deploy/targets`
- `POST` `/api/v2/providers/models/custom`
- `GET` `/api/v2/providers/schemas`
- `POST` `/api/v2/providers/state/cleanup`
- `POST` `/api/v2/providers/test-connection`
- `GET`, `PUT`, `PATCH`, `DELETE` `/api/v2/providers/{provider_id}`
- `GET`, `PUT` `/api/v2/providers/{provider_id}/credentials`
- `DELETE` `/api/v2/providers/{provider_id}/credentials/{key}`
- `GET` `/api/v2/providers/{provider_id}/diagnostics`
- `POST` `/api/v2/providers/{provider_id}/free-vram`
- `GET` `/api/v2/providers/{provider_id}/live-metrics`
- `GET` `/api/v2/providers/{provider_id}/logs`
- `GET` `/api/v2/providers/{provider_id}/modal-stats`
- `GET`, `DELETE` `/api/v2/providers/{provider_id}/models`
- `GET` `/api/v2/providers/{provider_id}/models/discovered`
- `POST` `/api/v2/providers/{provider_id}/models/download`
- `POST` `/api/v2/providers/{provider_id}/models/sync`
- `POST` `/api/v2/providers/{provider_id}/ping`
- `POST` `/api/v2/providers/{provider_id}/reconcile`
- `POST` `/api/v2/providers/{provider_id}/reconciliation-event`
- `GET` `/api/v2/providers/{provider_id}/reconciliation-status`
- `POST` `/api/v2/providers/{provider_id}/setup`
- `POST` `/api/v2/providers/{provider_id}/shutdown`
- `GET` `/api/v2/providers/{provider_id}/sync-status`
- `POST` `/api/v2/providers/{provider_id}/test`
- `POST` `/api/v2/providers/{provider_id}/vram-refresh`
- `POST`, `DELETE` `/api/v2/providers/{provider_id}/worker-token`

### Voices

- `GET`, `POST` `/api/v2/voices`
- `POST` `/api/v2/voices/design`
- `GET` `/api/v2/voices/presets`
- `GET`, `PUT`, `PATCH`, `DELETE` `/api/v2/voices/{voice_id}`
- `POST` `/api/v2/voices/{voice_id}/preview`

### Scenarios

- `GET`, `POST` `/api/v2/scenarios`
- `GET`, `PUT`, `DELETE` `/api/v2/scenarios/{scenario_id}`
- `POST` `/api/v2/scenarios/{scenario_id}/apply`
- `POST` `/api/v2/scenarios/{scenario_id}/launch`

### Jobs

- `GET`, `POST`, `DELETE` `/api/jobs`
- `POST` `/api/jobs/acknowledge-all`
- `GET` `/api/jobs/active`
- `GET` `/api/jobs/breakdown`
- `GET` `/api/jobs/failed`
- `GET` `/api/jobs/queue`
- `POST` `/api/jobs/reconcile-chat-replies` — Rewrite chat replies against their jobs.
- `POST` `/api/jobs/recover`
- `GET` `/api/jobs/search`
- `GET` `/api/jobs/stats/costs`
- `GET` `/api/jobs/stats/summary`
- `POST` `/api/jobs/validate`
- `GET`, `DELETE` `/api/jobs/{job_id}`
- `POST` `/api/jobs/{job_id}/acknowledge`
- `POST` `/api/jobs/{job_id}/cancel`
- `GET` `/api/jobs/{job_id}/diagnostics`
- `POST` `/api/jobs/{job_id}/retry`

### Files

- `GET` `/api/files`
- `POST` `/api/files/batch-download`
- `POST` `/api/files/cleanup-inputs`
- `POST` `/api/files/metadata/batch`
- `DELETE` `/api/files/{filename}`

### Settings

- `GET`, `PUT` `/api/settings`
- `GET`, `POST` `/api/settings/branding`
- `GET`, `POST` `/api/settings/favorites`
- `GET` `/api/settings/presets`
- `POST` `/api/settings/reset`
- `GET` `/api/settings/scheduler`
- `PATCH` `/api/settings/scheduler/{job_id}`
- `POST` `/api/settings/scheduler/{job_id}/run`
- `GET` `/api/settings/schema`
- `GET`, `POST` `/api/settings/session`
- `GET`, `PUT` `/api/settings/system-prompts`
- `GET`, `POST` `/api/settings/system-prompts/library`
- `PUT`, `DELETE` `/api/settings/system-prompts/library/{key}`

### Statistics

- `GET` `/api/statistics`
- `GET` `/api/statistics/detailed`
- `GET` `/api/statistics/summary`

### Prompts

- `GET`, `POST` `/api/prompts`
- `GET` `/api/prompts/categories`
- `GET` `/api/prompts/export`
- `GET` `/api/prompts/favorites`
- `POST` `/api/prompts/import`
- `POST` `/api/prompts/magic`
- `GET` `/api/prompts/most-used`
- `GET`, `PUT`, `DELETE` `/api/prompts/{prompt_id}`
- `POST` `/api/prompts/{prompt_id}/use`

### Generation

- `POST` `/api/generate`
- `POST` `/api/generate/batch`
- `POST` `/api/generate/interrogate`

### Nodes

- `GET` `/api/nodes/capabilities`
- `GET` `/api/nodes/object_info`

### Upload

- `POST` `/api/upload`
- `POST` `/api/upload/input`
- `POST` `/api/upload/mask`

### Other

- `GET` `/`
- `POST` `/api/batch/delete`
- `GET` `/api/live`
- `GET` `/api/ready`
- `GET` `/api/thumbnail/{size}/{filename}`
- `GET`, `POST` `/api/v2/agents`
- `POST` `/api/v2/agents/simulate`
- `GET`, `PUT`, `DELETE` `/api/v2/agents/{agent_id}`
- `GET`, `POST` `/api/v2/agents/{agent_id}/avatar`
- `GET`, `POST` `/api/v2/agents/{agent_id}/variants`
- `GET`, `PUT`, `DELETE` `/api/v2/agents/{agent_id}/variants/{variant_id}`
- `POST` `/api/v2/agents/{agent_id}/variants/{variant_id}/activate`
- `GET`, `POST` `/api/v2/asset/{asset_id}/tags`
- `DELETE` `/api/v2/asset/{asset_id}/tags/{tag}`
- `GET` `/api/v2/llm/agents/with-variants`
- `GET` `/api/v2/llm/available-models`
- `GET` `/api/v2/llm/catalog`
- `GET`, `PUT` `/api/v2/llm/decision-pipeline`
- `POST` `/api/v2/llm/decisions/evaluate`
- `GET` `/api/v2/llm/default-provider`
- `GET` `/api/v2/llm/director/gates`
- `PUT`, `DELETE` `/api/v2/llm/model-capabilities`
- `GET` `/api/v2/llm/pipeline`
- `GET` `/api/v2/llm/providers`
- `GET` `/api/v2/llm/providers/health`
- `GET` `/api/v2/llm/providers/{provider_id}/models`
- `POST` `/api/v2/llm/providers/{provider_id}/test`
- `GET` `/api/v2/llm/questions`
- `POST` `/api/v2/llm/questions/{stage}/custom`
- `PUT`, `DELETE` `/api/v2/llm/questions/{stage}/{key}`
- `PUT` `/api/v2/llm/role-targets`
- `GET` `/api/v2/llm/routing`
- `GET` `/api/v2/llm/runtime-defaults`
- `GET`, `POST` `/api/v2/personas`
- `GET`, `PUT`, `DELETE` `/api/v2/personas/{persona_id}`
- `GET`, `POST` `/api/v2/personas/{persona_id}/journal`
- `DELETE` `/api/v2/personas/{persona_id}/journal/{entry_id}`
- `POST` `/api/v2/personas/{persona_id}/travel-to-world`
- `PATCH` `/api/v2/rag-studio/reranker`
- `GET`, `POST` `/api/v2/rag-studio/spaces`
- `DELETE` `/api/v2/rag-studio/spaces/{space_id}`
- `POST` `/api/v2/rag-studio/spaces/{space_id}/activate`
- `POST` `/api/v2/rag-studio/spaces/{space_id}/rebuild`
- `GET` `/api/v2/rag-studio/spaces/{space_id}/rebuild-status`
- `POST` `/api/v2/rag-studio/test-retrieval`
- `GET` `/api/v2/tags`
- `GET` `/api/view/{path}`
- `GET` `/metrics`

<!-- END GENERATED ROUTE INDEX -->


