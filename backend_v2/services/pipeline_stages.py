"""The executors for the roleplay chat pipeline's stages.

Each function here performs ONE stage of the pipeline described by the
manifest in `services/chat_pipeline.py`, and is named by that manifest. The
runner (`services/pipeline_runner.py`) resolves them by dotted path at call
time, so the manifest and the code cannot drift apart.

The code in this module was moved out of `services/job_processing.py` and
`api/routes/world_vault/chats.py` without changing what it does. The stages
are not new behaviour; they are the same behaviour, with the order and the
limits coming from the manifest instead of from the shape of the code.

Every executor takes one argument: the stage context, a plain dict shared by
reference across the stages of a turn. It carries what the stage needs
(session, job, chat, transcript) and what the stages learn (the audit
decision, the updater job id). Two keys are meaningful to the runner:

  `halt`           — set when a stage ends the turn; the walk stops.
  `updater_job_id` — set by the update stage. The chain stage declines to run
                      when it is set, because the chain is then deferred to
                      the updater job's completion hook, where it reads the
                      state the Statekeeper just wrote.
"""

from __future__ import annotations

import asyncio
from typing import Any

from infrastructure.logging import get_logger

from core.pipeline_limits import (
    AUTONOMY_CHAIN_THRESHOLDS,
    MAX_AGENTIC_IMAGES,
    MAX_AUTONOMOUS_TURNS,
    MAX_CONTINUATION_ATTEMPTS,
)

logger = get_logger("pipeline_stages")


def _agent_model_scopes(session, chat) -> dict[str, set[str]]:
    """The model scopes that apply to each agent in this turn.

    A variant may be scoped to a model id or to a role, and it is only
    offered to Laya when the agent it belongs to will actually answer with
    that model. The character agent answers on the chat's prose model and the
    narrator on the narrator's, so the scopes are per agent rather than per
    turn.
    """
    from services.llm_config import model_scopes_for_kind

    scopes: dict[str, set[str]] = {
        "character": model_scopes_for_kind("chat_reply", chat.llm_model, session),
        "narrator": model_scopes_for_kind("narrator", chat.llm_model, session),
    }
    return scopes


def _chat_pin(chat) -> dict[str, Any] | None:
    if not getattr(chat, "llm_model", None):
        return None
    return {
        "model_id": chat.llm_model,
        "provider_id": getattr(chat, "llm_provider_id", None),
        "fallbacks": getattr(chat, "llm_fallback_targets", None) or [],
    }


def _chat_model(kind: str, chat, session, override: str | None = None) -> str | None:
    if override:
        return override
    pin = _chat_pin(chat)
    if pin and pin.get("model_id"):
        return pin["model_id"]
    return None


def _origin_is_current(session, origin: Any) -> bool:
    """Check the captured writer token; never replace it with today's token."""
    if origin is None:
        return True
    if session is None or not isinstance(origin, dict):
        return False

    from core.exceptions import WorldConflict
    from services.play_guard import require_origin

    try:
        require_origin(session, origin)
    except WorldConflict:
        return False
    return True


def _require_current_origin(ctx: dict[str, Any]) -> bool:
    if _origin_is_current(ctx.get("session"), ctx.get("play_origin")):
        return True
    ctx["halt"] = True
    ctx["halt_reason"] = "superseded"
    return False


def _origin_branch_id(ctx: dict[str, Any]) -> str | None:
    origin = ctx.get("play_origin")
    if isinstance(origin, dict):
        return origin.get("branch_id")
    if origin is not None:
        return None
    if ctx.get("branch_id") is not None:
        return ctx["branch_id"]
    job_meta = ctx.get("job_meta") or {}
    return job_meta.get("branch_id")


def _origin_metadata(ctx: dict[str, Any]) -> dict[str, Any]:
    """Copy only the exact optional binding supplied by the durable writer."""
    metadata = {key: ctx[key] for key in ("commit_id", "play_origin", "elapsed_ticks") if ctx.get(key) is not None}
    if "is_cutaway" in ctx:
        metadata["is_cutaway"] = bool(ctx["is_cutaway"])
    return metadata


def _is_cutaway(ctx: dict[str, Any]) -> bool:
    job_meta = ctx.get("job_meta") or {}
    extra = job_meta.get("extra_metadata") if isinstance(job_meta.get("extra_metadata"), dict) else {}
    return bool(
        ctx.get("is_cutaway")
        or job_meta.get("is_cutaway")
        or job_meta.get("cutaway_mode")
        or extra.get("is_cutaway")
        or extra.get("cutaway_mode")
    )


async def _visible_history(
    session,
    chat,
    *,
    branch_id: str | None,
    viewer: str,
    limit: int,
    origin: Any,
) -> list:
    """Load a bounded active-head window before applying its viewer allowlist."""
    from services import chat_utils
    from services.world_knowledge import visible_messages

    history_loader = getattr(chat_utils, "history_at_head", None)
    if origin is not None and callable(history_loader):
        rows = await asyncio.to_thread(
            history_loader,
            session,
            chat,
            branch_id=branch_id,
            viewer=viewer,
            limit=limit,
            tail=True,
        )
    elif origin is not None:
        # A bound rewound head cannot safely fall back to a branch-wide query.
        return []
    else:
        # Legacy jobs have no immutable head token. Retain their branch-scoped
        # repository window; new writers always use the active-head reader.
        from infrastructure.repositories.message_repo import MessageRepository

        rows = await asyncio.to_thread(
            MessageRepository(session).list_by_chat,
            chat.id,
            limit,
            None,
            newest_first=True,
            branch_id=branch_id,
        )
    rows = rows or []
    return rows if viewer == "director" else visible_messages(rows, viewer=viewer)


def _routing_snapshot(snapshot: Any) -> dict[str, Any]:
    """Fate belongs to the player attempt, not an audit or autonomous reply."""
    routing = dict(snapshot) if isinstance(snapshot, dict) else {}
    routing.pop("fate_outcome_override", None)
    routing["fate_check_enabled"] = False
    return routing


def _chain_character(session, character_id: str | None, snapshot: Any):
    """Resolve a speaking resident only when the current snapshot allows it."""
    if not character_id:
        return None
    from core.entities import Character

    actor = session.get(Character, character_id)
    if actor is None or getattr(actor, "presence_kind", None) not in (None, "person", "entity"):
        return None
    if isinstance(snapshot, dict) and "scene_character_ids" in snapshot:
        present = snapshot.get("scene_character_ids")
        if not isinstance(present, (list, tuple, set)) or character_id not in present:
            return None
    return actor


def _secondary_chain_characters(session, chat, snapshot: Any) -> list:
    return [
        actor
        for character_id in dict.fromkeys(chat.additional_character_ids or [])
        if (actor := _chain_character(session, character_id, snapshot)) is not None
    ]


async def _enqueue_pipeline_workflow(ctx, job_service, workflow, metadata):
    """Create and queue a child only while its original scene is still current."""
    if not _require_current_origin(ctx):
        return None
    job = await job_service.create_job(task_type="llm", workflow=workflow, metadata=metadata)
    if not _require_current_origin(ctx):
        cancel = getattr(job_service, "cancel_job", None)
        if cancel is not None:
            await cancel(job.id, reason="Origin changed before dispatch.")
        return None

    from services.job_queue import queue_manager

    await queue_manager.enqueue(job.id, task_type="llm")
    if not _require_current_origin(ctx):
        cancel = getattr(job_service, "cancel_job", None)
        if cancel is not None:
            await cancel(job.id, reason="Origin changed before dispatch.")
        return None
    return job


# ---------------------------------------------------------------------------
# Stage 1: Triage
# ---------------------------------------------------------------------------


async def triage_stage(ctx: dict[str, Any]) -> Any:
    """Route the turn: pick the agent, the variant, the pacing directive.

    Runs in the request path, before the context is assembled, because the
    decision it makes — which character speaks, at what pace, with which
    variant — is an input to the context, not a result of it.
    """
    from services.decision_service import DecisionService
    from services.updater_service import record_director_decision

    session = ctx["session"]
    chat = ctx["chat"]
    chat_id = ctx["chat_id"]
    ctx_overrides = ctx["ctx_overrides"]
    request = ctx.get("request")
    past_messages = ctx.get("past_messages") or []

    from services.owner_moments import resolved_owner
    from services.world_architect.additions import scene_catalog
    from services.world_knowledge import visible_snapshot

    chat = resolved_owner(session, chat)
    chars_list = ctx_overrides.get("characters") or []
    snap = chat.state_snapshot or {}
    visible = snap
    candidates = chat.additional_character_ids or []
    if chat.timeline_id:
        catalog = scene_catalog(session, chat.world_id, snap)
        visible = visible_snapshot(snap, viewer="persona", catalog=catalog)
        present = set(snap.get("scene_character_ids") or [])
        candidates = [cid for cid in candidates if cid in present]
        chars_list = [c for c in chars_list if c.id in present]
    primary_char_name = chars_list[0].name if chars_list and getattr(chars_list[0], "name", None) else "Narrator"
    recent_transcript = [
        {
            "role": m.role.value if hasattr(m.role, "value") else str(m.role),
            "content": m.content or "",
        }
        for m in past_messages[-6:]
    ]

    # The model scopes that apply to each agent, so a variant written for one
    # model is not offered for an agent that will answer with another.
    model_scopes = _agent_model_scopes(session, chat)

    decision = await DecisionService(session).evaluate_pre_generation_triage(
        character_name=primary_char_name,
        user_name=chat.persona_name or "User",
        story_location=chat.story_location,
        story_time=chat.story_time,
        state_snapshot=visible,
        recent_messages=recent_transcript,
        has_secondary_character=bool(candidates),
        allow_narration=bool(chat.allow_narration),
        model_scopes=model_scopes,
    )
    if not _require_current_origin(ctx):
        return None
    ctx["director_decision"] = decision
    ctx["director_decision_dict"] = decision.to_dict()
    updated_snap = await asyncio.to_thread(record_director_decision, session, chat_id, decision)
    ctx_overrides["state_snapshot"] = updated_snap

    # Routing only. The Director answers "which agent fits this beat" (and
    # which of its variants); it no longer steers the actor's prose. Pacing,
    # tension, and the fate roll stay on the decision as telemetry for the
    # UI and the audit gates, but nothing derived from them is injected into
    # the actor's context: a classifier's mood reading must not become the
    # scene's direction. The one exception is the user's own opt-in fate
    # override, which `context_builder`'s fate_check section already gates
    # on `fate_check_enabled` / `fate_outcome_override`.

    # Group chat secondary character auto-routing when user didn't pin target_character_id
    if (
        decision.next_speaker == "secondary_character"
        and not (request is not None and getattr(request, "target_character_id", None))
        and candidates
    ):
        ctx_overrides["active_character_id"] = candidates[0]

    return decision


# ---------------------------------------------------------------------------
# Stage 3: Audit
# ---------------------------------------------------------------------------


async def audit_stage(ctx: dict[str, Any]) -> Any:
    """Audit the generated reply: is it complete, and which gates fired.

    The continuation lives here, not beside the audit, because it is a branch
    OUT of it: a reply that was cut off is continued and the turn ends there,
    so the illustrate, update and chain stages never run for it. That is what
    the audit stage's own description says it does.
    """
    from services.decision_service import DecisionService
    from services.updater_service import record_director_decision

    session = ctx["session"]
    chat_obj = ctx["chat"]
    char_obj = ctx.get("character")
    chat_id = ctx["chat_id"]
    outputs = ctx.get("outputs") or []
    final_result = ctx.get("final_result") or {}
    assistant_content = ctx.get("assistant_content") or ""
    current_turns = int(ctx.get("current_turns", 1))
    continuation_count = int(ctx.get("continuation_count", 0))

    if not _require_current_origin(ctx):
        return None
    if not getattr(chat_obj, "director_enabled", True):
        ctx["halt"] = True
        ctx["halt_reason"] = "director_disabled"
        return None

    if ctx.get("play_origin") is None and "recent_msgs" in ctx:
        # Legacy post-turn callers already supply the branch-scoped Director
        # window; retain it so synthetic and pre-versioning jobs keep the same
        # audit and continuation semantics.
        recent_msgs = ctx.get("recent_msgs") or []
    else:
        recent_objs = await _visible_history(
            session,
            chat_obj,
            branch_id=_origin_branch_id(ctx),
            viewer="director",
            limit=8,
            origin=ctx.get("play_origin"),
        )
        if not _require_current_origin(ctx):
            return None
        recent_msgs = [
            {
                "role": m.role.value if hasattr(m.role, "value") else str(m.role),
                "content": m.content or "",
            }
            for m in recent_objs
        ]

    # A continuation's prose is ALREADY in `recent_msgs`: `_append_chat_continuation`
    # joined this job's chunk into its parent bubble before this hook read the
    # transcript. `evaluate_post_generation_audit` appends `generated_text` onto
    # the messages on top of that, so the director was shown the same beat twice —
    # and the gate questions ask about "this exchange", meaning a beat that shows
    # up twice reads as a beat that happened twice.
    #
    # The same is true of a PLAIN turn now: `_finalize_llm_job` finalizes with
    # `await_completion=True`, so the reply is written and committed before this
    # stage reads the transcript — the guard used to be gated on
    # `continuation_count > 0`, which made the duplicate deterministic for every
    # ordinary reply (it was a race before the await was added).
    generated_for_audit = assistant_content or ""
    if recent_msgs and generated_for_audit:
        # Passing "" lets the merged transcript carry the full text, so the
        # audit's tail — and the syntax completion check on it — reads the
        # real end of the bubble. If the turn is NOT in the last row (the
        # parent bubble was swiped away mid-continuation and
        # `_append_chat_continuation` no-opped, or the reply was never
        # persisted), the text passes through unchanged; losing it from the
        # audit would be the bigger of the two harms.
        last_line = recent_msgs[-1].get("content") or ""
        if generated_for_audit in last_line:
            generated_for_audit = ""

    audit_decision = await DecisionService(session).evaluate_post_generation_audit(
        generated_text=generated_for_audit,
        character_name=char_obj.name if char_obj else "Character",
        user_name=chat_obj.persona_name or "User",
        story_location=chat_obj.story_location,
        story_time=chat_obj.story_time,
        state_snapshot=_routing_snapshot(chat_obj.state_snapshot or {}),
        recent_messages=recent_msgs,
        allow_image_generation=bool(chat_obj.allow_image_generation),
        chat_id=chat_id,
        turn=current_turns,
    )
    if not _require_current_origin(ctx):
        return None
    ctx["audit_decision"] = audit_decision

    # Continuation check: ONLY continue when the provider actually truncated on
    # token limit (`finish_reason == "length"`), capped at max 1 continuation.
    # Relying on the LLM judge `audit_decision.is_complete` caused normal
    # multi-paragraph replies to chain 2+ unwanted continuations and halt the
    # pipeline before `state_updater` ever ran.
    finish_reason = (
        final_result.get("finish_reason")
        or (outputs[0].get("finish_reason") if outputs and isinstance(outputs[0], dict) else None)
        or ""
    )
    is_incomplete = finish_reason == "length"
    max_attempts = min(_max_continuation_attempts(), 2)  # original + at most 1 continuation
    if is_incomplete and (continuation_count + 1) < max_attempts and not _is_cutaway(ctx):
        cont_job_id = await _enqueue_continuation(ctx, finish_reason=finish_reason)
        if cont_job_id:
            ctx["halt"] = True
            ctx["halt_reason"] = "continuation"
            return audit_decision

    # Record the final audited decision only while this output still owns HEAD.
    if not _require_current_origin(ctx):
        return None
    await asyncio.to_thread(record_director_decision, session, chat_id, audit_decision)
    if not _require_current_origin(ctx):
        return None
    return audit_decision


def _max_continuation_attempts() -> int:
    """The total number of generation attempts one turn may make.

    Read from the manifest so the number the LLM Studio shows is the number
    the pipeline enforces.
    """
    from services.pipeline_runner import limit

    return int(limit("audit", "max_continuation_attempts", MAX_CONTINUATION_ATTEMPTS))


async def _enqueue_continuation(ctx: dict[str, Any], *, finish_reason: str) -> str | None:
    """Continue a reply that was cut off. Returns the new job id, if any."""
    if _is_cutaway(ctx) or not _require_current_origin(ctx):
        return None

    from services.agent_variants import resolve_agent
    from services.chat_utils import history_row_limit, render_agent_template, resolve_context_tokens
    from services.llm_workflow import build_chat_llm_workflow, sampler_overrides
    from services.context_builder import build_context

    session = ctx["session"]
    chat_obj = ctx["chat"]
    char_obj = ctx.get("character")
    chat_id = ctx["chat_id"]
    job = ctx["job"]
    job_meta = ctx.get("job_meta") or {}
    job_service = ctx["job_service"]
    assistant_content = ctx.get("assistant_content") or ""
    continuation_count = int(ctx.get("continuation_count", 0))
    actor_id = ctx.get("character_id") or (char_obj.id if char_obj else None)
    if actor_id and _chain_character(session, actor_id, chat_obj.state_snapshot) is None:
        return None
    viewer = f"character:{actor_id}" if actor_id else "persona"
    branch_id = _origin_branch_id(ctx)
    context_budget = resolve_context_tokens(chat_obj, session)
    all_msgs_objs = await _visible_history(
        session,
        chat_obj,
        branch_id=branch_id,
        viewer=viewer,
        limit=history_row_limit(context_budget),
        origin=ctx.get("play_origin"),
    )
    if not _require_current_origin(ctx):
        return None

    build_kwargs: dict[str, Any] = {"viewer": viewer}
    if actor_id:
        build_kwargs.update(active_character_id=actor_id, character_id=actor_id)
    system_prompt, context, _sections = await asyncio.to_thread(
        build_context,
        session,
        "chat",
        chat_obj,
        all_msgs_objs,
        **build_kwargs,
    )
    if not _require_current_origin(ctx):
        return None

    resolved_cont_agent = resolve_agent(session, "continuation", require_enabled=False)
    fallback_prompt = "[System Note: Your previous response was cut off mid-thought. Continue seamlessly from the exact word where you stopped, without repeating previous text.]"
    cont_instruction = None
    cont_agent_slug = None
    cont_variant_slug = None
    cont_samplers: dict = {}
    if resolved_cont_agent is not None:
        cont_agent_slug = resolved_cont_agent.slug
        cont_variant_slug = resolved_cont_agent.variant_slug
        cont_instruction = render_agent_template(
            resolved_cont_agent.prompt_template,
            character_name=char_obj.name if char_obj else "Character",
            user_name=chat_obj.persona_name or "User",
            story_location=chat_obj.story_location or "",
            story_time=chat_obj.story_time or "",
        )
        cont_samplers = resolved_cont_agent.sampler_overrides()
    if cont_instruction is None:
        cont_instruction = fallback_prompt

    # `_finalize_llm_job` writes the truncated reply with `await_completion=True`
    # before this hook runs, so the transcript loaded above usually already ends
    # with it. Appending it again asked the model to continue a bubble it had
    # just seen twice. Keep the explicit append only when the tail is not that
    # reply (a swiped-away bubble, or a job that was never persisted).
    continuation_messages = list(context)
    tail = (continuation_messages[-1].get("content") or "") if continuation_messages else ""
    # Compare a prefix with whitespace flattened, not the whole string: the
    # transcript tail can carry `prune_context`'s "[...truncated …]" marker, and
    # an exact containment test would then append the same bubble again — in the
    # one case (an over-budget prompt) where duplication hurts most.
    tail_norm = " ".join(tail.split())
    content_norm = " ".join((assistant_content or "").split())
    already_in_tail = bool(content_norm) and content_norm[:160] in tail_norm
    if not already_in_tail:
        continuation_messages.append({"role": "assistant", "content": assistant_content or ""})
    continuation_messages.append({"role": "user", "content": cont_instruction})

    cont_workflow, cont_metadata = build_chat_llm_workflow(
        messages=continuation_messages,
        chat_id=chat_id,
        character_id=char_obj.id if char_obj else None,
        # The character card is the first system message in `messages`.
        model=_chat_model("chat_reply", chat_obj, session),
        samplers={**sampler_overrides(chat_obj), **cont_samplers},
        session=session,
        pin_provider_id=chat_obj.llm_provider_id or getattr(job, "provider_id", None),
        pin_fallbacks=chat_obj.llm_fallback_targets,
        type_="chat_reply",
        source="continuation",
        extra_metadata={
            "continuation_count": continuation_count + 1,
            "continuation_of_job_id": job_meta.get("continuation_of_job_id") or job.id,
            "branch_id": branch_id,
            **_origin_metadata(ctx),
            "autonomous_turn_count": job_meta.get("autonomous_turn_count", 1),
            "max_autonomous_turns": job_meta.get("max_autonomous_turns", MAX_AUTONOMOUS_TURNS),
            "agent_slug": cont_agent_slug or "continuation",
            "agent_variant_slug": cont_variant_slug,
        },
    )
    cont_job = await _enqueue_pipeline_workflow(ctx, job_service, cont_workflow, cont_metadata)
    if cont_job is None:
        return None
    logger.info(
        "laya_continuation_triggered",
        chat_id=chat_id,
        continuation_count=continuation_count + 1,
        finish_reason=finish_reason,
        agent_slug=cont_agent_slug or "continuation",
        variant_slug=cont_variant_slug,
    )
    return cont_job.id


# ---------------------------------------------------------------------------
# Stage 5: Illustrate
# ---------------------------------------------------------------------------


async def illustrate_stage(ctx: dict[str, Any]) -> str | None:
    """Dispatch the Illustrator agent when the audit says a visual beat is due."""
    session = ctx["session"]
    chat_obj = ctx["chat"]
    job = ctx["job"]
    job_meta = ctx.get("job_meta") or {}
    audit_decision = ctx.get("audit_decision")
    character_id = ctx.get("character_id")

    if not _require_current_origin(ctx):
        return None
    if audit_decision is None:
        return None

    from services.orchestrator_service import (
        IMAGE_TOOL_NAME,
        get_agentic_image_count,
        tool_counter_key,
    )

    # The budget is "how many images ONE exchange may spend", and the running
    # total is the job metadata key the budget table declares
    # (`agentic_image_jobs`) — the same counter the agentic `generate_image`
    # tool spends, so an exchange cannot pay for images twice over.
    #
    # The stage used to read `job_meta.get("agentic_image_count", 0)` — a key
    # NOTHING wrote, so the running total was always 0 and the budget never
    # tripped: the Illustrator ran on every chained turn whatever the slider
    # said.
    #
    # The cap is the chat's own budget, or the global default. An explicit 0
    # means 0 — the slider's "0 disables autonomous illustration" — so the
    # test is `is None`, not falsiness. The old expression,
    # `getattr(chat, "max_agentic_images", 2) or 2`, turned that 0 straight
    # back into 2.
    max_images = getattr(chat_obj, "max_agentic_images", None)
    if max_images is None:
        max_images = MAX_AGENTIC_IMAGES
    max_images = int(max_images)
    spent = get_agentic_image_count(job_meta)
    if not (
        audit_decision.should_trigger_image and getattr(chat_obj, "allow_image_generation", True) and spent < max_images
    ):
        return None

    from services.illustrator_service import enqueue_scene_illustration_job

    try:
        illustrator_job_id = await enqueue_scene_illustration_job(
            session,
            job_service=ctx["job_service"],
            chat_id=ctx["chat_id"],
            character_id=character_id or chat_obj.character_id,
            source_job_id=job.id,
            branch_id=_origin_branch_id(ctx),
        )
    except Exception as img_exc:
        logger.warning("illustrator_agent_trigger_failed", job_id=job.id, error=str(img_exc))
        return None

    if not _require_current_origin(ctx):
        return None
    if illustrator_job_id:
        # The image is spent, so the running total goes up — on the job's own
        # metadata (which the next stage reads) and in the context, so the
        # chain can carry it onto the next turn of THIS exchange. Without
        # this the budget was consulted with a total that never moved.
        counter_key = tool_counter_key(IMAGE_TOOL_NAME)
        spent += 1
        job_meta[counter_key] = spent
        ctx["job_meta"] = job_meta
        ctx[counter_key] = spent
        logger.info(
            "illustrator_agent_image_triggered",
            chat_id=ctx["chat_id"],
            job_id=illustrator_job_id,
            images_spent=spent,
            max_images=max_images,
        )
    return illustrator_job_id


# ---------------------------------------------------------------------------
# Stage 4: Update
# ---------------------------------------------------------------------------


async def update_stage(ctx: dict[str, Any]) -> str | None:
    """Enqueue the Statekeeper, and hand it the chain payload.

    The chain payload travels with the updater job rather than running
    straight after it, because the chain's decision depends on the state the
    Statekeeper is about to write. Running the chain here would read the
    pre-update snapshot.
    """
    from services.updater_service import enqueue_state_updater_if_needed
    from services.orchestrator_service import IMAGE_TOOL_NAME, tool_counter_key

    if not _require_current_origin(ctx):
        return None
    if not getattr(ctx["chat"], "director_enabled", True):
        ctx["halt"] = True
        ctx["halt_reason"] = "director_disabled"
        ctx["updater_job_id"] = None
        ctx["chain_payload"] = None
        return None
    session = ctx["session"]
    chat_obj = ctx["chat"]
    audit_decision = ctx.get("audit_decision")
    character_id = ctx.get("character_id")
    if audit_decision is None and not ctx.get("audit_failed"):
        if not (character_id or chat_obj.character_id):
            return None
        from services.decision_schema import DirectorDecisionResult

        _fallback_gates = [
            "gate_world_clock",
            "gate_location_or_scene",
            "gate_current_activity",
            "gate_character_mood",
            "gate_relationship_dynamic",
            "gate_inventory_or_items",
            "gate_lore_discovery",
            "gate_quests_or_goals",
            "gate_social_status",
        ]
        audit_decision = DirectorDecisionResult(
            triggered_gates=_fallback_gates,
            should_run_updater=True,
            engine_used="fallback_no_audit",
        )

    autonomy_level = getattr(chat_obj, "director_autonomy_level", "balanced") or "balanced"
    _raw_max_turns = getattr(chat_obj, "max_autonomous_turns", None)
    max_turns = int(_raw_max_turns) if _raw_max_turns is not None else 0
    current_turns = int(ctx.get("current_turns", 1))
    job_meta = ctx.get("job_meta") or {}
    skip_state = bool(job_meta.get("skip_state_update"))
    is_cutaway = _is_cutaway(ctx)
    # The images this exchange has already spent. The deferred chain runs in
    # the Statekeeper's completion hook, with a context of its own, so the
    # running total has to travel with the payload — otherwise the next turn
    # starts the budget from zero and the cap never bites.
    image_counter_key = tool_counter_key(IMAGE_TOOL_NAME)
    images_spent = int(ctx.get(image_counter_key) or 0)

    should_chain = (
        autonomy_level != "strict" and max_turns > 0 and current_turns < max_turns and not is_cutaway and not skip_state
    )
    # `turn` is the turn that JUST RAN, not the turn to create.
    #
    # It used to be `current_turns + 1`, which made the deferred and the
    # direct chain paths disagree about what `current_turns` means: the
    # hook handed the chain the turn to CREATE, and the walk handed it the
    # turn that RAN. The chain then wrote `autonomous_turn_count`
    # unchanged, so on the direct path the counter never advanced and the
    # budget could never run out.
    #
    # One meaning, everywhere: the turn that just ran. The chain creates
    # the next one.
    chain_payload = (
        {
            "turn": current_turns,
            "max_turns": max_turns,
            "autonomy_level": autonomy_level,
            "branch_id": _origin_branch_id(ctx),
            **_origin_metadata(ctx),
            "last_speaker": ctx.get("last_speaker"),
            image_counter_key: images_spent,
        }
        if should_chain
        else None
    )

    updater_job_id = None
    if (
        not skip_state
        and audit_decision is not None
        and audit_decision.should_run_updater
        and (character_id or chat_obj.character_id)
    ):
        _extra_meta = job_meta.get("extra_metadata") if isinstance(job_meta.get("extra_metadata"), dict) else {}
        _cut_mode = bool(is_cutaway or job_meta.get("cutaway_mode") or _extra_meta.get("cutaway_mode"))
        _cut_cast = job_meta.get("cutaway_character_names") or _extra_meta.get("cutaway_character_names") or None
        _cut_loc = job_meta.get("cutaway_location_label") or _extra_meta.get("cutaway_location_label") or None
        if not _require_current_origin(ctx):
            return None
        updater_kwargs = {
            "chat_id": ctx["chat_id"],
            "character_id": character_id or chat_obj.character_id,
            "decision": audit_decision,
            "job_service": ctx["job_service"],
            "pending_chain": chain_payload,
            "branch_id": _origin_branch_id(ctx),
            "cutaway_mode": _cut_mode,
            "cutaway_character_names": list(_cut_cast) if isinstance(_cut_cast, list) else None,
            "cutaway_location_label": str(_cut_loc) if _cut_loc else None,
        }
        updater_kwargs.update(
            {key: ctx[key] for key in ("commit_id", "play_origin", "elapsed_ticks") if ctx.get(key) is not None}
        )
        updater_job_id = await enqueue_state_updater_if_needed(session, **updater_kwargs)

    ctx["updater_job_id"] = updater_job_id
    ctx["chain_payload"] = chain_payload
    return updater_job_id


# ---------------------------------------------------------------------------
# Stage 6: Chain
# ---------------------------------------------------------------------------


async def chain_stage(ctx: dict[str, Any]) -> str | None:
    """Decide whether the scene wants another autonomous turn, and take it.

    Declines to run when the Statekeeper ran: the chain is then deferred to
    the updater job's completion hook, where it reads the state the Statekeeper
    just wrote.

    The turn budget is enforced HERE, not in `update_stage`.
    `update_stage` only gates the chain it DEFERS, so on the direct path —
    the one taken when the audit decides the Statekeeper should not run, so
    `updater_job_id` is None and the chain runs in the walk itself — the
    budget was not checked at all. The strict-autonomy gate was bypassed the
    same way.

    `current_turns` means the turn that JUST RAN, on both paths, and the
    follow-up job is the turn after it.
    """
    if ctx.get("updater_job_id") or _is_cutaway(ctx) or not _require_current_origin(ctx):
        return None

    from core.entities import Chat, Character
    from services.decision_service import DecisionService
    from services.agent_variants import resolve_agent
    from services.chat_utils import render_agent_template
    from services.llm_workflow import build_chat_llm_workflow, sampler_overrides
    from services.context_builder import build_context
    from config import get_system_prompt_blocks
    from services.orchestrator_service import (
        IMAGE_TOOL_NAME,
        NARRATOR_SYSTEM_PROMPT,
        tool_counter_key,
    )

    session = ctx["session"]
    job_service = ctx["job_service"]
    chat_id = ctx["chat_id"]
    character_id = ctx.get("character_id")
    last_speaker = ctx.get("last_speaker") or "character"
    current_turns = int(ctx.get("current_turns", 1))
    branch_id = _origin_branch_id(ctx)

    chat_obj = session.get(Chat, chat_id)
    if not chat_obj or not getattr(chat_obj, "director_enabled", True):
        return None
    if not _require_current_origin(ctx):
        return None

    # The autonomy level and the budget come from the chat, because the walk
    # does not put them in the context. The deferred path does put them there
    # (the payload carries them), and the two agree because the payload was
    # built from the same chat.
    autonomy_level = ctx.get("autonomy_level") or getattr(chat_obj, "director_autonomy_level", "balanced") or "balanced"
    _raw_max_turns = ctx.get("max_turns")
    if _raw_max_turns is None:
        _raw_max_turns = getattr(chat_obj, "max_autonomous_turns", None)
    max_turns = int(_raw_max_turns) if _raw_max_turns is not None else 0

    # The budget. When max_turns == 0, autonomous continuations are OFF (1 user turn = 1 char reply).
    if autonomy_level == "strict" or max_turns <= 0 or current_turns >= max_turns:
        logger.info(
            "laya_chain_budget_exhausted",
            chat_id=chat_id,
            current_turns=current_turns,
            max_turns=max_turns,
            autonomy_level=autonomy_level,
        )
        return None

    # The turn this chain is about to create.
    next_turn = current_turns + 1

    char_obj = (
        session.get(Character, character_id or chat_obj.character_id)
        if (character_id or chat_obj.character_id)
        else None
    )
    scene_snapshot = chat_obj.state_snapshot if isinstance(chat_obj.state_snapshot, dict) else {}
    primary_char = _chain_character(session, chat_obj.character_id, scene_snapshot)
    secondary_chars = _secondary_chain_characters(session, chat_obj, scene_snapshot)

    from services.chat_utils import history_row_limit, resolve_context_tokens

    context_budget = resolve_context_tokens(chat_obj, session)
    director_msgs_objs = await _visible_history(
        session,
        chat_obj,
        branch_id=branch_id,
        viewer="director",
        limit=history_row_limit(context_budget),
        origin=ctx.get("play_origin"),
    )
    if not _require_current_origin(ctx):
        return None
    recent_msgs_objs = director_msgs_objs[-8:]
    recent_msgs = [
        {
            "role": m.role.value if hasattr(m.role, "value") else str(m.role),
            "content": m.content or "",
        }
        for m in recent_msgs_objs
    ]

    min_chain_prob = AUTONOMY_CHAIN_THRESHOLDS.get(autonomy_level, AUTONOMY_CHAIN_THRESHOLDS["balanced"])

    # The images THIS exchange has already spent. The counter is the key the
    # budget table declares, and it travels onto the follow-up job so the next
    # turn of the same exchange continues the same running total instead of
    # starting the budget again from zero.
    image_counter_key = tool_counter_key(IMAGE_TOOL_NAME)
    images_spent = int(ctx.get(image_counter_key) or 0)

    chain_decision = await DecisionService(session).evaluate_turn_chaining(
        last_speaker=last_speaker,
        character_name=char_obj.name if char_obj else "Character",
        user_name=chat_obj.persona_name or "User",
        story_location=chat_obj.story_location,
        story_time=chat_obj.story_time,
        state_snapshot=_routing_snapshot(scene_snapshot),
        recent_messages=recent_msgs,
        has_secondary_character=bool(secondary_chars),
        allow_narration=bool(chat_obj.allow_narration),
        chat_id=chat_id,
        turn=current_turns,
    )
    if not _require_current_origin(ctx):
        return None

    if chain_decision.continue_chain_probability < min_chain_prob or chain_decision.next_speaker == "user":
        return None

    target_speaker = chain_decision.next_speaker
    if target_speaker == "character" and primary_char is None:
        return None
    if target_speaker == "secondary_character" and not secondary_chars:
        return None
    if target_speaker == "narrator" and not getattr(chat_obj, "allow_narration", True):
        return None

    # Resolve the target's variant without evaluating Fate a second time.
    #
    # `primary_character_slug` names the AGENT that plays the character, not
    # the character card. It used to be `char_obj.slug` — the card's slug —
    # guarded by `hasattr(char_obj, "slug")`. `Character` has no `slug`
    # column, so the guard always fell through to "character" and the chain
    # happened to ask the right question. The explicit constant says what it
    # means, so a Character that grows a slug field cannot silently change
    # which agent's variants are offered. Resolved once: each call selects the
    # Provider rows for both model roles, and the second call used to recompute
    # exactly what the first produced one statement earlier.
    primary_slug = "character"
    model_scopes = _agent_model_scopes(session, chat_obj)
    triage_decision = await DecisionService(session).evaluate_pre_generation_triage(
        character_name=char_obj.name if char_obj else "Character",
        user_name=chat_obj.persona_name or "User",
        story_location=chat_obj.story_location,
        story_time=chat_obj.story_time,
        state_snapshot=_routing_snapshot(scene_snapshot),
        recent_messages=recent_msgs,
        last_speaker=last_speaker,
        has_secondary_character=bool(secondary_chars),
        allow_narration=bool(chat_obj.allow_narration),
        primary_character_slug=primary_slug,
        model_scopes=model_scopes,
        chat_id=chat_id,
        turn=current_turns,
    )
    if not _require_current_origin(ctx):
        return None

    # Resolve agent and selected sub-variant.
    #
    # The scopes narrow which variants are eligible: a variant written for a
    # model this agent will not answer with is not a candidate.
    resolved_agent = resolve_agent(
        session,
        target_speaker,
        variant_slug=triage_decision.selected_variant,
        model_scopes=model_scopes.get(target_speaker),
    )

    # Routing only, same rule as triage: the chain's pacing read and the
    # fate roll are telemetry now, never actor instructions. What remains in
    # the scene-direction line is the routing itself (which agent speaks) and
    # any custom directives, which are user-authored agent instructions, not
    # Laya's judgment.
    directives: list[str] = []
    for cd in triage_decision.custom_directives:
        if cd.get("directive"):
            directives.append(cd["directive"])
    directive_str = " | ".join(directives)

    followup_job = None
    if target_speaker == "narrator" and getattr(chat_obj, "allow_narration", True):
        # The narrator speaks in its own voice, so a variant REPLACES the base
        # prompt. It is rendered, because a user-authored variant can contain
        # the same `{{char}}` macros the character variants use.
        if resolved_agent is not None and resolved_agent.prompt_template:
            narrator_prompt = render_agent_template(
                resolved_agent.prompt_template,
                character_name=char_obj.name if char_obj else "Character",
                user_name=chat_obj.persona_name or "User",
                story_location=chat_obj.story_location or "",
                story_time=chat_obj.story_time or "",
            )
        else:
            narrator_prompt = (get_system_prompt_blocks() or {}).get("narrator") or NARRATOR_SYSTEM_PROMPT
        narrator_history = await _visible_history(
            session,
            chat_obj,
            branch_id=branch_id,
            viewer="persona",
            limit=history_row_limit(context_budget),
            origin=ctx.get("play_origin"),
        )
        if not _require_current_origin(ctx):
            return None
        system_prompt, context, _sections = await asyncio.to_thread(
            build_context,
            session,
            "chat",
            chat_obj,
            narrator_history,
            character_id=None,
            viewer="persona",
        )
        if not _require_current_origin(ctx):
            return None
        instruction_content = (
            f"[Scene Direction] {directive_str}: describe the scene consequences, environment, or passage of time."
            if directive_str
            else "[Scene Direction] Describe the scene consequences, environment, or passage of time."
        )
        workflow, metadata = build_chat_llm_workflow(
            messages=[
                {"role": "system", "content": narrator_prompt},
                *context,
                {"role": "user", "content": instruction_content},
            ],
            chat_id=chat_id,
            character_id=None,
            # The character card is the first system message in `messages`.
            model=_chat_model("narrator", chat_obj, session),
            samplers={**sampler_overrides(chat_obj), **(resolved_agent.sampler_overrides() if resolved_agent else {})},
            session=session,
            pin_provider_id=chat_obj.llm_provider_id,
            pin_fallbacks=chat_obj.llm_fallback_targets,
            type_="narrator",
            source="narrator",
            extra_metadata={
                "autonomous_turn_count": next_turn,
                "max_autonomous_turns": max_turns,
                "branch_id": branch_id,
                **_origin_metadata(ctx),
                "selected_variant": triage_decision.selected_variant,
                image_counter_key: images_spent,
            },
        )
        followup_job = await _enqueue_pipeline_workflow(ctx, job_service, workflow, metadata)
        if followup_job is None:
            return None
        logger.info(
            "laya_conductor_narrator_chained",
            chat_id=chat_id,
            job_id=followup_job.id,
            turn=next_turn,
            variant=triage_decision.selected_variant,
        )
    elif target_speaker == "secondary_character" and secondary_chars:
        secondary_char = secondary_chars[0]
        secondary_id = secondary_char.id
        # The variant Laya selected is an OVERLAY on the secondary's card, the
        # same way it is on the primary's.
        #
        # This branch used to drop it entirely: no `agent_variant_prompt`, no
        # `resolved_agent.sampler_overrides()` and no `selected_variant` in the
        # metadata. The `narrator` and `character` branches did all three, so
        # in a group chat the secondary spoke with the base card every single
        # time, however Laya had routed the turn.
        variant_overlay = None
        if resolved_agent is not None and resolved_agent.prompt_template:
            variant_overlay = render_agent_template(
                resolved_agent.prompt_template,
                character_name=(
                    secondary_char.name if secondary_char else (char_obj.name if char_obj else "Character")
                ),
                user_name=chat_obj.persona_name or "User",
                story_location=chat_obj.story_location or "",
                story_time=chat_obj.story_time or "",
            )
        build_kwargs: dict[str, Any] = {"active_character_id": secondary_id}
        if variant_overlay:
            build_kwargs["agent_variant_prompt"] = variant_overlay
        secondary_history = await _visible_history(
            session,
            chat_obj,
            branch_id=branch_id,
            viewer=f"character:{secondary_id}",
            limit=history_row_limit(context_budget),
            origin=ctx.get("play_origin"),
        )
        if not _require_current_origin(ctx):
            return None
        build_kwargs.update(character_id=secondary_id, viewer=f"character:{secondary_id}")
        system_prompt, context, _sections = await asyncio.to_thread(
            build_context,
            session,
            "chat",
            chat_obj,
            secondary_history,
            **build_kwargs,
        )
        if not _require_current_origin(ctx):
            return None
        instruction_content = (
            f"[Scene Direction] {directive_str}: react to the situation."
            if directive_str
            else "[Scene Direction] React to the situation."
        )
        workflow, metadata = build_chat_llm_workflow(
            messages=[
                *context,
                {"role": "user", "content": instruction_content},
            ],
            chat_id=chat_id,
            character_id=secondary_id,
            # The character card is the first system message in `messages`.
            model=_chat_model("chat_reply", chat_obj, session),
            session=session,
            pin_provider_id=chat_obj.llm_provider_id,
            pin_fallbacks=chat_obj.llm_fallback_targets,
            samplers={**sampler_overrides(chat_obj), **(resolved_agent.sampler_overrides() if resolved_agent else {})},
            type_="chat_reply",
            source="character",
            extra_metadata={
                "autonomous_turn_count": next_turn,
                "max_autonomous_turns": max_turns,
                "branch_id": branch_id,
                **_origin_metadata(ctx),
                "selected_variant": triage_decision.selected_variant,
                image_counter_key: images_spent,
            },
        )
        followup_job = await _enqueue_pipeline_workflow(ctx, job_service, workflow, metadata)
        if followup_job is None:
            return None
        logger.info(
            "laya_conductor_secondary_char_chained",
            chat_id=chat_id,
            secondary_id=secondary_id,
            job_id=followup_job.id,
            turn=next_turn,
            variant=triage_decision.selected_variant,
        )
    elif target_speaker == "character" and primary_char is not None:
        # The character agent speaks as the character card, so its variant is
        # an OVERLAY on that card. It used to be passed as `system_prompt=`,
        # which lands in `workflow["character_system_prompt"]` — a key no
        # engine reads. The card reaches the model inside `context[0]`, and
        # the overlay has to go there too.
        variant_overlay = None
        if resolved_agent is not None and resolved_agent.prompt_template:
            variant_overlay = render_agent_template(
                resolved_agent.prompt_template,
                character_name=primary_char.name,
                user_name=chat_obj.persona_name or "User",
                story_location=chat_obj.story_location or "",
                story_time=chat_obj.story_time or "",
            )
        build_kwargs = {"agent_variant_prompt": variant_overlay} if variant_overlay else {}
        character_history = await _visible_history(
            session,
            chat_obj,
            branch_id=branch_id,
            viewer=f"character:{primary_char.id}",
            limit=history_row_limit(context_budget),
            origin=ctx.get("play_origin"),
        )
        if not _require_current_origin(ctx):
            return None
        build_kwargs.update(
            active_character_id=primary_char.id,
            character_id=primary_char.id,
            viewer=f"character:{primary_char.id}",
        )
        system_prompt, context, _sections = await asyncio.to_thread(
            build_context,
            session,
            "chat",
            chat_obj,
            character_history,
            **build_kwargs,
        )
        if not _require_current_origin(ctx):
            return None
        instruction_content = (
            f"[Scene Direction] {directive_str}: continue the scene as {primary_char.name}."
            if directive_str
            else f"[Scene Direction] Continue the scene as {primary_char.name}."
        )
        workflow, metadata = build_chat_llm_workflow(
            messages=[
                *context,
                {"role": "user", "content": instruction_content},
            ],
            chat_id=chat_id,
            character_id=primary_char.id,
            # The character card is the first system message in `messages`.
            model=_chat_model("chat_reply", chat_obj, session),
            session=session,
            pin_provider_id=chat_obj.llm_provider_id,
            pin_fallbacks=chat_obj.llm_fallback_targets,
            samplers={**sampler_overrides(chat_obj), **(resolved_agent.sampler_overrides() if resolved_agent else {})},
            type_="chat_reply",
            source="character",
            extra_metadata={
                "autonomous_turn_count": next_turn,
                "max_autonomous_turns": max_turns,
                "branch_id": branch_id,
                **_origin_metadata(ctx),
                "selected_variant": triage_decision.selected_variant,
                image_counter_key: images_spent,
            },
        )
        followup_job = await _enqueue_pipeline_workflow(ctx, job_service, workflow, metadata)
        if followup_job is None:
            return None
        logger.info(
            "laya_conductor_character_chained",
            chat_id=chat_id,
            job_id=followup_job.id,
            turn=next_turn,
            variant=triage_decision.selected_variant,
        )
    elif resolved_agent:
        custom_agent = resolved_agent.profile
        char_name = primary_char.name if primary_char else "Character"
        u_name = chat_obj.persona_name or "User"
        rendered_prompt = render_agent_template(
            resolved_agent.prompt_template,
            character_name=char_name,
            user_name=u_name,
            story_location=chat_obj.story_location or "",
            story_time=chat_obj.story_time or "",
        )
        custom_history = await _visible_history(
            session,
            chat_obj,
            branch_id=branch_id,
            viewer="persona",
            limit=history_row_limit(context_budget),
            origin=ctx.get("play_origin"),
        )
        if not _require_current_origin(ctx):
            return None
        system_prompt, context, _sections = await asyncio.to_thread(
            build_context,
            session,
            "chat",
            chat_obj,
            custom_history,
            character_id=None,
            viewer="persona",
        )
        if not _require_current_origin(ctx):
            return None
        instruction_content = (
            f"[Agent Directive: {custom_agent.name}] {directive_str}: Continue the scene according to your persona and expertise."
            if directive_str
            else f"[Agent Directive: {custom_agent.name}] Continue the scene according to your persona and expertise."
        )
        workflow, metadata = build_chat_llm_workflow(
            messages=[
                {"role": "system", "content": rendered_prompt},
                *context,
                {"role": "user", "content": instruction_content},
            ],
            chat_id=chat_id,
            character_id=None,
            # The character card is the first system message in `messages`.
            model=_chat_model(
                custom_agent.model_target or "chat_reply",
                chat_obj,
                session,
                override=custom_agent.model_override,
            ),
            session=session,
            pin_provider_id=chat_obj.llm_provider_id,
            pin_fallbacks=chat_obj.llm_fallback_targets,
            samplers={**sampler_overrides(chat_obj), **resolved_agent.sampler_overrides()},
            type_="chat_reply",
            source="custom_agent",
            extra_metadata={
                "autonomous_turn_count": next_turn,
                "max_autonomous_turns": max_turns,
                "branch_id": branch_id,
                **_origin_metadata(ctx),
                "agent_slug": target_speaker,
                "selected_variant": triage_decision.selected_variant,
                image_counter_key: images_spent,
            },
        )
        followup_job = await _enqueue_pipeline_workflow(ctx, job_service, workflow, metadata)
        if followup_job is None:
            return None
        logger.info(
            "laya_conductor_custom_agent_chained",
            chat_id=chat_id,
            agent=target_speaker,
            job_id=followup_job.id,
            turn=next_turn,
            variant=triage_decision.selected_variant,
        )

    return followup_job.id if followup_job is not None else None


# Scene-boundary signals that merit an automatic post-turn atmospheric Narrator beat.
_NARRATOR_TRANSITION_GATES: frozenset[str] = frozenset(
    {"gate_location_or_scene", "gate_world_clock", "gate_weather_environment"}
)
_NARRATOR_TRANSITION_FIELDS: frozenset[str] = frozenset({"story_location", "story_time", "weather"})
NARRATOR_COOLDOWN_MESSAGES: int = 3


def should_trigger_scene_transition_narrator(
    *,
    allow_narration: bool,
    triggered_gates: list[str] | None,
    applied_fields: list[str] | None,
    recent_messages: list[Any],
) -> bool:
    """Decide whether a decoupled post-turn atmospheric Narrator beat should fire.

    Independent of `max_autonomous_turns`: fires at most once after a real
    scene boundary (location change, time/phase shift, or weather shift) with
    a 3-message cooldown so it never spams dialogue turns.
    """
    if not allow_narration:
        return False
    gates_hit = set(triggered_gates or []) & _NARRATOR_TRANSITION_GATES
    fields_hit = set(applied_fields or []) & _NARRATOR_TRANSITION_FIELDS
    if not gates_hit and not fields_hit:
        return False

    # Enforce 3-message cooldown across recent non-world_state messages
    meaningful = []
    for m in recent_messages:
        meta = (m.get("message_metadata") if isinstance(m, dict) else getattr(m, "message_metadata", None)) or {}
        if meta.get("source") == "world_state":
            continue
        meaningful.append(m)
    for m in meaningful[-NARRATOR_COOLDOWN_MESSAGES:]:
        kind = m.get("kind") if isinstance(m, dict) else getattr(m, "kind", None)
        kind_val = getattr(kind, "value", kind)
        meta = (m.get("message_metadata") if isinstance(m, dict) else getattr(m, "message_metadata", None)) or {}
        if kind_val == "narrator" or meta.get("source") == "narrator":
            return False
    return True


async def maybe_enqueue_scene_transition_narrator(
    session,
    *,
    job_service,
    chat_id: str,
    character_id: str | None = None,
    triggered_gates: list[str] | None = None,
    applied_summary: dict[str, Any] | None = None,
    branch_id: str | None = None,
    commit_id: str | None = None,
    play_origin: dict[str, Any] | None = None,
    elapsed_ticks: int | None = None,
    is_cutaway: bool = False,
) -> str | None:
    """Enqueue a non-blocking 2-3 sentence atmospheric Narrator beat on scene transitions."""
    from config import get_system_prompt_blocks
    from core.entities import Chat
    from services.context_builder import build_context
    from services.llm_workflow import build_chat_llm_workflow, sampler_overrides
    from services.orchestrator_service import NARRATOR_SYSTEM_PROMPT

    if is_cutaway or not _origin_is_current(session, play_origin):
        return None
    chat_obj = session.get(Chat, chat_id)
    if not chat_obj or not getattr(chat_obj, "allow_narration", True):
        return None

    if isinstance(play_origin, dict):
        branch_id = play_origin.get("branch_id")
    recent_objs = await _visible_history(
        session,
        chat_obj,
        branch_id=branch_id,
        viewer="persona",
        limit=12,
        origin=play_origin,
    )
    if not _origin_is_current(session, play_origin):
        return None
    applied_fields = (applied_summary or {}).get("applied_fields") if isinstance(applied_summary, dict) else []

    if not should_trigger_scene_transition_narrator(
        allow_narration=bool(getattr(chat_obj, "allow_narration", True)),
        triggered_gates=triggered_gates,
        applied_fields=applied_fields,
        recent_messages=recent_objs,
    ):
        return None

    narrator_prompt = (get_system_prompt_blocks() or {}).get("narrator") or NARRATOR_SYSTEM_PROMPT
    _sys, context, _sections = await asyncio.to_thread(
        build_context,
        session,
        "chat",
        chat_obj,
        recent_objs[-6:],
        character_id=None,
        viewer="persona",
    )
    if not _origin_is_current(session, play_origin):
        return None

    snap = chat_obj.state_snapshot if isinstance(chat_obj.state_snapshot, dict) else {}
    wc = snap.get("world_clock") if isinstance(snap.get("world_clock"), dict) else {}
    loc_label = wc.get("location") or chat_obj.story_location or "the current scene"
    phase_label = wc.get("time_of_day") or chat_obj.story_time or ""
    weather_label = snap.get("weather") or ""
    transition_hint = (
        f"[Scene Transition Beat] Location: {loc_label}"
        + (f" | Time: {phase_label}" if phase_label else "")
        + (f" | Weather: {weather_label}" if weather_label else "")
        + ". Write strictly 2–3 vivid, concrete atmospheric sentences capturing the shift in place, light, weather, or time. "
        "Do NOT speak as any character or repeat their dialogue."
    )

    workflow, metadata = build_chat_llm_workflow(
        messages=[
            {"role": "system", "content": narrator_prompt},
            *context,
            {"role": "user", "content": transition_hint},
        ],
        chat_id=chat_id,
        character_id=None,
        model=_chat_model("narrator", chat_obj, session),
        samplers=sampler_overrides(chat_obj),
        session=session,
        pin_provider_id=chat_obj.llm_provider_id,
        pin_fallbacks=chat_obj.llm_fallback_targets,
        type_="narrator",
        source="narrator",
        extra_metadata={
            "background": True,
            "scene_transition_narrator": True,
            "max_autonomous_turns": 0,
            "branch_id": branch_id,
            **_origin_metadata(
                {
                    "commit_id": commit_id,
                    "play_origin": play_origin,
                    "elapsed_ticks": elapsed_ticks,
                    "is_cutaway": is_cutaway,
                }
            ),
        },
    )
    narrator_ctx = {
        "session": session,
        "commit_id": commit_id,
        "play_origin": play_origin,
        "elapsed_ticks": elapsed_ticks,
        "is_cutaway": is_cutaway,
    }
    job = await _enqueue_pipeline_workflow(narrator_ctx, job_service, workflow, metadata)
    if job is None:
        return None
    logger.info(
        "scene_transition_narrator_enqueued",
        chat_id=chat_id,
        job_id=job.id,
        location=loc_label,
        triggered_gates=list(triggered_gates or []),
    )
    return job.id
