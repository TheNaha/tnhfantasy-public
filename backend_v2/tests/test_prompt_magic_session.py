"""`POST /api/prompts/magic` must not hold a request session while it waits.

The route enqueues an LLM job and then waits up to 60s for it. It used
`Depends(get_session)`, so one pooled connection and its transaction stayed
checked out for the whole wait, on a route the composer calls interactively.
These tests pin the response contract and the fact that the cancel path still
gets a live session — the short-lived ones are opened per step now.
"""

from __future__ import annotations


import pytest

import services.job_processing as job_processing
import services.job_submission_service as job_submission
from core import events


class _FakeJob:
    id = "job-magic-1"


@pytest.fixture
def submitted(monkeypatch):
    """Stub the enqueue so the route is exercised without the job queue."""
    calls = {"submitted": [], "cancelled": []}

    async def fake_submit(session, workflow, metadata=None):
        calls["submitted"].append({"workflow": workflow, "metadata": metadata, "session": session})
        return _FakeJob()

    monkeypatch.setattr(job_submission, "submit_llm_job", fake_submit)
    return calls


def test_completed_job_returns_the_enriched_prompt(client, submitted, monkeypatch):
    async def fake_wait(job_id, timeout=None):
        assert job_id == "job-magic-1"
        return "job.completed", {"content": "  masterpiece, soft rim light  "}

    monkeypatch.setattr(events, "wait_for_job_completion", fake_wait)

    response = client.post("/api/prompts/magic", json={"prompt": "a knight"})

    assert response.status_code == 200
    assert response.json() == {"enriched_prompt": "masterpiece, soft rim light"}
    assert submitted["submitted"][0]["metadata"] == {"source": "magic_prompt"}


def test_an_empty_result_falls_back_to_the_user_prompt(client, submitted, monkeypatch):
    async def fake_wait(job_id, timeout=None):
        return "job.completed", {}

    monkeypatch.setattr(events, "wait_for_job_completion", fake_wait)

    response = client.post("/api/prompts/magic", json={"prompt": "a knight"})

    assert response.status_code == 200
    assert response.json() == {"enriched_prompt": "a knight"}


def test_a_failed_job_is_cancelled_and_reported(client, submitted, monkeypatch):
    async def fake_wait(job_id, timeout=None):
        return "job.failed", None

    async def fake_cancel(job_service, job_id, reason=None):
        submitted["cancelled"].append({"job_id": job_id, "reason": reason})
        # The session handed to the cancel path must still be usable.
        assert job_service is not None
        return True

    monkeypatch.setattr(events, "wait_for_job_completion", fake_wait)
    monkeypatch.setattr(job_processing, "cancel_job", fake_cancel)

    response = client.post("/api/prompts/magic", json={"prompt": "a knight"})

    assert response.status_code >= 400
    assert submitted["cancelled"] == [
        {"job_id": "job-magic-1", "reason": "magic_prompt_failed:job.failed"}
    ]


def test_a_wait_timeout_cancels_the_job_and_propagates(client, submitted, monkeypatch):
    cancelled = []

    async def fake_wait(job_id, timeout=None):
        raise TimeoutError("no completion event")

    async def fake_cancel(job_service, job_id, reason=None):
        cancelled.append(reason)
        return True

    monkeypatch.setattr(events, "wait_for_job_completion", fake_wait)
    monkeypatch.setattr(job_processing, "cancel_job", fake_cancel)

    with pytest.raises(TimeoutError):
        client.post("/api/prompts/magic", json={"prompt": "a knight"})

    assert cancelled == ["magic_prompt_timeout"]


def test_the_route_no_longer_takes_a_session_dependency():
    """A regression guard: re-adding `Depends(get_session)` reintroduces the pin."""
    from api.routes import prompts as prompts_module

    import inspect

    signature = inspect.signature(prompts_module.magic_prompt)
    assert "session" not in signature.parameters


def test_an_over_long_prompt_is_rejected_before_a_paid_job_is_enqueued(client, submitted):
    """Each call is one paid LLM completion on an unauthenticated route."""
    response = client.post("/api/prompts/magic", json={"prompt": "x" * 5000})

    assert response.status_code == 422, response.text
    assert submitted["submitted"] == [], "no job may be enqueued for a rejected body"


def test_an_upstream_failure_is_a_502_not_a_500(client, submitted, monkeypatch):
    """A worker failure is `ProviderError` (502) like every other provider path,
    not the catch-all `ComfyError` (500), which claims the request was bad."""
    async def fake_wait(job_id, timeout=None):
        return "job.failed", None

    async def fake_cancel(job_service, job_id, reason=None):
        return True

    monkeypatch.setattr(events, "wait_for_job_completion", fake_wait)
    monkeypatch.setattr(job_processing, "cancel_job", fake_cancel)

    response = client.post("/api/prompts/magic", json={"prompt": "a knight"})

    assert response.status_code == 502, response.text
