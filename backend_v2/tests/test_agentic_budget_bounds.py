"""The per-entity agentic budgets are validated at the API edge.

`Chat`/`Story.max_agentic_depth` and `.max_agentic_images` are nullable `int`
columns that override the global pipeline defaults. `.max_agentic_narrations`
was dropped (migration 117): narrate_scene was never a costed tool, so the
column guarded nothing. They were declared as bare `int | None` on every
request model while the sibling `max_autonomous_turns` was already bounded,
so a single PATCH could set a chat's paid-inference ceiling to any number and
every later turn honoured it (`services/orchestrator_service.get_max_agentic_depth`
`pipeline_stages`' image gate both read the column verbatim).

The bound is `MAX_AGENTIC_OVERRIDE` — the widest the UI sliders offer — so no
reachable value is rejected.
"""

import pytest

from core.entities import Chat, Story
from core.pipeline_limits import MAX_AGENTIC_OVERRIDE


def _new_chat(client) -> str:
    response = client.post("/api/v2/chats", json={"name": "budget"})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _new_story(client) -> str:
    # Story create requires a minimal cast+scene; seed one of each per call
    # (each test gets a fresh DB, so no cross-test cache is safe).
    char_id = client.post("/api/v2/characters", json={"name": "Cast"}).json()["id"]
    loc_id = client.post("/api/v2/locations", json={"name": "Stage"}).json()["id"]
    scen_id = client.post(
        "/api/v2/scenarios",
        json={"name": "Scene", "prompt_template": "A test scenario."},
    ).json()["id"]
    response = client.post(
        "/api/v2/stories",
        json={
            "title": "budget",
            "character_ids": [char_id],
            "location_ids": [loc_id],
            "scenario_ids": [scen_id],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


class TestChatBudgets:
    @pytest.mark.parametrize("field", ["max_agentic_depth", "max_agentic_images"])
    def test_the_update_schema_bounds_every_budget(self, field):
        from api.routes.world_vault.chats import UpdateChatRequest

        bounds = UpdateChatRequest.model_fields[field].metadata
        assert any(getattr(m, "le", None) == MAX_AGENTIC_OVERRIDE for m in bounds)

    @pytest.mark.parametrize("field", ["max_agentic_depth", "max_agentic_images"])
    def test_an_out_of_range_budget_is_a_422_not_a_stored_ceiling(self, client, session, field):
        chat_id = _new_chat(client)

        response = client.patch(f"/api/v2/chats/{chat_id}", json={field: 1_000_000})
        assert response.status_code == 422, response.text

        session.expire_all()
        assert getattr(session.get(Chat, chat_id), field) is None

    def test_the_widest_reachable_value_is_accepted_and_persisted(self, client, session):
        chat_id = _new_chat(client)

        response = client.patch(f"/api/v2/chats/{chat_id}", json={"max_agentic_images": MAX_AGENTIC_OVERRIDE})
        assert response.status_code == 200, response.text

        session.expire_all()
        assert session.get(Chat, chat_id).max_agentic_images == MAX_AGENTIC_OVERRIDE

    def test_zero_still_means_off(self, client, session):
        """0 disables the costed tool on purpose; it is not "unset"."""
        chat_id = _new_chat(client)

        response = client.patch(f"/api/v2/chats/{chat_id}", json={"max_agentic_images": 0})
        assert response.status_code == 200, response.text

        session.expire_all()
        assert session.get(Chat, chat_id).max_agentic_images == 0

    def test_create_rejects_an_out_of_range_budget(self, client):
        response = client.post("/api/v2/chats", json={"name": "C", "max_agentic_images": 1_000_000})
        assert response.status_code == 422, response.text


class TestStoryBudgets:
    @pytest.mark.parametrize("field", ["max_agentic_depth", "max_agentic_images"])
    def test_the_update_schema_bounds_every_budget(self, field):
        from api.routes.world_vault.stories import UpdateStoryRequest

        bounds = UpdateStoryRequest.model_fields[field].metadata
        assert any(getattr(m, "le", None) == MAX_AGENTIC_OVERRIDE for m in bounds)

    def test_an_out_of_range_budget_is_a_422(self, client, session):
        story_id = _new_story(client)

        response = client.put(f"/api/v2/stories/{story_id}", json={"max_agentic_images": 1_000_000})
        assert response.status_code == 422, response.text

        session.expire_all()
        assert session.get(Story, story_id).max_agentic_images is None

    def test_an_in_range_budget_is_applied(self, client, session):
        """The allow-list half of the contract: declared AND whitelisted."""
        story_id = _new_story(client)

        response = client.put(f"/api/v2/stories/{story_id}", json={"max_agentic_images": 3})
        assert response.status_code == 200, response.text

        session.expire_all()
        assert session.get(Story, story_id).max_agentic_images == 3
