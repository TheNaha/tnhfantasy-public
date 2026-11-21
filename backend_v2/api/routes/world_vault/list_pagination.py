"""Shared pagination for the World Vault collection-list endpoints.

These routes return a **bare JSON array** today, and every frontend caller reads
it that way (`useCharacters()` does `data: characters = []`; the pages `.map` /
`.filter` the array directly). Wrapping them in an envelope would be a breaking
change, so — exactly like `memories` and `branches` — pagination is offered as
**optional query parameters that default to "return everything"**, and the
truncation is advertised in response headers when a caller asks for a page.

Why it exists at all: 9 of the 11 World Vault collection lists read the whole
table on every request (`character_repo.list()` → `select(Character).all()`, and
the same shape in the persona / location / scenario / world / lorebook / voice /
collection / agent repos). A vault with a few thousand characters re-reads,
re-serialises and re-ships every row for every page load of every page that
lists them. That is invisible at 20 characters and is a multi-second response at
3,000.

The default is deliberately the whole table. A page that starts passing `limit`
gets a smaller response plus the headers that say what it is missing; a page
that does not is unaffected. Adopting pagination per page is a frontend change,
and doing it in the same commit would make the two halves impossible to review
apart.
"""

from __future__ import annotations

from typing import Sequence

from fastapi import Query, Response
from fastapi.exceptions import RequestValidationError
from sqlmodel import Session, select

# A ceiling, not a default. A caller that passes `limit` gets at most this many
# rows; a caller that passes nothing gets the whole table (see the module
# docstring). 200 is well above any page size the UI uses today (the largest is
# the chat sidebar at 50) and well below what a picker needs to page through.
MAX_PAGE_SIZE = 200


def page_params(
    limit: int | None = Query(
        default=None,
        ge=1,
        le=MAX_PAGE_SIZE,
        description=(
            f"Rows to return (max {MAX_PAGE_SIZE}). Omit for the whole list, "
            "which is the historical behaviour."
        ),
    ),
    offset: int = Query(default=0, ge=0, description="Rows to skip."),
) -> tuple[int | None, int]:
    """Read the optional `limit`/`offset` pair.

    Declared once so every list route advertises the same bounds in the OpenAPI
    schema instead of repeating `Query(default=None, ge=1, le=MAX_PAGE_SIZE)` in
    each signature.
    """
    return limit, offset


def paginate(
    session: Session,
    statement,
    *,
    model: type,
    limit: int | None,
    offset: int,
) -> Sequence:
    """Apply `limit`/`offset` to a `select(Model)` statement.

    Returns the whole result set when `limit` is `None`, which keeps the default
    path byte-identical to the unpaginated `.all()` it replaces.
    """
    if limit is None:
        return session.exec(statement).all()
    return session.exec(statement.limit(limit).offset(offset)).all()


def total_rows(session: Session, model: type, *where) -> int:
    """`SELECT count(*)` for the same filter the list statement carries.

    Only called when a caller asked for a page, so the extra round trip is paid
    by the caller that needs `X-Total-Count` and by nobody else.
    """
    from sqlalchemy import func

    stmt = select(func.count()).select_from(model)
    for clause in where:
        stmt = stmt.where(clause)
    return session.exec(stmt).one()


def set_page_headers(
    response: Response,
    *,
    total: int,
    limit: int | None,
    offset: int,
    returned: int,
) -> None:
    """Advertise a truncation. A no-op when the caller asked for everything.

    `X-Has-More: false` on an unpaginated response would be a lie about a page
    that does not exist, so the headers appear only alongside a real `limit`.
    """
    if limit is None:
        # `offset` without `limit` is a caller bug, and silently returning the
        # whole table from row 0 makes it invisible: every page looks identical
        # and there is no header to say why. Refuse it at the edge instead.
        if offset:
            raise RequestValidationError(
                [{"loc": ("query", "offset"), "msg": "offset requires limit", "type": "value_error"}]
            )
        return
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Limit"] = str(limit)
    response.headers["X-Offset"] = str(offset)
    response.headers["X-Has-More"] = "true" if offset + returned < total else "false"
