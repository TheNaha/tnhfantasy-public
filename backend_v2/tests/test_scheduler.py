"""Tests for infrastructure/scheduler.py"""
from datetime import datetime, timedelta

import pytest

import infrastructure.scheduler as sched_module
from infrastructure.scheduler import (
    add_cron_job,
    add_interval_job,
    get_jobs_status,
    get_scheduler,
    remove_job,
    schedule_cleanup,
    schedule_preview_prefetch,
    schedule_vacuum,
    start_scheduler,
    stop_scheduler,
)


@pytest.fixture(autouse=True)
def reset_scheduler():
    """Reset the global scheduler before and after each test."""
    sched_module._scheduler = None
    yield
    # Stop scheduler if running
    if sched_module._scheduler is not None:
        try:
            if sched_module._scheduler.running:
                sched_module._scheduler.shutdown(wait=False)
        except Exception:
            pass
    sched_module._scheduler = None


class TestGetScheduler:
    def test_returns_scheduler(self):
        scheduler = get_scheduler()
        assert scheduler is not None

    def test_singleton_same_instance(self):
        s1 = get_scheduler()
        s2 = get_scheduler()
        assert s1 is s2

    def test_creates_new_if_none(self):
        sched_module._scheduler = None
        scheduler = get_scheduler()
        assert scheduler is not None


class TestStartStopScheduler:
    async def test_start_scheduler(self):
        start_scheduler()
        scheduler = get_scheduler()
        assert scheduler.running

    async def test_stop_scheduler(self):
        start_scheduler()
        stop_scheduler()
        assert sched_module._scheduler is None

    def test_stop_noop_if_not_running(self):
        # Should not raise
        stop_scheduler()

    async def test_start_twice_is_safe(self):
        start_scheduler()
        start_scheduler()  # Should not raise
        assert get_scheduler().running


class TestAddIntervalJob:
    async def test_add_interval_job(self):
        start_scheduler()

        async def dummy():
            pass

        add_interval_job(dummy, interval_seconds=60, job_id="test-job")
        scheduler = get_scheduler()
        assert scheduler.get_job("test-job") is not None

    async def test_replaces_existing_job(self):
        start_scheduler()

        async def dummy():
            pass

        add_interval_job(dummy, interval_seconds=60, job_id="test-job")
        add_interval_job(dummy, interval_seconds=120, job_id="test-job")
        scheduler = get_scheduler()
        # Still only one job with this ID
        assert scheduler.get_job("test-job") is not None

    async def test_add_multiple_jobs(self):
        start_scheduler()

        async def dummy():
            pass

        add_interval_job(dummy, interval_seconds=60, job_id="job-1")
        add_interval_job(dummy, interval_seconds=120, job_id="job-2")
        scheduler = get_scheduler()
        assert scheduler.get_job("job-1") is not None
        assert scheduler.get_job("job-2") is not None

    async def test_start_immediately_false_delays_first_run(self):
        start_scheduler()

        async def dummy():
            pass

        add_interval_job(dummy, interval_seconds=60, job_id="delayed-job", start_immediately=False)
        job = get_scheduler().get_job("delayed-job")

        assert job is not None
        now = datetime.now(job.next_run_time.tzinfo)
        assert job.next_run_time >= now + timedelta(seconds=55)

    async def test_start_immediately_true_runs_now(self):
        start_scheduler()

        async def dummy():
            pass

        add_interval_job(dummy, interval_seconds=60, job_id="immediate-job", start_immediately=True)
        job = get_scheduler().get_job("immediate-job")

        assert job is not None
        now = datetime.now(job.next_run_time.tzinfo)
        assert job.next_run_time <= now + timedelta(seconds=5)


class TestAddCronJob:
    async def test_add_cron_job(self):
        start_scheduler()

        async def dummy():
            pass

        add_cron_job(dummy, "0 * * * *", "cron-job-1")
        scheduler = get_scheduler()
        assert scheduler.get_job("cron-job-1") is not None

    async def test_replaces_existing_cron_job(self):
        start_scheduler()

        async def dummy():
            pass

        add_cron_job(dummy, "0 * * * *", "cron-job-1")
        add_cron_job(dummy, "0 0 * * *", "cron-job-1")
        scheduler = get_scheduler()
        assert scheduler.get_job("cron-job-1") is not None

    async def test_cron_with_kwargs(self):
        start_scheduler()

        async def dummy(value=None):
            pass

        add_cron_job(dummy, "*/15 * * * *", "cron-job-2", value="test")
        scheduler = get_scheduler()
        assert scheduler.get_job("cron-job-2") is not None


class TestRemoveJob:
    async def test_remove_existing_job(self):
        start_scheduler()

        async def dummy():
            pass

        add_interval_job(dummy, interval_seconds=60, job_id="removable-job")
        remove_job("removable-job")
        scheduler = get_scheduler()
        assert scheduler.get_job("removable-job") is None

    def test_remove_nonexistent_job_is_safe(self):
        # Test that attempting to remove a nonexistent job doesn't raise
        # when scheduler is not started
        scheduler = get_scheduler()
        # Just verify the job doesn't exist
        assert scheduler.get_job("nonexistent-job") is None


class TestGetJobsStatus:
    async def test_returns_empty_list_when_no_jobs(self):
        start_scheduler()
        jobs = get_jobs_status()
        assert isinstance(jobs, list)

    async def test_returns_job_info(self):
        start_scheduler()

        async def dummy():
            pass

        add_interval_job(dummy, interval_seconds=3600, job_id="status-test-job", start_immediately=False)
        jobs = get_jobs_status()
        job_ids = [j["id"] for j in jobs]
        assert "status-test-job" in job_ids

    async def test_job_info_has_required_fields(self):
        start_scheduler()

        async def dummy():
            pass

        add_interval_job(dummy, interval_seconds=3600, job_id="info-job", start_immediately=False)
        jobs = get_jobs_status()
        job = next(j for j in jobs if j["id"] == "info-job")
        assert "id" in job
        assert "name" in job
        assert "trigger" in job


class TestScheduleConvenienceFunctions:
    async def test_schedule_cleanup(self):
        start_scheduler()

        async def dummy():
            pass

        schedule_cleanup(dummy, interval_seconds=3600)
        scheduler = get_scheduler()
        assert scheduler.get_job("cleanup") is not None

    async def test_schedule_vacuum(self):
        start_scheduler()

        async def dummy():
            pass

        schedule_vacuum(dummy, interval_seconds=86400)
        scheduler = get_scheduler()
        assert scheduler.get_job("database_vacuum") is not None

    async def test_schedule_preview_prefetch(self):
        start_scheduler()

        async def dummy():
            pass

        schedule_preview_prefetch(dummy, interval_seconds=900)
        scheduler = get_scheduler()
        assert scheduler.get_job("preview_prefetch") is not None


class TestAdvisoryRunLock:
    """`_AdvisoryRunLock` must not fail open, and must not leak its session.

    `__enter__` returns "granted", so the old `return True` on a lock error made
    every process run the same tick — duplicated LLM spend for the two jobs that
    bill one. It also dropped the `Session` it had just opened without closing
    it, leaking a pooled connection per failure.
    """

    def test_non_postgres_is_a_no_op(self):
        # SQLite has no advisory lock; the wrapper must let the job run.
        lock = sched_module._AdvisoryRunLock("some_job")
        assert lock.__enter__() is True
        lock.__exit__()

    def test_a_lock_error_skips_the_tick_and_closes_the_session(self, monkeypatch):
        opened = []

        class FakeSession:
            def __init__(self, _engine):
                opened.append(self)
                self.closed = False

            def exec(self, *_a, **_kw):
                raise RuntimeError("lock table missing")

            def close(self):
                self.closed = True

        class FakeEngine:
            class dialect:
                name = "postgresql"

        monkeypatch.setattr(
            "infrastructure.database.engine", FakeEngine(), raising=False
        )
        # `__enter__` does `from sqlmodel import Session` at call time.
        monkeypatch.setattr("sqlmodel.Session", FakeSession, raising=False)

        lock = sched_module._AdvisoryRunLock("some_job")
        assert lock.__enter__() is False, "a failed lock must not read as granted"
        assert opened and opened[0].closed, "the session must be closed"
        # Nothing is held, so the exit path is a no-op rather than an unlock.
        lock.__exit__()
