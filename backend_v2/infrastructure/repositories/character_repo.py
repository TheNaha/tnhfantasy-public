from __future__ import annotations

from sqlalchemy import func
from sqlmodel import Session, select

from core.entities import Character
from core.sql_search import LIKE_ESCAPE_CHAR, like_contains
from infrastructure.repositories.pagination import paginate


class CharacterRepository:
    def __init__(self, session: Session):
        self.session = session

    def list(self, world_id: str | None = None) -> list[Character]:
        stmt = select(Character)
        if world_id:
            stmt = stmt.where(Character.world_id == world_id)
        return self.session.exec(stmt.order_by(Character.sort_order, Character.name)).all()

    def list_page(self, limit: int, offset: int, world_id: str | None = None) -> list[Character]:
        """One page, ordered the same way `list()` is.

        The ordering lives here rather than at the route: a route that wrote its
        own `select(...).order_by(...)` would silently bypass any filter or
        ordering this repository grew later. `paginate` only applies the page.
        """
        stmt = select(Character)
        if world_id:
            stmt = stmt.where(Character.world_id == world_id)
        stmt = stmt.order_by(Character.sort_order, Character.name)
        return paginate(self.session, stmt, limit, offset)

    def get(self, character_id: str) -> Character | None:
        return self.session.get(Character, character_id)

    def search(self, query: str, limit: int = 10) -> list[Character]:
        pattern = like_contains(query.lower())
        stmt = select(Character).where(
            func.lower(Character.name).like(pattern, escape=LIKE_ESCAPE_CHAR)
            | func.lower(Character.description).like(pattern, escape=LIKE_ESCAPE_CHAR)
        ).limit(limit)
        return self.session.exec(stmt).all()

