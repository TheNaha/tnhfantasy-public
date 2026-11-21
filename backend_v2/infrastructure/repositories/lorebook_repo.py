from __future__ import annotations

from sqlmodel import Session, select

from core.entities import Lorebook


class LorebookRepository:
    def __init__(self, session: Session):
        self.session = session

    def list(self) -> list[Lorebook]:
        stmt = select(Lorebook).order_by(Lorebook.name)
        return self.session.exec(stmt).all()

    def list_page(self, limit: int, offset: int) -> list[Lorebook]:
        """One page, ordered the same way `list()` is."""
        stmt = select(Lorebook).order_by(Lorebook.name).offset(offset).limit(limit)
        return self.session.exec(stmt).all()

    def get(self, lorebook_id: str) -> Lorebook | None:
        return self.session.get(Lorebook, lorebook_id)

