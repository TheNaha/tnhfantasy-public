"""Recover a session whose last statement failed.

A failed statement can leave a SQLAlchemy session in "pending rollback": every
later statement raises `PendingRollbackError` (Postgres:
`InFailedSqlTransaction`), so a helper that catches the driver error and returns
an empty answer turns the *next* statement in the request into a 500 that names
a symptom rather than the cause.

The rollback is conditional on `session.is_active` being false, because the two
backends disagree about whether a failed SELECT poisons the transaction:

* Postgres aborts the transaction, so the session is unusable until it rolls
  back.
* SQLite leaves the session usable (measured: after an `OperationalError` from a
  `SELECT`, `is_active` stays `True` and a later `commit()` succeeds). An
  unconditional rollback there would discard the caller's pending work for no
  benefit — which matters for `_near_duplicate_ids`, whose pgvector query is
  *expected* to raise on SQLite.
"""

from __future__ import annotations

from sqlmodel import Session


def _rollback_if_poisoned(session: Session | None) -> None:
    """Roll back `session` if a failed statement left it unusable.

    Never raises: this runs from an `except` block whose original error is the
    one worth reporting.
    """
    if session is None:
        return
    try:
        if not session.is_active:
            session.rollback()
    except Exception:  # pragma: no cover - defensive
        pass