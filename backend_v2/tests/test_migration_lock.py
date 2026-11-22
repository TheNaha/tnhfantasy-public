"""The migration runner's blocking-fallback path, which only a held lock reaches.

`run_migrations` first tries `pg_try_advisory_lock` and, when another process
holds it, falls back to `SET lock_timeout` plus a blocking `pg_advisory_lock` so a
rolling restart serialises instead of crashing. That fallback is the *only* path
a second process takes, and it was broken: PostgreSQL refuses a bind parameter in
`SET` (`syntax error at or near "$1"`), so the second process raised instead of
waiting. Nothing reached the branch in production (one process at a time) or in
the unit suite (SQLite skips the whole lock block), so it stayed latent until two
Postgres-gated modules migrated the same CI database under `-n auto`.

This holds the lock on one connection, starts the runner on another, and requires
it to still be waiting — then releases and requires it to finish cleanly.
"""

import os
import threading
import time

import pytest
from sqlalchemy import create_engine, text

from infrastructure.migrations import _MIGRATION_LOCK_KEY, run_migrations


def test_a_second_process_waits_for_the_migration_lock() -> None:
    url = os.environ.get("PGVECTOR_TEST_URL")
    if not url:
        pytest.skip("set PGVECTOR_TEST_URL to exercise the Postgres lock path")

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            if conn.dialect.name != "postgresql":
                pytest.skip("PGVECTOR_TEST_URL is not PostgreSQL")
    except Exception as exc:  # pragma: no cover - environment dependent
        engine.dispose()
        pytest.skip(f"could not reach PGVECTOR_TEST_URL: {exc}")

    holder = engine.connect()
    outcome: dict[str, object] = {}
    try:
        holder.execute(text("SELECT pg_advisory_lock(:k)"), {"k": _MIGRATION_LOCK_KEY})
        holder.commit()

        def _run() -> None:
            try:
                run_migrations(engine)
                outcome["ok"] = True
            except Exception as exc:  # noqa: BLE001 - reported to the assertion
                outcome["error"] = exc

        worker = threading.Thread(target=_run, name="migration-lock-test", daemon=True)
        worker.start()

        # Give the runner time to fail `pg_try_advisory_lock` and reach the
        # blocking wait. While we still hold the lock it cannot have finished,
        # so `is_alive` is the proof that the fallback path was entered rather
        # than a sleep-then-hope.
        deadline = time.monotonic() + 10.0
        while worker.is_alive() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert worker.is_alive(), (
            "run_migrations returned while the migration advisory lock was held; "
            "the blocking fallback was not taken"
        )

        holder.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _MIGRATION_LOCK_KEY})
        holder.commit()

        worker.join(timeout=120)
        assert not worker.is_alive(), "run_migrations did not finish after the lock was released"
    finally:
        try:
            holder.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _MIGRATION_LOCK_KEY})
            holder.commit()
        except Exception:  # pragma: no cover - lock hygiene
            pass
        holder.close()
        engine.dispose()

    assert "error" not in outcome, f"the waiting migration raised: {outcome.get('error')!r}"
    assert outcome.get("ok") is True
