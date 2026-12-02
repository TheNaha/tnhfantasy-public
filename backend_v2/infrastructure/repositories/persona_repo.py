from __future__ import annotations

from sqlmodel import Session, select

from core.entities import Persona
from infrastructure.repositories.pagination import paginate


class PersonaRepository:
    def __init__(self, session: Session):
        self.session = session

    def list(self) -> list[Persona]:
        return self.session.exec(select(Persona).order_by(Persona.name)).all()

    def list_page(self, limit: int, offset: int) -> list[Persona]:
        """One page, ordered the same way `list()` is.

        The ordering lives here rather than at the route: a route that wrote its
        own `select(...).order_by(...)` would silently bypass any filter or
        ordering this repository grew later. `paginate` only applies the page.
        """
        stmt = select(Persona).order_by(Persona.name)
        return paginate(self.session, stmt, limit, offset)

    def get(self, persona_id: str) -> Persona | None:
        return self.session.get(Persona, persona_id)
