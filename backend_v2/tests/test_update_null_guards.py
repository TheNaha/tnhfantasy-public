"""An explicit `null` for a NOT NULL column is a client bug: 422, never a 500.

The update models declare every column `X | None = None` so a PATCH body can
name one field. That shape also accepts `{"name": null}`, which reached
`setattr`/`commit()` and raised `IntegrityError` — a 500 on an unauthenticated
API, after which the session needed a rollback. `locations.py` had the guard;
the sibling resources did not.

Uses the shared `client`/`session` fixtures from `tests/conftest.py`, so the
session redirect for both `api.deps.get_session` and
`infrastructure.database.get_session` is the one the suite already maintains.
"""

from core.entities import (
    Character,
    CharacterMemory,
    Chat,
    Collection,
    Persona,
    Prompt,
    Scenario,
    Lorebook,
    LorebookEntry,
    Story,
    VoiceModel,
    World,
)


def _seed(session, model, **kwargs):
    row = model(**kwargs)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def test_character_update_rejects_null_name(client, session):
    char = _seed(session, Character, name="Nullable", description="")
    response = client.put(f"/api/v2/characters/{char.id}", json={"name": None})
    assert response.status_code == 422, response.text
    # And the row is untouched.
    session.refresh(char)
    assert char.name == "Nullable"


def test_character_update_rejects_null_sort_order(client, session):
    char = _seed(session, Character, name="Ordered")
    response = client.put(f"/api/v2/characters/{char.id}", json={"sort_order": None})
    assert response.status_code == 422, response.text


def test_character_update_still_allows_clearing_a_nullable_field(client, session):
    char = _seed(session, Character, name="Clearable", description="written")
    response = client.put(f"/api/v2/characters/{char.id}", json={"description": None})
    assert response.status_code == 200, response.text
    session.refresh(char)
    assert char.description is None


def test_character_visual_tags_are_nullable_so_null_is_accepted(client, session):
    """`visual_tags` is a nullable JSON column; a null there was always accepted."""
    char = _seed(session, Character, name="Tagged", visual_tags=["elf"])
    response = client.put(f"/api/v2/characters/{char.id}", json={"visual_tags": None})
    assert response.status_code == 200, response.text


def test_scenario_update_rejects_null_prompt_template(client, session):
    scenario = _seed(session, Scenario, name="S", prompt_template="{{char}}")
    response = client.put(f"/api/v2/scenarios/{scenario.id}", json={"prompt_template": None})
    assert response.status_code == 422, response.text


def test_voice_update_rejects_null_type(client, session):
    voice = _seed(session, VoiceModel, name="V", type="qwen3_tts")
    response = client.put(f"/api/v2/voices/{voice.id}", json={"type": None})
    assert response.status_code == 422, response.text


def test_persona_update_rejects_null_name(client, session):
    persona = _seed(session, Persona, name="P")
    response = client.put(f"/api/v2/personas/{persona.id}", json={"name": None})
    assert response.status_code == 422, response.text


def test_chat_patch_treats_null_on_required_columns_as_leave_alone(client, session):
    """The chats route's documented semantics are "null means not supplied"."""
    chat = _seed(
        session,
        Chat,
        name="Keep me",
        persona_name="User",
        allow_narration=True,
        scene_graph_enabled=False,
    )
    response = client.patch(
        f"/api/v2/chats/{chat.id}",
        json={"name": None, "allow_narration": None, "persona_name": "Traveller"},
    )
    assert response.status_code == 200, response.text
    session.refresh(chat)
    assert chat.name == "Keep me"
    assert chat.allow_narration is True
    assert chat.persona_name == "Traveller"


def test_story_update_rejects_null_title(client, session):
    story = _seed(session, Story, title="Original")
    response = client.put(f"/api/v2/stories/{story.id}", json={"title": None})
    assert response.status_code == 422, response.text
    session.refresh(story)
    assert story.title == "Original"


def test_story_update_rejects_null_character_ids(client, session):
    story = _seed(session, Story, title="With cast", character_ids=["a"])
    response = client.put(f"/api/v2/stories/{story.id}", json={"character_ids": None})
    assert response.status_code == 422, response.text


def test_story_update_rejects_null_is_archived(client, session):
    story = _seed(session, Story, title="Live")
    response = client.put(f"/api/v2/stories/{story.id}", json={"is_archived": None})
    assert response.status_code == 422, response.text


def test_world_update_rejects_null_name(client, session):
    world = _seed(session, World, name="World")
    response = client.put(f"/api/v2/worlds/{world.id}", json={"name": None})
    assert response.status_code == 422, response.text


def test_memory_update_rejects_null_content(client, session):
    char = _seed(session, Character, name="Rememberer")
    memory = _seed(session, CharacterMemory, character_id=char.id, content="A fact")
    response = client.put(f"/api/v2/memories/{memory.id}", json={"content": None})
    assert response.status_code == 422, response.text


def test_collection_update_rejects_null_name(client, session):
    collection = _seed(session, Collection, name="Album")
    response = client.put(f"/api/v2/collections/{collection.id}", json={"name": None})
    assert response.status_code == 422, response.text


def test_prompt_update_rejects_null_name(client, session):
    prompt = _seed(session, Prompt, name="P", text="body")
    response = client.put(f"/api/prompts/{prompt.id}", json={"name": None})
    assert response.status_code == 422, response.text


def test_prompt_update_rejects_null_text(client, session):
    prompt = _seed(session, Prompt, name="P", text="body")
    response = client.put(f"/api/prompts/{prompt.id}", json={"text": None})
    assert response.status_code == 422, response.text


def test_prompt_update_rejects_null_category(client, session):
    prompt = _seed(session, Prompt, name="P", text="body", category="Custom")
    response = client.put(f"/api/prompts/{prompt.id}", json={"category": None})
    assert response.status_code == 422, response.text


def test_prompt_update_rejects_null_favorite(client, session):
    prompt = _seed(session, Prompt, name="P", text="body")
    response = client.put(f"/api/prompts/{prompt.id}", json={"favorite": None})
    assert response.status_code == 422, response.text


def test_collection_update_rejects_null_color(client, session):
    collection = _seed(session, Collection, name="Album")
    response = client.put(f"/api/v2/collections/{collection.id}", json={"color": None})
    assert response.status_code == 422, response.text


def test_lorebook_update_rejects_null_name(client, session):
    book = _seed(session, Lorebook, name="Bestiary")
    response = client.put(f"/api/v2/lorebooks/{book.id}", json={"name": None})
    assert response.status_code == 422, response.text
    assert book.name == "Bestiary"


def test_lorebook_entry_update_rejects_null_content(client, session):
    book = _seed(session, Lorebook, name="Bestiary")
    entry = _seed(session, LorebookEntry, lorebook_id=book.id, keys=["wolf"], content="Fangs.")
    response = client.put(
        f"/api/v2/lorebooks/{book.id}/entries/{entry.id}", json={"content": None}
    )
    assert response.status_code == 422, response.text


def test_lorebook_entry_update_rejects_null_keys(client, session):
    book = _seed(session, Lorebook, name="Bestiary")
    entry = _seed(session, LorebookEntry, lorebook_id=book.id, keys=["wolf"], content="Fangs.")
    response = client.put(
        f"/api/v2/lorebooks/{book.id}/entries/{entry.id}", json={"keys": None}
    )
    assert response.status_code == 422, response.text


def test_memory_update_rejects_null_importance(client, session):
    char = _seed(session, Character, name="Important")
    memory = _seed(session, CharacterMemory, character_id=char.id, content="A fact", importance=7)
    response = client.put(f"/api/v2/memories/{memory.id}", json={"importance": None})
    assert response.status_code == 422, response.text
    session.refresh(memory)
    assert memory.importance == 7


def test_scenario_update_rejects_null_is_primary(client, session):
    scenario = _seed(session, Scenario, name="S", prompt_template="{{char}}", is_primary=True)
    response = client.put(f"/api/v2/scenarios/{scenario.id}", json={"is_primary": None})
    assert response.status_code == 422, response.text
    session.refresh(scenario)
    assert scenario.is_primary is True


def test_scenario_create_primary_demotes_group_siblings(client, session):
    """`group_id` on create: a new primary demotes the group's old one.

    Before the fix `ScenarioCreate` had no `group_id`, so the create route's
    `_clear_group_primaries` never fired and two primaries coexisted.
    """
    first = _seed(
        session, Scenario, name="Opening A", prompt_template="{{char}}", group_id="g1", is_primary=True
    )
    response = client.post(
        "/api/v2/scenarios",
        json={
            "name": "Opening B",
            "prompt_template": "{{char}}",
            "group_id": "g1",
            "is_primary": True,
        },
    )
    assert response.status_code == 200, response.text
    session.refresh(first)
    assert first.is_primary is False
    assert response.json()["is_primary"] is True
    assert response.json()["group_id"] == "g1"
