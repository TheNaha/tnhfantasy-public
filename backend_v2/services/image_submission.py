"""Image job submission helper.

Wraps the common pattern:
  checkpoint resolution -> workflow build -> validate -> create job -> enqueue

All call sites should use this instead of manually calling
`build_image_job_workflow` + `JobService.create_job` + `queue_manager.enqueue`.
"""
from __future__ import annotations

from typing import Any

from core.workflow_builder import build_image_job_workflow
from services.job_submission_service import JobSubmissionService
from services.model_availability_service import ModelAvailabilityService


async def submit_image_job(
    session,
    *,
    prompt: str,
    negative_prompt: str | None = None,
    checkpoint: str | None = None,
    lora: str | None = None,
    filename_prefix: str | None = None,
    source: str | None = None,
    workspace: str = "main",
    chat_id: str | None = None,
    character_id: str | None = None,
    story_id: str | None = None,
    chapter_id: str | None = None,
    parent_job_id: str | None = None,
    branch_id: str | None = None,
    task_type: str = "image",
    extra_metadata: dict[str, Any] | None = None,
    preferred_provider_id: str | None = None,
    spec: Any = None,
    width: int | None = None,
    height: int | None = None,
    steps: int | None = None,
    cfg: float | None = None,
    seed: int | None = None,
    sampler_name: str | None = None,
    scheduler: str | None = None,
) -> Any:
    """Build, validate, create and enqueue an image job.

    Returns the created Job.

    `spec` is an optional `core.scene_graph.SceneGraphSpec`: the parameters
    the Illustrator agent authored for this scene. When it is present the
    workflow is rendered from it and the gallery metadata reflects it; when
    it is absent the stock prompt-and-parameters path is used, unchanged.
    """
    # Resolve checkpoint: preferred → config default → hardcoded fallback.
    # Unlike resolve_checkpoint(), we preserve the *preferred* name in the
    # metadata even when it's not installed — the JobSubmissionService
    # validation layer will catch the missing model and produce the right
    # error message.  If the preferred isn't installed but *some* checkpoint
    # is, we use that to avoid a false MISSING_MODELS error.
    availability = ModelAvailabilityService(session)
    from config import resolve_default_checkpoint

    fallback_name = checkpoint or resolve_default_checkpoint()
    resolved_checkpoint = availability.get_available_checkpoint(fallback_name) or fallback_name

    if spec is not None:
        from core.workflow_builder import build_scene_job_workflow

        workflow, metadata = build_scene_job_workflow(
            spec,
            checkpoint=resolved_checkpoint,
            filename_prefix=filename_prefix,
            source=source,
            workspace=workspace,
            chat_id=chat_id,
            character_id=character_id,
            story_id=story_id,
            chapter_id=chapter_id,
            parent_job_id=parent_job_id,
            branch_id=branch_id,
            extra_metadata=extra_metadata,
            lora_name=spec.lora.name if getattr(spec, "lora", None) else None,
        )
    else:
        wf_overrides: dict[str, Any] = {}
        if width is not None:
            wf_overrides["width"] = width
        if height is not None:
            wf_overrides["height"] = height
        if steps is not None:
            wf_overrides["steps"] = steps
        if cfg is not None:
            wf_overrides["cfg"] = cfg
        if seed is not None:
            wf_overrides["seed"] = seed
        if sampler_name is not None:
            wf_overrides["sampler_name"] = sampler_name
        if scheduler is not None:
            wf_overrides["scheduler"] = scheduler
        workflow, metadata = build_image_job_workflow(
            prompt=prompt,
            negative=negative_prompt or "",
            checkpoint=resolved_checkpoint,
            lora=lora,
            filename_prefix=filename_prefix,
            source=source,
            workspace=workspace,
            chat_id=chat_id,
            character_id=character_id,
            story_id=story_id,
            chapter_id=chapter_id,
            parent_job_id=parent_job_id,
            branch_id=branch_id,
            extra_metadata=extra_metadata,
            **wf_overrides,
        )

    submission = JobSubmissionService(session)
    return await submission.create_and_enqueue_job(
        workflow,
        metadata=metadata,
        task_type=task_type,
        preferred_provider_id=preferred_provider_id,
    )
