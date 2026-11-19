from __future__ import annotations

from sqlmodel import Session, select

from core.entities import Location


class LocationRepository:
    def __init__(self, session: Session):
        self.session = session

    def list(self) -> list[Location]:
        return self.session.exec(select(Location).order_by(Location.name)).all()

    def get(self, location_id: str) -> Location | None:
        return self.session.get(Location, location_id)

