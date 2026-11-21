"""`GET /providers/{id}/logs` must not read a failed query as "no failures".

The handler wrapped its two `select(Job)` queries in `except Exception` and fell
back to `recent_failures = []` / `recent_jobs = []`. `LogsTab.jsx` renders that
as *"No recent job failures on record for this provider."* — so a database
problem produced the single most reassuring sentence on a diagnostics page.
`query_error` is now carried in the response so the tab can say the lookup
failed instead.
"""
from sqlmodel import select

from core.entities import Job, JobStatus, Provider


def _provider(session):
    session.add(Provider(
        id="llm-logs",
        type="direct_url",
        worker_type="llm",
        enabled=True,
        priority=1,
        credentials={},
        config={},
    ))
    session.commit()


def test_logs_report_failures_normally(client, session):
    _provider(session)
    session.add(Job(
        id="job-failed",
        task_type="llm",
        status=JobStatus.FAILED,
        provider_id="llm-logs",
        error="boom",
    ))
    session.commit()

    resp = client.get("/api/v2/providers/llm-logs/logs")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["query_error"] is None
    assert [f["id"] for f in body["recent_failures"]] == ["job-failed"]


def test_a_failing_job_query_is_reported_not_swallowed(client, session, monkeypatch):
    _provider(session)

    real_exec = session.exec

    def exec_that_fails(self, statement, *args, **kwargs):
        # Only the Job selects should break; the provider lookup goes through
        # `ProviderRepository`'s own session and `status_service` builds its
        # card from the same session, so the failure has to be selective or
        # the whole route 500s and proves nothing.
        if "job" in str(statement).lower():
            raise RuntimeError("job table is gone")
        return real_exec(statement, *args, **kwargs)

    monkeypatch.setattr(type(session), "exec", exec_that_fails)

    resp = client.get("/api/v2/providers/llm-logs/logs")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["query_error"], "the failure must reach the client"
    assert "job table is gone" in body["query_error"]
    assert body["recent_failures"] == []


def test_unknown_provider_is_404(client):
    resp = client.get("/api/v2/providers/nope/logs")
    assert resp.status_code == 404
