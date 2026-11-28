"""The pagination contract for World Vault list routes that return bare arrays.

`branches` and `memories` both return a bare JSON array because that is the
shape their frontend callers iterate (`useBranches.js` reads
`Array.isArray(query.data)`; the memories page maps the array directly).
Wrapping either in an envelope is a contract change, so pagination is advertised
in headers instead — and the four header names are one contract, not two.

That contract is implemented once, in `list_pagination.set_page_headers`. This
module used to write the same four headers itself, with a different `X-Has-More`
predicate (`offset + limit < total` instead of `offset + returned < total`), so
"one contract" had two definitions that could drift. A delegation keeps the
call sites and the names while removing the second copy.
"""

from fastapi import Response

from api.routes.world_vault.list_pagination import set_page_headers


def set_pagination_headers(
    response: Response, *, total: int, limit: int, offset: int
) -> None:
    """Advertise truncation on a bare-array list response.

    `X-Has-More` is derived from the rows the page actually returned, so a client
    can always tell a truncated page from a complete one without counting rows,
    and a last page that is short of `limit` is not reported as having more.
    """
    returned = max(0, min(limit, total - offset))
    set_page_headers(response, total=total, limit=limit, offset=offset, returned=returned)
