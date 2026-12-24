import asyncio
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

from infrastructure.deps import get_session_context
from config import settings
from core.entities import JobStatus
from core.exceptions import NotFoundError, TTSOutputUnavailableError, WorldConflict
from core.pipeline_limits import MAX_AUTONOMOUS_TURNS, UPDATER_GATE_THRESHOLD
from infrastructure.background_tasks import start_background_task
from infrastructure.logging import get_logger
from services.chat_utils import extract_first_text
from services.image_processing import build_job_outputs, normalize_persisted_output
from services.job_service import FAILURE_FINALIZATION
from services.orchestrator_service import (
    IMAGE_TOOL_NAME,
    get_max_agentic_depth,
    tool_counter_key,
)
from services.pipeline_runner import USER_STAGE, run_stage, stage
from services.pipeline_stages import chain_stage

logger = get_logger("job_processing")


def get_default_checkpoint() -> str:
    """The configured default checkpoint, or the well-known base name.

    Delegates to `config.resolve_default_checkpoint`, which is the single
    reader of that key. This copy returned `None` when the key was present but
    empty, so a config with `default_checkpoint: ""` produced a job whose
    checkpoint was `None` and the failure surfaced much later as a
    missing-model error naming `None`.
    """
    from config import resolve_default_checkpoint

    return resolve_default_checkpoint()


_finalizing_jobs: set[str] = set()
_finalizing_jobs_lock = None


def _get_finalization_lock():
    """Lazy initialization of asyncio.Lock to avoid event loop issues at import time."""
    global _finalizing_jobs_lock
    if _finalizing_jobs_lock is None:
        _finalizing_jobs_lock = asyncio.Lock()
    return _finalizing_jobs_lock


async def _reserve_finalization(job_id: str) -> bool:
    async with _get_finalization_lock():
        if job_id in _finalizing_jobs:
            return False
        _finalizing_jobs.add(job_id)
        return True


async def _release_finalization(job_id: str) -> None:
    async with _get_finalization_lock():
        _finalizing_jobs.discard(job_id)


async def cancel_job(
    *,
    job_service,
    job_id: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Cancel a queued or in-flight job and report what happened.

    The provider signal is best-effort: the terminal CANCELLED state is always
    recorded, and the job runner stops on its next status check regardless of
    whether the worker acknowledged the request. Terminal jobs raise
    ValidationError because there is no provider work left to stop.
    """
    from services.job_runner import signal_provider_cancellation
    from services.provider_runtime import resolve_provider_runtime
    from services.provider_service import ProviderService

    job = await job_service.get_job(job_id)
    provider_id = job.provider_id
    provider_signalled = False

    if provider_id:
        try:
            provider = await ProviderService(job_service.session).get_provider(provider_id)
            runtime = resolve_provider_runtime(provider)
            provider_signalled = await signal_provider_cancellation(
                runtime=runtime,
                provider_id=provider_id,
                job_id=job_id,
            )
        except Exception as exc:
            # The provider record may be gone or unreachable — still cancel the
            # job locally so it stops occupying the queue.
            logger.warning("job_cancel_provider_signal_failed", job_id=job_id, error=str(exc))

    cancelled = await job_service.cancel_job(job_id, reason=reason)
    logger.info(
        "job_cancelled",
        job_id=job_id,
        provider_id=provider_id,
        provider_signalled=provider_signalled,
    )

    return {
        "job_id": cancelled.id,
        "job_status": cancelled.status.value,
        "provider_id": provider_id,
        "provider_signalled": provider_signalled,
    }


def normalize_external_outputs(outputs, *, allow_text: bool = False) -> list[dict[str, Any]]:
    """Accept structured persisted outputs and, for LLM jobs, text outputs."""
    if not isinstance(outputs, list):
        raise ValueError("Worker result outputs must be a list")

    normalized = []
    for output in outputs:
        if not isinstance(output, dict):
            raise ValueError("External worker outputs must be structured objects")
        if allow_text and (output.get("content") is not None or output.get("text") is not None):
            normalized.append(
                {
                    "type": "text",
                    "content": output.get("content", output.get("text")),
                    "role": output.get("role", "assistant"),
                }
            )
            continue
        if not output.get("filename"):
            raise ValueError("External worker outputs must include filename")
        if not (output.get("relative_path") or output.get("path") or output.get("subfolder")):
            raise ValueError("External worker outputs must include a persisted path")
        normalized.append(normalize_persisted_output(output))

    return normalized


async def mark_job_post_processing(
    *,
    job_service,
    job_id: str,
    outputs: list[dict[str, Any]],
    provider_id: str | None = None,
) -> None:
    await job_service.update_job(
        job_id,
        status=JobStatus.POST_PROCESSING,
        outputs=outputs,
        progress=100,
        overall_progress=100,
        provider_id=provider_id,
    )


async def complete_job(
    *,
    job_service,
    job_id: str,
    outputs: list[dict[str, Any]],
    provider_id: str | None = None,
    load_balancer=None,
    event_extra: dict | None = None,
    timings: dict[str, Any] | None = None,
) -> None:
    # Note: duration_seconds is already saved to image metadata in build_job_outputs
    # via full_metadata["job"] = {"duration_seconds": ...}
    update_args: dict[str, Any] = {
        "status": JobStatus.COMPLETED,
        "outputs": outputs,
        "progress": 100,
        "overall_progress": 100,
        "provider_id": provider_id,
    }
    if event_extra is not None:
        update_args["event_extra"] = event_extra
    if timings is not None:
        update_args["timings"] = timings
    await job_service.update_job(job_id, **update_args)

    if load_balancer and provider_id:
        await load_balancer.report_success(provider_id)
        await load_balancer.release_job(provider_id)


async def wait_for_gallery_outputs(
    outputs: list[dict[str, Any]],
    *,
    resolve_output_path=None,
    attempts: int = 20,
    delay_seconds: float = 0.5,
) -> None:
    """Wait until every image output actually exists on disk.

    The DB-backed asset index replaces the old in-memory GalleryIndexer, so we
    verify files exist on the filesystem directly (the worker writes them before
    completion) rather than depending on an index that may not be populated yet.

    Raises `ProviderCallError` if the files never appear. Returning quietly used
    to let `complete_when_ready` mark the job COMPLETED with no image on disk:
    the user got a green tick and an empty gallery, and nothing anywhere
    recorded that the worker had reported a `completed` event for output it
    never wrote. Raising keeps the failure on the retry/failover path, which is
    the only place that can still recover it.
    """
    import os

    # Local import: `provider_client` imports from this module, so a top-level
    # import here is a cycle.
    from services.provider_client import ProviderCallError

    output_paths = [
        output.get("path") or output.get("relative_path")
        for output in outputs
        if isinstance(output, dict) and output.get("filename")
    ]
    output_paths = [p for p in output_paths if p]
    if not output_paths:
        return

    # Workers may return relative paths (e.g. YYYY/MM/DD/name.png); resolve them
    # against OUTPUT_DIR so the existence check actually matches on disk.
    def _absolutize(p: str) -> str:
        return p if os.path.isabs(p) else os.path.join(settings.output_dir, p)

    output_paths = [_absolutize(p) for p in output_paths]

    for _ in range(attempts):
        missing = [p for p in output_paths if not os.path.exists(p)]
        if not missing:
            return
        last_missing = missing
        await asyncio.sleep(delay_seconds)

    raise ProviderCallError(
        f"Worker reported {len(output_paths)} image output(s) but "
        f"{len(last_missing)} never appeared on disk after "
        f"{attempts * delay_seconds:.0f}s (first missing: {last_missing[0]})",
        is_retryable=True,
    )


def _turn_binding(session, job_id: str, meta: dict, *, story=False):
    """Locate the exact paid artifact. A different commit at the tip cannot stand in for it."""
    from sqlmodel import select
    from core.entities import Timeline, TimelineCommit, StoryBeat, Message
    from services.play_guard import play_origin
    from services.world_integration_service import SOURCE_JOB_ID_METADATA_KEY

    if story:
        query = (
            select(TimelineCommit)
            .join(StoryBeat, TimelineCommit.beat_id == StoryBeat.id)
            .where(StoryBeat.source_job_id == job_id)
        )
    else:
        query = (
            select(TimelineCommit)
            .join(Message, TimelineCommit.message_id == Message.id)
            .where(
                Message.chat_id == meta.get("chat_id"),
                Message.message_metadata[SOURCE_JOB_ID_METADATA_KEY].as_string() == job_id,
            )
        )
    previous = meta.get("play_origin") or {}
    if previous.get("timeline_id"):
        query = query.where(TimelineCommit.timeline_id == previous["timeline_id"])
    commit = session.exec(query).first()
    if not commit:
        return None, None
    timeline = session.get(Timeline, commit.timeline_id, populate_existing=True)
    if timeline.head_commit_id != commit.id or (previous and timeline.play_version != previous["play_version"] + 1):
        return commit, None
    return commit, play_origin(timeline, meta.get("branch_id"))


def _stale_result(session, meta, job_type):
    from services.play_guard import matches_origin
    from services import timeline_service as ts
    from core.entities import Chat, Story, Timeline

    if meta.get("world_disposition") == "superseded":
        return True
    if meta.get("play_origin"):
        return not matches_origin(session, meta["play_origin"])
    if job_type not in ("chat_reply", "story_continue", "state_updater", "memory_extraction", "narrator"):
        return False
    ident = meta.get("chat_id") or meta.get("story_id")
    if not ident:
        return False
    owner = session.get(Chat if meta.get("chat_id") else Story, ident)
    if not owner or not getattr(owner, "timeline_id", None):
        return False
    timeline = session.get(Timeline, owner.timeline_id)
    tip = ts.tip_commit(session, timeline) if timeline else None
    return bool(tip and tip.id != timeline.head_commit_id)


async def _supersede(job_service, job_id, metadata, outputs, provider_id, load_balancer):
    """Keep the original paid output on Job, but never resend its content as a live reply."""
    await job_service.update_job(
        job_id,
        status=JobStatus.COMPLETED,
        outputs=outputs,
        progress=100,
        overall_progress=100,
        provider_id=provider_id,
        metadata_={**metadata, "world_disposition": "superseded"},
        event_extra={
            "world_disposition": "superseded",
            "outputs": [],
            "content": None,
            "metadata": {"world_disposition": "superseded"},
        },
    )
    if load_balancer and provider_id:
        await load_balancer.report_success(provider_id)
        await load_balancer.release_job(provider_id)


async def finalize_persisted_job_outputs(
    *,
    job_service,
    job_id: str,
    outputs: list[dict[str, Any]],
    provider_id: str | None = None,
    load_balancer=None,
    process_image_background_fn: Callable[[str, str], Awaitable[Any]] | None = None,
    event_extra: dict | None = None,
    timings: dict[str, Any] | None = None,
    await_completion: bool = False,
) -> None:
    try:
        job = await job_service.get_job(job_id)
    except NotFoundError:
        logger.warning("job_finalize_not_found", job_id=job_id)
        return

    if job.status == JobStatus.COMPLETED:
        logger.debug("job_finalize_skipped_completed", job_id=job_id)
        return

    if job.status in {JobStatus.CANCELLED, JobStatus.FAILED}:
        logger.info(
            "job_finalize_skipped_terminal",
            job_id=job_id,
            status=job.status.value,
        )
        return

    # Strip <think> / orphan </think> reasoning leaks from persisted LLM job
    # outputs and completion events so polling callers (awaitJobText, novelize,
    # prose-action previews) always receive clean prose matching `messages`.
    if getattr(job, "task_type", None) == "llm" and isinstance(outputs, list) and outputs:
        from services.chat_utils import strip_reasoning_leak as _strip_leak

        _cleaned_outputs = []
        for _item in outputs:
            if isinstance(_item, dict):
                _ci = dict(_item)
                for _k in ("content", "text"):
                    if isinstance(_ci.get(_k), str) and _ci[_k]:
                        _ci[_k] = _strip_leak(_ci[_k]) or ""
                _cleaned_outputs.append(_ci)
            elif isinstance(_item, str):
                _cleaned_outputs.append(_strip_leak(_item) or "")
            else:
                _cleaned_outputs.append(_item)
        outputs = _cleaned_outputs
    if (
        getattr(job, "task_type", None) == "llm"
        and isinstance(event_extra, dict)
        and isinstance(event_extra.get("content"), str)
        and event_extra["content"]
    ):
        from services.chat_utils import strip_reasoning_leak as _strip_leak

        event_extra = {**event_extra, "content": _strip_leak(event_extra["content"]) or ""}

    if not await _reserve_finalization(job_id):
        logger.info("job_finalize_already_running", job_id=job_id)
        return

    # Snapshot the fields the background finaliser reads. `job` is bound to the
    # request session; mark_job_post_processing's update_job expires it
    # (session.expire_all) and the request dependency then closes that session.
    # A complete_when_ready running as a background task (await_completion=False,
    # the image/story/tts path) that touched job.metadata_ afterwards raised
    # DetachedInstanceError and the handler marked an already-paid job
    # FAILURE_FINALIZATION. Reading the copies keeps the finaliser session-free.
    finalize_metadata = dict(job.metadata_ or {})
    finalize_workflow = job.workflow or {}
    finalize_task_type = job.task_type

    try:
        if job.status != JobStatus.POST_PROCESSING:
            await mark_job_post_processing(
                job_service=job_service,
                job_id=job_id,
                outputs=outputs,
                provider_id=provider_id,
            )
    except Exception:
        await _release_finalization(job_id)
        raise

    async def complete_when_ready():
        async with get_session_context() as reconcile_session:
            from services.job_service import JobService

            reconcile_job_service = JobService(reconcile_session)
            active_job_service = reconcile_job_service
            try:
                await reconcile_job_service.get_job(job_id)
            except NotFoundError:
                active_job_service = job_service
            try:
                t_proc_start = time.time()
                deferred_enrich_paths: list[str] = []
                for output in outputs:
                    if output.get("type") == "text":
                        continue
                    path = output.get("path") or output.get("relative_path")
                    if path and not os.path.isabs(path) and not os.path.exists(path):
                        candidate = os.path.join(settings.output_dir, path)
                        if os.path.exists(candidate):
                            path = candidate
                    if path and output.get("type") == "image":
                        try:
                            from services.asset_reconciler import reconcile_asset

                            await asyncio.to_thread(
                                reconcile_asset,
                                reconcile_session,
                                path,
                                user_id=settings.default_user_id,
                                workspace=finalize_metadata.get("workspace", "main"),
                                character_id=finalize_metadata.get("character_id"),
                                story_id=finalize_metadata.get("story_id"),
                                job_id=job_id,
                                job_metadata=finalize_metadata,
                                output_dir=settings.output_dir,
                                defer_enrichment=not await_completion,
                            )
                            if not await_completion:
                                deferred_enrich_paths.append(path)
                        except Exception as exc:
                            logger.warning("asset_reconcile_failed", job_id=job_id, path=path, error=str(exc))

                    if process_image_background_fn and path and output.get("type") == "image":
                        await process_image_background_fn(path, job_id)
                await wait_for_gallery_outputs(outputs)
                t_proc_done = time.time()
                processing_sec = round(t_proc_done - t_proc_start, 3)
                meta = finalize_metadata
                client_sub = meta.get("client_submitted_at")
                api_rec = meta.get("api_received_at")
                enq = meta.get("enqueued_at")

                enriched_timings = dict(timings or {})
                if client_sub and api_rec:
                    client_upload_sec = round(api_rec - (client_sub / 1000.0), 3)
                    if client_upload_sec >= 0.0:
                        enriched_timings["client_upload_seconds"] = client_upload_sec
                if enq:
                    inf_start_est = t_proc_start - (enriched_timings.get("total_seconds") or 0.0)
                    queue_sec = round(max(0.0, inf_start_est - enq), 3)
                    enriched_timings["queue_seconds"] = queue_sec
                enriched_timings["processing_seconds"] = processing_sec
                tot = enriched_timings.get("total_seconds") or 0.0
                enriched_timings["total_backend_seconds"] = round(tot + processing_sec, 2)
                # Persist the reply BEFORE the job goes COMPLETED.
                #
                # This used to happen in the event bus consumer, which is
                # downstream of a fire-and-forget task and a 10 000-deep
                # in-memory buffer that evicts. A dropped JOB_COMPLETED meant a
                # paid reply existed nowhere: the text was shown to the user and
                # then vanished on reload, recoverable only by an operator-only
                # endpoint nobody calls. Writing here makes the invariant "job
                # COMPLETED => its chat reply is a row" hold at the point of
                # completion.
                #
                # The consumer still runs when the event arrives, and skips on
                # the source-job-id stamp both paths share, so this is not a
                # second write.
                #
                # chat_reply, narrator and chat_image all take the pre-completion
                # path. The first two are LLM work whose output is text; the
                # third is what makes an image recoverable at all — without it,
                # an evicted JOB_COMPLETED for an illustration left a paid job
                # marked COMPLETED, images in `assets` and the gallery, and
                # nothing in the conversation.
                if (
                    finalize_metadata.get("world_disposition") == "superseded"
                    or (event_extra or {}).get("world_disposition") == "superseded"
                    or ((event_extra or {}).get("applied") or {}).get("world_disposition") == "superseded"
                ):
                    await _supersede(active_job_service, job_id, finalize_metadata, outputs, provider_id, load_balancer)
                    return
                if event_extra and event_extra.get("type") in _PRECOMPLETION_PERSISTED_TYPES:
                    if _stale_result(reconcile_session, finalize_metadata, event_extra["type"]):
                        # A retried notification for an existing reply need not own today's head.
                        existing, _ = _turn_binding(
                            reconcile_session, job_id, finalize_metadata, story=event_extra["type"] == "story_continue"
                        )
                        if existing is None:
                            await _supersede(
                                active_job_service, job_id, finalize_metadata, outputs, provider_id, load_balancer
                            )
                            return
                    from services.world_integration_service import _EVENT_DISPATCH

                    job_metadata = finalize_metadata
                    # Which provider and model actually produced this, stamped
                    # onto the exchange record before the handler copies it onto
                    # the message row.
                    #
                    # The trace is built at send time and the provider is not
                    # known then — `create_load_balancer` picks it. So "why did
                    # this reply differ from that one" was unanswerable from the
                    # message alone: the prompts were comparable and the
                    # assignment was not recorded anywhere. This is the only
                    # point both answers are in scope.
                    trace = job_metadata.get("context_trace")
                    if isinstance(trace, dict):
                        workflow = finalize_workflow
                        trace["execution"] = {
                            "provider_id": provider_id,
                            "model": workflow.get("model"),
                            # The job's own task type, which for a costed tool is
                            # not the same as the exchange kind.
                            "task_type": finalize_task_type,
                        }

                    await _EVENT_DISPATCH[event_extra["type"]](
                        {
                            "id": job_id,
                            "metadata": job_metadata,
                            "outputs": outputs,
                            "workflow": finalize_workflow,
                        },
                        reconcile_session,
                    )

                await complete_job(
                    job_service=active_job_service,
                    job_id=job_id,
                    outputs=outputs,
                    provider_id=provider_id,
                    load_balancer=load_balancer,
                    event_extra=event_extra,
                    timings=enriched_timings,
                )
                try:
                    from core.entities import Asset
                    from sqlmodel import or_, select

                    output_filenames = [
                        out.get("filename") for out in (outputs or []) if isinstance(out, dict) and out.get("filename")
                    ]
                    stmt = select(Asset).where(
                        or_(
                            Asset.job_id == job_id,
                            Asset.filename.in_(output_filenames) if output_filenames else False,
                        )
                    )
                    assets = reconcile_session.exec(stmt).all()
                    for asset in assets:
                        meta = dict(asset.metadata_ or {})
                        meta["timings"] = enriched_timings
                        if provider_id and not meta.get("provider"):
                            meta["provider"] = provider_id
                        asset.metadata_ = meta
                        if asset.duration_seconds is None and enriched_timings.get("total_backend_seconds"):
                            asset.duration_seconds = float(enriched_timings["total_backend_seconds"])
                        reconcile_session.add(asset)
                    if assets:
                        reconcile_session.commit()
                except Exception as asset_err:
                    # A behaviour-changing fallback has to be visible: at
                    # `debug` a systematically failing write (schema drift, a
                    # deadlock) meant the gallery's timing panel and per-provider
                    # attribution stayed empty with nothing in the log. The
                    # session also needs the rollback, or the `job_completed`
                    # path and the caller's later statements run on a session
                    # that is pending rollback.
                    try:
                        reconcile_session.rollback()
                    except Exception:
                        pass
                    logger.warning("asset_timings_enrich_failed", job_id=job_id, error=str(asset_err))

                logger.info("job_completed", job_id=job_id, outputs=len(outputs), provider_id=provider_id)
                if deferred_enrich_paths:

                    async def _enrich_deferred(paths: list[str] = list(deferred_enrich_paths)) -> None:
                        async with get_session_context() as enrich_session:
                            from services.asset_reconciler import enrich_asset_thumbnails

                            for p in paths:
                                try:
                                    await asyncio.to_thread(
                                        enrich_asset_thumbnails,
                                        enrich_session,
                                        p,
                                        user_id=settings.default_user_id,
                                        workspace=finalize_metadata.get("workspace", "main"),
                                        output_dir=settings.output_dir,
                                    )
                                except Exception as exc:
                                    logger.warning(
                                        "asset_enrich_deferred_failed", job_id=job_id, path=p, error=str(exc)
                                    )

                    start_background_task(
                        _enrich_deferred(),
                        task_name=f"asset_enrich:{job_id}",
                        timeout=None,
                    )
            except WorldConflict:
                reconcile_session.rollback()
                await _supersede(active_job_service, job_id, finalize_metadata, outputs, provider_id, load_balancer)
            except Exception as exc:
                logger.error(
                    "job_finalize_failed", job_id=job_id, provider_id=provider_id, error=str(exc), exc_info=True
                )
                _eff_kind = str(
                    (event_extra.get("type") if isinstance(locals().get("event_extra"), dict) else None)
                    or locals().get("finalize_task_type")
                    or ""
                )
                _is_text_job = _eff_kind in {
                    "llm",
                    "chat_reply",
                    "narrator",
                    "story_continue",
                    "story_state_updater",
                    "state_updater",
                    "impersonation",
                    "suggest",
                    "memory_extraction",
                    "world_architect",
                }
                _err_msg = (
                    "The provider finished, but the generated text could not be saved "
                    "(empty or invalid completion); see the server log (job_finalize_failed) for the cause."
                    if _is_text_job
                    else "The provider finished, but the result could not be saved. "
                    "The image may still be on disk; see the server log "
                    "(job_finalize_failed) for the cause."
                )
                await active_job_service.mark_failed(
                    job_id,
                    error=_err_msg,
                    error_type=FAILURE_FINALIZATION,
                    provider_id=provider_id,
                )
                if load_balancer and provider_id:
                    await load_balancer.release_job(provider_id)
            finally:
                await _release_finalization(job_id)

    if await_completion:
        # The recovery path has to KNOW that the finalisation finished before
        # it returns, because the startup sweep runs next and it is the
        # sweep that re-queues a POST_PROCESSING job for a second, PAID
        # generation.
        #
        # Scheduling this and returning immediately is what made the sweep
        # see the job still in POST_PROCESSING, move it to PENDING, and let a
        # live worker re-run an image that had already been paid for.
        #
        # `complete_when_ready` handles its own failures, so awaiting it
        # cannot raise.
        await complete_when_ready()
        return

    start_background_task(
        complete_when_ready(),
        task_name=f"job_finalize:{job_id}",
        timeout=None,  # finalization must never be wedged by the default 300s cap
    )


def _classify_llm_job_type(job, final_result: dict[str, Any]) -> str:
    """Classify an LLM job into a single semantic type.

    Returns one of: "chat_reply", "story_continue", "narrator",
    "story_illustrate_prompt", "image_to_story", "impersonation",
    "suggest_reply", "memory_extraction", "state_updater".
    """
    workflow_type = (job.workflow or {}).get("type") if isinstance(job.workflow, dict) else None
    result_type = final_result.get("type")
    metadata_source = (job.metadata_ or {}).get("source") if isinstance(job.metadata_, dict) else None

    if metadata_source == "story_illustrate_prompt":
        return "story_illustrate_prompt"
    if metadata_source == "image_to_story" or workflow_type == "image_to_story":
        # Without this the job fell through to `chat_reply`, which requires a
        # `chat_id` the metadata never had, and the prose was persisted nowhere.
        return "image_to_story"
    if (job.metadata_ or {}).get("is_impersonation") is True or metadata_source == "impersonation":
        return "impersonation"
    if metadata_source == "state_updater" or workflow_type == "state_updater":
        return "state_updater"
    if metadata_source == "auto_memory" or workflow_type == "memory_extraction":
        return "memory_extraction"

    if metadata_source == "chronicle_novelize" or workflow_type == "story_compile":
        return "story_compile"
    if (metadata_source or "").startswith("chronicle_") and workflow_type == "story_action":
        return "story_action"

    for candidate in (result_type, workflow_type):
        if candidate in {
            "chat_reply",
            "story_continue",
            "story_action",
            "story_compile",
            "narrator",
            "suggest_reply",
            "story_parse",
            "state_updater",
            "image_to_story",
        }:
            return candidate

    return "chat_reply"


async def _run_pipeline_stages_isolated(start_key: str, ctx: dict[str, Any]) -> dict[str, Any]:
    """Walk the pipeline from `start_key`, isolating each stage's failure.

    The walk is the one `services.pipeline_runner.run_from` performs — the
    same manifest order, the same `halt` semantics, the same stage list — but
    each stage is wrapped on its own.

    It used to be ONE `try` around the whole walk, so a failure in any stage
    cancelled every stage after it: an audit that raised took the
    illustration, the Statekeeper, the memory extraction and the autonomous
    chain with it, and the single WARNING that recorded it named no stage, so
    the log said "something failed" and nothing about what.

    A stage is a side effect on a turn that has ALREADY been paid for and
    saved, so one broken stage must not delete the rest of the turn's work.
    The stage name is in the log line, because "the pipeline failed" is not a
    thing that can be acted on.

    Twin, not copy: `services.pipeline_runner.run_from` performs this same
    walk on the request path with failure propagation instead of isolation.
    Change the control flow of one and you must change the other —
    `tests/test_pipeline_walk_consistency.py` enforces it.
    """

    async def _run_one(key: str) -> None:
        try:
            await run_stage(key, ctx)
        except Exception as exc:
            logger.warning(
                "post_turn_pipeline_stage_failed",
                stage=key,
                job_id=ctx.get("job_id"),
                error=str(exc),
            )

    await _run_one(start_key)
    if ctx.get("halt"):
        return ctx

    for next_key in stage(start_key).next_stages:
        if ctx.get("halt"):
            break
        if next_key == USER_STAGE:
            break
        await _run_one(next_key)
    return ctx


# Every LLM job type `_finalize_llm_job` knows how to build a completion event
# for. A type absent from this set is a programming error, not a runtime
# condition: `_classify_llm_job_type` returns one of these, so the set is the
# contract between the classifier and the finalizer. Keep both in step — the
# test `test_every_classified_llm_job_type_has_a_branch` reads this set.
_LLM_JOB_TYPES_WITH_EVENT = frozenset(
    {
        "impersonation",
        "story_illustrate_prompt",
        "image_to_story",
        "narrator",
        "suggest_reply",
        "state_updater",
        "memory_extraction",
        "story_parse",
        "story_action",
        "story_compile",
        "chat_reply",
        "story_continue",
    }
)


async def _finalize_llm_job(
    *,
    job,
    job_id: str,
    job_service,
    load_balancer,
    provider_id: str,
    final_result: dict,
    outputs: list,
) -> None:
    job_type = _classify_llm_job_type(job, final_result)
    origin_session = getattr(job_service, "session", None)
    meta = job.metadata_ or {}
    if origin_session is not None and _stale_result(origin_session, meta, job_type):
        # Cancellation and stale work are distinct: the latter is a complete paid result.
        await finalize_persisted_job_outputs(
            job_service=job_service,
            job_id=job_id,
            outputs=outputs,
            provider_id=provider_id,
            load_balancer=load_balancer,
            await_completion=True,
            event_extra={"type": job_type, "world_disposition": "superseded"},
        )
        return

    if job_type == "impersonation":
        imp_text = (extract_first_text(final_result) or "").strip()

        imp_chat_id = job.metadata_.get("chat_id")

        await finalize_persisted_job_outputs(
            job_service=job_service,
            job_id=job_id,
            outputs=[],
            provider_id=provider_id,
            load_balancer=load_balancer,
            process_image_background_fn=None,
            event_extra={
                "type": "impersonation",
                "metadata": {"chat_id": imp_chat_id, "type": "impersonation"},
                "chat_id": imp_chat_id,
                "content": imp_text,
            },
        )
        return

    if job_type == "story_illustrate_prompt":
        generated_prompt = (extract_first_text(final_result) or "").strip()

        story_id = job.metadata_.get("story_id")
        chapter_id = job.metadata_.get("chapter_id")
        checkpoint = job.metadata_.get("scene_checkpoint") or get_default_checkpoint()

        await finalize_persisted_job_outputs(
            job_service=job_service,
            job_id=job_id,
            outputs=[],
            provider_id=provider_id,
            load_balancer=load_balancer,
            process_image_background_fn=None,
            event_extra={
                "type": "story_illustrate_prompt",
                "metadata": {
                    "story_id": story_id,
                    "chapter_id": chapter_id,
                    "type": "story_illustrate_prompt",
                    "source": "story_illustrate_prompt",
                },
                "story_id": story_id,
                "chapter_id": chapter_id,
                "prompt": generated_prompt,
                "checkpoint": checkpoint,
            },
        )
        return

    # Initialize before the job_type branches so narrator / non-chat_reply
    # paths reaching the post-turn pipeline hook never raise UnboundLocalError.
    assistant_content = ""
    if job_type == "narrator":
        narrator_content = extract_first_text(final_result) or ""
        assistant_content = narrator_content

        narrator_chat_id = job.metadata_.get("chat_id") if job.metadata_ else None
        if not narrator_chat_id:
            narrator_chat_id = final_result.get("chat_id")

        event_extra = {
            "type": "narrator",
            "metadata": {"chat_id": narrator_chat_id, "type": "narrator", "source": "narrator"},
            "chat_id": narrator_chat_id,
            "content": narrator_content,
        }
    elif job_type == "suggest_reply":
        # Suggestions are returned to the frontend only (via the JOB_COMPLETED
        # event that useLLMJobResult polls). They must NOT be persisted as a
        # Message in the chat: `_handle_suggest_reply` in world_integration_service
        # is a deliberate no-op (it returns without writing anything), so the text
        # reaches the caller via outputs/content and nothing is stamped.
        assistant_content = ""
        if final_result.get("outputs") and isinstance(final_result.get("outputs"), list):
            assistant_output: dict[str, Any] = final_result.get("outputs")[0] or {}
            assistant_content = assistant_output.get("content", "")
        else:
            assistant_output = {}
        if not assistant_content and final_result.get("text"):
            assistant_content = final_result.get("text")

        chat_id = job.metadata_.get("chat_id") if job.metadata_ else None
        if not chat_id:
            chat_id = final_result.get("chat_id")

        event_extra = {
            "type": "suggest_reply",
            "metadata": {"chat_id": chat_id, "type": "suggest_reply"},
            "chat_id": chat_id,
            "content": assistant_content,
        }
    elif job_type == "state_updater":
        from services.updater_service import apply_story_updater_result, apply_updater_result

        meta = job.metadata_ or {}
        chat_id = meta.get("chat_id")
        character_id = meta.get("character_id")
        # `.get(key, {})` does not help when the key is PRESENT as null, and
        # `metadata` is client-supplied: `{"extra_metadata": null}` raised
        # AttributeError here at job completion. Legacy rows can also carry null.
        extra_meta = meta.get("extra_metadata")
        if not isinstance(extra_meta, dict):
            extra_meta = {}
        story_id = meta.get("story_id") or extra_meta.get("story_id")
        commit_id = meta.get("commit_id") or extra_meta.get("commit_id")
        triggered_gates = meta.get("triggered_gates") or extra_meta.get("triggered_gates") or []
        pending_chain = meta.get("pending_chain") or extra_meta.get("pending_chain")
        text = extract_first_text(final_result) or ""
        applied_summary = {}
        if story_id and not chat_id and hasattr(job_service, "session") and job_service.session:
            applied_summary = await asyncio.to_thread(
                apply_story_updater_result,
                job_service.session,
                story_id=story_id,
                raw_text=text,
                triggered_gates=triggered_gates,
                commit_id=commit_id,
                play_origin=meta.get("play_origin"),
                elapsed_ticks=meta.get("elapsed_ticks"),
            )
            _usage_out = [{"usage": final_result["usage"]}] if final_result.get("usage") else []
            await finalize_persisted_job_outputs(
                job_service=job_service,
                job_id=job_id,
                outputs=_usage_out,
                provider_id=provider_id,
                load_balancer=load_balancer,
                process_image_background_fn=None,
                event_extra={
                    "type": "state_updater",
                    "metadata": {"story_id": story_id, "type": "state_updater"},
                    "story_id": story_id,
                    "applied": applied_summary,
                },
            )
            return
        if chat_id and hasattr(job_service, "session") and job_service.session:
            cutaway_mode = bool(meta.get("cutaway_mode") or extra_meta.get("cutaway_mode"))
            cutaway_character_names = meta.get("cutaway_character_names") or extra_meta.get("cutaway_character_names")
            cutaway_location_label = meta.get("cutaway_location_label") or extra_meta.get("cutaway_location_label")
            applied_summary = await asyncio.to_thread(
                apply_updater_result,
                job_service.session,
                chat_id=chat_id,
                character_id=character_id,
                raw_text=text,
                triggered_gates=triggered_gates,
                commit_id=commit_id,
                play_origin=meta.get("play_origin"),
                elapsed_ticks=meta.get("elapsed_ticks"),
                cutaway_mode=cutaway_mode,
                cutaway_character_names=cutaway_character_names,
                cutaway_location_label=cutaway_location_label,
            )
        _usage_out = [{"usage": final_result["usage"]}] if final_result.get("usage") else []
        await finalize_persisted_job_outputs(
            job_service=job_service,
            job_id=job_id,
            outputs=_usage_out,
            provider_id=provider_id,
            load_balancer=load_balancer,
            process_image_background_fn=None,
            event_extra={
                "type": "state_updater",
                "metadata": {"chat_id": chat_id, "character_id": character_id, "type": "state_updater"},
                "chat_id": chat_id,
                "character_id": character_id,
                "applied": applied_summary,
            },
        )
        # The old token cannot authorize the next child. Only the transaction
        # that sealed this turn can supply its new origin, never a fresh read.
        post_origin = (applied_summary or {}).get("play_origin")
        if (
            (applied_summary or {}).get("world_disposition") == "superseded"
            or (meta.get("play_origin") and not post_origin)
            or meta.get("is_cutaway")
            or meta.get("cutaway_mode")
        ):
            return
        if not pending_chain and chat_id and hasattr(job_service, "session") and job_service.session:
            try:
                from services.pipeline_stages import maybe_enqueue_scene_transition_narrator

                await maybe_enqueue_scene_transition_narrator(
                    job_service.session,
                    job_service=job_service,
                    chat_id=chat_id,
                    character_id=character_id,
                    triggered_gates=triggered_gates,
                    applied_summary=applied_summary if isinstance(applied_summary, dict) else None,
                    branch_id=meta.get("branch_id"),
                    play_origin=post_origin,
                    commit_id=commit_id,
                    elapsed_ticks=meta.get("elapsed_ticks"),
                )
            except Exception as narr_exc:
                logger.warning("scene_transition_narrator_hook_failed", chat_id=chat_id, error=str(narr_exc))
        if pending_chain and chat_id and hasattr(job_service, "session") and job_service.session:
            try:
                # The chain that the Statekeeper deferred. It runs HERE, in
                # the updater job's completion hook, rather than straight after
                # the update — so that it reads the state the Statekeeper has
                # just written instead of the pre-update snapshot.
                #
                # `pending_chain["turn"]` is the turn that JUST RAN, on both
                # chain paths. The chain creates the one after it.
                await chain_stage(
                    {
                        "session": job_service.session,
                        "job_service": job_service,
                        "chat_id": chat_id,
                        "character_id": character_id,
                        "play_origin": post_origin,
                        "commit_id": commit_id,
                        "elapsed_ticks": meta.get("elapsed_ticks"),
                        "last_speaker": pending_chain.get("last_speaker", "character"),
                        "current_turns": int(pending_chain.get("turn", 1)),
                        "max_turns": int(pending_chain.get("max_turns", MAX_AUTONOMOUS_TURNS)),
                        "autonomy_level": pending_chain.get("autonomy_level", "balanced"),
                        "branch_id": pending_chain.get("branch_id"),
                        # The images this exchange has already spent. The
                        # deferred chain runs with a context of its own, so
                        # the running total has to travel with the payload.
                        tool_counter_key(IMAGE_TOOL_NAME): int(
                            pending_chain.get(tool_counter_key(IMAGE_TOOL_NAME)) or 0
                        ),
                    }
                )
            except Exception as chain_exc:
                logger.warning("chained_turn_after_updater_failed", chat_id=chat_id, error=str(chain_exc))
        return
    elif job_type == "memory_extraction":
        from services.memory_extraction import parse_extraction_result, create_memories_from_extraction

        text = extract_first_text(final_result) or ""
        memories = parse_extraction_result(text)
        character_id = job.metadata_.get("character_id") if job.metadata_ else None
        if memories and character_id:
            from core.entities import Chat as _ChatRow
            from services.timeline_service import current_head_seq

            _mem_chat_id = (job.metadata_ or {}).get("chat_id")
            _mem_tl_id = None
            _mem_tl_seq = None
            if _mem_chat_id:
                _mem_chat = job_service.session.get(_ChatRow, _mem_chat_id)
                if _mem_chat is not None:
                    _mem_tl_id = getattr(_mem_chat, "timeline_id", None)
                    _mem_tl_seq = current_head_seq(job_service.session, _mem_tl_id)
            # Off the loop: this runs a sentence-transformers forward pass per
            # memory. It is CPU-bound and takes seconds, and the caller is
            # `async def` on the event loop, so it was freezing every other
            # request in the process while the model loaded and inferred.
            await asyncio.to_thread(
                create_memories_from_extraction,
                job_service.session,
                character_id,
                memories,
                timeline_id=_mem_tl_id,
                commit_seq=_mem_tl_seq,
                source_kind="turn" if _mem_tl_id else "canon",
                play_origin=meta.get("play_origin"),
                audience=meta.get("source_audience"),
                branch_id=meta.get("branch_id"),
                source_chat_id=meta.get("source_chat_id") or _mem_chat_id,
                viewer=meta.get("source_viewer"),
            )
        _usage_out = [{"usage": final_result["usage"]}] if final_result.get("usage") else []
        await finalize_persisted_job_outputs(
            job_service=job_service,
            job_id=job_id,
            outputs=_usage_out,
            provider_id=provider_id,
            load_balancer=load_balancer,
            process_image_background_fn=None,
            event_extra={
                "type": "memory_extraction",
                "metadata": {"character_id": character_id, "type": "memory_extraction"},
                "character_id": character_id,
                "count": len(memories),
            },
        )
        return
    elif job_type == "story_parse":
        story_id = (job.metadata_.get("story_id") if job.metadata_ else None) or final_result.get("story_id")
        event_extra = {
            "type": "story_parse",
            "metadata": {"story_id": story_id, "type": "story_parse"},
            "story_id": story_id,
            "content": extract_first_text(final_result) or "",
        }
    elif job_type in ("story_action", "story_compile"):
        # Literary prose actions (rewrite/expand/summarize) and chapter
        # novelization return their text through the job outputs and completion
        # event for the caller to preview/apply — they must NOT persist as a
        # synthetic CHAR message in the chat timeline.
        meta = job.metadata_ if isinstance(job.metadata_, dict) else {}
        extra_meta = meta.get("extra_metadata") if isinstance(meta.get("extra_metadata"), dict) else {}
        chat_id = meta.get("chat_id") or final_result.get("chat_id")
        story_id = meta.get("story_id") or final_result.get("story_id")
        divider_id = meta.get("divider_id") or extra_meta.get("divider_id")
        message_id = meta.get("message_id") or extra_meta.get("message_id")
        source_hash = meta.get("source_hash") or extra_meta.get("source_hash")
        event_meta = {
            "type": job_type,
            "source": meta.get("source") or job_type,
        }
        if chat_id:
            event_meta["chat_id"] = chat_id
        if story_id:
            event_meta["story_id"] = story_id
        if divider_id:
            event_meta["divider_id"] = divider_id
        if message_id:
            event_meta["message_id"] = message_id
        if source_hash:
            event_meta["source_hash"] = source_hash
        event_extra = {
            "type": job_type,
            "metadata": event_meta,
            "chat_id": chat_id,
            "story_id": story_id,
            "divider_id": divider_id,
            "message_id": message_id,
            "content": extract_first_text(final_result) or "",
        }
    elif job_type == "image_to_story":
        # The opening is written into the chapter by `_handle_image_to_story`,
        # which is on the pre-completion persist path — this branch only has to
        # build the completion event the way the other story kinds do.
        #
        # Without an explicit branch this fell through to the shared tail below
        # with `event_extra` never assigned: the local is bound only inside the
        # branches above, so a completed image-to-story job raised
        # `UnboundLocalError` and was marked FAILED. The Story existed; the
        # chapter stayed empty; and the reconciler could not help because it
        # only looks at COMPLETED jobs.
        story_id = job.metadata_.get("story_id") if job.metadata_ else None
        chapter_id = (job.metadata_.get("chapter_id") if job.metadata_ else None) or final_result.get("chapter_id")
        event_extra = {
            "type": "image_to_story",
            "metadata": {
                "story_id": story_id,
                "chapter_id": chapter_id,
                "type": "image_to_story",
            },
            "story_id": story_id,
            "chapter_id": chapter_id,
            "content": extract_first_text(final_result) or "",
        }
    elif job_type in ("chat_reply", "story_continue"):
        assistant_content = ""
        assistant_output: dict[str, Any] = {}
        raw_out = final_result.get("outputs")
        if raw_out and isinstance(raw_out, list):
            first_output = raw_out[0]
            assistant_output = first_output if isinstance(first_output, dict) else {}
            assistant_content = assistant_output.get("content", "")
        if not assistant_content and final_result.get("text"):
            assistant_content = final_result.get("text")
        if job_type == "chat_reply" and assistant_content and "{{" in assistant_content:
            try:
                from services.chat_utils import substitute_tavern_vars

                _macro_chat_id = (job.metadata_.get("chat_id") if job.metadata_ else None) or final_result.get(
                    "chat_id"
                )
                _ms = getattr(job_service, "session", None)
                if _macro_chat_id and _ms is not None:
                    from core.entities import Character as _MacroChar
                    from core.entities import Chat as _MacroChat

                    _mc = _ms.get(_MacroChat, _macro_chat_id)
                    if _mc is not None:
                        _mchar = _ms.get(_MacroChar, _mc.character_id) if _mc.character_id else None
                        assistant_content = substitute_tavern_vars(
                            assistant_content,
                            user=(_mc.persona_name or "User"),
                            char=(_mchar.name if _mchar else "Character"),
                            persona_description=_mc.persona_description or "",
                        )
            except Exception as _macro_exc:
                logger.debug("chat_reply_macro_expand_failed", job_id=job_id, error=str(_macro_exc))

        chat_id = job.metadata_.get("chat_id") if job.metadata_ else None
        if not chat_id:
            chat_id = final_result.get("chat_id")

        story_id = job.metadata_.get("story_id") if job.metadata_ else None
        if not story_id:
            story_id = final_result.get("story_id")

        entity_id = chat_id if job_type == "chat_reply" else story_id

        # --- Agentic tool-call handling ---
        # Chats chain the full toolset; story continuations chain only
        # story-safe tools (image generation) via metadata.story_id routing.
        is_story_job = job_type == "story_continue" and bool(story_id)
        if (job_type == "chat_reply" or is_story_job) and assistant_output.get("tool_calls"):
            metadata = job.metadata_ or {}
            # One resolver for both branches.
            #
            # This was `get_max_agentic_depth(metadata=...)` for a story job and
            # the bare `MAX_AGENTIC_DEPTH` literal for a chat — which is the same
            # constant the resolver falls back to. So a chat whose
            # `max_agentic_depth` said 8 was capped at 5, and the only thing that
            # decided which cap applied was which branch of this ternary the job
            # happened to take. The chat routes stamp the cap onto the job's
            # metadata (`budget_metadata_for`, and the depth beside it), so the
            # metadata path is the one that carries the user's setting.
            max_depth = get_max_agentic_depth(metadata=metadata)
            if (
                metadata.get("agentic")
                and not metadata.get("suppress_chain")
                and not metadata.get("is_cutaway")
                and metadata.get("orchestrator_depth", 0) < max_depth
            ):
                allowed_tools = {
                    t.get("function", {}).get("name")
                    for t in ((job.workflow or {}).get("tools") or [])
                    if isinstance(t, dict) and t.get("function", {}).get("name")
                }
                if not allowed_tools:
                    # `generate_image` is the only tool `AGENTIC_TOOLS` defines.
                    # This list used to name `narrate_scene` and
                    # `update_world_state` as well, but neither tool exists, so
                    # the two names were dead allow-list entries that could
                    # never match a call and made the tool set look wider than
                    # it was.
                    allowed_tools = {"generate_image"}
                from services.orchestrator_service import process_tool_calls_and_chain
                from services.job_queue import queue_manager

                chained = await process_tool_calls_and_chain(
                    job=job,
                    assistant_output=assistant_output,
                    final_result=final_result,
                    chat_id=entity_id if not is_story_job else None,
                    character_id=metadata.get("character_id"),
                    job_service=job_service,
                    enqueue_fn=lambda jid: queue_manager.enqueue(jid, task_type="llm"),
                    allowed_tools=allowed_tools,
                    story_id=story_id if is_story_job else None,
                    chapter_id=(metadata.get("chapter_id") if metadata else None),
                )
                if chained:
                    # load_balancer is None for the external-worker path (the only
                    # production caller), where the job was dispatched without
                    # the in-process pool. An unguarded call here raised
                    # AttributeError, and the caller's except block then marked an
                    # already-paid-for, already-completed job FAILED.
                    if load_balancer and provider_id:
                        await load_balancer.report_success(provider_id)
                        await load_balancer.release_job(provider_id)
                    try:
                        await job_service.update_job(
                            job.id,
                            status=JobStatus.COMPLETED,
                            outputs=outputs or [],
                            progress=100,
                            overall_progress=100,
                            provider_id=provider_id,
                        )
                    except Exception as e:
                        logger.error("agentic_parent_finalize_failed", job_id=job.id, error=str(e))
                    return

        # Scene generation fallback: the LLM returned plain prompt text instead
        # of a tool call (model without tool-calling support). Chain the text
        # directly into an image job instead of persisting it as a chat reply.
        #
        # `scene_graph` is the same chain with a different payload: the
        # Illustrator answered with a scene-graph SPEC rather than prompt
        # text, and the handler decides whether it is one (and renders it) or
        # whether it is text after all (and uses the text path).
        scene_source = job.metadata_.get("source") if isinstance(job.metadata_, dict) else None
        is_scene_prompt = scene_source in ("scene_prompt", "scene_graph")
        if is_scene_prompt and not assistant_output.get("tool_calls"):
            scene_checkpoint = (
                job.metadata_.get("scene_checkpoint")
                or job.metadata_.get("generator_checkpoint")
                or get_default_checkpoint()
            )
            await finalize_persisted_job_outputs(
                job_service=job_service,
                job_id=job_id,
                outputs=[],
                provider_id=provider_id,
                load_balancer=load_balancer,
                process_image_background_fn=None,
                event_extra={
                    "type": scene_source,
                    "chat_id": entity_id,
                    "character_id": job.metadata_.get("character_id"),
                    "prompt": assistant_content,
                    "checkpoint": scene_checkpoint,
                    "metadata": {
                        "chat_id": entity_id,
                        "character_id": job.metadata_.get("character_id"),
                        "type": scene_source,
                        "source": scene_source,
                    },
                },
            )
            return

        if (
            job_type in ("story_continue", "chat_reply")
            and not (assistant_content or "").strip()
            and not assistant_output.get("tool_calls")
        ):
            _meta = dict(job.metadata_ or {})
            if not _meta.get("empty_retry_attempted"):
                retry_wf = dict(job.workflow or {})
                # Never mutate/cap max_output_tokens on retry: preserve the
                # provider's configured output limit and instead rotate to the
                # next configured fallback target (e.g. omniroute tokenharbor)
                # when a provider hits capacity and returns an empty completion.
                _fallbacks = list(retry_wf.get("_llm_fallback_targets") or _meta.get("llm_fallback_targets") or [])
                _cur_idx = int(_meta.get("llm_target_index") or 0)
                _next_target = None
                for _cand in _fallbacks:
                    if not isinstance(_cand, dict):
                        continue
                    _cp = _cand.get("provider_id")
                    _cm = _cand.get("model_id")
                    if _cp and _cm and (_cp != provider_id or _cm != retry_wf.get("model")):
                        _next_target = (_cp, _cm)
                        break
                if _next_target:
                    _meta["preferred_provider_id"] = _next_target[0]
                    retry_wf["model"] = _next_target[1]
                    _meta["llm_model"] = _next_target[1]
                    _meta["llm_target_index"] = _cur_idx + 1
                _meta["empty_retry_attempted"] = True
                _meta["retry_of_empty_job_id"] = job_id
                logger.warning(
                    "llm_empty_completion_retrying",
                    job_id=job_id,
                    job_type=job_type,
                    provider_id=provider_id,
                    next_target=_next_target,
                )
                try:
                    from services.job_queue import queue_manager

                    retry_job = await job_service.create_job(
                        task_type="llm",
                        workflow=retry_wf,
                        metadata=_meta,
                    )
                    await queue_manager.enqueue(retry_job.id, task_type="llm")
                    await job_service.update_job(
                        job_id,
                        status=JobStatus.FAILED,
                        error=f"Provider returned empty reply; automatically retried on fallback as job {retry_job.id[:8]}.",
                        provider_id=provider_id,
                    )
                except Exception as retry_exc:
                    logger.warning("llm_empty_retry_failed", job_id=job_id, error=str(retry_exc))
                    await job_service.update_job(
                        job_id,
                        status=JobStatus.FAILED,
                        error="LLM provider returned an empty reply (try regenerating or switching provider).",
                        provider_id=provider_id,
                    )
                if load_balancer and provider_id:
                    await load_balancer.release_job(provider_id)
                return
            if load_balancer and provider_id:
                await load_balancer.report_failure(provider_id)
                await load_balancer.release_job(provider_id)
            await job_service.update_job(
                job_id,
                status=JobStatus.FAILED,
                error="LLM provider returned an empty reply after automatic fallback retry (try regenerating or switching provider).",
                provider_id=provider_id,
            )
            return

        event_type_str = job_type
        if job_type == "chat_reply":
            event_extra = {
                "type": event_type_str,
                "metadata": {
                    "chat_id": entity_id,
                    "type": event_type_str,
                    "regenerated": job.metadata_.get("regenerated") if job.metadata_ else False,
                },
                "chat_id": entity_id,
                "content": assistant_content,
            }
        else:
            story_id = job.metadata_.get("story_id") if job.metadata_ else None
            chapter_id = (job.metadata_.get("chapter_id") if job.metadata_ else None) or final_result.get("chapter_id")
            event_extra = {
                "type": event_type_str,
                "metadata": {"story_id": story_id, "chapter_id": chapter_id, "type": event_type_str},
                "story_id": story_id,
                "chapter_id": chapter_id,
                "content": assistant_content,
            }

    # `event_extra` is assigned inside whichever branch above matched. A new
    # job_type added without a branch used to reach here unbound and raise
    # `UnboundLocalError` on a *completed* job — which the runner then marked
    # FAILED, so the failure looked like the generation's fault. Fail with the
    # type named instead of a bare unbound-local, which is what actually
    # happened to `image_to_story`.
    if job_type not in _LLM_JOB_TYPES_WITH_EVENT:
        logger.error(
            "llm_job_type_has_no_completion_event",
            job_id=job_id,
            job_type=job_type,
        )
        return

    await finalize_persisted_job_outputs(
        job_service=job_service,
        job_id=job_id,
        outputs=outputs,
        provider_id=provider_id,
        load_balancer=load_balancer,
        process_image_background_fn=None,
        event_extra=event_extra,
        await_completion=job_type in ("chat_reply", "narrator", "story_continue"),
    )

    binding, bound_origin = None, None
    job_meta = job.metadata_ or {}
    play_session = getattr(job_service, "session", None)
    if job_type in ("chat_reply", "story_continue", "narrator") and play_session is not None:
        if job_meta.get("world_disposition") == "superseded":
            return
        if job_meta.get("play_origin") or job_meta.get("chat_id") or job_meta.get("story_id"):
            binding, bound_origin = _turn_binding(play_session, job_id, job_meta, story=job_type == "story_continue")
            if (binding is not None or job_meta.get("play_origin")) and not bound_origin:
                return
            if binding is not None and binding.sealed_at is not None:
                return
    elapsed_ticks = job_meta.get("elapsed_ticks")
    if elapsed_ticks is None:
        from services import timeline_service as _ts

        elapsed_ticks = (
            0
            if job_meta.get("is_cutaway")
            else (
                _ts.STORY_BEAT_BASELINE_TICKS
                if job_type == "story_continue" or job_meta.get("entry_mode") in ("prose", "narrative_beat")
                else _ts.CHAT_TURN_BASELINE_TICKS
            )
        )
    episodic_chat_id = job_meta.get("chat_id")
    if binding is not None and job_type == "chat_reply" and episodic_chat_id and not job_meta.get("is_cutaway"):
        from services.episodic_memory_service import compress_chat_episodes_if_needed

        try:
            await compress_chat_episodes_if_needed(play_session, episodic_chat_id, branch_id=job_meta.get("branch_id"))
        except Exception as exc:
            play_session.rollback()
            logger.warning("episodic_compress_failed", job_id=job_id, error=str(exc))

    if job_type == "story_continue":
        try:
            _story_id = job.metadata_.get("story_id") if job.metadata_ else None
            _chapter_id = (job.metadata_.get("chapter_id") if job.metadata_ else None) or final_result.get("chapter_id")
            _beat_text = (event_extra.get("content") or "").strip()
            _session = getattr(job_service, "session", None)
            if _story_id and _beat_text and _session is not None:
                from services.updater_service import enqueue_story_state_updater_if_needed

                updater_id = await enqueue_story_state_updater_if_needed(
                    _session,
                    commit_id=binding.id if binding else None,
                    play_origin=bound_origin,
                    elapsed_ticks=elapsed_ticks,
                    story_id=_story_id,
                    chapter_id=_chapter_id,
                    beat_content=_beat_text,
                    job_service=job_service,
                )
                if not updater_id and binding is not None:
                    from services import timeline_service as _ts

                    _ts.seal_commit(_session, binding)
                    _session.commit()
        except Exception as _story_upd_exc:
            logger.warning("story_state_updater_post_beat_failed", job_id=job_id, error=str(_story_upd_exc))

    if job_type in ("chat_reply", "narrator"):
        chat_id = job.metadata_.get("chat_id") if job.metadata_ else None
        character_id = job.metadata_.get("character_id") if job.metadata_ else None
        # A swipe or a regeneration re-runs a turn the user already has. The
        # extraction window is near-identical but not identical — a regeneration
        # deletes the messages it was built from — so deduplication downstream
        # cannot be relied on to catch every reworded duplicate. Set by
        # `generate_swipe` and `regenerate_reply`.
        if job_meta.get("is_cutaway") or job_meta.get("suppress_chain"):
            if binding and job_meta.get("is_cutaway") and not job_meta.get("skip_state_update"):
                from services.updater_service import enqueue_state_updater_if_needed
                from services.decision_schema import DirectorDecisionResult

                queued = await enqueue_state_updater_if_needed(
                    play_session,
                    chat_id=chat_id,
                    character_id=None,
                    job_service=job_service,
                    decision=DirectorDecisionResult(
                        should_run_updater=True, triggered_gates=["characters", "world_and_memory"]
                    ),
                    branch_id=job_meta.get("branch_id"),
                    commit_id=binding.id,
                    play_origin=bound_origin,
                    elapsed_ticks=elapsed_ticks,
                    cutaway_mode=True,
                    force=True,
                    cutaway_character_names=job_meta.get("cutaway_character_names"),
                    cutaway_location_label=job_meta.get("cutaway_location_label"),
                )
                if queued:
                    return
            if binding and binding.sealed_at is None:
                from services.timeline_service import seal_commit

                seal_commit(play_session, binding)
                play_session.commit()
            return
        if job.metadata_ and job.metadata_.get("suppress_memory_extraction"):
            logger.debug("memory_extraction_suppressed", job_id=job_id, chat_id=chat_id)
        elif chat_id and hasattr(job_service, "session") and job_service.session:
            try:
                from core.entities import Chat, Character

                session = job_service.session
                chat_obj = session.get(Chat, chat_id)
                updater_job_id = None
                if chat_obj and getattr(chat_obj, "director_enabled", True):
                    char_obj = (
                        session.get(Character, character_id or chat_obj.character_id)
                        if (character_id or chat_obj.character_id)
                        else None
                    )
                    from services.chat_utils import history_at_head

                    viewer = f"character:{character_id}" if character_id else "persona"
                    recent_msgs_objs = history_at_head(
                        session, chat_obj, viewer=viewer, limit=8, branch_id=job_meta.get("branch_id")
                    )
                    recent_msgs = [
                        {
                            "role": m.role.value if hasattr(m.role, "value") else str(m.role),
                            "content": m.content or "",
                        }
                        for m in recent_msgs_objs
                    ]
                    last_speaker = "narrator" if job_type == "narrator" else "character"
                    job_meta = job.metadata_ or {}
                    continuation_count = int(job_meta.get("continuation_count", 0))
                    current_turns = int(job_meta.get("autonomous_turn_count", 1))

                    # Stages 3-6, in the order the manifest declares them.
                    #
                    # The walk follows
                    # `PIPELINE_STAGES["audit"].next_stages` — the audit
                    # itself, then illustrate, update, chain — and each stage
                    # is the function the manifest names. The order and the
                    # limits come from `services/chat_pipeline.py` now, not
                    # from the shape of this function.
                    #
                    # Each stage is isolated: a stage that raises is logged
                    # with its name and the walk CONTINUES, so one broken
                    # stage cannot delete the illustration, the state update,
                    # the memory extraction and the chain of a turn that has
                    # already been paid for.
                    pipeline_ctx = await _run_pipeline_stages_isolated(
                        "audit",
                        {
                            "session": session,
                            "job_service": job_service,
                            "job": job,
                            "job_id": job_id,
                            "chat": chat_obj,
                            "character": char_obj,
                            "chat_id": chat_id,
                            "character_id": character_id,
                            "branch_id": (job.metadata_ or {}).get("branch_id"),
                            "commit_id": binding.id if binding else None,
                            "play_origin": bound_origin,
                            "elapsed_ticks": elapsed_ticks,
                            "is_cutaway": bool(job_meta.get("is_cutaway")),
                            "assistant_content": assistant_content,
                            "final_result": final_result,
                            "outputs": outputs,
                            "recent_msgs": recent_msgs,
                            "last_speaker": last_speaker,
                            "current_turns": current_turns,
                            "continuation_count": continuation_count,
                            "job_meta": job_meta,
                        },
                    )

                    # Gated episodic memory extraction. It is not a manifest
                    # stage: it is a side effect of the durable-memory gate,
                    # and it has no place in the stage graph.
                    #
                    # The Statekeeper is the single writer. Both it and
                    # `memory_extraction` previously fired on the same
                    # `gate_durable_memory >= threshold`, so every memory turn
                    # paid for two LLM calls and deduped the rows only after
                    # both had been generated. Extraction now runs only when
                    # the updater did NOT run: audit failed, gate declined, or
                    # the enqueue returned None.
                    audit_decision = pipeline_ctx.get("audit_decision")
                    updater_job_id = pipeline_ctx.get("updater_job_id")
                    from services.play_guard import matches_origin

                    can_extract = not job_meta.get("is_cutaway") and matches_origin(session, bound_origin)
                    if can_extract and not updater_job_id and audit_decision is None:
                        # The audit did NOT ANSWER — the stage failed. The
                        # gate could not be evaluated at all, so extract rather
                        # than lose the turn's memory because a gate never
                        # spoke.
                        if character_id:
                            from services.memory_extraction import enqueue_memory_extraction

                            await enqueue_memory_extraction(
                                session=session,
                                chat_id=chat_id,
                                character_id=character_id,
                                job_service=job_service,
                                branch_id=(job.metadata_ or {}).get("branch_id"),
                            )
                    elif (
                        can_extract
                        and not updater_job_id
                        and audit_decision is not None
                        and audit_decision.updater_gates.get("gate_durable_memory", 0.0) >= UPDATER_GATE_THRESHOLD
                        and (character_id or chat_obj.character_id)
                    ):
                        from services.memory_extraction import enqueue_memory_extraction

                        await enqueue_memory_extraction(
                            session=session,
                            chat_id=chat_id,
                            character_id=character_id or chat_obj.character_id,
                            job_service=job_service,
                            branch_id=(job.metadata_ or {}).get("branch_id"),
                        )
                    # No Statekeeper ran for this turn (gates declined, audit
                    # failed, or the enqueue returned None): nothing else
                    # will seal the commit finalisation appended above, so
                    # seal it here with the snapshot it already carries —
                    # the pre-Statekeeper snapshot IS the post-turn state
                    # when no Statekeeper ran. Outside the director guard:
                    # a director-disabled chat still needs its commit sealed.
                else:
                    # director disabled / no chat row: same fallback seal
                    # (no pipeline ran at all, so no updater will).
                    pass
                if not updater_job_id:
                    try:
                        from services import timeline_service as _ts_seal

                        if binding is not None and binding.sealed_at is None:
                            _ts_seal.seal_commit(session, binding)
                            session.commit()
                    except Exception as _seal_exc:
                        try:
                            session.rollback()
                        except Exception:
                            pass
                        logger.warning("timeline_commit_fallback_seal_failed", job_id=job_id, error=str(_seal_exc))
            except Exception as exc:
                # WARNING, not debug. This handler wraps the post-turn
                # Director block — the context reads, the walk and the memory
                # extraction — so a failure here does not degrade the reply,
                # it deletes the rest of the pipeline for that turn. At debug
                # level that was invisible: a TypeError in the Statekeeper's
                # workflow builder and an ImportError in the chain's prompt
                # import both landed here, and the suite stayed green while
                # the Updater, the episodic memory extraction and the
                # autonomous multi-turn chaining silently never ran.
                #
                # A stage that raises no longer lands here: each stage is
                # isolated by `_run_pipeline_stages_isolated`, which logs the
                # stage name and lets the walk continue. What reaches this
                # handler is a failure in the parts that are not stages.
                logger.warning("post_turn_director_or_memory_hook_failed", job_id=job_id, error=str(exc))


_AUDIO_OUTPUT_SUFFIXES = (".wav", ".mp3", ".ogg", ".flac", ".m4a", ".aac", ".opus")

# A narration is tens of seconds of audio, not a 7 GB checkpoint, but the cap
# still has to exist: the provider's `/get-file` returns the whole body and
# there is nothing on this side refusing an unbounded one. The TTS engines
# (container worker and in-process ModalTTSEngine) enforce their own 64 MiB
# ceiling first; this 128 MiB outer guard only catches a misbehaving path.
_TTS_FETCH_MAX_BYTES = 128 * 1024 * 1024
_TTS_FETCH_TIMEOUT_SECONDS = 120.0


def _is_audio_path(value: str) -> bool:
    return str(value).lower().endswith(_AUDIO_OUTPUT_SUFFIXES)


# Event kinds whose artefact is written BEFORE the job goes COMPLETED, rather
# than by the event bus consumer that JOB_COMPLETED wakes.
#
# The consumer is downstream of a fire-and-forget task and a 10 000-deep buffer
# that evicts, so "COMPLETED in the DB" and "written to the chat" are separate
# facts. Writing here makes the invariant hold at the point of completion: a job
# that says COMPLETED has its artefact.
#
# Three, not one. It used to be only `chat_reply`, which is why a paid
# narration or illustration could disappear the same way — same queue, same
# eviction, same nothing-recorded-the-gap outcome.
#
# Every handler here is called twice on the happy path: once by
# `complete_when_ready` below, and again by the event bus consumer when
# `complete_job` emits JOB_COMPLETED. That is not accidental and it is not
# avoided — the pre-completion call is what makes "COMPLETED" mean the artefact
# exists, and the event-bus call is the backstop for anything the pre-completion
# path missed. `_write_once` in `world_integration_service` guards all three on
# the shared `source_job_id` stamp, so the second call is a no-op.
#
# Which all three of them must do, not just check the stamp is written. This
# comment used to claim "every handler here stamps source_job_id and therefore
# no-ops" while two of the three stamped a value nothing read — narrator and
# chat_image were given the pre-completion path without the guard, so every
# illustration wrote two sets of IMAGE messages and every narration two NARRATOR
# messages. The reason that class survives a code review is that the guard is
# invisible: the output looks right until you count.
#
# `chat_tts` is deliberately absent: it mutates an existing message rather than
# inserting one, and the message is already durable, so the loss is a missing
# `audio_path` rather than a missing row.
#
# `story_image` and `story_tts` used to be here on the grounds that they were
# idempotent WITHOUT a stamp: `_handle_story_image` skips paths already in
# `chapter.image_paths` and `_handle_story_tts` overwrites the trailing tts beat.
# True, but it is only half the story — the reconciler could not SEE them either,
# so both were reported as lost artefacts on every sweep, forever, and re-driven
# each time. Both now stamp, which is what makes idempotence detectable rather
# than merely harmless.
#
# `story_continue` DOES need the stamp — it appends — and has it, on the beat.
# `chat_tts` mutates a message rather than inserting one, and stamps with its own
# key so it does not clobber the reply stamp already on that row.
#
# `impersonation` is deliberately NOT here. It chains a `chat_reply` job, and the
# chained job is the expensive half; writing the impersonation before the job goes
# COMPLETED would spend that reply on every delivery, because the guard that
# prevents it lives inside the handler and cannot short-circuit an enqueue that
# has already happened. Its recoverability comes from the reconciler instead.
_PRECOMPLETION_PERSISTED_TYPES = frozenset(
    {
        "chat_reply",
        "narrator",
        "chat_image",
        "story_continue",
        "story_image",
        "story_tts",
        # The image-to-story opening. It is idempotent on `source_job_id` like
        # `story_continue`, and without it the pre-completion path would be
        # skipped and the prose would depend entirely on the event bus — which
        # is the queue that drops events under load.
        "image_to_story",
        # A TTS artefact is a mutation of a durable message rather than an
        # insert, but it is now stamped, so it is as safe to write early as the
        # rest: the event bus redelivery finds the stamp and no-ops.
        "chat_tts",
        # An expression image is copied to a deterministic path
        # (`expressions/<emotion>.png`) and its key is set on the character, so
        # running it twice writes the same bytes and the same key.
        "character_expression",
    }
)


def _tts_artifact_location(artifact: dict[str, Any]) -> tuple[str, str]:
    """Remote directory and filename for one TTS artefact.

    Two dialects report an audio file: ``{filename, subfolder}`` (Modal TTS and
    fresh ComfyUI `SaveAudio`) and ``{filename, path}`` (Beam TTS reports
    ``tts/<name>.wav``, ``RemoteTTSEngine`` reports ``audio/<name>.wav``). This
    used to read only ``subfolder``, so the ``path`` dialect asked the worker for
    a bare filename under its storage root — a 404 every time, which the caller
    then turned into a silent empty completion. Absolute ``path`` values are
    ignored (they would write outside the output directory); those providers
    report a subfolder instead.
    """
    filename = os.path.basename(str(artifact.get("filename") or "").replace("\\", "/"))
    raw_path = str(artifact.get("path") or "")
    if raw_path and not os.path.isabs(raw_path):
        relative = _safe_output_subdir(raw_path)
        if relative:
            directory, _, name = relative.rpartition("/")
            return directory, (name or filename)
    return _safe_output_subdir(str(artifact.get("subfolder") or "")), filename


def _safe_output_subdir(subfolder: str) -> str:
    """A provider-supplied subfolder, confined to the output directory.

    The value comes from a remote worker, so it is untrusted input on a path we
    are about to write to. Anything that could climb out is dropped rather than
    sanitised into something surprising.
    """
    parts = [
        p
        for p in str(subfolder or "").replace("\\", "/").split("/")
        if p not in ("", ".", "..") and not p.startswith("~")
    ]
    return "/".join(parts)


async def _fetch_remote_tts_outputs(
    *,
    job,
    provider_id: str,
    final_result: dict[str, Any],
) -> list[dict[str, Any]]:
    """Pull a TTS provider's audio off its own volume and onto this filesystem.

    A serverless TTS worker writes to a Modal volume and reports
    ``{filename, subfolder, type}``. Nothing shared that path with this process,
    so without this the job finalised with zero outputs and the audio stayed
    where it was, with the job marked green.

    The bytes are pulled before the record is handed to the normal finalization
    path rather than lazily inside it, because every consumer downstream
    (`_handle_chat_tts`, `_handle_story_tts`, `_handle_voice_preview`) reads a
    path that must already exist on disk.

    The provider's own subfolder is preserved rather than replaced: ComfyUI's
    `SaveAudio` already namespaces by the `filename_prefix` the workflow asked
    for (`voice_preview/<id>`, `chat_tts/<chat>/<msg>`), and rewriting it here
    would lose the one piece of structure that makes the output findable.

    Audio is pulled through the provider's in-process engine (`get_file_stream`);
    there is no worker HTTP endpoint anymore.
    """
    artifacts = [
        a for a in ((final_result.get("outputs") or []) + (final_result.get("images") or [])) if isinstance(a, dict)
    ]
    if not artifacts:
        return []

    # A worker that already returned inline bytes needs no transport at all —
    # but only when EVERY artefact is inline. A mix of inline bytes and
    # referenced volume paths must build the inline members AND fetch the
    # referenced ones, or one half (already-paid clips) is silently dropped.
    # `data` arrives in two encodings: raw bytes (worker_ws / in-process
    # workers) and base64 text (Beam TTS over its websocket — no file store
    # to fetch from). Normalise to bytes here so the audio path below and
    # `build_job_outputs` both see one shape.
    def _inline_bytes(value):
        if isinstance(value, (bytes, bytearray)):
            return bytes(value)
        if isinstance(value, str):
            import base64 as _b64

            try:
                return _b64.b64decode(value, validate=True)
            except Exception:
                return None
        return None

    inline = [a for a in artifacts if a.get("data")]
    inline_audio = [a for a in inline if _is_audio_path(str(a.get("filename") or "")) or a.get("type") == "audio"]

    async def _build_inline(arts):
        if not arts:
            return []
        audio_ids = {id(a) for a in inline_audio}
        audio_arts = [a for a in arts if id(a) in audio_ids]
        image_arts = [a for a in arts if id(a) not in audio_ids]
        built = []
        if image_arts:
            built.extend(await asyncio.to_thread(build_job_outputs, job, image_arts, provider_id))
        for art in audio_arts:
            raw = _inline_bytes(art.get("data"))
            if raw is None:
                logger.warning("tts_inline_undecodable", filename=art.get("filename"))
                continue
            if len(raw) > _TTS_FETCH_MAX_BYTES:
                logger.warning("tts_inline_too_large", filename=art.get("filename"), bytes=len(raw))
                continue
            subfolder, filename = _tts_artifact_location(art)
            if not filename or filename in {".", ".."}:
                continue
            target_dir = os.path.join(settings.output_dir, *subfolder.split("/")) if subfolder else settings.output_dir
            target_path = os.path.join(target_dir, filename)
            await asyncio.to_thread(_write_tts_output, target_path, raw)
            built.append(
                {
                    "filename": filename,
                    "subfolder": subfolder,
                    "relative_path": f"{subfolder}/{filename}" if subfolder else filename,
                    "path": target_path,
                    "type": art.get("type") or "audio",
                }
            )
        return built

    if inline and len(inline) == len(artifacts):
        return await _build_inline(inline)
    inline_outputs = await _build_inline(inline) if inline else []

    engine = None
    try:
        from infrastructure.database import get_session_context
        from infrastructure.repositories.provider_repo import ProviderRepository
        from services.engines.engine_factory import get_engine

        async with get_session_context() as session:
            provider = ProviderRepository(session).get(provider_id)
            engine = get_engine(provider_id, provider)
    except Exception as exc:
        logger.warning("provider_engine_resolution_failed", provider_id=provider_id, error=str(exc))
    if not (engine and hasattr(engine, "get_file_stream")):
        # The referenced clips cannot be fetched, but the inline ones are
        # already paid for and built above — returning [] would drop them too
        # and fail the whole job. Deliver what we have and say so.
        if inline_outputs:
            logger.warning(
                "tts_engine_unavailable_partial_outputs",
                provider_id=provider_id,
                inline_count=len(inline_outputs),
                artifact_count=len(artifacts),
            )
        return list(inline_outputs)

    fetched: list[dict[str, Any]] = list(inline_outputs)
    for artifact in artifacts:
        if artifact.get("data"):
            continue  # inline member, already built above
        filename = os.path.basename(str(artifact.get("filename") or "").replace("\\", "/"))
        if not filename or filename in {".", ".."}:
            continue
        subfolder, filename = _tts_artifact_location(artifact)
        remote_path = f"{subfolder}/{filename}" if subfolder else filename

        target_dir = os.path.join(settings.output_dir, *subfolder.split("/")) if subfolder else settings.output_dir
        target_path = os.path.join(target_dir, filename)

        body = None
        try:
            # Bounded: the engine enforces its own ceiling first, but
            # accumulation here still stops at _TTS_FETCH_MAX_BYTES instead
            # of buffering a wedged stream forever, inside the same fetch
            # timeout the old HTTP path used.
            chunks = []
            total = 0
            async with asyncio.timeout(_TTS_FETCH_TIMEOUT_SECONDS):
                async for chunk in engine.get_file_stream(remote_path):
                    chunks.append(chunk)
                    total += len(chunk)
                    if total > _TTS_FETCH_MAX_BYTES:
                        break
            body = b"".join(chunks)
        except Exception as exc:
            logger.warning(
                "tts_output_fetch_failed",
                provider_id=provider_id,
                path=remote_path,
                error=str(exc),
            )
            continue

        if not body:
            logger.warning("tts_output_empty", provider_id=provider_id, path=remote_path)
            continue
        if len(body) > _TTS_FETCH_MAX_BYTES:
            logger.warning(
                "tts_output_too_large",
                provider_id=provider_id,
                path=remote_path,
                bytes=len(body),
            )
            continue

        await asyncio.to_thread(_write_tts_output, target_path, body)
        fetched.append(
            {
                "filename": filename,
                "subfolder": subfolder,
                "relative_path": remote_path,
                "path": target_path,
                "type": artifact.get("type") or "output",
            }
        )

    return fetched


def _write_tts_output(path: str, data: bytes) -> None:
    """Write a fetched audio artifact, creating its directory first.

    Written to a temp name in the same directory and moved into place, so a
    reader that stats the path (reconciliation polls for it) never observes a
    half-written file. Mirrors what the download path already does for models.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.partial"
    try:
        with open(tmp_path, "wb") as handle:
            handle.write(data)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def artifact_event_type(metadata: dict[str, Any] | None, image_path: str | None) -> str | None:
    """The event kind a completed image/TTS job dispatches to, or None.

    One implementation, read by `_finalize_image_job` (which builds the event)
    and by `world_integration_service` (which has to predict the same event when
    it replays a lost one). A second copy of this table is exactly how a replayed
    job ends up in the wrong handler — which is the failure the reconciler exists
    to repair, so it must not be able to cause it.

    The decision order is load-bearing:
      * voice_preview wins outright: it is the only kind that carries a voice_id,
        and it was being overridden by the story branch below.
      * a chat-scoped job is TTS when it produced audio, else an image.
      * the story branch comes LAST and overwrites, because a chapter narration
        is a TTS job and a chapter illustration is an image job, and the chapter
        is the narrower scope. Hardcoding "story_image" here is what sent every
        story narration to the image handler.
    """
    metadata = metadata or {}
    if not image_path:
        return None

    if metadata.get("type") == "voice_preview" and metadata.get("voice_id"):
        return "voice_preview"
    if metadata.get("type") == "voice_design":
        return "voice_design"
    if metadata.get("source") == "character_avatar_animate" and metadata.get("character_id"):
        return "character_avatar_animate"
    # Expression Studio. The endpoint enqueued one image job per emotion and
    # NOTHING consumed the result: the picture landed in the gallery and
    # `Character.expressions` (what the avatar/expression picker renders) stayed
    # empty, so the feature announced N generations and delivered none of them.
    if (
        metadata.get("source") == "character_expression_generate"
        and metadata.get("character_id")
        and metadata.get("emotion")
    ):
        return "character_expression"

    # A comic panel is a gallery image that the exporter collects itself. It
    # carries the story and chapter ids so the asset index can attribute it, but
    # it is NOT a chapter illustration: classifying it as `story_image` appended
    # every panel to `chapter.image_paths` (the chapter's illustration tab grew
    # by one entry per panel on EVERY export), and left the reconciler reporting
    # each panel as a lost artefact forever, because a panel never stamps
    # `source_job_id` on a message.
    if metadata.get("source") == "comic_panel":
        return None

    chat_id = metadata.get("chat_id")
    story_id = metadata.get("story_id")
    chapter_id = metadata.get("chapter_id")
    is_audio = _is_audio_path(image_path)

    if story_id and chapter_id:
        return "story_tts" if (metadata.get("source") == "story_tts" or is_audio) else "story_image"
    if chat_id:
        return "chat_tts" if (metadata.get("type") == "chat_tts" or is_audio) else "chat_image"
    return None


async def _finalize_image_job(
    *,
    job,
    job_id: str,
    job_service,
    load_balancer,
    provider_id: str,
    outputs: list,
    process_image_background_fn,
    timings: dict[str, Any] | None = None,
    await_completion: bool = False,
) -> None:
    event_extra: dict[str, Any] | None = None
    metadata = job.metadata_ or {}
    image_path = None
    for output in outputs or []:
        if isinstance(output, dict):
            image_path = output.get("relative_path") or output.get("filename")
            if image_path:
                break

    event_type = artifact_event_type(metadata, image_path)
    if image_path:
        chat_id = metadata.get("chat_id")
        if event_type == "voice_preview":
            event_extra = {
                "type": "voice_preview",
                "voice_id": metadata.get("voice_id"),
                "image_path": image_path,
            }
        elif event_type == "voice_design":
            event_extra = {
                "type": "voice_design",
                "image_path": image_path,
                "metadata": metadata,
            }
        elif event_type == "character_avatar_animate":
            event_extra = {
                "type": "character_avatar_animate",
                "character_id": metadata.get("character_id"),
                "image_path": image_path,
                "metadata": metadata,
            }
        elif event_type == "character_expression":
            event_extra = {
                "type": "character_expression",
                "character_id": metadata.get("character_id"),
                "emotion": metadata.get("emotion"),
                "image_path": image_path,
                "metadata": metadata,
            }
        elif chat_id:
            event_extra = {
                "type": event_type,
                "chat_id": chat_id,
                "image_path": image_path,
                "metadata": metadata,
            }

        story_id = metadata.get("story_id")
        chapter_id = metadata.get("chapter_id")
        if story_id and chapter_id:
            # A chapter narration is a TTS job, not an image job, and the two
            # dispatch to different handlers. This used to hardcode
            # "story_image", which overwrote the "chat_tts" decided just above
            # and sent every story narration to the image handler, so the audio
            # was never attached to the chapter's beat list.
            event_extra = {
                **(event_extra or {}),
                "type": event_type,
                "story_id": story_id,
                "chapter_id": chapter_id,
                "image_path": image_path,
            }

    await finalize_persisted_job_outputs(
        job_service=job_service,
        job_id=job_id,
        outputs=outputs,
        provider_id=provider_id,
        load_balancer=load_balancer,
        process_image_background_fn=process_image_background_fn,
        event_extra=event_extra,
        timings=timings,
        await_completion=await_completion,
    )


async def finalize_successful_job(
    *,
    job,
    job_id: str,
    job_service,
    load_balancer,
    provider_id: str,
    final_result: dict[str, Any],
    process_image_background_fn: Callable[[str, str], Any],
) -> None:
    """Finalize a successful provider result, dispatching on `job.task_type`.

    LLM and image results are normalized through *separate* code paths so that
    language-model jobs are never mistaken for image jobs (issue #4). LLM jobs
    take their outputs straight from the provider's native ``outputs`` list and
    skip all filesystem/gallery logic — the assistant text is routed in-memory to
    the chat/story handlers in ``_finalize_llm_job`` instead of being written to
    an orphan ``.txt`` file and gallery-indexed.

    TTS is a fourth case that did not exist here at all. A TTS provider writes
    its audio to *its own* filesystem — a Modal volume, not a directory shared
    with this process — and reports only ``{filename, subfolder, type}``. The
    "already-persisted" branch below resolves such a path against
    ``settings.output_dir``, which is correct for `direct_url` and wrong for
    every serverless provider: the file is not there, the job finalised with
    zero outputs, and the audio stayed on the volume with no user-visible signal
    that anything had been produced.
    """
    if job.task_type == "llm":
        # Language-model providers emit {"outputs": [{"role": "assistant", "content": "..."}]}].
        # We forward the native outputs directly; no disk write, no gallery entry.
        outputs = final_result.get("outputs", []) or []
        await _finalize_llm_job(
            job=job,
            job_id=job_id,
            job_service=job_service,
            load_balancer=load_balancer,
            provider_id=provider_id,
            final_result=final_result,
            outputs=outputs,
        )
        return

    if job.task_type == "tts":
        outputs = await _fetch_remote_tts_outputs(
            job=job,
            provider_id=provider_id,
            final_result=final_result,
        )
        if not outputs:
            # Every failure mode inside `_fetch_remote_tts_outputs` (no
            # artefacts reported, engine unresolvable, every stream fetch
            # failed) returns `[]`, and completing on that marked a paid
            # generation green with no audio and no error the user could see.
            # Fail the job instead, with a message that names the real cause.
            expected = len(
                [
                    a
                    for a in ((final_result.get("outputs") or []) + (final_result.get("images") or []))
                    if isinstance(a, dict)
                ]
            )
            raise TTSOutputUnavailableError(
                (
                    f"Speech generation finished on {provider_id}, but none of its "
                    f"{expected} audio file(s) could be retrieved. See the server log "
                    "(tts_output_fetch_failed / tts_output_empty) for the cause."
                )
                if expected
                else (
                    f"Speech generation on {provider_id} reported success but "
                    "returned no audio. See the server log for the cause."
                ),
                provider_id=provider_id,
            )
        await _finalize_image_job(
            job=job,
            job_id=job_id,
            job_service=job_service,
            load_balancer=load_balancer,
            provider_id=provider_id,
            outputs=outputs,
            process_image_background_fn=None,
        )
        return

    # --- image path: normalize provider images into persisted output records ---
    if "images" in final_result:
        images = final_result.get("images", [])
        outputs = await asyncio.to_thread(
            build_job_outputs, job, images, provider_id, None, final_result.get("timings")
        )
    elif "outputs" in final_result:
        # Already-persisted artifacts (e.g. direct_url providers on a shared
        # mount) carry only filename/subfolder; resolve real paths so
        # reconciliation and the disk-existence check work downstream.
        outputs = []
        for out in final_result.get("outputs", []) or []:
            if not isinstance(out, dict):
                continue
            if out.get("path") is None and out.get("filename"):
                sub = (out.get("subfolder") or "").strip("/")
                rel = os.path.join(sub, out["filename"]) if sub else out["filename"]
                rel = rel.replace("\\", "/")
                out = {**out, "relative_path": rel, "path": os.path.join(settings.output_dir, rel)}
            outputs.append(out)
    else:
        outputs = []

    await _finalize_image_job(
        job=job,
        job_id=job_id,
        job_service=job_service,
        load_balancer=load_balancer,
        provider_id=provider_id,
        outputs=outputs,
        process_image_background_fn=process_image_background_fn,
        timings=final_result.get("timings"),
    )
