"""The cross-process NOTIFY relay must survive a failed connect and reconnect.

`_run_notify_listener_sync` runs once in a worker thread. A Postgres restart,
or a connect attempted before Postgres was up, ended the thread and the task —
nothing restarted it, so with UVICORN_WORKERS > 1 the events emitted by the
other workers never reached this process's WebSocket clients again for the life
of the process, while HTTP kept answering normally. Nothing surfaced the
failure beyond one log line.
"""

from __future__ import annotations

import asyncio

import pytest

import api.routes.websocket as ws_module
from api.routes.websocket import WebSocketManager


@pytest.mark.asyncio
async def test_notify_listener_retries_a_failed_connect(monkeypatch):
    monkeypatch.setattr(ws_module, "NOTIFY_RECONNECT_INITIAL_SECONDS", 0.01)
    manager = WebSocketManager()
    manager._running = True

    attempts = []

    def _failing_listener(loop):
        attempts.append(1)
        raise RuntimeError("psycopg2 connect failed")

    monkeypatch.setattr(manager, "_run_notify_listener_sync", _failing_listener)

    task = asyncio.create_task(manager._notify_listener(asyncio.get_running_loop()))
    for _ in range(200):
        if len(attempts) >= 3:
            break
        await asyncio.sleep(0.01)

    manager._running = False
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(attempts) >= 3, (
        "the relay gave up after a failed connect; with more than one worker "
        "this process then never relays another worker's events"
    )


@pytest.mark.asyncio
async def test_notify_listener_stops_when_shutdown_is_requested(monkeypatch):
    monkeypatch.setattr(ws_module, "NOTIFY_RECONNECT_INITIAL_SECONDS", 0.01)
    manager = WebSocketManager()
    manager._running = False

    attempts = []
    monkeypatch.setattr(
        manager, "_run_notify_listener_sync", lambda loop: attempts.append(1)
    )

    # A fresh call with `_running` already false must return immediately.
    await manager._notify_listener(asyncio.get_running_loop())

    assert attempts == []
