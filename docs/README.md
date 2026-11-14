# TNHFantasy Documentation

## Table of contents

1. [Architecture Overview](architecture.md)
2. [Backend Documentation](backend.md)
3. [Frontend Documentation](frontend.md)
4. [Deployment Guide](deployment.md)
5. [Configuration Reference](config.md) — the `config.json` leaves, their ranges, and which are Settings-writable
6. [Real-time Events](events.md) — `EventType`, rooms, cross-process NOTIFY, and the Socket.IO protocol
7. [API Reference](api.md) (generated from `app.openapi()`)
8. [Provider Architecture](provider-architecture.md) — which tree runs where, and why it is split
9. [Roleplay Coherence](roleplay-coherence.md) — World Vault ownership and prompt reachability
10. [SillyTavern Card Compatibility](sillytavern-compatibility.md)
11. [LLM Provider Handoff](llm-provider-handoff.md) — llama.cpp design brief
12. [Status and open work](STATUS.md) — a running log; current numbers live in the newest audit
13. [Host scripts](scripts.md) — preflight.sh, deploy.sh, generate_api_docs.py, and the backend maintenance scripts
14. [Audits](.audit/) — documentation audits; [maintenance/](maintenance/) — codebase maintenance audits
15. [Agent project map](.agent/project-map.md) — an internal, commit-pinned map for coding agents (not re-verified since that commit)
16. [Feature drafts](features/) — earlier planning documents, kept for provenance
17. [Remote Agent](../remote_agent/README.md) — standalone worker runtime for Colab, remote ComfyUI, or a hosted agent
18. [Deployables](../deployables/README.md) — cloud worker source for Modal and Beam providers
19. [CHANGELOG](../CHANGELOG.md) — maintenance-pass history
20. [OpenSpec](../openspec/) — the published behaviour specs (world vault, chat pipeline, provider system, …)

## Introduction

TNHFantasy is an AI fantasy engine with three pillars — image generation, roleplay chat, and a story sandbox — sharing the World Vault data layer (Characters, Chats, Lorebooks, Stories, Personas, Worlds, Locations, Scenarios, Voices, Memories) in PostgreSQL + pgvector.

The backend is FastAPI + SQLModel with no Alembic (migrations are ordered steps in `infrastructure/migrations/steps.py`). The frontend is React 19 + Vite, bun only, on port 5174. Inference runs in-process via `backend_v2/services/engines/`; cloud workers are deployed only with `scripts/deploy.sh`.

## Conventions that matter

- Backend binds loopback only (`127.0.0.1` / one named address). The API has no authentication.
- Frontend dev port is **5174**, not 5173.
- `docs/api.md` is generated; run `scripts/generate_api_docs.py` after changing a router.
- `.env.example` is the canonical reference for every backend `COMFY_*` variable;
  `.env.example.provider.engines` holds engine credentials and fallbacks (the
  template for per-provider `.env.<provider_id>` files); `.env.example.provider`
  is legacy and read by nothing.
- `openspec/specs/` records the behaviour contracts written when the World Vault
  and the pipelines were built (world-vault, chat-pipeline, director-laya,
  image-generation, story-sandbox, provider-system, agent-variants). They are
  design records, not a status register — `docs/STATUS.md` and the newest audit
  say what is live.
