"""Serialised schema setup for the Postgres-gated suites.

Two modules build the schema on the same `PGVECTOR_TEST_URL`:
`test_migration_indexes_exist.py` and `test_schema_column_drift.py`. CI runs the
suite under `-n auto`, so both can call `SQLModel.metadata.create_all(engine)`
against one database at the same time — and `create_all` is *not* atomic across
processes. Both workers inspect the same missing tables, both try to create
them, and one loses the race:

    psycopg.errors.UniqueViolation: duplicate key value violates unique
    constraint "pg_type_typname_nsp_index"

Whichever module loses used to `pytest.skip`, so a crashed setup read as "this
environment cannot migrate" and the Postgres-gated coverage quietly vanished.
`run_migrations` already serialises itself with a Postgres advisory lock; this
helper puts the same kind of lock around the `create_all` that precedes it, so
both modules queue instead of colliding.

The lock is released before the caller runs migrations: `run_migrations` takes
its own session-scoped lock, and holding this one across that call would
deadlock two processes on two different connections.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlmodel import SQLModel

# Any stable 64-bit constant. Deliberately different from the migration runner's
# key so the two do not interact.
TEST_SETUP_LOCK_KEY = 5_517_220_091_334_811_002


def create_all_locked(engine) -> None:
    """`SQLModel.metadata.create_all`, serialised across xdist workers."""
    with engine.connect() as conn:
        conn.execute(
            text("SELECT pg_advisory_lock(:key)"), {"key": TEST_SETUP_LOCK_KEY}
        )
        try:
            SQLModel.metadata.create_all(engine)
        finally:
            conn.execute(
                text("SELECT pg_advisory_unlock(:key)"), {"key": TEST_SETUP_LOCK_KEY}
            )
            conn.commit()
