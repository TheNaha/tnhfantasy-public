"""An upstream CivitAI failure is a 5xx, not "your request was invalid".

The autopopulate routes wrapped every unexpected exception as
`ValidationError` → 400 with the upstream text. An outage, a timeout or a DB
error therefore read as a client error in the UI (and could not be told apart
from a bad model id). A missing model is still a 404.
"""

from __future__ import annotations

import pytest

from api.deps import get_model_civitai_sync_service
from api.main import app


class _FailingService:
    async def search_civitai_candidates(self, model_id):
        raise RuntimeError("civitai upstream timeout")

    async def autopopulate_model(self, model_id, target_civitai_id=None):
        raise RuntimeError("civitai upstream timeout")


class _MissingModelService(_FailingService):
    async def search_civitai_candidates(self, model_id):
        raise ValueError(f"Model {model_id} not found")


@pytest.fixture
def failing_service(client):
    app.dependency_overrides[get_model_civitai_sync_service] = lambda: _FailingService()
    yield client
    app.dependency_overrides.pop(get_model_civitai_sync_service, None)


@pytest.fixture
def missing_model_service(client):
    app.dependency_overrides[get_model_civitai_sync_service] = lambda: _MissingModelService()
    yield client
    app.dependency_overrides.pop(get_model_civitai_sync_service, None)


def test_an_upstream_failure_is_a_500(failing_service):
    response = failing_service.get("/api/v2/models/1/autopopulate-candidates")

    assert response.status_code == 500, response.text


def test_a_failed_autopopulate_is_a_500(failing_service):
    response = failing_service.post("/api/v2/models/1/autopopulate", json={})

    assert response.status_code == 500, response.text


def test_a_missing_model_is_still_a_404(missing_model_service):
    response = missing_model_service.get("/api/v2/models/1/autopopulate-candidates")

    assert response.status_code == 404, response.text
