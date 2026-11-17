"""Guards shared by the World Vault update models.

An update model declares every column as `X | None = None` so a PATCH body can
carry one field, but that also accepts an **explicit** `null` for a column the
table declares NOT NULL. `setattr(row, name, None)` then reaches `commit()` and
raises `IntegrityError`, which surfaces as a 500 — and on Postgres leaves the
session needing a rollback.

`Locations` fixed this first with its own `after` validator; that copy now calls
the helper below, so the rule has one home and the other resources cannot drift
from it: an explicit null for a required column is a client bug and must be a
422.
"""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel


def reject_explicit_null(model: BaseModel, fields: Iterable[str]) -> None:
    """Raise `ValueError` (→ 422) when `fields` holds an explicit null.

    Only fields present in the request are checked: an omitted field is
    "leave alone", which is the whole point of the `| None = None` shape.
    """
    present = model.model_fields_set
    for field in fields:
        if field in present and getattr(model, field, None) is None:
            raise ValueError(f"{field} cannot be null")
