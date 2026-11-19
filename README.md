# TNHFantasy

An open-source **AI fantasy engine** combining image generation, roleplay chat, and interactive story sandbox. Built on a unified data layer (the **World Vault**) backed by PostgreSQL + pgvector for semantic search and character persistence.

**Status:** Production-ready. Active development focusing on multi-modal coherence, performance optimization, and provider ecosystem expansion.

## Features

- **Image Generation** — In-process provider engines dispatching ComfyUI workflows to Modal, Beam, or remote-agent workers (the backend never runs ComfyUI itself)
- **Roleplay Engine** — Multi-turn conversation with character coherence, SillyTavern card compatibility
- **Story Sandbox** — Interactive narrative generation with persistent world state
- **Unified Data Layer** — PostgreSQL + pgvector for semantic character/world indexing
- **Modular Providers** — Swap image backends and LLM providers without code changes
- **Open Protocol** — Provider-agnostic NDJSON streaming for real-time inference

## Quick Links

- [Architecture](docs/architecture.md) — System design and data flow
- [Deployment Guide](docs/deployment.md) — Production setup and operations
- [API Reference](docs/api.md) — REST endpoints and WebSocket schema
- [Provider Setup](docs/provider-architecture.md) — Add custom compute backends
- [Conventions](AGENTS.md) — Development workflow and conventions

## Tech Stack

| Component | Tech | Purpose |
|-----------|------|---------|
| **Database** | PostgreSQL 16 + pgvector | World state, character cards, embeddings |
| **Frontend** | React 19 + Vite + Tailwind | Web UI (port 5174, bun only) |
| **Backend** | FastAPI + async job queue | API + job lifecycle (port 8002) |
| **Compute** | ComfyUI, Modal, Beam, remote agents | Image generation backends |

## Getting Started

### Prerequisites
- Docker & Docker Compose (recommended) OR Python 3.13+ + PostgreSQL 16
- Bun for frontend development

### With Docker (recommended)

```bash
# 1. Clone and configure
git clone https://github.com/TheNaha/tnhfantasy-public.git
cd tnhfantasy-public
cp .env.example .env
# Edit .env with your Modal/Beam/ComfyUI credentials (provider credentials live in
# .env.example.provider.engines)

# 2. Setup external networks (first time only)
bash scripts/preflight.sh

# 3. Start the stack
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -V -d

# 4. Open http://localhost:5174
```

### Local Development (host-only)

**Backend:**
```bash
cd backend_v2
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
.venv/bin/uvicorn api.main:app --host 127.0.0.1 --port 8002 --reload
```

**Frontend:**
```bash
cd frontend_v2
bun install
bun run dev -- --host 127.0.0.1 --port 5174
```

> **Note:** Host-only backend uses SQLite by default; Docker Compose uses PostgreSQL. They are separate databases.

## Configuration

Config precedence:
1. `COMFY_*` environment variables (only the leaves a getter actually guards)
2. `config.json` (generated on first run, editable through the Settings UI)
3. Hardcoded defaults in `backend_v2/config.py`

Three example files, three jobs: `.env.example` is the canonical backend/compose
reference, `.env.example.provider.engines` holds engine credentials and their
fallbacks (per-provider `.env.<provider_id>` templates), and
`.env.example.provider` is legacy and read by nothing. See `docs/config.md` for
the `config.json` leaves.

## Project Structure

```
backend_v2/          FastAPI server + job queue + provider engines
├── api/             Routes and request handlers
├── core/            Domain logic, events, exceptions
├── services/        Business logic, repositories, job queue
├── infrastructure/  Database, migrations, caching, worker registry
└── tests/           Pytest suite (run via `pytest`)

frontend_v2/         React + Vite web client
├── src/
│   ├── api/         HTTP client and WebSocket handlers
│   ├── store/       Zustand state (UI state and drafts only)
│   ├── components/  React components
│   └── hooks/       Custom React hooks
├── src/test/        Vitest suite (run via `bun run test`)
└── e2e/             Playwright specs (run via `bun run test:e2e`)

deployables/         Cloud worker source — Modal apps and Beam deployments
├── modal/           image/, tts/, llm/ (llama.cpp)
├── beam/            beam_app.py, llm_tts_app.py
└── provider_worker_core/  Shared helper library the cloud apps import

remote_agent/        Optional remote compute agent (own compose file)
├── provider_core/   Shared library for provider integration
├── server.py        Agent HTTP surface and NDJSON streaming
├── vram_manager.py  Model residency / VRAM arbitration (Colab, llama-server)
└── tnhcomfy-agent.spec  PyInstaller spec for the standalone binary

docs/                Architecture, API, deployment guides
openspec/            Published behaviour specs (world vault, pipelines, providers)
scripts/             Setup, build, and utility scripts
```

## Development

### Running Tests

```bash
# Backend (from backend_v2/, inside the container or with .venv on the host)
docker exec tnhfantasy-backend python -m pytest -q tests/test_job_service.py

# Frontend (from frontend_v2/)
bun run test -- --run
```

### Code Guidelines

- Follow existing patterns in route → service → repository architecture
- Emit domain events via `core/events.py` helpers (not direct WebSocket sends)
- Use `core/exceptions.py` for domain errors (not ad-hoc HTTPException)
- Keep state ownership strict: Zustand for UI state and drafts, React Query for server data and realtime job updates (`useJobsRealtime`)
- See `AGENTS.md` for detailed conventions (`.github/copilot-instructions.md` is a legacy mirror)

## Deployment

See [docs/deployment.md](docs/deployment.md) for production setup, the compose
environment, logs, and the backup situation. Worker-count and multi-process
behaviour is in [docs/architecture.md](docs/architecture.md).

Key points:
- The backend keeps no session state, but read the multi-worker note before scaling: single worker is the documented default, job dispatch is safe under `FOR UPDATE SKIP LOCKED`, and realtime events cross processes over a Postgres NOTIFY bus (`docs/events.md`)
- Job queue persists pending/running jobs to DB; startup recovery is automatic
- Configure provider credentials in `.env` (Modal token, Beam API key, etc. — see `.env.example.provider.engines`)
- Production PostgreSQL needs the **pgvector** extension; the World Vault is not interchangeable with plain Postgres. A managed instance works only if it can enable pgvector

## Contributing

Contributions welcome! Please:
1. Fork and create a feature branch
2. Make focused, well-tested changes
3. Run the full test suite before opening a PR
4. Write clear commit messages

See [`AGENTS.md`](AGENTS.md) for architecture guidelines and [VISION.md](VISION.md) for the long-term roadmap.

## License

MIT — see [LICENSE](LICENSE)

## What's Next?

- [x] Rebranded and open-sourced
- [ ] Community providers (HuggingFace Inference API, local Ollama, etc.)
- [ ] Fine-tuned roleplay model
- [ ] Multi-user collaboration and world sharing
- [ ] Advanced story generation with branching narratives

See [docs/STATUS.md](docs/STATUS.md) and [VISION.md](VISION.md) for the full roadmap.

## Support

- **Issues:** GitHub Issues for bugs and feature requests
- **Discussions:** GitHub Discussions for ideas and architecture questions
- **Documentation:** Check [docs/](docs/) first — most questions are answered there

## Acknowledgments

Built with:
- [ComfyUI](https://github.com/comfyanonymous/ComfyUI) — Node-based image generation
- [FastAPI](https://fastapi.tiangolo.com/) — Modern Python web framework
- [React](https://react.dev/) — UI library
- [Modal](https://modal.com/) + [Beam](https://www.beam.cloud/) — Serverless compute
- [pgvector](https://github.com/pgvector/pgvector) — Vector similarity search

## Maintenance

Output images and the whole `data/` directory (PostgreSQL cluster, image output, generated `config.json`) are excluded from version control. There is no automated backup — see `docs/deployment.md`.
