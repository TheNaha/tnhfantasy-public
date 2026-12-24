import asyncio
import time
from datetime import datetime, timezone
from typing import Any
from sqlalchemy import delete, update
from sqlmodel import Session, select

from core.entities import Job, JobStatus, Provider
from core.exceptions import JobError, MissingModelsError, ValidationError
from core.workflow_parser import extract_models_from_workflow
from infrastructure.logging import get_logger
from services.job_queue import queue_manager
from services.job_service import JobService
from services.llm_config import can_provider_serve_model
from services.model_availability_service import (
    AvailabilityResult,
    ModelAvailabilityService,
)

logger = get_logger("job_submission")


class JobSubmissionService:
    """Canonical job submission path shared by all active job-creation routes."""

    def __init__(self, session: Session):
        self.session = session
        self.job_service = JobService(session)
        self.availability_service = ModelAvailabilityService(session)

    def validate_workflow(
        self,
        workflow: dict[str, Any],
        *,
        preferred_provider_id: str | None = None,
    ) -> tuple[dict[str, Any], AvailabilityResult]:
        required_models = extract_models_from_workflow(workflow)
        availability = self.availability_service.check_availability(required_models)

        if preferred_provider_id:
            if preferred_provider_id in availability.eligible_providers:
                availability.eligible_providers = [preferred_provider_id]
            else:
                availability.eligible_providers = []
                availability.valid = False
                availability.missing_models = {
                    preferred_provider_id: availability.missing_models.get(preferred_provider_id, {})
                }

        return required_models, availability

    def build_validation_response(
        self,
        workflow: dict[str, Any],
        *,
        preferred_provider_id: str | None = None,
    ) -> dict[str, Any]:
        required_models, result = self.validate_workflow(
            workflow,
            preferred_provider_id=preferred_provider_id,
        )
        return {
            "valid": result.valid,
            "eligible_providers": result.eligible_providers,
            "missing_models": result.missing_models,
            "global_missing": result.global_missing,
            "can_trigger_download": result.can_trigger_download,
            "required_models": required_models,
        }

    async def retry_failed_job(self, job_id: str, *, keep_provider: bool = False):
        """Retry a FAILED job, atomically claimed against concurrent retries.

        A double-click (or two tabs) used to enqueue two paid copies: the
        route read FAILED, checked, then enqueued, with no serialization.
        The claim here is a single conditional UPDATE of the original row —
        touch `updated_at` while it is still FAILED *at the timestamp we
        read* — and, critically, the claim and the copy's INSERT commit in
        ONE transaction: no window exists where the claim is visible but
        the copy is not, so a concurrent loser either blocks on the row
        lock (Postgres) or finds the finished copy via the pre-check
        below and is handed the winner's job (idempotent retry) instead
        of paying twice. Model-availability validation runs BEFORE the
        claim (a missing-models retry 400s without touching the row);
        if the enqueue throws after the commit, the copy is deleted and
        the claim released, leaving the original FAILED and retryable.

        Note: this creates the copy row directly rather than via
        `create_and_enqueue_job` — that path commits the claim and the
        copy separately, which is exactly the window closed here. The
        row construction mirrors `JobService._create_job_sync` (typed
        routing columns from metadata, slimmed below by the insert
        itself being the only write).

        Returns `(job_id_to_report, original_job_id, claimed)`. Raises
        `NotFoundError` for a missing job and `ValidationError` for a
        non-failed one.
        """
        from core.exceptions import NotFoundError

        from services.job_service import (
            JOB_DIAGNOSTICS_KEY,
            JOB_RETRY_ORIGIN_DIAGNOSTICS_KEY,
            coerce_diagnostic_int,
        )

        # --- Phase 1 (sync, in a thread): validate, claim, create — one
        # transaction. Plain data crosses the thread boundary afterwards;
        # no ORM object does. --------------------------------------------
        def _claim_and_create() -> tuple[str, Any, Any]:
            """Returns (outcome, new_job_id_or_winner_id, restore_stamp).

            outcome is "won" (copy created; stamp rides out for the
            enqueue-failure rollback) or "lost" (a concurrent retry
            already created the copy). Raises otherwise.
            """
            session = self.session
            original = session.get(Job, job_id)
            if original is None:
                raise NotFoundError("Job", job_id)
            if original.status != JobStatus.FAILED:
                raise ValidationError("Only failed jobs can be retried", field="status")
            if not original.workflow:
                raise ValidationError("Job has no workflow to retry", field="workflow")
            from services.play_guard import require_origin

            require_origin(session, (original.metadata_ or {}).get("play_origin"))

            # Sequential double-click: a retry already exists — hand it
            # back. (The CAS below cannot see this case: after the winner
            # commits, `updated_at` has moved and a fresh read expects
            # the NEW value, so the second caller would claim again.)
            existing = self._find_existing_retry(job_id)
            if existing is not None:
                return "lost", existing.id, None

            # Model availability BEFORE the claim: a retry whose models
            # went missing is a 400 and must not consume the claim.
            required, availability = self.validate_workflow(original.workflow)
            if required and not availability.valid:
                raise MissingModelsError(
                    required_models=required,
                    global_missing=availability.global_missing,
                    missing_by_provider=availability.missing_models,
                    can_trigger_download=availability.can_trigger_download,
                )

            expected_updated_at = original.updated_at
            claimed_at = datetime.now(timezone.utc)
            result = session.exec(
                update(Job)
                .where(
                    Job.id == job_id,
                    Job.status == JobStatus.FAILED,
                    Job.updated_at == expected_updated_at,
                )
                .values(updated_at=claimed_at)
                .execution_options(synchronize_session=False)
            )
            if not result.rowcount:
                session.rollback()
                session.expire_all()
                winner = self._find_existing_retry(job_id)
                if winner is not None:
                    return "lost", winner.id, None
                fresh = session.get(Job, job_id)
                if fresh is None:
                    raise NotFoundError("Job", job_id)
                raise ValidationError("Only failed jobs can be retried", field="status")

            # Still in the claim's transaction: build and insert the copy
            # NOW. Committing claim+copy together is what closes the
            # window — a loser can never observe one without the other.
            session.expire_all()
            original = session.get(Job, job_id)
            assert original is not None

            metadata = dict(original.metadata_ or {})
            if not keep_provider:
                metadata.pop("preferred_provider_id", None)
            # The retry's OWN history starts empty. This used to extend the
            # original's diagnostics block, so an unstarted retry reported
            # the ORIGINAL's failure kind/attempt count, and `record_attempt`
            # appended its own attempt to a list belonging to two job ids.
            # The lineage is kept (retry_of); the failure history is not
            # inherited — it is preserved under its own key for tracing.
            diagnostics = dict(metadata.get(JOB_DIAGNOSTICS_KEY) or {})
            retry_count = coerce_diagnostic_int(diagnostics.get("retry_count")) + 1
            if diagnostics:
                metadata[JOB_RETRY_ORIGIN_DIAGNOSTICS_KEY] = diagnostics
            # Same slimming `_create_job_sync` applies on the normal path:
            # the retry's metadata derives from the original's (already
            # slimmed) block, but the diagnostics rewrite must not smuggle
            # a fat model row back in.
            from services.job_metadata import slim_model_metadata

            metadata = slim_model_metadata(metadata) or {}
            metadata[JOB_DIAGNOSTICS_KEY] = {"retry_of": job_id, "retry_count": retry_count}
            metadata.setdefault("enqueued_at", time.time())

            new_job = Job(
                task_type=original.task_type,
                workflow=original.workflow,
                metadata_=metadata,
                status=JobStatus.PENDING,
            )
            new_job.workspace = metadata.get("workspace")
            new_job.character_id = metadata.get("character_id")
            new_job.story_id = metadata.get("story_id")
            new_job.source = metadata.get("source")
            session.add(new_job)
            session.commit()
            session.refresh(new_job)
            return "won", new_job.id, (expected_updated_at, claimed_at)

        outcome, reported_job_id, restore_stamp = await asyncio.to_thread(_claim_and_create)

        if outcome == "lost":
            # A concurrent retry won the claim; report its job instead of
            # paying for a second copy.
            logger.info("job_retry_already_claimed", original_job_id=job_id, winner_job_id=reported_job_id)
            return reported_job_id, job_id, False

        # --- Phase 2: enqueue. On failure, delete the copy and release
        # the claim so the original is retryable again. ------------------
        expected_updated_at, claimed_at = restore_stamp
        try:
            # task_type: recover from the new row (plain read, no ORM
            # object crosses back).
            def _task_type_of(_job_id):
                row = self.session.get(Job, _job_id)
                return row.task_type if row is not None else "image"

            task_type = await asyncio.to_thread(_task_type_of, reported_job_id)
            await queue_manager.enqueue(reported_job_id, task_type=task_type)
        except Exception as exc:
            logger.error(
                "job_retry_enqueue_failed",
                original_job_id=job_id,
                new_job_id=reported_job_id,
                error=str(exc),
            )

            def _rollback_retry():
                session = self.session
                session.execute(delete(Job).where(Job.id == reported_job_id))
                session.execute(
                    update(Job)
                    .where(Job.id == job_id, Job.updated_at == claimed_at)
                    .values(updated_at=expected_updated_at)
                    .execution_options(synchronize_session=False)
                )
                session.commit()

            await asyncio.to_thread(_rollback_retry)
            raise

        logger.info(
            "job_retried",
            original_job_id=job_id,
            new_job_id=reported_job_id,
            keep_provider=keep_provider,
        )
        return reported_job_id, job_id, True

    def _find_existing_retry(self, original_job_id: str):
        """The newest job whose diagnostics stamp it as a retry of `job_id`.

        A dialect-aware JSON extraction (`->>` on Postgres,
        `json_extract` on SQLite) instead of a bounded scan: the scan's
        50-row window made a retry invisible once 50 newer jobs existed,
        reopening the duplicate-copy hole for slow double-clicks. One
        indexed-ish query either way; the table is user-scale.
        """
        from sqlalchemy import func, text

        from services.job_service import JOB_DIAGNOSTICS_KEY

        dialect = self.session.bind.dialect.name if self.session.bind is not None else "sqlite"
        if dialect == "postgresql":
            predicate = text("metadata_->'diagnostics'->>'retry_of' = :retry_of").bindparams(retry_of=original_job_id)
        else:
            predicate = func.json_extract(Job.metadata_, f"$.{JOB_DIAGNOSTICS_KEY}.retry_of") == original_job_id
        return self.session.exec(select(Job).where(predicate).order_by(Job.created_at.desc()).limit(1)).first()

    async def create_and_enqueue_job(
        self,
        workflow: dict[str, Any],
        metadata: dict[str, Any] | None = None,
        *,
        preferred_provider_id: str | None = None,
        task_type: str = "image",
    ):
        def _resolve_and_validate():
            """The database prologue: resolve the provider, then validate the
            workflow against what is actually installed.

            BLOCKING — three or four queries. This is the caller-visible cost of
            `submit_image_job` and it was running inline on the event loop, once
            per generate/illustrate/narrate request, while the request that asked
            for it waited. The only genuinely async part of this method is the
            `await` on `create_job` and `enqueue` below, so the prologue is the
            part that can move.

            Returning rather than mutating keeps the `metadata` rebinding visible:
            `preferred_provider_id` is reassigned here and used after the
            `await`, so it has to come back out of the worker thread.
            """
            resolved_metadata = dict(metadata or {})
            resolved_provider_id = preferred_provider_id
            # An entity pin/role-fallback target stamped by the workflow builder
            # is the control plane's decision for this job; only resolve the
            # role when the workflow carries no provider of its own.
            pinned_provider = resolved_metadata.get("preferred_provider_id")
            if pinned_provider:
                resolved_provider_id = pinned_provider
            if task_type == "llm" and not pinned_provider:
                from services.llm_config import resolve_llm_target

                try:
                    target = resolve_llm_target(workflow.get("type"), self.session)
                except Exception as exc:
                    logger.warning(
                        "llm_role_target_resolve_failed",
                        kind=workflow.get("type"),
                        error=str(exc),
                    )
                    target = None
                if target is not None:
                    if target.provider_id:
                        resolved_provider_id = target.provider_id
                    resolved_metadata.setdefault("llm_model", target.model_id)
                    resolved_metadata.setdefault("llm_role", target.role)
                    resolved_metadata.setdefault("llm_target_source", target.source)
            if task_type == "llm" and resolved_provider_id:
                provider = self.session.get(Provider, resolved_provider_id)
                if provider is None:
                    raise ValidationError(
                        f"LLM provider {resolved_provider_id!r} is not registered; fix the role target in LLM Studio."
                    )
                if getattr(provider, "enabled", True) is False:
                    raise ValidationError(
                        f"LLM provider {resolved_provider_id!r} is disabled; enable it or clear the role provider."
                    )
                model = workflow.get("model")
                if model and not can_provider_serve_model(provider, model):
                    raise ValidationError(
                        f"LLM provider {resolved_provider_id!r} does not serve model "
                        f"{model!r}; update the role target or choose a served model."
                    )
                self._validate_capabilities(workflow, resolved_provider_id, model)
            self._sanitize_fallback_targets(workflow, resolved_metadata)
            if resolved_provider_id:
                resolved_metadata = {
                    **resolved_metadata,
                    "preferred_provider_id": resolved_provider_id,
                }
            required, avail = self.validate_workflow(
                workflow,
                preferred_provider_id=resolved_provider_id,
            )
            return resolved_metadata, resolved_provider_id, required, avail

        metadata, preferred_provider_id, required_models, availability = await asyncio.to_thread(_resolve_and_validate)

        if required_models and not availability.valid:
            logger.warning("job_creation_missing_models", global_missing=availability.global_missing)
            raise MissingModelsError(
                required_models=required_models,
                global_missing=availability.global_missing,
                missing_by_provider=availability.missing_models,
                can_trigger_download=availability.can_trigger_download,
            )

        resolved_meta = dict(metadata or {})
        resolved_meta.setdefault("enqueued_at", time.time())
        job = await self.job_service.create_job(workflow, resolved_meta, task_type=task_type)
        try:
            await queue_manager.enqueue(job.id, task_type=task_type)
        except Exception as exc:
            logger.error("job_enqueue_failed", job_id=job.id, error=str(exc))

            try:
                self.job_service.repo.delete(job.id)
            except Exception as cleanup_exc:
                logger.error("job_enqueue_cleanup_failed", job_id=job.id, error=str(cleanup_exc))

            raise JobError(job_id=job.id, message="Failed to enqueue job. Please retry.") from exc

        logger.info("job_enqueued", job_id=job.id)
        return job

    @staticmethod
    def _workflow_needs(workflow: dict[str, Any]) -> dict[str, bool]:
        needs_tools = bool(workflow.get("tools"))
        needs_json = workflow.get("response_format") is not None
        needs_vision = False
        for message in workflow.get("messages") or []:
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list) and any(
                isinstance(part, dict) and part.get("type") == "image_url" for part in content
            ):
                needs_vision = True
                break
        return {"tools": needs_tools, "json_schema": needs_json, "vision": needs_vision}

    def _validate_capabilities(self, workflow: dict[str, Any], provider_id: str | None, model_id: str | None) -> None:
        """Block a known-unsupported requirement; warn when it is unknown."""
        from services.model_capabilities import get_model_capability

        needs = self._workflow_needs(workflow)
        if not any(needs.values()):
            return
        capability = get_model_capability(self.session, provider_id, model_id)
        field_by_need = {
            "tools": "supports_tools",
            "json_schema": "supports_json_schema",
            "vision": "supports_vision",
        }
        for need, needed in needs.items():
            if not needed:
                continue
            value = (capability or {}).get(field_by_need[need])
            if value is False:
                raise ValidationError(
                    f"model {model_id!r} on provider {provider_id!r} does not support {need}; "
                    "choose a model that does or clear that requirement."
                )
            if value is None:
                logger.debug(
                    "llm_capability_unknown",
                    provider_id=provider_id,
                    model_id=model_id,
                    requirement=need,
                )

    def _sanitize_fallback_targets(self, workflow: dict[str, Any], metadata: dict[str, Any]) -> None:
        """Drop fallback targets whose provider/model cannot serve the job."""
        targets = workflow.get("_llm_fallback_targets")
        if not isinstance(targets, list) or len(targets) <= 1:
            return
        primary = targets[0] if isinstance(targets[0], dict) else None
        kept = [primary] if primary else []
        for target in targets[1:]:
            if not isinstance(target, dict) or not target.get("model_id"):
                continue
            provider_id = target.get("provider_id")
            model_id = target.get("model_id")
            if provider_id:
                provider = self.session.get(Provider, provider_id)
                if provider is None or getattr(provider, "enabled", True) is False:
                    logger.warning(
                        "llm_fallback_provider_invalid",
                        provider_id=provider_id,
                        model_id=model_id,
                    )
                    continue
                if not can_provider_serve_model(provider, model_id):
                    logger.warning(
                        "llm_fallback_model_unserved",
                        provider_id=provider_id,
                        model_id=model_id,
                    )
                    continue
            needs = self._workflow_needs(workflow)
            if any(needs.values()):
                from services.model_capabilities import get_model_capability

                capability = get_model_capability(self.session, provider_id, model_id)
                unsupported = next(
                    (
                        need
                        for need, needed in needs.items()
                        if needed
                        and (capability or {}).get(
                            {
                                "tools": "supports_tools",
                                "json_schema": "supports_json_schema",
                                "vision": "supports_vision",
                            }[need]
                        )
                        is False
                    ),
                    None,
                )
                if unsupported is not None:
                    logger.warning(
                        "llm_fallback_capability_unsupported",
                        provider_id=provider_id,
                        model_id=model_id,
                        requirement=unsupported,
                    )
                    continue
            kept.append(target)
        if len(kept) != len(targets):
            workflow["_llm_fallback_targets"] = kept
            metadata["llm_fallback_targets"] = kept


async def submit_job(
    session: Session,
    workflow: dict[str, Any],
    metadata: dict[str, Any] | None = None,
    *,
    task_type: str,
    preferred_provider_id: str | None = None,
):
    """The one place any job enters the pipeline.

    `JobSubmissionService` was, by its own docstring, the canonical submission
    path "shared by all active job-creation routes" — but only the image routes
    used it. Every LLM and TTS route hand-rolled
    `JobService.create_job(task_type=...)` followed by
    `queue_manager.enqueue(job.id, task_type=...)`, each with its own idea of
    the metadata rebinding, the LLM default-provider resolution, and the
    enqueue-failure rollback. 21 call sites, one contract.

    This is that contract. An LLM or TTS workflow carries no ComfyUI model
    loaders, so `validate_workflow` extracts nothing and behaves as a no-op —
    which is why the same function is safe for all three task types.
    """
    submission = JobSubmissionService(session)
    return await submission.create_and_enqueue_job(
        workflow,
        metadata=metadata,
        task_type=task_type,
        preferred_provider_id=preferred_provider_id,
    )


async def submit_llm_job(
    session: Session,
    workflow: dict[str, Any],
    metadata: dict[str, Any] | None = None,
):
    """Submit an LLM job. See `submit_job` for why this is not hand-rolled."""
    if metadata and metadata.get("play_origin"):
        from services.play_guard import require_origin

        await asyncio.to_thread(require_origin, session, metadata["play_origin"])
    return await submit_job(session, workflow, metadata, task_type="llm")


async def submit_tts_job(
    session: Session,
    workflow: dict[str, Any],
    metadata: dict[str, Any] | None = None,
):
    """Submit a TTS job. See `submit_job` for why this is not hand-rolled."""
    return await submit_job(session, workflow, metadata, task_type="tts")
