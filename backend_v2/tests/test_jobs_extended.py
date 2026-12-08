"""Extended tests for api/routes/jobs.py"""
from sqlmodel import select

from core.entities import Job, JobStatus


class TestJobsRouteExtended:
    def test_validate_workflow(self, client, sample_workflow):
        response = client.post("/api/jobs/validate", json={"workflow": sample_workflow})
        assert response.status_code == 200

    def test_validate_invalid_workflow(self, client):
        response = client.post("/api/jobs/validate", json={"workflow": {}})
        assert response.status_code in (200, 400)

    def test_list_jobs_empty(self, client):
        response = client.get("/api/jobs")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, (list, dict))

    def test_list_jobs_after_create(self, client, sample_job_data):
        client.post("/api/generate", json=sample_job_data)
        response = client.get("/api/jobs")
        assert response.status_code == 200

    def test_get_job_queue(self, client):
        response = client.get("/api/jobs/queue")
        assert response.status_code == 200

    def test_queue_survives_a_null_prompt_in_metadata(self, client, session, sample_job_data):
        """B2: job metadata is a free-form dict; {"prompt": null} stored verbatim
        made `metadata_.get("prompt", "")[:50]` evaluate `None[:50]` and 500 the
        queue route the dashboard polls. A null prompt must render as "".
        """
        create = client.post("/api/generate", json=sample_job_data)
        job_id = create.json()["id"]
        job = session.get(Job, job_id)
        job.metadata_ = {"prompt": None}
        session.add(job)
        session.commit()

        response = client.get("/api/jobs/queue")
        assert response.status_code == 200

    def test_get_jobs_stats_summary(self, client):
        response = client.get("/api/jobs/stats/summary")
        assert response.status_code == 200

    def test_get_provider_costs_aggregates_whole_table(self, client, session):
        """F-11: the dashboard reduced the newest clamped page (200) and
        labelled it global. The aggregation must cover every row."""
        from datetime import datetime, timedelta, timezone

        t0 = datetime.now(timezone.utc)
        session.add_all([
            Job(task_type="image", status=JobStatus.COMPLETED, provider_id="p1",
                estimated_cost_cents=150, started_at=t0, completed_at=t0 + timedelta(seconds=30)),
            Job(task_type="image", status=JobStatus.FAILED, provider_id="p1",
                estimated_cost_cents=None),
            Job(task_type="tts", status=JobStatus.COMPLETED, provider_id=None,
                estimated_cost_cents=50),
        ])
        session.commit()

        response = client.get("/api/jobs/stats/costs")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["totals"] == {"jobs": 3, "completed": 2, "failed": 1, "cost_cents": 200}
        by_id = {p["provider_id"]: p for p in data["providers"]}
        assert by_id["p1"]["jobs"] == 2
        assert by_id["p1"]["cost_cents"] == 150
        assert abs(by_id["p1"]["avg_duration_seconds"] - 30.0) < 1.0
        assert by_id["unassigned"]["avg_duration_seconds"] is None

    def test_get_job_by_id(self, client, sample_job_data):
        create_response = client.post("/api/generate", json=sample_job_data)
        job_id = create_response.json()["id"]
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == job_id

    def test_get_nonexistent_job(self, client):
        response = client.get("/api/jobs/nonexistent-id")
        assert response.status_code == 404

    def test_retry_job(self, client, sample_job_data):
        create_response = client.post("/api/generate", json=sample_job_data)
        job_id = create_response.json()["id"]
        response = client.post(f"/api/jobs/{job_id}/retry")
        assert response.status_code in (200, 400, 422)

    def test_retry_failed_job_creates_new_job(self, client, session, sample_job_data):
        create_response = client.post("/api/generate", json=sample_job_data)
        job_id = create_response.json()["id"]

        # Mutate the job directly in the test session to simulate a terminal failure.
        real_job = session.get(Job, job_id)
        real_job.status = JobStatus.FAILED
        session.add(real_job)
        session.commit()

        response = client.post(f"/api/jobs/{job_id}/retry")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "success"
        assert data["new_job_id"] != job_id

    def test_double_retry_converges_on_one_job(self, client, session, sample_job_data):
        """Two retries of one FAILED job must not enqueue two paid copies.

        The submission service claims the original row with a conditional
        UPDATE; the second caller is handed the winner's job. Sequential
        here (no real concurrency harness) — the claim makes the second
        call deterministically converge either way.
        """
        create_response = client.post("/api/generate", json=sample_job_data)
        job_id = create_response.json()["id"]
        real_job = session.get(Job, job_id)
        real_job.status = JobStatus.FAILED
        session.add(real_job)
        session.commit()

        first = client.post(f"/api/jobs/{job_id}/retry")
        assert first.status_code == 200, first.text
        second = client.post(f"/api/jobs/{job_id}/retry")
        assert second.status_code == 200, second.text
        assert second.json()["new_job_id"] == first.json()["new_job_id"]

        # Exactly one retry copy exists.
        session.expire_all()
        copies = [
            j
            for j in session.exec(select(Job)).all()
            if (j.metadata_ or {}).get("diagnostics", {}).get("retry_of") == job_id
        ]
        assert len(copies) == 1

    def test_delete_job(self, client, sample_job_data, session):
        # Drive the job to a terminal state first: a freshly created job is
        # PENDING, and DELETE refuses a PENDING job because it is live work
        # (a worker is about to claim it, and deleting the row makes the worker
        # finish into nothing — see `JobService.delete_job`).
        from core.entities import Job, JobStatus

        create_response = client.post("/api/generate", json=sample_job_data)
        job_id = create_response.json()["id"]
        job = session.get(Job, job_id)
        job.status = JobStatus.COMPLETED
        session.add(job)
        session.commit()

        response = client.delete(f"/api/jobs/{job_id}")
        assert response.status_code in (200, 204)

    def test_delete_live_job_is_refused(self, client, sample_job_data):
        create_response = client.post("/api/generate", json=sample_job_data)
        job_id = create_response.json()["id"]
        response = client.delete(f"/api/jobs/{job_id}")
        assert response.status_code == 400
        assert client.get(f"/api/jobs/{job_id}").status_code == 200

    def test_delete_nonexistent_job(self, client):
        response = client.delete("/api/jobs/nonexistent-id")
        assert response.status_code in (200, 404)

    def test_clear_jobs(self, client):
        response = client.delete("/api/jobs")
        assert response.status_code == 200

    def test_delete_all_jobs(self, client):
        response = client.delete("/api/jobs")
        assert response.status_code in (200, 204)

    def test_create_multiple_jobs_and_list(self, client, sample_job_data):
        client.post("/api/generate", json=sample_job_data)
        client.post("/api/generate", json=sample_job_data)
        response = client.get("/api/jobs")
        assert response.status_code == 200
