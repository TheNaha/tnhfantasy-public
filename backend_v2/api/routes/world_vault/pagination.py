"""The pagination contract for World Vault list routes that return bare arrays.

`branches` and `memories` both return a bare JSON array because that is the
shape their frontend callers iterate (`useBranches.js` reads
`Array.isArray(query.data)`; the memories page maps the array directly).
Wrapping either in an envelope is a contract change, so pagination is advertised
in headers instead — and the four header names are one contract, not two.
"""

from fastapi import Response


def set_pagination_headers(
    response: Response, *, total: int, limit: int, offset: int
) -> None:
    """Advertise truncation on a bare-array list response.

    `X-Has-More` is derived from `total`, so a client can always tell a
    truncated page from a complete one without counting rows.
    """
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Limit"] = str(limit)
    response.headers["X-Offset"] = str(offset)
    response.headers["X-Has-More"] = "true" if offset + limit < total else "false"
