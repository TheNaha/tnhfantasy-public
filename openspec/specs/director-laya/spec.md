# director-laya Specification

## Purpose

Defines the behavior contract for the System 1 Director: its stored ordered decision pipeline, the 13-question decision rubric, fate and skill checks, agent/variant routing, image trigger threshold, engine stamps, and frontend engine classification. (Rewritten 2026-12-09: the pipeline replaced the original four-tier cascade — see `docs/backend.md` → "The Director runs a stored, ordered pipeline and fails closed".)

## Requirements

### Requirement: Stored ordered decision pipeline

The Director SHALL evaluate decisions by walking a **stored, ordered pipeline** (`GET`/`PUT /llm/decision-pipeline`): up to 12 steps, each one of six kinds (`remote_laya`, `modal_laya`, `beam_laya`, `local_laya`, `generative_json`, `remote_decisions`), under an overall deadline, with the exhaustion policy (`on_exhausted: fail | heuristic`) as data. Under `"fail"` the Director **fails closed** (`ServiceUnavailableError`) rather than degrading; the deterministic keyword heuristic runs only as the pipeline's configured exhaustion policy. Each step stamps `engine_used` (`heuristic` for the keyword step).

#### Scenario: Pipeline walks in order

- **WHEN** an early step returns a usable decision
- **THEN** the Director uses it, stamps `engine_used` with that step's provider, and does not run later steps

#### Scenario: Exhaustion fails closed

- **WHEN** every step fails/times out and `on_exhausted` is `"fail"`
- **THEN** the Director raises `ServiceUnavailableError` and no turn proceeds on a guessed decision

#### Scenario: Exhaustion may fall to the heuristic only when configured

- **WHEN** every step fails/times out and `on_exhausted` is `"heuristic"`
- **THEN** the Director returns the deterministic heuristic decision (stamped `engine_used="heuristic"`) so the turn proceeds

### Requirement: 13-question decision rubric

Each Director decision SHALL answer all 13 typed questions: next_speaker, continue_chain, pacing_directive, scene_tension, pacing_speed, emotional_tone, trigger_image, and 5 Statekeeper gates.

#### Scenario: All 13 questions answered

- **WHEN** the Director evaluates a turn
- **THEN** the result contains keys for next_speaker, continue_chain, pacing_directive, scene_tension, pacing_speed, emotional_tone, trigger_image, gate_character_mood, gate_scene_tone, gate_relationship_dynamic, gate_character_outfit, gate_current_activity, gate_physical_condition

#### Scenario: Speaker options adapt to scene

- **WHEN** a secondary character is present in the scene
- **THEN** `next_speaker` options include `secondary_character`; otherwise it does not

### Requirement: Fate and skill anti-godmoding check

Triage SHALL execute a Fate & Skill anti-godmoding check before routing, and Laya-picked matched skills SHALL gate into the fate check.

#### Scenario: Fate check runs at triage

- **WHEN** a roleplay turn is being routed
- **THEN** the fate check evaluates character skills against the action before deciding next speaker

### Requirement: Agent and variant routing

The Director SHALL route to an agent (Character, Narrator, or Custom Agent) and resolve an AgentPromptVariant via `variant:<slug>` when one is active for that agent.

#### Scenario: Variant resolution

- **WHEN** an AgentPromptVariant is active for the routed agent
- **THEN** the variant's prompt and samplers override the defaults for that generation

### Requirement: Image trigger threshold

The Director SHALL set `trigger_image` as a probability 0.0–1.0; illustration fires when it crosses the configured threshold (0.65).

#### Scenario: Image trigger at threshold

- **WHEN** `trigger_image` is at or above IMAGE_TRIGGER_THRESHOLD
- **THEN** the Illustrator stage formulates a ComfyUI visual prompt for the scene

### Requirement: Engine stamps and frontend classification

Every Director decision SHALL carry `engine_used` with a provider id after a colon (e.g. `remote_agent:modal`). The frontend SHALL classify stamps into `live`, `reduced`, `heuristic`, or `off` levels and color panels accordingly.

#### Scenario: Frontend colors engine health

- **WHEN** a decision carries `engine_used: remote_agent:modal`
- **THEN** the decision panel shows a `live` level chip (emerald tone)

#### Scenario: Fallback shows reduced level

- **WHEN** a decision comes from the deterministic heuristic tier
- **THEN** the decision panel shows a `heuristic` level chip (amber tone)
