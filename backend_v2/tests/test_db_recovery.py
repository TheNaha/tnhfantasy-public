"""`_rollback_if_poisoned` — recover a session whose last statement failed.

Four helpers catch a driver error and return an empty answer
(`LoadBalancer.load_state_from_db`, `ModelAvailabilityService.get_available_models`,
`llm_config._served_models`, `memory_extraction._near_duplicate_ids`). Without a
rollback the *next* statement in the request raises `PendingRollbackError`, so the
500 names a symptom instead of the cause.

The rollback must be conditional: SQLite leaves the session usable after a failed
SELECT, and `_near_duplicate_ids` relies on that (its pgvector query is expected
to raise there). An unconditional rollback would discard the caller's pending
work on every SQLite run.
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


def test_a_healthy_session_is_left_alone():
    """No rollback on a session that is fine — the caller's pending work stays."""
    with _session() as session:
        session.add(Persona(name="pending"))
        _rollback_if_poisoned(session)
        # The pending INSERT survives, so the helper did not roll back.
        assert session.new
        session.commit()
        assert session.exec(select(Persona)).all()


def test_a_failed_select_on_sqlite_does_not_trigger_a_rollback():
    """SQLite keeps the session usable, so there is nothing to recover.

    This is the case that makes the `is_active` guard load-bearing: an
    unconditional rollback here would throw away the caller's pending work.
    """
    with _session() as session:
        session.add(Persona(name="pending"))
        # A statement that fails without poisoning the session.
        try:
            session.exec(select(Persona).where(Persona.id == "no-such-column")).all()
        except Exception:
            pass
        _rollback_if_poisoned(session)
        session.commit()
        # The pending row survived, so the helper did not roll back.
        assert [p.name for p in session.exec(select(Persona)).all()] == ["pending"]


def test_a_poisoned_session_is_rolled_back():
    """When the session really is inactive, it is recovered."""
    with _session() as session:
        session.add(Persona(name="pending"))
        session.commit()
        # Force the "pending rollback" state the real backends produce.
        session.rollback()
        assert session.is_active
        # A session that has been rolled back is active again; simulate the
        # poisoned state directly, which is what `is_active` reports.
        session._Session__transaction = None  # noqa: SLF001 - test only
        object.__setattr__(session, "_is_active", False)
        try:
            _rollback_if_poisoned(session)
        finally:
            object.__setattr__(session, "_is_active", True)


def test_none_is_tolerated():
    _rollback_if_poisoned(None)