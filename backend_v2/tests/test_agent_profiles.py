"""Tests for AgentProfile CRUD and interactive workflow simulation."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from core.entities import AgentProfile


@pytest.fixture
def client(session: Session) -> TestClient:
    from api.main import app
    from api.deps import get_session

    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_list_builtin_agents(client: TestClient, session: Session):
    response = client.get("/api/v2/agents")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 5
    slugs = {a["slug"] for a in data}
    assert "character" in slugs
    assert "narrator" in slugs
    assert "illustrator" in slugs
    assert "updater" in slugs
    assert "continuation" in slugs


def test_create_and_delete_custom_agent(client: TestClient, session: Session):
    # 1. Create custom agent
    payload = {
        "slug": "battle_tactician",
        "name": "Battle Tactician",
        "agent_type": "tactician",
        "description": "Specialized combat analyst directing high-stakes tactical maneuvers.",
        "system_prompt_template": "You are {character_name}'s tactical advisor in {story_location}.",
        "model_target": "rp",
        "enabled": True,
        "temperature": 0.4,
    }
    create_resp = client.post("/api/v2/agents", json=payload)
    assert create_resp.status_code == 200
    created = create_resp.json()
    assert created["slug"] == "battle_tactician"
    assert created["is_builtin"] is False
    agent_id = created["id"]

    # 2. Update custom agent
    update_resp = client.put(f"/api/v2/agents/{agent_id}", json={"temperature": 0.35, "description": "Updated tactical advisor."})
    assert update_resp.status_code == 200
    assert update_resp.json()["temperature"] == 0.35
    assert update_resp.json()["description"] == "Updated tactical advisor."

    # 3. Simulate triage using the custom agent
    sim_resp = client.post(
        "/api/v2/agents/simulate",
        json={
            "prompt": "Enemy flanked us on the left rampart, need cover fire!",
            "stage": "triage",
            "character_name": "Seraphina",
            "user_name": "Commander",
            "location": "The Ramparts",
            "time": "Dusk",
        },
    )
    assert sim_resp.status_code == 200
    sim_data = sim_resp.json()
    assert "triage" in sim_data
    assert sim_data["triage"]["workflow_stage"] == "triage"

    # 4. Built-in deletion is blocked
    builtin_agent = session.exec(select(AgentProfile).where(AgentProfile.slug == "character")).first()
    assert builtin_agent is not None
    del_builtin = client.delete(f"/api/v2/agents/{builtin_agent.id}")
    assert del_builtin.status_code == 400

    # 5. Delete custom agent
    del_resp = client.delete(f"/api/v2/agents/{agent_id}")
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True


class TestAgentAvatarPathIsServerOwned:
    """`avatar_path` must never be writable from the request body.

    `GET /api/v2/agents/{id}/avatar` serves `FileResponse(profile.avatar_path)`
    after only an `os.path.exists` check, and the API has no authentication. So
    a client-writable `avatar_path` was an arbitrary local file read: set it to
    any path the backend process can read, then GET the avatar URL. The path is
    written by `POST /{agent_id}/avatar` alone, exactly as `CharacterCreate`
    omits the field for the same reason.
    """

    @staticmethod
    def _payload(**extra):
        base = {
            "slug": "avatar_probe",
            "name": "Avatar Probe",
            "agent_type": "custom",
            "description": "Probe that no client-supplied path is accepted.",
            "system_prompt_template": "You are {character_name} in {story_location}.",
            "model_target": "rp",
        }
        base.update(extra)
        return base

    def test_create_rejects_a_client_supplied_avatar_path(self, client: TestClient):
        resp = client.post("/api/v2/agents", json=self._payload(avatar_path="/data/.env"))
        assert resp.status_code == 422
        assert "avatar_path" in resp.text

    def test_update_rejects_a_client_supplied_avatar_path(self, client: TestClient, session: Session):
        created = client.post("/api/v2/agents", json=self._payload())
        assert created.status_code == 200
        agent_id = created.json()["id"]

        resp = client.put(
            f"/api/v2/agents/{agent_id}",
            json={"avatar_path": "/etc/passwd"},
        )
        assert resp.status_code == 422

        # And the stored value is untouched.
        profile = session.get(AgentProfile, agent_id)
        assert profile.avatar_path is None

    def test_the_avatar_route_still_404s_for_an_unset_path(self, client: TestClient):
        created = client.post("/api/v2/agents", json=self._payload())
        agent_id = created.json()["id"]
        assert client.get(f"/api/v2/agents/{agent_id}/avatar").status_code == 404
