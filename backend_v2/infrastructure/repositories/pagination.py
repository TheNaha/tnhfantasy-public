"""Shared OFFSET paging for the World Vault repositories.

Six repositories (`character`, `location`, `lorebook`, `persona`, `scenario`,
`world`) each carried a byte-identical `list_page` — `select(...).order_by(...)`
then `.offset(offset).limit(limit)`. The copies had already started to drift (the
lorebook one lost its docstring), which is what copies of a *rule* do rather than
copies of a *shape*: the rule is "the ordering lives in the repository, not at the
route", and it has to hold for all six or the one that was edited alone stops
holding it.

Each repository keeps its own `select(...).order_by(...)` — the columns differ and
that is the part that is genuinely per-entity — and hands it here for the page.
"""

from __future__ import annotations

from typing import Sequence, TypeVar

from sqlmodel import Session

Row = TypeVar("Row")


def paginate(session: Session, stmt, limit: int, offset: int) -> Sequence[Row]:
    """Run `stmt` as one page and return the rows.

    `offset` is applied only when non-zero, matching what every caller did
    before: an explicit `OFFSET 0` is equivalent but it keeps the query plan of
    the common first-page request unchanged. `limit` is always applied — the
    routes validate `limit >= 1` long before this.
    """
    if offset:
        stmt = stmt.offset(offset)
    return session.exec(stmt.limit(limit)).all()
