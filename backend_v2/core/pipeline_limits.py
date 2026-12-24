"""Single source of truth for the roleplay chat pipeline's numbers.

Every limit the 6-stage pipeline enforces lived in more than one place: the
manifest served to the LLM Studio UI (`services/chat_pipeline.py`), the entity
column defaults (`core/entities.py`), the decision schema's thresholds
(`services/decision_schema.py`), and hardcoded literals in the executor
(`services/job_processing.py`). Nothing tied them together, so the UI could
quote a number the code did not use — and the "4 turns" in the manifest, the
"4" in the `Chat.max_autonomous_turns` default, and the hardcoded
`continuation_count < 4` were three copies of one fact that had to be changed
together by hand.

This module is deliberately a leaf: it imports nothing, so `core/entities.py`
can import it without creating a cycle, and so anything can import it.

The manifest imports from here, and so does the code. `GET /llm/pipeline`
therefore cannot report a limit the pipeline does not enforce.
"""

from __future__ import annotations

# The autonomous multi-turn CAP: how many turns one interaction may chain
# before control returns to the user, when a chat opts in. It is NOT the
# column default — `Chat.max_autonomous_turns` defaults to 0 (1:1
# user/character turns; multi-turn autoplay is opt-in per chat, see
# docs/features/roleplay-caching-ux-hardening-plan.md). The manifest exports
# this cap; the drift tests pin cap, manifest and column default as three
# separate facts. `Story` has no such column: a story continues inside its
# own chapters and has no Director turn budget of its own.
MAX_AUTONOMOUS_TURNS = 4

# How many generation ATTEMPTS one turn may make when the reply keeps
# coming back truncated.
#
# A truncated reply is continued, and a continuation is NOT a turn — it
# finishes a turn that was cut off, it does not start a new one. The budget
# counts attempts: the original plus its continuations.
#
# The constant used to be `MAX_CONTINUATIONS = 4` and the check was
# `continuation_count < 4`, which is 1 original + 4 continuations = 5
# attempts. The number 4 was read as "four continuations" by the code and as
# "four attempts" by everyone reading the manifest, and the manifest said
# "max_continuations: 4" — so the UI said "4 repeats" and the code did 4
# repeats on top of a first attempt. The name now says what it counts.
MAX_CONTINUATION_ATTEMPTS = 4

# How many images one exchange may spend when the chat/story sets no limit.
MAX_AGENTIC_IMAGES = 2

# Output-token ceiling for one Act (actor) generation. The manifest used to
# quote `1200` while `build_llm_workflow` applied the role sampler's 2048, so
# the number the LLM Studio showed was not the number sent to the provider.
# It is a DEFAULT, not an override: a chat/story sampler still wins.
MAX_ACT_OUTPUT_TOKENS = 2048

# Upper bound for the per-entity overrides the API accepts for the agentic
# budgets (`Chat`/`Story.max_agentic_depth`, `.max_agentic_images`).
# Those columns are plain nullable `int`s, so
# without a bound at the edge one PATCH could raise a chat's paid-inference
# ceiling to any number and every later turn would honour it. 10 is the widest
# the UI sliders offer, so no reachable value is rejected.
MAX_AGENTIC_OVERRIDE = 10

# Probability above which a Statekeeper gate is considered to have fired, and
# therefore which fields the Updater is allowed to write.
UPDATER_GATE_THRESHOLD = 0.55

# Probability above which the Auditor asks for a scene illustration.
IMAGE_TRIGGER_THRESHOLD = 0.65

# Minimum `continue_chain_probability` for an autonomous turn to happen, per
# `Chat.director_autonomy_level`. "strict" disables chaining outright.
AUTONOMY_CHAIN_THRESHOLDS: dict[str, float] = {
    "strict": 1.0,
    "balanced": 0.65,
    "cinematic": 0.50,
}

# Narrative modes the Director accepts. "steered" is the default routing;
# "wild" lets the Director chain autonomously; "manual" waits for the user.
# The header select and the pipeline both read this vocabulary.
DIRECTOR_MODES = ("steered", "wild", "manual")

# Wall-clock budget for one Director decision (triage, audit, or chaining).
DIRECTOR_TIMEOUT_SECONDS = 15.0

# Wall-clock budget for the synchronous Director triage that runs inside the
# send request, before the reply job exists. The local-Laya tier runs on a
# worker thread that cannot be cancelled, so this bounds how long the request
# waits for it, not how long the thread keeps evaluating after the wait ends.
# Kept tight (4s) so a slow CPU fallback never stalls every turn send by 20s+.
TRIAGE_TIMEOUT_SECONDS = 4.0

# How long an active job may go without ANY write (progress frame, status
# change) before the reaper declares it stalled. `updated_at` is bumped by
# every repository write, so a provider that goes silent on an open socket
# freezes it while `started_at` age is still far under the task timeout.
JOB_INACTIVITY_TIMEOUT_SECONDS = 600

# Wall-clock budget for one provider status card. A single hung runtime
# probe must degrade to the fallback card, not freeze the providers list.
PROVIDER_STATUS_TIMEOUT_SECONDS = 10.0

# How much scene authoring one chat may spend, in the cost units of
# `core.scene_graph.scene_spec_cost` — one unit is a 1024x1024 image at 20
# steps. A chat's own `scene_graph_budget` overrides this.
#
# It is not a price; it is a ceiling on how much a single scene may ask of
# the GPU, so one chat cannot author an unbounded number of large,
# many-step images.
DEFAULT_SCENE_GRAPH_BUDGET = 4.0

# --- World Architect / structured-LLM fan-out (audit A-2/A-5, 2026-12-14) ---
# The architect's deep-lore and reroll passes gather one LLM call per domain /
# character / location concurrently. Uncapped, a 20-character world fired 50+
# simultaneous paid calls sharing one sync Session. One semaphore at the
# _run_llm_completion choke point caps paid-call concurrency process-wide;
# the per-task session reads inside the call then interleave at most 3-wide
# (and only at await points, never mid-flush).
STRUCTURED_LLM_CONCURRENCY = 5

# One utility decision shared across all ambiguous developments in the same interval.
WORLD_DECISION_TOKENS = 1600
WORLD_DECISION_TIMEOUT_SECONDS = 15.0
WORLD_DECISION_MAX_OPERATIONS = 8
STRUCTURED_LLM_TIMEOUT_SECONDS = 180.0
STRUCTURED_LLM_REPAIR_TIMEOUT_SECONDS = 240.0
STRUCTURED_LLM_MAX_REPAIRS = 1
FIELD_TEXT_TIMEOUT_SECONDS = 120.0

# --- Episodic compression (audit A-5) ---
EPISODIC_COMPRESS_MIN_TURNS = 12
EPISODIC_COMPRESS_KEEP_RECENT = 10

# --- RAG hybrid retrieval caps (audit A-5) ---
RAG_VECTOR_CANDIDATES = 20
RAG_KEYWORD_CANDIDATES = 15
RAG_RRF_TOP = 12
RAG_EPISODE_TOP = 10
