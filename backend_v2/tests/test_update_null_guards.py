"""An explicit `null` for a NOT NULL column is a client bug: 422, never a 500.

The update models declare every column `X | None = None` so a PATCH body can
name one field. That shape also accepts `{"name": null}`, which reached
`setattr`/`commit()` and raised `IntegrityError` — a 500 on an unauthenticated
API, after which the session needed a rollback. `locations.py` had the guard;
the sibling resources did not.
"""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine
from sqlmodel.pool import StaticPool

from api.deps import get_session
from api.main import app
from core.entities import Character, Chat, Persona, Scenario, VoiceModel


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


def test_character_update_still_allows_clearing_a_nullable_field(client, session):
    char = _seed(session, Character, name="Clearable", description="written")
    response = client.put(f"/api/v2/characters/{char.id}", json={"description": None})
    assert response.status_code == 200, response.text
    session.refresh(char)
    assert char.description is None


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
