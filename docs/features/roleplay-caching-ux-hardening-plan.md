# Roleplay KV-Caching, UX Responsiveness, Timeline Cohesion & State Hygiene Plan

**Date:** 2026-12-12  
**Driven by:** Live 32-message Chromium stress test on `Quiet Blossom Days` (`tokenharbor/deepseek-v4.1-flash:free`) and 17-world encyclopedia rollout.

---

## 1. Prompt / KV Token Caching Architecture (`context_builder.py` + LLM Engines)

### Problem
- Currently, `context_builder.py` injects dynamic per-turn state (`world_clock`, `scene_summary`, `character_mood`, retrieved RAG lorebook entries, Director directives) inside the system block *before* the conversation history.
- Changing any byte early in the prompt busts automatic prefix KV caching (DeepSeek, OpenAI, Gemini, `llama.cpp`) on every turn, forcing recomputation of 6,500–19,000+ prompt tokens per call.
- No `cache_control` breakpoints are sent, and `cached_tokens` / `cache_read_input_tokens` are not parsed or surfaced in telemetry.

### Design
1. **Static-Prefix / Dynamic-Tail Prompt Ordering** (`backend_v2/services/context_builder.py`):
   - **Static Prefix (byte-identical across turns):**
     1. Roleplay Charter / System Instructions (including POV-consistency rule)
     2. World Overview + Always-On Core World Rules
     3. Character Card (Name, Description, Personality, Voice) + World Persona + Scenario
     4. Append-only Compressed Past Timeline Episodes (`[Past Timeline Episodes]`)
     5. Append-only Historical Chat Messages (turns `1..N-1`)
   - **Dynamic Per-Turn Tail (injected right before the latest user message):**
     1. Live `state_snapshot` (`world_clock`, `weather`, `character_mood`, `scene_summary`, `inventory`, `location_states`, `world_flags`)
     2. Newly retrieved Hybrid RRF + CPU Reranker Lorebook entries for this turn
     3. Director / Fate directives
2. **Explicit `cache_control` Breakpoints** (`backend_v2/services/engines/`):
   - Attach `cache_control: {"type": "ephemeral"}` on the static system prefix block when the provider/model supports Anthropic/OpenRouter-style explicit prompt caching (preserving plain string `content` for providers that reject content-part arrays, so automatic prefix caching works everywhere).
3. **Parse & Persist `cached_tokens` Telemetry**:
   - Extract `prompt_tokens_details.cached_tokens`, `cache_read_input_tokens`, and `cache_creation_input_tokens` across LLM engines and persist them alongside `prompt_tokens` / `completion_tokens` in `Job.outputs[0]["usage"]` and `Message.message_metadata["token_usage"]`.

---

## 2. Autonomous Continuations Default OFF & Instant Chat Input Unlock

### Problem
- Autonomous continuations fired ~3.4× `chat_reply` jobs per user turn (burning 393k tokens across 7 user turns and causing micro-beat repetition).
- The chat textarea stayed `disabled` (`"AI is generating a reply..."`) for >90s after a reply finished because active background `state_updater`, `memory_extraction`, `illustrator`, and continuation jobs blocked the input.

### Design
1. **Default Autonomous Continuations OFF**:
   - Default `max_autonomous_turns = 0` (1 user turn = 1 character reply) with an explicit opt-in toggle in Chat settings when multi-turn autoplay is desired.
2. **Non-Blocking Chat Input (`ChatWorkspace.jsx` / `useChatStreaming`)**:
   - Only lock the chat textarea while the **primary `chat_reply` job** for the user's current turn is actively streaming/running.
   - Never block user input on background `state_updater`, `memory_extraction`, `episodic_compress`, or `illustrator` jobs (show a subtle non-blocking indicator badge instead).

---

## 3. Guaranteed Timeline Cohesion, Rolling Episodic Memory & Full Token Observability

### Problem
- Chats created from `EnterWorldModal` / `New chat` did not always mint a `Timeline` row, causing both **World Hub Active Timeline Overlay** (`Live Timeline`) and commit-hooked **Rolling Episodic Memory** compression to skip them.
- Background `state_updater` and `memory_extraction` jobs recorded `0` tokens in `Job.outputs[0]`, hiding true session token usage.

### Design
1. **Auto-Mint a `Timeline` for Every World-Linked Chat & Story**:
   - Ensure `POST /api/v2/chats` and `POST /api/v2/stories` (and `EnterWorldModal` / `Scenario Launch`) automatically create & link a `Timeline` row whenever `world_id` is set, and seal commits on every turn/beat so:
     - `WorldHub` immediately shows `Live Timeline`, `Day / Phase / Location`, `World Consequences`, and `Resume Chat / Resume Story`.
     - Rolling Episodic Memory automatically compresses turns every 12 turns (and also supports fallback compression on plain chats).
2. **Full Background Token Telemetry + Context Panel Badge**:
   - Persist `usage` (`prompt_tokens`, `completion_tokens`, `cached_tokens`, `total_tokens`) on **all** LLM jobs (`chat_reply`, `state_updater`, `memory_extraction`, `episodic_compress`).
   - Add a compact **Session Tokens & Cache Hit %** badge in the Chat **Context** panel (`prompt`, `cached %`, `completion`, and `background agents` breakdown).

---

## 4. Prose POV Consistency & `state_snapshot` Hygiene

### Problem
- Occasional brief 3rd-person POV slip (`"He's right..."` before returning to `"you"`).
- Stale pre-rename character name (`"Shy girlfriend"`) lingered inside `Character.wardrobe` / `state_snapshot.wardrobe`.
- Duplicate user relationship entry (`{{user}}` AND `University Boyfriend`) in `state_snapshot.relationships`.

### Design
1. **Crisp POV-Consistency Rule**:
   - Add a concise 1-sentence POV anchor to `roleplay_default` in `config.py` keeping second-person `"you"` consistent for the player without altering prose voice or richness.
2. **Scrub Stale Character Names on Rename / Reroll**:
   - When `reroll_world_from_scratch` or `PUT /api/v2/characters/{id}` renames a character, scrub the old name from `Character.wardrobe` / `schedule` / `summary` templates so `"Shy girlfriend's style"` never leaks into `state_snapshot`.
3. **Deduplicate `{{user}}` vs Active Persona in `state_snapshot.relationships`**:
   - Normalize `relationships` in `updater_service.py` / `timeline_state.py` so `{{user}}` and the active `Persona.name` merge into a single canonical user relationship entry.

---

## 5. Verification Plan
- Unit & contract tests for:
  - Static-Prefix / Dynamic-Tail ordering & byte-stability across consecutive turns in `context_builder.py`
  - `cached_tokens` parsing & background job usage persistence
  - Auto-Timeline minting on world-linked `POST /api/v2/chats`
  - `relationships` deduplication & wardrobe rename scrub
- Re-run live Chromium stress test on `Quiet Blossom Days` (14 turns) and verify:
  - **0s** post-reply textarea lock
  - **1:1** user-to-character turn ratio (no runaway 3.4× continuations)
  - High **KV cache hit %** reported in telemetry & Context Inspector
  - **Live Timeline Overlay** + **Rolling Episodic Memory** active automatically
  - **0 console/page errors**
