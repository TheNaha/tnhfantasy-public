"""P1: cross-process NOTIFY reuses one connection instead of connect+close per event.

`_notify_sync` used to `psycopg2.connect(...)` … `close()` on every event.
`update_job` emits per progress frame and `provider_client._emit_phase` runs at
60 Hz, so a streaming reply cost ~60 TCP connects + auth + teardown per second.
The connection is now kept open and reused; a broken one is dropped and
reconnected on the next call. (Tests run on SQLite, where the real NOTIFY path is
never reached, so `_notify_sync` is exercised here against a fake psycopg2.)
"""
import pytest

import core.events as events


class _FakeCursor:
    def __init__(self, conn):
        self._conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        if self._conn.fail:
            raise RuntimeError("boom")
        self._conn.executed.append((sql, params))


class _FakeConn:
    def __init__(self):
        self.closed = False
        self.autocommit = False
        self.executed = []
        self.fail = False

    def cursor(self):
        return _FakeCursor(self)

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _reset_notify_conn(monkeypatch):
    monkeypatch.setattr(events, "_notify_conn", None)


def _install_fake_psycopg2(monkeypatch):
    conns = []

    def _fake_connect(_url):
        conn = _FakeConn()
        conns.append(conn)
        return conn

    monkeypatch.setattr(
        events, "psycopg2", type("P", (), {"connect": staticmethod(_fake_connect)})
    )
    return conns


def test_two_notifies_reuse_one_connection(monkeypatch):
    conns = _install_fake_psycopg2(monkeypatch)

    events._notify_sync("a")
    events._notify_sync("b")

    assert len(conns) == 1, "two NOTIFYs must reuse one connection, not reconnect"
    assert conns[0].closed is False
    assert conns[0].autocommit is True
    assert len(conns[0].executed) == 2


def test_a_broken_connection_is_dropped_and_reconnected(monkeypatch):
    conns = _install_fake_psycopg2(monkeypatch)

    events._notify_sync("a")
    conns[0].fail = True

    with pytest.raises(RuntimeError):
        events._notify_sync("b")

    assert conns[0].closed is True, "a broken connection must be closed"
    assert events._notify_conn is None, "a broken connection must be forgotten"

    events._notify_sync("c")
    assert len(conns) == 2, "the next NOTIFY reconnects"
    assert events._notify_conn is conns[1]
    assert conns[1].executed, "the new connection actually notified"


@pytest.mark.asyncio
async def test_notify_payload_carries_the_origin(monkeypatch):
    """F5: every NOTIFY names its emitting process so the listener can skip its
    own (with one worker the event was already broadcast in-process; re-emitting
    it would double every job event)."""
    import json

    captured = []
    monkeypatch.setattr(events, "_notify_sync", lambda payload: captured.append(payload))

    await events._notify_cross_process(events.EventType.JOB_COMPLETED, {"id": "job-1"})

    payload = json.loads(captured[-1])
    assert payload["origin"] == events.ORIGIN_ID
    assert payload["event"] == events.EventType.JOB_COMPLETED.value
    assert payload["job"] == {"id": "job-1"}
