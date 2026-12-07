import asyncio
import os

from sqlmodel import select

from api.deps import get_session_sync
from api.startup_helpers import (
    cleanup_provider_state_artifacts,
    configure_worker_pool,
    recover_pending_jobs,
)
from core.entities import ACTIVE_JOB_STATUSES, JobStatus
from infrastructure.background_tasks import (
    cancel_background_tasks,
    start_background_task,
)
from infrastructure.database import create_db_and_tables, vacuum_database
from infrastructure.http_client import close_http_client
from infrastructure.logging import get_logger
from infrastructure.scheduler import (
    add_interval_job,
    schedule_cleanup,
    schedule_preview_prefetch,
    schedule_vacuum,
    start_scheduler,
    stop_scheduler,
)
from services.job_queue import queue_manager
from services.job_service import FAILURE_FINALIZATION, JobService
from services.provider_runtime import monitor_provider_changes
from services.provider_telemetry_service import (
    start_telemetry_polling,
    stop_telemetry_polling,
)
from infrastructure.worker_registry import start_cross_process_dispatch_listener

logger = get_logger("lifecycle")

# How often the published provider-host set is re-read from the database.
#
# It has to be a timer, not a one-shot. The host a request is actually sent to is
# resolved from Docker per call, and it changes whenever a container is recreated
# or a provider registers itself — neither of which writes a provider row through
# the CRUD routes the set is otherwise refreshed from. A boot-time snapshot
# therefore goes stale silently, and every later call to the new host is sent
# WITHOUT the shared worker token and comes back 401, which is indistinguishable
# from an outage. It happened: `modal-zetsuke` answered 401 on every generation
# because its container had been recreated and the snapshot still held the old
# id.
#
# The previous code hid this by re-reading on a 30s TTL from inside
# `build_request()` — on the event loop, on the request path, once per request
# whose cache was cold. That is what was worth fixing, so the refresh moved to a
# timer instead of going back onto the request path.
PROVIDER_HOST_REFRESH_SECONDS = 60

# How often the job reaper sweeps for jobs that are wedged.
#
# Five minutes is short enough that a wedged job does not sit on the
# dashboard saying "generating" for an hour, and long enough that the sweep
# is noise next to the generation traffic.
JOB_REAPER_INTERVAL_SECONDS = 300


async def _process_image_background_for_recovery(image_path: str, job_id: str) -> None:
    """Apply thumbnail/metadata post-processing when recovering post-processing jobs.

    Jobs stuck in POST_PROCESSING crashed before the asset reconciler ran, so
    this re-runs reconciliation (thumbnails/blurhash/DB row) for each output.
    """
    try:
        from config import settings
        from services.asset_reconciler import reconcile_asset

        session = get_session_sync()
        try:
            job_metadata = None
            from core.entities import Job

            job = session.get(Job, job_id)
            if job:
                job_metadata = job.metadata_

            await asyncio.to_thread(
                reconcile_asset,
                session,
                image_path,
                user_id=settings.default_user_id,
                workspace=(job_metadata or {}).get("workspace", "main"),
                character_id=(job_metadata or {}).get("character_id"),
                story_id=(job_metadata or {}).get("story_id"),
                job_id=job_id,
                job_metadata=job_metadata,
                output_dir=settings.output_dir,
            )
        finally:
            session.close()
    except Exception as exc:
        logger.warning(
            "recovery_image_processing_failed",
            job_id=job_id,
            path=image_path,
            error=str(exc),
        )


def requeue_inflight_jobs_for_shutdown() -> int:
    """Reset in-flight jobs so startup recovery can safely re-enqueue them."""
    session = get_session_sync()
    try:
        job_service = JobService(session)
        inflight_jobs = job_service.get_running_jobs()
        requeued_count = 0

        for job in inflight_jobs:
            # Protect against races where a job transitions to terminal state
            # between the initial query and shutdown requeue mutation.
            try:
                session.refresh(job)
            except Exception as exc:
                logger.warning("shutdown_job_refresh_failed", job_id=str(getattr(job, "id", "?")), error=str(exc))
                continue

            # NARROWER THAN ACTIVE_JOB_STATUSES, on purpose: a POST_PROCESSING or
            # RETRYING job at shutdown has already paid for its inference, and
            # requeueing it would spend the provider's time again for nothing.
            # Only a job that was still rendering is worth re-running.
            active_states = set(ACTIVE_JOB_STATUSES) & {
                JobStatus.SENT_TO_PROVIDER,
                JobStatus.CONNECTED,
                JobStatus.PRE_GENERATION,
                JobStatus.GENERATING,
            }
            if job.status not in active_states:
                continue

            job.status = JobStatus.PENDING
            job.started_at = None
            job.completed_at = None
            # The claim marker too. PENDING-WITH-claim is not claimable -
            # the claim predicate is `status = 'PENDING' AND claimed_at IS
            # NULL` - so a requeued row that kept its claim sat in the queue
            # and was never picked up, until the next boot's claim reset
            # cleared it.
            job.claimed_at = None
            job.progress = 0.0
            job.overall_progress = 0.0
            job.message = "Requeued after server shutdown"
            job.error = None
            session.add(job)
            requeued_count += 1

        if requeued_count:
            session.commit()

        logger.info("shutdown_jobs_requeued", count=requeued_count)
        return requeued_count
    finally:
        session.close()


async def _reap_wedged_jobs() -> None:
    """Fail the jobs that are wedged.

    A job that is legitimately running is not touched: the window is that
    job's OWN task-type timeout, so a healthy 40-minute image generation is
    left alone.

    What this catches is the job whose own failure-recording failed. The
    runner's fallback when `mark_failed` raises is a log line and nothing
    else, so such a job stayed non-terminal until somebody restarted the
    process or clicked Recover - and the dashboard showed it as permanently
    "generating" in the meantime.
    """
    try:
        session = get_session_sync()
        try:
            service = JobService(session)
            stale = await service.fail_stale_running_jobs(timeout_seconds=None)
            stranded = await service.fail_stranded_pending_jobs()
        finally:
            session.close()
        count_stale = len(stale) if stale else 0
        count_stranded = len(stranded) if stranded else 0
        if stale or stranded:
            logger.info(
                "job_reaper_failed_wedged_jobs",
                stale=count_stale,
                stranded=count_stranded,
            )
        return {"stale_reaped": count_stale, "stranded_reaped": count_stranded}
    except Exception as exc:
        logger.warning("job_reaper_failed", error=str(exc))
        return {"error": str(exc)}


async def run_data_cleanup() -> None:
    """Run all periodic data cleanup tasks in one pass."""
    from api.startup_helpers import cleanup_provider_state_artifacts
    from infrastructure.repositories.model_repo_v2 import ModelRepositoryV2

    logger.info("data_cleanup_start")
    removed_orphans = 0
    try:
        cleanup_provider_state_artifacts(stale_downloading_after_minutes=120)
    except Exception as exc:
        logger.warning("data_cleanup_provider_state_failed", error=str(exc))

    try:
        await prune_stale_providers()
    except Exception as exc:
        logger.warning("data_cleanup_prune_failed", error=str(exc))

    try:
        session = get_session_sync()
        try:
            model_repo = ModelRepositoryV2(session)
            orphaned = model_repo.cleanup_orphaned_models()
            if orphaned > 0:
                removed_orphans = orphaned
                logger.info("data_cleanup_orphaned_models", removed=orphaned)
        finally:
            session.close()
    except Exception as exc:
        logger.warning("data_cleanup_orphaned_failed", error=str(exc))

    logger.info("data_cleanup_complete")
    return {"orphaned_models_removed": removed_orphans, "status": "completed"}


async def prune_stale_providers() -> None:
    """Remove provider records whose server-recorded discovery heartbeat is over 24 h old.

    The stamp this reads (`config["_server_last_seen_at"]`) is owned by the
    server; nothing writes it today, so this is a no-op until a discovery path
    starts recording one. That is deliberate: the policy question of whether an
    unused provider should be hard-deleted at all is open (see the maintenance
    audit), and until it is answered this may only act on data the server
    itself produced.
    """
    from datetime import datetime, timedelta, timezone

    from infrastructure.deps import get_session_sync
    from infrastructure.repositories import ProviderRepository

    logger.info("prune_stale_providers_start")
    try:
        session = get_session_sync()
        try:
            repo = ProviderRepository(session)
            all_providers = repo.get_all()
            now = datetime.now(timezone.utc)
            cutoff = now - timedelta(hours=24)
            pruned = 0
            for p in all_providers:
                config = p.config or {}
                # Only the namespaced, server-owned stamp is trusted. The
                # plain `last_seen_at` is client-writable through
                # `PATCH /providers/{id}` (`config` merges verbatim), and the
                # action here is a hard delete — so a request could schedule
                # any provider for removal. `provider_service` now strips both
                # keys from client payloads; this side reads only `_server.*`.
                last_seen = config.get("_server_last_seen_at")
                if last_seen and isinstance(last_seen, str):
                    try:
                        seen = datetime.fromisoformat(last_seen)
                        if seen.tzinfo is None:
                            seen = seen.replace(tzinfo=timezone.utc)
                        if seen < cutoff:
                            logger.info("pruning_stale_provider", provider_id=p.id, last_seen=last_seen)
                            repo.delete(p.id)
                            pruned += 1
                    except (ValueError, TypeError) as exc:
                        logger.debug(
                            "stale_provider_timestamp_parse_failed",
                            provider_id=p.id,
                            last_seen=last_seen,
                            error=str(exc),
                        )
            if pruned:
                logger.info("stale_providers_pruned", count=pruned)
            else:
                logger.info("prune_stale_providers_complete")
        finally:
            session.close()
    except Exception as exc:
        logger.warning("prune_stale_providers_failed", error=str(exc))


def _run_asset_migration() -> None:
    """Synchronous asset migration; invoked in a thread at startup."""
    try:
        from config import settings
        from services.asset_reconciler import move_existing_assets

        output_dir = settings.output_dir
        moved = move_existing_assets(output_dir, get_session_sync, user_id=settings.default_user_id)
        logger.info("asset_migration_complete", moved=moved)
    except Exception as exc:
        logger.warning("asset_migration_failed", error=str(exc))


def _warm_local_models() -> None:
    """Load the CPU embedding model and Laya before the first user turn.

    Both are lazy singletons whose load is ~seconds and happens inside
    `asyncio.to_thread` on the first request that needs them. Warming at
    startup keeps that cost off the first chat reply and the first lorebook
    query. Failures are logged at debug: a missing optional dependency must
    not fail startup.
    """
    try:
        from services.embedding_service import get_embedding_service

        get_embedding_service()._get_model()
        logger.info("embedding_model_warmed")
    except Exception as exc:
        logger.debug("embedding_warm_failed", error=str(exc))
    try:
        from services.laya_runner import get_laya_runner

        runner = get_laya_runner()
        if runner.is_available():
            # Warm the model the decisions role target actually resolves to.
            # Warming a hardcoded sibling (laya_multilingual while the target
            # is laya_english) left every first evaluate paying a fresh
            # ~24s load inside the step's timeout budget.
            warm_model_id = "laya_multilingual"
            try:
                from infrastructure.database import get_session_sync
                from services.llm_config import resolve_llm_target

                _warm_session = get_session_sync()
                try:
                    warm_model_id = resolve_llm_target("decisions", _warm_session).model_id or warm_model_id
                finally:
                    _warm_session.close()
            except Exception as exc:
                logger.debug("laya_warm_target_resolve_failed", error=str(exc))
            runner._ensure_loaded(warm_model_id)
            logger.info("laya_model_warmed", model_id=warm_model_id)
    except Exception as exc:
        logger.debug("laya_warm_failed", error=str(exc))


async def startup_application(process_job, ws_manager):
    """Run application startup side effects and return tracked background tasks."""
    logger.info("startup_init", phase="database")
    create_db_and_tables()

    logger.info("startup_init", phase="provider_state_cleanup")
    cleanup_provider_state_artifacts(skip_orphan_cleanup=True)

    logger.info("startup_init", phase="job_processor")
    queue_manager.set_processor(process_job)

    # One-time, idempotent relocation of the legacy flat output tree into the
    # partitioned /{user_id}/{workspace}/ layout + DB-backed asset index.
    # Runs in a background thread so startup isn't blocked (≈15s for 13k files);
    # re-runs are no-ops once files are already partitioned.
    logger.info("startup_init", phase="asset_migration")
    start_background_task(
        asyncio.to_thread(
            _run_asset_migration,
        ),
        task_name="asset_migration",
        timeout=600.0,
    )

    logger.info("startup_init", phase="worker_pool")
    configure_worker_pool()

    from api.startup_helpers import reset_interrupted_reconciliations

    await asyncio.to_thread(reset_interrupted_reconciliations)

    # Which hosts count as "one of our providers" decides whether an outbound
    # management call carries the shared worker token. That answer is read on
    # the event loop from a published set, so it has to be published before the
    # first request — `build_request()` is synchronous and cannot move the read
    # off the loop itself. Until it is published the set is `None`, which the
    # reader treats as "could not tell" and attaches the token anyway; priming
    # here turns that from "every host gets the token" into a real answer.
    from infrastructure.http_client import load_known_provider_hosts

    hosts = await asyncio.to_thread(load_known_provider_hosts, force=True)
    logger.info(
        "startup_init",
        phase="provider_hosts",
        resolved=hosts is not None,
        count=len(hosts) if hosts else 0,
    )

    # ...and it has to be KEPT current, which a boot-time snapshot does not do.
    #
    # The host a request is actually sent to comes from Docker, resolved per
    # call, and it changes whenever a container is recreated or a provider
    # registers itself — neither of which writes a provider row through the CRUD
    # routes this snapshot is refreshed from. So the set goes stale silently and
    # every subsequent call to the new host is sent WITHOUT the token and comes
    # back 401, which reads exactly like an outage. That is not hypothetical: it
    # is what broke `modal-zetsuke` here.
    #
    # The old code hid this by re-reading the database on a 30 s TTL — from the
    # event loop, on the request path, which is the thing that was worth fixing.
    # So both: publish once so the request path never does I/O, and refresh on a
    # timer so it converges.
    async def _refresh_provider_hosts():
        await asyncio.to_thread(load_known_provider_hosts, force=True)

    logger.info("startup_init", phase="job_queue")
    await queue_manager.start()

    # Optional CPU preload. Skipped under pytest: the boot-smoke test runs the
    # real lifespan and does not stub `start_background_task`, so an ungated
    # warm would download the embedding and Laya weights mid-test.
    if not os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get(
        "COMFY_WARM_LOCAL_MODELS", "1"
    ).strip().lower() not in ("0", "false", "no"):
        start_background_task(
            asyncio.to_thread(_warm_local_models),
            task_name="warm_local_models",
            timeout=300,
        )

    logger.info("startup_init", phase="provider_monitor")
    provider_monitor_task = start_background_task(
        monitor_provider_changes(),
        task_name="provider_monitor",
        timeout=None,
    )

    logger.info("startup_init", phase="provider_telemetry")
    telemetry_task = start_background_task(
        start_telemetry_polling(),
        task_name="provider_telemetry",
        timeout=None,
    )

    logger.info("startup_init", phase="job_recovery")
    await _run_job_recovery_phase()

    logger.info("startup_init", phase="scheduler")
    start_scheduler()
    add_interval_job(
        _refresh_provider_hosts,
        interval_seconds=PROVIDER_HOST_REFRESH_SECONDS,
        job_id="provider_host_refresh",
        # Not immediately: startup published it microseconds ago, and running it
        # twice back to back buys nothing.
        start_immediately=False,
    )

    schedule_vacuum(vacuum_database, interval_seconds=86400)
    from services.model_preview_service import (
        PREVIEW_PREFETCH_INTERVAL_SECONDS,
        prefetch_stale_model_previews,
    )

    schedule_preview_prefetch(
        prefetch_stale_model_previews,
        interval_seconds=PREVIEW_PREFETCH_INTERVAL_SECONDS,
    )

    logger.info("startup_init", phase="data_cleanup")
    schedule_cleanup(run_data_cleanup, interval_seconds=3600)

    # The job reaper.
    #
    # `fail_stale_running_jobs` and `fail_stranded_pending_jobs` used to run
    # ONLY at boot and on a manual `POST /api/jobs/recover`. A job whose own
    # failure-recording failed - the runner's fallback is a log line and
    # nothing else - therefore stayed non-terminal until somebody restarted
    # the process or clicked Recover, and the dashboard showed it as
    # permanently "generating".
    #
    # Both sweeps are idempotent and use the atomic `update_where_status`
    # guard, so running them on a timer is safe: a job that is still
    # legitimately running is not touched, because the window is that job's
    # OWN task-type timeout.
    add_interval_job(
        _reap_wedged_jobs,
        interval_seconds=JOB_REAPER_INTERVAL_SECONDS,
        job_id="job_reaper",
        start_immediately=False,
    )

    from config import get_config

    idle_sim_env = os.getenv("COMFY_IDLE_SIM_ENABLED", "").strip().lower()
    if idle_sim_env in ("1", "true", "yes"):
        idle_sim_enabled = True
    elif idle_sim_env in ("0", "false", "no"):
        idle_sim_enabled = False
    else:
        idle_sim_enabled = bool(get_config().get("ai", {}).get("idleSimEnabled", False))

    from services.agent_simulation import run_idle_simulation_tick

    interval_env = os.getenv("COMFY_IDLE_SIM_INTERVAL_SECONDS")
    try:
        interval = (
            int(interval_env) if interval_env else int(get_config().get("ai", {}).get("idleSimIntervalSeconds", 600))
        )
    except (TypeError, ValueError):
        interval = 600
    if interval <= 0:
        interval = 600
    if idle_sim_enabled:
        add_interval_job(
            run_idle_simulation_tick,
            interval_seconds=interval,
            job_id="idle_simulation",
            start_immediately=False,
        )
        logger.info("idle_simulation_registered", enabled=True, interval_seconds=interval)
    else:
        logger.info("idle_simulation_disabled")
    logger.info("startup_init", phase="civitai_resync")
    from api.routes.models.maintenance import (
        CIVITAI_FULL_RESYNC_INTERVAL_SECONDS,
        CIVITAI_RANDOM_RESYNC_INTERVAL_SECONDS,
        run_background_resync,
        run_randomized_background_resync,
    )

    # Run a deep CivitAI resync across all eligible models
    add_interval_job(
        run_background_resync,
        interval_seconds=CIVITAI_FULL_RESYNC_INTERVAL_SECONDS,
        job_id="civitai_resync_job",
        start_immediately=False,
    )
    # Run rapid incremental resyncs on random batches of models
    add_interval_job(
        run_randomized_background_resync,
        interval_seconds=CIVITAI_RANDOM_RESYNC_INTERVAL_SECONDS,
        job_id="civitai_resync_random",
        start_immediately=False,
    )
    logger.info("startup_init", phase="in_process_reconcile")
    from services.in_process_reconciliation import (
        IN_PROCESS_RECONCILE_INTERVAL_SECONDS,
        run_periodic_in_process_reconciliation,
    )

    # In-process replacement for the container workers' 2h force-reconcile
    # loop: without it, model drift on serverless volumes is only fixed on a
    # manual trigger.
    add_interval_job(
        run_periodic_in_process_reconciliation,
        interval_seconds=IN_PROCESS_RECONCILE_INTERVAL_SECONDS,
        job_id="in_process_reconcile",
        start_immediately=False,
    )

    # Every startup step announces itself with a `startup_init` phase marker, and
    # this one had none — so a boot test could see 12 of 13 steps and had no way
    # to know the event-broadcast listener was missing. The marker is the only
    # thing that makes a step observable; add it.
    logger.info("startup_init", phase="websocket")
    broadcast_task = start_background_task(
        ws_manager.start_broadcasting(),
        task_name="websocket_broadcast",
        timeout=None,
    )

    # Cross-process remote agent dispatch listener: LISTENs on the
    # worker_dispatch Postgres channel and forwards jobs to local WebSocket
    # workers. Runs on every process so any process can dispatch to a remote
    # agent connected to any other process.
    logger.info("startup_init", phase="cross_process_dispatch")
    dispatch_listener_task = start_background_task(
        start_cross_process_dispatch_listener(),
        task_name="cross_process_dispatch",
        timeout=None,
    )

    logger.info("startup_init", phase="world_integration")
    from services.world_integration_service import start_world_integration_service

    start_background_task(
        start_world_integration_service(),
        task_name="world_integration",
        timeout=None,
    )

    logger.info("startup_complete")
    return {
        "provider_monitor_task": provider_monitor_task,
        "telemetry_task": telemetry_task,
        "broadcast_task": broadcast_task,
        "dispatch_listener_task": dispatch_listener_task,
    }


async def _shutdown_engine_cache() -> None:
    """Close every cached engine's client before the shared HTTP client goes.

    Every cached engine owns its own httpx or Modal client — Beam, DirectComfy,
    the LLM engines, and the two Modal engines. `clear_engine_cache` had **no
    production caller at all**: its docstring named this shutdown path, and the
    path did not exist. Those pools were leaked until the process exited, and
    with a 30-minute engine TTL they accumulated across every credential
    rotation on top of that.

    An engine that still has a job streaming through it is deferred, not closed,
    so this cannot abort a generation the provider already billed — the close
    lands when the last job finishes. Never raises: shutdown must reach the
    http-client step below.
    """
    try:
        from services.engines.engine_factory import clear_engine_cache

        clear_engine_cache()
    except Exception as exc:
        logger.warning("shutdown_engine_cache_failed", error=str(exc))


async def shutdown_application(
    ws_manager, provider_monitor_task, telemetry_task, broadcast_task, dispatch_listener_task=None
) -> None:
    """Run application shutdown side effects in a controlled order."""
    logger.info("shutdown", phase="websocket")
    await ws_manager.stop_broadcasting()
    broadcast_task.cancel()
    try:
        await broadcast_task
    except (asyncio.CancelledError, TimeoutError):
        pass

    logger.info("shutdown", phase="cross_process_dispatch")
    if dispatch_listener_task is not None:
        dispatch_listener_task.cancel()
        try:
            await dispatch_listener_task
        except asyncio.CancelledError:
            pass

    logger.info("shutdown", phase="provider_monitor")
    provider_monitor_task.cancel()
    try:
        await provider_monitor_task
    except asyncio.CancelledError:
        pass

    logger.info("shutdown", phase="provider_telemetry")
    await stop_telemetry_polling()

    logger.info("shutdown", phase="background_tasks")
    cancelled_task_count = await cancel_background_tasks()
    logger.info("background_tasks_cancelled", count=cancelled_task_count)

    logger.info("shutdown", phase="scheduler")
    stop_scheduler()

    logger.info("shutdown", phase="job_queue")
    await queue_manager.stop()

    logger.info("shutdown", phase="job_requeue")
    try:
        requeue_inflight_jobs_for_shutdown()
    except Exception as exc:
        logger.warning("shutdown_job_requeue_failed", error=str(exc))

    logger.info("shutdown", phase="engines")
    await _shutdown_engine_cache()

    logger.info("shutdown", phase="http_client")
    # Guarded, and for a reason that is not hypothetical: the shared httpx pool's
    # `aclose()` reaches `anyio`'s transport teardown, which raises
    # `RuntimeError: Event loop is closed` if the loop has already gone. That
    # happens whenever shutdown is entered from a context whose loop was closed
    # first — which is exactly what a test suite, or an embedding that drives the
    # ASGI app by hand, produces. An unguarded `await` here turns a successful
    # shutdown into a crash on its very last line, after every other phase has
    # already run, and it is the tail of the lifespan so the failure surfaces in
    # the *caller's* context with nothing pointing at shutdown.
    try:
        await close_http_client()
    except RuntimeError as exc:
        if "Event loop is closed" not in str(exc):
            raise
        logger.debug("shutdown_http_client_on_closed_loop")
    except Exception as exc:
        logger.warning("shutdown_http_client_failed", error=str(exc))

    logger.info("shutdown_complete")


async def _run_job_recovery_phase() -> None:
    """Resume interrupted jobs at boot — post-processing first, then the sweep.

    Order is load-bearing. `recover_pending_jobs` calls `QueueManager.recover`,
    whose Postgres path runs `_reset_claims_and_requeue_sync`: an UPDATE that sets
    every job in SENT_TO_PROVIDER / CONNECTED / PRE_GENERATION / GENERATING /
    RETRYING back to PENDING and clears its claim markers. POST_PROCESSING is
    excluded by that SQL, and PENDING-with-no-claim IS the claim predicate, so
    once the sweep has run a live worker picks the job up and re-runs the entire
    PAID generation.

    So the jobs that were mid-finalisation must be finished or failed BEFORE the
    sweep — otherwise `recover_post_processing_jobs` queries `status ==
    POST_PROCESSING` and finds nothing, because the sweep just moved them all. The
    images that were already paid for get regenerated and the outputs the first
    finalization was mid-way through writing get overwritten. Shutdown protects
    these rows on the way out (`requeue_inflight_jobs_for_shutdown` excludes
    POST_PROCESSING/RETRYING); starting in the wrong order undoes that protection.
    """
    await recover_post_processing_jobs()
    await recover_pending_jobs()


async def recover_post_processing_jobs(process_image_background_fn=None) -> int:
    """Resume jobs that already have persisted outputs but were not marked completed yet.

    The finalisation is AWAITED, not scheduled. That is the whole point of
    this pass, and it is what the ordering in `_run_job_recovery_phase`
    depends on: the startup sweep runs next, and it moves every active job
    back to PENDING - including a POST_PROCESSING job, which is the one
    state where being moved means the paid generation runs a second time.

    So the jobs are read first, the read session is closed, and each
    finalisation then runs to completion on its own session. Holding the
    read session open across the await would keep a read transaction open
    on the very rows being written.
    """
    from core.entities import Job
    from services.job_processing import finalize_persisted_job_outputs

    process_image_background_fn = process_image_background_fn or _process_image_background_for_recovery

    session = get_session_sync()
    try:
        pending = [
            (job.id, list(job.outputs or []), job.provider_id)
            for job in session.exec(select(Job).where(Job.status == JobStatus.POST_PROCESSING)).all()
        ]
        # End the read transaction. The finalisation writes through its own
        # session, and holding a read transaction open on the very rows
        # being written is a lock wait on SQLite and a stale snapshot on
        # Postgres.
        session.rollback()

        recovered = 0
        for job_id, outputs, provider_id in pending:
            if not outputs:
                await _fail_post_processing_without_outputs(session, job_id)
                continue

            try:
                job_service = JobService(session)
                await finalize_persisted_job_outputs(
                    job_service=job_service,
                    job_id=job_id,
                    outputs=outputs,
                    provider_id=provider_id,
                    load_balancer=None,
                    process_image_background_fn=process_image_background_fn,
                    await_completion=True,
                )
                recovered += 1
            except Exception as exc:
                # One job's failure must not stop the others from being recovered.
                logger.warning("post_processing_recovery_failed", job_id=job_id, error=str(exc))

        if recovered:
            logger.info("post_processing_jobs_recovered", count=recovered)
        return recovered
    finally:
        session.close()


async def _fail_post_processing_without_outputs(session, job_id: str) -> None:
    """A job in post-processing with no outputs cannot be finalised.

    It is failed through `mark_failed` rather than by writing the row
    directly, so the failure reaches the frontend as an event. The direct
    write it replaced emitted nothing, so the job sat FAILED in the database
    and the browser waited for a completion that was never announced.
    """
    try:
        service = JobService(session)
        await service.mark_failed(
            job_id,
            error="Job entered post-processing without persisted outputs",
            error_type=FAILURE_FINALIZATION,
        )
    except Exception as exc:
        logger.warning("post_processing_recovery_fail_failed", job_id=job_id, error=str(exc))
