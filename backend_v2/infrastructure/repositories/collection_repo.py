from typing import Any

from sqlalchemy import text
from sqlmodel import Session, select

from core.entities import Collection, CollectionImage


class CollectionRepository:
    def __init__(self, session: Session):
        self.session = session

    def list_collections_with_counts(
        self,
        workspace: str | None = None,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Collections with their image counts, newest first.

        `limit`/`offset` are applied in SQL rather than in Python: this query
        GROUPs every collection's images, so slicing the finished list would
        still have paid for the whole aggregation on every page.
        """
        query = text("""
            SELECT c.*, COUNT(ci.id) as image_count
            FROM collections c
            LEFT JOIN collection_images ci ON c.id = ci.collection_id
            WHERE (CAST(:workspace AS text) IS NULL OR c.workspace = CAST(:workspace AS text))
            GROUP BY c.id
            ORDER BY c.updated_at DESC
        """)
        params: dict[str, Any] = {"workspace": workspace}
        if limit is not None:
            # Bound parameters, not interpolation: `limit` is an int from the
            # route's Query(ge=1, le=MAX_PAGE_SIZE), and `::int` keeps Postgres
            # from inferring a type from the literal.
            query = text(
                str(query)
                + " LIMIT CAST(:limit AS int) OFFSET CAST(:offset AS int)"
            )
            params["limit"] = limit
            params["offset"] = offset
        result = self.session.execute(query, params)
        return [dict(row._mapping) for row in result]

    def count_collections(self, workspace: str | None = None) -> int:
        """Row count for the same filter `list_collections_with_counts` uses."""
        result = self.session.execute(
            text("""
                SELECT COUNT(*) FROM collections
                WHERE (CAST(:workspace AS text) IS NULL
                       OR workspace = CAST(:workspace AS text))
            """),
            {"workspace": workspace},
        )
        return int(result.scalar() or 0)

    def get_collection(self, collection_id: int) -> Collection | None:
        return self.session.get(Collection, collection_id)

    def create_collection(self, collection: Collection) -> Collection:
        self.session.add(collection)
        self.session.flush()
        return collection

    def update_collection(self, collection: Collection) -> Collection:
        self.session.add(collection)
        return collection

    def delete_collection(self, collection: Collection):
        self.session.execute(
            text("DELETE FROM collection_images WHERE collection_id = :id"),
            {"id": collection.id}
        )
        self.session.delete(collection)

    def get_collection_images(self, collection_id: int) -> list[CollectionImage]:
        stmt = select(CollectionImage).where(
            CollectionImage.collection_id == collection_id
        ).order_by(CollectionImage.added_at.desc())
        return self.session.exec(stmt).all()

    def get_collection_images_by_filenames(self, collection_id: int, filenames: list[str]) -> list[CollectionImage]:
        if not filenames:
            return []
        stmt = select(CollectionImage).where(
            CollectionImage.collection_id == collection_id,
            CollectionImage.image_filename.in_(filenames)
        )
        return self.session.exec(stmt).all()

    def add_collection_images(self, collection_images: list[CollectionImage]):
        if not collection_images:
            return
        self.session.add_all(collection_images)
        self.session.flush()

    def remove_collection_images(self, collection_id: int, filenames: list[str]) -> int:
        if not filenames:
            return 0
            
        from sqlalchemy import delete
        stmt = delete(CollectionImage).where(
            CollectionImage.collection_id == collection_id,
            CollectionImage.image_filename.in_(filenames)
        )
        result = self.session.execute(stmt)
        return result.rowcount

    def get_latest_collection_image(self, collection_id: int) -> CollectionImage | None:
        stmt = select(CollectionImage).where(
            CollectionImage.collection_id == collection_id
        ).order_by(CollectionImage.added_at.desc()).limit(1)
        return self.session.exec(stmt).first()

    def get_all_collections(self) -> list[Collection]:
        return self.session.exec(select(Collection)).all()

    def get_images_for_collections(self, collection_ids: list[int]) -> list[CollectionImage]:
        return self.session.exec(
            select(CollectionImage).where(CollectionImage.collection_id.in_(collection_ids))
        ).all()

    def get_collection_by_character_id(self, character_id: str) -> Collection | None:
        stmt = select(Collection).where(Collection.character_id == character_id)
        return self.session.exec(stmt).first()

    def get_collections_by_character_ids(self, character_ids: list[str]) -> list[Collection]:
        if not character_ids:
            return []
        stmt = select(Collection).where(Collection.character_id.in_(character_ids))
        return list(self.session.exec(stmt).all())
