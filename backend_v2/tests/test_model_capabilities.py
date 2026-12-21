"""Model capability registry: parsing, persistence, user-override wins."""

from sqlmodel import select

from core.entities import LLMModelCapability
from services.model_capabilities import (
    get_model_capability,
    parse_capability_entry,
    seed_registry_capabilities,
    upsert_capabilities,
)


def test_parse_openrouter_style_entry():
    parsed = parse_capability_entry(
        "omniroute",
        {
            "id": "some/big-model",
            "context_length": 1048576,
            "top_provider": {"max_completion_tokens": 8192},
            "supported_parameters": ["tools", "response_format", "temperature"],
            "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
            "pricing": {"prompt": "0.000001"},
        },
    )
    assert parsed["context_window"] == 1048576
    assert parsed["max_output_tokens"] == 8192
    assert parsed["supports_tools"] is True
    assert parsed["supports_json_schema"] is True
    assert parsed["supports_vision"] is True


def test_parse_plain_entry_is_all_unknown():
    parsed = parse_capability_entry("local", {"id": "llama3", "name": "Llama 3"})
    assert parsed["context_window"] is None
    assert parsed["max_output_tokens"] is None
    assert parsed["supports_tools"] is None
    assert parsed["supports_vision"] is None
    assert parse_capability_entry("local", "  ") is None
    assert parse_capability_entry("local", 42) is None


def test_upsert_and_user_override_wins(session):
    upsert_capabilities(session, "prov", [{"id": "m1", "context_length": 32768, "supported_parameters": ["tools"]}])
    session.commit()
    cap = get_model_capability(session, "prov", "m1")
    assert cap["context_window"] == 32768
    assert cap["supports_tools"] is True

    upsert_capabilities(
        session,
        "prov",
        [{"model_id": "m1", "provider_key": "prov", "context_window": 131072, "source": "user"}],
    )
    session.commit()
    # Provider refresh must not overwrite the hand-entered window.
    upsert_capabilities(session, "prov", [{"id": "m1", "context_length": 65536, "max_output_tokens": 4096}])
    session.commit()
    cap = get_model_capability(session, "prov", "m1")
    assert cap["context_window"] == 131072
    assert cap["max_output_tokens"] == 4096  # gap filled by refresh
    assert cap["source"] == "user"


def test_get_model_capability_falls_back_to_registry(session):
    # A registry model id resolves even with no DB row written yet.
    cap = get_model_capability(session, "some-provider", "laya_multilingual")
    assert cap is not None
    assert cap["context_window"] is not None
    row = session.exec(select(LLMModelCapability).where(LLMModelCapability.model_id == "laya_multilingual")).first()
    assert row is not None
    assert row.provider_key == ""


def test_seed_registry_capabilities(session):
    count = seed_registry_capabilities(session)
    session.commit()
    assert count > 0
    rows = session.exec(select(LLMModelCapability).where(LLMModelCapability.provider_key == "")).all()
    assert len(rows) == count


def test_unknown_model_returns_none(session):
    assert get_model_capability(session, "prov", "definitely-not-a-model-xyz") is None


def test_parse_inferhub_input_token_limit():
    parsed = parse_capability_entry(
        "inferhub",
        {
            "id": "alicn/deepseek-v4.1-flash",
            "input_token_limit": 1000000,
            "max_output_tokens": 393216,
        },
    )
    assert parsed["context_window"] == 1000000
    assert parsed["max_output_tokens"] == 393216

    parsed_alt = parse_capability_entry(
        "custom",
        {"id": "m-alt", "limits": {"max_input_tokens": 262144}},
    )
    assert parsed_alt["context_window"] == 262144
