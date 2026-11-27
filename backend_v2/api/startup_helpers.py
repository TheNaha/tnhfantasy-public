from datetime import datetime, timedelta, timezone

from api.deps import get_session_sync
from infrastructure.logging import get_logger
from services.job_service import JobService

logger = get_logger("startup_helpers")


def configure_worker_pool() -> None:
    """Set worker counts per category from the enabled providers.

    One worker per enabled provider in that category, floored at one so a
    category with no provider still has a pool to log and to recover into.

    The rule itself lives in `services/worker_pool_sizing` so the live resize on
    a provider toggle (`provider_runtime.monitor_provider_changes`) cannot drift
    from it again — it had, in two ways: hybrid providers sized no pool, and the
    LLM pool was sized by provider count instead of `llm.max_workers`.
    """
    try:
        from config import get_config
        from infrastructure.repositories import ProviderRepository
        from services.job_queue import queue_manager
        from services.worker_pool_sizing import compute_pool_sizing

        session = get_session_sync()
        try:
            provider_repo = ProviderRepository(session)
            enabled_providers = provider_repo.get_enabled()

            configured_llm = (get_config() or {}).get("llm", {}).get("max_workers", 2)
            sizing = compute_pool_sizing(
                enabled_providers, llm_max_workers=configured_llm
            )
            # "hybrid" is not a job pool — hybrid providers are already counted
            # toward both image and llm by the sizing rule.
            sizing = {k: v for k, v in sizing.items() if k in queue_manager.pools}
            queue_manager.resize(**sizing)
            logger.info("worker_pool_configured", **sizing)
        finally:
            session.close()
    except Exception as exc:
        logger.warning("worker_pool_error", error=str(exc))



async def recover_pending_jobs() -> None:
    """Recover pending and in-flight jobs after startup, routed by task_type."""
    try:
        from services.job_queue import queue_manager

        recovery_session = get_session_sync()
        try:
            recovery_job_service = JobService(recovery_session)
            await queue_manager.recover_pending_jobs(recovery_job_service)
        finally:
            recovery_session.close()
    except Exception as exc:
        logger.warning("job_recovery_failed", error=str(exc))



def cleanup_provider_state_artifacts(
    stale_downloading_after_minutes: int = 120,
    *,
    skip_orphan_cleanup: bool = False,
) -> None:
    """Reset stale downloading entries and optionally clean orphaned provider statuses.
    
    Does NOT purge provider records — let the discovery heartbeat system
    (POST /api/v2/providers/discovery) upsert live provider records.
    Providers from old backups are harmless; they get overwritten when
    the live container sends its first discovery heartbeat.
    
    Args:
        stale_downloading_after_minutes: Reset downloading statuses older than this.
        skip_orphan_cleanup: If True, skip deleting orphaned provider statuses.
            Use this on initial startup to avoid a race where providers haven't
            re-registered yet and their statuses would be wrongly deleted.
    """
    try:
        from infrastructure.repositories import ProviderRepository
        from infrastructure.repositories.model_repo_v2 import ModelRepositoryV2

        session = get_session_sync()
        try:
            provider_repo = ProviderRepository(session)
            all_providers = provider_repo.get_all()
            active_provider_ids = [p.id for p in all_providers]

            model_repo = ModelRepositoryV2(session)
            orphaned_result = {"deleted_count": 0, "orphaned_providers": []}
            if not skip_orphan_cleanup:
                orphaned_result = model_repo.cleanup_orphaned_provider_statuses(active_provider_ids)
            stale_before = datetime.now(timezone.utc) - timedelta(minutes=stale_downloading_after_minutes)
            stale_resets = model_repo.reset_stale_downloading_statuses(
                stale_before=stale_before,
                provider_names=active_provider_ids,
            )

            logger.info(
                "provider_state_cleanup_complete",
                active_providers=len(active_provider_ids),
                orphaned_statuses_deleted=orphaned_result.get("deleted_count", 0),
                stale_downloading_reset=stale_resets,
            )
        finally:
            session.close()
    except Exception as exc:
        logger.warning("provider_state_cleanup_failed", error=str(exc))


def reset_interrupted_reconciliations() -> None:
    """Reset any provider reconciliation states left in-progress across backend restarts."""
    try:
        from infrastructure.repositories import ProviderRepository
        from services.provider_service import ProviderService

        session = get_session_sync()
        try:
            repo = ProviderRepository(session)
            service = ProviderService(session)
            reset_count = 0
            for p in repo.get_all():
                recon = (p.config or {}).get("reconciliation_state", {})
                if recon.get("status") in ("reconciling", "queued"):
                    service.upsert_reconciliation_state(
                        p.id,
                        {
                            "status": "idle",
                            "phase": "idle",
                            "message": "Reconciliation interrupted by backend restart; click Reconcile or Quick Sync to resume.",
                        },
                    )
                    reset_count += 1
            if reset_count:
                session.commit()
                logger.info("reconciliations_interrupted_reset", count=reset_count)
        finally:
            session.close()
    except Exception as exc:
        logger.warning("reset_interrupted_reconciliations_failed", error=str(exc))
