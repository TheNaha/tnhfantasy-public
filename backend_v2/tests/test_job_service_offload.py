"""The offloaded job reads, on the branch tests normally never take.

`JobService.list_jobs` and its siblings run their repository read on the
db-offload pool with a session of its own. The rest of the suite uses an
in-memory `StaticPool`, where `run_db` deliberately runs inline and
`_create_isolated_session` returns None — so the threaded branch, which is the
one production takes, was unexercised.
"""

import pytest
from sqlmodel import Session, SQLModel, create_engine

from core.entities import Job, JobStatus
from services.job_service import JobService


@pytest.fixture
def file_engine(tmp_path):
    """A file-backed SQLite engine: its pool is NOT `StaticPool`."""
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}")
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _point_the_pool_at(monkeypatch, engine):
    """Make `run_db` and `_create_isolated_session` see a multi-connection pool.

    Both read the module-level `infrastructure.database.engine`, which the test
    session replaces with an in-memory `StaticPool` engine. `monkeypatch`
    restores it.
    """
    import infrastructure.database as infra_db
    import infrastructure.db_executor as db_executor

    monkeypatch.setattr(infra_db, "engine", engine)
    monkeypatch.setattr(db_executor, "_executor_closed", False)


def test_list_jobs_offloads_to_a_second_session(file_engine, monkeypatch):
    _point_the_pool_at(monkeypatch, file_engine)
    with Session(file_engine) as session:
        session.add(Job(workflow={"1": {}}, status=JobStatus.PENDING, task_type="image"))
        session.commit()

        service = JobService(session)
        # Precondition: this engine is not the shared in-memory one, so the
        # isolated-session branch is the one under test.
        assert service._create_isolated_session() is not None

    import asyncio

    with Session(file_engine) as session:
        service = JobService(session)
        payload = asyncio.run(service.list_jobs(limit=10, offset=0))

    assert payload["total"] == 1
    assert payload["jobs"][0]["task_type"] == "image"


def test_failed_jobs_and_counts_offload_too(file_engine, monkeypatch):
    import asyncio

    _point_the_pool_at(monkeypatch, file_engine)

    with Session(file_engine) as session:
        session.add(Job(workflow={"1": {}}, status=JobStatus.FAILED, task_type="image", error="boom"))
        session.commit()

        service = JobService(session)
        jobs, total = asyncio.run(service.get_failed_jobs(limit=10))
        acknowledged = asyncio.run(service.count_acknowledged_failed())
        counts = asyncio.run(service.get_metadata_key_counts("task_type"))

    assert total == 1
    assert jobs[0]["status"] == JobStatus.FAILED.value
    assert acknowledged == 0
    assert counts == []
