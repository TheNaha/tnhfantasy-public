# Integration tests for World Vault routes (chats, characters, stories).

from unittest.mock import AsyncMock


import pytest
from fastapi.testclient import TestClient

from api.main import app
from api.deps import get_session
from core.entities import Chat, Character, Location, Message, MessageRole, Story, StoryChapter, World
from sqlmodel import Session, SQLModel, create_engine
from sqlmodel.pool import StaticPool


@pytest.fixture(name="engine")
def engine_fixture():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return engine


@pytest.fixture(name="session")
def session_fixture(engine):
    with Session(engine) as session:
        yield session


@pytest.fixture(name="client")
def client_fixture(session: Session):
    def get_session_override():
        return session

    app.dependency_overrides[get_session] = get_session_override
    import infrastructure.database as _infra_db

    original_get_session = _infra_db.get_session
    _infra_db.get_session = get_session_override
    client = TestClient(app)
    yield client
    app.dependency_overrides.clear()
    _infra_db.get_session = original_get_session


class TestChatsRoute:
    def test_create_and_get_chat(self, client, session):
        response = client.post("/api/v2/chats", json={"name": "Test Chat", "chat_type": "chat", "persona_name": "User"})
        assert response.status_code == 200, response.text
        chat = response.json()
        chat_id = chat["id"]

        get_response = client.get(f"/api/v2/chats/{chat_id}")
        assert get_response.status_code == 200
        assert get_response.json()["name"] == "Test Chat"

    def test_list_chats(self, client, session):
        client.post("/api/v2/chats", json={"name": "Chat 1", "chat_type": "chat"})
        client.post("/api/v2/chats", json={"name": "Chat 2", "chat_type": "chat"})

        response = client.get("/api/v2/chats")
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 2

    def test_update_chat(self, client, session):
        create = client.post("/api/v2/chats", json={"name": "Old Name", "chat_type": "chat"})
        chat_id = create.json()["id"]

        response = client.patch(f"/api/v2/chats/{chat_id}", json={"name": "New Name"})
        assert response.status_code == 200
        assert response.json()["name"] == "New Name"

    def test_delete_chat(self, client, session):
        create = client.post("/api/v2/chats", json={"name": "To Delete", "chat_type": "chat"})
        chat_id = create.json()["id"]

        response = client.delete(f"/api/v2/chats/{chat_id}")
        assert response.status_code == 200

        get_response = client.get(f"/api/v2/chats/{chat_id}")
        assert get_response.status_code == 404

    def test_send_message(self, client, session):
        create = client.post("/api/v2/chats", json={"name": "Msg Chat", "chat_type": "chat"})
        chat_id = create.json()["id"]

        response = client.post(f"/api/v2/chats/{chat_id}/messages", json={"role": "user", "content": "Hello"})
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["user_message_id"]
        assert data["job_id"]
        messages = client.get(f"/api/v2/chats/{chat_id}/messages").json()
        assert any(m["role"] == "user" and m["content"] == "Hello" for m in messages)

    def test_send_message_compensates_when_submit_fails(self, client, session, monkeypatch):
        create = client.post("/api/v2/chats", json={"name": "Orphan Chat", "chat_type": "chat"})
        chat_id = create.json()["id"]

        async def fail_submit(*args, **kwargs):
            from core.exceptions import ComfyError

            raise ComfyError("provider unavailable")

        monkeypatch.setattr("api.routes.world_vault.chats.submit_llm_job", fail_submit)

        response = client.post(
            f"/api/v2/chats/{chat_id}/messages",
            json={"role": "user", "content": "must not orphan"},
        )

        assert response.status_code >= 400
        messages = client.get(f"/api/v2/chats/{chat_id}/messages").json()
        assert not any(m["role"] == "user" and m["content"] == "must not orphan" for m in messages)

    def test_send_message_continues_when_actor_resolve_fails(self, client, session, monkeypatch):
        from types import SimpleNamespace

        create = client.post("/api/v2/chats", json={"name": "Actor Fallback Chat", "chat_type": "chat"})
        chat_id = create.json()["id"]

        def fail_actor(*args, **kwargs):
            raise RuntimeError("agent registry unavailable")

        async def fake_submit(*args, **kwargs):
            return SimpleNamespace(id="job-actor-fallback")

        monkeypatch.setattr("api.routes.world_vault.chats._resolve_actor_agent", fail_actor)
        monkeypatch.setattr("api.routes.world_vault.chats.submit_llm_job", fake_submit)

        response = client.post(
            f"/api/v2/chats/{chat_id}/messages",
            json={"role": "user", "content": "Hello fallback"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["job_id"] == "job-actor-fallback"
        messages = client.get(f"/api/v2/chats/{chat_id}/messages").json()
        assert any(m["role"] == "user" and m["content"] == "Hello fallback" for m in messages)

    def test_chat_with_character_greeting(self, client, session):
        character = Character(name="TestChar", first_mes="Greetings, traveler!")
        session.add(character)
        session.commit()
        session.refresh(character)

        response = client.post(
            "/api/v2/chats", json={"name": "Char Chat", "chat_type": "chat", "character_id": character.id}
        )
        assert response.status_code == 200, response.text
        chat_id = response.json()["id"]

        messages = client.get(f"/api/v2/chats/{chat_id}/messages").json()
        assert len(messages) == 1
        assert messages[0]["role"] == "char"
        assert "Greetings, traveler!" in messages[0]["content"]

    def test_create_chat_promotes_first_additional_to_primary(self, client, session):
        character = Character(name="Promoted Aria", first_mes="Hi")
        session.add(character)
        session.commit()
        session.refresh(character)

        response = client.post(
            "/api/v2/chats",
            json={
                "name": "Promote Chat",
                "chat_type": "chat",
                "character_id": None,
                "additional_character_ids": [character.id],
            },
        )

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["character_id"] == character.id
        assert character.id not in (data["additional_character_ids"] or [])

    def test_update_chat_promotes_first_additional_to_primary(self, client, session):
        character = Character(name="Promoted On Update", first_mes="Hi")
        session.add(character)
        session.commit()
        session.refresh(character)
        create = client.post("/api/v2/chats", json={"name": "Promote Update Chat", "chat_type": "chat"})
        chat_id = create.json()["id"]

        response = client.patch(
            f"/api/v2/chats/{chat_id}",
            json={"additional_character_ids": [character.id]},
        )

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["character_id"] == character.id
        assert character.id not in (data["additional_character_ids"] or [])

    def test_clearing_primary_promotes_existing_roster_member(self, client, session):
        primary = Character(name="Old Primary", first_mes="Hi")
        member = Character(name="Roster Member", first_mes="Hi")
        session.add_all([primary, member])
        session.commit()
        session.refresh(primary)
        session.refresh(member)
        create = client.post(
            "/api/v2/chats",
            json={
                "name": "Clear Primary Chat",
                "chat_type": "chat",
                "character_id": primary.id,
                "additional_character_ids": [member.id],
            },
        )
        chat_id = create.json()["id"]

        response = client.patch(f"/api/v2/chats/{chat_id}", json={"character_id": None})

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["character_id"] == member.id
        assert member.id not in (data["additional_character_ids"] or [])

    def test_regenerate_on_trailing_assistant_message_reanchors_to_user(self, client, session, monkeypatch):
        """Regenerate offered on the last message regardless of role must
        re-anchor to the latest USER: the provider rejects a context whose
        tail is assistant/system ("last message must have role=user")."""
        from types import SimpleNamespace

        from api.routes.world_vault import chats as chats_mod
        from infrastructure.repositories.chat_repo import ChatRepository
        from core.entities import MessageKind

        create = client.post("/api/v2/chats", json={"name": "Regen Tail Chat", "chat_type": "chat"})
        chat_id = create.json()["id"]

        user_msg = Message(chat_id=chat_id, role=MessageRole.USER, content="hello?")
        char_msg = Message(chat_id=chat_id, role=MessageRole.CHAR, content="hi there")
        image_msg = Message(chat_id=chat_id, role=MessageRole.SYSTEM, kind=MessageKind.IMAGE, content="[Scene] a dock")
        session.add_all([user_msg, char_msg, image_msg])
        session.commit()

        captured = {}

        async def fake_submit(_session, workflow, metadata):
            captured["workflow"] = workflow
            return SimpleNamespace(id="job-regen-tail")

        monkeypatch.setattr(chats_mod, "submit_llm_job", fake_submit)

        import asyncio

        result = asyncio.run(
            chats_mod.regenerate_reply(
                chat_id,
                chats_mod.RegenerateRequest(message_id=image_msg.id),
                session=session,
                chat_repo=ChatRepository(session),
            )
        )
        assert result["job_id"] == "job-regen-tail"
        messages = captured["workflow"].get("messages") or []
        assert messages, "workflow carried no messages"
        assert messages[-1].get("role") == "user", messages[-1]

    def test_update_chat_persists_director_mode(self, client, session):
        create = client.post("/api/v2/chats", json={"name": "Mode Chat", "chat_type": "chat"})
        chat_id = create.json()["id"]

        response = client.patch(f"/api/v2/chats/{chat_id}", json={"director_mode": "wild"})

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["director_mode"] == "wild"
        assert data["state_snapshot"]["director_mode"] == "wild"

    def test_send_blank_message_is_422_and_not_persisted(self, client, session):
        """'' and whitespace-only content are malformed sends: 422, no row, no job.

        Regression: blank messages persisted a user row and burned an LLM
        generation. The composer's empty-send guard only lives in the
        frontend; the backend must enforce it before persisting.
        """
        create = client.post("/api/v2/chats", json={"name": "Blank Chat", "chat_type": "chat"})
        chat_id = create.json()["id"]

        for content in ("", "   "):
            resp = client.post(f"/api/v2/chats/{chat_id}/messages", json={"role": "user", "content": content})
            assert resp.status_code == 422, (content, resp.text)

        messages = client.get(f"/api/v2/chats/{chat_id}/messages").json()
        assert messages == []

    def test_send_blank_content_with_image_still_works(self, client, session, monkeypatch):
        """Attached-image-only sends are the legitimate blank-content path."""
        from types import SimpleNamespace

        from api.routes.world_vault import chats as chats_mod

        create = client.post("/api/v2/chats", json={"name": "Image Only Chat", "chat_type": "chat"})
        chat_id = create.json()["id"]

        async def fake_submit(*args, **kwargs):
            return SimpleNamespace(id="job-image-only")

        monkeypatch.setattr(chats_mod, "submit_llm_job", fake_submit)

        resp = client.post(
            f"/api/v2/chats/{chat_id}/messages",
            json={"role": "user", "content": "", "image_path": "2026/01/01/shot.png", "no_reply": True},
        )
        assert resp.status_code == 200, resp.text
        messages = client.get(f"/api/v2/chats/{chat_id}/messages").json()
        assert any(m["role"] == "user" and m["image_path"] == "2026/01/01/shot.png" for m in messages)

    def test_create_chat_seeds_snapshot_clock_location_from_location_id(self, client, session):
        """`location_id` alone must seed `world_clock.location` with the location's name.

        Regression: the seeded snapshot clock read "Starting Scene" while the
        header `story_location` synced to the linked location only later.
        """
        from services.world_ownership import link_to_world

        world = World(name="Seed World")
        session.add(world)
        session.commit()
        session.refresh(world)
        loc = Location(name="Linked Landing", description="A dock.")
        link_to_world(session, loc, world.id)
        session.add(loc)
        session.commit()
        session.refresh(loc)

        resp = client.post(
            "/api/v2/chats",
            json={"name": "Seeded Chat", "chat_type": "chat", "world_id": world.id, "location_id": loc.id},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["location_id"] == loc.id
        assert data["story_location"] == "Linked Landing"
        clock = (data["state_snapshot"] or {}).get("world_clock") or {}
        assert clock.get("location") == "Linked Landing"

        timeline_resp = client.get(f"/api/v2/chats/{data['id']}/timeline")
        assert timeline_resp.status_code == 200, timeline_resp.text
        payload = timeline_resp.json()
        assert payload["timeline"]["start_location_id"] == loc.id
        assert payload["timeline"]["start_location_label"] == "Linked Landing"


class TestCharactersRoute:
    def test_create_and_get_character(self, client, session):
        response = client.post("/api/v2/characters", json={"name": "Test Character", "description": "A test character"})
        assert response.status_code == 200, response.text
        char = response.json()
        char_id = char["id"]

        get_response = client.get(f"/api/v2/characters/{char_id}")
        assert get_response.status_code == 200
        assert get_response.json()["name"] == "Test Character"

    def test_list_characters(self, client, session):
        client.post("/api/v2/characters", json={"name": "Char 1"})
        client.post("/api/v2/characters", json={"name": "Char 2"})

        response = client.get("/api/v2/characters")
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 2

    def test_update_character(self, client, session):
        create = client.post("/api/v2/characters", json={"name": "Old Name"})
        char_id = create.json()["id"]

        response = client.patch(f"/api/v2/characters/{char_id}", json={"name": "New Name"})
        assert response.status_code == 200
        assert response.json()["name"] == "New Name"

    def test_presence_kind_round_trips_and_validates(self, client, session):
        create = client.post("/api/v2/characters", json={"name": "The Meridian", "presence_kind": "entity"})
        assert create.status_code == 200, create.text
        char_id = create.json()["id"]
        assert create.json()["presence_kind"] == "entity"

        patched = client.patch(f"/api/v2/characters/{char_id}", json={"presence_kind": "place"})
        assert patched.status_code == 200
        assert patched.json()["presence_kind"] == "place"

        bogus = client.patch(f"/api/v2/characters/{char_id}", json={"presence_kind": "ghost"})
        assert bogus.status_code == 422, bogus.text

    def test_infer_presence_kind_from_card_text(self):
        from api.routes.world_vault.characters import infer_presence_kind
        from core.entities import Character as _C

        ship = _C(name="Meridian", description="The Meridian is a starship. She is sentient and proud.")
        assert infer_presence_kind(ship) == "entity"
        person = _C(name="Aria", description="A herbalist who keeps a shop by the docks.")
        assert infer_presence_kind(person) == "person"

    def test_delete_character(self, client, session):
        create = client.post("/api/v2/characters", json={"name": "To Delete"})
        char_id = create.json()["id"]

        response = client.delete(f"/api/v2/characters/{char_id}")
        assert response.status_code == 200

        get_response = client.get(f"/api/v2/characters/{char_id}")
        assert get_response.status_code == 404


def _create_story(client, title="Test Story", **extra):
    """POST /stories with the mandatory ingredients (cast/location/scenario).

    The hard ingredient gate rejects bare creates, so every story test seeds
    a character, a location and a scenario first.
    """
    character = client.post("/api/v2/characters", json={"name": f"{title} Hero"}).json()
    location = client.post("/api/v2/locations", json={"name": f"{title} Place"}).json()
    scenario = client.post(
        "/api/v2/scenarios", json={"name": f"{title} Opening", "prompt_template": "Once upon a time."}
    ).json()
    return client.post(
        "/api/v2/stories",
        json={
            "title": title,
            "character_ids": [character["id"]],
            "location_ids": [location["id"]],
            "scenario_id": scenario["id"],
            **extra,
        },
    )


class TestStoriesRoute:
    def test_create_and_get_story(self, client, session):
        response = _create_story(client, genre="fantasy")
        assert response.status_code == 200, response.text
        story = response.json()
        story_id = story["id"]

        get_response = client.get(f"/api/v2/stories/{story_id}")
        assert get_response.status_code == 200
        assert get_response.json()["title"] == "Test Story"

    def test_list_stories(self, client, session):
        _create_story(client, title="Story 1")
        _create_story(client, title="Story 2")

        response = client.get("/api/v2/stories")
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 2

    def test_create_chapter(self, client, session):
        create = _create_story(client, title="Chapter Test")
        story_id = create.json()["id"]

        response = client.post(
            f"/api/v2/stories/{story_id}/chapters", json={"title": "Chapter 1", "content": "Once upon a time..."}
        )
        assert response.status_code == 200, response.text
        chapter = response.json()
        assert chapter["title"] == "Chapter 1"
        assert chapter["story_id"] == story_id

    def test_update_story(self, client, session):
        create = _create_story(client, title="Old Title")
        story_id = create.json()["id"]

        response = client.put(f"/api/v2/stories/{story_id}", json={"title": "New Title"})
        assert response.status_code == 200
        assert response.json()["title"] == "New Title"

    def test_delete_story(self, client, session):
        create = _create_story(client, title="To Delete")
        story_id = create.json()["id"]

        response = client.delete(f"/api/v2/stories/{story_id}")
        assert response.status_code == 200

        get_response = client.get(f"/api/v2/stories/{story_id}")
        assert get_response.status_code == 404

    def test_parse_story(self, client, session, monkeypatch):
        monkeypatch.setattr("services.llm_config.get_default_llm_model", lambda: "test-model")
        monkeypatch.setattr("services.job_queue.queue_manager.enqueue", AsyncMock(return_value=True))

        story = Story(title="Parse Test")
        session.add(story)
        session.commit()
        session.refresh(story)

        response = client.post(
            "/api/v2/stories/parse",
            json={
                "story_id": story.id,
                "text": "Alice was a brave knight who lived in the Shire. The Ancient Lore spoke of great magic.",
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["job_id"]

        from core.entities import Job

        job = session.get(Job, body["job_id"])
        assert job.task_type == "llm"
        assert job.workflow["type"] == "story_parse"


class TestChatSearchAndExport:
    def test_list_chats_with_search(self, client, session):
        c1 = Chat(name="Alpha Chat", chat_type="chat")
        c2 = Chat(name="Beta Chat", chat_type="chat")
        c3 = Chat(name="Alpha Story", chat_type="story")
        session.add_all([c1, c2, c3])
        session.commit()

        resp = client.get("/api/v2/chats", params={"q": "Alpha"})
        assert resp.status_code == 200
        names = [c["name"] for c in resp.json()]
        assert "Alpha Chat" in names
        assert "Beta Chat" not in names

    def test_export_chat_returns_json(self, client, session):
        chat = Chat(name="Export Chat", chat_type="chat")
        session.add(chat)
        session.commit()
        session.refresh(chat)
        session.add(Message(chat_id=chat.id, role=MessageRole.USER, content="hello"))
        session.commit()

        resp = client.get(f"/api/v2/chats/{chat.id}/export")
        assert resp.status_code == 200
        body = resp.json()
        assert body["chat"]["name"] == "Export Chat"
        assert len(body["messages"]) == 1
        assert body["messages"][0]["content"] == "hello"
        assert body["meta"]["message_count"] == 1

    def test_export_chat_not_found(self, client, session):
        resp = client.get("/api/v2/chats/does-not-exist/export")
        assert resp.status_code == 404


class TestStoryExportAndReorder:
    def test_export_story_returns_json(self, client, session):
        story = Story(title="Export Story")
        session.add(story)
        session.commit()
        session.refresh(story)
        ch = StoryChapter(story_id=story.id, title="Ch1", content="Once upon a time", chapter_number=1)
        session.add(ch)
        session.commit()

        resp = client.get(f"/api/v2/stories/{story.id}/export")
        assert resp.status_code == 200
        body = resp.json()
        assert body["story"]["title"] == "Export Story"
        assert len(body["chapters"]) == 1
        assert body["chapters"][0]["content"] == "Once upon a time"
        assert body["meta"]["chapter_count"] == 1

    def test_reorder_chapters(self, client, session):
        story = Story(title="Reorder Story")
        session.add(story)
        session.commit()
        session.refresh(story)
        ch1 = StoryChapter(story_id=story.id, title="A", chapter_number=1)
        ch2 = StoryChapter(story_id=story.id, title="B", chapter_number=2)
        session.add_all([ch1, ch2])
        session.commit()
        session.refresh(ch1)
        session.refresh(ch2)

        resp = client.post(f"/api/v2/stories/{story.id}/chapters/reorder", json={"chapter_ids": [ch2.id, ch1.id]})
        assert resp.status_code == 200
        session.refresh(ch1)
        session.refresh(ch2)
        assert ch1.chapter_number == 2
        assert ch2.chapter_number == 1


class TestWorldMembershipGating:
    """Mandatory world + crossover grants (world-first onboarding plan)."""

    def _world(self, session, name):
        world = World(name=name)
        session.add(world)
        session.commit()
        session.refresh(world)
        return world

    def test_chat_without_world_resolves_to_bucket(self, client, session):
        resp = client.post("/api/v2/chats", json={"name": "Bucket Chat"})
        assert resp.status_code == 200, resp.text
        chat = session.get(Chat, resp.json()["id"])
        assert chat.world_id is not None
        bucket = session.get(World, chat.world_id)
        assert bucket.is_shared_bucket is True
        assert bucket.name == "Freeform / shared"

    def test_foreign_location_needs_crossover_grant(self, client, session):
        world_a = self._world(session, "World A")
        world_b = self._world(session, "World B")
        foreign = Location(name="Far Place", world_id=world_a.id)
        session.add(foreign)
        session.commit()
        session.refresh(foreign)

        denied = client.post(
            "/api/v2/chats",
            json={"name": "Gate Chat", "world_id": world_b.id, "location_id": foreign.id},
        )
        assert denied.status_code == 400, denied.text
        assert "Far Place" in denied.text
        assert "World A" in denied.text

        grant = client.post(
            f"/api/v2/worlds/{world_a.id}/crossovers",
            json={"target_world_id": world_b.id},
        )
        assert grant.status_code == 200, grant.text

        allowed = client.post(
            "/api/v2/chats",
            json={"name": "Gate Chat", "world_id": world_b.id, "location_id": foreign.id},
        )
        assert allowed.status_code == 200, allowed.text

    def test_story_world_change_revalidates_attachments(self, client, session):
        world_a = self._world(session, "Home World")
        world_b = self._world(session, "Other World")
        book = client.post("/api/v2/lorebooks", json={"name": "Home Lore", "world_id": world_a.id}).json()
        created = _create_story(client, title="Movable", world_id=world_a.id, lorebook_ids=[book["id"]])
        assert created.status_code == 200, created.text
        story_id = created.json()["id"]

        denied = client.put(f"/api/v2/stories/{story_id}", json={"world_id": world_b.id})
        assert denied.status_code == 400, denied.text
        assert "Home Lore" in denied.text

    def test_story_missing_ingredients_lists_all(self, client, session):
        resp = client.post("/api/v2/stories", json={"title": "Bare"})
        assert resp.status_code == 400, resp.text
        assert "Missing: character, location, scenario" in resp.text
