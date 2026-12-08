"""Characterization tests for the shared vault CRUD tails (pass 2).

These pin the exact semantics the per-route copies had before adoption:
stamp-on-create, exclude-unset updates, world detach ordering vs
null-stripping, whitelist, transforms, skip-none fields, hook placement,
scrub-before-delete, and the `{"message": ...}` delete payloads. The
routes in personas/scenarios/locations/lorebooks/voices/worlds adopt
these helpers in the same pass; chats/stories keep bespoke bodies.
"""

import pytest
from pydantic import BaseModel

from api.routes.world_vault.crud_tails import (
    apply_update,
    delete_entity,
    get_or_404,
    persist_new,
)
from core.entities import Persona, World
from core.exceptions import NotFoundError


class _Update(BaseModel):
    name: str | None = None
    description: str | None = None
    world_id: str | None = None


def _seed(session, model, **kwargs):
    row = model(**kwargs)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def test_get_or_404_raises_with_label_and_id():
    with pytest.raises(NotFoundError) as excinfo:
        get_or_404(None, "Persona", "missing-id")
    assert "missing-id" in str(excinfo.value)


def test_persist_new_stamps_and_refreshes(client, session):
    persona = persist_new(session, Persona(name="New"))
    assert persona.created_at is not None
    assert persona.updated_at == persona.created_at
    assert persona.id


def test_persist_new_post_commit_hook_runs_after_refresh(client, session):
    seen = []
    persona = persist_new(
        session,
        Persona(name="Hooked"),
        post_commit=lambda s, e: seen.append(e.id),
    )
    assert seen == [persona.id]


def test_apply_update_exclude_unset_and_stamp(client, session):
    persona = _seed(session, Persona, name="Old", description="keep")
    before = persona.updated_at
    apply_update(session, persona, _Update(name="New"))
    assert persona.name == "New"
    assert persona.description == "keep"  # unset field untouched
    assert persona.updated_at >= before


def test_apply_update_stores_explicit_null_by_default(client, session):
    persona = _seed(session, Persona, name="Old", description="written")
    apply_update(session, persona, _Update(description=None))
    assert persona.description is None


def test_apply_update_strip_none_leaves_null_fields_alone(client, session):
    persona = _seed(session, Persona, name="Old", description="written")
    apply_update(session, persona, _Update(description=None), strip_none=True)
    assert persona.description == "written"


def test_apply_update_allowed_whitelist_and_transforms(client, session):
    persona = _seed(session, Persona, name="Old", description="d")
    apply_update(
        session,
        persona,
        _Update(name="  padded  ", description="x"),
        allowed={"name"},
        transforms={"name": lambda v: v.strip()},
    )
    assert persona.name == "padded"
    assert persona.description == "d"  # not whitelisted


def test_apply_update_world_detach_fires_before_strip(client, session):
    # Persona has no world_id (personas are world-less); use Scenario,
    # which carries the FK the ordering guarantee is about.
    from core.entities import Scenario
    from services.world_ownership import shared_bucket

    world = _seed(session, World, name="W1")
    scenario = _seed(
        session,
        Scenario,
        name="S",
        prompt_template="x",
        world_id=world.id,
    )
    # Explicit null world_id detaches even under strip_none (characters
    # PATCH ordering): apply_world_id consumes it before stripping.
    # Membership is mandatory (NOT NULL), so "detach" lands in the shared
    # bucket — the ordering property is what matters: if stripping ran
    # first, the scenario would still point at W1.
    apply_update(
        session,
        scenario,
        _Update(world_id=None, description=None),
        world=True,
        strip_none=True,
    )
    assert scenario.world_id == shared_bucket(session).id
    assert scenario.world_id != world.id


def test_apply_update_hooks_order(client, session):
    persona = _seed(session, Persona, name="Old")
    order = []
    apply_update(
        session,
        persona,
        _Update(name="New"),
        before_apply=lambda s, e, d: order.append("before"),
        after_add=lambda s, e, d: order.append("after_add"),
        post_commit=lambda s, e, d: order.append("post"),
    )
    assert order == ["before", "after_add", "post"]
    assert persona.name == "New"


def test_delete_entity_scrubs_and_returns_message(client, session):
    persona = _seed(session, Persona, name="Bye")
    result = delete_entity(session, persona, kind="persona", label="Persona")
    assert result == {"message": "Persona deleted"}
    assert session.get(Persona, persona.id) is None


def test_delete_entity_pre_delete_and_custom_result(client, session):
    persona = _seed(session, Persona, name="Bye2")
    calls = []
    result = delete_entity(
        session,
        persona,
        kind=None,
        label="Persona",
        pre_delete=lambda s, e: calls.append(e.id),
        result={"deleted": True, "id": persona.id},
    )
    assert calls == [persona.id]
    assert result == {"deleted": True, "id": persona.id}
    assert session.get(Persona, persona.id) is None


def test_delete_entity_world_detach_path(client, session):
    """Worlds delete: detach (not scrub-kind 'world') via pre_delete."""
    world = _seed(session, World, name="Doomed")
    from services.world_ownership import detach_world

    result = delete_entity(
        session,
        world,
        kind=None,
        label="World",
        pre_delete=lambda s, e: detach_world(s, e.id),
    )
    assert result == {"message": "World deleted"}
    assert session.get(World, world.id) is None
