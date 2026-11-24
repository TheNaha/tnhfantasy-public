import ast
import asyncio
import re
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import WebSocketDisconnect

from api.routes.worker_ws import (
    INBOUND_HANDLERS,
    dispatch_job_to_worker,
    is_worker_connected,
    request_worker_job_cancel,
    worker_websocket,
)
from core.entities import JobStatus
from core.exceptions import NotFoundError
from infrastructure.worker_registry import (
    INBOUND_MESSAGES,
    OUTBOUND_MESSAGES,
    WORKER_MESSAGE_TYPES,
    CancelJobMessage,
    ConnectedMessage,
    ConnectedWorker,
    HeartbeatAckMessage,
    JobDispatchMessage,
    JobProgressMessage,
    PendingModelsMessage,
    ProtocolErrorMessage,
    connected_workers,
    forget_job_future,
    parse_worker_message,
    pending_job_futures,
    track_job_future,
)
from services.provider_client import ProviderCallError


class DummyWebSocket:
    def __init__(self, messages=None):
        self._messages = list(messages or [])
        self.accepted = False
        self.closed = None
        self.sent = []

    async def close(self, code: int, reason: str = ""):
        self.closed = (code, reason)

    async def accept(self):
        self.accepted = True

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        if self._messages:
            return self._messages.pop(0)
        raise WebSocketDisconnect(code=1000)


@pytest.fixture(autouse=True)
def clear_connected_workers():
    connected_workers.clear()
    pending_job_futures.clear()
    yield
    connected_workers.clear()
    pending_job_futures.clear()


def _fake_session_context(session=None):
    @asynccontextmanager
    async def _ctx():
        yield session if session is not None else MagicMock()
    return _ctx()


def _owned_session(provider_id="provider-a"):
    """A session whose ownership query resolves to `provider_id`.

    `_worker_owns_job` is called before every job_* message is processed, and it
    requires an exact provider match.  Previously a bare MagicMock slipped
    through an unreachable `isinstance(job, Job)` fallthrough, so tests passed
    without ever declaring job ownership.

    Both accessors are stubbed.  The query is now a one-column
    `select(Job.provider_id)` rather than `session.get(Job, ...)` — the old form
    loaded the whole Job row, `workflow` and `metadata_` jsonb included, once per
    inbound frame — and it is issued from a worker thread via `get_session_sync`,
    so `exec` is the path that has to answer.  `get` is left stubbed so the
    handlers that legitimately use it keep working.
    """
    session = MagicMock()
    session.get.return_value = SimpleNamespace(provider_id=provider_id)
    session.exec.return_value.first.return_value = provider_id
    return session


@pytest.mark.asyncio
async def test_worker_websocket_closes_when_provider_missing():
    websocket = DummyWebSocket()
    provider_service = AsyncMock()
    provider_service.get_provider.side_effect = NotFoundError("Provider", "missing")

    with patch("api.routes.worker_ws.get_session_context", side_effect=_fake_session_context), \
         patch("services.provider_service.ProviderService", return_value=provider_service):
        await worker_websocket(websocket, "missing", "token")

    assert websocket.accepted is False
    assert websocket.closed == (4001, "Provider not found")


@pytest.mark.asyncio
async def test_worker_websocket_closes_when_token_is_invalid():
    websocket = DummyWebSocket()
    provider = SimpleNamespace(config={"worker_token": "expected-token"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider

    with patch("api.routes.worker_ws.get_session_context", side_effect=_fake_session_context), \
         patch("services.provider_service.ProviderService", return_value=provider_service):
        await worker_websocket(websocket, "provider-a", "bad-token")

    assert websocket.accepted is False
    assert websocket.closed == (4002, "Invalid token")


@pytest.mark.asyncio
async def _await_inline(coro, **kw):
    # Await the finalize coroutine inline so the test can assert completion
    # without racing the event loop teardown.
    await coro


async def test_worker_websocket_finalization_uses_output_filenames():
    outputs = [{"filename": "image-1.png", "relative_path": "2026/03/06/image-1.png", "subfolder": "2026/03/06"}]
    websocket = DummyWebSocket(
        messages=[
            {
                "type": "job_completed",
                "job_id": "job-1",
                "result": {"outputs": outputs},
            }
        ]
    )
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider
    job_service = AsyncMock()

    finalize = AsyncMock()
    with patch("api.routes.worker_ws.get_session_context", side_effect=lambda *a, **k: _fake_session_context(_owned_session())), \
         patch("api.deps.get_session_sync", return_value=_owned_session()), \
         patch("services.provider_service.ProviderService", return_value=provider_service), \
         patch("services.job_service.JobService", return_value=job_service), \
         patch("services.job_processing.finalize_successful_job", finalize), \
         patch("services.asset_reconciler.reconcile_asset", MagicMock()), \
         patch("services.job_processing.wait_for_gallery_outputs", AsyncMock()):
        await worker_websocket(websocket, "provider-a", "token-1")
        await asyncio.sleep(0.05)

    assert websocket.accepted is True
    finalize.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_websocket_surfaces_a_tts_output_failure():
    """A TTS finalisation failure must reach the job row with its own reason.

    The generic finalisation message ("saving the result failed … see the server
    log") is deliberately vague for unknown exceptions, but a
    `TTSOutputUnavailableError` carries our own text — the provider and the
    expected file count — and it is the only explanation the user gets for a
    paid narration that produced no audio.
    """
    from core.exceptions import TTSOutputUnavailableError

    websocket = DummyWebSocket(
        messages=[
            {
                "type": "job_completed",
                "job_id": "job-tts",
                "result": {"outputs": [{"filename": "a.wav", "path": "audio/a.wav"}]},
            }
        ]
    )
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider
    job_service = AsyncMock()
    job_service.get_job.return_value = SimpleNamespace(
        id="job-tts", metadata_={}, task_type="tts", status=JobStatus.GENERATING
    )
    reason = (
        "Speech generation finished on tts-x, but none of its 1 audio file(s) "
        "could be retrieved."
    )
    finalize = AsyncMock(
        side_effect=TTSOutputUnavailableError(reason, provider_id="tts-x")
    )

    with patch("api.routes.worker_ws.get_session_context", side_effect=lambda *a, **k: _fake_session_context(_owned_session())), \
         patch("api.deps.get_session_sync", return_value=_owned_session()), \
         patch("api.routes.worker_ws.get_job_service", return_value=job_service), \
         patch("services.provider_service.ProviderService", return_value=provider_service), \
         patch("services.job_processing.finalize_successful_job", finalize):
        await worker_websocket(websocket, "provider-a", "token-1")
        await asyncio.sleep(0.05)

    updates = [call.kwargs for call in job_service.update_job.await_args_list]
    assert any(u.get("status") == JobStatus.FAILED for u in updates)
    assert any(reason in (u.get("error") or "") for u in updates)


@pytest.mark.asyncio
async def test_worker_websocket_rejects_unpersisted_outputs():
    websocket = DummyWebSocket(
        messages=[
            {
                "type": "job_completed",
                "job_id": "job-2",
                "result": {"outputs": ["image-1.png"]},
            }
        ]
    )
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider
    job_service = AsyncMock()

    with patch("api.routes.worker_ws.get_session_context", side_effect=lambda *a, **k: _fake_session_context(_owned_session())), \
         patch("api.deps.get_session_sync", return_value=_owned_session()), \
         patch("services.provider_service.ProviderService", return_value=provider_service), \
         patch("services.job_service.JobService", return_value=job_service):
        await worker_websocket(websocket, "provider-a", "token-1")

    job_service.update_job.assert_any_await(
        "job-2",
        status=JobStatus.FAILED,
        error="External worker outputs must be structured objects",
    )


@pytest.mark.asyncio
async def test_worker_websocket_normalizes_progress_updates():
    websocket = DummyWebSocket(
        messages=[
            {
                "type": "job_progress",
                "job_id": "job-3",
                "data": {
                    "progress": 42,
                    "message": "Rendering node 7",
                },
            }
        ]
    )
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider
    job_service = AsyncMock()

    with patch("api.routes.worker_ws.get_session_context", side_effect=lambda *a, **k: _fake_session_context(_owned_session())), \
         patch("api.deps.get_session_sync", return_value=_owned_session()), \
         patch("services.provider_service.ProviderService", return_value=provider_service), \
         patch("services.job_service.JobService", return_value=job_service):
        await worker_websocket(websocket, "provider-a", "token-1")

    job_service.update_job.assert_awaited_with(
        "job-3",
        progress=42,
        overall_progress=42,
        message="Rendering node 7",
    )


@pytest.mark.asyncio
async def test_dispatch_job_to_worker_sends_job_and_waits_for_result():
    websocket = DummyWebSocket()
    connected_workers["provider-a"] = ConnectedWorker(websocket, "provider-a")

    dispatch_task = asyncio.create_task(
        dispatch_job_to_worker(
            "provider-a",
            {"id": "job-4", "workflow": {"1": {}}, "metadata": {}},
            timeout=1.0,
        )
    )
    await asyncio.sleep(0)

    future = pending_job_futures["job-4"]
    future.set_result({"__handled_by_external_worker": True, "outputs": []})

    result = await dispatch_task

    assert result["__handled_by_external_worker"] is True
    assert websocket.sent == [{
        "type": "job",
        "data": {"id": "job-4", "workflow": {"1": {}}, "metadata": {}},
    }]


@pytest.mark.asyncio
async def test_cancelled_dispatch_releases_the_future_and_the_worker_slot():
    """Cancellation is the third exit path, and the one that used to leak.

    `_dispatch_to_local_worker` cleaned up on send failure and on timeout only.
    A cancelled dispatch left its entry in `pending_job_futures` (unbounded) and
    left `worker.current_job` set, which made every later dispatch to that
    provider fail with "Worker is busy" until the connection dropped.
    """
    websocket = DummyWebSocket()
    worker = ConnectedWorker(websocket, "provider-a")
    connected_workers["provider-a"] = worker

    dispatch_task = asyncio.create_task(
        dispatch_job_to_worker(
            "provider-a",
            {"id": "job-cancelled", "workflow": {"1": {}}, "metadata": {}},
            timeout=30.0,
        )
    )
    await asyncio.sleep(0)

    assert "job-cancelled" in pending_job_futures
    assert worker.current_job == "job-cancelled"

    dispatch_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await dispatch_task

    assert "job-cancelled" not in pending_job_futures
    assert worker.current_job is None


@pytest.mark.asyncio
async def test_forget_job_future_is_identity_checked():
    """A retry reuses `job.id`, so the pop must not drop a newer dispatch's future.

    The cancelled dispatch's cleanup runs after the socket handler has resolved
    its future; if a retry has already tracked its own future under the same
    id, an unconditional pop would leave that dispatch unreachable until its
    full timeout.
    """
    loop = asyncio.get_running_loop()
    old = loop.create_future()
    new = loop.create_future()

    await track_job_future("job-retry", old)
    await track_job_future("job-retry", new)

    assert await forget_job_future("job-retry", expected=old) is False
    assert pending_job_futures["job-retry"] is new

    assert await forget_job_future("job-retry") is True
    assert "job-retry" not in pending_job_futures


@pytest.mark.asyncio
async def test_request_worker_job_cancel_sends_cancel_message():
    websocket = DummyWebSocket()
    connected_workers["provider-a"] = ConnectedWorker(websocket, "provider-a")

    cancelled = await request_worker_job_cancel("provider-a", "job-5")

    assert cancelled is True
    assert websocket.sent == [{
        "type": "cancel_job",
        "job_id": "job-5",
    }]


@pytest.mark.asyncio
async def test_dispatch_rejects_stale_worker_connection(monkeypatch):
    # `is_worker_connected` falls back to the shared `provider_ws_connections`
    # table when the local registry has no live worker. Under xdist the sibling
    # test workers share that Postgres database, so a concurrent test that
    # registers "provider-a" made this assertion fail intermittently. The
    # assertion is about the local registry rejecting a stale heartbeat, so pin
    # the fallback off rather than read another worker's row.
    monkeypatch.setattr("infrastructure.worker_registry.database_url", "")
    websocket = DummyWebSocket()
    worker = ConnectedWorker(websocket, "provider-a")
    worker.last_heartbeat = worker.last_heartbeat - timedelta(seconds=120)
    connected_workers["provider-a"] = worker

    assert is_worker_connected("provider-a") is False

    with pytest.raises(ProviderCallError, match="No external worker connected"):
        await dispatch_job_to_worker(
            "provider-a",
            {"id": "job-6", "workflow": {"1": {}}, "metadata": {}},
            timeout=1.0,
        )


class TestCoercePercent:
    """jobs.progress is percent 0..100 with a CHECK constraint (migration 047).

    An out-of-range write raised IntegrityError inside the session context,
    which propagated to the socket-level handler and closed the whole worker
    socket, leaving the job non-terminal. _coerce_percent makes that
    impossible for both the canonical and the legacy payload shapes.
    """

    def test_clamps_legacy_fraction(self):
        from api.routes.worker_ws import _coerce_percent
        assert _coerce_percent(0.5) == 50
        assert _coerce_percent(0) == 0

    def test_passes_through_percent(self):
        from api.routes.worker_ws import _coerce_percent
        assert _coerce_percent(42) == 42
        assert _coerce_percent(42.9) == 42
        assert _coerce_percent(100) == 100

    def test_clamps_out_of_range(self):
        from api.routes.worker_ws import _coerce_percent
        assert _coerce_percent(150) == 100
        assert _coerce_percent(-5) == 0
        assert _coerce_percent(1e9) == 100

    def test_garbage_becomes_zero(self):
        from api.routes.worker_ws import _coerce_percent
        assert _coerce_percent("nonsense") == 0
        assert _coerce_percent(None) == 0
        assert _coerce_percent(float("nan")) == 0


@pytest.mark.asyncio
async def test_worker_cannot_claim_job_owned_by_another_provider():
    """A job must only accept events from the provider it was assigned to."""
    websocket = DummyWebSocket(
        messages=[
            {
                "type": "job_progress",
                "job_id": "job-owned-elsewhere",
                "data": {"progress": 50, "message": "nope"},
            }
        ]
    )
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider
    job_service = AsyncMock()

    with patch(
        "api.routes.worker_ws.get_session_context",
        side_effect=lambda *a, **k: _fake_session_context(
            _owned_session(provider_id="provider-b")
        ),
    ), patch("services.provider_service.ProviderService", return_value=provider_service), \
         patch("services.job_service.JobService", return_value=job_service):
        await worker_websocket(websocket, "provider-a", "token-1")

    job_service.update_job.assert_not_awaited()
    assert any(
        isinstance(sent, dict) and "not assigned" in str(sent.get("message", ""))
        for sent in websocket.sent
    )


@pytest.mark.asyncio
async def test_worker_cannot_claim_unassigned_job():
    """provider_id IS NULL must not make a job claimable by any worker."""
    websocket = DummyWebSocket(
        messages=[
            {
                "type": "job_completed",
                "job_id": "job-unassigned",
                "result": {"outputs": []},
            }
        ]
    )
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider
    job_service = AsyncMock()

    finalize = AsyncMock()
    session = MagicMock()
    session.get.return_value = SimpleNamespace(provider_id=None)
    with patch(
        "api.routes.worker_ws.get_session_context",
        side_effect=lambda *a, **k: _fake_session_context(session),
    ), patch("services.provider_service.ProviderService", return_value=provider_service), \
         patch("services.job_service.JobService", return_value=job_service), \
         patch("services.job_processing.finalize_successful_job", finalize):
        await worker_websocket(websocket, "provider-a", "token-1")

    finalize.assert_not_awaited()


# ============================================================================
# The declared protocol
# ============================================================================
#
# The wire format is frozen. These tests exist so that "the contract is declared
# once" and "nothing changed on the wire" are both enforced, rather than left to
# whoever reads the two halves of the socket next.

REFERENCE_CLIENT = Path(__file__).parent.parent / "scripts" / "external_worker_client.py"


class TestProtocolIsDeclaredOnce:
    """A message type must be declared in the contract AND handled/sent.

    Before the unification the handler branched on `data.get("type")` and the
    senders built dicts inline, so a type added on one side was invisible on the
    other. These assertions are what make that impossible.
    """

    def test_every_declared_inbound_type_has_a_handler(self):
        unhandled = set(INBOUND_MESSAGES.values()) - set(INBOUND_HANDLERS)
        assert unhandled == set(), f"declared but not dispatched: {unhandled}"

    def test_no_handler_for_an_undeclared_type(self):
        orphan = set(INBOUND_HANDLERS) - set(INBOUND_MESSAGES.values())
        assert orphan == set(), f"dispatched but not declared: {orphan}"

    def test_no_type_is_used_in_both_directions(self):
        assert set(INBOUND_MESSAGES) & set(OUTBOUND_MESSAGES) == set()

    def test_registry_keys_come_from_each_model_literal(self):
        for name, model in {**INBOUND_MESSAGES, **OUTBOUND_MESSAGES}.items():
            assert model.model_fields["type"].default == name, model.__name__

    def test_worker_message_types_is_the_union(self):
        assert WORKER_MESSAGE_TYPES == set(INBOUND_MESSAGES) | set(OUTBOUND_MESSAGES)


class TestWireFormatUnchanged:
    """Byte-for-byte the frames the backend sends, as they were before."""

    def test_outbound_models_serialise_to_the_legacy_dicts(self):
        assert ConnectedMessage(
            provider_id="p", message="Connected to ComfyUI backend"
        ).model_dump() == {
            "type": "connected",
            "provider_id": "p",
            "message": "Connected to ComfyUI backend",
        }
        assert PendingModelsMessage(models=[{"name": "m"}]).model_dump() == {
            "type": "pending_models",
            "models": [{"name": "m"}],
        }
        assert HeartbeatAckMessage().model_dump() == {"type": "heartbeat_ack"}
        assert ProtocolErrorMessage(message="boom").model_dump() == {
            "type": "error",
            "message": "boom",
        }
        assert JobDispatchMessage(
            data={"id": "job-1", "workflow": {"1": {}}, "metadata": {}}
        ).model_dump() == {
            "type": "job",
            "data": {"id": "job-1", "workflow": {"1": {}}, "metadata": {}},
        }
        assert CancelJobMessage(job_id="job-1").model_dump() == {
            "type": "cancel_job",
            "job_id": "job-1",
        }

    def test_type_is_the_first_key_of_every_frame(self):
        # JSON object order is not semantically meaningful, but the reference
        # client and the log lines it produces read the same way, and a
        # reordering here would be a gratuitous diff against the old literals.
        for name, model in OUTBOUND_MESSAGES.items():
            fields = list(model.model_fields)
            assert fields[0] == "type", f"{name}: {fields}"
            assert "type" in fields, name

    def test_reference_client_only_speaks_declared_types(self):
        """The working reference client must stay inside the declared contract.

        Its docstring is the protocol it implements, so read the types from
        there rather than restating them here — a type added to the client
        without a declaration fails this test.
        """
        source = REFERENCE_CLIENT.read_text()
        documented = ast.get_docstring(ast.parse(source)) or ""
        spoken = set(re.findall(r'"type":\s*"([a-z_]+)"', documented))
        assert spoken, "could not find the protocol block in the reference client"
        assert spoken <= set(WORKER_MESSAGE_TYPES), f"undeclared: {spoken - set(WORKER_MESSAGE_TYPES)}"
        # And the contract covers everything the client documents, in both
        # directions — otherwise a documented frame has no declaration to build
        # it from.
        assert set(WORKER_MESSAGE_TYPES) == spoken


class TestParseWorkerMessage:
    def test_parses_each_declared_inbound_type(self):
        for name, model in INBOUND_MESSAGES.items():
            assert parse_worker_message({"type": name}).type == name

    def test_canonical_task_event_progress(self):
        parsed = parse_worker_message(
            {"type": "job_progress", "job_id": "j1", "data": {"event": "progress", "value": 42}}
        )
        assert isinstance(parsed, JobProgressMessage)
        assert parsed.job_id == "j1"
        assert parsed.data == {"event": "progress", "value": 42}

    def test_legacy_progress_shape(self):
        parsed = parse_worker_message(
            {"type": "job_progress", "job_id": "j1", "data": {"progress": 42, "message": "node 7"}}
        )
        assert parsed.data == {"progress": 42, "message": "node 7"}

    @pytest.mark.parametrize(
        "frame,expected",
        [
            ({"type": "job_progress", "data": {"job_id": "in-data"}}, "in-data"),
            ({"type": "job_progress", "data": {"id": "as-id"}}, "as-id"),
            ({"type": "job_progress", "job_id": "top", "data": {"job_id": "in-data"}}, "top"),
        ],
    )
    def test_job_id_resolves_from_all_three_locations(self, frame, expected):
        assert parse_worker_message(frame).job_id == expected

    def test_non_dict_data_becomes_empty(self):
        # Pre-existing behaviour: a `data` that is not an object is ignored.
        assert parse_worker_message({"type": "job_progress", "data": "nope"}).data == {}

    def test_completed_and_failed_defaults(self):
        assert parse_worker_message({"type": "job_completed", "job_id": "j"}).result == {}
        assert parse_worker_message({"type": "job_failed", "job_id": "j"}).error == "Unknown error"

    def test_extra_fields_are_tolerated(self):
        parsed = parse_worker_message(
            {"type": "job_started", "job_id": "j", "worker_id": "w", "nested": {"a": 1}}
        )
        assert parsed.job_id == "j"

    @pytest.mark.parametrize(
        "frame",
        [
            {},                                    # no type
            {"type": None},
            {"type": "not_a_real_type"},
            {"type": "job_completed", "result": ["not-an-object"]},
            "not-a-dict",
            ["not-a-dict"],
        ],
    )
    def test_undeclared_or_malformed_frames_are_ignored_not_raised(self, frame):
        # The old if/elif chain fell through for an unrecognised `type` and kept
        # reading; a malformed frame must not take the socket down either.
        assert parse_worker_message(frame) is None


@pytest.mark.asyncio
async def test_worker_websocket_accepts_canonical_task_event_progress():
    """The canonical `{"event":"progress","value":N}` shape, end to end."""
    websocket = DummyWebSocket(
        messages=[
            {
                "type": "job_progress",
                "job_id": "job-canonical",
                "data": {"event": "progress", "value": 17},
            }
        ]
    )
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider
    job_service = AsyncMock()

    with patch("api.routes.worker_ws.get_session_context", side_effect=lambda *a, **k: _fake_session_context(_owned_session())), \
         patch("api.deps.get_session_sync", return_value=_owned_session()), \
         patch("services.provider_service.ProviderService", return_value=provider_service), \
         patch("services.job_service.JobService", return_value=job_service):
        await worker_websocket(websocket, "provider-a", "token-1")

    job_service.update_job.assert_awaited_with(
        "job-canonical",
        progress=17,
        overall_progress=17,
    )


@pytest.mark.asyncio
async def test_worker_websocket_ignores_unknown_message_type():
    """An undeclared `type` must not disconnect the worker or touch any job."""
    websocket = DummyWebSocket(
        messages=[{"type": "who_knows", "job_id": "job-x"}, {"type": "heartbeat"}]
    )
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider
    job_service = AsyncMock()

    with patch("api.routes.worker_ws.get_session_context", side_effect=lambda *a, **k: _fake_session_context(_owned_session())), \
         patch("api.deps.get_session_sync", return_value=_owned_session()), \
         patch("services.provider_service.ProviderService", return_value=provider_service), \
         patch("services.job_service.JobService", return_value=job_service):
        await worker_websocket(websocket, "provider-a", "token-1")

    job_service.update_job.assert_not_awaited()
    # The frame after the unknown one was still processed.
    assert {"type": "heartbeat_ack"} in websocket.sent


@pytest.mark.asyncio
async def test_worker_websocket_heartbeat_ack_shape():
    websocket = DummyWebSocket(messages=[{"type": "heartbeat"}])
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider

    with patch("api.routes.worker_ws.get_session_context", side_effect=lambda *a, **k: _fake_session_context(_owned_session())), \
         patch("api.deps.get_session_sync", return_value=_owned_session()), \
         patch("services.provider_service.ProviderService", return_value=provider_service):
        await worker_websocket(websocket, "provider-a", "token-1")

    assert {"type": "heartbeat_ack"} in websocket.sent


@pytest.mark.asyncio
async def test_worker_websocket_welcome_frame_shape():
    websocket = DummyWebSocket()
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider

    with patch("api.routes.worker_ws.get_session_context", side_effect=lambda *a, **k: _fake_session_context(_owned_session())), \
         patch("api.deps.get_session_sync", return_value=_owned_session()), \
         patch("services.provider_service.ProviderService", return_value=provider_service):
        await worker_websocket(websocket, "provider-a", "token-1")

    assert websocket.sent[0] == {
        "type": "connected",
        "provider_id": "provider-a",
        "message": "Connected to ComfyUI backend",
    }


@pytest.mark.asyncio
async def test_no_pending_models_frame_on_connect_when_the_queue_is_empty():
    """The connect-time push is conditional; `get_pending_models` is not.

    A worker connecting with nothing to download gets only the welcome frame —
    it must not start receiving a `pending_models` frame the old handler never
    sent in that case.
    """
    websocket = DummyWebSocket()
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider
    model_service = MagicMock()
    model_service.get_pending_downloads.return_value = []

    with patch("api.routes.worker_ws.get_session_context", side_effect=lambda *a, **k: _fake_session_context(_owned_session())), \
         patch("api.deps.get_session_sync", return_value=_owned_session()), \
         patch("services.provider_service.ProviderService", return_value=provider_service), \
         patch("api.routes.worker_ws.get_model_service_v2", return_value=model_service):
        await worker_websocket(websocket, "provider-a", "token-1")

    assert [s["type"] for s in websocket.sent] == ["connected"]


@pytest.mark.asyncio
async def test_get_pending_models_always_answers_even_when_empty():
    websocket = DummyWebSocket(messages=[{"type": "get_pending_models"}])
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider
    model_service = MagicMock()
    model_service.get_pending_downloads.return_value = []

    with patch("api.routes.worker_ws.get_session_context", side_effect=lambda *a, **k: _fake_session_context(_owned_session())), \
         patch("api.deps.get_session_sync", return_value=_owned_session()), \
         patch("services.provider_service.ProviderService", return_value=provider_service), \
         patch("api.routes.worker_ws.get_model_service_v2", return_value=model_service):
        await worker_websocket(websocket, "provider-a", "token-1")

    assert {"type": "pending_models", "models": []} in websocket.sent


@pytest.mark.asyncio
async def test_pending_downloads_are_pushed_on_connect():
    websocket = DummyWebSocket()
    provider = SimpleNamespace(config={"worker_token": "token-1"})
    provider_service = AsyncMock()
    provider_service.get_provider.return_value = provider
    model_service = MagicMock()
    model_service.get_pending_downloads.return_value = [{"name": "sdxl.safetensors"}]

    with patch("api.routes.worker_ws.get_session_context", side_effect=lambda *a, **k: _fake_session_context(_owned_session())), \
         patch("api.deps.get_session_sync", return_value=_owned_session()), \
         patch("services.provider_service.ProviderService", return_value=provider_service), \
         patch("api.routes.worker_ws.get_model_service_v2", return_value=model_service):
        await worker_websocket(websocket, "provider-a", "token-1")

    assert websocket.sent[1] == {
        "type": "pending_models",
        "models": [{"name": "sdxl.safetensors"}],
    }


@pytest.mark.asyncio
async def test_job_completed_invalid_payload_resolves_future_with_error():
    from api.routes.worker_ws import _handle_job_completed

    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    pending_job_futures["job-bad-out"] = fut

    websocket = DummyWebSocket()
    worker = ConnectedWorker(websocket, "provider-a")
    worker.current_job = "job-bad-out"
    msg = parse_worker_message({
        "type": "job_completed",
        "job_id": "job-bad-out",
        "result": {"outputs": [{"filename": "../escape.png"}]},
    })

    job_service = AsyncMock()
    with patch("api.routes.worker_ws._worker_owns_job", AsyncMock(return_value=True)), \
         patch("api.routes.worker_ws.get_session_context", side_effect=lambda *a, **k: _fake_session_context(_owned_session())), \
         patch("api.routes.worker_ws.get_job_service", return_value=job_service):
        await _handle_job_completed(websocket, worker, "provider-a", msg)

    assert fut.done()
    with pytest.raises(ProviderCallError):
        fut.result()


def test_provider_has_ws_connection_is_synchronous():
    import inspect
    from infrastructure.worker_registry import _provider_has_ws_connection

    assert not inspect.iscoroutinefunction(_provider_has_ws_connection)


@pytest.mark.asyncio
async def test_unregister_worker_cleans_up_after_a_stale_pop():
    """A worker popped by `_get_live_worker` must still be unregistered.

    `_get_live_worker` drops a worker whose socket or heartbeat looks dead
    before the disconnect handler runs. The handler's guard used to treat an
    empty slot as "already unregistered" and return early, which skipped the
    job-future cleanup and the shared-table DELETE — so sibling processes kept
    dispatching to a worker that was gone.
    """
    from infrastructure.worker_registry import unregister_worker

    worker = ConnectedWorker(None, "provider-stale")
    worker.current_job = "job-stale"
    connected_workers["provider-stale"] = worker
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    pending_job_futures["job-stale"] = future

    # The pop `_get_live_worker` performs on a dead socket.
    connected_workers.pop("provider-stale", None)

    try:
        await unregister_worker("provider-stale", worker)
    finally:
        pending_job_futures.pop("job-stale", None)
        connected_workers.pop("provider-stale", None)

    assert future.done()
    with pytest.raises(ProviderCallError):
        future.result()
    assert worker.current_job is None


@pytest.mark.asyncio
async def test_unregister_worker_leaves_a_replacement_worker_alone():
    from infrastructure.worker_registry import unregister_worker

    old = ConnectedWorker(None, "provider-replaced")
    old.current_job = "job-old"
    new = ConnectedWorker(None, "provider-replaced")
    connected_workers["provider-replaced"] = new
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    pending_job_futures["job-old"] = future

    try:
        await unregister_worker("provider-replaced", old)

        # The replacement keeps the slot and its own job ownership; the old
        # worker's in-flight future is NOT failed by this call.
        assert connected_workers.get("provider-replaced") is new
        assert not future.done()
    finally:
        pending_job_futures.pop("job-old", None)
        connected_workers.pop("provider-replaced", None)


class TestReferenceClientReapsItsJobTasks:
    """`external_worker_client` overwrites one task reference per job message.

    A task that is dropped while done keeps its exception unretrieved, and
    asyncio only reports that whenever the loop next collects it — which may be
    never on a long-lived worker. The client drains each task exactly once; the
    done-callback and the reader loop can both reach a finished task, so the
    drain has to be idempotent or one failed job logs its error twice.
    """

    def test_the_client_declares_an_idempotent_drain(self):
        source = REFERENCE_CLIENT.read_text()
        # A set of drained tasks, checked before the exception is read.
        assert re.search(r"drained:\s*set\[asyncio\.Task\]", source), (
            "the drain is not idempotent; a failed job can be reported twice"
        )
        assert "if finished in drained:" in source
        assert "drained.add(finished)" in source

    def test_the_client_never_awaits_a_task_on_the_reader_loop(self):
        """The reader loop carries heartbeats and cancel_job.

        Awaiting a job task there would stall both for as long as the drain
        takes, which on a hung provider is the whole job.
        """
        source = REFERENCE_CLIENT.read_text()
        body = source[source.index("async for raw in ws"):]
        # Only the reader loop's own body — the `finally` after it legitimately
        # awaits the cancelled task while the socket is already closing.
        reader = body[: body.index("\n        finally:")]
        awaits = re.findall(r"await\s+([A-Za-z_][\w\.]*)", reader)
        for target in awaits:
            assert "task" not in target.lower(), (
                f"the reader loop awaits `{target}`; a slow task would block it"
            )
