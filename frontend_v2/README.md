# Frontend (TNHFantasy)

React + Vite frontend for the TNHFantasy serverless ComfyUI stack.

## Tech Stack

- **React 19** with Vite 7
- **Tailwind CSS 4** (`@tailwindcss/postcss` plugin)
- **Zustand 5** for client/UI state and form drafts (realtime updates land in React Query, not Zustand)
- **React Query 5** (`@tanstack/react-query`) for HTTP data fetching and caching
- **Vitest 4** for testing (jsdom environment)

## Quick Start

```bash
bun install
bun run dev
```

## Commands

| Command | Description |
|---------|-------------|
| `bun run dev` | Start dev server (port 5174) |
| `bun run build` | Production build |
| `bun run test` | Run tests once (`vitest run`) |
| `bun run test:watch` | Run tests in watch mode |
| `bun run lint` | Run ESLint |
| `bun run verify` | `lint && test && build` — the same order CI uses |
| `bun run test:e2e` | Playwright specs; starts its own dev server on 5174 |
| `bun run test:e2e:ui` / `test:e2e:fullstack` | Playwright without / only the `@fullstack` specs |

## State Management

Read `STATE_MANAGEMENT.md` before changing state logic.

- **Zustand** (`src/store/`): UI state, form drafts
- **React Query** (`src/hooks/`): HTTP fetching, caching, mutations, and realtime job updates bridged into its cache (`useJobsRealtime`)

## Important

- This workspace is **bun-only**. `npm`, `pnpm`, and `yarn` are rejected by a preinstall guard.
- The dev server runs on **port 5174** (not 5173).
- Vite proxy fallback: `VITE_PROXY_TARGET` -> `VITE_API_URL` -> `http://localhost:8002`.
