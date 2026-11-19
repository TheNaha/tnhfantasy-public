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
```

## Key technologies

- **React 19:** component-based UI rendering.
- **Vite:** fast local dev server and bundler. Dev port 5174; HMR uses polling in Docker (`usePolling: true` in `vite.config.js`).
- **Zustand:** client state only — UI state and form drafts (realtime job updates belong to React Query; see below).
- **React Query:** server data fetching and caching (jobs, models, configuration).
- **Lucide React:** icon library.

## State management architecture

As outlined in `STATE_MANAGEMENT.md`, the frontend strictly separates client state from server state:

### 1. Zustand (client state)

Zustand is used for things that don't need a server round-trip or are driven by real-time events:

- **UI state:** modal states, active tabs, sidebar toggles.
- **Form state:** draft inputs, temporary selections before submission.
- **Collection UI state:** the active collection selection in `useStore`.
- **Other stores:** `settingsStore` (the settings mirror the AI pages read),
  `generatorStore` (an in-progress generation form and its preview blob URLs),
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
- Mutations: POST/PUT/DELETE with automatic cache invalidation.
- Canonical provider data: `useProvidersPageData` owns `/api/v2/providers` and load-balancer data, and shares one realtime bridge across `Layout` and `Providers`.

**Rule:** do not store server data in Zustand. Persist World Vault relationships (a Story's `character_ids`, `lorebook_ids`, etc.) through mutations like `updateStory.mutate`, not through transient UI state.

## Provider data flow

Provider server data follows a single path:

1. `useProvidersPageData` fetches canonical provider records from `/api/v2/providers`.
2. The hook attaches one shared websocket subscription layer for provider, reconciliation, and model topics.
3. `Layout` and the `Providers` page read from the same React Query cache instead of maintaining duplicate provider stores or duplicate websocket listeners.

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

## Reaching the backend

In production, nginx proxies `/api/` to the backend. In development, Vite's proxy
does, and its target falls back through `VITE_PROXY_TARGET` → `VITE_API_URL` →
`http://localhost:8002` (in Docker the target is `VITE_PROXY_TARGET=http://backend_v2:8002`).

The browser client is separate from the proxy: `src/api/config.js` resolves an
**empty base** (relative URLs, the normal case) → `VITE_API_URL` →
`localStorage["comfy_backend_url"]`. Only set one of the latter two when you
deliberately want absolute URLs.

The frontend is a reverse proxy to the API, so its bind address is the API's reach. `COMFY_FRONTEND_BIND` in `.env` names the one address to serve on; unset means loopback only. `0.0.0.0` publishes the whole unauthenticated API and `scripts/preflight.sh` fails on it.

## Styling

Tailwind CSS v4 with the `@tailwindcss/postcss` plugin, configured in `postcss.config.js`. Base styles are in `src/index.css` (`@import "tailwindcss"`).
