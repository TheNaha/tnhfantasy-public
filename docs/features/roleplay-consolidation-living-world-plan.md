# Roleplay Consolidation & Living World Plan (v2)

> **North Star**: **Lean Core + Single Source of Truth**.
> Keep only subsystems that directly improve **LLM prose quality** or **visible World Hub state**. Unify Chat, Story, World Hub, and Laya around one canonical `TimelineState` schema so nothing can drift stale.

---

## Locked Design Decisions

| Area | Decision |
|---|---|
| **Complexity Budget** | Lean Core + Single Source of Truth — prune unused telemetry & micro-gates, unify Chat & Story onto one state pipeline. |
| **Prose Quality Targets** | Fix all 4 core failure modes: (1) prompt bloat & over-literalness, (2) continuity drift, (3) flat/passive world, (4) inconsistent character voice. |
| **Laya (System 1)** | Collapse from 3 stages + 16 micro-gates into **2 clean jobs**: Pre-turn Router (who speaks + presence check) and Post-turn Reflex (completion + **4 coarse Statekeeper domains** + optional NPC chime-in). |
| **World Hub Mutability** | **Active Timeline Overlay by default** (with switcher back to `Canon (Day 0)`). Base World tables remain Genesis/Canon; live timeline deltas overlay Locations, NPC whereabouts, shifted routines, relationships, and chronicle. Changes only alter Canon on explicit **Promote to Canon**. |
| **Story Beats** | Run the **exact same Statekeeper** (same 4 coarse domains) in the background on every submitted Story beat, updating the shared `TimelineCommit.state_snapshot`. |
| **World Quality & Onboarding** | Add a hard **Neutrality Gate** (zero second-person `"you/your"` or cast character names in `World` / `Location` descriptions) + **Dual-Character Splitting** (e.g. `💙Fuwawa and Mococo 🩷` → `Fuwawa` + `Mococo` with independent routines and `WorldEdge` link). |
| **Data Rollout** | Clean wipe of roleplay/World Vault tables (**preserving Gallery 100%**) and re-import all 18 unique cards from `Tavern-Cards/` through the hardened pipeline. |
| **Anti-Drift Guardrails** | Single canonical `TimelineState` module + automated contract tests pinning Chat, Story, World Hub, and Laya to it. |

---

## Phase 1 — Canonical `TimelineState` & Actor Prompt Hygiene

**Goal**: Eliminate schema drift across subsystems and directly improve LLM prose quality by making the Actor prompt cleaner, tighter, and more grounded.

### 1.1 Single Canonical `TimelineState` Schema
- **New module**: `backend_v2/services/timeline_state.py`
  - Defines the **one** normalized `state_snapshot` structure read and written by Chat, Story, Living World Ticks, World Hub, Context Builder, and Statekeeper:
    - `world_clock`: `{day, tick, time_of_day, location, chronology_log[]}`
    - `npc_whereabouts`: `{[char_name]: {location, station?, day, phase, activity?}}` (normalizes both legacy string and dict entries cleanly — fixes the `living_world_service.py` dict-unwrap bug).
    - `npc_schedule_overrides`: `{[char_name]: [{phase, location_name, activity, reason}]}` (per-timeline routine shifts without mutating Canon `Character.schedule`).
    - `location_states`: `{[location_name]: {status, summary, updated_day}}` (e.g. `"damaged"`, `"closed"`, `"crowded"`).
    - `relationship_deltas`: `{[char_name]: {affinity_delta, status, note}}`
    - `world_flags`: `[{key, value, summary, day}]` (major timeline consequences).
    - `character_states`: `{[char_name]: {mood, status, clothing, expression}}`
  - Exposes `normalize_timeline_state(raw)`, `merge_state_deltas(snapshot, deltas)`, and `resolve_world_overlay(session, world_id, state_snapshot)` — the **single** function that overlays a timeline snapshot onto base World/Location/Character/Edge rows.
  - All snapshot mutations start from `updater_service.snapshot_copy` (never shallow `dict()`).

### 1.2 Tighten the Actor Prompt (`backend_v2/services/context_builder.py` & `backend_v2/config.py`)
- **Compact `LIVE WORLD STATE` block** (strict token cap):
  - Current Time & Location (+ live `location_states` note if modified).
  - Who is **physically present** right now (from `resolve_world_presence` using normalized `npc_whereabouts` + `npc_schedule_overrides` + `Character.schedule`).
  - Last 3–5 `chronology_log` entries + active `world_flags`.
- **Anti-over-literal lore framing**:
  - Inject only top-K semantically relevant lorebook entries (strictly capped) with a concise framing note: *"Background world knowledge — weave in only when naturally relevant to the current moment; never force unrelated hobbies or trivia into dialogue."*
- **Protect Character Voice**:
  - Keep character card personality + `mes_example` dialogue intact and high-priority so system boilerplate never crowds out the character's voice.

---

## Phase 2 — Laya (System 1) Consolidation & Shared Statekeeper

**Goal**: Make Laya's role unmistakable, cut wasted LLM calls/telemetry, and wire **both** Chat turns and Story beats into the exact same Statekeeper.

### 2.1 Collapse Laya into 2 Clean Jobs
- **Files**: `backend_v2/services/chat_pipeline.py`, `backend_v2/services/pipeline_stages.py`, `backend_v2/services/decision_service.py`, `backend_v2/config.py`.
- **Job 1 — Pre-turn Router (`triage`)**:
  - Decides **who speaks** (active character, present NPC, or Narrator) + situational variant.
  - Removes dead/unused telemetry fields (unused pacing/tension/fate scoring that were never injected into Actor).
- **Job 2 — Post-turn Reflex (`audit_and_chain`)**:
  - Evaluates completion (triggers continuation if cut off).
  - Replaces the 16 micro-gates with **4 coarse Statekeeper domains**:
    1. `scene_and_time` (location change, `world_clock` shift, `location_states`)
    2. `characters` (mood/expression/status, `npc_whereabouts`, `npc_schedule_overrides`, `relationship_deltas`)
    3. `world_and_memory` (`world_flags`, `chronology_log`, new lore/facts)
    4. `illustrate` (whether the beat warrants a scene illustration)
  - Decides whether another present NPC should chime in (`chain`) or yield to the user.

### 2.2 Shared Statekeeper for Chat & Story
- **Files**: `backend_v2/services/updater_service.py`, `backend_v2/api/routes/world_vault/stories.py`.
- Update `updater_service.py` to accept the 4 coarse domains and emit normalized `TimelineState` deltas (including `npc_whereabouts`, `npc_schedule_overrides`, `location_states`, `world_flags`).
- Wire `stories.py` beat commit to enqueue the **same** Statekeeper extraction asynchronously against the beat prose, merging deltas into `story.state_snapshot` and the sealed `TimelineCommit.state_snapshot`.
- Update **Promote to Canon** (`POST /api/v2/timelines/{timeline_id}/promote-to-canon` in `timelines.py`) so it can also promote `npc_schedule_overrides` (to `Character.schedule`) and `location_states` (as canon notes) when requested.
- Update `/llm-studio` (`frontend_v2/src/pages/LLMStudio.jsx`) pipeline diagram & labels so Laya's 2-job architecture is reflected cleanly.

---

## Phase 3 — World Hub Active Timeline Overlay

**Goal**: When you open a World Hub after chatting or writing a Story, you immediately see a **living, mutated world** — while still being able to switch to `Canon (Day 0)` or rewind any decision.

### 3.1 Backend Overlay API
- **File**: `backend_v2/api/routes/world_vault/worlds.py`
- Extend `GET /api/v2/worlds/{world_id}/hub` with an optional `?timeline_id=<id|latest|canon>` query param (defaulting to `latest` active timeline if one exists, else `canon`).
- Uses `timeline_state.resolve_world_overlay()` to return:
  - `active_view`: `{mode: "timeline" | "canon", timeline_id, timeline_name, head_commit_seq, world_clock}`
  - `available_timelines`: lightweight list for the switcher
  - Overlaid `locations` (with live `present_characters` and `live_status` badge)
  - Overlaid `characters` (with live `current_location`, `current_activity`, `mood`, `effective_schedule` highlighting timeline-modified routine slots, and `relationship_delta`)
  - `world_flags` & recent `chronology_log`
- Regenerate `docs/api.md`.

### 3.2 Frontend World Hub Timeline Switcher
- **Files**: `frontend_v2/src/pages/WorldHub.jsx`, `frontend_v2/src/components/world/WorldHubPanels.jsx`, `frontend_v2/src/pages/Worlds.jsx`
- Add a compact **Timeline View Switcher** bar in the `WorldHub` header (`Active: <Timeline Name> · Day X, Phase` vs `Canon (Day 0)`), with quick actions to **Resume Chat / Story**, **Rewind**, or **Promote to Canon**.
- Display live badges on Locations (who's there right now + live status), Characters (current whereabouts + "Routine shifted" indicator), and a compact **Recent World Consequences** strip (`world_flags` + `chronology_log`).

---

## Phase 4 — Onboarding Hardening (Neutrality Gate + Dual-Character Split) & Clean Re-import

**Goal**: Make every newly imported World structurally spotless so no personal location text or fused duo characters ever enter the DB.

### 4.1 Hard Neutrality Gate
- **Files**: `backend_v2/services/world_onboarding_service.py`, `backend_v2/config.py`
- Add `_find_neutrality_violations(text, character_names)` checking for:
  - Second-person pronouns (`\byou\b`, `\byour\b`, `\byours\b`, `\byourself\b`)
  - Any cast character's first/full name appearing in a `World` or `Location` description
- Run this gate after blueprint generation and location detail enrichment. Any failing `World` or `Location` automatically triggers a focused **plain-text neutral rewrite** (no fragile JSON requirement, up to 2 attempts) with a deterministic fallback if still failing.

### 4.2 Dual-Character Card Splitting
- **File**: `backend_v2/services/world_onboarding_service.py`
- Detect multi-person cards via name heuristics (`and`, `&`, `/`, `twins`, `sisters`, `duo`, plus emoji stripping like `💙`/`🩷`) confirmed by the LLM blueprint.
- When a duo/group card is detected (e.g. `💙Fuwawa and Mococo 🩷`), create **individual `Character` rows** (`Fuwawa Abyssgard`, `Mococo Abyssgard`) with distinct personalities, visual prompts, and independent `Character.schedule` entries, link them via `WorldEdge` (`twin_sister` / `partner`), and attach **all split characters** to the opening scenarios' cast.

### 4.3 Clean Wipe & Re-import of `Tavern-Cards/`
- Verify fresh Postgres backup exists (`data/backups/`).
- Surgically wipe **only** World Vault / roleplay tables (**0 Gallery assets or sessions touched**).
- Batch-import all 18 unique cards from `Tavern-Cards/` through the hardened pipeline.
- Run a post-import DB audit verifying:
  - `0` locations failing the Neutrality Gate
  - `Fuwawa` and `Mococo` exist as **2 separate characters** in `Abyssgard Neighborhood`
  - Every character has a valid schedule, every scenario has location/time/cast/Turn-0 snapshot, 100% lorebook embeddings populated.

---

## Phase 5 — Verification & Anti-Drift Contract Tests

- **New contract test**: `backend_v2/tests/test_timeline_state_contract.py`
  - Pins `TimelineState` schema normalization (including dict vs string `npc_whereabouts`), `merge_state_deltas`, `resolve_world_overlay`, `living_world_service.resolve_world_presence` with `npc_schedule_overrides`, Neutrality Gate violation detection, Dual-Character splitting, and Laya 4-domain gating.
- Run `cd backend_v2 && ruff check .` and targeted `pytest` suites inside `tnhfantasy-backend`.
- Run `bun run lint`, `bun run build`, and targeted `vitest` in `frontend_v2/`.
- Rebuild `backend_v2` and `frontend_v2` containers and verify live on `https://comfy.lan.thenaha.my.id` via Playwright (`/worlds`, `/worlds/:id` Active Timeline Switcher, `/llm-studio`, and `Abyssgard Neighborhood` split characters).
