from __future__ import annotations

from sqlmodel import Session, select

from core.entities import Lorebook
from infrastructure.repositories.pagination import paginate


class LorebookRepository:
    def __init__(self, session: Session):
        self.session = session

    def list(self) -> list[Lorebook]:
        stmt = select(Lorebook).order_by(Lorebook.name)
        return self.session.exec(stmt).all()

    def list_page(self, limit: int, offset: int) -> list[Lorebook]:
        """One page, ordered the same way `list()` is.

        The ordering lives here rather than at the route: a route that wrote its
        own `select(...).order_by(...)` would silently bypass any filter or
        ordering this repository grew later. `paginate` only applies the page.
        """
        stmt = select(Lorebook).order_by(Lorebook.name)
        return paginate(self.session, stmt, limit, offset)

    def get(self, lorebook_id: str) -> Lorebook | None:
        return self.session.get(Lorebook, lorebook_id)

