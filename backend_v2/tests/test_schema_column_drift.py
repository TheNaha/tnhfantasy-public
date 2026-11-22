"""Every column a SQLModel declares must exist on the migrated Postgres.

`tests/test_migration_indexes_exist.py` exists because fourteen migrations
recorded themselves applied and did nothing. This is the same failure mode one
level down, for **columns**, and it has already happened in production:
`schema_migrations` says `092_revisions_carry_beats` ran, `steps.py` says the
step adds `story_chapter_revisions.beats`, and the column is not there. Because
`StoryChapterRevision` declares `beats`, every read of that model names the
column and fails with `UndefinedColumn` — listing or creating chapter revisions
is unreachable, and no existing test can see it, because the unit suite runs on
a throwaway SQLite where `create_all` builds the table from the model.

So this asserts the *effect*: run the application's own `create_all` +
`run_migrations` against a real Postgres, then require every column of every
`table=True` model to be present in the database. A migration that records
itself applied without doing its work, or a restore that drops a column the
version table still claims, fails here instead of at the first request.

The direction matters. Model columns missing from the database break queries;
extra database columns that no model declares (the generated `jobs.prompt_tsv`,
the legacy `lorebooks.entries` and `providers.container_config`) are harmless
and are deliberately not checked — a guard that fails on an intentional legacy
column is a guard that gets deleted.

Two tables are exempt, and only these: `lorebooks` and `lorebook_entries`.
`tests/test_pgvector_integration.py` DROPs and recreates exactly those two per
test on the same `PGVECTOR_TEST_URL`, and CI runs everything under `-n auto` on
one Postgres, so an inspection that lands in its drop window reports a table
"absent" that is absent only because another test is mid-fixture. A guard that
cries wolf is a guard that gets deleted; those two tables are covered by that
suite's own assertions instead.
"""

import os

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlmodel import SQLModel

from core import entities as _entities  # noqa: F401  (registers every table)
from infrastructure.migrations import run_migrations

#: The two tables `tests/test_pgvector_integration.py` drops and recreates per
#: test on the same database. See the module docstring.
_OWNED_BY_PGVECTOR_SUITE = {"lorebooks", "lorebook_entries"}


@pytest.fixture(scope="module")
def migrated_engine():
    """A Postgres migrated by the app's own startup path, or skip."""
    url = os.environ.get("PGVECTOR_TEST_URL")
    if not url:
        pytest.skip("set PGVECTOR_TEST_URL to assert against a real Postgres")

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            if conn.dialect.name != "postgresql":
                # `pytest.skip` raises `Skipped` (a BaseException), so the
                # `except Exception` below would not run; dispose here or this
                # path leaks the pool.
                engine.dispose()
                pytest.skip("PGVECTOR_TEST_URL is not PostgreSQL")
    except Exception as exc:  # pragma: no cover - environment dependent
        engine.dispose()
        pytest.skip(f"could not reach PGVECTOR_TEST_URL: {exc}")

    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        # Serialised across xdist workers: the sibling Postgres suite creates the
        # same schema on the same database, and two concurrent `create_all` calls
        # race on pg_type (see tests/pg_setup.py). `run_migrations` takes its own
        # advisory lock, so this one is released first.
        from pg_setup import create_all_locked

        create_all_locked(engine)
        run_migrations(engine)
    except Exception as exc:  # pragma: no cover - environment dependent
        engine.dispose()
        pytest.skip(f"could not migrate PGVECTOR_TEST_URL: {exc}")

    try:
        yield engine
    finally:
        engine.dispose()


def test_every_model_column_exists(migrated_engine) -> None:
    """No model may name a column the database lacks."""
    inspector = inspect(migrated_engine)
    existing_tables = set(inspector.get_table_names())

    missing: list[str] = []
    for table_name, table in sorted(SQLModel.metadata.tables.items()):
        if table_name in _OWNED_BY_PGVECTOR_SUITE:
            continue
        if table_name not in existing_tables:
            missing.append(f"{table_name} (whole table absent)")
            continue
        db_columns = {column["name"] for column in inspector.get_columns(table_name)}
        for column_name in sorted(table.columns.keys()):
            if column_name not in db_columns:
                missing.append(f"{table_name}.{column_name}")

    assert not missing, (
        "these columns are declared on a SQLModel table but do not exist in the "
        "migrated Postgres. A migration recorded itself applied without doing "
        "its work, or a restore/hand-edit dropped a column the version table "
        "still claims. Every query touching the model fails with "
        "UndefinedColumn until a repair migration re-adds them:\n  "
        + "\n  ".join(missing)
    )
