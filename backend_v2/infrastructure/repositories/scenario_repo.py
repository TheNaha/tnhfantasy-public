from __future__ import annotations

from sqlmodel import Session, select

from core.entities import Scenario
from infrastructure.repositories.pagination import paginate


class ScenarioRepository:
    def __init__(self, session: Session):
        self.session = session

    def list(self) -> list[Scenario]:
        return self.session.exec(select(Scenario).order_by(Scenario.name)).all()

    def list_page(self, limit: int, offset: int) -> list[Scenario]:
        """One page, ordered the same way `list()` is.

        The ordering lives here rather than at the route: a route that wrote its
        own `select(...).order_by(...)` would silently bypass any filter or
        ordering this repository grew later. `paginate` only applies the page.
        """
        stmt = select(Scenario).order_by(Scenario.name)
        return paginate(self.session, stmt, limit, offset)

    def get(self, scenario_id: str) -> Scenario | None:
        return self.session.get(Scenario, scenario_id)
