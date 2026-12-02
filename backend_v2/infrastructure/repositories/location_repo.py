from __future__ import annotations

from sqlmodel import Session, select

from core.entities import Location
from infrastructure.repositories.pagination import paginate


class LocationRepository:
    def __init__(self, session: Session):
        self.session = session

    def list(self) -> list[Location]:
        return self.session.exec(select(Location).order_by(Location.name)).all()

    def list_page(self, limit: int, offset: int) -> list[Location]:
        """One page, ordered the same way `list()` is.

        The ordering lives here rather than at the route: a route that wrote its
        own `select(...).order_by(...)` would silently bypass any filter or
        ordering this repository grew later. `paginate` only applies the page.
        """
        stmt = select(Location).order_by(Location.name)
        return paginate(self.session, stmt, limit, offset)

    def get(self, location_id: str) -> Location | None:
        return self.session.get(Location, location_id)

