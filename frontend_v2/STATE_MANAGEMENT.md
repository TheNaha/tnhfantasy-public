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
    await queryClient.cancelQueries({ queryKey: ['jobs', 'active'] });
    const previousJobs = queryClient.getQueryData(['jobs', 'active']);
    
    // Optimistic: remove immediately
    queryClient.setQueryData(['jobs', 'active'], old => 
      old?.filter(j => j.id !== jobId)
    );
    
    return { previousJobs };
  },
  onError: (err, jobId, context) => {
    // Rollback on failure
    queryClient.setQueryData(['jobs', 'active'], context.previousJobs);
  },
  onSettled: () => {
    queryClient.invalidateQueries({ queryKey: ['jobs', 'active'] });
  }
});
```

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
  refreshes the Activity feed (`timeline`, `useTimeline`) and the entity counts
  (`dashboard`, `useWorldVaultDashboard` in `src/hooks/useWorldVaultSearch.js`)
  — derived aggregates that no entity-scoped invalidation reaches. Call it after
  any create/delete that a vault list or aggregate would notice. Every
  `useWorldVaultResource` mutation already calls it; a raw `api.post`/`api.delete`
  in a page does not.
- Model writes invalidate `[QUERY_KEYS.MODELS]` (`[models]`) and
  `['model-directory']`, plus `installedVersionsKey(modelId)` when the write
  changes a version. Model Manager install/apply/resync paths and the generator
  pickers read those keys.

A write through `useWorldVaultResource` (or `useProvidersPageData` for
providers) gets the invalidation for free; a raw `api.*` call in a component
must add it, and a component test should assert the invalidation, not only the
request (see `ModelImportCard.test.jsx`).

## Store Organization



### settingsStore.js

- **Purpose**: Persistent UI preferences, backed by localStorage
  (`comfyui-settings-storage`)
- **State groups**: `ui`, `gallery`, `models`, `generator`, `ai` (the latter
  also carries the `charGen*` prompt slots spread from `CHAR_GEN_PROMPTS`)
- **Methods**: `updateSetting(category, key, value)`, `updateSettings(updates)`,
  `updateCategory(category, patch)`, `resetSettings()`, `resetCategory(category)`,
  and the read helper `getSetting(category, key)`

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
  (`hiresFix`, `adetailer`), img2img/inpaint inputs, and `savedPresets[]`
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
  (`Characters.jsx` clears it on unmount). Streaming job state moved to React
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

❌ **DON'T:**

- Store server data in Zustand (use React Query)
- Duplicate state between Zustand and React Query
- Manually manage HTTP cache (let React Query handle it)
- Reintroduce parallel provider caches or standalone provider websocket hooks

## Migration Notes

Collections were migrated from a local-only model to a server-backed model with lazy image hydration. Provider server data was also consolidated onto `useProvidersPageData`, so shared UI like `Layout` and `Providers` consume the same React Query cache and websocket bridge.
