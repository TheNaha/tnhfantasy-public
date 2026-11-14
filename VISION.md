# TNHFantasy Vision Document

TNHFantasy has evolved from a simple ComfyUI image generator wrapper into a **Comprehensive AI Fantasy Engine**. It integrates three core pillars:
1. **Image Generation**: Using serverless providers (Modal, Beam) wrapped around ComfyUI.
2. **Roleplay Chatbots**: Stateful, SillyTavern-style character chats with autonomous agentic workflows.
3. **Story Sandbox**: An AI Dungeon-style interactive document editor for crafting stories.

## Massive Future Frontiers

We are building towards these massive future frontiers. Status is what the code
does today, not what the page promises:

1. **Autobiographical Memory (RAG)** — **shipped, in use**: `services/rag_pipeline.py`
   + `embedding_service.py` over `character_memories` and lorebook embeddings;
   toggled by `ai.ragEnabled`.
2. **Visual Novel / Comic Compiler** — **shipped as export**: `services/comic_exporter.py`
   and the story chapter illustration routes produce a webtoon/comic export.
3. **Relationship Graph UI** — **shipped**: `frontend_v2/src/pages/RelationshipGraph.jsx`
   drawn from `world_edges`.
4. **Agentic Idle Simulation** — **shipped, opt-in**: `services/agent_simulation.py`,
   registered only when `COMFY_IDLE_SIM_ENABLED` is set.
5. **Video / Animation** — **partially shipped**: `core/animatediff_builder.py` +
   `build_video_job_workflow` render an AnimateDiff graph, exposed as
   `POST /api/v2/characters/{character_id}/avatar/animate` (animated character
   avatars). There is no general video surface in the generator UI.
