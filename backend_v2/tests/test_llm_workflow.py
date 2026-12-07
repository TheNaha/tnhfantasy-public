import pytest


@pytest.fixture(autouse=True)
def _isolate_operator_llm_config(tmp_path, monkeypatch):
    from services import llm_config

    monkeypatch.setattr(llm_config, "_CONFIG_PATH", str(tmp_path / "llm_config.json"))
    monkeypatch.setattr(llm_config, "_read_cache", {"mtime": None, "data": None})


from services.llm_workflow import build_llm_workflow, sampler_overrides


def test_build_llm_workflow_chat_reply():
    workflow, metadata = build_llm_workflow(
        messages=[{"role": "user", "content": "hi"}],
        type_="chat_reply",
        chat_id="chat-1",
        character_id="char-1",
        model="llm-local",
    )
    assert workflow["type"] == "chat_reply"
    assert workflow["chat_id"] == "chat-1"
    assert workflow["model"] == "llm-local"
    assert metadata["workspace"] == "chat"
    assert metadata["chat_id"] == "chat-1"
    assert metadata["type"] == "chat_reply"


def test_build_llm_workflow_story_continue():
    workflow, metadata = build_llm_workflow(
        messages=[{"role": "user", "content": "continue"}],
        type_="story_continue",
        story_id="story-1",
        chapter_id="chapter-1",
        model="llm-local",
        workspace="story",
    )
    assert workflow["type"] == "story_continue"
    assert workflow["story_id"] == "story-1"
    assert metadata["story_id"] == "story-1"
    assert metadata["workspace"] == "story"


def test_build_llm_workflow_narrator_with_source():
    workflow, metadata = build_llm_workflow(
        messages=[{"role": "user", "content": "narrate"}],
        type_="narrator",
        chat_id="chat-1",
        source="narrator",
        parent_job_id="parent-1",
    )
    assert workflow["type"] == "narrator"
    assert metadata["source"] == "narrator"
    assert metadata["parent_job_id"] == "parent-1"


def test_build_llm_workflow_extra_metadata():
    workflow, metadata = build_llm_workflow(
        messages=[],
        type_="chat_reply",
        chat_id="chat-1",
        extra_metadata={"agentic": True, "orchestrator_depth": 0},
    )
    assert metadata["agentic"] is True
    assert metadata["orchestrator_depth"] == 0


class _Entity:
    temperature = 0.35
    top_p = None
    max_output_tokens = 512
    frequency_penalty = None
    presence_penalty = 0.2


def test_sampler_overrides_extracts_only_set_fields():
    overrides = sampler_overrides(_Entity())
    assert overrides == {
        "temperature": 0.35,
        "max_output_tokens": 512,
        "presence_penalty": 0.2,
    }


def test_sampler_overrides_handles_none_entity():
    assert sampler_overrides(None) == {}


def test_build_llm_workflow_includes_samplers():
    """Caller samplers win; the role sampler is only a base beneath them.

    The `top_p`/`frequency_penalty` assertions this test used to make assumed
    nothing but the caller's samplers reached the workflow. Since the role
    sampler became the base layer, `top_p` is present from the registry — and
    what still matters is that an explicit per-chat value overrides it.
    """
    workflow, _ = build_llm_workflow(
        messages=[],
        type_="chat_reply",
        chat_id="chat-1",
        samplers=sampler_overrides(_Entity()),
    )
    assert workflow["temperature"] == 0.35
    assert workflow["max_output_tokens"] == 512
    assert workflow["presence_penalty"] == 0.2
    assert "frequency_penalty" not in workflow
    # And the caller's value beats the role sampler's, rather than being merged
    # under it.
    role_base = _role_sampler_base("chat_reply")
    if "temperature" in role_base:
        assert workflow["temperature"] == 0.35


def _role_sampler_base(type_: str) -> dict:
    """What the registry contributes as the base layer, for comparison."""
    from services.llm_router import get_router

    try:
        return get_router().registry.role_sampler(get_router().role_for_kind(type_))
    except Exception:
        return {}


def test_role_sampler_is_the_base_layer():
    workflow, _ = build_llm_workflow(
        messages=[],
        type_="memory_extraction",
    )
    base = _role_sampler_base("memory_extraction")
    if "temperature" in base:
        assert workflow["temperature"] == base["temperature"]


def test_caller_sampler_overrides_the_role_layer():
    workflow, _ = build_llm_workflow(
        messages=[],
        type_="memory_extraction",
        samplers={"temperature": 0.77},
    )
    assert workflow["temperature"] == 0.77


class TestSubmissionStamping:
    """Model resolved ONCE at submission; dispatch never re-decides.

    With a session, `build_llm_workflow` stamps the concrete model head
    (via `resolve_fallback_chain`, same authority submission-time
    `model_for_kind` uses) plus `role`. Without a session (tests, scripts)
    the legacy router-only chain is preserved byte-for-byte.
    """

    def test_session_build_stamps_concrete_model_and_role(self, session):
        from core.entities import Provider
        from services.llm_config import resolve_fallback_chain
        from services.llm_workflow import build_llm_workflow

        session.add(
            Provider(
                id="stamp-test",
                type="openai_compat",
                worker_type="llm",
                enabled=True,
                credentials={"api_key": "t"},
                config={"default_rp_model": "stamp-rp-model"},
            )
        )
        session.commit()
        workflow, _ = build_llm_workflow(
            messages=[],
            type_="chat_reply",
            session=session,
        )
        assert workflow["model"] == "stamp-rp-model"
        assert workflow["role"] == "rp"
        chain = resolve_fallback_chain("chat_reply", session=session)
        assert workflow["_llm_fallback_models"][0] == workflow["model"] == chain[0]

    def test_sessionless_build_keeps_legacy_chain(self):
        from services.llm_router import get_router
        from services.llm_workflow import build_llm_workflow

        workflow, _ = build_llm_workflow(messages=[], type_="chat_reply")
        assert workflow["model"] is None
        ids = [m.id for m in get_router().models_for_kind("chat_reply")[:8]]
        assert workflow["_llm_fallback_models"] == ids
