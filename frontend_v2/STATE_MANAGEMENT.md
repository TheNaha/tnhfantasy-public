# Frontend State Management Guide

## Overview

This project uses **Zustand** for client-side UI state and form drafts, and **React Query** for canonical HTTP-backed server state — including realtime job updates, which are bridged into the query cache rather than held in a store.

## Architecture

```
┌─────────────────────────────────────────────┐
│           APPLICATION STATE                 │
├─────────────────────────────────────────────┤
│                                             │
│  ┌──────────────┐      ┌─────────────────┐ │
│  │   Zustand    │      │  React Query    │ │
│  │ (Client State)│      │ (Server Cache)  │ │
│  └──────────────┘      └─────────────────┘ │
│       │                       │             │
│       │                       │             │
│       ▼                       ▼             │
│  UI State, Forms      HTTP Requests,       │
│  Selections, etc.     Background Refetch   │
│                                             │
└─────────────────────────────────────────────┘
```

## State Responsibility

### Zustand - Client State

Use Zustand for:

- **UI State**: Modal open/closed, active tabs, sidebar collapsed
- **Form State**: Draft inputs, temporary selections
- **Client-only Data**: Theme preferences, UI layout settings
- **Collection UI Cache**: Active collection selection in `useStore`

**Example Stores:**

- `settingsStore.js` - User preferences persisted to localStorage (`ui`, `gallery`, `models`, `generator`, `ai` groups; branding is server data via `useBranding`, and the theme is CSS)
- `useStore.js` - Gallery UI state (active collection cache)

### React Query - Server Data

Use React Query for:

- **HTTP Data Fetching**: GET requests to API endpoints
- **Server State Caching**: Auto-cache with 5min stale time
- **Background Refetching**: `refetchOnWindowFocus` is deliberately off globally (`App.jsx`); a query refreshes on its own interval, on invalidation, or on a visibility change where the hook opts in (`useJobsRealtime`)
- **Mutations**: POST/PUT/DELETE with cache invalidation written at the write path — React Query invalidates nothing on its own (see "Every write invalidates what reads it" below)
- **Shared Provider Cache**: Provider records from `/api/v2/providers` via `useProvidersPageData`

**Example Usage:**

```javascript
// The installed-model list is one key, built by `modelListKey()` in
// `src/constants/queryKeys.js` — the generator's picker and the Model Manager
// tab read the same cache, so a metadata edit invalidates both at once.
import { modelListKey } from "../constants/queryKeys";

const { data } = useInfiniteQuery({
  queryKey: modelListKey({ directory: "checkpoints", search }),
  queryFn: ({ pageParam = 0 }) => filesApi.list({ directory: "checkpoints", limit: 50, offset: pageParam, search }),
});
```

## Patterns

### 1. Optimistic Updates (React Query)

For immediate UI feedback before server confirmation, use React Query's `onMutate`:

```javascript
const queryClient = useQueryClient();

const deleteMutation = useMutation({
  mutationFn: (jobId) => jobsApi.delete(jobId),
  onMutate: async (jobId) => {
    await queryClient.cancelQueries({ queryKey: ['jobs'] });
    const previousJobs = queryClient.getQueryData(['jobs']);
    
    // Optimistic: remove immediately
    queryClient.setQueryData(['jobs'], old => 
      old?.filter(j => j.id !== jobId)
    );
    
    return { previousJobs };
  },
  onError: (err, jobId, context) => {
    // Rollback on failure
    queryClient.setQueryData(['jobs'], context.previousJobs);
  },
  onSettled: () => {
    queryClient.invalidateQueries({ queryKey: ['jobs'] });
  }
});
```

> The bare `['jobs']` prefix is deliberate, not shorthand: the 2026-12-13
> pass narrowed writes to named keys (`['jobs','active'|'failed'|'queue']`),
> but the roleplay overhaul reverted all four write sites to the bare
> prefix (`useDashboardModals.js`, `useJobRecovery.js:23`, `Dashboard.jsx`),
> and 2026-12-14 did not restore the narrowing. `FAILED_JOBS_QUERY_KEY =
> ['jobs','failed']` still names the failed-list query itself
> (`useJobRecovery.js:16`), so a bare-prefix invalidation still reaches it.
> Do not "fix" the example back to named keys without fixing the sites.

### 2. WebSocket Integration (React Query & Hooks)

Real-time updates via WebSocket are handled by bridging events into the React Query cache:

```javascript
// In src/hooks/useJobsRealtime.jsx
// Listens to WebSocket events and mutates the ['jobs', 'active'] query cache directly
useJobsRealtime();
```

When a job reaches a terminal state the handler invalidates only the caches it
knows are mounted — gallery, collections, statistics and the sessions list — so a
finished image appears without waiting out a stale time.

**Ordering:** every frame carries a server-monotonic `sequence_number`.
`acceptSequence` drops frames at or below the last applied watermark
before they patch any cache (a replayed miss landing after a newer live
frame used to move progress backwards / resurrect terminated jobs);
frames without a number pass through (older server, tests). The
watermark doubles as the reconnect replay cursor, and resets after a
replay completes (a restarted backend's counter reset would otherwise
drop every frame until it climbed past the old watermark).

### 3. Server Data with React Query

Fetch and cache server data:

```javascript
const { providers, refreshAll } = useProvidersPageData();
```

### 4. Mutations with Cache Invalidation

```javascript
const mutation = useMutation({
  mutationFn: (newProvider) =>
    fetch("/api/v2/providers", {
      method: "POST",
      body: JSON.stringify(newProvider),
    }),
  onSuccess: () => {
    // Invalidate and refetch. React Query v5 takes the **object** form: a
    // positional array is spread into the filters object and invalidates the
    // whole cache (see src/hooks/useAutopopulate.js).
    // Provider server data is keyed under `['providers-page', …]`; import
    // `PROVIDERS_PAGE_QUERY_KEYS` from `useProvidersPageData.js` rather than
    // guessing the prefix, or the invalidation silently matches nothing.
    queryClient.invalidateQueries({ queryKey: PROVIDERS_PAGE_QUERY_KEYS.providers });
  },
});
```

### 5. Every write invalidates what reads it

React Query does not invalidate on its own. A mutation that only awaits the
request leaves every query that reads the result on its pre-write data, and the
exposure is not bounded by time: the global `staleTime` is five minutes and
`refetchOnWindowFocus` is off (`App.jsx`), so a missed invalidation lasts until
the next mount or manual refetch. The 2026-11-23 pass found five write paths
that never invalidated (model install, batch autopopulate, `WorldMap`
location create/delete, `ImageToStory`, the default-version switch).

Use the shared invalidators rather than a guessed key:

- `invalidateVaultAggregates(queryClient)` (`src/hooks/useWorldVaultResource.js`)
  refreshes four read models that no entity-scoped invalidation reaches: the
  Activity feed (`timeline`, `useTimeline`), the entity counts (`dashboard`,
  `useWorldVaultDashboard` in `src/hooks/useWorldVaultSearch.js`), the vault
  search results (`search`) and the deep-linked mention card (`entity`) — both
  read by `useWorldVaultSearch.js` and, before the 2026-11-27 pass, written by
  nothing, so they survived every edit for their 30 s/60 s `staleTime` (focus
  refetch is off). Call it after any create/delete that a vault list or
  aggregate would notice. Every `useWorldVaultResource` mutation already calls
  it; a raw `api.post`/`api.delete` in a page does not.
- **Creates invalidate world membership too.** `invalidateWorldMembership`
  (`useWorldVaultResource.js`) stales the `worlds` namespace because
  `GET /worlds/{id}/dashboard` resolves membership from the member tables. Every
  update and delete hook called it; no create did, so a member created *inside* a
  world (`world_id` on the payload) left that dashboard listing the previous
  membership for the 5-minute `staleTime`. Both `useCreateResource` (the shared
  create helper for the vault's member resources) and `useCreateCharacter` now
  call it unconditionally — for a persona or agent create that costs one list
  refetch, and only for queries that are mounted.
- Model writes go through `invalidateModelCaches(queryClient)`
  (`src/utils/modelCacheInvalidation.js`), which refreshes the two caches that
  describe the installed catalogue: `[QUERY_KEYS.MODELS]` (`[models]`, reaching
  every `modelListKey(...)` filter/sort/page variant and
  `['models','storage-breakdown']`) and `['model-directory']` (the
  checkpoint/LoRA/VAE pickers in BatchGenerate, Scenarios, Inpaint, onboarding
  and the default-checkpoint setting). Invalidate
  `installedVersionsKey(modelId)` as well when the write changes a version.
  Call the helper instead of the two keys directly. They were invalidated ad hoc
  before, and the delete paths refreshed only the first while their comment
  claimed the second was covered, so a deleted checkpoint stayed selectable and
  failed preflight. A few older provider-model paths still name both keys
  directly (`useProvidersPageData.js`, `useProviderModels.js`); new writes
  should use the helper. `BatchResyncModal.jsx` calls `invalidateModelCaches`
  (both keys) since 2026-12-04 — an earlier version of this paragraph claimed
  it invalidated only `[models]`, which was already false then. The pickers read every
  page (`useModelDirectories.js`: 500 per request, walking to `total`, ceiling 40
  pages) — one 500-row page used to cut a larger directory off silently — and
  `ModelRepositoryV2._directory_order` appends an `id` tiebreaker so that paging
  over a non-unique sort cannot repeat or skip a row. Directory *errors*
  propagate the same way: `useModelDirectories` returns `errorsByKey`
  (per-request-key error), the generator layout forwards
  `errorsByKey.checkpoints` as the picker's `modelsError`, and `ModelSelector`
  renders the error state only when the list is empty — so a background
  directory failure never nukes a populated picker, and an empty picker
  never masquerades a failed query as "No models found".
- Gallery writes go through `invalidateGalleryAggregates(queryClient)`
  (`src/hooks/useGallery.js`), which stales the per-day rail
  (`['gallery','dates']`, one-hour `staleTime` and no refetch-on-focus),
  `['collections']` (counts and thumbnails), `['sessions']` and
  `['statistics']`. Single delete, batch delete and job completion call it;
  the realtime completion path passes `{ mountedOnly: true }` so a route with
  no gallery open buys no background refetch. The listing itself is refreshed
  separately by `refetchNewestGalleryPage`, which is safe to fire without
  awaiting: each page's failures are caught, logged with `console.warn` and
  returned as `null`, and the promise stored in the in-flight map is the handled
  one (three call sites — `useJobsRealtime`, `useJobRecovery`, `useAssetTags` —
  never await it).
- Provider actions go through `useProviderMutations`' `invalidateProviders`,
  which covers `PROVIDERS_PAGE_QUERY_KEYS.providers`/`.loadBalancer`,
  `['objectInfo']` (the `/advanced` node palette) and `['nodes','capabilities']`
  (the Enhancements panel's FreeU/ControlNet controls). The capability key had
  no invalidator at all, so a redeploy that changed the custom-node set left the
  panel offering a control the provider lacked.

A write through `useWorldVaultResource` (or `useProvidersPageData` for
providers) gets the invalidation for free; a raw `api.*` call in a component
must add it, and a component test should assert the invalidation, not only the
request (see `ModelImportCard.test.jsx`). The list key alone is never enough: a
field a *different* resource derives from the one being written needs its own
invalidation. The 2026-11-27 pass found six such readers unwritten and fixed
them, the 2026-11-28 pass found four more, and the 2026-12-01 pass found creates
writing `world_id` without touching membership, `WorldMap`'s raw location writes
skipping the chat/story readers, and the lorebook reindex skipping the prompt.
Together they define the pattern:

- a character **edit** stales every chat's system-prompt preview →
  `useUpdateCharacter` / `usePatchCharacter` invalidate the chat namespace;
  a character **delete** rewrites chats and stories and untags the character's
  images → `useDeleteCharacter` invalidates chats, stories and the gallery
  aggregates as well (`useCharacters.js`);
- a lorebook **entry** write changes the "World information" prompt section →
  every entry mutation invalidates `buildQueryKey(QUERY_KEYS.CHATS)`, and so
  does the **reindex**, which rewrites the embeddings that section selects on
  (`invalidateEntryReaders` in `useLorebooks.js`);
- a location or scenario **update/delete** rewrites the section a chat prompt is
  assembled from and nulls `chat.location_id` / `chat.scenario_id` and the story
  columns → both invalidate chats and stories (`useLocations.js`,
  `useScenarios.js`). Historically `WorldMap.jsx` wrote locations through raw
  `api.*` and called `invalidateLocationReaders` itself; the page was deleted
  in the roleplay overhaul and its writes now go through `WorldAtlasPanel` /
  `WorldEntityDrawer`, whose local `notifyVaultChanged` helper (below) covers
  the chat/story readers;
- a **voice** delete nulls `Character.voice_model_id` and `Chat.tts_voice_id` →
  `useDeleteVoice` invalidates characters and chats (`useVoices.js`);
- a **world** delete nulls `world_id` on Character, Lorebook, Location,
  Scenario, VoiceModel, Story and Chat → `useDeleteWorld` invalidates all seven
  lists (`useWorlds.js`);
- a **story** delete nulls `Chat.story_id` and `Asset.story_id` →
  `useDeleteStory` invalidates chats and calls
  `invalidateGalleryAggregates` — not a bare `['gallery']`, which would refetch
  every loaded infinite-scroll page (`useStories.js`); a story **update** may
  move it between worlds → `invalidateWorldMembership`;
- an Expression Studio **generation** completes by writing the image into
  `Character.expressions` → the realtime completion handler invalidates the
  character namespace for `source: "character_expression_generate"`
  (`useJobsRealtime.jsx`);
- an **avatar animation** completes by writing `Character.avatar_path` (the
  mutation invalidates at enqueue, before anything changed) → the realtime
  handler invalidates the character namespace for
  `source: "character_avatar_animate"`;
- a **voice design** creates its `VoiceModel` rows on completion (and attaches
  one to a character: `Character.voice_model_id` / `tts_voice_profile`, plus a
  world link), and a **voice preview** writes `preview_path` → the realtime
  handler invalidates `QUERY_KEYS.VOICES`, and for a design also characters and
  worlds. These jobs carry the kind in `metadata.type`, not `metadata.source`
  (`voices.py`, `tts_workflow_builder.py`), which is what the handler reads;
- a **persona** update stales every chat's user-persona prompt section, and a
  persona delete also nulls `Story.persona_id` → `useUpdatePersona` and
  `useDeletePersona` invalidate chats and stories (`usePersonas.js`);
- a **chat** delete nulls `Story.chat_id` (the story header's origin-chat link)
  → `useDeleteChat` invalidates stories (`useChats.js`);
- a character/story/chat **update** may change `world_id`, which
  `GET /worlds/{id}/dashboard` resolves against the member tables →
  `invalidateWorldMembership(queryClient)` (`useWorldVaultResource.js`)
  invalidates the `worlds` namespace; **creates** do the same (see the shared
  invalidators above).
- the global **system-prompt** save appends `source: "config"` blocks to every
  prompt → **both** writers invalidate chats on save: `Settings.jsx` and
  `LLMStudio.jsx`.
- An **autopopulate match** removes the model from the server's "still
  unmatched" list → `useAutopopulateModel` invalidates
  `AUTOPOPULATE_PENDING_KEY` (`useCivitaiSearch.js`), the key
  `useAutopopulatePending` and `BatchAutopopulateModal` share. Only the modal
  used to write it (optimistically), so matching from `ModelDetailsModal` /
  `AutopopulateSelector` / `ModelMetadataModal` left the batch modal offering the
  model again and re-ran paid Civitai lookups for it.

The general rule: ask which *other* query would render differently after this
write, and invalidate that key. `buildQueryKey(QUERY_KEYS.CHATS)` (prefix match)
covers both the chat list and every `['world_vault','chats',id,'system-prompt']`
preview, so do not add `exact: true` to a key that is meant to reach the preview —
`useApplyScenario` dropped it for exactly that reason.

**Never a bare key.** `QUERY_KEYS.CHATS` is the string `'chats'`; every vault
key starts with `'world_vault'` via `buildQueryKey`, so a bare
`QUERY_KEYS.X` as `queryKey` — or a key with an `undefined` segment —
matches **nothing** and silently no-ops (that was the timeline
rewind/fork invalidation bug, C-9). Reach members with the prefix form
`buildQueryKey(QUERY_KEYS.X)`; `vaultQueryKeyInvariants.test.js` bans
both bad shapes outside `buildQueryKey`.

More §5 entries that follow the same rule:

- **Timeline spine:** rewind invalidates the CHATS + STORIES + MESSAGES
  prefixes plus the vault aggregates; fork invalidates its own prefix
  plus aggregates; **every chat send** also invalidates that chat's
  spine key, and **every story chapter write** goes through
  `invalidateStoryChaptersAndTimeline` — the backend appends a commit on
  each of those writes, and the spine subscribes to no job events
  (`useTimeline.js`, `ChatWorkspaceContext.jsx`, `StorySandbox.jsx`).
  **Time-jump** (`useTimeJump`) follows the rewind rule (CHATS + STORIES +
  MESSAGES + aggregates, then a spine `refetch()`).
- **Living-world writes are deliberately narrower:** `WorldStagePill`
  travel/time-jump invalidates only through its local `invalidateWorldStage`
  (owner CHATS-or-STORIES prefix + the owner id + its `'timeline'` key +
  the WORLDS detail) — **no MESSAGES, no vault aggregates** — and presence
  refetches through the keyed `useWorldPresence` hook (gated on
  `calendarKnown`) when that snapshot invalidation lands; there is no manual
  fetch. World art (`useGenerateWorldArt`) invalidates the
  world dashboard key + `WORLDS_KEY`, not presence/timelines. Timeline
  **merge** and the World Hub graph's raw writes invalidate
  CHATS+STORIES+MESSAGES+aggregates via `invalidateTimelineReaders`
  (`hooks/useTimeline.js`, 2026-12-16 FK-3), and location
  `generate-image` posts invalidate nothing in either handler — open
  readers stay stale until remount or a realtime event covers them
  (`docs/.audit/docs-audit-2026-12-11.md` §4). New world read keys:
  `['world_vault','worlds',id,'timelines'|'timeline-graph'|'presence',tick]`.
- **World tick:** a tick advances every chat/story clock in the world,
  so `useRunWorldTick` invalidates the CHATS + STORIES prefixes (plus
  WORLDS/CHARACTERS + aggregates) — prefix invalidation, not just the
  active chat's detail/timeline.
- **World Hub raw writes (`notifyVaultChanged`):** the hub's editors write
  through raw `api.*`, not the vault hooks, so two components carry an identical
  local helper — `WorldHubPanels.jsx:30` and `WorldEntityDrawer.jsx:10`
  (2026-12-14 F-6). Each invalidates the vault aggregates plus the CHATS,
  STORIES, CHARACTERS, LOREBOOKS, LOCATIONS, PERSONAS and SCENARIOS prefixes,
  null-client safe for QueryClient-less test harnesses. The duplication is
  deliberate-but-ugly; a shared import would be a cleanup, not a behaviour
  change. The same pattern inline: `EnterWorldModal.jsx:267-278` (launch →
  CHATS + STORIES + WORLDS prefixes + selected world detail/dashboard +
  aggregates) and the NPC-promote handler in `ChatWorkspace.jsx:577-590`
  (chat detail + CHARACTERS + world dashboard + aggregates). ⚠ Counter-example:
  `WorldArtStudioModal.jsx:326` invalidates `['worlds', world.id]`, which
  matches no real key (real keys are `buildQueryKey`-built) — a dead
  invalidation beside a live bare `['jobs']` at `:325` (flagged,
  `docs/.audit/docs-audit-2026-12-16.md` §4).
- **Asset metadata:** `['metadata', …]` queries are time-bounded
  (`staleTime` 5 min) and are **never invalidated** on asset writes — a
  rewritten/relinked file at the same path can show stale metadata for
  up to five minutes (and warm-cache reads bypass even that bound;
  `docs/.audit/docs-audit-2026-12-09.md` §4).

## Store Organization



### settingsStore.js

- **Purpose**: Persistent UI preferences, backed by localStorage
  (`comfyui-settings-storage`)
- **State groups**: `ui`, `gallery`, `models`, `generator`, `ai` (the latter
  also carries the `charGen*` prompt slots spread from `CHAR_GEN_PROMPTS`)
- **Methods**: `updateSetting(category, key, value)`, `updateSettings(updates)`,
  `updateCategory(category, patch)`, `resetSettings()`, `resetCategory(category)`,
  and the read helper `getSetting(category, key)`
- **The `ai` group is a mirror, not the editor.** LLM Studio → Inference &
  Runtime is the single writer of the server `ai.*` block; after saving it
  calls `updateCategory('ai', …)` here *and* invalidates the
  `['settings_config']` query — the server copy lives in that query, this
  store only mirrors it for the pages that read synchronously. Without the
  invalidation the Settings page re-seeds its mirror from the pre-save
  cache within its 30 s stale window and its next save writes the old
  defaults back.
- **LLM routing keys** (`hooks/useLLMProviderStatus.js`): `LLM_ROUTING_KEY`
  (`['llm','routing']`), `LLM_DEFAULT_KEY`, `LLM_CATALOG_KEY`,
  `LLM_RUNTIME_DEFAULTS_KEY`, and `LLM_PROVIDER_MODELS_KEY(id)`. The routing
  writes, `useSetRoleTarget` (invalidates routing + default + catalog) and
  `useSetDecisionPipeline`, run on success; an `ai.*` save invalidates
  `LLM_RUNTIME_DEFAULTS_KEY` (derived from the block just written) so the
  context panels stop presenting pre-save values as the backend's resolved
  defaults. `useRuntimeDefaults` derives a client-side `degraded: true`
  (with frozen fallback values) when the query errors and has settled — the
  server sends no such flag — and re-throws aborts instead. The realtime
  reconnect/refocus refresh (`useJobsRealtime.refreshServerState`) also
  invalidates `LLM_ROUTING_KEY` + `LLM_RUNTIME_DEFAULTS_KEY` and the
  provider page keys, mounted-only.

### useStore.js

- **Purpose**: Gallery UI state, persisted as `comfy-ui-state`
- **State**: `activeCollection`
- **Methods**: `setActiveCollection()`

### generatorStore.js

- **Purpose**: Image generation parameters and user presets (persisted as
  `generator-storage`)
- **State**: generation params (`prompt`, `negativePrompt`, `seed`, `steps`,
  `cfg`, `sampler`, `width`, `height`, `batchSize`), model selections
  (`selectedCheckpoint`, `selectedLoras`, `controlnets`, …), enhancement blocks
  (`hiresFix`, `adetailer`), img2img/inpaint inputs, `fastMode` (persisted
  Fast-mode draft flag, overhaul), and `savedPresets[]`
- **Methods**: one setter per field (`setPrompt`, `setSeed`, `setSteps`,
  `setSelectedCheckpoint`, `setHiresFix`, `setAdetailer`, …), plus
  `addPreset()` / `removePreset()`

### confirmationStore.js

- **Purpose**: the shared confirm dialog; not persisted. `components/ConfirmationHost.jsx`
  is the single consumer, and every page test must mock this store because the
  pages it guards call `confirm()`.

### worldVaultStore.js

- **Purpose**: `activeChatId` (hook: `useWorldVaultStore`), the bridge between
  URL-driven chat selection (`ChatWorkspaceContext`) and component-local state
  (`RouteQueryGuard.jsx:41` clears it when a guarded route resolves to
  missing — the `Characters.jsx` unmount-clear this used to name was deleted
  with that page in the overhaul). Streaming job state moved to React
  Query (`useStreamingJobs.js`), so this store holds nothing else. Not persisted.

### React Query Hooks

- `useActiveJobs.js`: Fetches the active job queue.
- `useJobsRealtime.jsx`: Manages WebSocket connections and optimistically updates active jobs in the React Query cache.
- `useProvidersPageData.js`: Canonical provider server-state hook sharing a WebSocket bridge for layout/provider consumers.

## Best Practices

✅ **DO:**

- Use Zustand for UI state and drafts; use React Query for HTTP data and for realtime data bridged from WebSocket events
- Use React Query for HTTP requests
- Implement optimistic updates for better UX
- Subscribe to state changes with `useStore` hook
- Bootstrap collections from the backend at app startup and lazy-load collection images only when a collection is opened
- Treat `useProvidersPageData` as the single source of truth for provider server data
- Guard browser storage: use `safeGetItem`/`safeSetItem` (`utils/safeStorage.js`) or an inline try/catch around `localStorage` — an unguarded read in a render/initializer throws when storage is blocked (private mode, quota). (`useCollections.js` was the last unguarded site; it is guarded since 2026-12-10 F-34.)

❌ **DON'T:**

- Store server data in Zustand (use React Query)
- Duplicate state between Zustand and React Query
- Manually manage HTTP cache (let React Query handle it)
- Reintroduce parallel provider caches or standalone provider websocket hooks

## Migration Notes

Collections were migrated from a local-only model to a server-backed model with lazy image hydration. Provider server data was also consolidated onto `useProvidersPageData`, so shared UI like `Layout` and `Providers` consume the same React Query cache and websocket bridge.
