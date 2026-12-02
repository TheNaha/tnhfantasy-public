from __future__ import annotations

from sqlmodel import Session, select

from core.entities import World
from infrastructure.repositories.pagination import paginate


class WorldRepository:
    def __init__(self, session: Session):
        self.session = session

    def list(self) -> list[World]:
        return self.session.exec(select(World).order_by(World.name)).all()

    def list_page(self, limit: int, offset: int) -> list[World]:
        """One page, ordered the same way `list()` is.

        The ordering lives here rather than at the route: a route that wrote its
        own `select(...).order_by(...)` would silently bypass any filter or
        ordering this repository grew later. `paginate` only applies the page.
        """
        stmt = select(World).order_by(World.name)
        return paginate(self.session, stmt, limit, offset)

    def get(self, world_id: str) -> World | None:
        return self.session.get(World, world_id)
