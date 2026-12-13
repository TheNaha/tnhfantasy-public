# Chat Formatting, Resizable Workspace & Test-Drive Bugfix Plan

Locked via `/grill-me` after live interactive Chromium test-drive on **Aedros → "A Tail and No Service"**.

## 1. Locked Design Decisions
1. **Message Formatting (Novel / SillyTavern Inline Prose)**:
   - One frosted-glass card per turn, preserving natural paragraphs (`\n\n`).
   - Spoken dialogue (`"..."` / `“...”`) rendered inline in crisp bright white/cream; actions/italics (`*...*`) rendered inline in soft muted slate italic; bold (`**...**`) rendered inline in crisp white semibold — **never splitting sentences into nested sub-bubbles**.
   - Narrator (`✦ Scene`) uses the same inline markdown parser (no raw `*asterisks*`), centered only for short atmospheric beats (≤ 320 chars / 1 paragraph), left-aligned for longer scene narration.
   - Embedded SillyTavern markdown images (`![alt](url)`) render as clean rounded lazy-loaded inline `<img>` elements that silently hide on `onError`, and are stripped cleanly when exporting a chat to Story Sandbox.
2. **Full Resizable Chat Workspace (persisted in `localStorage`)**:
   - **Portrait ↔ Chat draggable split handle**: drag to resize portrait width (`180px–420px`) or collapse/hide portrait completely (with a 1-click restore pill).
   - **Draggable left Chats & right Context/Settings (GM) drawer widths** (`260px–560px`).
   - **Reading width & typography popover**: Chat column width (`Compact` / `Standard` / `Wide`) + font size (`S` / `M` / `L`).
   - **Resizable message composer**: drag top edge handle to expand textarea height for multi-paragraph writing.
3. **Backend Performance, Continuation & Lorebook Tuning**:
   - **Reranker concurrency & preview guard**: serialize `BAAI/bge-reranker-base` CPU inference behind a lock (eliminating the 110–137s 3-way CPU freeze) and skip reranking on read-only `GET /chats/{id}/system-prompt` preview calls.
   - **Tighten per-turn RAG lorebook cap**: cap per-turn lorebook injection to **~2,000 tokens (top-5 reranked entries)** so prompt size drops from ~13.6k to ~5k and KV-cache static prefix ratio rises above 50%.
   - **Fix chained auto-continuations**: only trigger truncation continuation when `finish_reason == "length"`, max **1** continuation, always resolve target back to root `message_id`, and pin the resolved `provider_id` so chained jobs never 404 on `inferhub` before failing over to `omniroute`.
   - **Statekeeper / World Clock hygiene**: ensure `state_updater` runs cleanly after `chat_reply` (even when `max_autonomous_turns == 0`) so `world_clock`, `weather`, auto-discovered `Location`, `discovered_npcs`, and the decoupled Scene-Transition Narrator all fire reliably.

## 2. UI Bugfixes from Test-Drive
- **Unblock last-message action bar**: stop the floating `REPLY AS:` bar from overlapping the message list (dock cleanly above composer + add `pb-16` scroll clearance) so `Info`, `Edit`, `Regenerate`, `TTS`, and `Delete` are always clickable.
- **Desktop GM drawer Close button**: remove `lg:hidden` from the `×` close button in `Context & Settings` header and keep the chat title readable when drawers are open.
- **Deduplicate stacked top HUD bars**: merge redundant `Day / Location / Weather` chips so there aren't 3 stacked bars eating vertical space.
- **Fullscreen Visual Novel Stage Mode**: keep the active character portrait + World/Location backdrop visible even when the latest message is a `USER` message, and fix the input placeholder to name the character (not the user's own persona).
- **Card-title character name extractor**: catch long sentence/title-style card names (e.g. `"You got isekaied with your sister into a fantasy world"`) and extract the real character name (`"Yuki"`) during enrichment/cleanup.

## 3. Verification
- Backend: `cd backend_v2 && ruff check .`, targeted pytest suites (`test_rag_overseer_contract.py`, `test_timeline_state_contract.py`, `test_roleplay_overhaul_backend.py`, `test_api_docs_contract.py`).
- Frontend: `cd frontend_v2 && bun run lint && bun run build` + `vitest` (`MessageItem.test.jsx`, `ChatInputContainer.test.jsx`).
- Rebuild & restart `tnhfantasy-backend` and `tnhfantasy-frontend`, then verify visually in our persistent Chromium session (`127.0.0.1:9222`).
