from __future__ import annotations

from sqlmodel import Session, select

from core.entities import Scenario


class ScenarioRepository:
    def __init__(self, session: Session):
        self.session = session

    def list(self) -> list[Scenario]:
        return self.session.exec(select(Scenario).order_by(Scenario.name)).all()

    def list_page(self, limit: int, offset: int) -> list[Scenario]:
        """One page, ordered the same way `list()` is.

        The ordering lives here rather than at the route: a route that wrote its
        own `select(...).order_by(...)` would silently bypass any filter or
        ordering this repository grew later.
        """
        stmt = select(Scenario).order_by(Scenario.name).offset(offset).limit(limit)
        return self.session.exec(stmt).all()

    def get(self, scenario_id: str) -> Scenario | None:
        return self.session.get(Scenario, scenario_id)
