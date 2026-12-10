"""2026-12-10 B-31 / I-12 / I-13 pins.

- Beam LLM dropped `tools` (agentic turns degraded to prose): the backend
  payload whitelist must carry tools, and the Beam app must forward them.
- GET /onboarding/templates read a data dir that never existed (always []):
  the seeded starter packs must now come back.
- `field_enrich` was absent from ROLE_BY_KIND and silently routed to the
  chat prose role.
"""

import json
from pathlib import Path

from services.engines.worker_transport_engines import BeamLLMEngine, BeamTTSEngine


def _bare_engine(cls):
    engine = cls.__new__(cls)
    engine.api_key = "test-token"
    return engine


def test_beam_llm_payload_carries_tools():
    engine = _bare_engine(BeamLLMEngine)
    tools = [{"type": "function", "function": {"name": "look", "parameters": {"type": "object"}}}]
    workflow = {
        "messages": [{"role": "user", "content": "hi"}],
        "tools": tools,
        "tool_choice": "required",
        "temperature": 0.7,
        "model": "m",
    }
    payload = engine._payload(workflow)
    assert payload["tools"] == tools
    # I-3: the app forwards tool_choice but the backend whitelist used to
    # drop it, leaving forced tool_choice unreachable on Beam. Assert the
    # BACKEND payload (not just the app source) carries it.
    assert payload["tool_choice"] == "required"
    assert payload["messages"] == workflow["messages"]
    assert payload["token"] == "test-token"


def test_beam_app_forwards_tools_upstream():
    app_path = Path(__file__).resolve().parents[2] / "deployables" / "beam" / "llm_tts_app.py"
    source = app_path.read_text()
    assert '"tools"' in source
    assert 'payload.get("tools")' in source
    assert 'body["tool_choice"]' in source


def test_beam_tts_still_sends_no_llm_fields():
    engine = _bare_engine(BeamTTSEngine)
    assert "tools" not in engine.request_fields
    assert "messages" not in engine.request_fields


def test_onboarding_templates_are_seeded():
    from api.routes.world_vault.onboarding import list_world_templates

    result = list_world_templates()
    templates = result["templates"]
    assert len(templates) >= 1
    for template in templates:
        assert template["id"]
        assert template["name"]
        data_dir = Path(__file__).resolve().parents[1] / "api" / "templates_data"
        data = json.loads((data_dir / f"{template['id']}.json").read_text())
        assert data["world"]["name"]
        assert data["characters"] and data["locations"]


def test_field_enrich_kind_routes_to_util():
    from services.llm_router import ROLE_BY_KIND

    assert ROLE_BY_KIND.get("field_enrich") == "util"
