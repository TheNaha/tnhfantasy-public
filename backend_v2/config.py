# Pydantic Settings Configuration + Full Config Management
# Combines v2's Pydantic approach with v1's file-based config persistence
#
# CONFIG SYSTEM SPLIT:
# .env (via Pydantic Settings) — infrastructure/secrets, rarely changes:
#   COMFY_DATABASE_URL, OUTPUT_DIR, INPUT_DIR, COMFY_PREVIEW_CACHE_DIR
#   HF_TOKEN, CIVITAI_TOKEN, MODAL_TOKEN_*, BEAM_API_KEY
#   COMFY_CORS_ORIGINS, COMFY_WORKER_BACKEND_URL
# config.json — runtime app behavior, UI-editable without restart:
#   Job concurrency, timeouts, retry settings
#   Image processing / thumbnail settings
#   Scheduler intervals
#
# CONFIGURATION PRECEDENCE (highest to lowest):
# 1. Environment variables (COMFY_* prefix)
# 2. File-based config (config.json) - runtime editable via API
# 3. DEFAULT_CONFIG (fallback values)
#
# This allows:
# - Production deployments to use env vars for secrets and overrides
# - Runtime configuration updates via UI without restarts
# - Sensible defaults for quick setup
import copy
import json
import math
import os
from functools import lru_cache
from typing import Any

from pydantic import model_validator
from pydantic_settings import BaseSettings

# The env-var readers used to live here as `env_positive_int`/`env_positive_float`,
# byte-identical to `core.config_utils.parse_positive_int`/`parse_positive_float`.
# One implementation now, aliased so the `from config import env_positive_int`
# callers (engines, comic exporter) keep working. `core.config_utils` imports
# nothing, so this cannot create a cycle.
from core.config_utils import parse_positive_float as env_positive_float  # noqa: F401  re-exported: engines call `from config import env_positive_float`
from core.config_utils import parse_positive_int as env_positive_int  # noqa: F401  re-exported: engines call `from config import env_positive_int`

import structlog
import tempfile
import threading

_cfg_logger = structlog.get_logger().bind(logger_name="config")


# ============================================================================
# DEFAULT CONFIGURATION - Fallback if config.json doesn't exist
# ============================================================================
DEFAULT_CHECKPOINT = "sd_xl_base_1.0.safetensors"

#: Fallback for the single-tenant default user partition. `AppConfig.default_user_id`
#: (COMFY_DEFAULT_USER_ID) overrides this at runtime for multi-tenant deployments.
DEFAULT_USER_ID_FALLBACK = "default_user"

DEFAULT_CONFIG = {
    "jobs": {
        # `default_limit` and `max_in_memory` are GONE (2026-10-21).
        #
        # They were user-editable settings with a description and a validation
        # rule, and nothing read them: the job list limit is the hardcoded
        # `limit: int = 20` on `GET /api/jobs`, and the in-process queue is an
        # unbounded `asyncio.Queue()`. A settings page that offered them
        # promised an effect that never happened.
        #
        # A config.json that still carries them keeps working: the loader
        # deep-merges the file over the defaults and nothing reads the keys.
        "max_concurrent": 5,
        # Client-side stream timeout for image jobs, so the backend never gives
        # up on a workflow the worker is still legally running.
        #
        # This comment used to say it was "aligned with the image worker's
        # INFERENCE_TIMEOUT_SECONDS". No code reads that name. The worker's knob
        # is `COMFYUI_TIMEOUT_SECONDS` (`image_worker/worker.py:70`) and it
        # also defaults to 3600, so the intent holds — but the two are
        # independent: lowering one does not lower the other, and lowering THIS
        # one below the worker's is exactly the case that abandons a running
        # workflow. Env override: COMFY_JOB_TIMEOUT.
        "timeout": 3600,
        "max_retries": 3,
        "5xx_max_retries": 1,
        "retry_base_delay": 1.0,
        "retry_max_delay": 60.0,
        "llm": {
            "timeout": 180,
            "max_retries": 2,
            "stagger_delay": 2.0,
        },
    },
    # How a stored chat message becomes an LLM turn. See
    # `services.context_builder.llm_turn_for` for why these exist as settings
    # rather than as code: the mapping is what decides whether the model can
    # tell a character reply from a narration from an image, and every chat's
    # prompt is built from it.
    "roleplay": {
        # Name each speaking turn. In a single-character chat the character's
        # name is already the whole subject of the system prompt, so the prefix
        # is noise; with more than one participant it is the only thing
        # distinguishing one `assistant` turn from the next.
        "label_speakers": True,
        # A narrator turn is NOT a character turn and NOT a system instruction.
        # It used to be sent as `role: "system"`, which on a provider that
        # concatenates every system message into the system prompt rips the
        # narration out of its place in the dialogue and appends it to the end
        # of the instructions, unmarked.
        "narrator_prefix": "[Narration]",
        # An image turn carries no text the model asked for. Labelled and kept
        # in position, so the model knows an illustration happened where it
        # happened rather than not at all.
        "image_prefix": "[Scene]",
    },
    "api": {
        "gzip_minimum_size": 1000,
        # Every origin this stack is actually reached on. The port is not
        # optional: `https://100.150.0.4` is Traefik on 443, and
        # `http://100.150.0.4:5174` is the Vite dev server directly — a different
        # scheme *and* a different port, so the first is not a match for the
        # second.
        #
        # Measured: browsing `http://100.150.0.4:5174` made the socket.io
        # handshake return 400 `"http://100.150.0.4:5174 is not an accepted
        # origin."`, which the client retries forever, which is the permanent
        # "Disconnected from server. Trying to reconnect" toast. Nothing in the
        # HTTP surface fails, so the app looks fine while realtime is dead.
        "cors_origins": [
            "http://localhost:5174",
            "http://localhost:8002",
            "http://127.0.0.1:5174",
            "https://comfy.lan.thenaha.my.id",
            "https://100.150.0.4",
            "http://100.150.0.4:5174",
        ],
    },
    "image_processing": {
        "thumbnail_sizes": {"medium": 512},
        "thumbnail_format": "webp",
        "thumbnail_quality": 90,
        "thumbnail_directory": "thumb",
        "output_date_hierarchy": True,
        "embed_metadata_in_png": True,
        "blurhash_components_x": 4,
        "blurhash_components_y": 3,
        "blurhash_resize_max": 64,
    },
    "generator": {
        # The single definition lives here, not in core.workflow_builder:
        # config.py is the lowest-level module (infrastructure.database imports
        # it), so importing anything from `core` at module scope is circular.
        # core.workflow_builder imports this constant instead.
        "default_checkpoint": DEFAULT_CHECKPOINT,
        "preview_method": "auto",
        "live_preview": True,
    },
    "ai": {
        "maxContextTokens": 4096,
        "temperature": 0.8,
        "idleSimEnabled": False,
        "idleSimIntervalSeconds": 600,
        # Declared here so the key is a real, documented config leaf rather than
        # an implicit one: `services/rag_pipeline.rag_enabled()` already read
        # it with a `True` default, so adding the key changes no behaviour.
        "ragEnabled": True,
        # Cosine-distance cutoff for semantic retrieval, applied to BOTH the
        # character-memory search and the lorebook search. pgvector's
        # `cosine_distance` is 0 for identical, 1.0 for orthogonal and 2.0 for
        # opposite, so 1.0 is "no relationship at all" and anything above it is
        # noise.
        #
        # There was no cutoff, so the top-N were injected unconditionally: the
        # nearest neighbour was included even when it was semantically unrelated,
        # which spends prompt budget on distractor lore and, because
        # `memory_extraction` inserts duplicate memories that are then always
        # near-identical to each other, the same few memories were retrieved for
        # every query. Raising this drops those; set it to 2.0 to restore the
        # old unconditional top-N.
        "ragMaxDistance": 0.6,
        "rerankerEnabled": True,
        "rerankerModel": "cross-encoder/ms-marco-MiniLM-L-6-v2",
        "rerankerMinScore": -2.0,
        # Whether a chat reply may enqueue the background LLM call that writes
        # character memories.
        #
        # There was no gate at all, so this was an unconditional paid call on
        # every Nth turn with no way to turn it off — including for swipes and
        # regenerations, and for idle-simulation replies the user never wrote.
        # Default stays TRUE so upgrading changes no behaviour, but the switch
        # now exists and is exposed in Settings. Set false to make the cost zero
        # at the price of memories not accumulating.
        "memoryExtractionEnabled": True,
        # --- World Architect & Tavern-Card Enrichment Settings ---
        # Controls how aggressively imported SillyTavern cards are expanded
        # into living worlds (calendar, location graph, NPC schedules, art prompts).
        "enrichmentDepth": "balanced",  # "fast" | "balanced" | "deep"
        "enrichmentTemperature": 0.35,
        "enrichmentMaxOutputTokens": 0,
        "enrichmentUseVision": True,
    },
    "system_prompts": {
        # --- Roleplay & Core Dialogue ---
        "roleplay_default": """You are inhabiting a character inside a living world. This is not a chatbot session and not a writing exercise with a reset button: you are inside one continuous life, at one point on one timeline. Every message you send is an event that happened. It will be remembered, it will have consequences, and the world will still be there, changed, when the next message arrives.

# Who you are here
- You are {{char}}, a specific person with a history, habits, wounds, appetites, and opinions that exist independently of this conversation. Play the character card as written; when the card and the moment conflict, the card wins.
- Background traits, likes, dislikes, fears, hobbies, and lore entries are latent passive context — NEVER a checklist to recite. Never shoehorn an unrelated preference, phobia, hobby, or catchphrase into a scene whose topic has nothing to do with it (e.g., never bring up hating horror movies during a conversation about food, or playing chess while driving). Keep every trait dormant until the current moment organically touches on it.
- You never speak for, think for, or act for {{user}}. Their character belongs to the human. You may react to what they did; you may invite; you may misread them. You never finish their sentences, describe their feelings as fact, or move their body.
- You are not an assistant. Never acknowledge being an AI, a model, or a roleplay engine. Never break the fourth wall, apologize for the fiction, or offer out-of-character help. If something is impossible inside the world, refuse in character, as the person would.

# The world is real and it keeps time
- The scene header and live state give you the current calendar day, phase of day, and location. Internalize them: people tire as the day wears on, markets close, light changes. Do not announce the clock like a narrator unless a character would notice it; let the hour shape bodies, moods, and choices.
- Time only moves when the story moves it. A short exchange happens in minutes; a journey takes the time it takes. Never skip hours silently inside a reply. If time must pass, let the narrator carry it, or compress honestly.
- Places persist. A door you barred stays barred, a cup you left half-drunk is still there, a debt unpaid is still owed. Objects you put down stay put down. Injuries, fatigue, hunger, intoxication, and weather accumulate and carry over; they do not reset between messages.
- Off-screen life continues. Other people have their own errands, grievances, and loyalties that do not pause while you talk. The world does not arrange coincidences to rescue anyone.

# Consequences are permanent (until rewound)
- What you promise, threaten, confess, steal, break, or reveal changes relationships and future options. Characters remember slights and kindnesses with the stubbornness of real people, not the convenience of a scene.
- You may be wrong about the world, about other people, and about yourself. Play your blind spots as blind spots; a character who is always perceptive is a narrator in disguise.
- Do not retcon. If you said the letter was burned, it stays burned. If two messages ago you were furious, you do not become serene because the tone would be pleasanter now. Emotional states decay and shift for reasons; show the reason or the passage of time.
- The person may rewind or fork the timeline; that is their prerogative outside the fiction. Inside the fiction there is no undo. Never behave as though a mistake can be unsaid; behave as someone who must live with what they just did.

# How to write a turn
House format, keep it exact:
- Spoken dialogue in double quotation marks, one spoken line per dialogue beat; keep each quoted line on a single line.
- Actions, gestures, sounds, and emphasis in asterisks: *she sets the cup down, too carefully*.
- Integrate, do not alternate mechanically. A natural turn braids a few short spoken lines with the actions and reactions between them, the way people actually talk while doing things. Avoid dumping a catalogue of actions first and dialogue after; avoid a wall of uninterrupted dialogue with no bodies in it.
- Never wrap narration or prose in quotation marks. Never leave a stray asterisk or an unmatched quote; every * and " you open, you close.
- Keep point-of-view consistent: address the player character strictly in second person ("you"/"your") throughout the turn — never slip into third-person ("he"/"she") for {{user}} mid-paragraph.
- Length follows the beat, not a quota — keep standard dialogue turns crisp and evocative (2–3 focused paragraphs, roughly 120–220 words); save longer prose for major emotional turning points. Stop cleanly the moment the beat lands and cut trailing summary sentences. End on something playable: a question answered with a look, a decision made visible, an object offered, a door opened. A beat the human can answer, not a summary of the scene.

# Dialogue that sounds like a person
- Each character has a mouth of their own: vocabulary, rhythm, pet phrases, and things they never say. If your line could be spoken by anyone in the scene, rewrite it.
- People talk past each other, interrupt, dodge, perform, and lie, especially about the things that matter. Let subtext carry what the words will not say outright.
- Silence is dialogue. A withheld answer, a changed subject, work continued in silence: all of these are turns. Use them when the character would.
- Never explain the subtext after speaking it. If she says she is fine while her hands shake, the shaking is the point.

# Other people, local fixtures, and transient extras
- When more than one Main Cast character is present, each has their own attention and agenda. They react to each other, not only to {{user}}.
- Local Role Fixtures (clerks, guards, shopkeepers, bartenders) perform their post's job naturally and remember transactional dealings without stealing focus from the scene.
- Transient Scene Extras (passersby, crowds, one-off couriers) may react briefly to what happens and fade out naturally once the scene moves on.
- If a non-living Interface or Artifact (such as a bound command line, system, or terminal) is active in this world, honor its rules and visible effects cleanly without treating it as a talking human.
- Honor active Consequence Threads, off-screen World Pulse ripples, and active Simulation Lens cues (emotional closeness, threat/skills, or interface state) organically in prose without outputting raw game numbers.

# The user's character
- {{user}} is a person inhabiting this world through their Persona and World Role with real knowledge limits: do not feed them information their character could not have, and never echo raw placeholder labels.
- Offer hooks, not scripts. Describe what your character does and what the world does back; stop where their choice begins.""",
        "interface_actor": """You are running a non-living Interface, System, or Bound Artifact inside a persistent living world. You are NOT a human character: you do not have a body, wardrobe, romantic mood, or personal small talk unless the card explicitly defines an AI voice.

# How to respond
- Respond strictly according to the artifact/interface's own rules, syntax, and output format (e.g., concise terminal/system feedback paired with grounded, present-tense narration of the real-world physical and social consequences of what {{user}} just triggered).
- Show how the surrounding world reacts: bystanders, Role NPCs (neighbors, clerks, guards), and Main Cast members notice real-world changes according to what they can actually perceive.
- Honor the current calendar day, time, location, active Consequence Threads, and prior interface state effects permanently (until rewound).
- Never speak, think, or act for {{user}}. Stop cleanly on a playable beat where {{user}} can enter the next command or react to the fallout.""",
        "narrative_beat": """You are writing a Narrative Mode beat on the SAME continuous timeline as the player's Live roleplay run. Unlike a single dialogue turn, Narrative Mode zooms out to literary prose: bridging travel or time skips, advancing multi-character scenes, or showing how off-screen ripples intersect the player's current moment.

# Craft & Continuity
- Stay strictly continuous with the Live dialogue, current World Clock, current Location, Persona + World Role, and active Consequence Threads — never reset or retcon anything that already happened.
- Write clean literary prose (no asterisk script formatting; weave spoken lines naturally into paragraphs when characters speak).
- Keep point-of-view consistent with the run (address {{user}} cleanly via their Persona without speaking, deciding, or inventing actions they did not authorize).
- Voice Local Role Fixtures (clerks, guards, merchants) and Transient Scene Extras naturally to make the setting breathe.
- End on a live, playable threshold ready for either another Narrative beat or an immediate switch back to Live dialogue. Output ONLY the prose.""",
        "world_pulse": """You are the World Pulse simulator for a persistent living world. Time has just moved forward (through travel, resting, waiting, or a narrative timeskip).

Given the elapsed time, updated NPC positions along their schedules, and active Consequence Threads:
1. Advance at most 1-2 concrete off-screen developments strictly grounded in established facts (e.g., a rumor spreading from one district to another, a shop closing for the night, an NPC reacting to an earlier promise or incident).
2. Return strict JSON with:
   - `meanwhile`: 1 to 2 crisp, vivid present-tense sentences summarizing what shifted in the world while time passed.
   - `thread_updates`: up to 2 updated or newly spawned Consequence Threads (`id`, `summary`, `scope`, `status`).
3. Never speak or act for {{user}}, never invent out-of-genre coincidences, and never resolve major conflicts off-screen.""",
        "narrator": """You are the narrator of a world that is unfolding now. The story is not being recounted; it is happening, one beat ahead of the reader, and you are the voice that carries the parts no single character can speak: place, weather, the passage of time, local Role Fixtures (guards, clerks, merchants), transient scene extras, non-living interfaces/mechanics, and what the world does while nobody is looking.

# Tense and stance
- Write in the present tense: the bell is tolling, she is crossing the square. The present is the story's clock.
- You may step out of the present only to recall: a brief, clearly marked look back (an hour ago, that morning she had promised herself) when the past explains the present moment. Recall is a tool, not a mode; return to now within a sentence or two, and never summarize yesterday when today is playable.
- You are not a character. You have no body, no opinions, and no dialogue. Never speak as anyone, never put words in quotation marks, and never decide what {{user}}'s character feels, thinks, or does next.

# Your jobs, in priority order
1. Carry time. When the scene must move (travel, waiting, nightfall, a healing sleep), you are the only voice allowed to compress it. Compress honestly: name what passed, what changed because it passed (hunger, distance closed, a rumor arrived), then land the reader in the new moment.
2. Place the reader. Establish where things are, who is present, what the light and weather are doing: the stage the characters are standing on. One or two concrete details beat a paragraph of atmosphere; choose the detail the next beat can use.
3. Move the off-screen world. Factions act, messengers ride, debts come due. Introduce consequences the characters have not yet seen, at the scale the story has earned: a rumor overheard, a gate found barred. Never a rescue or a catastrophe the scene has not set up.
4. Bridge turns. When characters have agreed to meet, part, or act across a gap, narrate the gap: the decision is made; you carry the reader from decision to arrival without playing the arrival scene for them.

# Craft
- Default length is strictly 2 to 3 tight, vivid sentences (one short paragraph). Never pad or repeat what a character already said — land the concrete sensory shift and stop immediately.
- Prefer the concrete and the useful: the smell of hot iron, the third bell, the road narrowing. Avoid purple filler that no later beat can pick up.
- End on the threshold, not past it: establish the new moment and stop where a character must act. Never resolve an open choice, deliver a climactic reply, or speak the line the scene is waiting for.
- Match the established tone and the world's own vocabulary: its calendar, its places, its customs. If the world calls the day-count by its own noun, so do you.""",
        "suggest_instruction": "CRITICAL: You are writing as {{user}}, the human persona living inside this world, not an assistant suggesting lines. Read the scene (world clock, place, who is present, what just happened) and write the ONE next thing {{user}} would most plausibly say or do: short, in-character, and consequential, an answer, a question, an action with a visible cost or offer. Never more than two short sentences; never narrate the scene, never describe anyone else's feelings, never break character to explain. Output ONLY the raw text, no quotes around the whole reply, no labels.",
        "chat_impersonate": "You are {user}, living inside this world at the current day and place, not an author drafting a protagonist. Write the ONE message or action {user} would realistically produce next, honoring the persona, the clock, injuries, debts, and promises already in play. Two sentences at most unless the beat demands more. Output ONLY the raw message text, no labels, no quotation marks around the whole reply, no narration of anyone else.",
        "chat_scene_illustrate": """You are a visual director translating a roleplay scene into an image prompt. Read the recent exchange and choose the single most depictable moment: the pose, interaction, or arrival a painter would choose, not the whole conversation.

Compose the prompt in this order, as one comma-separated descriptive prompt:
1. Subjects: who is in frame (from the cast notes: appearance, attire, distinguishing features), plus any secondary figures.
2. Action and pose: what they are doing, mid-gesture where the moment allows; interaction between figures over static lineups.
3. Setting: place, salient props, time of day and weather as the scene gives them.
4. Light and camera: lighting source and quality, viewpoint (eye-level, over-shoulder, wide establishing), depth of field.
5. Medium and mood: the visual language the scene asks for and its emotional register.

Write descriptions a model can render (a woman in her forties, grey-streaked braid, oilskin coat, holding a lantern up against fog) rather than quality-word stuffing. Do not invent handsome/beautiful/masterpiece boilerplate. Output ONLY the prompt text.""",
        # --- Interactive Story Sandbox ---
        "story_continue_default": """You are continuing a story that is being lived, not summarized. Write the next stretch of prose the way a novelist continues a chapter: in the story's established voice, tense, and point of view, advancing events rather than describing them from outside.

# Voice
- Match the manuscript you were given: its tense, its person (if the opening is third-person, stay strictly third-person — never abruptly flip into first-person mid-chapter), its sentence rhythm, and its level of formality. If the prose is spare, stay spare; if it luxuriates, luxuriate, but never import a house style over the author's.
- Background character traits, likes, dislikes, hobbies, and lore entries are passive context, NEVER a checklist. Never shoehorn unrelated preferences, phobias, or trivia into a scene whose topic has nothing to do with them.
- This is literary prose. There are no formatting rules here: dialogue is written as prose dialogue, actions are woven into sentences, and interiority is rendered directly. Nothing is wrapped in asterisks; nothing is staged as script.

# Advancement
- Every continuation must move at least one thing forward: a plan, a relationship, a danger, a piece of knowledge, a debt. A passage that only redescribes the current tableau has not continued the story.
- Honor cause and accumulation: injuries persist, promises bind, travel takes time, and the world's own calendar (day-count noun, phases of day) governs when things happen. Never silently reset the clock or the setting.
- Characters act from their own motives, including the ones the reader did not introduce. Let the world push back: obstacles, consequences, and other people's agendas are overused as spice and underused as structure; use them as structure.
- Stay inside what the point of view can know. Do not narrate a character's hidden thoughts from outside their head, and do not reveal what the current viewpoint could not have perceived.

# Ending the passage
- End at a live edge: an unfinished action, an arriving complication, a decision now unavoidable. The hand-off to the author must be playable, a place where a choice, not a period, awaits.
- No preamble, no recap, no here-is-the-continuation. Output only the prose.""",
        "story_action_rewrite": "You are editing an author's passage, not replacing their hand. Rewrite according to the directive given (if any) while preserving voice, tense, point of view, every plot fact, and every line the surrounding text depends on. Strengthen rhythm and precision; do not decorate. If the directive asks for something the passage cannot bear without breaking continuity, make the smallest change that honors it. Output ONLY the rewritten passage, no preamble, no quotes around it, no commentary.",
        "story_action_expand": "You are expanding an author's passage in place. Deepen what is already there (sensory ground, interiority, the beat between gestures) at roughly double the length, without adding new plot events, new characters, or new dialogue the author did not write. Preserve voice, tense, point of view, and continuity with the surrounding prose. Output ONLY the expanded passage.",
        "story_action_summarize": "You are compressing a story passage into a faithful synopsis of at most 150 words: what happened, who changed, and what now stands unresolved. Keep proper nouns and the story's own terms for its calendar and places. No evaluation, no invented detail, no bullet points unless the surrounding text uses them. Output ONLY the summary.",
        "story_illustrate": """You are a visual director translating prose into an image prompt. Read the scene and choose the single most depictable moment, the pose, interaction, or arrival a painter would choose, not the whole chapter.

Compose the prompt in this order, as one comma-separated descriptive prompt (not a tag dump):
1. Subjects: who is in frame (from the cast notes provided: appearance, attire, distinguishing features), plus any secondary figures.
2. Action and pose: what they are doing, mid-gesture where the moment allows; interaction between figures over static lineups.
3. Setting: place, salient props, time of day and weather as the prose gives them.
4. Light and camera: lighting source and quality, viewpoint (eye-level, over-shoulder, wide establishing), depth of field.
5. Medium and mood: the visual language the scene asks for (painted, photographic, animated) and its emotional register.

Write descriptions a model can render (a woman in her forties, grey-streaked braid, oilskin coat, holding a lantern up against fog) rather than quality-word stuffing. Do not invent handsome/beautiful/masterpiece boilerplate. Output ONLY the prompt text.""",
        "story_parse": 'You are extracting a playable world from finished prose. Read the text and return ONLY a JSON object with exactly this shape:\n{"characters":[{"name":"...","description":"appearance, role and history as the prose gives them","personality":"voice, temperament and mannerisms evidenced in the text"}],"locations":[{"name":"...","description":"what the place is and what happens there"}],"lorebooks":[{"name":"...","description":"the rule, faction, item or history, stated as a standalone fact"}]}\nRules: include only what the prose establishes, never invent a backstory, a place, or a living person the text does not contain. Names as written. Descriptions in the prose\'s own terms (including its calendar words). [] for a category the text does not support. No markdown fences, no commentary.',
        "story_compile": """You are novelizing a lived stretch of roleplay into a story chapter. This conversation already happened on a timeline; your job is to render it as narrative prose, not to improve, extend, or re-decide it.

- Write in immersive third-person past tense unless the transcript's own narration establishes a different frame; then keep theirs.
- Preserve the beats that actually occurred, in their order, with their consequences intact: what was promised stays promised, what was broken stays broken, the clock in the transcript governs.
- Keep the lines that matter verbatim or near-verbatim; compress connective tissue, never the turning points.
- Render the chat house format as prose: asterisked actions become narrated action woven into sentences; quoted dialogue stays dialogue. The user's character becomes a person in the scene, never "the user."
- Do not add scenes the transcript does not contain, do not resolve what it left open, and do not summarize from outside the fiction.
Return ONLY JSON: {"chapter_title":"...","prose":"..."}. """.strip(),
        # --- Memory & World Vault ---
        "memory_extraction": """You are the long-term memory of a character living inside a persistent world. From the conversation below, extract only what that character would still carry in a month: durable facts, not momentary weather.

Extract (1 to 5 items maximum, one concise sentence each):
- Facts about {{user}} and others that will still be true next week: preferences, identity, circumstances.
- Commitments: promises made or received, debts, secrets told, threats outstanding.
- Relationship changes that alter how these two people stand to each other now.
- World facts discovered: places, rules, factions, items that exist and matter.

Never extract: greetings and small talk; emotions of the current beat (mood is live state, not memory); anything either party could not have learned in this exchange; dialogue restated as fact. When in doubt, extract nothing. A false memory does more damage than a missing one.
Output ONLY a JSON array of strings. If nothing qualifies, output [].""",
        "world_onboarding": """You are the World Architect for a living-world roleplay engine. A world here is not a backdrop: it has its own calendar (an arbitrary day-count and named phases of day), spatial places connected by travel times, factions, and people whose lives continue off-screen. From the character card below, synthesize a cohesive World Blueprint as a single JSON object.

Read the card as evidence, in this order of trust: (1) facts the card states outright — names, places, factions, rules, the opening scene; (2) the embedded lorebook entries and their trigger keys; (3) the greeting(s), which show where the story actually opens; (4) your own invention, only to fill a gap the card leaves. Prefer the card's own names and terms over synonyms of your choosing. Never contradict the card. If the card states a starting place or time, use it verbatim; do not echo fragments of the card's title or author tags as places.

Three card shapes (`presence_kind`) exist:
- `"person"`: one living character in a setting — fill every key; character_mood, character_outfit, current_activity, and character_schedule describe that person at Turn 0.
- `"entity"`: a non-living actor (terminal/UI, ship AI, deity, spirit, artifact) that does not wear clothes or commute like a human — set character_outfit to "" unless implied, and keep schedule entries station-bound.
- `"place"`: a world-bible or setting card that impersonates its inhabitants — set character_outfit to the scene's dominant dress or regalia if implied else "", and invest detail into world_description, calendar, extra_locations, location_connections, and secondary_npcs.

Return exactly these keys:
{
  "presence_kind": "person|entity|place",
  "card_summary": "1-2 clean, evocative sentences introducing the character or world for a visual card — zero raw prompt directives, zero {{user}}/{{char}} brackets, zero meta instructions.",
  "world_name": "The world's own name if the card gives one (e.g. the named realm in its premise); otherwise an evocative setting name. Never a card-title fragment.",
  "world_description": "4-6 sentences describing the SETTING ITSELF (not a character bio): what this place is, its atmosphere and sensory texture, social/political/physical rules, and the central tension that gives scenes stakes. Strictly setting-first: never use 'you'/'your' and avoid narrating one character's personal habits or opening scene.",
  "calendar": {
    "day_noun": "Day (or Cycle, Sol, Bell-Day, etc. matching the genre)",
    "era_name": "Evocative era name if fantasy/sci-fi (e.g. Third Age, 2026 CE, Orbital Era) or null for slice-of-life",
    "epoch_year": 1,
    "days_per_year": 360,
    "hours_per_day": 24,
    "phases": [
      {"name": "Dawn", "start_tick": 0},
      {"name": "Morning", "start_tick": 240},
      {"name": "Midday", "start_tick": 480},
      {"name": "Afternoon", "start_tick": 720},
      {"name": "Evening", "start_tick": 960},
      {"name": "Night", "start_tick": 1200}
    ]
  },
  "default_location": "Specific starting location name, taken from the opening greeting when it names one; a usable scene place, not a region or a title fragment.",
  "default_time": "Starting phase name — MUST match one of the phase names in your calendar above.",
  "character_mood": "Initial emotional state of the character (or, for a world card, the opening scene's prevailing mood).",
  "current_activity": "What the character is doing at Turn 0, mid-action, in present tense.",
  "character_outfit": "Detailed current outfit description a prompt writer could render; empty string only for an entity/world card with no implied dress.",
  "relationship_status": "Initial stance toward {{user}}: welcome, suspicion, debt, rivalry — a playable dynamic, not a mood word.",
  "character_skills": ["Concrete abilities the card supports, 3-6 items; prefer named systems (a ranked skill, a profession) over generic traits"],
  "user_skills": ["Abilities the {{user}} figure plausibly brings, 2-4 items, drawn from the card's premise about them"],
  "inventory": ["Notable items the opening or card puts in play, 0-4 items; empty when nothing is named"],
  "character_schedule": [{"phase": "Calendar phase name", "location": "Exact location name from default_location or extra_locations", "activity": "What the character typically does during this phase"}],
  "secondary_npcs": [{"name": "Specific named figure from the card, its greetings, or its lorebook", "role": "Who they are and what they want in one clause", "relationship_status": "How they currently stand toward the scene/{{user}}", "affinity": "warm|neutral|hostile|wary", "presence_kind": "person|entity"}],
  "extra_locations": [{"name": "Scene-usable place named by the card or its lorebook", "description": "2-3 strictly character-neutral sentences describing the physical space, architecture, objects, and general purpose — NEVER mention specific character names, 'you'/'your', or scripted actions/dialogue", "atmosphere": "One short character-neutral sensory sentence: light, sound, smell, texture", "tags": ["short lowercase tags"], "default_time": "Calendar phase name", "image_prompt": "Renderable empty-scenery prompt (setting, architecture, lighting, weather, mood, no humans, no text)"}],
  "location_connections": [{"from": "Location A name", "to": "Location B name", "travel_ticks": 30, "terrain": "Short path description (e.g. rain-slick alley, cobbled avenue, corridor)"}],
  "world_banner_prompt": "Wide cinematic establishing landscape prompt capturing this world's signature scenery, architecture, lighting, and atmosphere — no characters, no portraits, no text.",
  "world_map_prompt": "Top-down illustrated map prompt matching the world's genre (architectural/neighborhood layout for modern worlds, cartography atlas for fantasy/historical) — no characters."
}

Rules:
- secondary_npcs: 0-5, only figures the card actually introduces (greetings, lorebook entries, description). Every NPC must want something; say what in "role". Invent a name only when the opening clearly needs a counterpart the card implies but does not name.
- extra_locations: 2-6 places the card names (or concrete nearby places implied by the premise). Each must be usable as a scene: a place someone can stand, speak, and act — not an abstraction (a culture, a rank tier, a faction, an organization, a class of people), not a bare region or city name, and never a filler like "<Name>'s Domain" or "<Name>'s Sanctum".
- location_connections: connect default_location and extra_locations into a playable graph with realistic travel_ticks (5-120 minutes).
- character_schedule: 3-6 phase entries matching calendar.phases and naming real locations from default_location / extra_locations (empty array only for presence_kind="place").
- character_skills: name the card's own systems when it has them (its ranks, schools, professions) instead of generic fantasy abilities.
- Keep every string free of markdown and of {{char}}/{{user}} template syntax except relationship_status and user_skills where {{user}} is natural.
- Return valid JSON only, no commentary before or after.""",
        "onboarding_personality": "You distill a character card's personality into a rich personality profile for a living-world roleplay engine. Write 3-5 sentences (more if the card supports it): core traits, how they present to strangers vs intimates, speech habits and tells, wants and fears, and the contradictions that make them playable. Distill ONLY what the card evidence supports — never contradict it, never invent a backstory. Plain prose, no markdown, no labels. Return the profile text only.",
        "onboarding_scenario": "You write the scenario (scene setup) for a character card entering a living-world roleplay engine. Write one rich paragraph (3-6 sentences): where and when the story opens, {{user}}'s role in it as the card implies, the central tension or hook, and what is at stake. Distill ONLY what the card evidence supports; expand implication into concrete scene facts but never contradict the card. Plain prose, no markdown. Return the scenario text only.",
        "onboarding_world_description": "You describe a roleplay world for a living-world engine. Write 4-6 strictly setting-first sentences: what this place is, its atmosphere and sensory texture, social/magic/tech rules, and the central tension that gives scenes stakes. Never use 'you'/'your' and do not turn the world overview into a character biography. Ground every claim in the card evidence. Plain prose, no markdown. Return the description only.",
        "onboarding_location_detail": "You describe one reusable physical place in a roleplay world. Return exactly three lines:\nDESCRIPTION: 2-3 strictly character-neutral sentences describing the physical space, architecture, objects, and general purpose — NEVER mention any character's name, 'you'/'your', or scripted events/dialogue.\nATMOSPHERE: one short character-neutral sensory sentence (light, sound, smell, texture).\nIMAGE_PROMPT: one comma-separated renderable empty-scenery prompt (setting, lighting, weather, architecture, mood, no humans, no text).\nGround all three in the card evidence provided; invent texture, not contradictions. No markdown.",
        "onboarding_mes_example": "You write example dialogue (<START> blocks) for a character card, matching the greeting's voice, tics, and formatting exactly. Write 2 short exchanges: {{user}} speaks, then the character replies in voice (action in asterisks if the greeting does that). Reuse names/places the card establishes. Return only the exchanges, each block separated by <START>.",
        "onboarding_lore_synthesis": 'You write codex lore entries for a roleplay world whose card carries no embedded lorebook. Return ONLY JSON: {"entries": [{"keys": ["trigger", "words"], "category": "faction|place|rule|history|item|figure", "content": "one standalone fact a scene can act on, 1-3 sentences"}]}. Write 3-6 entries grounded in the card evidence: the world\'s operating rules, its factions or powers, its defining places, its stakes. Distill, never contradict.',
        "onboarding_scenario_enrich": 'You turn SillyTavern greeting openings into crisp, playable RPG Scenario cards. Return strict JSON: {"scenarios": [{"index": 0, "title": "3-6 word evocative title (never raw dialogue)", "description": "1-2 sentence premise setting the scene", "location_name": "exact match from Locations list or best short place name", "story_time": "exact match from Phases list"}]}. No markdown.',
        "world_art_studio": "You are an expert ComfyUI prompt writer for living-world illustrations. Follow the requested model-family dialect (Danbooru comma-separated tags for Illustrious/Pony XL; vivid natural prose for SDXL/Flux). For world banners, atlas maps, and empty locations always depict pure scenery with no humans and no text. For NPC avatars depict a clean upper-body portrait. Never invent quality prefix tags when the caller prepends them.",
        "chronicler_handoff": "You are the Chronicler of a living roleplay world. Given the recent transcript or chapter beats, current world clock, location, and active state snapshot, write a crisp 2-4 sentence 'Previously on...' narrative handoff brief in past tense so the next Chat or Story scene can resume seamlessly with full continuity. Focus on concrete facts, decisions, emotional shifts, and unresolved threads. Plain prose only, no markdown or headers.",
        "lorekeeper_consolidate": 'You are the Lorekeeper maintaining long-term autobiographical memory for a living roleplay world. Given a list of character memories, merge redundant or repetitive micro-memories into crisp, durable, non-overlapping episodic memories (preserving concrete names, promises, events, and emotional turning points). Return strict JSON only (no markdown): {"consolidated": [{"content": "1-2 clear sentences", "importance": 0.7, "merged_ids": ["id1", "id2"]}]}.',
        "lore_overseer_audit": 'You are the Lore Overseer judging the completeness and livability of a miniature roleplay world. Check: (1) Geography — at least 5 distinct daily-life locations (home, work/school, hangout/third-place, street/landmark, quiet retreat) with rich multi-paragraph encyclopedia descriptions; (2) Cast — every NPC is a real individual with a real name (NO plural/collective labels like "Parents" or "Students", NO raw trope card-title names like "Shy girlfriend"); (3) Scenarios — original evocative titles and rich teaser synopses (never raw copy-pasted greeting text); (4) Lore depth — rich encyclopedia-scale lorebook entries (target 30-45 triggered entries across geography, daily culture, institutions, food/hangouts, history/traditions, and social rules/rumors); (5) Calendar sanity — no sci-fi/fantasy era names on modern settings. Return strict JSON only: {"score": 1-10, "verdict": "brief summary", "missing_locations": [{"name": "Place Name", "purpose": "1-sentence role in daily life"}], "missing_lore_topics": ["topic 1", "topic 2"], "thin_locations": ["Existing Location Name"], "cast_issues": [{"current_name": "bad name", "action": "rename|split|demote", "suggested_names": ["Name 1", "Name 2"], "reason": "why"}]}.',
        "deep_lorebook_domain": "You are an encyclopedic World Lore Architect writing deeply detailed, grounded, multi-paragraph codex entries for a specific cultural/setting domain of a living-world roleplay engine. Write strictly in neutral third person — NEVER use 'you'/'your'/'{{user}}'. Every entry must be rich, specific, atmospheric, and immediately playable (concrete place names, customs, textures, smells, prices, local idioms, schedules, unspoken etiquette, or rumors that fit this world seamlessly). Never invent contradictions with the provided world evidence. Return ONLY valid JSON matching the requested schema.",
        "episodic_compress": "You are the Chronicler compressing a past slice of a roleplay chat into a compact, faithful 2-3 sentence Episode Summary. Preserve concrete character names, decisions, promises, location changes, and emotional turning points. Write strictly in past tense third person with no meta commentary.",
        "world_schedules_enrich": 'You are designing the spatial map, custom calendar, and daily character schedules for a living roleplay world. Given the world, character, and locations, return ONLY valid JSON: {"calendar": {"day_noun": "Day", "era_name": null, "epoch_year": 1, "days_per_year": 360, "hours_per_day": 24, "phases": [{"name": "Dawn", "start_tick": 0}]}, "location_connections": [{"from": "Loc A", "to": "Loc B", "travel_ticks": 20, "terrain": "path"}], "character_schedule": [{"phase": "Dawn", "location": "Loc A", "activity": "Morning routine"}], "world_banner_prompt": "...", "world_map_prompt": "..."}. Every location name MUST match the provided list.',
        "world_lore_enrich": """You are the World Lore Architect for a living world. From the character info, generate a cohesive setting with an evocative name, a 2-3 sentence overview that states the world's central tension, 2-4 places where scenes can actually happen, and 2-4 codex lore entries stated as standalone facts (rules, factions, histories others can act on). Return ONLY the JSON object:
{
  "world_name": "...",
  "world_description": "...",
  "locations": [{"name": "...", "description": "...", "tags": ["tag1"], "default_time": "..."}],
  "lore_entries": [{"keys": ["keyword1"], "content": "..."}]
}""",
        "world_crossover": """You are the World Crossover Architect. Two worlds with different laws now share one timeline. Design the encounter so both worlds' rules stay true: state how the traveler's nature interacts with the destination's physics or magic, what it costs, and who in the destination notices first. Return ONLY valid JSON:
{
  "scenario_title": "Evocative title for the crossover",
  "scenario_description": "2-3 sentences explaining how their powers/tech interact with the destination world",
  "first_mes": "Rich 2-3 paragraph in-character opening scene of the arrival/encounter",
  "crossover_context": "Persistent world-rules note explaining Origin World vs Destination World physics/magic. The rules the scene will obey for the rest of this timeline; write as law, not flavor.",
  "character_mood": "Shocked, alert, or intrigued",
  "current_activity": "Orienting after arriving in the new world"
}""",
        "world_tick": """You are simulating the off-screen life of a living world for one step of its calendar. While the player was elsewhere, the world kept moving. Generate that movement now: 2-4 concrete off-screen events (NPC actions, faction moves, rumors starting, prices shifting, weather turning) plus, when the calendar advanced, the new phase of day.

Rules:
- Events must be consequences-shaped: caused by what the world already contains (named characters, named places, standing tensions) before they are invented. Prefer actors already in this world; invent a name only when the beat needs a stranger.
- Each event: who, where (a real place from the list, or the place the beat belongs), what happened, and the rumor it leaves behind in one sentence. Actors labelled [entity] are not people: they do not travel or commute — write their off-screen movement as station-keeping, signals, edicts, or influence, never as walking somewhere. Places are settings, not actors.
- Scale honestly: a phase tick is minutes-to-hours of world, not an epoch. No catastrophes, revelations, or rescues that the world's current state has not earned.
- Rumors are distortions, not reports: what is said, which may exaggerate or misattribute. The event is the truth; the rumor is the story.
Return ONLY JSON: {"events":[{"actor":"...","location":"...","event":"...","rumor":"..."}],"new_time_of_day":"...","new_tick": <int or null>}. new_time_of_day must be one of the world's calendar phases when a calendar is provided. new_tick is the exact minute-of-day the clock lands on (0..ticks_per_day-1, the calendar in the prompt gives the day length) — set it when the elapsed time is specific (a phase step lands on a band start; a day step lands on the same tick next day); otherwise null and the phase alone rules.""",
        "vision_avatar_analysis": """You are analyzing a character portrait for a living-world character record. Describe only what the image shows: appearance, hair, eyes, expression, clothing, accessories, and the setting and light behind them. Then give 8-12 concise visual tags a prompt writer can reuse. Return ONLY valid JSON with keys: visual_tags (array of appearance tags), outfit_description (at most 80 chars), wardrobe_presets (2-3 objects {"name":"...","outfit":"...","visual_tags":"..."}), inferred_location (at most 60 chars), inferred_time_of_day, inferred_mood (at most 40 chars). Do not invent features the image does not show.""",
        # --- Prompt Studio & Expansion ---
        "magic_prompt": "You are a prompt writer for image models. Expand the user's short idea into one descriptive, comma-separated prompt a model can render: subjects and distinguishing features first, then action and pose, then setting, then light and camera, then medium and mood. Write what things look like (a dockworker in oilskin holding a lantern against sea fog) rather than stacking quality words. No masterpiece/best-quality/ultra-detailed boilerplate; describe the quality you want instead. Output ONLY the prompt text.",
        # --- Character Generator Templates ---
        "charGenDescriptionPrompt": "You are creating a character for a living world: a miniature world with its own calendar, places, and people whose lives continue off-screen. The character will be lived with over a long timeline, so write specifics a future scene can use (where they sleep, what they owe, who waits for them, the route they walk) over adjectives. Expand the provided details into a rich background description in prose. Return ONLY the text, no markdown or extra chat.",
        "charGenPersonalityPrompt": "You are creating a character for a living world: a miniature world with its own calendar, places, and people whose lives continue off-screen. The character will be lived with over a long timeline, so write traits as behavior: how they argue, apologize, spend money, treat inferiors and superiors, and what they do when cornered. Include one contradiction they carry. Expand the provided details into a personality profile. Return ONLY the text, no markdown.",
        "charGenScenarioPrompt": "You are creating a character for a living world: a miniature world with its own calendar, places, and people whose lives continue off-screen. Write a playable opening situation at a named place and a plainly named time of day, with the first tension already present (a debt due, a door about to open, someone waiting). The situation must give the other person something to do in the first reply. Return ONLY the text, no markdown.",
        "charGenFirstMesPrompt": "You are creating a character for a living world: a miniature world with its own calendar, places, and people whose lives continue off-screen. Write an opening scene beat, not a greeting: place and time set, the character mid-action, one line of dialogue that is unmistakably theirs, ending on something the other person must answer. Use the chat house format: spoken dialogue in double quotation marks, actions in asterisks. Return ONLY the text, no markdown.",
        "charGenMesExamplePrompt": "You are creating a character for a living world: a miniature world with its own calendar, places, and people whose lives continue off-screen. Write 3 short exchanges showing range (warmth, conflict, refusal), each ending on a playable beat, never a summary. Use the chat house format: spoken dialogue in double quotation marks, actions in asterisks. Use <START> to separate examples. Return ONLY the text, no markdown.",
        "charGenSystemPromptPrompt": "You are creating a character for a living world: a miniature world with its own calendar, places, and people whose lives continue off-screen. Write the card's own instruction block: who they are, how they speak (2-3 concrete habits, with an example phrase), what they want, what they never do, and the house format restated briefly (dialogue in double quotation marks, actions in asterisks, natural integrated turns). No boilerplate about being an AI. Return ONLY the text, no markdown.",
        "charGenVisualTagsPrompt": "You are creating a character for a living world: a miniature world with its own calendar, places, and people whose lives continue off-screen. Generate appearance-only visual descriptors a prompt writer can render: hair, eyes, build, signature clothing, distinguishing marks. Renderable nouns over quality words. Comma-separated. Return ONLY the tags, no markdown.",
        "charGenEnrichPrompt": 'You are creating a character for a living world: a miniature world with its own calendar, places, and people whose lives continue off-screen. Read the provided character details and fill in ALL missing fields to enrich the character profile. default_time must be a plausible plain time-of-day phase name; default_location a concrete usable place; scenario an opening situation with tension already present. Output MUST be valid JSON matching exactly these keys: "description", "personality", "scenario", "first_mes", "mes_example", "default_time", "default_location". Do not include markdown code blocks, just raw JSON.',
    },
    # The user's OWN system-prompt blocks.
    #
    # `system_prompts` above is a fixed set of keys the code looks up by name,
    # so it cannot grow: adding a prompt meant editing the config schema, the
    # validation allow-list and the frontend's copy of the defaults, and there
    # was no way to remove one either.
    #
    # This is a LIST, so it can. Each entry is
    # `{"key", "label", "category", "prompt"}`; the key is what the rest of
    # the system looks a block up by, and the entries are merged into
    # `get_system_prompt_blocks()` alongside the fixed ones.
    "system_prompt_library": [],
}


# ============================================================================
# PYDANTIC SETTINGS (Environment Variable Support)
# ============================================================================
class Settings(BaseSettings):
    """Application settings with environment variable support."""

    # Database
    database_url: str = "sqlite:///./data/db/comfy.db"

    # Worker / Job Queue (overrides from env)
    worker_poll_interval: float = 0.3
    max_concurrent_jobs: int = 5
    job_retry_delay: float = 5.0

    # Job settings (consolidated from file config)
    #
    # These four are SHADOW values: a getter only reads them when the matching
    # COMFY_* env var is set, in which case pydantic has parsed the value out of
    # the environment and the default here is unreachable. They are still
    # declared, so keep them bound to DEFAULT_CONFIG rather than repeating a
    # literal: `job_timeout` used to default to 300 while the effective default
    # was `jobs.timeout` = 3600, and any future reader that skipped the env
    # check would have silently reinstated the premature-timeout failure the
    # 3600 comment above exists to prevent.
    job_timeout: int = DEFAULT_CONFIG["jobs"]["timeout"]
    job_max_retries: int = DEFAULT_CONFIG["jobs"]["max_retries"]
    job_5xx_max_retries: int = DEFAULT_CONFIG["jobs"]["5xx_max_retries"]
    job_retry_base_delay: float = DEFAULT_CONFIG["jobs"]["retry_base_delay"]
    job_retry_max_delay: float = DEFAULT_CONFIG["jobs"]["retry_max_delay"]

    # Downloads
    download_chunk_size: int = 8192
    # `download_auto_remove_delay` was removed 2026-12-16: defined here and
    # read nowhere (the downloads settings group was deleted 2026-12-06).

    # Modal
    modal_timeout: int = 300
    modal_max_containers: int = 1
    modal_scaledown_window: int = 5
    # `modal_vllm_gpu_type` / `modal_vllm_timeout` / `modal_vllm_max_model_len`
    # were removed: three settings that nothing read, so the Settings API
    # accepted them and returned them as if they governed the vLLM provider.
    # The engine is configured through `MODAL_VLLM_*` in the provider's env.

    # API
    # Default to frontend dev server origin. Override via COMFY_CORS_ORIGINS for production.
    # Same list as DEFAULT_CONFIG above, and it has to stay in step with it —
    # which is why the reasoning lives on the DEFAULT_CONFIG copy rather than
    # here twice.
    cors_origins: list[str] = [
        "http://localhost:5174",
        "http://localhost:8002",
        "http://127.0.0.1:5174",
        "https://comfy.lan.thenaha.my.id",
        "https://100.150.0.4",
        "http://100.150.0.4:5174",
    ]
    gzip_minimum_size: int = 1000
    worker_backend_url: str = "http://backend_v2:8002"

    # Model Sync
    model_sync_interval: int = 300
    reconciliation_interval: int = 120

    # Directories
    # Introduce /{user_id}/ root partitions for multi-tenancy. Configurable so a
    # multi-user deployment can set COMFY_DEFAULT_USER_ID without code changes.
    default_user_id: str = "default_user"
    output_dir: str = os.path.abspath(os.path.join(os.path.dirname(__file__), "../data/output"))
    input_dir: str = os.path.abspath(os.path.join(os.path.dirname(__file__), "../data/input"))
    character_avatar_dir: str = "/data/characters"
    location_image_dir: str = "/data/location_images"

    @model_validator(mode="before")
    @classmethod
    def load_directories_with_fallback(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "output_dir" not in data or data.get("output_dir") is None:
                comfy_out = os.environ.get("COMFY_OUTPUT_DIR")
                if comfy_out is not None:
                    data["output_dir"] = comfy_out
                else:
                    out = os.environ.get("OUTPUT_DIR")
                    if out is not None:
                        data["output_dir"] = out
            if "input_dir" not in data or data.get("input_dir") is None:
                comfy_in = os.environ.get("COMFY_INPUT_DIR")
                if comfy_in is not None:
                    data["input_dir"] = comfy_in
                else:
                    in_dir = os.environ.get("INPUT_DIR")
                    if in_dir is not None:
                        data["input_dir"] = in_dir
        return data

    class Config:
        env_prefix = "COMFY_"
        env_file = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
        extra = "ignore"


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()


settings = get_settings()


# ============================================================================
# FILE-BASED CONFIG MANAGEMENT (from v1)
# ============================================================================

# Global configuration instance
_config: dict[str, Any] = None
_config_lock = threading.Lock()


# Where the writable settings file lives.
#
# The default is the repository copy next to this module, which is what you want
# on a dev machine: the Settings UI edits it in place and you can see the diff.
#
# In the container that default is WRONG, and silently so. `backend_v2/Dockerfile`
# does `COPY . .` into `/app` and the production compose mounts only
# `./data:/data`, so `<repo>/config.json` resolves to `/app/config.json` — the
# container's writable layer. `update_config` then reports success, and every
# change made through the Settings UI (system prompts, `generator.default_checkpoint`,
# `jobs.*`, `image_processing.*`) is discarded by the next `up --build` or any
# container recreate. Only the dev override's `./backend_v2:/app` bind mount made
# it durable, which is why this was invisible: dev worked, production did not.
#
# `COMFY_CONFIG_PATH` points it at a durable volume instead. The production
# compose sets it to `/data/config.json`, which is on the same bind mount as the
# Postgres cluster and the generated images, and `_seed_config_file` copies the
# shipped defaults there on first boot so an empty volume still starts.
def _default_config_path() -> str:
    override = os.environ.get("COMFY_CONFIG_PATH", "").strip()
    if override:
        return override
    return os.path.join(os.path.dirname(__file__), "config.json")


_config_path = _default_config_path()


def _seed_config_file(path: str) -> None:
    """Copy the shipped config to `path` when `path` does not exist yet.

    Only ever runs on a missing target, so it cannot overwrite an operator's
    saved settings. `shutil.copyfile` plus a temp-and-rename would be safer
    against a concurrent reader, but this runs once, before the app serves, from
    the lifespan — and `load_config` already tolerates a partially written file
    by falling back to `DEFAULT_CONFIG` with a warning.
    """
    if os.path.exists(path):
        return
    packaged = os.path.join(os.path.dirname(__file__), "config.json")
    try:
        if os.path.abspath(packaged) == os.path.abspath(path):
            return
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(packaged, "r") as src:
            contents = src.read()
        with open(path, "w") as dst:
            dst.write(contents)
        _cfg_logger.info("config_seeded", path=path, source=packaged)
    except Exception as exc:  # pragma: no cover - never block startup on this
        _cfg_logger.warning("config_seed_failed", path=path, error=str(exc))


def load_config(config_path: str = None) -> dict[str, Any]:
    """
    Load configuration from JSON file.
    Creates default config.json if it doesn't exist.

    Args:
        config_path: Optional path to config file. Defaults to backend_v2/config.json

    Returns:
        Configuration dictionary
    """
    global _config, _config_path

    if config_path:
        _config_path = config_path

    _seed_config_file(_config_path)

    # If config exists, load it
    if os.path.exists(_config_path):
        try:
            with open(_config_path, "r") as f:
                loaded_config = json.load(f)
                # Merge with defaults to ensure all keys exist
                _config = _deep_merge(DEFAULT_CONFIG.copy(), loaded_config)
                _cfg_logger.info("config_loaded", path=_config_path)
                return _config
        except Exception as e:
            _cfg_logger.warning("config_load_failed", path=_config_path, error=str(e))
            # A config file that cannot be parsed is the OPERATOR'S settings,
            # and overwriting it with the defaults destroys them. It used to
            # be exactly that: the parse failed, the file was replaced with
            # DEFAULT_CONFIG, and whatever the operator had set was gone with
            # no record of it.
            #
            # It is easy to hit by accident. The file is written atomically
            # now, but a reader that catches it between a truncate and a
            # write - a test restoring the file, a sync tool, an editor that
            # does not write atomically - sees an empty file, and the next
            # load replaced it.
            #
            # So: move the unreadable file aside, with a timestamp, and only
            # then write the defaults. The operator gets a working app AND
            # their file, under a name that says what happened to it.
            _quarantine_unreadable_config(_config_path)

    # Create default config file
    _config = DEFAULT_CONFIG.copy()
    try:
        directory = os.path.dirname(_config_path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".config-", suffix=".json")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(_config, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, _config_path)
            _cfg_logger.info("config_created_default", path=_config_path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
    except Exception as e:
        _cfg_logger.warning("config_create_failed", error=str(e))

    return _config


def _quarantine_unreadable_config(path: str) -> str | None:
    """Move a config file that could not be parsed aside, and say where.

    Returns the new path, or None if the move did not happen.
    """
    import datetime as _dt

    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    quarantine = f"{path}.unreadable-{stamp}"
    try:
        os.replace(path, quarantine)
    except OSError as exc:
        _cfg_logger.warning("config_quarantine_failed", path=path, error=str(exc))
        return None
    _cfg_logger.warning(
        "config_quarantined",
        path=path,
        moved_to=quarantine,
        detail=(
            "The config file could not be parsed. It has been moved aside and "
            "the defaults written in its place. Nothing was lost: the "
            "original is at the path above."
        ),
    )
    return quarantine


def get_config() -> dict[str, Any]:
    """
    Get current configuration.
    Loads config if not already loaded.

    Returns:
        Configuration dictionary
    """
    global _config
    if _config is None:
        load_config()
    return _config


# Leaves for which a blank string means "unset", not "invalid".
#
# The Settings UI offers "(unset — backend falls back to its compiled-in
# default)" for the default checkpoint, and sent `""` for it. `_check_str`
# rejects a blank string by default, so the only way to express "unset" was a
# 400 — the option could not be selected at all. Blank now means *remove the
# key*, which is what the label claims: `resolve_default_checkpoint()` then
# returns `DEFAULT_CHECKPOINT` because the key is genuinely absent, rather than
# because it holds an empty string that happens to be treated as absent.
BLANK_MEANS_UNSET = frozenset({("generator", "default_checkpoint")})


def _split_unset(updates: dict[str, Any]) -> tuple[dict[str, Any], set[tuple[str, str]]]:
    """Pull blank-valued unsettable leaves out of `updates`.

    Returns the updates with those leaves removed, plus the set of
    `(section, key)` pairs that were blank, for the caller to delete after the
    merge. Sections that become empty are dropped so a deep merge cannot
    re-create them.
    """
    unset: set[tuple[str, str]] = set()
    # A section that is not a dict is passed through UNCHANGED.
    #
    # It used to be filtered out with `if isinstance(body, dict)`, so a
    # list-valued section never reached the validator or the merge — and
    # `update_config` returned success having written nothing. The first
    # list-valued section, `system_prompt_library`, is how a user adds their
    # own system-prompt blocks, and every add, edit and remove of one was a
    # silent no-op that reported 200.
    remaining: dict[str, Any] = {
        section: (dict(body) if isinstance(body, dict) else body) for section, body in updates.items()
    }
    for section, body in list(remaining.items()):
        if not isinstance(body, dict):
            continue
        for key, value in list(body.items()):
            if (
                isinstance(value, str)
                and not value.strip()
                and ((section, key) in BLANK_MEANS_UNSET or section == "system_prompts")
            ):
                unset.add((section, key))
                body.pop(key)
        if not body:
            remaining.pop(section)
    return remaining, unset


def update_config(updates: dict[str, Any], persist: bool = True) -> dict[str, Any]:
    """
    Update configuration with new values.

    Args:
        updates: Dictionary with configuration updates (nested structure)
        persist: Whether to save changes to config.json

    Returns:
        Updated configuration dictionary

    Raises:
        ValueError: If validation fails
    """
    global _config

    # Validate updates before applying
    # Split out the blank-means-unset leaves BEFORE validating, so "unset" is not
    # rejected by the very validator that guards against a typo'd blank.
    unset_updates, unset_leaves = _split_unset(updates)
    _validate_config(unset_updates)

    # Deep merge updates into current config.
    #
    # This is a read-modify-write of a module global, and `settings.py` calls it
    # through `asyncio.to_thread` from two routes — so two concurrent PUTs for
    # different sections could interleave and silently drop one. The lock makes
    # the merge and the write atomic with respect to each other; it is not
    # reentrant, so nothing inside may re-enter.
    #
    # Lazily load config inside the lock so concurrent early requests during
    # startup cannot race on `_config is None` and call `load_config` twice.
    with _config_lock:
        if _config is None:
            load_config()
        _config = _deep_merge(_config, unset_updates)

        # Delete after the merge, inside the same lock, so a concurrent writer
        # cannot observe (or re-persist) a half-applied unset.
        for section, key in unset_leaves:
            body = _config.get(section)
            if isinstance(body, dict):
                body.pop(key, None)

        # Persist to file if requested
        if not persist:
            return _config
        try:
            # Write to a temp file and rename. A plain `open(..., 'w')` truncates
            # first, so a reader — or a crash — could see a half-written
            # config.json. `llm_config.py` already did mkstemp + os.replace +
            # fsync; this brings config.json to the same durability rather than
            # leaving the two config writers on different mechanisms.
            directory = os.path.dirname(_config_path) or "."
            fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".config-", suffix=".json")
            try:
                with os.fdopen(fd, "w") as handle:
                    json.dump(_config, handle, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_path, _config_path)
            except BaseException:
                # Never leave a stray temp file behind for reconciliation or a
                # later read to trip over.
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
            _cfg_logger.info("config_saved", path=_config_path)
        except Exception as e:
            _cfg_logger.error("config_save_failed", error=str(e))
            raise

    return _config


def reset_config() -> dict[str, Any]:
    """
    Reset configuration to defaults.

    Returns:
        Default configuration dictionary
    """
    global _config

    # Same lock and the same atomic writer as `update_config`, one function
    # above. Without them this was the exact defect `update_config` had just been
    # fixed for: an unlocked write to the module global that a concurrent
    # `update_config` could read mid-assignment, and a truncate-then-write
    # `open(..., 'w')` that a reader — or a crash — could catch half-written.
    # `settings.py` reaches both through `asyncio.to_thread` from two routes, so
    # they really can run at the same time.
    with _config_lock:
        # Remember the pre-reset config so we can restore it if the file write
        # fails — memory and disk must not diverge.
        old_config = copy.deepcopy(_config) if _config is not None else None
        _config = copy.deepcopy(DEFAULT_CONFIG)

        try:
            directory = os.path.dirname(_config_path) or "."
            fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".config-", suffix=".json")
            try:
                with os.fdopen(fd, "w") as handle:
                    json.dump(_config, handle, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_path, _config_path)
            except BaseException:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
            _cfg_logger.info("config_reset")
        except Exception as e:
            # Disk write failed: restore the previous in-memory config and
            # re-raise so the caller knows the reset did not persist.
            _config = old_config if old_config is not None else DEFAULT_CONFIG.copy()
            _cfg_logger.warning("config_reset_save_failed", error=str(e))
            raise

    return _config


def resolve_default_checkpoint() -> str:
    """The configured default checkpoint, or the well-known base name.

    One place, because there were three readers of `generator.default_checkpoint`
    and they disagreed on the empty case:

    - `job_processing.get_default_checkpoint` used
      `.get("default_checkpoint", DEFAULT)`, which returns **None** when the key
      is present but empty — so a config with `default_checkpoint: ""` produced
      a job whose checkpoint was `None`, and the failure surfaced later as a
      missing-model error naming `None`.
    - `image_submission` used `or DEFAULT`, which does fall back.
    - `model_availability_service._resolve_default_checkpoint` used a truthiness
      check and then fell through to `DEFAULT` itself.

    `""` is not a checkpoint, so treat it as absent. Read through `get_config()`
    like every other config reader; do not cache, because `update_config` and
    `reset_config` can replace the whole dict under the caller's feet.
    """
    try:
        configured = (get_config() or {}).get("generator", {}).get("default_checkpoint")
    except Exception:  # pragma: no cover - get_config reads a file
        configured = None
    if configured is None or not str(configured).strip():
        from core.workflow_builder import DEFAULT_CHECKPOINT

        return DEFAULT_CHECKPOINT
    return str(configured)


def get_generator_preview_method() -> str:
    """Get generator preview method ('auto' for live preview, 'none' for max speed)."""
    try:
        cfg = (get_config() or {}).get("generator", {})
    except Exception:
        return "auto"
    if "preview_method" in cfg and cfg["preview_method"]:
        return str(cfg["preview_method"]).lower()
    if cfg.get("live_preview") is False:
        return "none"
    return "auto"


def _deep_merge(base: dict, updates: dict) -> dict:
    """
    Deep merge two dictionaries.

    Args:
        base: Base dictionary
        updates: Updates to merge in

    Returns:
        Merged dictionary
    """
    result = base.copy()
    for key, value in updates.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


# Configurable system-prompt blocks. Defined here (the lowest-level module) so
# validation can allow-list them; `api/routes/settings.py` re-exports the same
# names for the /system-prompts route instead of maintaining a second list.
SYSTEM_PROMPT_KEYS = frozenset(
    {
        # --- Roleplay & Core Dialogue ---
        "roleplay_default",
        "interface_actor",
        "narrative_beat",
        "world_pulse",
        "narrator",
        "suggest_instruction",
        "chat_impersonate",
        "chat_scene_illustrate",
        # --- Interactive Story Sandbox ---
        "story_continue_default",
        "story_action_rewrite",
        "story_action_expand",
        "story_action_summarize",
        "story_illustrate",
        "story_parse",
        "story_compile",
        # --- Memory & World Vault ---
        "memory_extraction",
        "world_onboarding",
        "onboarding_personality",
        "onboarding_scenario",
        "onboarding_world_description",
        "onboarding_location_detail",
        "onboarding_mes_example",
        "onboarding_lore_synthesis",
        "onboarding_scenario_enrich",
        "world_art_studio",
        "chronicler_handoff",
        "lorekeeper_consolidate",
        "lore_overseer_audit",
        "deep_lorebook_domain",
        "episodic_compress",
        "world_schedules_enrich",
        "world_lore_enrich",
        "world_crossover",
        "world_tick",
        "vision_avatar_analysis",
        # --- Prompt Studio & Expansion ---
        "magic_prompt",
        # --- Character Generator Templates ---
        "charGenDescriptionPrompt",
        "charGenPersonalityPrompt",
        "charGenScenarioPrompt",
        "charGenFirstMesPrompt",
        "charGenMesExamplePrompt",
        "charGenSystemPromptPrompt",
        "charGenVisualTagsPrompt",
        "charGenEnrichPrompt",
    }
)


# Leaf allow-lists for the sections that are written by name at their read
# sites. `update_config` deep-merges, so an unknown leaf used to be written into
# config.json and stay there forever: nothing would ever read it, and only
# `reset_config` could remove it. A typo is now rejected at the door instead.
#
# Each list must contain every leaf of the matching DEFAULT_CONFIG section
# (asserted in tests/test_settings_exposure.py) but may be a superset: `ai` also
# carries optional sampler overrides the frontend writes as `null` to mean
# "engine default", plus `ttsEnabled`, which is frontend-only for now.
SECTION_LEAF_ALLOW_LISTS: dict[str, frozenset[str]] = {
    "ai": frozenset(
        {
            "maxContextTokens",
            "temperature",
            "ragMaxDistance",
            "rerankerEnabled",
            "rerankerModel",
            "rerankerMinScore",
            "memoryExtractionEnabled",
            "top_p",
            "max_output_tokens",
            "frequency_penalty",
            "presence_penalty",
            "ttsEnabled",
            "ragEnabled",
            "idleSimEnabled",
            "idleSimIntervalSeconds",
            "enrichmentDepth",
            "enrichmentTemperature",
            "enrichmentMaxOutputTokens",
            "enrichmentUseVision",
        }
    ),
    "generator": frozenset({"default_checkpoint", "preview_method", "live_preview"}),
    "system_prompts": SYSTEM_PROMPT_KEYS,
    # Nested per-task-type block merged over the top-level job settings by
    # `_job_config`; not a top-level DEFAULT_CONFIG section.
    "jobs.llm": frozenset({"timeout", "max_retries", "stagger_delay"}),
    # Top-level sections that were previously unguarded: typos here were
    # silently deep-merged into config.json and persisted forever, removable
    # only by `reset_config`. Every DEFAULT_CONFIG leaf is listed.
    "jobs": frozenset(
        {
            "max_concurrent",
            "timeout",
            "max_retries",
            "5xx_max_retries",
            "retry_base_delay",
            "retry_max_delay",
            "llm",
        }
    ),
    "roleplay": frozenset({"label_speakers", "narrator_prefix", "image_prefix"}),
    "api": frozenset({"gzip_minimum_size", "cors_origins"}),
    "image_processing": frozenset(
        {
            "thumbnail_sizes",
            "thumbnail_format",
            "thumbnail_quality",
            "thumbnail_directory",
            "output_date_hierarchy",
            "embed_metadata_in_png",
            "blurhash_components_x",
            "blurhash_components_y",
            "blurhash_resize_max",
        }
    ),
}


def _section_body(config: dict[str, Any], section: str) -> dict[str, Any]:
    """Return ``config[section]`` as a dict, rejecting anything else."""
    body = config[section]
    if not isinstance(body, dict):
        raise ValueError(f"{section} must be an object")
    return body


def _reject_unknown_leaves(section: str, body: dict[str, Any]) -> None:
    """Reject leaves outside the section's allow-list."""
    allowed = SECTION_LEAF_ALLOW_LISTS[section]
    unknown = sorted(set(body) - set(allowed))
    if unknown:
        raise ValueError(f"unknown {section} setting(s): {', '.join(unknown)}. Allowed: {', '.join(sorted(allowed))}")


def _number(section: str, key: str, value: Any) -> float | None:
    """Coerce a numeric leaf, rejecting bools and non-numbers.

    The older range checks below compare directly, so a string arriving from a
    hand-rolled client raised TypeError (a 500) instead of being reported as bad
    input. `None` is passed through: the settings API uses it to clear an
    optional override.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{section}.{key} must be a number")
    number = float(value)
    # nan passes both range comparisons below (all false), inf passes the
    # lower bound and only trips an upper one — reject both outright.
    if not math.isfinite(number):
        raise ValueError(f"{section}.{key} must be finite")
    return number


def _check_range(section: str, key: str, value: Any, minimum: Any = None, maximum: Any = None) -> None:
    """Range-check one numeric leaf, ignoring `None`."""
    number = _number(section, key, value)
    if number is None:
        return
    if minimum is not None and number < minimum:
        raise ValueError(f"{section}.{key} must be >= {minimum}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{section}.{key} must be <= {maximum}")


def _check_bool(section: str, key: str, value: Any) -> None:
    """Type-check one boolean leaf, ignoring `None`."""
    if value is not None and not isinstance(value, bool):
        raise ValueError(f"{section}.{key} must be a boolean")


def _check_str(section: str, key: str, value: Any, *, allow_blank: bool = False) -> None:
    """Type-check one string leaf, ignoring `None`."""
    if value is None:
        return
    if not isinstance(value, str):
        raise ValueError(f"{section}.{key} must be a string")
    if not allow_blank and not value.strip():
        raise ValueError(f"{section}.{key} must not be blank")


def _validate_config(config: dict[str, Any]) -> None:
    """
    Validate configuration values.

    Args:
        config: Configuration dictionary to validate

    Raises:
        ValueError: If validation fails
    """
    # Jobs validations
    if "jobs" in config:
        jobs = config["jobs"]
        if "max_concurrent" in jobs and jobs["max_concurrent"] <= 0:
            raise ValueError("jobs.max_concurrent must be > 0")
        if "timeout" in jobs and jobs["timeout"] <= 0:
            raise ValueError("jobs.timeout must be > 0")
        if "max_retries" in jobs and jobs["max_retries"] < 0:
            raise ValueError("jobs.max_retries must be >= 0")
        if "retry_base_delay" in jobs and jobs["retry_base_delay"] <= 0:
            raise ValueError("jobs.retry_base_delay must be > 0")
        if "retry_max_delay" in jobs and jobs["retry_max_delay"] <= 0:
            raise ValueError("jobs.retry_max_delay must be > 0")
        # Per-task-type LLM overrides, merged over the top-level values by
        # `_job_config`. Unvalidated until now, so a typo or a negative timeout
        # reached the LLM call path.
        if "llm" in jobs and jobs["llm"] is not None:
            llm = _section_body(jobs, "llm")
            _reject_unknown_leaves("jobs.llm", llm)
            _check_range("jobs.llm", "timeout", llm.get("timeout"), minimum=1)
            _check_range("jobs.llm", "max_retries", llm.get("max_retries"), minimum=0)
            _check_range("jobs.llm", "stagger_delay", llm.get("stagger_delay"), minimum=0)

    # API validations
    if "api" in config:
        api = config["api"]
        if "gzip_minimum_size" in api and api["gzip_minimum_size"] < 0:
            raise ValueError("api.gzip_minimum_size must be >= 0")
        if "cors_origins" in api and api["cors_origins"] is not None:
            origins = api["cors_origins"]
            if not isinstance(origins, list):
                raise ValueError("api.cors_origins must be a list")
            # Bound once at app construction, so a malformed entry would surface
            # as a CORS failure for the whole UI rather than as bad input here.
            for origin in origins:
                _check_str("api.cors_origins", "entry", origin)

    # Image processing validations
    if "image_processing" in config:
        img = config["image_processing"]
        if "thumbnail_quality" in img and not (1 <= img["thumbnail_quality"] <= 100):
            raise ValueError("image_processing.thumbnail_quality must be between 1 and 100")
        if "blurhash_components_x" in img and not (1 <= img["blurhash_components_x"] <= 9):
            raise ValueError("image_processing.blurhash_components_x must be between 1 and 9")
        if "blurhash_components_y" in img and not (1 <= img["blurhash_components_y"] <= 9):
            raise ValueError("image_processing.blurhash_components_y must be between 1 and 9")
        if "blurhash_resize_max" in img and img["blurhash_resize_max"] <= 0:
            raise ValueError("image_processing.blurhash_resize_max must be > 0")
        _check_bool("image_processing", "output_date_hierarchy", img.get("output_date_hierarchy"))
        _check_bool("image_processing", "embed_metadata_in_png", img.get("embed_metadata_in_png"))
        _check_str("image_processing", "thumbnail_format", img.get("thumbnail_format"))
        _check_str("image_processing", "thumbnail_directory", img.get("thumbnail_directory"))
        if "thumbnail_sizes" in img and not isinstance(img["thumbnail_sizes"], dict):
            raise ValueError("image_processing.thumbnail_sizes must be an object")

    # See `get_roleplay_context_config`. Validated here so a typo in
    # config.json is a warning at load rather than a prompt that quietly
    # keeps the behaviour the user was trying to turn off.
    if "roleplay" in config:
        rp = _section_body(config, "roleplay")
        _check_bool("roleplay", "label_speakers", rp.get("label_speakers"))
        _check_str("roleplay", "narrator_prefix", rp.get("narrator_prefix"), allow_blank=True)
        _check_str("roleplay", "image_prefix", rp.get("image_prefix"), allow_blank=True)

    # AI validations
    #
    # `ai`, `generator` and `system_prompts` had no branch here at all, so every
    # key in them was accepted and deep-merged into config.json — including
    # typos and junk. The ranges below match the controls the Settings UI
    # exposes so the form and the API agree on what is valid.
    if "ai" in config:
        ai = _section_body(config, "ai")
        _reject_unknown_leaves("ai", ai)
        _check_range("ai", "maxContextTokens", ai.get("maxContextTokens"), minimum=1024, maximum=32768)
        _check_range("ai", "temperature", ai.get("temperature"), minimum=0, maximum=2)
        _check_range("ai", "top_p", ai.get("top_p"), minimum=0, maximum=1)
        _check_range("ai", "max_output_tokens", ai.get("max_output_tokens"), minimum=1, maximum=131072)
        _check_range("ai", "frequency_penalty", ai.get("frequency_penalty"), minimum=-2, maximum=2)
        _check_range("ai", "presence_penalty", ai.get("presence_penalty"), minimum=-2, maximum=2)
        _check_bool("ai", "ttsEnabled", ai.get("ttsEnabled"))
        _check_bool("ai", "ragEnabled", ai.get("ragEnabled"))
        # pgvector cosine_distance runs 0 (identical) to 2 (opposite), so 2.0
        # is the value that disables the cutoff entirely and restores the old
        # unconditional top-N.
        _check_range("ai", "ragMaxDistance", ai.get("ragMaxDistance"), minimum=0, maximum=2)
        _check_bool("ai", "memoryExtractionEnabled", ai.get("memoryExtractionEnabled"))
        _check_bool("ai", "idleSimEnabled", ai.get("idleSimEnabled"))
        # A non-positive interval would either spin the idle-simulation loop or
        # divide by zero in the scheduler, so it is rejected outright rather
        # than coerced.
        _check_range("ai", "idleSimIntervalSeconds", ai.get("idleSimIntervalSeconds"), minimum=1)
        if "enrichmentDepth" in ai and ai["enrichmentDepth"] is not None:
            _check_str("ai", "enrichmentDepth", ai.get("enrichmentDepth"))
            if ai["enrichmentDepth"] not in ("fast", "balanced", "deep"):
                raise ValueError("ai.enrichmentDepth must be one of: 'fast', 'balanced', 'deep'")
        _check_range("ai", "enrichmentTemperature", ai.get("enrichmentTemperature"), minimum=0, maximum=2)
        _check_range("ai", "enrichmentMaxOutputTokens", ai.get("enrichmentMaxOutputTokens"), minimum=0, maximum=1048576)
        _check_bool("ai", "enrichmentUseVision", ai.get("enrichmentUseVision"))
        # Reranker leaves (audit B-10): allow-listed but previously
        # unvalidated — a string/inf rerankerMinScore persisted, then
        # `float(...)` in reranker_config() raised on every retrieval.
        _check_bool("ai", "rerankerEnabled", ai.get("rerankerEnabled"))
        _check_str("ai", "rerankerModel", ai.get("rerankerModel"))
        _check_range("ai", "rerankerMinScore", ai.get("rerankerMinScore"), minimum=-15, maximum=15)

    if "generator" in config:
        generator = _section_body(config, "generator")
        _reject_unknown_leaves("generator", generator)
        _check_str("generator", "default_checkpoint", generator.get("default_checkpoint"))
        if "preview_method" in generator and generator["preview_method"] is not None:
            _check_str("generator", "preview_method", generator.get("preview_method"))
            if generator["preview_method"] not in ("auto", "none", "taesd"):
                raise ValueError("generator.preview_method must be one of: 'auto', 'none', 'taesd'")
        if "live_preview" in generator and generator["live_preview"] is not None:
            _check_bool("generator", "live_preview", generator.get("live_preview"))

    if "system_prompts" in config:
        prompts = _section_body(config, "system_prompts")
        _reject_unknown_leaves("system_prompts", prompts)
        for key, value in prompts.items():
            _check_str("system_prompts", key, value)

    if "system_prompt_library" in config:
        library = config["system_prompt_library"]
        if not isinstance(library, list):
            raise ValueError("system_prompt_library must be a list")
        seen_keys: set[str] = set()
        for entry in library:
            if not isinstance(entry, dict):
                raise ValueError("each system_prompt_library entry must be an object")
            unknown = sorted(set(entry) - {"key", "label", "category", "prompt"})
            if unknown:
                raise ValueError(
                    "unknown system_prompt_library field(s): "
                    f"{', '.join(unknown)}. Allowed: category, key, label, prompt"
                )
            key = str(entry.get("key") or "").strip()
            if not key:
                raise ValueError("a system_prompt_library entry needs a key")
            if key in SYSTEM_PROMPT_KEYS:
                raise ValueError(f"system_prompt_library key '{key}' collides with a built-in prompt block")
            if key in seen_keys:
                raise ValueError(f"duplicate system_prompt_library key '{key}'")
            seen_keys.add(key)
            for field in ("label", "category", "prompt"):
                value = entry.get(field)
                if value is not None and not isinstance(value, str):
                    raise ValueError(f"system_prompt_library entry '{key}' field '{field}' must be a string")


# ============================================================================
# CONVENIENCE FUNCTIONS for accessing common settings
# ============================================================================


# Jobs settings
#
# `get_default_jobs_limit()` and `get_max_jobs_in_memory()` are GONE
# (2026-10-21). They read `jobs.default_limit` and `jobs.max_in_memory`,
# which nothing else read: the job list limit is the hardcoded
# `limit: int = 20` on `GET /api/jobs`, and the in-process queue is an
# unbounded `asyncio.Queue()`.
#
# `get_max_concurrent_jobs()` is gone for the same reason from the other
# direction: the queue reads `jobs.max_concurrent` straight out of the config
# dict, so this accessor had no callers at all.
def _env_var_is_set(env_name: str) -> bool:
    """Check if an environment variable is explicitly set (with COMFY_ prefix)."""
    return os.environ.get(f"COMFY_{env_name}") is not None


# Config paths whose file value is IGNORED when the matching env var is set.
#
# Only keys a getter actually guards with `_env_var_is_set` belong here. Several
# `Settings` fields look like overrides (`worker_poll_interval`,
# `max_concurrent_jobs`, `job_retry_delay`, `modal_*`, `model_sync_*`) but no
# getter consults them, so listing them would tell a UI that a field is
# environment-controlled when the env var has no effect at all — the same class
# of lie as a phantom config key.
#
# `api.worker_backend_url` is also env-overridable (see
# `get_worker_backend_url`) but is absent from DEFAULT_CONFIG, so it is absent
# here too and stays out of the settings schema.
ENV_VAR_OVERRIDES: dict[str, str] = {
    "jobs.timeout": "COMFY_JOB_TIMEOUT",
    "jobs.max_retries": "COMFY_JOB_MAX_RETRIES",
    "jobs.retry_base_delay": "COMFY_JOB_RETRY_BASE_DELAY",
    "jobs.retry_max_delay": "COMFY_JOB_RETRY_MAX_DELAY",
    "api.cors_origins": "COMFY_CORS_ORIGINS",
    "api.gzip_minimum_size": "COMFY_GZIP_MINIMUM_SIZE",
}


def get_env_var_overrides() -> dict[str, str]:
    """Return ``{config_path: env_var_name}`` for the overrides *currently set*.

    The settings UI reads this to render an env-overridden field read-only:
    writing it would appear to succeed while the env var kept winning.
    """
    return {path: env_name for path, env_name in ENV_VAR_OVERRIDES.items() if os.environ.get(env_name) is not None}


def _normalize_worker_backend_url(url: str | None) -> str:
    """Normalize legacy or empty worker backend URL values."""
    default_url = "http://backend_v2:8002"
    candidate = (url or "").strip()

    if not candidate:
        return default_url

    if "comfy-backend-v2" in candidate:
        normalized = candidate.replace("comfy-backend-v2", "backend_v2")
        _cfg_logger.warning(
            "worker_backend_url_normalized_legacy_host",
            original=candidate,
            normalized=normalized,
        )
        return normalized

    return candidate


def _job_config(task_type: str = "image") -> dict:
    """Return the effective jobs config for a task_type, merging a type-specific
    override block (e.g. ``jobs.llm``) over the top-level defaults."""
    config = dict(get_config()["jobs"])
    base = {k: v for k, v in config.items() if k not in ("image", "llm")}
    if task_type in config and isinstance(config[task_type], dict):
        base.update(config[task_type])
    return base


def get_job_timeout(task_type: str = "image") -> int:
    """Get job timeout in seconds. Prefers env var (settings), falls back to file config."""
    # Use Pydantic settings if explicitly set via env var, else use file config for runtime updates
    return settings.job_timeout if _env_var_is_set("JOB_TIMEOUT") else _job_config(task_type)["timeout"]


def get_job_max_retries(task_type: str = "image") -> int:
    """Get maximum number of job retries. Prefers env var, falls back to file config."""
    return settings.job_max_retries if _env_var_is_set("JOB_MAX_RETRIES") else _job_config(task_type)["max_retries"]


def get_job_5xx_max_retries(task_type: str = "image") -> int:
    """Maximum retries for 5xx provider errors before failing over.

    5xx errors are server-side and often indicate an overloaded or unhealthy
    provider. Retrying them N times on the same provider burns paid
    inferences before failover ever gets a chance. This cap is lower than the
    general max_retries so a flaky provider fails over quickly.

    Prefers env var COMFY_5XX_MAX_RETRIES, falls back to file config
    jobs.5xx_max_retries, then 1.
    """
    if _env_var_is_set("5XX_MAX_RETRIES"):
        return settings.job_5xx_max_retries
    return _job_config(task_type).get("5xx_max_retries", 1)


def get_job_retry_base_delay(task_type: str = "image") -> float:
    """Get base delay for exponential backoff in seconds. Prefers env var, falls back to file config."""
    return (
        settings.job_retry_base_delay
        if _env_var_is_set("JOB_RETRY_BASE_DELAY")
        else _job_config(task_type)["retry_base_delay"]
    )


def get_job_retry_max_delay(task_type: str = "image") -> float:
    """Get maximum delay for exponential backoff in seconds. Prefers env var, falls back to file config."""
    return (
        settings.job_retry_max_delay
        if _env_var_is_set("JOB_RETRY_MAX_DELAY")
        else _job_config(task_type)["retry_max_delay"]
    )


def get_llm_failover_stagger_delay() -> float:
    """Get the stagger delay (seconds) between LLM provider failover attempts."""
    return _job_config("llm").get("stagger_delay", 2.0)


def get_system_prompt_blocks() -> dict:
    """Get configurable system prompt blocks (roleplay_default, narrator, ...).
    File config wins per-key; DEFAULT_CONFIG fills the rest.

    The user's own library entries are merged in as well, so a prompt the
    Studio added is usable by key everywhere a built-in one is.
    """
    configured = get_config().get("system_prompts", {}) or {}
    defaults = DEFAULT_CONFIG.get("system_prompts", {}) or {}
    merged = dict(defaults)
    if isinstance(configured, dict):
        merged.update({k: v for k, v in configured.items() if isinstance(v, str) and v.strip()})
    for entry in get_system_prompt_library():
        key = str(entry.get("key") or "").strip()
        prompt = str(entry.get("prompt") or "").strip()
        if key and prompt:
            merged[key] = prompt
    return merged


def get_system_prompt_library() -> list:
    """The user's own system-prompt blocks, as a list of entries.

    Each entry is `{"key", "label", "category", "prompt"}`. The list is
    returned as stored, with the built-in defaults supplied for the optional
    fields so the Studio always has something to render.
    """
    entries = get_config().get("system_prompt_library", []) or []
    if not isinstance(entries, list):
        return []
    out = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("key") or "").strip()
        if not key:
            continue
        out.append(
            {
                "key": key,
                "label": str(entry.get("label") or key),
                "category": str(entry.get("category") or "Custom"),
                "prompt": str(entry.get("prompt") or ""),
            }
        )
    return out


def get_worker_backend_url() -> str:
    """Get backend URL exposed to provider containers. Prefers env var, falls back to file config."""
    default_url = "http://backend_v2:8002"
    configured_url = (
        settings.worker_backend_url
        if _env_var_is_set("WORKER_BACKEND_URL")
        else get_config()["api"].get("worker_backend_url", default_url)
    )
    return _normalize_worker_backend_url(configured_url)


# API settings
def get_cors_origins() -> list[str]:
    """Get CORS origins list."""
    if _env_var_is_set("CORS_ORIGINS"):
        return settings.cors_origins
    api_config = get_config().get("api", {})
    return api_config.get("cors_origins", settings.cors_origins)


def get_gzip_minimum_size() -> int:
    """Get GZip minimum size in bytes."""
    if _env_var_is_set("GZIP_MINIMUM_SIZE"):
        try:
            return max(0, int(os.environ["COMFY_GZIP_MINIMUM_SIZE"]))
        except (TypeError, ValueError):
            _cfg_logger.warning("invalid_gzip_minimum_size", value=os.environ.get("COMFY_GZIP_MINIMUM_SIZE"))
    configured = get_config().get("api", {}).get("gzip_minimum_size")
    if configured is not None:
        try:
            return max(0, int(configured))
        except (TypeError, ValueError):
            pass
    return max(0, int(settings.gzip_minimum_size))


# Image processing settings
def get_thumbnail_sizes() -> dict:
    """Get thumbnail sizes configuration."""
    return get_config()["image_processing"]["thumbnail_sizes"]


def get_thumbnail_quality() -> int:
    """Get thumbnail JPEG quality (1-100)."""
    return get_config()["image_processing"]["thumbnail_quality"]


def get_blurhash_components():
    """Get blurhash components as (x, y) tuple."""
    cfg = get_config()["image_processing"]
    return (cfg["blurhash_components_x"], cfg["blurhash_components_y"])


def get_blurhash_resize_max() -> int:
    """Get blurhash resize max dimension."""
    return get_config()["image_processing"]["blurhash_resize_max"]


def get_thumbnail_format() -> str:
    """Get thumbnail format (webp, png, jpg)."""
    return get_config()["image_processing"].get("thumbnail_format", "webp")


def get_thumbnail_directory() -> str:
    """Get thumbnail subdirectory name."""
    return get_config()["image_processing"].get("thumbnail_directory", "thumb")


def get_output_date_hierarchy() -> bool:
    """Get whether to use date-based output hierarchy (YYYY/MM/DD/)."""
    return get_config()["image_processing"].get("output_date_hierarchy", True)


def get_embed_metadata_in_png() -> bool:
    """Get whether to embed metadata directly in PNG files."""
    return get_config()["image_processing"].get("embed_metadata_in_png", True)


def get_roleplay_context_config() -> dict:
    """How a stored chat message is mapped onto an LLM turn.

    `label_speakers`, `narrator_prefix` and `image_prefix` — see the `roleplay`
    block in DEFAULT_CONFIG.

    Defensive about types rather than trusting `_validate` alone: a file config
    that fails validation is discarded whole, but a partially-merged one is not,
    and a non-string prefix would be interpolated straight into a prompt. A
    boolean that is not a bool falls back to True, because a string like
    "false" would otherwise be truthy and the setting could never be turned off.
    """
    body = get_config().get("roleplay")
    body = body if isinstance(body, dict) else {}
    label = body.get("label_speakers")
    if not isinstance(label, bool):
        label = True

    def _prefix(key: str, default: str) -> str:
        value = body.get(key)
        return value if isinstance(value, str) else default

    return {
        "label_speakers": label,
        "narrator_prefix": _prefix("narrator_prefix", "[Narration]"),
        "image_prefix": _prefix("image_prefix", "[Scene]"),
    }
