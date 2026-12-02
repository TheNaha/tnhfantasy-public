"""Recover a session whose last statement failed.

A failed statement can leave a SQLAlchemy session unusable: on Postgres the
transaction is aborted, so every later statement raises
`InFailedSqlTransaction` (surfaced by SQLAlchemy as `PendingRollbackError`). A
helper that catches the driver error and returns an empty answer therefore turns
the *next* statement in the request into a 500 that names a symptom rather than
the cause.

The rollback is skipped on SQLite, and only there. The two backends disagree
about whether a failed SELECT poisons the transaction:

* Postgres aborts the transaction, so the session is unusable until it rolls
  back.
* SQLite leaves the session usable — measured: after an `OperationalError` from
  a `SELECT`, `is_active` stays `True` and a later `commit()` succeeds. An
  unconditional rollback there would discard the caller's pending work for no
  benefit, which matters for `memory_extraction._near_duplicate_ids`, whose
  pgvector query is *expected* to raise on SQLite.

`Session.is_active` is NOT the predicate. It reports the "partial rollback"
state produced by a failed *flush* (`self._transaction is None or
self._transaction.is_active`), and a failed SELECT leaves the transaction
ACTIVE — so gating on it is a no-op on Postgres, which is the backend this
exists for.
"""

from __future__ import annotations

from sqlmodel import Session

#: Dialects where a failed statement leaves the session usable.
_LENIENT_DIALECTS = frozenset({"sqlite"})


def _rollback_if_poisoned(session: Session | None) -> None:
    """Roll back `session` if a failed statement left it unusable.

    Never raises: this runs from an `except` block whose original error is the
    one worth reporting.
    """
    if session is None:
        return
    try:
        bind = session.get_bind()
        if bind is not None and bind.dialect.name in _LENIENT_DIALECTS:
            return
        # A session with no transaction cannot be poisoned, and rolling back
        # would only discard nothing.
        if session.in_transaction():
            session.rollback()
    except Exception:  # pragma: no cover - defensive
        pass
