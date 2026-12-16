# Frontend Documentation

The frontend of TNHFantasy (`tnhfantasy-frontend`) is built with **React 19** and **Vite**, focusing on speed, modularity, and a modern developer experience. It runs on port **5174**.

## Package manager — bun only

This workspace is intentionally **bun-only**. The preinstall guard (`frontend_v2/scripts/enforce-bun.cjs`) rejects npm, pnpm, and yarn.

```bash
cd frontend_v2
bun install        # or bun install --frozen-lockfile
bun run dev        # dev server on 5174
bun run lint && bun run test && bun run build   # == `bun run verify`, the CI order
bun run test -- src/path/to/file.test.jsx       # single file
bun run test:e2e                                 # Playwright; starts its own dev server on 5174
bun run test:e2e:ui                              # Playwright, everything except @fullstack
bun run test:e2e:fullstack                       # Playwright, only @fullstack
```

`frontend_v2/e2e/README.md` covers the Playwright suite, `bunx playwright
show-report`, and the `@fullstack` tag. `frontend_v2/scripts/page-probe.mjs` is
a headless DOM probe for a running dev server (`--click`, `--wait`, `--testid`,
`--text`, `--count`, `--expand`, `--screenshot`, `--url`); it is a debugging
tool, not part of `bun run verify`.

## Key technologies

- **React 19:** component-based UI rendering.
- **Vite:** fast local dev server and bundler. Dev port 5174; HMR uses polling (`usePolling: true`, 1 s interval, in `vite.config.js`) — unconditional, so it applies to a bare `bun run dev` too.
- **Zustand:** client state only — UI state and form drafts (realtime job updates belong to React Query; see below).
- **React Query:** server data fetching and caching (jobs, models, configuration).
- **Lucide React:** icon library.
- **framer-motion:** the single animation dependency (`^14.6.0` in
  `package.json`); the old `motion` package is gone — `motion@14`'s react
  entry merely re-exported framer-motion, so upgrading the direct dep was
  the dedup.
- **Self-hosted fonts:** `@fontsource-variable/{instrument-sans,fraunces,jetbrains-mono}`
  are imported in `main.jsx` before `index.css`, so the LAN deployment never
  blocks on a third-party font request. The `--font-sans/-serif/-mono/-display`
  tokens in `index.css` (`@theme`) derive Tailwind's `font-sans` / `font-serif`
  / `font-mono` / `font-display` utilities; `font-display` (Fraunces) is on the
  sidebar and mobile wordmark. Sidebar `NavItem`s take an optional `accent`
  tint for their inactive icon (the Roleplay and Image-generation groups;
  Resources/System stay grey so expert areas read as distinct).

## State management architecture

As outlined in `STATE_MANAGEMENT.md`, the frontend strictly separates client state from server state:

### 1. Zustand (client state)

Zustand is used for things that don't need a server round-trip or are driven by real-time events:

- **UI state:** modal states, active tabs, sidebar toggles.
- **Form state:** draft inputs, temporary selections before submission.
- **Collection UI state:** the active collection selection in `useStore`.
- **Other stores:** `settingsStore` (the settings mirror the AI pages read),
  `generatorStore` (an in-progress generation form, including the persisted
  `fastMode` draft flag — the overhaul's "Fast mode" toggle, sent as
  `fast_mode` in the job metadata; image/preview blob fields are
  held in memory only and stripped by the persistor),
  `confirmationStore` (the shared confirm dialog — page tests must mock it),
  `worldVaultStore` (the `activeChatId` bridge between URL-driven chat selection
  and component-local state; not persisted).

Realtime **job** updates are *not* Zustand: `useJobsRealtime` writes the React
Query caches directly (`queryClient.setQueryData(['jobs', …])`).

### 2. React Query (server state)

React Query is used exclusively for fetching, caching, synchronising, and updating server state:

- HTTP data fetching (GET requests to API endpoints).
- Server state caching with configurable stale times.
- WebSocket state: realtime job updates bridged into React Query cache via `useJobsRealtime`.
- Mutations: POST/PUT/DELETE, with invalidation written at the write path (React Query does not invalidate by itself; the rule and the shared invalidators are in `STATE_MANAGEMENT.md` → "Every write invalidates what reads it").
- Canonical provider data: `useProvidersPageData` owns `/api/v2/providers` and load-balancer data, and shares one realtime bridge across `Layout` and `Providers`.

**Rule:** do not store server data in Zustand. Persist World Vault relationships (a Story's `character_ids`, `lorebook_ids`, etc.) through mutations like `updateStory.mutate`, not through transient UI state.

## Provider data flow

Provider server data follows a single path:

1. `useProvidersPageData` fetches canonical provider records from `/api/v2/providers`.
   Its `isLoading` reflects the providers query only; load-balancer loading
   is not surfaced (the sidebar pill deliberately does not wait for the
   load-balancer query; Layout shows Checking providers… /
   Providers unavailable / counts; an `isLoadBalancerLoading` field existed
   with no consumer and was deleted in the 2026-12-09 maintenance pass).
2. The hook attaches one shared websocket subscription layer for provider, reconciliation, and model topics. Each realtime patcher first `await queryClient.cancelQueries(PROVIDERS_PAGE_QUERY_KEYS.providers)` so an in-flight fetch resolving afterwards cannot overwrite the patch (`useProvidersPageData.js`).
3. `Layout` and the `Providers` page read from the same React Query cache instead of maintaining duplicate provider stores or duplicate websocket listeners.
4. On websocket reconnect/refocus, `useJobsRealtime.refreshServerState`
   invalidates the provider page keys plus `['llm','runtime-defaults']` and
   `['llm','routing']` alongside jobs/statistics/gallery (mounted-only) —
   see `STATE_MANAGEMENT.md`.

This keeps provider badges, cards, and realtime updates in sync without parallel caching layers.

## Collections flow

Collections are server-backed and fully React Query-owned:

1. `useCollections` lists collections with their `imageCount`, scoped to the
   workspace in the query key.
2. `useCollectionImages` loads a collection's `images[]` only when it is opened.
3. `App.jsx` runs a one-time `migrateLegacyCollections()` (localStorage → API)
   at startup; `useStore` keeps only the active collection selection.

This avoids eager image hydration just to display counts or filters, and keeps
server data out of Zustand.

## Core features

- **Job tracking:** real-time job status updates (pending, processing, completed, failed) via WebSockets (Socket.IO on `/socket.io`).
- **Image gallery:** visual display of generated images fetched from the backend.
- **Provider management:** shared provider status, reconciliation, and storage state via `/api/v2/providers`.
- **Generation parameters:** interfaces for adjusting prompts, negative prompts, steps, CFG scale, models, and LoRAs.
- **Background tasks (`/tasks`):** scheduler control centre (`frontend_v2/src/pages/BackgroundTasks.jsx`). Reads `GET /api/settings/scheduler` (job metadata, run history, live worker pools, active background tasks, resync snapshot) and controls jobs via `POST /run` / `PATCH /{job_id}` (trigger, interval, pause/resume). The Settings Scheduled Tasks panel links here; the legacy `/settings/background-tasks` route redirects to it.
- **Optimistic updates:** immediate UI feedback on mutations that can be applied locally first — favouriting an image, sending a chat message, editing a story beat (`onMutate` in `useFavorites`, `useMessages`, `useStories`).
- **Timeline spine (`components/chat/TimelineSpine.jsx`, `hooks/useTimeline.js` spine hooks):** every chat/story carries a first-class append-only timeline (commits = turns/beats/world-tick commits; backend contract in `docs/backend.md` → "Timelines and tick clocks"). The spine reads `GET /chats/{id}/timeline` / `GET /stories/{id}/timeline` under `buildQueryKey(CHATS|STORIES, id, 'timeline')`; **rewind** posts the anchor commit and **fork** mints a new chat/story (`POST …/branches`). Rewind/fork/send invalidate the spine prefixes (`STATE_MANAGEMENT.md` §5) — a bare `QUERY_KEYS.*` key matches nothing and is test-banned. Do not confuse with the `useTimeline` Activity-feed hook in the same file. When the timeline is truncated the spine shows *"Showing the newest N of M commits — earlier turns exist; use Load earlier commits to page back"* and **Load earlier** pages with `?before_seq=` (prepended/deduped client-side); time-jump posts `POST /timelines/{id}/time-jump` (`useTimeJump`) and invalidates CHATS+STORIES+MESSAGES+aggregates. The World Hub graph (`components/world/WorldTimelineGraph.jsx`) is a separate surface: its raw rewind/transfer/promote/fork posts and timeline **merge** (`components/world/TimelineMergeModal.jsx`, strategies `target_wins`/`source_wins`, `record_canon`) invalidate CHATS+STORIES+MESSAGES+aggregates via `invalidateTimelineReaders` (`hooks/useTimeline.js`) after every successful write (2026-12-16 FK-3; previously graph-refetch only).
- **World Hub (`pages/WorldHub.jsx`, route `/worlds/:worldId`):** the per-world workspace over the expanded `GET /worlds/{id}/dashboard` brief. Six tabs (overhaul, in order): `overview` "Overview & Scenarios" (default), `timelines`, `cast` "Cast & Relationships", `atlas` "Atlas & Locations", `gallery` "Art & Gallery", `lore` "Lore & Calendar". Panels: `WorldAtlasPanel` (grid/travel-graph/map), `WorldGalleryPanel`, `WorldHubPanels` (scenarios/personas, lore/calendar, relationships), `WorldEntityDrawer` (slide-over CRUD for world/character/location/scenario/persona/lore_entry), `WorldArtStudioModal` (batch art studio). Reads use `useWorldTimelines` / `useWorldTimelineGraph` / `useWorldPresence(worldId, tick)` (`hooks/useWorlds.js`, keys `['world_vault','worlds',id,'timelines'|'timeline-graph'|'presence',tick]`); world/cover/map art posts to `generate-art` (invalidates dashboard + worlds list), location art posts to `locations/{id}/generate-image` with **no invalidation in either handler** (stale until remount/realtime). The hub also carries the **Lore Overseer audit** (`POST /worlds/{id}/overseer/audit`) and **Full Reroll** (`POST /worlds/{id}/reroll`) buttons — both `notifyVaultChanged` (2026-12-16 FK-4; previously dashboard-refetch only, leaving open chat/story readers stale). `WorldStagePill` (`components/workspace/WorldStagePill.jsx`, mounted in chat/story headers) shows world/timeline/location and drives travel + time-jump through its own `invalidateWorldStage` (owner prefix + worlds detail — deliberately **no** MESSAGES, no vault aggregates; presence refetches through the keyed `useWorldPresence` hook when that invalidation lands — there is no manual fetch). `QuickTunePopover` (temp 0–2, tokens 128–4096, auto-chain, story POV/word-goal chips — fires only on mouseup/touchend/keyup) and `TensionMeter` (5 levels) are pure-callback UI with no query code of their own. **Auto-chain** follows the two-facts model: the per-chat column defaults to **0** (1:1 turns, opt-in) with a hard cap of **4** — the popover's 1–4 range is the cap, not the default.
- **World clock (`utils/worldClock.js`, `components/chat/WorldClock.jsx`):** the canonical frontend formatter for the backend tick clock — `resolveCalendar` mirrors `timeline_service.resolve_calendar`, `formatWorldClock` is tick-authoritative (phase derives from tick), `ClockDial` renders it, and `CalendarStripEditor` edits `World.calendar` bands. Parity is pinned by `worldClock.test.js`.
- **Macros (`utils/macroTokens.js`, `components/common/MacroText.jsx`, `components/common/MacroTextarea.jsx`):** `scanMacros` classifies known macros (`{{user}}`, `{{char}}`, `{{time}}`, …) vs unknown (red warning chip — the backend sends unknown macros verbatim, so a typo must not be silent). On read surfaces `MacroText` renders a cyan glow chip showing the **resolved value** via `resolveMacroDisplay` (`{{char}}` → the character name, `{{user}}` → persona name, time/date in UTC, `{{newline}}` → `↵`) with the raw token in the tooltip; rolled macros (`{{random}}`/`{{pick}}`/`{{roll}}`) show dice/shuffle icons and null-preview rather than inventing a value. `buildMacroCtx({char,user,persona})` is the shared display-context builder (char/persona accept a string or an entity object; user defaults to `User`; empty ctx renders the raw token in the chip). Editors use `MacroTextarea` (transparent textarea over a raw-token highlight backdrop + token-insert toolbar) — storage stays canonical `{{char}}`. **Prompt substitution stays server-side** (`services/chat_utils.py substitute_tavern_vars`); frontend resolution is display-only and nothing writes resolved values back. Surfaces that still render plain text (the lore editors now inside `WorldHubPanels`/`WorldEntityDrawer` — the standalone Lorebooks page was deleted in the overhaul and its editors render no `MacroText`; ScenariosMappingTab premise, WorldLinkRow, Personas/Scenarios descriptions) are listed in `docs/.audit/docs-audit-2026-12-10.md` §4. `{{original}}` resolves from `ctx.original`, which `buildMacroCtx({char,user,persona})` never supplies, so it renders as the raw token; `{{pick}}` is a known kind (dice/shuffle null-preview) but `MACRO_CATALOG` still offers no insert token for either `{{original}}` or `{{pick}}`.
- **World-first landing (`pages/RoleplayWorkspace.jsx`):** the roleplay home groups by world — every world card + its latest session, with the shared bucket as the fallback world — and preseeds a new chat via `navigate('/chat', { state: { newChat: true, worldId } })`, which `ChatWorkspace` consumes. Errors use `QueryErrorState`, never an empty grid.
- **World entry (`components/chat/EnterWorldModal.jsx`):** the 2-step world/scenario launcher that replaced the NewChatModal wizard (mounted in `ChatWorkspace`, `StorySandbox`, `WorldHub`, `Worlds`). On launch it invalidates the real `buildQueryKey` prefixes (CHATS + STORIES + WORLDS + the selected world's detail/dashboard + vault aggregates) — a bare `['chats']` spelling matches nothing (`STATE_MANAGEMENT.md` §5).
- **Discovered NPCs (`components/chat/DiscoveredNpcsCard.jsx`):** emergent NPCs from `state_snapshot.discovered_npcs` during roleplay, with 1-click promote to cast (`POST /worlds/{id}/npcs/promote`); the promote write invalidates the chat detail + CHARACTERS + the world dashboard + aggregates.
- **Vault page consolidation (overhaul):** the standalone Characters / Scenarios / Lorebooks / Locations / World Map / World Graph pages were deleted. Their URLs (`/characters`, `/scenarios`, `/lorebooks`, `/locations`, `/world-map/:worldId?`, `/world-graph`, `/avatar-gallery`) redirect to `/worlds` (`App.jsx:131-159`), and world-scoped editing lives in the World Hub (above). The nav's expert-tools list shrank 11 → 5 (`constants/navigation.js`); `/world-architect` is labelled "Import Card / Architect". ⚠ Known dead end: `RoleplayWorkspace` still navigates with `{state: {importCard: true}}`, which has **zero readers** in `frontend_v2/src` — the import-card flow it meant to open does not exist (flagged, not fixed; `docs/.audit/docs-audit-2026-12-16.md` §4).
- **RAG Studio (`components/llm/EmbeddingsRerankerTab.jsx`):** LLM Studio "embeddings" tab over `/api/v2/rag-studio/…` — spaces list/create/activate/rebuild/delete, reranker config (save-on-mouseup slider), retrieval tester. Still `useState`-based (full React-Query conversion deferred, O-5); the World Hub's own invalidation gaps are in `STATE_MANAGEMENT.md` §5.
- **Fast mode (`components/generator/FastModeToggle.jsx`):** "Fast mode" checkbox mounted in the Simple / Img2Img / Inpaint generators; sends `fast_mode` via `useWorkflowBuilder.js` from the persisted `generatorStore.fastMode` draft. Backend contract (never silently downgraded): `docs/api.md` → Generation.
- **Inspector shell (`components/common/InspectorShell.jsx`):** one rail/sheet surface for context panels — a mobile bottom sheet (`z-40`) and a desktop in-flow 360px rail, mounted by `ChatWorkspace` (State|Timeline tabs) and `StorySandbox` (Context tab). It sits below dialogs in the z-ladder (`ModalOverlay.jsx`).

## Sorting

`random[:seed]` is a deterministic *weighted* shuffle, not a fresh permutation on
every render (`src/utils/seededRandom.js`, `createWeightedSorter(seed, cycleId)`).
Items are ordered oldest-first by `ageWeight` (`log1p` of age in days, read from
`modified_time` / `date_added` / `created_at` / `mtime`) with the hash of
`seed|cycle|identity` as the tiebreaker. The same `(seed, cycleId)` always
produces the same order, so a newly appearing item slots into its weighted
position and the existing items keep their relative order; re-rolling (a new seed)
bumps `cycleId` for a fresh permutation. The model selector persists
`{seed, cycleId}` per directory; the gallery persists it per seed under
`gallery_cycle_<seed>`.

## Error and empty states

A failed query must not render as "nothing here". `components/common/QueryState.jsx`
exports `QueryErrorState` (and the loading/empty companions) for exactly this, and
the panels that poll or back a control surface use it: `QueueVisualization`,
`DecisionTraceTab`, `LayaQuestionsTab` and the provider `SyncTab` all render the
error and a retry instead of an empty state — a 503 on the sync manifest used to
read "No registered models found in database manifest.", the same words as a
genuinely empty manifest. `tests/test/queryErrorInvariants.test.jsx` fails when a
panel drops the error branch, and every exemption in it is justified in the file.

The chat workspace's no-chat branch is `EmptyState type="roleplay"`
(`components/EmptyState.jsx`): "Welcome to Roleplay" with a New chat action
(opens the world-entry modal, below) and Browse worlds (`/worlds` — the
`/scenarios` URL itself now only redirects there), plus up to
three character chips that open the same modal. The condition is unchanged —
no active chat *and* no loaded messages — so an opened empty chat still
shows the timeline. The `roleplay` type deliberately has no default action:
it used to fall through to the gallery config and render "Generate Your
First Image" over the vault pages, so the caller supplies both the label
and the handler or neither renders.

## Reaching the backend

In production, nginx proxies `/api/` to the backend. In development, Vite's proxy
does, and its target falls back through `VITE_PROXY_TARGET` → `VITE_API_URL` →
`http://localhost:8002` (in Docker the target is `VITE_PROXY_TARGET=http://backend_v2:8002`).

The browser client is separate from the proxy: `src/api/config.js` resolves an
**empty base** (relative URLs, the normal case) → `VITE_API_URL` →
`localStorage["comfy_backend_url"]`. Only set one of the latter two when you
deliberately want absolute URLs.

The frontend is a reverse proxy to the API, so its bind address is the API's reach. `COMFY_FRONTEND_BIND` in `.env` names the one address to serve on; unset means loopback only. `0.0.0.0` publishes the whole unauthenticated API and `scripts/preflight.sh` fails on it.

## API client and error handling

Every request goes through `src/api/client.js` (`api.get|post|put|patch|delete`),
which exports `API_V2_BASE` (`/api/v2`) and `API_BASE` (`/api`) so the version
prefix and the legacy prefix each live in one place.

- **Timeouts.** 30 s by default; pass `{ timeout }` per request (`0` disables
  it). A caller-supplied `signal` (React Query passes one to every `queryFn`)
  and the timeout share one `AbortController`, so forwarding the signal does not
  drop the timeout guard. Exceptions: World Architect LLM calls use
  `ONBOARDING_LLM_TIMEOUT_MS = 300000` (analyze-card/commit/extract-*/enrich-field/ingest; `enrich-stage` hardcodes 300000 in `WorldArchitect.jsx`), and nginx `proxy_read_timeout` is 360 s.
- **Failures are `ApiError`** (`{ message, status, data }`). A timeout is
  `status: 408`, a network failure `status: 0`; a caller cancellation is
  re-thrown as an `AbortError` so React Query cancels the query silently instead
  of marking it failed and re-running it.
- **Error text** comes from the body: `detail[]` per-field messages win over the
  generic envelope (`field: message`, accepting both the backend's
  `{field, message}` and FastAPI's `{loc, msg}`, at most five fields then
  "…and N more"), then `message` / `error` / `detail` / `reason` /
  `description` / `msg`, with the body's `code` appended as ` (CODE)`. That is
  why a 422 from `PATCH /api/v2/chats/{id}` names the field and the limit rather
  than "Request validation failed".
- **`Idempotency-Key`.** Pass `{ idempotencyKey: createIdempotencyKey(scope) }`
  on a create; generation and batch routes honour it server-side.
- **Base URL** resolution is in `src/api/config.js`: empty (relative URLs) →
  `VITE_API_URL` → `localStorage["comfy_backend_url"]`.
- **Job elapsed times are server-anchored.** `JobCard` and `JobDetailsModal`
  pass `serverNow()` (exported from `src/api/client.js`) to `formatElapsed`
  instead of the browser clock: `noteServerClock` reads the offset from the
  first JSON response's `Date` header (1 s resolution — finer than the 1 s
  ticker it feeds) and only re-syncs when the offset moves by more than
  2000 ms, so a browser clock minutes fast no longer opens a brand-new job at
  "4m 0s", and a genuine NTP correction while the tab is open still lands.
  Until a response supplies a header it falls back to the local clock, i.e.
  never worse than before. The server-side `client_upload_seconds` telemetry
  is *not* repaired by this: it is still `api_received_at −
  client_submitted_at` on the server, skipped when negative, so a skewed
  client makes that one timing silently absent rather than wrong.

## Upload limits

`src/api/upload.js` mirrors the backend's budgets so an oversized or wrong-type
file fails immediately instead of after a slow round trip. `UPLOAD_LIMITS` is
the only place these numbers live in the frontend:

| Kind | Route(s) | Cap |
|---|---|---|
| `input` | `/api/upload/input`, `/api/upload/mask` | 50 MB (`COMFY_MAX_INPUT_SIZE_MB`), images only |
| `file` | `/api/upload` | 500 MB (`COMFY_MAX_UPLOAD_SIZE_MB`) |
| `avatar` | character / location avatars | 20 MB (`COMFY_MAX_AVATAR_SIZE_MB`), images only |
| `card` | `/api/v2/characters/import` | 25 MB (`MAX_CARD_SIZE_MB`), PNG or JSON |
| `export` | archive exports | `maxFiles: 500` (`MAX_EXPORT_FILES` server-side) |

The backend remains the authority: `assertUploadAllowed(file, kind)` only saves
a round trip, and the server's error payload wins when the two disagree. Do not
add a second hardcoded size check in a component — `ImageUploader.jsx` used to
reject above 20 MB and therefore refused images `/api/upload/input` accepts;
it now validates through `filesApi.uploadInput` and renders the limit from
`UPLOAD_LIMITS.input`. Chat attachments follow the same rule: the upload goes to
`/api/upload` from `ChatWorkspaceContext`, which validates with
`UPLOAD_LIMITS.file` (500 MB) rather than a second hardcoded 20 MB.

## Styling

Tailwind CSS v4 with the `@tailwindcss/postcss` plugin, configured in `postcss.config.js`. Base styles are in `src/index.css` (`@import "tailwindcss"`).

## LLM routing surface

All LLM model selection goes through one control (`components/llm/ModelPicker.jsx`):
a free-text combobox — native `<input list>` whose datalist is a suggestion
layer, never a gate — because the backend resolver accepts arbitrary ids for
direct providers. `onChange` commits on blur or Enter, not per keystroke (a
per-chat field calls a PATCH mutation; firing it per character would be a
request storm that writes transient ids). It is used by the LLM Studio role
cards (with a provider `<select>` and, for `decisions`, `same_as_util` /
`disabled` extra options), the agent model override, `ChatContextPanel`
(per-chat pin) and `StoryContextPanel` (per-story pin). The chat/story
captions describe the common case — the picker is a *model pin*; the
provider follows the role target unless the entity also carries a provider
pin (`llm_provider_id`) — and `FallbackTargetsEditor.jsx` edits the ordered
fallback list (≤5, provider + model each) next to both panels. Suggestions
come from `GET /llm/providers/{id}/models` (`useLLMProviderModels`, key
`LLM_PROVIDER_MODELS_KEY(id)`) for the chosen provider, falling back to the
default provider's `/available-models`; suggestion labels append a
capability suffix (context window / output cap) when the registry knows
the model (`capabilitySuffix`).

Routing has two editable writes: `useSetRoleTarget` (`PUT /llm/role-targets`,
empty `model_id` clears; invalidates `LLM_ROUTING_KEY`, `LLM_DEFAULT_KEY`,
`LLM_CATALOG_KEY`) and `useSetDecisionPipeline` (`PUT /llm/decision-pipeline`,
backing `DecisionPipelineEditor.jsx` — step reorder/enable/timeout plus the
on-exhaustion policy and overall deadline, in the LLM Studio decisions card).
The Model Cluster tab's read-only `EffectiveRuntimePanel` renders what
`GET /llm/routing` resolved (per-role model/source/provider/context budget,
capability chips, fallback-chain summary, the Director-mode label, and the
runtime-default stats) so "what is actually running" has one answer; every
value it shows is edited elsewhere (role targets and the pipeline in the
cards above, sampling in the Runtime tab, `jobs.llm` timeouts in Settings →
Backend). Provider sampler keys persist only when the user actually touched
them (`_explicit_sampler_keys` in the provider config; the backend's
`provider_sampler_defaults` honours only marked keys, so untouched fields
never masquerade as deliberate provider policy).

`ai.*` has exactly one editor: LLM Studio → Inference & Runtime
(`handleSaveAiSettings` writes all twelve `ai` leaves, mirrors them into
`settingsStore` via `updateCategory('ai', …)`, and invalidates
`['settings_config']` + `LLM_RUNTIME_DEFAULTS_KEY` — without the latter the
settle window keeps presenting pre-save values as "the backend's resolved
defaults"). Settings → AI/LLM keeps the Studio links, the live cluster
summary and System Prompt Blocks, and points at the Studio for the rest.

Runtime-defaults errors are never fabricated into success: when
`GET /llm/runtime-defaults` fails (and the query has settled),
`useRuntimeDefaults` returns the frozen `LLM_RUNTIME_DEFAULTS_FALLBACK`
values with `degraded: true` — a **client-side** derivation (the server
sends no `degraded` key) — instead of resolving fabricated data as if it
were the backend's resolved policy. LLM Studio surfaces "Runtime defaults
unavailable — showing fallback" and disables the AI save while degraded.
Abort/cancellation errors are re-thrown, not degraded.

### Chat streaming watchdog

The chat stall watchdog is per job, armed by `ChatWorkspaceContext` for
send/regenerate/impersonate/swipe as soon as the POST-seeded streaming
placeholder lands (`armStallTimer(job_id)`) — a seeded bubble with no
timer is exactly the hung-turn this guards against. `useChatStreaming`
clears it on the terminal `JOB_UPDATED` (and on unmount), and a
`phase: "stream_reset"` progress frame (cross-provider LLM fallback)
clears the partial bubble and re-arms it. Client timeouts: chat send
120s (`useChats` message POST), Director evaluate 300s.
`useUpdateChatStateSnapshot` is optimistic: `onMutate` shallow-merges
into the cached chat detail (cancelling its refetch first), `onError`
rolls back and toasts, `onSettled` invalidates detail + list.

## Voices

The Voices page (`src/pages/Voices.jsx`) edits the TTS voice catalogue. For a
`qwen3_preset` voice it shows a "Preset Voice" select bound to `voice_preset`
(the preset timbre the speak paths read before the voice's own prompt
fields); the edit form round-trips it into the create/update payload. Create
and update both accept the field server-side (`VoiceModelCreate` /
`VoiceModelUpdate`) — it is not a UI-only extra.
