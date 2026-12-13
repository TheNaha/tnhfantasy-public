# Visual Novel Stage Chat UI, Decoupled Scene-Transition Narrator & Emergent World Plan

**Date:** 2026-12-12  
**Status:** Approved via `/grill-me`

---

## 1. Visual Novel / Immersive Stage Chat UI Overhaul (`frontend_v2/`)

### Vision
Transform `/chat` from a crowded 3-column dashboard into a full-bleed **Visual Novel / Immersive Stage** where the World's illustrated Locations, World covers, and Character portraits own 100% of the viewport.

### Design
1. **Full-Bleed Dynamic Location Backdrop**:
   - Resolve background image in priority order: current `state_snapshot.world_clock.location` Location art → World cover art → subtle atmospheric gradient.
   - Soft blur + dark vignette scrim so frosted-glass dialogue cards remain effortlessly readable across bright or dark art.
   - Smooth crossfade transition whenever the scene moves to a new Location.
2. **Anchored Character Portrait Stage**:
   - Prominent character portrait/expression anchored cleanly on the left side of the stage on desktop (`lg:`+), with graceful responsive collapse on smaller viewports.
   - Displays subtle live mood/activity caption beneath or beside the portrait.
3. **Frosted-Glass Dialogue Stream & Narrator Dividers**:
   - Semi-transparent frosted-glass dialogue cards (`backdrop-blur-md`, `bg-gray-950/65`, subtle `border-white/10`) in a comfortable centered reading column.
   - **Narrator beats** rendered as distinct centered italicized atmospheric scene dividers with subtle amber/gold hairlines.
   - **Hover-only message controls**: Edit, Pin, Swipe, Branch, and a compact **Info (`i`)** toggle button to expand the `ContextTracePanel` (including `KV XX%` / `Prefix XX%` badge) on demand — removing the permanent `"What this reply was told"` bar from under every message.
4. **Compact Frosted-Glass Top HUD Strip**:
   - Single slim floating/pinned bar showing: `Chats` drawer toggle, World/Chat title, **World Clock** (`Day X · Phase`), **Location**, **Weather**, and `Scene / Context` drawer toggle.
5. **Collapsible Slide-Over Drawers (Closed by Default)**:
   - Left **Chats** sidebar and right **Scene / Cast / Context** inspector both open as clean frosted-glass slide-over overlays on demand so the Visual Novel Stage owns 100% of the viewport by default.
6. **Streamlined Floating Composer**:
   - Clean frosted-glass pill composer with `/` command palette, compact `Narrate`, `Illustrate`, and `Send` actions, and a subtle non-blocking background-activity pill when Statekeeper/Narrator/Memory is running.

---

## 2. Decoupled Scene-Transition Narrator (`backend_v2/`)

### Design
1. **Decoupled from `max_autonomous_turns`**:
   - Even when `max_autonomous_turns == 0` (1:1 user/character turns), allow **at most 1 post-turn non-blocking Narrator beat** after Statekeeper completes when a real **scene boundary** fires:
     - `gate_location_or_scene` fired, OR
     - `gate_world_clock` (phase/day shift) fired, OR
     - `gate_weather_environment` fired.
2. **3-Turn Cooldown & Non-Blocking**:
   - Track `last_narrator_message_index` / `narrator_cooldown` in `state_snapshot` (require at least 3 non-narrator messages since the last automatic Narrator beat).
   - Never locks the chat textarea (`type: "narrator"` treated as non-blocking when triggered automatically in the background).
   - Respects `chat.allow_narration` (`True` by default).
3. **Tightened Narrator Prompt (2–3 Vivid Sentences)**:
   - Update `narrator` system prompt in `config.py` so automatic scene-transition beats are **2–3 tight, atmospheric sensory sentences** (1 short paragraph) — never yappy walls of text.

---

## 3. Toning Down Character Yappiness (`config.py`)

- Refine `roleplay_default` in `backend_v2/config.py`:
  - Keep standard dialogue turns crisp and evocative (**2–3 focused paragraphs, roughly 120–220 words**); save longer prose for major emotional turning points; stop cleanly once the beat lands and cut trailing summary sentences.

---

## 4. Mid-Chat Emergent World Entities (`updater_service.py` + `worlds.py` + Chat Scene Drawer)

1. **Auto-Enriched New Locations**:
   - When Statekeeper mints a new `Location` mid-chat, populate a clean neutral 1-paragraph atmospheric description (instead of a bare stub) and link it to the World.
2. **Auto-Embedded New Lorebook Entries**:
   - Whenever Statekeeper creates a new `LorebookEntry` via `gate_lore_discovery`, immediately call `embed_entity_into_active_spaces()` so Gemini Embedding 2 + CPU Reranker can retrieve it on the very next turn.
3. **Named Recurring NPC Discovery + 1-Click "Promote to World Cast"**:
   - Track newly mentioned named NPCs (proper names not yet in `Character` table for the World) in `state_snapshot["discovered_npcs"]` (`[{name, role, first_seen_day, mentions, summary}]`).
   - Add `POST /api/v2/worlds/{world_id}/npcs/promote` endpoint to promote a discovered NPC into a real `Character` row linked to the World (with summary & default location).
   - Surface a subtle **"New NPC Discovered: `<Name>` — Promote to Cast"** chip inside the Chat Scene drawer.

---

## 5. Verification Plan
- Backend lint (`ruff check .`), contract tests (`test_rag_overseer_contract.py`, `test_timeline_state_contract.py`, `test_api_docs_contract.py`), plus new unit tests for:
  - Decoupled Scene-Transition Narrator trigger & 3-turn cooldown
  - Emergent `LorebookEntry` auto-embedding & `discovered_npcs` tracking + `POST /api/v2/worlds/{world_id}/npcs/promote`
- Frontend `bun run lint && bun run build` + `ChatInputContainer.test.jsx` / `Worlds.test.jsx`.
- Rebuild containers and verify the new **Visual Novel Stage Chat UI** live in Chromium on `https://comfy.lan.thenaha.my.id/chat/417e655e-5904-4db4-90da-69679b4524c5` (0 console/page errors, slide-over drawers open/close cleanly, hover-only trace toggle works, Location backdrop + Character portrait render cleanly).
