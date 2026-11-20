from __future__ import annotations

from sqlmodel import Session

from core.entities import CharacterMemory


class CharacterMemoryRepository:
    def __init__(self, session: Session):
        self.session = session

    def get(self, memory_id: str) -> CharacterMemory | None:
        return self.session.get(CharacterMemory, memory_id)
