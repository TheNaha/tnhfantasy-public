"""`_rollback_if_poisoned` — recover a session whose last statement failed.

Four helpers catch a driver error and return an empty answer
(`LoadBalancer.load_state_from_db`, `ModelAvailabilityService.get_available_models`,
`llm_config` role resolution, `memory_extraction._near_duplicate_ids`). Without a
rollback the *next* statement in the request raises `PendingRollbackError`
(Postgres: `InFailedSqlTransaction`), so the 500 names a symptom instead of the
cause.

`Session.is_active` is NOT the predicate — it reports the "partial rollback"
state from a failed *flush*, and a failed SELECT leaves the transaction ACTIVE.
The dialect decides: Postgres must roll back, SQLite must not (its session stays
usable, and `_near_duplicate_ids` relies on that because its pgvector query is
expected to raise there).
"""

from __future__ import annotations

from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool

from core.entities import Persona
from infrastructure.db_recovery import _rollback_if_poisoned


def _session() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return Session(engine)


class _RecordingSession:
    """A stand-in for a Postgres session whose transaction is aborted."""

    def __init__(self, dialect_name: str, *, in_transaction: bool = True):
        self._dialect_name = dialect_name
        self._in_transaction = in_transaction
        self.rolled_back = False

    def get_bind(self):
        return type("_Bind", (), {"dialect": type("_Dialect", (), {"name": self._dialect_name})()})()

    def in_transaction(self) -> bool:
        return self._in_transaction

    def rollback(self) -> None:
        self.rolled_back = True
        self._in_transaction = False


def test_a_postgres_session_is_rolled_back():
    """The case that matters: Postgres aborts the transaction on a failed SELECT."""
    session = _RecordingSession("postgresql")
    _rollback_if_poisoned(session)
    assert session.rolled_back, "Postgres must roll back or the next statement raises"


def test_a_sqlite_session_is_left_alone():
    """SQLite keeps the session usable, so there is nothing to recover.

    This is what makes the dialect check load-bearing: an unconditional rollback
    here would throw away the caller's pending work on every SQLite run.
    """
    session = _RecordingSession("sqlite")
    _rollback_if_poisoned(session)
    assert not session.rolled_back


def test_a_session_with_no_transaction_is_left_alone():
    session = _RecordingSession("postgresql", in_transaction=False)
    _rollback_if_poisoned(session)
    assert not session.rolled_back


def test_none_is_tolerated():
    _rollback_if_poisoned(None)


def test_a_healthy_sqlite_session_keeps_its_pending_work():
    """No rollback on a session that is fine — the caller's pending work stays."""
    with _session() as session:
        session.add(Persona(name="pending"))
        _rollback_if_poisoned(session)
        session.commit()
        assert [p.name for p in session.exec(select(Persona)).all()] == ["pending"]


def test_a_failed_select_on_sqlite_does_not_discard_pending_work():
    """SQLite leaves the session usable after a failed SELECT.

    `_near_duplicate_ids` depends on this: its pgvector query is expected to
    raise on SQLite, and the caller then goes on to `session.add(...)`/`commit()`.
    """
    with _session() as session:
        session.add(Persona(name="pending"))
        try:
            session.exec(select(Persona).where(Persona.id == "no-such-column")).all()
        except Exception:
            pass
        assert session.is_active, "SQLite must stay usable after a failed SELECT"
        _rollback_if_poisoned(session)
        session.commit()
        assert [p.name for p in session.exec(select(Persona)).all()] == ["pending"]
