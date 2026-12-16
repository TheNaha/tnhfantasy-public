# Deployment Guide

Deploying TNHFantasy uses Docker Compose for the frontend, backend, and PostgreSQL. Inference runs **in-process**: each provider is served by an engine in `backend_v2/services/engines/` (Modal, Beam, hosted LLM, Direct/ComfyUI, TTS), not by a sidecar container. Remote ComfyUI hosts attach through the optional `remote_agent/` stack.

## Prerequisites

- Docker and Docker Compose installed on the host machine.
- Accounts and API keys for the serverless provider(s) you intend to use (Modal, Beam, OpenAI/Anthropic/Google, or a Direct ComfyUI URL).
- Optional: a domain name and SSL certificate if exposing to the public internet (Traefik config, not this guide).

## Configuration (.env)

Before deploying, copy the stack env:

```bash
cp .env.example .env
```

`.env.example` is the canonical reference for every `COMFY_*` setting `backend_v2` reads — its default, and what breaks when it is unset. `COMFY_DATABASE_URL` is the exception the file itself documents: leave it out for compose runs, where the DSN is assembled from `POSTGRES_*`. It is documentation that happens to be copy-pasteable, not a template to copy blindly.

Two more example files exist: `.env.example.provider.engines` holds the
engine-side credentials and fallbacks (Modal, Beam, remote agent, LLM providers,
direct ComfyUI) and is the template you copy to `.env.<provider_id>`;
`.env.example.provider` is **legacy** and read by nothing — kept for reference
only.

Per-provider credentials are configured **through the Providers UI or `POST /api/v2/providers`**, not via per-worker env files. The backend passes each provider's credential row to its in-process engine; `preflight.sh` no longer demands a per-worker env file. If you prefer a file over the DB row, the backend resolves a per-provider `.env.<provider_id>` under `COMFY_PROVIDER_ENV_PATH` for engine credential discovery — see `.env.example`.

Key variables surfaced by `.env.example`:

- `HF_TOKEN` / `CIVITAI_TOKEN`: model download tokens.
- `COMFY_PROVIDER_TOKEN`: bearer token that gates remote-agent registration and is attached to outbound calls to remote agents.
- `COMFY_PROVIDER_ENV_PATH=/comfyui`: in-compose mount root for per-provider `.env.<provider_id>` credential discovery.
- `COMFY_BACKEND_BIND`: the single named address the backend publishes on (compose
  default `10.10.0.1`, this host's mesh address; `.env` overrides it). Never
  `0.0.0.0`.
- `COMFY_FRONTEND_BIND`: the single address the frontend serves on (unset = loopback only). Never `0.0.0.0`.
- `COMFY_CONFIG_PATH`: where the Settings UI writes `config.json` (Compose sets `/data/config.json`).

Provider credentials (`MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET`, `BEAM_API_KEY`,
`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `COMFYUI_URL`, …) are
documented in **`.env.example.provider.engines`**, not in `.env.example`.

## Using Docker Compose

`docker-compose.yml` orchestrates the backend, frontend, and PostgreSQL. `docker-compose.dev.yml` adds hot-reload and source mounts.

### Architecture

- **db**: PostgreSQL 16 with the `pgvector` extension, its data in `./data/pgdata`. The backend waits on its healthcheck. Published on `127.0.0.1:5432` by the dev override only.
- **backend_v2**: FastAPI server on port 8002 inside the container. Runs as `user: "1000:1000"`. Readiness check hits `/api/ready`.
- **frontend_v2**: React/Vite dev server (dev) or nginx (prod). Waits on **backend** health. Proxies `/api` to the backend.

### Backend reachability

**The backend is published on named addresses, never on a wildcard.** A bare `8002:8002` would publish the entire unauthenticated API on every interface the host has — `GET`/`POST` on every route, `DELETE /api/jobs`, `PATCH /api/v2/providers/{id}`. Nothing in front of it authenticates. On 2026-10-01 a probe called `DELETE /api/jobs` from the LAN and destroyed 154 rows of job history; that is why wildcard publishing was removed and `scripts/preflight.sh` fails on it.

What the compose file publishes today:

| host address | source | who it serves |
|---|---|---|
| `127.0.0.1:8002` | hard-coded | this machine only |
| `${COMFY_BACKEND_BIND:-10.10.0.1}:8002` | `COMFY_BACKEND_BIND` in `.env` | the operator's own VPN/LAN address |

`10.10.0.1` is the literal default in `docker-compose.yml` — this host's mesh
address. Change it (or set `COMFY_BACKEND_BIND`) for a different network; the
code default in `config.py` is a different string entirely and does not apply
here, because compose passes the variable explicitly.

The API is reached three ways:

- **Traefik**, over the external `proxy` Docker network (443, TLS):
  - `comfyui-frontend` router: `comfy.lan.thenaha.my.id` or `10.10.0.1` → `frontend_v2` on 5174.
  - `comfyui-api` router: `comfy-backend.lan.thenaha.my.id` → `backend_v2` on 8002.

  `comfy.lan.thenaha.my.id` is what a browser uses: the frontend's Vite dev server proxies `/api` to the backend in-process, so the browser never needs the API hostname. `comfy-backend.lan.thenaha.my.id` exists for `curl`, Postman, and anything else talking to the API directly.
- **The host**, on the two named addresses above: `http://127.0.0.1:8002` and `http://10.10.0.1:8002`.
- **A shell inside the container:**
  ```bash
  docker compose exec backend_v2 curl -s localhost:8002/api/live
  ```

Who may reach it from outside is governed by the NetBird ACL on the reverse proxy.

### Frontend reachability — the same boundary applies

**The frontend is a reverse proxy to that API, so its bind address is the API's reach.** `frontend_v2/nginx.conf` (`location /api/`) and `vite.config.js` (its `server.proxy['/api']` entry) forward `/api/` to `backend_v2:8002`. Publishing the frontend therefore publishes every route above.

The bind comes from `COMFY_FRONTEND_BIND` in `.env`: unset → loopback only (`127.0.0.1`/`127.0.0.2`); `COMFY_FRONTEND_BIND=100.150.0.4` → plus that one VPN address; `COMFY_FRONTEND_BIND=0.0.0.0` → every interface (preflight fails on it). Leave unset behind the remote proxy.

### Which database the backend uses

Compose always sets `POSTGRES_HOST=db`, so in this stack the answer is Postgres. Do not put `COMFY_DATABASE_URL` in `.env` unless you intend a non-compose override — `preflight.sh` reports a leftover one as a `note`.

### Data volumes

The `./data` directory is the backend's storage root: `backend_v2` mounts it at
`/data` (models, inputs, `output/` images, the writable `config.json`, the
Hugging Face cache at `/data/hf-cache`), and the `db` service uses
`./data/pgdata` as its PostgreSQL cluster directory. The frontend mounts nothing
in production; the dev override mounts its source (`src`, `public`,
`index.html`, `vite.config.js`, `package.json`, `bun.lock`, `postcss.config.js`,
`eslint.config.js`, `scripts`) plus an anonymous `/app/node_modules`.

### What compose fixes (an `.env` line cannot change these)

Only a service's `${VAR}` entries are overridable from `.env`. These are written
as literals in `docker-compose.yml`, so setting them in `.env` has no effect on
the compose stack:

| Setting | Value | Effect |
|---|---|---|
| `OUTPUT_DIR` / `INPUT_DIR` | `/data/output` / `/data/input` | image and input roots (the code prefers the `COMFY_`-prefixed names) |
| `COMFY_PREVIEW_CACHE_DIR` / `COMFY_PREVIEW_PREFETCH_ENABLED` | `/data/models/cache` / `true` | preview cache root and the 300 s prefetch gate |
| `HF_HOME` / `XDG_CACHE_HOME` | `/data/hf-cache` / `/data/cache` | keeps model and tool caches on the `./data` volume |
| `PYTHONPATH` | `/data/modal_pkg` | legacy `modal` shadow kept in the data volume; removing it is a rebuild-then-verify step (see the compose comment) |
| `COMFY_UVICORN_RELOAD` | `0` (base) / `1` (dev) | the dev override turns reload on |
| `COMFY_PROVIDER_ENV_PATH` | `/comfyui` | where per-provider `.env.<provider_id>` files are looked up |
| `POSTGRES_HOST` / `POSTGRES_PORT` | `db` / `5432` | the DSN is assembled from these plus `POSTGRES_*` |
| `MALLOC_ARENA_MAX` / `MALLOC_TRIM_THRESHOLD_` | `2` / `131072` | glibc arena caps added by `eec315df` (measured idle RSS 1.35 GiB → 182 MiB); the trailing underscore on the second is the literal glibc variable name |

The file also sets the container shape: db 4 CPU / 4 GiB with `shm_size: 1gb`,
each app service 2 CPU / 2 GiB, `restart: unless-stopped` on all three, and
bounded `json-file` logging (10m × 3). Everything else a service reads is
`${VAR:-default}`, and the default usually matches its `.env.example` line —
with three exceptions worth knowing: `COMFY_CORS_ORIGINS` (below), the DB
pool (`COMFY_DB_POOL_SIZE`/`COMFY_DB_MAX_OVERFLOW` default **10/10** in
compose vs 30/30 in code and `.env.example`), and `COMFY_WARM_LOCAL_MODELS`
(compose default **0** vs code/example 1). Compose passes CORS as
`${COMFY_CORS_ORIGINS:-[…]}`, an **interpolated default**, so a value in `.env`
wins and the compose literal is only the fallback. The two lists name the same
six origins with a different mesh address — compose's literal has this host's
current one (`https://10.10.0.1`, `http://10.10.0.1:5174`) while
`.env.example` and `config.py`'s `DEFAULT_CONFIG` still name the older NetBird
address (`https://100.150.0.4`, `http://100.150.0.4:5174`). Whichever list the
container actually receives is the one that governs; edit both when the host's
address changes.

### Start the application

There are two ways to run: production and development.

**Production mode:**

1. Ensure `.env` is configured (copy `.env.example` and set at least
   `COMFY_PROVIDER_TOKEN`).
2. Run `scripts/preflight.sh`. It creates the `metrics` and `proxy` networks that
   `docker-compose.yml` declares `external: true`, and it exits non-zero on a
   missing `.env` or an empty `COMFY_PROVIDER_TOKEN`, so it must come after step 1.
3. `docker compose -f docker-compose.yml up -d --build -V`

**Development mode** (hot-reload for backend + frontend):

1. `docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -V -d`

`-V` (`--renew-anon-volumes`) is **required in dev**: the frontend's `node_modules` is an anonymous volume seeded from the image, and without `-V` a lockfile bump leaves the old dependency tree served with no error.

The application is accessible at **port 5174** (frontend).

### Adding a provider (in-process engine)

A new provider is a row in the DB, not a compose service. Either:

- create it in the UI: **Providers → + Add Provider**, pick an engine type, and fill its credential fields; or
- `POST /api/v2/providers` with `{ "type": "modal"|"beam"|"openai_compat"|..., "worker_type": "image"|"llm"|"tts"|"hybrid", "enabled": true, ...credentials }`. (`"direct"` is a transport, not a category — see `services/engines/registry.py`.)

The schema for each type is served by `GET /api/v2/providers/schemas` (`ProviderModal.jsx` is fully schema-driven — type options, credential fields, and config are all rendered from it; save payload is schema-only). An added provider with a live credential resolves on next reconcile to an `InProcessEngine` and can receive jobs immediately; with no credential it is marked `connected:false` until one is supplied. No compose change, no `--profile`, no per-worker env file.

### Remote agent

The optional remote ComfyUI agent is a **separate stack** with its own compose file and its own required variable:

```bash
cd remote_agent
cp .env.agent.example .env.agent
# edit .env.agent and set a real REMOTE_AGENT_TOKEN
```

`DATA_DIR` — the GPU rig's storage root — must be in **compose's own environment**, because compose interpolates `${DATA_DIR}` at parse time to build the bind mount, before any `env_file:` is read. Putting it in `.env.agent` has no effect:

```bash
DATA_DIR=/home/user/ComfyUI docker compose up -d
```

`DATA_DIR` is the agent's **storage root** — the directory that holds
`models/`, `output/`, `input/` and the rest — not the `models/` subdirectory
itself.

See [`remote_agent/README.md`](../remote_agent/README.md) for the binary build, the Windows path, and what `DATA_DIR` is expected to point at.

### Shut down

```bash
docker compose down          # from the repository root, for the app stack
cd remote_agent && docker compose down   # the agent stack, if you run it
```

## Production considerations

- **Security:** protect `.env`, provider credential files, the PostgreSQL bind mount (`data/pgdata`), and generated images (`data/output`). Two container-level footguns are already handled and are worth not undoing: the frontend image runs as uid 1000 rather than root (it is the only service with a public, browser-facing entrypoint), and the provider image build excludes nested `.env*` files — the build context is the repository root, so a root-anchored `.dockerignore` pattern would bake `remote_agent/.env.agent`, and with it a live `REMOTE_AGENT_TOKEN`, into a published image layer.
- **Reverse proxy:** `docker-compose.yml` includes Traefik labels for routing. Configure Traefik according to your domain setup.
- **Persistent data:** the `./data` bind mount maps to the host filesystem, so data survives container restarts. `data/pgdata` is the PostgreSQL cluster, `data/output` holds generated images, and `data/config.json` is the Settings UI's writable state file (see `COMFY_CONFIG_PATH` — without it the container writes to its own layer and every setting reverts on recreate).
- **No automated backup exists.** Nothing in this repo takes one. `data/pgdata` holds the entire World Vault, so a `pg_dump` on a schedule is the operator's responsibility.
- **Frontend polling:** Docker frontend file watching requires polling mode (`usePolling: true` in `vite.config.js`).

## Logs

```bash
docker compose logs -f
docker compose logs -f backend_v2
```
