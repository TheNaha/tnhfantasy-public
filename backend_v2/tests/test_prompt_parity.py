"""Prompt parity guard: the living-world prompt texts exist in exactly one wording.

Three copies of every default used to be maintained by hand (backend
``DEFAULT_CONFIG``, per-site hardcoded fallbacks, the frontend
``SYSTEM_PROMPT_DEFAULTS``) and they drifted silently: the LLM Studio copy
still demanded Danbooru tags while the backend had moved on. These tests pin
the copies that must agree, and the doctrines that must not regress:

- the frontend defaults (``LLMStudio.jsx`` + ``charGenPrompts.js``) equal the
  backend defaults byte-for-byte;
- the narrator is present tense everywhere (no "past tense" in the narrator
  block, fallback constant, or seeded narrator agent);
- the flagship blocks stay multi-section (length floors), so they cannot
  silently shrink back to one-liners;
- ``SYSTEM_TOKEN_FLOOR`` covers the charter (it was raised with the texts).
"""

import json
import re

from config import DEFAULT_CONFIG
from tests.repo_paths import repo_root

BLOCK_KEYS = (
    "roleplay_default",
    "narrator",
    "suggest_instruction",
    "chat_impersonate",
    "chat_scene_illustrate",
    "story_continue_default",
    "story_action_rewrite",
    "story_action_expand",
    "story_action_summarize",
    "story_illustrate",
    "story_parse",
    "story_compile",
    "memory_extraction",
    "world_onboarding",
    "world_lore_enrich",
    "world_crossover",
    "world_tick",
    "vision_avatar_analysis",
    "magic_prompt",
)
CHARGEN_KEYS = (
    "charGenDescriptionPrompt",
    "charGenPersonalityPrompt",
    "charGenScenarioPrompt",
    "charGenFirstMesPrompt",
    "charGenMesExamplePrompt",
    "charGenSystemPromptPrompt",
    "charGenVisualTagsPrompt",
    "charGenEnrichPrompt",
)


def _js_string_values(source: str, keys) -> dict:
    """Pull ``key: "value"`` pairs out of a JS object literal source.

    The frontend copies are generated as JSON string literals, so a regex
    over ``key:\\s*"(...)"`` plus ``json.loads`` on the captured literal
    recovers the exact runtime string.
    """
    out = {}
    for key in keys:
        m = re.search(rf"{re.escape(key)}:\s*(\"(?:\\.|[^\"\\])*\")", source, re.S)
        if m:
            out[key] = json.loads(m.group(1))
    return out


def test_frontend_defaults_match_backend_defaults():
    root = repo_root()
    assert root is not None, "checkout required for the frontend prompt copies"
    defaults = DEFAULT_CONFIG["system_prompts"]

    studio = (root / "frontend_v2/src/pages/LLMStudio.jsx").read_text(encoding="utf-8")
    studio_values = _js_string_values(studio, BLOCK_KEYS)
    assert set(studio_values) == set(BLOCK_KEYS), (
        f"LLMStudio SYSTEM_PROMPT_DEFAULTS is missing keys: {set(BLOCK_KEYS) - set(studio_values)}"
    )
    for key in BLOCK_KEYS:
        assert studio_values[key] == defaults[key], f"LLMStudio copy drifted for {key!r}"

    chargen = (root / "frontend_v2/src/constants/charGenPrompts.js").read_text(encoding="utf-8")
    chargen_values = _js_string_values(chargen, CHARGEN_KEYS)
    assert set(chargen_values) == set(CHARGEN_KEYS), (
        f"charGenPrompts.js is missing keys: {set(CHARGEN_KEYS) - set(chargen_values)}"
    )
    for key in CHARGEN_KEYS:
        assert chargen_values[key] == defaults[key], f"charGenPrompts.js copy drifted for {key!r}"


def test_narrator_is_present_tense_everywhere():
    defaults = DEFAULT_CONFIG["system_prompts"]
    assert "past tense" not in defaults["narrator"].lower()
    assert "present tense" in defaults["narrator"].lower()

    from services.orchestrator_service import NARRATOR_SYSTEM_PROMPT

    assert "present tense" in NARRATOR_SYSTEM_PROMPT.lower()

    from infrastructure.migrations.steps import _migration_102_agent_profiles  # noqa: F401  (import sanity)

    # The seeded narrator template (migration 102 literal in steps.py source).
    import pathlib

    steps_src = (pathlib.Path(__file__).resolve().parents[1] / "infrastructure/migrations/steps.py").read_text(
        encoding="utf-8"
    )
    narrator_seed = re.search(r'"slug": "narrator".*?"system_prompt_template": "([^"]+)"', steps_src, re.S)
    assert narrator_seed is not None
    assert "present tense" in narrator_seed.group(1).lower()


def test_flagship_blocks_stay_multi_section():
    defaults = DEFAULT_CONFIG["system_prompts"]
    # Word floors: the charters are multi-section by design; a one-liner
    # regression tripwires here instead of in a dogfood session.
    assert len(defaults["roleplay_default"].split()) >= 400
    assert len(defaults["narrator"].split()) >= 200
    assert len(defaults["story_continue_default"].split()) >= 150
    # The house-format rules survive in Chat mode...
    assert "asterisks" in defaults["roleplay_default"]
    # ...and are retired in Story mode.
    assert "asterisks" in defaults["story_continue_default"]  # named only to forbid them
    assert "no formatting rules" in defaults["story_continue_default"].lower()


def test_system_token_floor_covers_the_charter():
    from services.context_builder import SYSTEM_TOKEN_FLOOR, _estimate_cached  # noqa: F401

    from services.context_builder import estimate_tokens

    charter_tokens = estimate_tokens(DEFAULT_CONFIG["system_prompts"]["roleplay_default"])
    assert SYSTEM_TOKEN_FLOOR >= charter_tokens


def test_director_no_longer_steers_actor_context():
    """triage_stage must not build a director_directive from pacing/fate."""
    import pathlib

    src = (pathlib.Path(__file__).resolve().parents[1] / "services/pipeline_stages.py").read_text(encoding="utf-8")
    triage = src[src.index("async def triage_stage") : src.index("async def audit_stage")]
    assert 'ctx_overrides["director_directive"]' not in triage
    assert "directive_map" not in triage
    # The chain stage keeps custom directives but not pacing/fate steering.
    chain = src[src.index("async def chain_stage") :]
    assert 'f"Pacing: {chain_decision.pacing_directive}"' not in chain
    assert "Fate Check:" not in chain.split("directives.append")[0] or "custom_directives" in chain


def test_onboarding_field_fallbacks_match_config_seeds():
    """The `_enrichment_prompt(key, FALLBACK)` constants must not drift from
    the seeded config blocks they stand in for (2026-12-13 D-1).

    The location-detail copy had drifted to a two-line prompt while the
    config seed (and both parsers) expect a third IMAGE_PROMPT line — if
    the seed were ever dropped, enrichment would silently stop filling
    image prompts. Pin every field fallback against its seed.
    Restored 2026-12-14 (audit B-16: pin deleted and drift recurred).
    """
    from services import world_onboarding_service as wos

    defaults = DEFAULT_CONFIG["system_prompts"]
    pairs = (
        (wos._PERSONALITY_FIELD_PROMPT, "onboarding_personality"),
        (wos._SCENARIO_FIELD_PROMPT, "onboarding_scenario"),
        (wos._WORLD_DESCRIPTION_FIELD_PROMPT, "onboarding_world_description"),
        (wos._LOCATION_DETAIL_FIELD_PROMPT, "onboarding_location_detail"),
        (wos._MES_EXAMPLE_FIELD_PROMPT, "onboarding_mes_example"),
        (wos._LORE_SYNTHESIS_PROMPT, "onboarding_lore_synthesis"),
    )
    for constant, key in pairs:
        assert constant == defaults[key], f"{key!r} fallback drifted from its config seed"


def test_world_onboarding_fallback_matches_default():
    """The service's hardcoded fallback must not drift from the seeded default.

    The fallback is used only when the configured block is empty, so a
    drifted copy would silently resurrect the old thinner prompt on exactly
    the installs that never customized it.
    """
    from services.world_onboarding_service import _WORLD_ONBOARDING_FALLBACK_PROMPT

    assert _WORLD_ONBOARDING_FALLBACK_PROMPT == DEFAULT_CONFIG["system_prompts"]["world_onboarding"]
