# Dynamic Multi-Embedding RAG, Reranker Studio, 3-Wave World Architect & Episodic Memory Plan

## Locked Design Decisions

| Area | Decision |
|---|---|
| **Multi-Embedding Storage** | Unified `embedding_vectors` table in PostgreSQL + pgvector (`space_id`, `entity_type`, `entity_id`, `dimensions`, untyped `vector`) supporting multiple embedding spaces simultaneously at each model's full native dimension (e.g., `gemini/gemini-embedding-2` at 3072-dim alongside local `BAAI/bge-small-en-v1.5` at 384-dim). |
| **Management UI** | Dedicated **Embeddings & Reranker** tab inside `/llm-studio` (register/edit spaces, switch active primary & fallback spaces in 1 click, trigger background index build/rebuild jobs with live progress, configure CPU reranker, and run a **Live Retrieval Tester**). |
| **Graceful Fallback** | If the active remote embedding model (`omniroute` / `gemini/gemini-embedding-2`) is temporarily rate-limited or unreachable, automatically fall back to the local CPU standby space (`bge-small-en-v1.5`) + PostgreSQL full-text keyword search. |
| **CPU Reranker** | `sentence-transformers` `CrossEncoder` (already installed, zero new container deps) with selectable CPU models (`cross-encoder/ms-marco-MiniLM-L-6-v2` default fast, `BAAI/bge-reranker-base` higher accuracy), toggleable on/off + configurable score cutoff in `/llm-studio`. |
| **Hybrid Retrieval** | PostgreSQL full-text search (`ts_rank` / keyword match) + pgvector cosine similarity combined via **Reciprocal Rank Fusion (RRF)** (top 15 candidates) → CPU Cross-Encoder reranking → inject only top 3–5 entries above cutoff. |
| **World Architect & Overseer** | Modular `backend_v2/services/world_architect/` package: **Wave 1 (Canonical Anchor)** → **Wave 2 (Parallel Micro-Passes)** → **Wave 3 (Lore Overseer / Judge Agent `builtin-lore-overseer`)**, plus a 1-click **"Run Lore Overseer"** button on `WorldHub`. |
| **Structured LLM Reliability** | Shared `backend_v2/services/structured_llm.py` helper (Pydantic validation + 1 automatic error-guided JSON repair retry) powering World Architect, Lore Overseer, and Statekeeper. |
| **Rolling Episodic Memory** | Automatic every 12 turns (background job via Chronicler) + manual **"Compress Episode Now"** button — keeps last 10 raw turns verbatim and embeds older chunks as 2–3 sentence Episodes into the active embedding space. |
| **Data Rollout** | Surgically wipe roleplay tables (**preserving Gallery 100%**), re-import all 18 unique `Tavern-Cards/` through the new 3-Wave Architect + Lore Overseer pipeline, and build both `gemini/gemini-embedding-2` (primary) and `BAAI/bge-small-en-v1.5` (local fallback) embedding spaces. |

---

## Phase 1 — Dynamic Multi-Embedding Store, Hybrid RRF & CPU Cross-Encoder Reranker

### 1.1 Database Migration (`135_embedding_spaces_and_episodes`)
- **`embedding_spaces` table**: `id` (slug, e.g. `omniroute-gemini-embedding-2`, `local-bge-small-en-v1-5`), `name`, `backend` (`openai_compatible` | `local_sentence_transformers`), `provider_id` (e.g. `omniroute`), `model_name`, `dimensions` (detected dynamically on first probe), `is_active`, `is_fallback`, `status` (`ready` | `building` | `empty` | `error`), `vector_count`, `last_built_at`, `last_error`.
- **`embedding_vectors` table**: `id`, `space_id` (FK → `embedding_spaces.id`), `entity_type` (`lorebook_entry` | `character_memory` | `timeline_episode`), `entity_id`, `dimensions`, `embedding` (untyped pgvector `vector` column — supports 384, 768, 1536, 3072+ simultaneously), `content_hash`, `updated_at`. Unique index on `(space_id, entity_type, entity_id)`.
- **`timeline_episodes` table**: `id`, `timeline_id`, `chat_id`, `seq_start`, `seq_end`, `turn_count`, `summary`, `created_at` (for Rolling Episodic Memory).
- Seed two default spaces:
  1. `omniroute-gemini-embedding-2` (`openai_compatible`, `provider_id="omniroute"`, `model_name="gemini/gemini-embedding-2"`, active if probe succeeds)
  2. `local-bge-small-en-v1-5` (`local_sentence_transformers`, `model_name="BAAI/bge-small-en-v1.5"`, `dimensions=384`, fallback)
- Seed `builtin-lore-overseer` agent profile into `agent_profiles` + `lore_overseer_audit` system prompt in `config.py`.

### 1.2 Multi-Backend Embedding & CPU Reranker Services
- **`backend_v2/services/embedding_service.py`**:
  - Supports both `local_sentence_transformers` (lazy-loaded on CPU, default upgraded to `BAAI/bge-small-en-v1.5`) and `openai_compatible` (calls `{provider.url}/embeddings` using `credentials_service` for `omniroute` or any configured OpenAI-compatible provider, with batching & automatic dimension detection).
  - Active-space resolution with automatic graceful fallback to the standby local space on HTTP/quota error.
- **`backend_v2/services/reranker_service.py`**:
  - Lazy-loaded `sentence_transformers.CrossEncoder` on CPU (`cross-encoder/ms-marco-MiniLM-L-6-v2` default, `BAAI/bge-reranker-base` optional).
  - Controlled via `config.json` (`ai.rerankerEnabled`, `ai.rerankerModel`, `ai.rerankerMinScore`).
- **`backend_v2/services/rag_pipeline.py`**:
  - Upgraded to **Hybrid Search (Postgres full-text + `embedding_vectors` cosine for active space) → Reciprocal Rank Fusion (top 15) → CPU Cross-Encoder Rerank → top-K above cutoff**, supporting `lorebook_entry`, `character_memory`, and `timeline_episode`.
  - Background **Index Build / Rebuild** runner tracking live progress (`processed / total / failed`).

### 1.3 RAG & Embeddings API + `/llm-studio` Tab
- **Routes (`backend_v2/api/routes/rag_studio.py`)**:
  - `GET /api/v2/rag-studio/spaces` (list spaces + coverage stats + reranker config)
  - `POST /api/v2/rag-studio/spaces` (register new embedding space & probe native dimensions)
  - `POST /api/v2/rag-studio/spaces/{space_id}/activate` (instant switch active primary or fallback space)
  - `POST /api/v2/rag-studio/spaces/{space_id}/rebuild` (async background rebuild job + `GET .../rebuild-status`)
  - `PATCH /api/v2/rag-studio/reranker` (toggle on/off, select CPU model, set score cutoff)
  - `POST /api/v2/rag-studio/test-retrieval` (live query tester showing raw hybrid hits vs reranked scores!)
- **Frontend (`frontend_v2/src/components/llm/EmbeddingsRerankerTab.jsx` mounted inside `LLMStudio.jsx`)**:
  - Clean tab in `/llm-studio` alongside `Agent Studio` and `Prompt Library`.

---

## Phase 2 — Structured LLM Helper & 3-Wave World Architect + Lore Overseer Agent

### 2.1 `backend_v2/services/structured_llm.py`
- Generic `run_structured_json(session, *, schema_model, system_prompt, user_content, kind, ...)` using Pydantic validation + 1 automatic error-guided JSON repair retry.

### 2.2 `backend_v2/services/world_architect/` Package
- **`wave1_anchor.py`**:
  - Extracts canonical character identities & real names + aliases (`Shy girlfriend` → `Yuna`, `S-Class Hero 'Comet'` → `Megumi`, `Fuwawa and Mococo` → 2 separate characters).
  - Enforces **individual-only NPCs** (splits plural/collective labels like `"Yuna's Parents"` → `Yuna's Mother` & `Yuna's Father` or demotes generic groups to lore).
  - Chooses World Name, strict setting-accurate Calendar (modern vs fantasy), 4–6 clean daily-life Location names, and a tailored **World Persona** (never `Protagonist / Companion`).
- **`wave2_enrich.py`** (runs all micro-passes concurrently via `asyncio.gather`):
  - Rich 2–3 paragraph **World Overview** (+ Neutrality Gate).
  - Rich 2–3 paragraph **Location Descriptions** *per location* (+ Private/Public Neutrality Gate).
  - Detailed **Character Bios & Daily Routines** *per character*.
  - **Batched Scenario Authoring** (chunks of 4–5 greetings): LLM-authored original Title + 1–2 sentence teaser Synopsis (zero copy-paste!) + Location + Phase + Cast.
  - **Deep Lorebook Codex** (6–10 entries covering local culture, norms, hangouts, factions, background — `always_on=False`).
- **`wave3_overseer.py`** (**Lore Overseer / Judge Agent — `builtin-lore-overseer`**):
  - Audits the assembled World against the **Livability Rubric** (geography completeness & connectivity, individual NPCs & routines, scenario quality, lore depth, neutrality, calendar sanity).
  - Dispatches targeted micro-passes ONLY for the specific gaps it identifies (max 1 repair cycle).
  - Exposed on `WorldHub` via `POST /api/v2/worlds/{world_id}/overseer/audit` (**"Run Lore Overseer"** button).

---

## Phase 3 — Rolling Episodic Memory Compressor

- **`backend_v2/services/episodic_memory_service.py`**:
  - Triggered automatically every 12 chat turns (background task) and manually via `POST /api/v2/chats/{chat_id}/compress-episodes`.
  - Keeps the last 10 raw turns verbatim; compresses the oldest unsummarized chunk into a 2–3 sentence `TimelineEpisode` via the Chronicler agent prompt and embeds it into the active embedding space.
  - `context_builder.py` injects `[Recent Timeline Episodes]` + reranked RAG `timeline_episode` matches for book-length continuity without prompt bloat.

---

## Phase 4 — Clean Re-Import, Dual Embedding Index Build & Full Verification

- Regenerate `docs/api.md`.
- Add contract tests covering multi-space `embedding_vectors`, Hybrid RRF + CPU Reranker, `structured_llm` repair retry, 3-Wave Architect (including plural NPC splitting & zero copy-paste scenarios), Lore Overseer audit, and Rolling Episodic Memory.
- Rebuild `backend_v2` and `frontend_v2` containers.
- Surgically wipe roleplay tables (**preserving Gallery 100%**), batch re-import all 18 unique `Tavern-Cards/` through the new 3-Wave Architect + Lore Overseer pipeline, and build both `omniroute-gemini-embedding-2` (primary) and `local-bge-small-en-v1-5` (fallback) embedding spaces.
- Verify live via Playwright on `https://comfy.lan.thenaha.my.id` (`/llm-studio` Embeddings & Reranker tab + Live Retrieval Tester, `/worlds`, `WorldHub` Run Lore Overseer button, and DB quality audit).
