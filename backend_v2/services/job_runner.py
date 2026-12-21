import asyncio
import random
from datetime import datetime, timezone

from core.entities import JobStatus, Provider
from core.events import EventType
from core.exceptions import NotFoundError
from core.workflow_parser import extract_models_from_workflow, extract_sampler_scheduler_from_workflow
from infrastructure.logging import get_logger
from services.job_processing import finalize_successful_job
from config import get_job_5xx_max_retries

# `ProviderService` is the accessor the load-balancing configuration is read
# through (`ProviderService.get_load_balancing_config`), and it is also the
# `monkeypatch.setattr` target the job-processing tests use. It used to be
# imported under a blanket F401 suppression because nothing in this module
# referenced the name; it is referenced now, and the suppression is gone with
# it.
from services.provider_service import ProviderService
from services.job_service import (
    FAILURE_UNEXPECTED,
    JobService,
)
from services.load_balancer import LoadBalancer
from services.load_balancer_factory import create_load_balancer
from services.provider_client import (
    JobCancelledError,
    JobTimeoutError,
    ProviderCallError,
)
from services.provider_runtime import resolve_provider_runtime_async

logger = get_logger("job_runner")


def track_attempt(job_service, job_id: str, *, provider_id: str | None, attempt: int):
    """Return a recorder for the outcome of a single provider attempt.

    Each call site closes its attempt with `await record("timeout"|"error"|...)`
    so `diagnostics.attempts` explains which providers were tried, in what
    order, and how long each took. Recording failures are swallowed — losing a
    diagnostic must never abort job execution.
    """
    started_at = datetime.now(timezone.utc)

    async def _record(outcome: str, error: str | None = None) -> None:
        duration = max((datetime.now(timezone.utc) - started_at).total_seconds(), 0.0)
        try:
            await job_service.record_attempt(
                job_id,
                provider_id=provider_id,
                attempt=attempt,
                outcome=outcome,
                error=error,
                duration_seconds=round(duration, 3),
            )
        except Exception as exc:  # pragma: no cover - record_attempt already guards
            logger.warning("job_attempt_record_failed", job_id=job_id, provider=provider_id, error=str(exc))

    return _record


async def mark_provider_exhausted(
    *,
    load_balancer: LoadBalancer,
    exhausted_providers: set[str],
    job_service,
    job_id: str,
    provider_id: str,
    message: str,
) -> None:
    """Release provider state and move the job back to pending before trying another provider."""
    await load_balancer.release_job(provider_id)
    exhausted_providers.add(provider_id)
    await job_service.update_job(
        job_id,
        status=JobStatus.PENDING,
        message=message,
    )


def read_fallback_enabled(session) -> bool:
    """Is provider failover allowed for jobs dispatched in this session?

    The flag lives in the `load_balancing_config` table and is read through
    the one accessor that already exists for it — `ProviderService.
    get_load_balancing_config` — rather than a second one, so the API route
    and the job path can never disagree about what the setting says.

    A missing attribute means "enabled": the setting has always defaulted to
    on, and a config object that cannot answer the question must not be read
    as "do not fail over".
    """
    config = ProviderService(session).get_load_balancing_config()
    return bool(getattr(config, "fallback_enabled", True))


def next_fallback_action(
    *,
    error_retryable: bool,
    targets: list | None,
    target_index: int,
    current_provider_id: str | None,
    fallback_enabled: bool,
) -> dict | None:
    """The next cross-provider target to try, or None.

    Same-provider model advancement already happened inside
    `provider_client`; re-dispatching it here would double-bill the same
    engine. A model-level advance therefore only happens when the next target
    names a different provider.
    """
    if not fallback_enabled or not error_retryable or not targets:
        return None
    # Scan forward for the next target naming a different provider. Checking
    # only `target_index + 1` returned None whenever two targets on the same
    # provider sat back-to-back (e.g. inferhub -> inferhub -> omniroute),
    # skipping the cross-provider target and letting generic failover send the
    # primary's model ID to the fallback provider (HTTP 404).
    for idx in range(target_index + 1, len(targets)):
        target = targets[idx]
        if not isinstance(target, dict) or not target.get("model_id"):
            continue
        if target.get("provider_id") == current_provider_id:
            continue
        return {
            "target_index": idx,
            "provider_id": target.get("provider_id"),
            "model_id": target["model_id"],
        }
    return None


async def select_next_provider(
    *,
    load_balancer: LoadBalancer,
    job_service,
    job_id: str,
    exhausted_providers: set[str],
    preferred_provider_id: str | None,
    required_models: dict | None = None,
    required_model_id: str | None = None,
    required_role: str | None = None,
    sampler_name: str | None = None,
    scheduler_name: str | None = None,
    task_type: str = "image",
    fallback_enabled: bool = True,
) -> Provider | None:
    """Select the next provider or fail the job when no providers remain.

    `fallback_enabled` is the user's "fail over to another provider" switch.
    It used to be a column nobody read: the balancer moved to the next
    candidate whatever it said, so turning it off persisted, the API
    answered "success", and the job still failed over. When it is off, the
    first provider that fails ends the job — with a diagnostic that says why
    — instead of silently trying the next one.
    """
    if exhausted_providers and not fallback_enabled:
        tried = ", ".join(sorted(exhausted_providers))
        logger.warning(
            "provider_failover_disabled",
            job_id=job_id,
            tried=sorted(exhausted_providers),
        )
        await job_service.update_job(
            job_id,
            status=JobStatus.FAILED,
            message=(f"Provider {tried} failed and fallback is disabled — the job was not retried on another provider"),
            error=(f"Provider {tried} failed and fallback is disabled, so the job was not retried on another provider"),
        )
        return None

    provider = await load_balancer.get_next_provider(
        preferred_provider_id=preferred_provider_id,
        required_models=required_models,
        required_model_id=required_model_id,
        sampler_name=sampler_name,
        scheduler_name=scheduler_name,
        exclude_provider_ids=exhausted_providers,
        task_type=task_type,
    )

    if provider:
        return provider

    # Same-model exhaustion names the role/model that could not be served,
    # so "no provider can run this exact model" is distinguishable from a
    # generic empty pool.
    if not exhausted_providers:
        logger.warning("no_providers", job_id=job_id, model_id=required_model_id, role=required_role)
        if required_model_id:
            detail = f"No available providers can serve model {required_model_id!r}"
            detail += f" for role `{required_role}`" if required_role else ""
            await job_service.update_job(job_id, status=JobStatus.FAILED, error=detail)
        else:
            await job_service.update_job(
                job_id,
                status=JobStatus.FAILED,
                error="No available providers",
            )
    else:
        logger.warning(
            "providers_exhausted",
            job_id=job_id,
            tried=list(exhausted_providers),
            model_id=required_model_id,
            role=required_role,
        )
        detail = f"All providers failed: {', '.join(exhausted_providers)}"
        if required_model_id:
            detail += f" (model {required_model_id!r}" + (f" for role `{required_role}`" if required_role else "") + ")"
        await job_service.update_job(
            job_id,
            status=JobStatus.FAILED,
            error=detail,
        )

    return None


async def maybe_retry_current_provider(
    *,
    job_service,
    job_id: str,
    provider_id: str,
    retry_count: int,
    max_retries: int,
    base_delay: float,
    max_delay: float,
    retry_message: str,
) -> tuple[bool, int]:
    """Apply retry backoff for the current provider if attempts remain."""
    next_retry_count = retry_count + 1
    if next_retry_count > max_retries:
        return False, next_retry_count

    # Full jitter. The exponential term alone is deterministic, so every job
    # that fails against the same unhealthy provider retries at exactly 1s, 2s,
    # 4s — they synchronise into a thundering herd on the provider's recovery
    # moment, which is the worst possible time. Equal jitter (half fixed, half
    # random) is used rather than full jitter so the first retry still happens
    # promptly: `delay * (0.5 + random.random() / 2)` keeps the schedule inside
    # [0.5x, 1.0x] of the intended backoff and the cap still holds.
    ceiling = min(base_delay * (2 ** (next_retry_count - 1)), max_delay)
    delay = ceiling * (0.5 + random.random() / 2)
    logger.info(
        "job_retry",
        job_id=job_id,
        delay=round(delay, 3),
        ceiling=ceiling,
        attempt=next_retry_count,
        provider=provider_id,
    )
    await job_service.update_job(
        job_id,
        status=JobStatus.RETRYING,
        message=retry_message.format(attempt=next_retry_count),
    )
    await asyncio.sleep(delay)
    return True, next_retry_count


async def _get_job_status(job_service, job_id: str):
    """Fetch latest job status or None when the job no longer exists."""
    try:
        job = await job_service.get_job(job_id)
        return job.status
    except NotFoundError:
        return None


async def signal_provider_cancellation(*, runtime, provider_id: str, job_id: str) -> bool:
    """Best-effort cancellation request to the active provider runtime."""
    try:
        if runtime.mode == "in_process":
            from services.engines.base import find_engine_for_job
            from services.engines.engine_factory import get_engine

            # Route to the engine instance actually streaming the job first;
            # the cache may have handed out a fresh instance since.
            engine = find_engine_for_job(job_id) or get_engine(provider_id)
            if engine is None or not hasattr(engine, "cancel_job"):
                logger.warning(
                    "provider_cancel_no_engine",
                    job_id=job_id,
                    provider=provider_id,
                    mode=runtime.mode,
                )
                return False
            cancelled = await engine.cancel_job(job_id)
            if cancelled:
                logger.info("provider_cancel_signaled", job_id=job_id, provider=provider_id, mode=runtime.mode)
            else:
                logger.warning(
                    "provider_cancel_not_confirmed",
                    job_id=job_id,
                    provider=provider_id,
                    mode=runtime.mode,
                )
            return bool(cancelled)

        if runtime.mode == "external_worker":
            from infrastructure.worker_registry import request_worker_job_cancel

            cancelled = await request_worker_job_cancel(provider_id, job_id)
            if cancelled:
                logger.info("provider_cancel_signaled", job_id=job_id, provider=provider_id, mode=runtime.mode)
                return True
            else:
                logger.warning("provider_cancel_not_connected", job_id=job_id, provider=provider_id, mode=runtime.mode)
            return cancelled

        logger.warning(
            "provider_cancel_wrong_mode",
            job_id=job_id,
            provider=provider_id,
            mode=runtime.mode,
        )
        return False
    except Exception as exc:
        logger.warning(
            "provider_cancel_signal_failed",
            job_id=job_id,
            provider=provider_id,
            mode=getattr(runtime, "mode", "unknown"),
            error=str(exc),
        )
    return False


async def _abort_provider_attempt(runtime, provider_id: str, job_id: str, load_balancer, error_type: str) -> None:
    """Cancel the in-flight work on a provider and record it as failed.

    Renamed from `_handle_provider_failure`, and no longer claims to do two
    things it did not do. The old docstring said it "checks job status. Returns
    True if the job is terminal" — but it never read `job_service`, never
    re-read the job, and ended in a bare `return False`. All three call sites
    discarded the return value anyway, so the advertised check had no effect
    either way. Rather than implement a status check no caller wanted, the
    parameter is gone and the name says what the function does.

    `error_type` was also unused; it is now in the log, because "we tried to
    cancel and could not confirm it" is not actionable without knowing whether
    the attempt timed out or errored.
    """
    cancel_signal_delivered = await signal_provider_cancellation(
        runtime=runtime,
        provider_id=provider_id,
        job_id=job_id,
    )
    if not cancel_signal_delivered:
        logger.warning(
            "provider_cancel_not_confirmed",
            job_id=job_id,
            provider=provider_id,
            error_type=error_type,
        )

    await load_balancer.report_failure(provider_id)


async def execute_job(
    job_id: str,
    preferred_provider_id: str | None = None,
    *,
    session_context_manager,
    process_image_background_fn,
    get_timeout_fn,
    get_max_retries_fn,
    get_retry_base_delay_fn,
    get_retry_max_delay_fn,
    get_stagger_delay_fn=None,
):
    """Execute a queued job against providers with retry and fallback handling."""
    # Bound before the try so the failure handler can always release/annotate,
    # even when the failure happened before a provider was ever selected.
    exhausted_providers: set[str] = set()
    current_provider: Provider | None = None
    load_balancer = None
    async with session_context_manager() as session:
        try:
            job_service = JobService(session)

            try:
                job = await job_service.get_job(job_id)
            except NotFoundError:
                logger.warning("job_not_found", job_id=job_id)
                return

            load_balancer = create_load_balancer(session, task_type=job.task_type)

            if job.status != JobStatus.PENDING:
                logger.debug("job_not_pending", job_id=job_id, status=job.status)
                return

            if preferred_provider_id is None:
                preferred_provider_id = (job.metadata_ or {}).get("preferred_provider_id")

            task_type = job.task_type
            timeout = get_timeout_fn(task_type)
            max_retries = get_max_retries_fn(task_type)
            base_delay = get_retry_base_delay_fn(task_type)
            max_delay = get_retry_max_delay_fn(task_type)
            stagger_delay = get_stagger_delay_fn() if get_stagger_delay_fn else 0.0

            retry_count = 0
            max_retries_5xx = get_job_5xx_max_retries(task_type)
            required_models = extract_models_from_workflow(job.workflow) if isinstance(job.workflow, dict) else {}
            # Same-model failover: the workflow's stamped exact model is a
            # hard filter at selection time, not a preference. The role name
            # rides along so exhaustion errors name it.
            required_model_id = (
                str(job.workflow.get("model")).strip() or None
                if isinstance(job.workflow, dict) and job.workflow.get("model")
                else None
            )
            required_role = (job.metadata_ or {}).get("llm_role") or (
                job.workflow.get("role") if isinstance(job.workflow, dict) else None
            )
            sampler_name, scheduler_name = (
                extract_sampler_scheduler_from_workflow(job.workflow)
                if isinstance(job.workflow, dict)
                else (None, None)
            )
            # Read once per job: the setting is a user preference, not
            # something that changes mid-job, and the accessor is the same one
            # the settings API writes through.
            fallback_enabled = read_fallback_enabled(session)

            fallback_targets = (
                job.workflow.get("_llm_fallback_targets") if isinstance(job.workflow, dict) else None
            ) or []
            target_index = int((job.metadata_ or {}).get("llm_target_index") or 0)

            async def _advance_cross_provider(error_retryable: bool = True) -> bool:
                """Move to the next target whose provider differs, if any."""
                nonlocal current_provider, target_index, required_model_id, preferred_provider_id, retry_count
                action = next_fallback_action(
                    error_retryable=error_retryable,
                    targets=fallback_targets,
                    target_index=target_index,
                    current_provider_id=current_provider.id if current_provider else None,
                    fallback_enabled=fallback_enabled,
                )
                if not action or current_provider is None:
                    return False
                failed_provider_id = current_provider.id
                await load_balancer.release_job(failed_provider_id)
                target_index = action["target_index"]
                required_model_id = action["model_id"]
                preferred_provider_id = action["provider_id"]
                if isinstance(job.workflow, dict):
                    job.workflow["model"] = action["model_id"]
                job.metadata_ = {
                    **(job.metadata_ or {}),
                    "llm_model": action["model_id"],
                    "llm_target_index": target_index,
                    "preferred_provider_id": action["provider_id"],
                }
                await job_service.update_job(
                    job_id,
                    workflow=job.workflow,
                    metadata=job.metadata_,
                    event_extra={
                        "phase": "stream_reset",
                        "stream_chunk": "",
                        "text": "",
                        "provider_id": action["provider_id"],
                        "model": action["model_id"],
                    },
                    event_type=EventType.JOB_PROGRESS,
                )
                logger.info(
                    "llm_model_fallback",
                    job_id=job_id,
                    from_provider=failed_provider_id,
                    to_provider=action["provider_id"],
                    model=action["model_id"],
                    target_index=target_index,
                )
                current_provider = None
                retry_count = 0
                return True

            while True:
                if current_provider is None or current_provider.id in exhausted_providers:
                    if exhausted_providers and stagger_delay > 0:
                        logger.info(
                            "failover_stagger",
                            job_id=job_id,
                            task_type=task_type,
                            delay=stagger_delay,
                            tried=list(exhausted_providers),
                        )
                        await asyncio.sleep(stagger_delay)

                    current_provider = await select_next_provider(
                        load_balancer=load_balancer,
                        job_service=job_service,
                        job_id=job_id,
                        exhausted_providers=exhausted_providers,
                        preferred_provider_id=preferred_provider_id,
                        required_models=required_models,
                        required_model_id=required_model_id,
                        required_role=required_role,
                        sampler_name=sampler_name,
                        scheduler_name=scheduler_name,
                        task_type=task_type,
                        fallback_enabled=fallback_enabled,
                    )

                    if not current_provider:
                        return
                    # If the load balancer routed straight to a fallback provider
                    # (e.g. because the primary was in circuit-breaker cooldown),
                    # switch `workflow["model"]` to that provider's configured
                    # fallback model ID so we never send the primary's model ID
                    # to another vendor (HTTP 404 Model not found).
                    if fallback_targets and current_provider.id != preferred_provider_id:
                        for _fb_idx, _fb_target in enumerate(fallback_targets):
                            if (
                                isinstance(_fb_target, dict)
                                and _fb_target.get("provider_id") == current_provider.id
                                and _fb_target.get("model_id")
                            ):
                                _fb_model = _fb_target["model_id"]
                                if _fb_model != required_model_id:
                                    target_index = _fb_idx
                                    required_model_id = _fb_model
                                    preferred_provider_id = current_provider.id
                                    if isinstance(job.workflow, dict):
                                        job.workflow["model"] = _fb_model
                                    job.metadata_ = {
                                        **(job.metadata_ or {}),
                                        "llm_model": _fb_model,
                                        "llm_target_index": target_index,
                                        "preferred_provider_id": current_provider.id,
                                    }
                                    await job_service.update_job(
                                        job_id,
                                        workflow=job.workflow,
                                        metadata=job.metadata_,
                                    )
                                    logger.info(
                                        "llm_model_matched_selected_provider",
                                        job_id=job_id,
                                        provider=current_provider.id,
                                        model=_fb_model,
                                        target_index=target_index,
                                    )
                                break
                    retry_count = 0

                attempt = retry_count + 1
                logger.info(
                    "job_processing",
                    job_id=job_id,
                    provider=current_provider.id,
                    attempt=attempt,
                    max_attempts=max_retries + 1,
                )

                # Always re-read: a provider failover resets retry_count to 0, so
                # gating this on `retry_count > 0` left `latest_status` as a
                # stale in-memory value and a job cancelled mid-flight on
                # provider A was still dispatched to provider B.
                # get_job raises NotFoundError for a missing job, so there is no
                # None case to branch on here.
                job = await job_service.get_job(job_id)
                latest_status = job.status
                if latest_status in {JobStatus.CANCELLED, JobStatus.COMPLETED, JobStatus.FAILED}:
                    logger.info(
                        "job_terminal_before_attempt",
                        job_id=job_id,
                        provider=current_provider.id,
                        status=latest_status.value,
                    )
                    await load_balancer.release_job(current_provider.id)
                    return

                await job_service.update_job(
                    job_id,
                    status=JobStatus.SENT_TO_PROVIDER,
                    provider_id=current_provider.id,
                    message=f"Starting on {current_provider.id}...",
                )

                record_attempt = track_attempt(
                    job_service,
                    job_id,
                    provider_id=current_provider.id,
                    attempt=attempt,
                )

                # Off the event loop: the sync resolver reads the database, and
                # this is the hottest coroutine in the app — every job, every
                # attempt.
                runtime = await resolve_provider_runtime_async(current_provider)
                if not runtime.connected:
                    logger.warning(
                        "provider_runtime_unavailable", job_id=job_id, provider=current_provider.id, mode=runtime.mode
                    )
                    await load_balancer.report_failure(current_provider.id)
                    await record_attempt("unavailable", f"Provider runtime {runtime.mode} unavailable")
                    await mark_provider_exhausted(
                        load_balancer=load_balancer,
                        exhausted_providers=exhausted_providers,
                        job_service=job_service,
                        job_id=job_id,
                        provider_id=current_provider.id,
                        message=f"Provider {current_provider.id} is unavailable, trying fallback...",
                    )
                    current_provider = None
                    continue

                total_nodes = len(job.workflow) if isinstance(job.workflow, dict) else 0

                try:
                    if runtime.mode == "in_process":
                        from services.engines.engine_factory import get_engine

                        engine = get_engine(current_provider.id, current_provider)
                        if not engine:
                            raise ProviderCallError(
                                f"In-process engine for {current_provider.id} could not be initialized",
                                provider_id=current_provider.id,
                                is_retryable=False,
                            )
                        if task_type == "llm":
                            from services.provider_client import call_in_process_llm_provider

                            final_result = await call_in_process_llm_provider(
                                engine=engine,
                                workflow=job.workflow,
                                job_id=job_id,
                                job_service=job_service,
                                timeout=timeout,
                                provider_id=current_provider.id,
                            )
                        elif task_type == "tts":
                            from services.provider_client import call_in_process_tts_provider

                            final_result = await call_in_process_tts_provider(
                                engine=engine,
                                workflow=job.workflow,
                                job_id=job_id,
                                job_service=job_service,
                                total_nodes=total_nodes,
                                timeout=timeout,
                                provider_id=current_provider.id,
                            )
                        else:
                            from services.provider_client import call_in_process_image_provider

                            final_result = await call_in_process_image_provider(
                                engine=engine,
                                workflow=job.workflow,
                                job_id=job_id,
                                job_service=job_service,
                                total_nodes=total_nodes,
                                timeout=timeout,
                                provider_id=current_provider.id,
                                metadata=job.metadata_,
                            )
                    elif runtime.mode == "external_worker":
                        from infrastructure.worker_registry import dispatch_job_to_worker

                        # Remote agents have no fast GPU tier contract: refuse
                        # honestly instead of dispatching a standard run.
                        if isinstance(job.metadata_, dict) and job.metadata_.get("fast_mode"):
                            raise ProviderCallError(
                                "Fast mode was requested, but this remote provider has no fast GPU tier. Turn Fast mode off, or use a Modal/Beam provider with Fast enabled.",
                                provider_id=current_provider.id,
                                is_retryable=False,
                            )

                        final_result = await dispatch_job_to_worker(
                            current_provider.id,
                            {
                                "id": job.id,
                                "workflow": job.workflow,
                                "metadata": job.metadata_ or {},
                            },
                            timeout=timeout,
                        )
                    else:
                        raise ProviderCallError(
                            f"Provider runtime for {current_provider.id} is unavailable",
                            provider_id=current_provider.id,
                            is_retryable=True,
                        )

                    latest_status = await _get_job_status(job_service, job_id)
                    if latest_status in {JobStatus.CANCELLED, JobStatus.FAILED, JobStatus.COMPLETED}:
                        logger.info(
                            "job_terminal_after_provider_response",
                            job_id=job_id,
                            provider=current_provider.id,
                            status=latest_status.value,
                        )
                        await load_balancer.release_job(current_provider.id)
                        return

                    if final_result.get("__handled_by_external_worker"):
                        await record_attempt("completed")
                        await load_balancer.report_success(current_provider.id)
                        await load_balancer.release_job(current_provider.id)
                    else:
                        await record_attempt("completed")
                        await finalize_successful_job(
                            job=job,
                            job_id=job_id,
                            job_service=job_service,
                            load_balancer=load_balancer,
                            provider_id=current_provider.id,
                            final_result=final_result,
                            process_image_background_fn=process_image_background_fn,
                        )
                    return

                except JobCancelledError as error:
                    logger.info(
                        "job_cancelled_by_provider", job_id=job_id, provider=current_provider.id, message=str(error)
                    )
                    await record_attempt("cancelled", str(error))
                    latest_status = await _get_job_status(job_service, job_id)
                    if latest_status != JobStatus.CANCELLED:
                        await job_service.update_job(
                            job_id,
                            status=JobStatus.CANCELLED,
                            message=str(error),
                            provider_id=current_provider.id,
                        )
                    await load_balancer.release_job(current_provider.id)
                    return

                except JobTimeoutError as error:
                    logger.warning("job_timeout", job_id=job_id, provider=current_provider.id)
                    await record_attempt("timeout", str(error) or "Provider timed out")
                    await _abort_provider_attempt(runtime, current_provider.id, job_id, load_balancer, "timeout")
                    should_retry, retry_count = await maybe_retry_current_provider(
                        job_service=job_service,
                        job_id=job_id,
                        provider_id=current_provider.id,
                        retry_count=retry_count,
                        max_retries=max_retries,
                        base_delay=base_delay,
                        max_delay=max_delay,
                        retry_message="Retrying after timeout (attempt {attempt})...",
                    )

                    if should_retry:
                        continue

                    logger.warning(
                        "provider_max_retries", job_id=job_id, provider=current_provider.id, retries=retry_count
                    )
                    if await _advance_cross_provider(True):
                        continue
                    await mark_provider_exhausted(
                        load_balancer=load_balancer,
                        exhausted_providers=exhausted_providers,
                        job_service=job_service,
                        job_id=job_id,
                        provider_id=current_provider.id,
                        message=f"Provider {current_provider.id} exhausted retries, trying fallback...",
                    )
                    current_provider = None
                    continue

                except ProviderCallError as error:
                    logger.warning(
                        "provider_error",
                        job_id=job_id,
                        provider=current_provider.id,
                        provider_error_id=error.provider_id,
                        error=str(error),
                    )
                    await record_attempt("retryable_error" if error.is_retryable else "error", str(error))
                    await _abort_provider_attempt(runtime, current_provider.id, job_id, load_balancer, "provider_error")
                    should_retry = False
                    if error.is_retryable:
                        # 5xx errors are server-side: retrying them N times on
                        # the same provider burns paid inferences before
                        # failover gets a chance. Use the reduced cap.
                        retry_cap = (
                            max_retries_5xx
                            if error.status_code is not None and 500 <= error.status_code < 600
                            else max_retries
                        )
                        should_retry, retry_count = await maybe_retry_current_provider(
                            job_service=job_service,
                            job_id=job_id,
                            provider_id=current_provider.id,
                            retry_count=retry_count,
                            max_retries=retry_cap,
                            base_delay=base_delay,
                            max_delay=max_delay,
                            retry_message="Retrying after error (attempt {attempt})...",
                        )

                    if should_retry:
                        continue
                    if await _advance_cross_provider(error.is_retryable):
                        continue

                    failed_provider_id = current_provider.id
                    await mark_provider_exhausted(
                        load_balancer=load_balancer,
                        exhausted_providers=exhausted_providers,
                        job_service=job_service,
                        job_id=job_id,
                        provider_id=failed_provider_id,
                        message=f"Switching providers after error on {failed_provider_id}...",
                    )
                    current_provider = None

                    if not error.is_retryable:
                        logger.warning(
                            "provider_non_retryable",
                            job_id=job_id,
                            provider=failed_provider_id,
                            error=str(error),
                        )

                    continue

                except asyncio.TimeoutError:
                    logger.error("job_timeout_exceeded", job_id=job_id, timeout=timeout)
                    await record_attempt("timeout", f"Timed out after {timeout}s")
                    await _abort_provider_attempt(
                        runtime, current_provider.id, job_id, load_balancer, "timeout_exceeded"
                    )
                    if await _advance_cross_provider(True):
                        continue
                    await mark_provider_exhausted(
                        load_balancer=load_balancer,
                        exhausted_providers=exhausted_providers,
                        job_service=job_service,
                        job_id=job_id,
                        provider_id=current_provider.id,
                        message=f"Provider {current_provider.id} timed out, trying fallback...",
                    )
                    current_provider = None
                continue

        except asyncio.CancelledError:
            # Cancellation is a `BaseException`, so the handler below never sees
            # it. `provider_job_counts` is class-level state that outlives the
            # job, so without this release a cancelled job left its provider
            # permanently one slot busier than it is, and `least-connections`
            # increasingly avoided it. Re-raise: the queue owns the task.
            if current_provider is not None and load_balancer is not None:
                await load_balancer.release_job(current_provider.id)
            raise
        except Exception as error:
            logger.error("job_processing_error", job_id=job_id, error=str(error), exc_info=True)

            try:
                if current_provider is not None and load_balancer is not None:
                    await load_balancer.release_job(current_provider.id)
                job_service = JobService(session)
                latest_status = await _get_job_status(job_service, job_id)
                if latest_status in {JobStatus.CANCELLED, JobStatus.COMPLETED, JobStatus.FAILED}:
                    return
                await job_service.mark_failed(
                    job_id,
                    error=str(error),
                    error_type=FAILURE_UNEXPECTED,
                )
            except Exception as update_error:
                logger.error("job_update_failed", job_id=job_id, error=str(update_error))
