# Living World & Roleplay System Overhaul Plan

**Date:** 2026-12-12  
**Status:** Approved for execution  
**Scope:** Backend Living World & Enrichment, Frontend World-First Consolidation, Safe Roleplay DB Reset & Batch Re-import of `Tavern-Cards/` (18 unique cards, skipping `pretrim_isekai__a_world_that_cannot_contain_your_power.png`).

---

## 1. Agreed Architectural Decisions

1. **One Card = One Living World**:
   - Every SillyTavern card becomes a cohesive miniature World (`World` + `Locations` + `Characters` + `Personas` + `Scenarios` + `Lorebooks` + `Timelines` + `WorldEdges`), unified under `/worlds` and `/worlds/:worldId` (`WorldHub`).
2. **Per-Timeline Universes + "Promote to Canon"**:
   - Each Chat/Story timeline carries its own consequences (`TimelineCommit.snapshot_after`), keeping the base World clean for fresh starts.
   - An explicit **Promote to Canon** action (`POST /api/v2/timelines/{timeline_id}/promote-to-canon`) merges a timeline's current state (world clock defaults, character locations/moods, discovered lore/relationships) back into the base World when desired.
3. **Enforced Custom Calendars + Automatic Forward Tick**:
   - Every World & Scenario enforces a valid custom calendar (`World.calendar`), start date/phase/tick, and location (pre-filled for 1-click launch, overridable in Customize).
   - Every chat turn and story beat advances the timeline clock: Statekeeper deltas apply when significant (`gate_world_clock`), and a small automatic baseline tick (+5–10 minutes) advances the clock on normal dialogue/beat turns so time visibly moves forward.
4. **Two Scenario Types & 1-Click Chat ↔ Story Relay**:
   - **First Scenarios (`opening`)**: Playable entry bundles (title, premise, opening message, cast, location, start day/phase/tick, lorebooks, suggested persona, Turn-0 snapshot).
   - **Transfer / Timeline Scenarios (`transfer`)**: Snapshot/handoff points on a `TimelineCommit`.
   - In-workspace **Continue in Story** (from Chat) and **Continue in Chat** (from Story) buttons mint a `transfer` Scenario at the current commit and launch the target mode as a linked child lane on the World Timeline Graph carrying the full state snapshot, clock, location, cast, and handoff summary.
5. **Two Rewind Modes (Parallel Universes)**:
   - On any commit: **Clean Parallel Fork** (rewinds `head_commit_id` and preserves the abandoned future as a separate lane on the World Timeline Graph) or **Time Loop Rewind** (persona retains erased-future memories while NPCs have zero memory of the prior loop).
6. **Non-Living Characters (`presence_kind`)**:
   - `Character.presence_kind` (`person` | `entity` | `place`): persons follow daily location schedules; entities (AI terminal, genie, artifact) anchor to a location or stay accessible without fake human schedules; places/systems act as ambient World GMs across all locations.
7. **Hard Page Consolidation into `Worlds` / `WorldHub`**:
   - Remove the 6 redundant standalone vault pages (`Characters`, `Locations`, `Scenarios`, `Lorebooks`, `WorldMap`, `RelationshipGraph`) and redirect their routes into `/worlds` / `WorldHub`.
   - Ensure `WorldHub` supports full inline management (Cast, Locations/Atlas, Scenarios, Lorebooks, Relationships, Timelines, Calendar). Keep `Personas`, `Voices`, `WorldArchitect`, and `LLMStudio`.

---

## 2. Implementation Phases

### Phase 1: Backend Core — Automatic Clock Tick & Promote to Canon
- **Automatic Baseline Clock Tick**:
  - In `services/timeline_service.py` / `services/job_processing.py` (chat turns) and `api/routes/world_vault/stories.py` (story beats): advance `world_clock` by a small monotonic baseline (e.g. +5 ticks for a chat turn, +15 ticks for a story beat) whenever a turn/beat seals without an explicit larger Statekeeper jump, updating `clock_day`, `clock_tick`, `clock_phase` on the `TimelineCommit` and `state_snapshot`.
- **Promote to Canon Endpoint**:
  - Add `POST /api/v2/timelines/{timeline_id}/promote-to-canon` in `api/routes/world_vault/timelines.py`.
  - Updates the World's default starting state / primary scenario snapshot / character default locations & summaries from the timeline's head commit snapshot, and returns a summary of promoted changes.
- **Regenerate API Docs**:
  - Update `docs/api.md` via `scripts/generate_api_docs.py` after route changes.

### Phase 2: SillyTavern Card Enrichment Upgrades (`world_onboarding_service.py`)
1. **Clean Display Names**: Strip SillyTavern creator prefixes like `(Premium-friendly)` / `(Free-friendly)` from `Character.name` into `tags` / `creator_notes`.
2. **LLM-Enriched Scenarios**: Enrich `first_mes` + `alternate_greetings` with clean evocative titles, 2-sentence premises, inferred per-greeting location & time of day, and only the characters present in that greeting (capped to reasonable batch size with safe fallback).
3. **Alternate Greeting Turn-0 Snapshots**: Seed `initial_state_snapshot` for every `opening` Scenario (not just `variant_index == 0`) with its own `world_clock` (day, tick, phase, location).
4. **Lorebook Classification & Embeddings on Commit**:
   - Classify lorebook entries so hobbies/trivia/side-facts are strictly triggered (`always_on=False`) while core world rules remain `always_on=True`.
   - Compute and store pgvector embeddings for committed `LorebookEntry` rows during `commit_world_blueprint` (best-effort, non-blocking if embedding model unavailable) so RAG works immediately on Turn 1.
5. **Secondary NPC Promotion**: Auto-promote named secondary NPCs on multi-character cards (with `presence_kind`, daily `schedule` for `person`, and `WorldEdge` relationship links to the primary character).

### Phase 3: Frontend — Chat ↔ Story Relay, Promote to Canon & WorldHub Consolidation
1. **1-Click Chat ↔ Story Relay**:
   - In `ChatWorkspace.jsx` / `ChatWorkspaceHeader.jsx`: add **Continue in Story** action that calls the timeline transfer endpoint to mint a `transfer` Scenario and launch Story Mode at the current commit.
   - In `StorySandbox.jsx`: add **Continue in Chat** action that mints a `transfer` Scenario and launches Chat Mode at the current commit.
   - In `WorldTimelineGraph.jsx` / `WorldHub.jsx`: add **Promote to Canon** button on timeline lanes.
2. **Hard-Remove Standalone Vault Pages**:
   - Remove standalone page files: `Characters.jsx`, `Locations.jsx`, `Scenarios.jsx`, `Lorebooks.jsx`, `WorldMap.jsx`, `RelationshipGraph.jsx` (and their standalone tests; keep any shared modal components like `CharacterModal` extracted cleanly for `ChatWorkspace` / `WorldHub`).
   - Redirect `/characters`, `/locations`, `/scenarios`, `/lorebooks`, `/world-map`, `/world-graph` in `App.jsx` to `/worlds` (or `/worlds/:worldId` when `worldId` is present).
   - Clean up `constants/navigation.js`, `Worlds.jsx` (`WorldDashboardModal` links point to `WorldHub` tabs), and `RoleplayWorkspace.jsx`.

### Phase 4: Safe Roleplay DB Wipe & Batch Re-import of `Tavern-Cards/`
1. **Backup**: Run `pg_dump` of `tnhfantasy-db` to `/home/thenaha/containers/stacks/comfyui/data/backups/pre_overhaul_backup.sql`.
2. **Surgical Wipe (Gallery Preserved 100%)**:
   - Truncate/delete ONLY roleplay/World Vault tables: `messages`, `director_traces`, `chats`, `story_beats`, `story_chapter_revisions`, `story_chapters`, `stories`, `timeline_commits`, `timelines`, `scenarios`, `character_memories`, `lorebook_entries`, `lorebooks`, `world_edges`, `graph_layouts`, `locations`, `characters`, `personas`, `worlds`.
   - Null `collections.character_id` (and delete only empty auto-generated `"'s Gallery"` collections) — **never touch** `assets`, `sessions`, `session_assets`, `asset_loras`, `asset_tags`, `collection_images`, `prompts`, or `jobs`.
3. **Batch Re-import**:
   - Run a one-off import script inside `tnhfantasy-backend` over all 18 unique PNG cards in `Tavern-Cards/` (skipping `pretrim_isekai__a_world_that_cannot_contain_your_power.png`), running full LLM enrichment + commit for each card.

### Phase 5: Verification
- Backend: `ruff check .`, targeted `pytest` suites (including `test_roleplay_overhaul_backend.py`, `test_rag_pipeline.py`, `test_api_docs_contract.py`).
- Frontend: `bun run lint`, `bun run test`, `bun run build`.
- Rebuild & restart `backend_v2` and `frontend_v2` containers.
- Live Playwright inspection on `https://comfy.lan.thenaha.my.id/worlds`, a freshly imported `WorldHub`, `WorldDashboardModal`, and `EnterWorldModal`.
