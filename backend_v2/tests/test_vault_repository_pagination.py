"""The shared `paginate` helper and the six repositories that use it.

The rule the helper exists to hold: the ordering lives in the repository, and the
page is applied the same way everywhere. A repository that wrote its own
`select(...).order_by(...)` at the route would silently bypass any ordering the
repository grew later.
"""

from __future__ import annotations

import pytest
from sqlmodel import Session, SQLModel, create_engine
from sqlmodel.pool import StaticPool

from core.entities import (
    Character,
    Location,
    Lorebook,
    Persona,
    Scenario,
    World,
)
from infrastructure.repositories.character_repo import CharacterRepository
from infrastructure.repositories.location_repo import LocationRepository
from infrastructure.repositories.lorebook_repo import LorebookRepository
from infrastructure.repositories.pagination import paginate
from infrastructure.repositories.persona_repo import PersonaRepository
from infrastructure.repositories.scenario_repo import ScenarioRepository
from infrastructure.repositories.world_repo import WorldRepository

REPOS = [
    (PersonaRepository, Persona, "name"),
    (WorldRepository, World, "name"),
    (ScenarioRepository, Scenario, "name"),
    (LocationRepository, Location, "name"),
    (LorebookRepository, Lorebook, "name"),
]


@pytest.fixture(name="session")
def session_fixture():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


@pytest.mark.parametrize("repo_cls,entity,column", REPOS)
def test_every_vault_repository_pages_the_same_way(session, repo_cls, entity, column):
    """`list_page` returns the same rows as `list()` sliced, for all five."""
    for index in range(5):
        session.add(entity(name=f"{column}-{index}"))
    session.commit()

    repo = repo_cls(session)
    full = list(repo.list())
    assert [row.name for row in repo.list_page(limit=2, offset=0)] == [r.name for r in full[:2]]
    assert [row.name for row in repo.list_page(limit=2, offset=2)] == [r.name for r in full[2:4]]
    # Past the end is an empty page, not an error.
    assert list(repo.list_page(limit=2, offset=99)) == []


def test_character_repository_pages_by_sort_order_then_name(session):
    """Characters order by `(sort_order, name)`, and the page keeps that order."""
    session.add(Character(name="b", sort_order=1))
    session.add(Character(name="a", sort_order=1))
    session.add(Character(name="z", sort_order=0))
    session.commit()

    repo = CharacterRepository(session)
    assert [c.name for c in repo.list_page(limit=1, offset=0)] == ["z"]
    assert [c.name for c in repo.list_page(limit=2, offset=1)] == ["a", "b"]


def test_paginate_applies_offset_only_when_non_zero(session):
    """The first page keeps the query shape it had before the helper existed."""
    for index in range(3):
        session.add(Persona(name=f"p{index}"))
    session.commit()

    from sqlmodel import select

    stmt = select(Persona).order_by(Persona.name)
    assert [p.name for p in paginate(session, stmt, 2, 0)] == ["p0", "p1"]
    assert [p.name for p in paginate(session, stmt, 2, 1)] == ["p1", "p2"]