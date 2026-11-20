from sqlmodel import Session, select

from core.entities import Prompt


class PromptRepository:
    def __init__(self, session: Session):
        self.session = session

    def get_favorite_prompts(self, limit: int = 50) -> list[Prompt]:
        stmt = select(Prompt).where(Prompt.favorite == True).order_by(Prompt.usage_count.desc()).limit(limit)
        return self.session.exec(stmt).all()

    def get_top_prompts(self, limit: int = 50) -> list[Prompt]:
        stmt = select(Prompt).order_by(Prompt.usage_count.desc()).limit(limit)
        return self.session.exec(stmt).all()

    def get_all_prompts(self) -> list[Prompt]:
        return self.session.exec(select(Prompt)).all()

    def get(self, prompt_id: str) -> Prompt | None:
        return self.session.get(Prompt, prompt_id)
