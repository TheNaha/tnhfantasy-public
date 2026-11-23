"""Connected-worker registry.

Shared state and operations for tracking external (WebSocket) worker connections.
Both the worker-ws endpoint and runtime services import from here so that no
service reaches into ``api.routes`` (which would invert the dependency direction).

This module also owns the ``/ws/worker/{provider_id}`` wire contract: every
message type and its payload shape is declared once, in the
``worker protocol`` section below, and both halves of the socket import it —
``api.routes.worker_ws`` dispatches on the parsed inbound models, and the
senders in this file build outbound frames from the outbound models. See
``INBOUND_MESSAGES`` for the registry itself.
"""

import asyncio
import json
import os
import threading
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

import psycopg2
from fastapi import WebSocket
from pydantic import BaseModel, Field, TypeAdapter, ValidationError, model_validator

from infrastructure.database import database_url
from infrastructure.logging import get_logger
from services.provider_client import ProviderCallError
from services.job_service import as_utc

logger = get_logger("worker_registry")

WORKER_HEARTBEAT_TIMEOUT_SECONDS = 90

connected_workers: dict[str, "ConnectedWorker"] = {}  # provider_id -> worker
pending_job_futures: dict[str, asyncio.Future] = {}
_workers_lock = asyncio.Lock()
_futures_lock = asyncio.Lock()

#: Event loop of the main backend process, captured at import time so the
#: cross-process dispatch listener thread (which runs blocking psycopg2 I/O)
#: can marshal async operations back onto it via run_coroutine_threadsafe.
_main_event_loop: asyncio.AbstractEventLoop | None = None


def set_main_event_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Record the main event loop so the listener thread can schedule coros."""
    global _main_event_loop
    _main_event_loop = loop


# ============================================================================
# Worker protocol
# ============================================================================
#
# Every frame that crosses /ws/worker/{provider_id} in either direction is
# declared here, once. The two halves of the socket used to have to be read
# together to see the contract: the handler branched on `data.get("type")` and
# the senders built dicts inline, so a type added on one side was invisible on
# the other. Now:
#
#   * `msg_type` and its payload fields come from the model declarations below;
#   * the handler parses frames into these models and dispatches on the model
#     class (see `INBOUND_HANDLERS` in api/routes/worker_ws.py);
#   * every sender builds its frame from the outbound models.
#
# `tests/test_worker_ws.py` asserts the inbound model registry and the handler
# dispatch table hold the same set of types in both directions, so a type cannot
# be declared on one side only.
#
# The wire format is unchanged. `scripts/external_worker_client.py` is a working
# reference client for exactly these frames and still passes unmodified.
#
# `job_id` is declared optional on the job_* inbound types on purpose: a frame
# that omits it (or carries a bogus one) must still get the standard
# "job is not assigned to this worker" error rather than failing validation,
# because that ownership check is the thing rejecting it.

# --- Inbound: worker -> backend -------------------------------------------


class HeartbeatMessage(BaseModel):
    type: Literal["heartbeat"] = "heartbeat"


class JobStartedMessage(BaseModel):
    type: Literal["job_started"] = "job_started"
    job_id: str | None = None


class JobProgressMessage(BaseModel):
    """Progress for a running job.

    `data` carries the progress payload and has two accepted shapes, both of
    which must keep working:

    * canonical TaskEvent — ``{"event": "progress", "value": 0..100}``
    * legacy ad-hoc fields — ``{"progress": .., "overall_progress": ..,
      "status": .., "message": ..}``

    `job_id` has historically been sent both at the top level and inside `data`
    (as `job_id`, and as `id` by some older containers), so it is resolved from
    all three here rather than at each consumer.
    """

    type: Literal["job_progress"] = "job_progress"
    job_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _resolve_job_id(cls, raw: Any) -> Any:
        if not isinstance(raw, dict):
            return raw
        # A non-dict `data` has always been treated as an empty payload.
        payload = raw.get("data")
        if not isinstance(payload, dict):
            return {**raw, "data": {}}
        if not raw.get("job_id"):
            resolved = payload.get("job_id") or payload.get("id")
            if resolved:
                return {**raw, "job_id": resolved}
        return raw


class JobCompletedMessage(BaseModel):
    type: Literal["job_completed"] = "job_completed"
    job_id: str | None = None
    result: dict[str, Any] = Field(default_factory=dict)


class JobFailedMessage(BaseModel):
    type: Literal["job_failed"] = "job_failed"
    job_id: str | None = None
    error: str = "Unknown error"


class GetPendingModelsMessage(BaseModel):
    type: Literal["get_pending_models"] = "get_pending_models"


InboundMessage = Annotated[
    HeartbeatMessage
    | JobStartedMessage
    | JobProgressMessage
    | JobCompletedMessage
    | JobFailedMessage
    | GetPendingModelsMessage,
    Field(discriminator="type"),
]

# Keyed by the Literal default of each model's `type` field, so the registry
# cannot disagree with the model it indexes.
INBOUND_MESSAGES: dict[str, type[BaseModel]] = {
    m.model_fields["type"].default: m
    for m in (
        HeartbeatMessage,
        JobStartedMessage,
        JobProgressMessage,
        JobCompletedMessage,
        JobFailedMessage,
        GetPendingModelsMessage,
    )
}

_inbound_adapter = TypeAdapter(InboundMessage)


def parse_worker_message(raw: Any) -> InboundMessage | None:
    """Validate one frame received from a worker.

    Returns None — and never raises — for a frame the protocol does not declare
    (missing/blank `type`, an unknown type) or for a declared type whose payload
    does not validate. The socket loop treats None as "ignore and keep reading",
    which is what the old `if/elif` chain did for an unrecognised `type`.
    """
    try:
        return _inbound_adapter.validate_python(raw)
    except ValidationError as exc:
        kind = raw.get("type") if isinstance(raw, dict) else None
        logger.debug("worker_message_rejected", msg_type=kind, error=str(exc))
        return None


# --- Outbound: backend -> worker -------------------------------------------


class ConnectedMessage(BaseModel):
    type: Literal["connected"] = "connected"
    provider_id: str
    message: str


class PendingModelsMessage(BaseModel):
    type: Literal["pending_models"] = "pending_models"
    models: list[Any] = Field(default_factory=list)


class HeartbeatAckMessage(BaseModel):
    type: Literal["heartbeat_ack"] = "heartbeat_ack"


class ProtocolErrorMessage(BaseModel):
    type: Literal["error"] = "error"
    message: str


class JobDispatchMessage(BaseModel):
    type: Literal["job"] = "job"
    data: dict[str, Any]


class CancelJobMessage(BaseModel):
    type: Literal["cancel_job"] = "cancel_job"
    job_id: str


OUTBOUND_MESSAGES: dict[str, type[BaseModel]] = {
    m.model_fields["type"].default: m
    for m in (
        ConnectedMessage,
        PendingModelsMessage,
        HeartbeatAckMessage,
        ProtocolErrorMessage,
        JobDispatchMessage,
        CancelJobMessage,
    )
}

# Every type the socket can carry, either way. Not used for dispatch — the
# handler and the senders are the only dispatchers — but it is the set a new
# message type has to be added to, and it is asserted in the tests.
WORKER_MESSAGE_TYPES: frozenset[str] = frozenset(INBOUND_MESSAGES) | frozenset(OUTBOUND_MESSAGES)


class ConnectedWorker:
    """Tracks a connected worker session."""

    def __init__(self, ws: WebSocket, provider_id: str):
        self.ws = ws
        self.provider_id = provider_id
        self.connected_at = datetime.now(timezone.utc)
        self.last_heartbeat = datetime.now(timezone.utc)
        self.current_job: str | None = None
        self.jobs_completed: int = 0

    def to_dict(self) -> dict:
        return {
            "provider_id": self.provider_id,
            "connected_at": self.connected_at.isoformat(),
            "last_heartbeat": self.last_heartbeat.isoformat(),
            "current_job": self.current_job,
            "jobs_completed": self.jobs_completed,
        }


def _is_socket_connected(worker: ConnectedWorker) -> bool:
    state = getattr(worker.ws, "client_state", None)
    if state is None:
        return True
    return getattr(state, "name", "").upper() == "CONNECTED"


def _get_live_worker_unlocked(provider_id: str) -> ConnectedWorker | None:
    """Read-only worker lookup. Caller must hold _workers_lock if mutation is needed."""
    worker = connected_workers.get(provider_id)
    if not worker:
        return None

    if not _is_socket_connected(worker):
        return None

    heartbeat_age = (datetime.now(timezone.utc) - as_utc(worker.last_heartbeat)).total_seconds()
    if heartbeat_age > WORKER_HEARTBEAT_TIMEOUT_SECONDS:
        logger.warning(
            "worker_heartbeat_stale",
            provider_id=provider_id,
            age_seconds=round(heartbeat_age, 1),
        )
        return None

    return worker


async def _get_live_worker(provider_id: str) -> ConnectedWorker | None:
    async with _workers_lock:
        worker = _get_live_worker_unlocked(provider_id)
        if worker is None:
            connected_workers.pop(provider_id, None)
        return worker




def is_worker_connected(provider_id: str) -> bool:
    """Check if a worker is connected for this provider.

    Queries the shared `provider_ws_connections` table so any backend process
    can answer, not just the one holding the WebSocket. A connection is
    considered live only if its heartbeat is fresh (within
    WORKER_HEARTBEAT_TIMEOUT_SECONDS).
    """
    # Fast path: check the local in-memory registry first (this process holds
    # the WebSocket).
    if _get_live_worker_unlocked(provider_id) is not None:
        return True

    # Slow path: consult the shared Postgres table for connections held by
    # sibling processes.
    if not database_url.startswith("postgresql"):
        return False

    def _check() -> bool:
        conn = psycopg2.connect(database_url)
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT last_heartbeat FROM provider_ws_connections
                    WHERE provider_id = %s
                      AND last_heartbeat > NOW() - INTERVAL '%s seconds'
                    """,
                    (provider_id, WORKER_HEARTBEAT_TIMEOUT_SECONDS),
                )
                return cur.fetchone() is not None
        finally:
            conn.close()

    try:
        return _check()
    except Exception as exc:
        logger.debug(
            "worker_connected_check_failed",
            provider_id=provider_id,
            error=str(exc),
        )
        return False


async def register_worker(provider_id: str, ws: WebSocket) -> ConnectedWorker:
    """Register a freshly-connected worker, returning the handle."""
    worker = ConnectedWorker(ws, provider_id)
    async with _workers_lock:
        connected_workers[provider_id] = worker

    # Also write to the shared Postgres table so sibling processes can see
    # this provider is connected (cross-process dispatch).
    if database_url.startswith("postgresql"):
        backend_host = os.environ.get("COMFY_BACKEND_HOST", "localhost")
        backend_port = int(os.environ.get("COMFY_BACKEND_PORT", "8002"))
        pid = os.getpid()

        def _upsert() -> None:
            conn = psycopg2.connect(database_url)
            try:
                conn.autocommit = True
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO provider_ws_connections
                            (provider_id, backend_host, backend_port, pid,
                             connected_at, last_heartbeat)
                        VALUES (%s, %s, %s, %s, NOW(), NOW())
                        ON CONFLICT (provider_id) DO UPDATE
                            SET backend_host = EXCLUDED.backend_host,
                                backend_port = EXCLUDED.backend_port,
                                pid = EXCLUDED.pid,
                                connected_at = NOW(),
                                last_heartbeat = NOW()
                        """,
                        (provider_id, backend_host, backend_port, pid),
                    )
            finally:
                conn.close()

        try:
            await asyncio.to_thread(_upsert)
        except Exception as exc:
            logger.warning(
                "worker_register_postgres_failed",
                provider_id=provider_id,
                error=str(exc),
            )

    return worker


async def unregister_worker(provider_id: str, worker: ConnectedWorker | None = None) -> None:
    """Remove a worker and fail any dispatch still waiting on it."""
    async with _workers_lock:
        holder = connected_workers.get(provider_id)
        if worker is not None and holder is not None and holder is not worker:
            # A REPLACEMENT worker already took the slot (the old socket died and
            # a new one registered before this handler ran). Leave it alone.
            return
        # `holder is None` is NOT "already unregistered": `_get_live_worker`
        # pops a worker whose socket or heartbeat looks dead before the
        # disconnect handler runs, so an empty slot is exactly the state this
        # call has to clean up after. Returning early there left the
        # `provider_ws_connections` row behind, so sibling processes kept
        # dispatching to a worker that was gone and blocked for the full job
        # timeout.
        connected_workers.pop(provider_id, None)
        current_job = worker.current_job if worker is not None else None
        if worker is not None:
            worker.current_job = None
    if current_job:
        await resolve_job_future(
            current_job,
            error=ProviderCallError(
                f"Worker {provider_id} disconnected before completing the job",
                provider_id=provider_id,
                is_retryable=True,
            ),
        )

    # Also remove from the shared Postgres table.
    if database_url.startswith("postgresql"):
        def _delete() -> None:
            conn = psycopg2.connect(database_url)
            try:
                conn.autocommit = True
                with conn.cursor() as cur:
                    # Scoped to THIS process. An empty local dict says nothing
                    # about siblings: a provider that reconnected to another
                    # backend during a rolling restart has a row this process
                    # must not delete, or every sibling would answer "no
                    # external worker connected" for a worker that is live.
                    cur.execute(
                        "DELETE FROM provider_ws_connections "
                        "WHERE provider_id = %s AND pid = %s",
                        (provider_id, os.getpid()),
                    )
            finally:
                conn.close()

        try:
            await asyncio.to_thread(_delete)
        except Exception as exc:
            logger.warning(
                "worker_unregister_postgres_failed",
                provider_id=provider_id,
                error=str(exc),
            )


async def touch_heartbeat(worker: ConnectedWorker) -> None:
    worker.last_heartbeat = datetime.now(timezone.utc)

    # Also update the shared Postgres table so sibling processes see a fresh
    # heartbeat.
    if database_url.startswith("postgresql"):
        def _update() -> None:
            conn = psycopg2.connect(database_url)
            try:
                conn.autocommit = True
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE provider_ws_connections
                        SET last_heartbeat = NOW()
                        WHERE provider_id = %s
                        """,
                        (worker.provider_id,),
                    )
            finally:
                conn.close()

        try:
            await asyncio.to_thread(_update)
        except Exception as exc:
            logger.debug(
                "worker_heartbeat_postgres_failed",
                provider_id=worker.provider_id,
                error=str(exc),
            )


async def track_job_future(job_id: str, future: asyncio.Future) -> None:
    async with _futures_lock:
        pending_job_futures[job_id] = future


async def resolve_job_future(job_id: str, result: dict | None = None, error: Exception | None = None) -> None:
    async with _futures_lock:
        future = pending_job_futures.pop(job_id, None)
    if future and not future.done():
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result)


async def forget_job_future(job_id: str, expected: asyncio.Future | None = None) -> bool:
    """Remove a tracked future without resolving it (dispatch cancelled/timed out).

    `expected` makes the pop identity-checked. Retries reuse `job.id`, so a
    newer dispatch can register its own future for the same id in the window
    between the socket handler resolving this one and the cancelled dispatch's
    cleanup running; popping by key alone would then drop the *newer* future,
    leaving that dispatch unreachable by `resolve_job_future`/`unregister_worker`
    until its full timeout. `_release_worker_slot` beside it is already
    identity-checked for the same reason. Returns whether an entry was removed,
    so the caller can tell "ours was still tracked" from "somebody already
    resolved or replaced it".
    """
    async with _futures_lock:
        if expected is not None and pending_job_futures.get(job_id) is not expected:
            return False
        return pending_job_futures.pop(job_id, None) is not None


async def _claim_worker_slot(worker: ConnectedWorker, job_id: str) -> str | None:
    """Reserve the worker's one job slot. Returns None on success, else the
    job that already holds it.

    The check and the claim have to be ONE critical section. They were not: the
    busy check ran after `_get_live_worker` had already released
    `_workers_lock`, and the assignment ran *after* an `await send_json`. Two
    concurrent dispatches to the same provider therefore both passed the check
    and both dispatched. `unregister_worker` can only fail one `current_job`
    future, so the other dispatch sat on its future until the full timeout
    expired — and the worker was running a job the backend had no handle on.
    """
    async with _workers_lock:
        if worker.current_job:
            return worker.current_job
        worker.current_job = job_id
        return None


async def _release_worker_slot(worker: ConnectedWorker, job_id: str) -> None:
    """Undo `_claim_worker_slot` when the dispatch never reached the worker."""
    async with _workers_lock:
        if worker.current_job == job_id:
            worker.current_job = None


async def dispatch_job_to_worker(provider_id: str, job_data: dict, timeout: float) -> dict:
    """Send a job to a connected external worker and await its terminal result."""
    worker = await _get_live_worker(provider_id)
    if worker:
        # Local process holds the WebSocket — dispatch directly.
        return await _dispatch_to_local_worker(worker, job_data, timeout)

    # Cross-process dispatch: another backend process holds the WebSocket.
    # Check the shared table to confirm the provider is connected somewhere.
    if not database_url.startswith("postgresql"):
        raise ProviderCallError(
            f"No external worker connected for provider {provider_id}",
            provider_id=provider_id,
            is_retryable=True,
        )

    if not await asyncio.to_thread(_provider_has_ws_connection, provider_id):
        raise ProviderCallError(
            f"No external worker connected for provider {provider_id}",
            provider_id=provider_id,
            is_retryable=True,
        )

    return await _dispatch_via_outbox(provider_id, job_data, timeout)


async def _dispatch_to_local_worker(
    worker: ConnectedWorker, job_data: dict, timeout: float
) -> dict:
    """Dispatch to a worker whose WebSocket is held by this process."""
    job_id = job_data.get("id")
    if not job_id:
        raise ValueError("job_data.id is required")

    busy_with = await _claim_worker_slot(worker, job_id)
    if busy_with is not None:
        raise ProviderCallError(
            f"Worker {worker.provider_id} is busy with job {busy_with}",
            provider_id=worker.provider_id,
            is_retryable=True,
        )

    loop = asyncio.get_running_loop()
    future = loop.create_future()
    await track_job_future(job_id, future)

    try:
        await worker.ws.send_json(JobDispatchMessage(data=job_data).model_dump())
    except Exception as exc:
        await forget_job_future(job_id)
        await _release_worker_slot(worker, job_id)
        raise ProviderCallError(
            f"Failed to dispatch job to external worker: {exc}",
            provider_id=worker.provider_id,
            is_retryable=True,
        ) from exc

    try:
        return await asyncio.wait_for(future, timeout=timeout)
    finally:
        # Every exit path has to clear the tracked future and free the worker's
        # single job slot. This used to happen only on `asyncio.TimeoutError`,
        # so a *cancelled* dispatch (pool shutdown, a cancelled runner task)
        # left `pending_job_futures[job_id]` behind — a plain unbounded dict —
        # and left `worker.current_job` set, which then made every later
        # dispatch to that provider fail as "Worker is busy" for the life of
        # the connection. `_release_worker_slot` is identity-checked, so the
        # normal success path (where the socket handler has already cleared the
        # slot, possibly for a newer job) is a no-op. Nested so a second
        # cancellation delivered to the first `await` cannot skip the release
        # (best effort: a cancel arriving inside the second lock acquisition
        # still wins). Both pops are identity-checked: a retry of the same
        # job id may already have registered its own future.
        still_ours = False
        try:
            still_ours = await forget_job_future(job_id, expected=future)
        finally:
            # Skip the slot release when the handler already resolved our
            # future: by then it has cleared the slot itself, and a retry of the
            # same job id (or a newer job) may own it now.
            if still_ours:
                await _release_worker_slot(worker, job_id)


def _provider_has_ws_connection(provider_id: str) -> bool:
    """Check the shared Postgres table for a live WS connection."""
    conn = psycopg2.connect(database_url)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1 FROM provider_ws_connections
                WHERE provider_id = %s
                  AND last_heartbeat > NOW() - (%s * INTERVAL '1 second')
                """,
                (provider_id, WORKER_HEARTBEAT_TIMEOUT_SECONDS),
            )
            return cur.fetchone() is not None
    finally:
        conn.close()


async def _dispatch_via_outbox(provider_id: str, job_data: dict, timeout: float) -> dict:
    """Dispatch a job to a remote agent via Postgres outbox + NOTIFY.

    Inserts into worker_dispatch_outbox, NOTIFYs the worker_dispatch channel,
    then waits for the result in worker_dispatch_result. The process holding
    the WebSocket (which LISTENs on worker_dispatch) forwards the job and
    reports the result.
    """
    import uuid

    job_id = job_data.get("id")
    if not job_id:
        raise ValueError("job_data.id is required")

    outbox_id = str(uuid.uuid4())

    def _delete_outbox_row() -> None:
        """Drop this dispatch's outbox row.

        Nothing else did: the listener only marks it `claimed`, and the sender
        deleted it solely on its own timeout, so every *successful*
        cross-process dispatch left a claimed row (with its `job_data` JSON)
        behind forever and the table grew without bound.
        """
        conn = psycopg2.connect(database_url)
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM worker_dispatch_outbox WHERE id = %s",
                    (outbox_id,),
                )
        finally:
            conn.close()

    def _insert_outbox() -> None:
        conn = psycopg2.connect(database_url)
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO worker_dispatch_outbox
                        (id, provider_id, job_data, status, created_at)
                    VALUES (%s, %s, %s, 'pending', NOW())
                    """,
                    (outbox_id, provider_id, json.dumps(job_data)),
                )
        finally:
            conn.close()

    try:
        await asyncio.to_thread(_insert_outbox)
    except Exception as exc:
        raise ProviderCallError(
            f"Failed to enqueue cross-process dispatch for provider {provider_id}",
            provider_id=provider_id,
            is_retryable=True,
        ) from exc

    # NOTIFY the owning process that there's a job to forward.
    def _notify() -> None:
        conn = psycopg2.connect(database_url)
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("NOTIFY worker_dispatch, %s", (outbox_id,))
        finally:
            conn.close()

    try:
        await asyncio.to_thread(_notify)
    except Exception as exc:
        logger.warning(
            "cross_process_dispatch_notify_failed",
            provider_id=provider_id,
            outbox_id=outbox_id,
            error=str(exc),
        )

    # Wait for the result: poll worker_dispatch_result table.
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_event_loop().time()
        if remaining <= 0:
            # Clean up the outbox row.
            try:
                await asyncio.to_thread(_delete_outbox_row)
            except Exception:
                pass
            raise asyncio.TimeoutError()

        def _read_result() -> dict | None:
            conn = psycopg2.connect(database_url)
            try:
                conn.autocommit = True
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT status, result, error FROM worker_dispatch_result
                        WHERE job_id = %s
                        """,
                        (job_id,),
                    )
                    row = cur.fetchone()
                    if row is None:
                        return None
                    status, result, error = row
                    # Clean up the result row.
                    cur.execute(
                        "DELETE FROM worker_dispatch_result WHERE job_id = %s",
                        (job_id,),
                    )
                    return {"status": status, "result": result, "error": error}
            finally:
                conn.close()

        try:
            result = await asyncio.to_thread(_read_result)
        except Exception:
            result = None

        if result is not None:
            # Terminal result seen: this dispatch is finished, so drop the outbox
            # row instead of leaving it claimed forever.
            try:
                await asyncio.to_thread(_delete_outbox_row)
            except Exception:
                pass
            if result["status"] == "done":
                return result["result"] or {}
            else:
                raise ProviderCallError(
                    result["error"] or f"Cross-process dispatch failed for job {job_id}",
                    provider_id=provider_id,
                    is_retryable=True,
                )

        await asyncio.sleep(min(0.5, remaining))


async def request_worker_job_cancel(provider_id: str, job_id: str) -> bool:
    """Request cancellation from a connected external worker."""
    worker = await _get_live_worker(provider_id)
    if not worker:
        return False

    try:
        await worker.ws.send_json(CancelJobMessage(job_id=job_id).model_dump())
        return True
    except Exception as exc:
        logger.warning("cancel_send_failed", job_id=job_id, provider_id=provider_id, error=str(exc))
        return False


#: Threads that carry one claimed dispatch each (send + wait for the job
#: future). The LISTEN thread used to do this inline, which made forwarding
#: strictly serial across every provider this process holds.
def _dispatch_pool_size() -> int:
    """`COMFY_DISPATCH_POOL_SIZE`, defaulting to 8 on any bad value.

    A bare `int(os.getenv(...))` at import time turns a typo in an env file
    into a boot failure for the whole backend — the same reason
    `config.env_positive_int` exists.
    """
    raw = os.getenv("COMFY_DISPATCH_POOL_SIZE", "8")
    try:
        size = int(raw or 8)
    except (TypeError, ValueError):
        logger.warning("dispatch_pool_size_invalid", value=str(raw), default=8)
        size = 8
    return max(1, size)


_DISPATCH_POOL_SIZE = _dispatch_pool_size()
_dispatch_pool: Any = None
_dispatch_pool_lock = threading.Lock()


def _get_dispatch_pool():
    """The lazily-created dispatch pool (bounded, named threads)."""
    global _dispatch_pool
    with _dispatch_pool_lock:
        if _dispatch_pool is None:
            from concurrent.futures import ThreadPoolExecutor

            _dispatch_pool = ThreadPoolExecutor(
                max_workers=_DISPATCH_POOL_SIZE,
                thread_name_prefix="worker-dispatch",
            )
        return _dispatch_pool


def _outbox_still_claimed(outbox_id: str | None) -> bool:
    """Is the outbox row this task was scheduled for still claimed by us?

    The sender polls an outbox row and deletes it when it gives up
    (`_delete_outbox`), so a task that sat in the pool queue can outlive the
    request that created it. Sending then would run a job the caller has
    abandoned. Fails open: a database hiccup must not drop a live dispatch.
    """
    if not outbox_id:
        return True
    try:
        conn = psycopg2.connect(database_url)
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM worker_dispatch_outbox "
                    "WHERE id = %s AND status = 'claimed'",
                    (outbox_id,),
                )
                return cur.fetchone() is not None
        finally:
            conn.close()
    except Exception as exc:
        logger.debug("dispatch_outbox_recheck_failed", outbox_id=outbox_id, error=str(exc))
        return True


def _dispatch_and_await(
    loop: asyncio.AbstractEventLoop,
    worker: "ConnectedWorker",
    job_id: str | None,
    job_data: dict,
    future: asyncio.Future,
    stop_event: threading.Event | None = None,
    outbox_id: str | None = None,
) -> None:
    """Send the dispatch, wait for the worker's answer, and record the outcome.

    Runs on a dispatch-pool thread. Every exit path clears the job future and
    releases the worker slot, which used to be the listener's own inline code.
    """
    try:
        if not _outbox_still_claimed(outbox_id):
            # Abandoned while this task waited for a thread: release the slot
            # and the future without sending anything, or the worker stays
            # reserved for a job that is gone.
            logger.info("cross_process_dispatch_abandoned", job_id=job_id, outbox_id=outbox_id)
            asyncio.run_coroutine_threadsafe(forget_job_future(job_id), loop).result(timeout=5.0)
            asyncio.run_coroutine_threadsafe(
                _release_worker_slot(worker, job_id), loop
            ).result(timeout=5.0)
            return
        _dispatch_and_await_inner(loop, worker, job_id, job_data, future, stop_event)
    except Exception as exc:  # never let a pool thread die silently
        logger.error(
            "cross_process_dispatch_task_failed",
            job_id=job_id,
            error=str(exc),
        )
        # A raise before the inner cleanup would hold the worker's only job
        # slot for the life of the process.
        try:
            asyncio.run_coroutine_threadsafe(forget_job_future(job_id), loop).result(timeout=5.0)
            asyncio.run_coroutine_threadsafe(
                _release_worker_slot(worker, job_id), loop
            ).result(timeout=5.0)
        except Exception:
            pass


def _dispatch_and_await_inner(
    loop: asyncio.AbstractEventLoop,
    worker: "ConnectedWorker",
    job_id: str | None,
    job_data: dict,
    future: asyncio.Future,
    stop_event: threading.Event | None,
) -> None:
    try:
        asyncio.run_coroutine_threadsafe(
            worker.ws.send_json(
                JobDispatchMessage(data=job_data).model_dump()
            ),
            loop,
        ).result(timeout=5.0)
    except Exception as exc:
        asyncio.run_coroutine_threadsafe(
            forget_job_future(job_id), loop
        ).result(timeout=5.0)
        asyncio.run_coroutine_threadsafe(
            _release_worker_slot(worker, job_id), loop
        ).result(timeout=5.0)
        try:
            asyncio.run_coroutine_threadsafe(
                _mark_send_failed_async(job_id, str(exc)), loop
            ).result(timeout=5.0)
        except Exception:
            pass
        return

    try:
        import time as _time
        _deadline = _time.monotonic() + 300.0
        while not future.done():
            if stop_event and stop_event.is_set():
                raise TimeoutError("Dispatch listener stopped")
            if _time.monotonic() > _deadline:
                raise TimeoutError()
            _time.sleep(0.5)
        result = future.result()
    except TimeoutError:
        asyncio.run_coroutine_threadsafe(
            forget_job_future(job_id), loop
        ).result(timeout=5.0)
        asyncio.run_coroutine_threadsafe(
            _release_worker_slot(worker, job_id), loop
        ).result(timeout=5.0)
        try:
            asyncio.run_coroutine_threadsafe(
                _mark_timeout_async(job_id), loop
            ).result(timeout=5.0)
        except Exception:
            pass
        return
    except Exception as exc:
        asyncio.run_coroutine_threadsafe(
            forget_job_future(job_id), loop
        ).result(timeout=5.0)
        asyncio.run_coroutine_threadsafe(
            _release_worker_slot(worker, job_id), loop
        ).result(timeout=5.0)
        try:
            asyncio.run_coroutine_threadsafe(
                _write_result_async(job_id, "failed", None, str(exc)),
                loop,
            ).result(timeout=5.0)
        except Exception:
            pass
        return

    asyncio.run_coroutine_threadsafe(
        forget_job_future(job_id), loop
    ).result(timeout=5.0)
    asyncio.run_coroutine_threadsafe(
        _release_worker_slot(worker, job_id), loop
    ).result(timeout=5.0)
    status = "done" if result.get("__handled_by_external_worker") else "failed"
    result_payload = result.get("outputs", {})
    error_payload = result.get("error")

    try:
        asyncio.run_coroutine_threadsafe(
            _write_result_async(job_id, status, result_payload or None, error_payload), loop
        ).result(timeout=5.0)
    except Exception as exc:
        logger.warning(
            "cross_process_dispatch_write_result_failed",
            job_id=job_id,
            error=str(exc),
        )


async def start_cross_process_dispatch_listener() -> None:
    """LISTEN on the worker_dispatch channel and forward jobs to local WebSocket workers.

    This runs on each backend process. When a sibling process inserts a row into
    worker_dispatch_outbox and NOTIFYs worker_dispatch, this listener picks up
    rows for providers this process holds WebSockets for, forwards the job via
    WebSocket, and reports the result back through worker_dispatch_result.

    Call this from the WebSocket connection handler startup (one listener per
    process is sufficient — it handles all providers this process connects).

    The blocking psycopg2/select loop runs in ``asyncio.to_thread`` so it never
    stalls the event loop that serves HTTP requests.
    """
    if not database_url.startswith("postgresql"):
        return
    loop = asyncio.get_running_loop()
    set_main_event_loop(loop)
    stop_event = threading.Event()
    try:
        await asyncio.to_thread(_run_notify_listener, loop, stop_event)
    finally:
        stop_event.set()


def _run_notify_listener(
    loop: asyncio.AbstractEventLoop,
    stop_event: threading.Event | None = None,
) -> None:
    """Blocking psycopg2 LISTEN loop for the worker_dispatch channel.

    Runs in a worker thread via asyncio.to_thread so it never stalls the
    event loop that serves HTTP requests. Async operations (WebSocket sends,
    job-future tracking) are marshalled back onto the event loop via
    asyncio.run_coroutine_threadsafe.
    """
    import select as _select

    conn = psycopg2.connect(database_url)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("LISTEN worker_dispatch")
        logger.info("cross_process_dispatch_listener_started", channel="worker_dispatch")
    except Exception as exc:
        logger.warning(
            "cross_process_dispatch_listener_start_failed",
            channel="worker_dispatch",
            error=str(exc),
        )
        try:
            conn.close()
        except Exception:
            pass
        return

    try:
        while not (stop_event and stop_event.is_set()):
            if _select.select([conn], [], [], 1.0) == ([], [], []):
                continue
            conn.poll()
            for notify in list(conn.notifies):
                conn.notifies.remove(notify)
                try:
                    outbox_id = notify.payload.strip()
                except Exception:
                    continue

                # Only claim if this process has locally connected workers
                try:
                    local_provider_ids = asyncio.run_coroutine_threadsafe(
                        _get_local_provider_ids_async(), loop
                    ).result(timeout=5.0)
                except Exception:
                    local_provider_ids = []

                if not local_provider_ids:
                    continue

                try:
                    fut = asyncio.run_coroutine_threadsafe(
                        _claim_outbox_async(outbox_id, local_provider_ids), loop
                    )
                    claimed = fut.result(timeout=5.0)
                except Exception as exc:
                    logger.warning(
                        "cross_process_dispatch_claim_failed",
                        outbox_id=outbox_id,
                        error=str(exc),
                    )
                    continue

                if claimed is None:
                    continue

                provider_id = claimed["provider_id"]
                job_data = claimed["job_data"]
                if not isinstance(job_data, dict):
                    # A malformed payload used to raise `AttributeError` on the
                    # next line, which escapes this body and ends the listener for
                    # every provider this process holds. Skip just this row.
                    logger.warning(
                        "cross_process_dispatch_bad_payload",
                        outbox_id=outbox_id,
                        provider_id=provider_id,
                        payload_type=type(job_data).__name__,
                    )
                    continue
                job_id = job_data.get("id")

                try:
                    worker = asyncio.run_coroutine_threadsafe(
                        _get_live_worker(provider_id), loop
                    ).result(timeout=5.0)
                except Exception as exc:
                    # The outbox row is already 'claimed', and that claim is what
                    # stops any other process from picking the job up. A silent
                    # `continue` here left it claimed with nothing dispatched, so the
                    # sender polled out its whole timeout before failing the job.
                    # Report the failure, which the sender turns into a retryable
                    # ProviderCallError immediately.
                    logger.warning(
                        "cross_process_dispatch_worker_lookup_failed",
                        job_id=job_id,
                        provider_id=provider_id,
                        error=str(exc),
                    )
                    try:
                        asyncio.run_coroutine_threadsafe(
                            _mark_failed_async(job_id, f"Worker lookup failed: {exc}"), loop
                        ).result(timeout=5.0)
                    except Exception:
                        pass
                    continue
                if worker is None:
                    try:
                        asyncio.run_coroutine_threadsafe(
                            _mark_failed_async(job_id), loop
                        ).result(timeout=5.0)
                    except Exception:
                        pass
                    continue

                try:
                    busy_with = asyncio.run_coroutine_threadsafe(
                        _claim_worker_slot(worker, job_id), loop
                    ).result(timeout=5.0)
                except Exception as exc:
                    # Same shape as the lookup above: the row is claimed, so a
                    # silent `continue` strands the job until the sender times out.
                    logger.warning(
                        "cross_process_dispatch_slot_claim_failed",
                        job_id=job_id,
                        provider_id=provider_id,
                        error=str(exc),
                    )
                    try:
                        asyncio.run_coroutine_threadsafe(
                            _release_worker_slot(worker, job_id), loop
                        ).result(timeout=5.0)
                        asyncio.run_coroutine_threadsafe(
                            _mark_failed_async(job_id, f"Worker slot claim failed: {exc}"), loop
                        ).result(timeout=5.0)
                    except Exception:
                        pass
                    continue
                if busy_with is not None:
                    try:
                        asyncio.run_coroutine_threadsafe(
                            _mark_busy_async(job_id, busy_with), loop
                        ).result(timeout=5.0)
                    except Exception:
                        pass
                    continue

                try:
                    future = asyncio.run_coroutine_threadsafe(
                        _create_and_track_job_future_async(loop, job_id), loop
                    ).result(timeout=5.0)
                except Exception as exc:
                    # Until now an exception here escaped the per-notification body
                    # into the outer handler, which ended the whole listener — one
                    # bad job took cross-process dispatch down for every provider
                    # this process holds, until a restart. Fail this job instead,
                    # releasing the worker slot claimed a moment ago.
                    logger.warning(
                        "cross_process_dispatch_future_track_failed",
                        job_id=job_id,
                        provider_id=provider_id,
                        error=str(exc),
                    )
                    try:
                        asyncio.run_coroutine_threadsafe(
                            forget_job_future(job_id), loop
                        ).result(timeout=5.0)
                        asyncio.run_coroutine_threadsafe(
                            _release_worker_slot(worker, job_id), loop
                        ).result(timeout=5.0)
                        asyncio.run_coroutine_threadsafe(
                            _mark_failed_async(job_id, f"Could not track job: {exc}"), loop
                        ).result(timeout=5.0)
                    except Exception:
                        pass
                    continue

                # Hand the send-and-wait to a worker thread. This loop used to
                # wait `future` out inline (up to 300 s per job), so one
                # in-flight job blocked forwarding for EVERY provider whose
                # socket this process holds. The outbox row is already claimed
                # (`_claim_outbox_async`) and the worker slot is already taken,
                # so returning to `select()` cannot double-dispatch it.
                try:
                    _get_dispatch_pool().submit(
                        _dispatch_and_await,
                        loop,
                        worker,
                        job_id,
                        job_data,
                        future,
                        stop_event,
                        outbox_id,
                    )
                except Exception as exc:
                    # The pool raises `RuntimeError` once shutdown has begun. Fail
                    # this job and give back the slot and future taken for it,
                    # rather than leaving the worker reserved for a job nobody
                    # will run.
                    logger.warning(
                        "cross_process_dispatch_submit_failed",
                        job_id=job_id,
                        provider_id=provider_id,
                        error=str(exc),
                    )
                    try:
                        asyncio.run_coroutine_threadsafe(
                            forget_job_future(job_id), loop
                        ).result(timeout=5.0)
                        asyncio.run_coroutine_threadsafe(
                            _release_worker_slot(worker, job_id), loop
                        ).result(timeout=5.0)
                        asyncio.run_coroutine_threadsafe(
                            _mark_failed_async(job_id, f"Dispatch submit failed: {exc}"), loop
                        ).result(timeout=5.0)
                    except Exception:
                        pass
                    continue

    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error(
            "cross_process_dispatch_listener_error",
            channel="worker_dispatch",
            error=str(exc),
        )
    finally:
        try:
            conn.close()
        except Exception:
            pass
        logger.info("cross_process_dispatch_listener_stopped", channel="worker_dispatch")


# --- Async wrappers used by the listener thread ----------------------------

# The listener thread runs blocking psycopg2 I/O and needs async helpers for
# the event-loop-bound operations. These wrappers keep the thread code simple.

async def _create_and_track_job_future_async(
    loop: asyncio.AbstractEventLoop, job_id: str
) -> asyncio.Future:
    """Create and register a job Future on the owning event loop."""
    future = loop.create_future()
    await track_job_future(job_id, future)
    return future



async def _get_local_provider_ids_async() -> list[str]:
    """Return list of provider IDs with live workers connected in this process."""
    async with _workers_lock:
        return [
            pid for pid in list(connected_workers.keys())
            if _get_live_worker_unlocked(pid) is not None
        ]


async def _claim_outbox_async(outbox_id: str, provider_ids: list[str] | None = None) -> dict | None:
    """Claim one outbox row; returns {provider_id, job_data} or None."""
    if provider_ids is not None and len(provider_ids) == 0:
        return None

    def _do() -> dict | None:
        c = psycopg2.connect(database_url)
        try:
            c.autocommit = True
            with c.cursor() as cur:
                if provider_ids:
                    cur.execute(
                        """
                        UPDATE worker_dispatch_outbox
                        SET status = 'claimed', claimed_at = NOW()
                        WHERE id = %s AND status = 'pending' AND provider_id = ANY(%s)
                        RETURNING provider_id, job_data
                        """,
                        (outbox_id, list(provider_ids)),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE worker_dispatch_outbox
                        SET status = 'claimed', claimed_at = NOW()
                        WHERE id = %s AND status = 'pending'
                        RETURNING provider_id, job_data
                        """,
                        (outbox_id,),
                    )
                row = cur.fetchone()
                if row is None:
                    return None
                pid_, job_data = row
                if isinstance(job_data, str):
                    job_data = json.loads(job_data)
                return {"provider_id": pid_, "job_data": job_data}
        finally:
            c.close()

    return await asyncio.to_thread(_do)

async def _mark_failed_async(job_id: str, error: str = "No local WebSocket worker for provider") -> None:
    def _do() -> None:
        c = psycopg2.connect(database_url)
        try:
            c.autocommit = True
            with c.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO worker_dispatch_result
                        (job_id, status, error, created_at)
                    VALUES (%s, 'failed', %s, NOW())
                    ON CONFLICT (job_id) DO UPDATE
                        SET status = 'failed', error = EXCLUDED.error
                    """,
                    (job_id, error),
                )
        finally:
            c.close()

    await asyncio.to_thread(_do)


async def _mark_busy_async(job_id: str, busy_with: str) -> None:
    def _do() -> None:
        c = psycopg2.connect(database_url)
        try:
            c.autocommit = True
            with c.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO worker_dispatch_result
                        (job_id, status, error, created_at)
                    VALUES (%s, 'failed', %s, NOW())
                    ON CONFLICT (job_id) DO UPDATE
                        SET status = 'failed', error = EXCLUDED.error
                    """,
                    (job_id, f"Worker busy with job {busy_with}"),
                )
        finally:
            c.close()

    await asyncio.to_thread(_do)


async def _mark_send_failed_async(job_id: str, message: str) -> None:
    def _do() -> None:
        c = psycopg2.connect(database_url)
        try:
            c.autocommit = True
            with c.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO worker_dispatch_result
                        (job_id, status, error, created_at)
                    VALUES (%s, 'failed', %s, NOW())
                    ON CONFLICT (job_id) DO UPDATE
                        SET status = 'failed', error = EXCLUDED.error
                    """,
                    (job_id, message),
                )
        finally:
            c.close()

    await asyncio.to_thread(_do)


async def _mark_timeout_async(job_id: str) -> None:
    def _do() -> None:
        c = psycopg2.connect(database_url)
        try:
            c.autocommit = True
            with c.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO worker_dispatch_result
                        (job_id, status, error, created_at)
                    VALUES (%s, 'failed', %s, NOW())
                    ON CONFLICT (job_id) DO UPDATE
                        SET status = 'failed', error = EXCLUDED.error
                    """,
                    (job_id, "Cross-process dispatch timed out"),
                )
        finally:
            c.close()

    await asyncio.to_thread(_do)


async def _write_result_async(
    job_id: str,
    status: str,
    result: dict | None = None,
    error: str | None = None,
) -> None:
    def _do() -> None:
        c = psycopg2.connect(database_url)
        try:
            c.autocommit = True
            with c.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO worker_dispatch_result
                        (job_id, status, result, error, created_at)
                    VALUES (%s, %s, %s, %s, NOW())
                    ON CONFLICT (job_id) DO UPDATE
                        SET status = EXCLUDED.status,
                            result = EXCLUDED.result,
                            error = EXCLUDED.error
                    """,
                    (
                        job_id,
                        status,
                        json.dumps(result) if result is not None else None,
                        error,
                    ),
                )
                cur.execute(
                    "NOTIFY worker_dispatch_result_%s, %s",
                    (job_id, json.dumps({"status": status, "job_id": job_id})),
                )
        finally:
            c.close()

    await asyncio.to_thread(_do)