# Tests for services/job_submission_service.py (canonical job submission path)

from unittest.mock import AsyncMock

import pytest
from sqlmodel import Session, select

from core.entities import Job, Provider
from core.exceptions import JobError, ValidationError
from services.job_submission_service import JobSubmissionService


def _empty_workflow() -> dict:
    # No model-loader nodes → no required models (skips availability gating)
    return {"nodes": {"1": {"class_type": "EmptyLatentImage", "inputs": {}}}}


def _model_workflow() -> dict:
    return {
        "nodes": {"1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "dreamshaper.safetensors"}}}
    }


def _seed_enabled_provider(session: Session) -> str:
    provider = Provider(id="test-modal", type="modal", enabled=True)
    session.add(provider)
    session.commit()
    return provider.id


# ── validate_workflow / build_validation_response ───────────────────────────


def test_validate_workflow_no_models_with_enabled_provider(session):
    _seed_enabled_provider(session)
    svc = JobSubmissionService(session)
    required, availability = svc.validate_workflow(_empty_workflow())
    assert required == {}
    assert availability.valid
    assert "test-modal" in availability.eligible_providers


def test_validate_workflow_no_models_without_providers(session):
    svc = JobSubmissionService(session)
    _, availability = svc.validate_workflow(_empty_workflow())
    assert not availability.valid
    assert availability.eligible_providers == []


def test_validate_workflow_missing_models(session):
    _seed_enabled_provider(session)
    svc = JobSubmissionService(session)
    required, availability = svc.validate_workflow(_model_workflow())
    assert required == {"checkpoints": ["dreamshaper.safetensors"]}
    assert not availability.valid
    assert "checkpoints" in availability.missing_models["test-modal"]


def test_validate_workflow_preferred_provider_restricts_missing(session):
    svc = JobSubmissionService(session)
    _, availability = svc.validate_workflow(_model_workflow(), preferred_provider_id="other-provider")
    # Non-eligible preferred provider surfaces its own (empty) missing set
    assert availability.missing_models == {"other-provider": {}}


def test_build_validation_response_shape(session):
    _seed_enabled_provider(session)
    svc = JobSubmissionService(session)
    resp = svc.build_validation_response(_empty_workflow())
    assert set(resp) == {
        "valid",
        "eligible_providers",
        "missing_models",
        "global_missing",
        "can_trigger_download",
        "required_models",
    }
    assert resp["valid"] is True


# ── create_and_enqueue_job ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_and_enqueue_job_success(session, monkeypatch):
    _seed_enabled_provider(session)
    enqueue = AsyncMock(return_value=True)
    monkeypatch.setattr("services.job_submission_service.queue_manager.enqueue", enqueue)

    svc = JobSubmissionService(session)
    job = await svc.create_and_enqueue_job(_empty_workflow(), {"prompt": "hi"})
    assert job.task_type == "image"
    assert job.metadata_["prompt"] == "hi"
    assert "enqueued_at" in job.metadata_

    enqueue.assert_awaited_once_with(job.id, task_type="image")
    assert session.get(Job, job.id) is not None


@pytest.mark.asyncio
async def test_create_and_enqueue_job_llm_task_type(session, monkeypatch):
    _seed_enabled_provider(session)
    enqueue = AsyncMock(return_value=True)
    monkeypatch.setattr("services.job_submission_service.queue_manager.enqueue", enqueue)

    svc = JobSubmissionService(session)
    job = await svc.create_and_enqueue_job({}, task_type="llm")
    assert job.task_type == "llm"
    enqueue.assert_awaited_once_with(job.id, task_type="llm")


@pytest.mark.asyncio
async def test_create_and_enqueue_job_missing_models_raises(session):
    _seed_enabled_provider(session)
    svc = JobSubmissionService(session)
    with pytest.raises(Exception) as exc_info:
        await svc.create_and_enqueue_job(_model_workflow())
    assert "MissingModels" in type(exc_info.value).__name__


@pytest.mark.asyncio
async def test_create_and_enqueue_job_enqueue_failure_compensates(session, monkeypatch):
    _seed_enabled_provider(session)
    monkeypatch.setattr(
        "services.job_submission_service.queue_manager.enqueue",
        AsyncMock(side_effect=RuntimeError("boom")),
    )

    svc = JobSubmissionService(session)
    with pytest.raises(JobError):
        await svc.create_and_enqueue_job(_empty_workflow())

    # Compensating delete: no orphaned pending job survives
    assert session.exec(select(Job)).all() == []


# ── LLM target validation ──────────────────────────────────────────────────


def _llm_workflow(model: str | None) -> dict:
    return {"type": "chat_reply", "model": model, "messages": []}


def _seed_llm_provider(
    session: Session,
    provider_id: str,
    provider_type: str,
    *,
    enabled: bool = True,
    config: dict | None = None,
) -> Provider:
    provider = Provider(
        id=provider_id,
        type=provider_type,
        worker_type="llm",
        enabled=enabled,
        priority=1,
        credentials={},
        config=config or {},
    )
    session.add(provider)
    session.commit()
    return provider


@pytest.fixture(autouse=True)
def _isolate_llm_config(tmp_path, monkeypatch):
    """Role targets in these tests must not touch the operator's file."""
    from services import llm_config

    monkeypatch.setattr(llm_config, "_CONFIG_PATH", str(tmp_path / "llm_config.json"))
    monkeypatch.setattr(llm_config, "_read_cache", {"mtime": None, "data": None})


@pytest.mark.asyncio
async def test_llm_submit_rejects_disabled_role_provider(session):
    from services import llm_config

    _seed_llm_provider(session, "llm-off", "openai_compat", enabled=False)
    llm_config.set_role_target("rp", "model-a", "llm-off", session)

    svc = JobSubmissionService(session)
    with pytest.raises(ValidationError, match="is disabled"):
        await svc.create_and_enqueue_job(_llm_workflow("model-a"), task_type="llm")


@pytest.mark.asyncio
async def test_llm_submit_rejects_model_the_provider_does_not_serve(session):
    from services import llm_config

    _seed_llm_provider(
        session,
        "llm-registry",
        "modal_llm",
        config={"models": ["served-model"]},
    )
    llm_config.set_role_target("rp", "not-served-model", "llm-registry", session)

    svc = JobSubmissionService(session)
    with pytest.raises(ValidationError, match="does not serve model"):
        await svc.create_and_enqueue_job(_llm_workflow("not-served-model"), task_type="llm")


@pytest.mark.asyncio
async def test_llm_submit_accepts_direct_provider_with_arbitrary_model(session, monkeypatch):
    from services import llm_config

    _seed_llm_provider(session, "llm-direct", "openai_compat")
    llm_config.set_role_target("rp", "custom-unlisted", "llm-direct", session)
    enqueue = AsyncMock(return_value=True)
    monkeypatch.setattr("services.job_submission_service.queue_manager.enqueue", enqueue)

    svc = JobSubmissionService(session)
    job = await svc.create_and_enqueue_job(_llm_workflow("custom-unlisted"), task_type="llm")

    assert job.task_type == "llm"
    assert job.metadata_["preferred_provider_id"] == "llm-direct"
    enqueue.assert_awaited_once_with(job.id, task_type="llm")


@pytest.mark.asyncio
async def test_llm_submit_rejects_missing_role_provider(session):
    from services import llm_config

    llm_config.set_role_target("rp", "model-a", "ghost-provider", session)

    svc = JobSubmissionService(session)
    with pytest.raises(ValidationError, match="is not registered"):
        await svc.create_and_enqueue_job(_llm_workflow("model-a"), task_type="llm")


@pytest.mark.asyncio
async def test_llm_submit_accepts_disabled_decisions_sentinel(session, monkeypatch):
    """`disabled` is a Director mode, not a model id to validate."""
    from services import llm_config

    _seed_llm_provider(session, "llm-reg-decisions", "modal_llm")
    llm_config.set_role_target("decisions", "disabled", "llm-reg-decisions", session)
    enqueue = AsyncMock(return_value=True)
    monkeypatch.setattr("services.job_submission_service.queue_manager.enqueue", enqueue)

    svc = JobSubmissionService(session)
    job = await svc.create_and_enqueue_job(
        {"type": "director", "model": "disabled", "messages": []},
        task_type="llm",
    )

    assert job.task_type == "llm"
    enqueue.assert_awaited_once_with(job.id, task_type="llm")


def test_capability_gate_blocks_known_unsupported_tools(session):
    from core.entities import LLMModelCapability

    session.add(LLMModelCapability(provider_key="p", model_id="no-tools", supports_tools=False, source="user"))
    session.commit()
    svc = JobSubmissionService(session)

    with pytest.raises(ValidationError):
        svc._validate_capabilities({"messages": [], "tools": [{"type": "function"}]}, "p", "no-tools")
    # Unknown capability warns but never blocks.
    svc._validate_capabilities({"messages": [], "tools": [{"type": "function"}]}, "p", "unknown-model")


def test_next_fallback_action_only_crosses_providers():
    from services.job_runner import next_fallback_action

    targets = [
        {"provider_id": "a", "model_id": "m1"},
        {"provider_id": "a", "model_id": "m2"},
        {"provider_id": "b", "model_id": "m3"},
    ]
    # Same-provider targets are skipped: back-to-back targets on the current
    # provider must not hide the next cross-provider target.
    assert next_fallback_action(
        error_retryable=True,
        targets=targets,
        target_index=0,
        current_provider_id="a",
        fallback_enabled=True,
    ) == {"target_index": 2, "provider_id": "b", "model_id": "m3"}
    assert (
        next_fallback_action(
            error_retryable=True,
            targets=targets,
            target_index=2,
            current_provider_id="a",
            fallback_enabled=True,
        )
        is None
    )
    action = next_fallback_action(
        error_retryable=True,
        targets=targets,
        target_index=1,
        current_provider_id="a",
        fallback_enabled=True,
    )
    assert action == {"target_index": 2, "provider_id": "b", "model_id": "m3"}
    assert (
        next_fallback_action(
            error_retryable=False,
            targets=targets,
            target_index=1,
            current_provider_id="a",
            fallback_enabled=True,
        )
        is None
    )
