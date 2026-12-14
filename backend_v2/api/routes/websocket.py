"""
WebSocket Route Handler using Socket.IO

Provides bidirectional realtime communication between frontend and backend.
Replaces SSE for job updates, downloads, reconciliation, and provider status.

Features:
- Room-based subscriptions (jobs, downloads, reconciliation, provider)
- Bidirectional messaging (job cancellation, etc.)
- Automatic reconnection handling via Socket.IO protocol
- Integration with existing EventBus for event broadcasting
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timezone

import psycopg2
import socketio

from api.deps import (
    get_event_bus,
    get_job_service,
    get_provider_service,
    get_session_context,
)
from core.entities import JobStatus
from core.events import CROSS_PROCESS_EVENT_CHANNEL, ORIGIN_ID, EventType
from core.exceptions import NotFoundError
from infrastructure.database import database_url

from services.job_queue import queue_manager
from services.provider_runtime import resolve_provider_runtime_async

# The rooms a client may join, derived from the event vocabulary. A room name is
# the prefix of an `EventType` value, so this is the complete set of rooms that
# can ever receive a broadcast — see `start_broadcasting`.
BROADCAST_TOPICS = frozenset(e.value.split(".")[0] for e in EventType)

logger = logging.getLogger(__name__)

# Determine CORS origins for WebSocket
# Reads from get_cors_origins() which honours config.json ("*" wildcard)
# so the Socket.IO server is consistent with the FastAPI CORS middleware.
# NOTE: sio is created at import time, so we must resolve the origins here
# using get_cors_origins() rather than the bare settings object (which only
# reflects env-var overrides, not config.json values).
def _get_ws_cors_origins():
    """Get CORS origins for WebSocket. Returns '*' if settings allow all origins."""
    from config import get_cors_origins
    origins = get_cors_origins()
    # If settings contains wildcard patterns or is empty, allow all
    if not origins or '*' in origins:
        return '*'
    return origins

# Create Socket.IO server with CORS support
sio = socketio.AsyncServer(
    async_mode='asgi',
    cors_allowed_origins=_get_ws_cors_origins(),
    logger=False,
    engineio_logger=False,
    ping_timeout=120,
    ping_interval=30,
)


# Track connected clients and their subscriptions
connected_clients: dict[str, set[str]] = {}  # sid -> set of rooms
try:
    WS_BROADCAST_QUEUE_SIZE = max(int(os.getenv("COMFY_WS_BROADCAST_QUEUE_SIZE", "500")), 1)
except (TypeError, ValueError, OverflowError):
    WS_BROADCAST_QUEUE_SIZE = 500


#: Cross-process NOTIFY relay reconnect backoff.
NOTIFY_RECONNECT_INITIAL_SECONDS = 1.0
NOTIFY_RECONNECT_MAX_SECONDS = 30.0


class WebSocketManager:
    """
    Manages WebSocket connections and broadcasts events from EventBus.
    
    Integrates with the existing EventBus to forward events to connected clients.
    """
    
    def __init__(self):
        self._broadcast_task: asyncio.Task | None = None
        self._notify_task: asyncio.Task | None = None
        self._running = False
    
    async def start_broadcasting(self):
        """Start listening to EventBus and broadcasting to WebSocket clients."""
        if self._running:
            return
        
        self._running = True
        # Recorded so `stop_broadcasting` can cancel it. This was assigned only in
        # `__init__` as `None` and never set, so the `if self._broadcast_task:`
        # guard in the stop path was permanently False and lines 111-115 never
        # ran — `_running = False` was the only thing the stop method did.
        #
        # It also could not have worked by polling: the loop checks `_running`
        # only *after* receiving an event, so on a quiet bus it never re-checks
        # and a bare flag flip is not enough to stop it. Cancelling the task is,
        # and `EventBus.subscribe_multiple` has a `finally` that cancels its
        # pending queue reads and unsubscribes, so this is the clean exit.
        self._broadcast_task = asyncio.current_task()
        logger.info("[WebSocket] Starting EventBus broadcast listener")
        
        # Cross-process event relay: LISTEN on Postgres NOTIFY channel and
        # re-broadcast to local Socket.IO clients. Without this, events emitted
        # on another backend worker process (UVICORN_WORKERS > 1) never reach
        # the WebSocket clients connected to this process.
        #
        # The blocking psycopg2/select loop runs in asyncio.to_thread so it
        # never stalls the event loop that serves HTTP requests. Async
        # operations (sio.emit) are marshalled back via run_coroutine_threadsafe.
        if database_url.startswith("postgresql"):
            loop = asyncio.get_running_loop()
            self._notify_task = asyncio.create_task(
                self._notify_listener(loop), name="ws_notify_listener"
            )
            logger.info(
                "[WebSocket] Starting cross-process NOTIFY listener channel=%s",
                CROSS_PROCESS_EVENT_CHANNEL,
            )
        
        # Derived from `EventType` rather than listed by hand, because the room
        # name is `event.type.value.split(".")[0]` (below) — so the set of rooms
        # that can ever receive anything IS the set of enum prefixes. The list was
        # hand-maintained and still contained `"download"` after the whole
        # `download.*` family was removed on 2026-10-03, which meant a client
        # could subscribe to a room that would never receive an event and receive
        # an `ack` saying it had.
        topics = sorted(BROADCAST_TOPICS)
        
        async for event in get_event_bus().subscribe_multiple(topics, max_queue_size=WS_BROADCAST_QUEUE_SIZE):
            if not self._running:
                break
            
            # Broadcast to appropriate room based on event type
            topic = event.type.value.split(".")[0]
            room = topic  # e.g., "job", "download", "provider"
            
            try:
                await sio.emit(
                    event.type.value,  # Event name (e.g., "job.progress")
                    event.to_dict(),   # Event data
                    room=room          # Only send to clients in this room
                )
            except Exception as e:
                logger.error(f"[WebSocket] Error broadcasting event {event.type.value}: {e}")
    
    async def stop_broadcasting(self):
        """Stop the broadcast listener."""
        self._running = False
        if self._broadcast_task:
            self._broadcast_task.cancel()
            try:
                await self._broadcast_task
            except asyncio.CancelledError:
                pass
        if self._notify_task:
            self._notify_task.cancel()
            try:
                await self._notify_task
            except asyncio.CancelledError:
                pass
        logger.info("[WebSocket] Stopped EventBus broadcast listener")

    async def _notify_listener(self, loop: asyncio.AbstractEventLoop) -> None:
        """LISTEN on Postgres NOTIFY channel and re-broadcast to local WS clients.

        The blocking psycopg2/select loop runs in asyncio.to_thread so it never
        stalls the event loop that serves HTTP requests. sio.emit() calls are
        marshalled back to the event loop via run_coroutine_threadsafe.

        Reconnects with exponential backoff. It used to run once: a Postgres
        restart (or a connect that failed because Postgres was not up yet)
        ended the thread, the task completed, and nothing restarted it — so
        with UVICORN_WORKERS > 1 the events emitted by the other workers never
        reached this process's clients again for the life of the process, while
        HTTP kept answering normally.
        """
        delay = NOTIFY_RECONNECT_INITIAL_SECONDS
        while self._running:
            try:
                await asyncio.to_thread(self._run_notify_listener_sync, loop)
                if not self._running:
                    break
                # The loop only returns normally once it CONNECTED and then
                # ended, so the next reconnect starts from the initial delay
                # rather than whatever ceiling an earlier outage reached.
                delay = NOTIFY_RECONNECT_INITIAL_SECONDS
                logger.warning(
                    "[WebSocket] NOTIFY listener exited while running; reconnecting channel=%s",
                    CROSS_PROCESS_EVENT_CHANNEL,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "[WebSocket] NOTIFY listener failed; retrying in %.0fs channel=%s error=%s",
                    delay,
                    CROSS_PROCESS_EVENT_CHANNEL,
                    str(exc),
                )
            await asyncio.sleep(delay)
            delay = min(delay * 2.0, NOTIFY_RECONNECT_MAX_SECONDS)

    def _run_notify_listener_sync(self, loop: asyncio.AbstractEventLoop) -> None:
        """Blocking psycopg2 LISTEN loop for the cross-process event relay.

        Runs in a worker thread via asyncio.to_thread so it never stalls the
        event loop that serves HTTP requests. sio.emit() calls are marshalled
        back to the event loop via asyncio.run_coroutine_threadsafe.
        """
        import select as _select

        # A failed connect propagates to `_notify_listener`, which retries with
        # backoff; nothing is left open here on that path.
        conn = psycopg2.connect(database_url)
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                cur.execute(f"LISTEN {CROSS_PROCESS_EVENT_CHANNEL}")
            logger.info(
                "[WebSocket] NOTIFY listener connected channel=%s",
                CROSS_PROCESS_EVENT_CHANNEL,
            )
        except Exception as exc:
            logger.warning(
                "[WebSocket] NOTIFY listener start failed channel=%s error=%s",
                CROSS_PROCESS_EVENT_CHANNEL,
                str(exc),
            )
            try:
                conn.close()
            except Exception:
                pass
            return

        try:
            while self._running:
                if _select.select([conn], [], [], 1.0) == ([], [], []):
                    continue
                conn.poll()
                for notify in list(conn.notifies):
                    conn.notifies.remove(notify)
                    try:
                        payload = json.loads(notify.payload)
                    except (json.JSONDecodeError, TypeError):
                        logger.warning(
                            "[WebSocket] Invalid NOTIFY payload channel=%s payload=%s",
                            CROSS_PROCESS_EVENT_CHANNEL,
                            notify.payload[:200],
                        )
                        continue

                    event_type = payload.get("event")
                    job = payload.get("job", {})
                    if not event_type:
                        continue
                    # Our own NOTIFY: the in-process EventBus already delivered
                    # it to local clients. Re-emitting would double every event
                    # when there is one worker (the documented default).
                    if payload.get("origin") == ORIGIN_ID:
                        continue

                    # Emit to the room derived from the event type prefix,
                    # same as the EventBus path. Job data is minimal (id only);
                    # clients that need more poll GET /api/jobs/{id}.
                    room = event_type.split(".")[0] if "." in event_type else event_type

                    # Marshal the async sio.emit() back to the event loop.
                    try:
                        asyncio.run_coroutine_threadsafe(
                            sio.emit(event_type, {"job": job}, room=room), loop
                        ).result(timeout=5.0)
                    except Exception as e:
                        logger.error(
                            "[WebSocket] Error re-broadcasting NOTIFY event event=%s error=%s",
                            event_type,
                            str(e),
                        )
        except asyncio.CancelledError:
            logger.info(
                "[WebSocket] NOTIFY listener cancelled channel=%s",
                CROSS_PROCESS_EVENT_CHANNEL,
            )
            raise
        except Exception as e:
            logger.error(
                "[WebSocket] NOTIFY listener error channel=%s error=%s",
                CROSS_PROCESS_EVENT_CHANNEL,
                str(e),
            )
        finally:
            try:
                conn.close()
            except Exception:
                pass
            logger.info(
                "[WebSocket] NOTIFY listener stopped channel=%s",
                CROSS_PROCESS_EVENT_CHANNEL,
            )


# Global manager instance
ws_manager = WebSocketManager()


# ============================================================================
# Socket.IO Event Handlers
# ============================================================================

@sio.event
async def connect(sid, environ):
    """Handle client connection."""
    connected_clients[sid] = set()
    logger.info(f"[WebSocket] Client connected: {sid}")
    
    # Send welcome message with connection info
    await sio.emit('connected', {
        'sid': sid,
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'message': 'Connected to ComfyUI WebSocket'
    }, room=sid)


@sio.event
async def disconnect(sid):
    """Handle client disconnection."""
    # Leave all rooms
    rooms = connected_clients.pop(sid, set())
    for room in rooms:
        await sio.leave_room(sid, room)
    logger.info(f"[WebSocket] Client disconnected: {sid} (was in rooms: {rooms})")


@sio.event
async def subscribe(sid, data):
    """
    Subscribe to a topic (join a room).
    
    Client sends: { "topic": "job" } or { "topics": ["job", "download"] }
    """
    # A client that sends `null` (or a bare list) used to raise AttributeError
    # from `data.get` inside the socket handler.
    if not isinstance(data, dict):
        await sio.emit('error', {'message': 'subscribe payload must be an object'}, room=sid)
        return
    topics = data.get('topics', [])
    if not topics and 'topic' in data:
        topics = [data['topic']]
    if isinstance(topics, str):
        # `{"topics": "job"}` is a client bug, not a request to subscribe to
        # "j", "o", "b" (the list comprehension below would have done that).
        topics = [topics]
    
    topics = [topic for topic in topics if topic in BROADCAST_TOPICS]
    for topic in topics:
        await sio.enter_room(sid, topic)
        connected_clients.setdefault(sid, set()).add(topic)
        logger.debug(f"[WebSocket] Client {sid} subscribed to: {topic}")
    
    await sio.emit('subscribed', {'topics': topics}, room=sid)


@sio.event
async def unsubscribe(sid, data):
    """
    Unsubscribe from a topic (leave a room).
    
    Client sends: { "topic": "job" } or { "topics": ["job", "download"] }
    """
    if not isinstance(data, dict):
        await sio.emit('error', {'message': 'unsubscribe payload must be an object'}, room=sid)
        return
    topics = data.get('topics', [])
    if not topics and 'topic' in data:
        topics = [data['topic']]
    if isinstance(topics, str):
        topics = [topics]
    
    for topic in topics:
        await sio.leave_room(sid, topic)
        connected_clients.get(sid, set()).discard(topic)
        logger.debug(f"[WebSocket] Client {sid} unsubscribed from: {topic}")
    
    await sio.emit('unsubscribed', {'topics': topics}, room=sid)


@sio.event
async def cancel_job(sid, data):
    """
    Handle job cancellation request from client.
    
    Client sends: { "job_id": "xxx" }
    """
    if not isinstance(data, dict):
        await sio.emit('error', {'message': 'job_id required'}, room=sid)
        return
    job_id = data.get('job_id')
    if not job_id:
        await sio.emit('error', {'message': 'job_id required'}, room=sid)
        return
    
    logger.info(f"[WebSocket] Job cancellation requested: {job_id} by {sid}")
    
    try:
        from services.job_service import CANCELLABLE_JOB_STATUSES

        is_active = queue_manager.is_job_active_anywhere(job_id)
        if not is_active:
            async with get_session_context() as session:
                job_service = get_job_service(session)
                # `get_job` RAISES NotFoundError rather than returning None, so
                # the `if not job` branch below was unreachable: cancelling an
                # unknown or purged job answered `Failed to cancel job: Job …
                # not found` from the generic handler instead of this ack.
                try:
                    job = await job_service.get_job(job_id)
                except NotFoundError:
                    await sio.emit('error', {'message': f'Job {job_id} not found', 'job_id': job_id}, room=sid)
                    return
                if job.status.value == 'pending':
                    await job_service.update_job(job_id, status=JobStatus.CANCELLED)
                    await sio.emit('cancel_job_ack', {
                        'job_id': job_id,
                        'status': 'cancelled',
                        'message': 'Pending job cancelled'
                    }, room=sid)
                    return
                if job.status not in CANCELLABLE_JOB_STATUSES:
                    await sio.emit('cancel_job_ack', {
                        'job_id': job_id,
                        'status': 'cannot_cancel',
                        'message': f'Job is {job.status.value}, cannot cancel'
                    }, room=sid)
                    return

        # Job is currently being processed locally or on peer worker - signal cancellation
        provider = None
        runtime = None
        async with get_session_context() as session:
            job_service = get_job_service(session)
            try:
                job = await job_service.get_job(job_id)
            except NotFoundError:
                # Purged between the active check and this read: the cancel on
                # the worker (below) is still worth attempting, so fall through
                # with no provider rather than raising.
                job = None
            if job and job.provider_id:
                provider_service = get_provider_service(session)
                provider = await provider_service.get_provider(job.provider_id)
                runtime = await resolve_provider_runtime_async(provider)

        # Try to cancel on the provider worker without holding a database connection
        if provider and runtime:
            if runtime.mode == "in_process":
                try:
                    from services.engines.base import find_engine_for_job
                    from services.engines.engine_factory import get_engine

                    engine = find_engine_for_job(job_id) or get_engine(provider.id)
                    if engine and hasattr(engine, "cancel_job"):
                        await engine.cancel_job(job_id)
                        logger.info(f"[WebSocket] In-process engine acknowledged cancel for {job_id}")
                except Exception as cancel_err:
                    logger.warning(f"[WebSocket] Could not signal in-process engine to cancel: {cancel_err}")
            elif runtime.mode == "external_worker":
                try:
                    from infrastructure.worker_registry import request_worker_job_cancel

                    await request_worker_job_cancel(provider.id, job_id)
                except Exception as cancel_err:
                    logger.warning(f"[WebSocket] Could not signal external worker to cancel: {cancel_err}")

        # Mark as cancelled in DB
        async with get_session_context() as session:
            job_service = get_job_service(session)
            await job_service.update_job(job_id, status=JobStatus.CANCELLED)
        await sio.emit('cancel_job_ack', {
            'job_id': job_id,
            'status': 'cancellation_requested',
            'message': 'Job is running, cancellation signal sent'
        }, room=sid)
    except Exception as e:
        logger.error(f"[WebSocket] Cancel job error: {e}")
        await sio.emit('error', {
            'message': f'Failed to cancel job: {e!s}',
            'job_id': job_id
        }, room=sid)


@sio.event
async def ping(sid, data):
    """Handle ping for connection keepalive."""
    await sio.emit('pong', {'timestamp': datetime.now(timezone.utc).isoformat()}, room=sid)


@sio.event
async def request_replay(sid, data):
    """
    Handle replay request from client.
    Allows clients to request events from the replay buffer having a sequence number 
    greater than a client-provided last_sequence_number.
    """
    if not isinstance(data, dict):
        last_seq = data
    else:
        last_seq = data.get('last_sequence_number')
        
    if last_seq is None:
        await sio.emit('error', {'message': 'last_sequence_number is required'}, room=sid)
        return
        
    try:
        last_seq = int(last_seq)
    except (ValueError, TypeError, OverflowError):
        await sio.emit('error', {'message': 'last_sequence_number must be an integer'}, room=sid)
        return
        
    events = get_event_bus().get_replay_buffer()
    filtered_events = [
        event.to_dict() for event in events
        if event.sequence_number is not None and event.sequence_number > last_seq
    ]
    
    await sio.emit('replay_events', {'events': filtered_events}, room=sid)


# ============================================================================
# Utility Functions
async def broadcast_to_all(event_type: str, data: dict):
    """Broadcast an event to all connected clients."""
    await sio.emit(event_type, data)
# ============================================================================







# ============================================================================
# ASGI App for mounting in FastAPI
# ============================================================================

# Create ASGI app wrapper for Socket.IO
socket_app = socketio.ASGIApp(sio)
