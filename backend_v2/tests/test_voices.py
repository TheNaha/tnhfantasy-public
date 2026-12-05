"""Tests for Voice Model CRUD and preview endpoints."""
import pytest

from core.entities import VoiceModel, Character


@pytest.fixture
def character_with_voice(session):
    char = Character(name="TestVoiceChar", description="test")
    session.add(char)
    session.commit()
    session.refresh(char)
    return char


@pytest.fixture
def voice_model(session, character_with_voice):
    vm = VoiceModel(
        name="Test Qwen3-TTS Voice",
        description="A test voice model",
        type="qwen3_tts",
        voice_profile="test_speaker",
        language="en",
        preview_text="Hello, this is a test.",
        character_id=character_with_voice.id,
    )
    session.add(vm)
    session.commit()
    session.refresh(vm)
    return vm


def test_list_voices(client, session, character_with_voice, voice_model):
    response = client.get("/api/v2/voices")
    assert response.status_code == 200
    data = response.json()
    assert len(data) >= 1
    assert any(v["name"] == "Test Qwen3-TTS Voice" for v in data)


def test_list_voices_filtered_by_character(client, session, character_with_voice, voice_model):
    response = client.get(f"/api/v2/voices?character_id={character_with_voice.id}")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["name"] == "Test Qwen3-TTS Voice"


def test_get_voice(client, session, voice_model):
    response = client.get(f"/api/v2/voices/{voice_model.id}")
    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Test Qwen3-TTS Voice"
    assert data["type"] == "qwen3_tts"
    assert data["voice_profile"] == "test_speaker"


def test_get_voice_not_found(client):
    response = client.get("/api/v2/voices/nonexistent-id")
    assert response.status_code == 404


def test_create_voice(client, session):
    response = client.post("/api/v2/voices", json={
        "name": "New Voice",
        "type": "bark",
        "language": "en",
        "preview_text": "Hi there",
    })
    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "New Voice"
    assert data["type"] == "bark"


def test_update_voice(client, session, voice_model):
    response = client.put(f"/api/v2/voices/{voice_model.id}", json={
        "name": "Updated Voice",
        "language": "es",
    })
    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Updated Voice"
    assert data["language"] == "es"


def test_patch_voice(client, session, voice_model):
    response = client.patch(f"/api/v2/voices/{voice_model.id}", json={
        "preview_text": "New preview text"
    })
    assert response.status_code == 200
    data = response.json()
    assert data["preview_text"] == "New preview text"


def test_create_preset_voice_with_voice_preset(client, session):
    """The preset picker sends `voice_preset`; create declared
    extra="forbid" without the field, so picking a preset 422ed."""
    response = client.post("/api/v2/voices", json={
        "name": "Preset Voice",
        "type": "qwen3_preset",
        "voice_preset": "friendly",
    })
    assert response.status_code == 200, response.text
    assert response.json()["voice_preset"] == "friendly"


def test_update_voice_preset_round_trips(client, session, voice_model):
    """Update also lacked the field and silently dropped it."""
    response = client.put(f"/api/v2/voices/{voice_model.id}", json={"voice_preset": "calm"})
    assert response.status_code == 200
    assert response.json()["voice_preset"] == "calm"


def test_patch_voice_still_ignores_explicit_nulls(client, session, voice_model):
    """The PUT/PATCH dedupe must preserve the one-line difference:
    PATCH strips nulls (leave alone), PUT stores them."""
    response = client.patch(f"/api/v2/voices/{voice_model.id}", json={"description": None})
    assert response.status_code == 200
    assert response.json()["description"] == voice_model.description


def test_delete_voice(client, session, voice_model):
    response = client.delete(f"/api/v2/voices/{voice_model.id}")
    assert response.status_code == 200
    # Verify it's gone
    response = client.get(f"/api/v2/voices/{voice_model.id}")
    assert response.status_code == 404


def test_voice_preview(client, session, voice_model, tts_capable):
    response = client.post(f"/api/v2/voices/{voice_model.id}/preview")
    assert response.status_code == 200
    data = response.json()
    assert data["voice_id"] == voice_model.id
    assert data["job_id"]

    from core.entities import Job
    job = session.get(Job, data["job_id"])
    assert job is not None
    # Was "image", with the comment "TTS runs on the image_worker adapter". That
    # was true of the code path and false of the capability: no provider image
    # had a text-to-speech node, so the job went to a worker that could not build
    # its graph. The dedicated TTS app is a different provider capability, so the
    # task type has to say so.
    assert job.task_type == "tts"
    metadata = job.metadata_ or {}
    assert metadata.get("type") == "voice_preview"
    assert metadata.get("voice_id") == voice_model.id


def test_voice_preview_missing_voice(client, tts_capable):
    response = client.post("/api/v2/voices/nonexistent-id/preview")
    assert response.status_code == 404


def test_voice_preview_refuses_when_no_provider_can_serve_tts(client, voice_model):
    """The failure this replaces: a job accepted, queued, and then died inside a
    container on a ComfyUI graph naming a node that was never installed. Now it
    is refused before a job row exists, with a message that says what to do."""
    response = client.post(f"/api/v2/voices/{voice_model.id}/preview")
    assert response.status_code == 400
    body = response.text.lower()
    assert "tts" in body
    assert "capabilit" in body, "the error should name the missing capability"


def test_voice_preview_no_preview_text(client, session):
    vm = VoiceModel(name="NoPreview", type="qwen3_tts")
    session.add(vm)
    session.commit()
    session.refresh(vm)
    response = client.post(f"/api/v2/voices/{vm.id}/preview")
    assert response.status_code == 400  # ComfyError raised for missing preview_text


def test_voice_presets_are_reachable(client):
    """`/presets` must be registered before `/{voice_id}`.

    Starlette matches in registration order. `[{voice_id}](#get)` was declared
    first, so `GET /api/v2/voices/presets` ran `get_voice("presets")` and
    answered 404 — the preset picker in the voice modal always failed. This
    pins the literal route ahead of the parameterized one.
    """
    response = client.get("/api/v2/voices/presets")
    assert response.status_code == 200
    presets = response.json()
    assert isinstance(presets, list)
    assert {p["id"] for p in presets} >= {"friendly", "calm", "storyteller"}
