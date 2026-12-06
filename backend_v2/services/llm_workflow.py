from typing import Any

from core.pipeline_limits import MAX_ACT_OUTPUT_TOKENS

# Per-entity LLM sampling override keys (Chat/Story columns; None = inherit global).
SAMPLER_KEYS = (
    "temperature",
    "top_p",
    "max_output_tokens",
    "frequency_penalty",
    "presence_penalty",
)


def sampler_overrides(entity) -> dict[str, Any]:
    """Extract non-None sampling overrides from a Chat/Story entity."""
    return {key: getattr(entity, key) for key in SAMPLER_KEYS if getattr(entity, key, None) is not None}


def build_llm_workflow(
    *,
    messages: list[dict[str, Any]],
    type_: str,
    chat_id: str | None = None,
    story_id: str | None = None,
    chapter_id: str | None = None,
    character_id: str | None = None,
    model: str | None = None,
    workspace: str = "chat",
    source: str | None = None,
    parent_job_id: str | None = None,
    samplers: dict[str, Any] | None = None,
    default_max_output_tokens: int | None = None,
    response_format: dict[str, Any] | None = None,
    extra_metadata: dict[str, Any] | None = None,
    background: bool = False,
    session: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build a standardized LLM job workflow + metadata pair.

    There is deliberately no `character_system_prompt` parameter. There used
    to be one, and it wrote `workflow["character_system_prompt"]` — a key
    that **no engine reads**. The LLM engines only ever read
    `workflow["messages"]` (`services/engines/llm_engine.py`), and the
    character card is already the first system message in `messages`, because
    `context_builder.build_chat_context_with_sections` puts it there.

    So the key was a duplicate of something already being sent, and it was
    the place the chain path put the character agent's variant template —
    which is why that variant was silently lost on every autonomous turn
    while the code looked like it was passing it. The parameter is gone
    rather than left as a no-op, so the next person cannot make the same
    mistake.

    Returns:
        (workflow, metadata)
    """
    workflow: dict[str, Any] = {
        "messages": messages,
        "type": type_,
        "model": model,
    }

    # A background job is rendered differently, or not at all. The frontend's
    # streaming reducer keys on `chat_id` and shows a reply bubble for anything
    # that carries one, so a background job that reuses the chat id — memory
    # extraction does — has to be marked, or it appears as a second phantom
    # "X is thinking…" under the reply it was derived from.
    if background:
        workflow["background"] = True

    # The ROLE's sampler is the base; a caller's samplers win on top.
    #
    # This is what makes two roles on one shared model behave differently. An
    # rp finetune asked for extraction at temperature 1.0 produces a different
    # memory set every run, so `util` is deliberately cold while `rp` is not —
    # and when both roles resolve to the SAME weights, this is the only thing
    # separating a prose reply from an extraction.
    #
    # The registry's per-model samplers were never applied at all before this —
    # nothing read them in production — so the guard against Artemis's
    # reasoning eating `max_tokens` before any prose was inert, and the empty
    # reply it was written to prevent was avoided only by the accident of no
    # limit being sent at all.
    try:
        from services.llm_router import get_router

        role_sampler = get_router().registry.role_sampler(get_router().role_for_kind(type_))
    except Exception:
        role_sampler = {}
    if role_sampler:
        workflow.update(role_sampler)
        if "max_tokens" in role_sampler and "max_output_tokens" not in role_sampler:
            workflow["max_output_tokens"] = role_sampler["max_tokens"]

    # The Act stage's cap is a DEFAULT, not an override: an explicit chat/story
    # sampler still wins below. Before this, the manifest advertised 1200 while
    # this builder silently sent the role sampler's 2048.
    if default_max_output_tokens is None and type_ in ("chat_reply", "narrator"):
        default_max_output_tokens = MAX_ACT_OUTPUT_TOKENS
    if default_max_output_tokens is not None:
        workflow["max_output_tokens"] = default_max_output_tokens

    # The ordered chain this job may advance through on a retryable failure.
    # `provider_client` walks it inside one dispatch; the provider fallback in
    # `job_runner` still walks providers.
    #
    # With a session, the chain comes from the single resolver
    # (`resolve_fallback_chain`): its head IS the resolved primary model, so
    # it is stamped as `workflow["model"]` when the caller passed no concrete
    # model — submission is the one place resolution happens, and dispatch
    # (`provider_client`) and the engines consume the stamp verbatim. Without
    # a session (tests, scripts) the router-only chain below preserves the
    # previous behaviour exactly.
    _pinned = model not in (None, "", "default", "rp", "util", "same_as_rp", "same")
    try:
        if session is not None:
            from services.llm_config import resolve_fallback_chain, resolve_llm_target

            chain_ids = resolve_fallback_chain(type_, session=session, override=model if _pinned else None)
            if chain_ids:
                workflow["_llm_fallback_models"] = chain_ids
                if not _pinned:
                    workflow["model"] = chain_ids[0]
            # Stamp the control-plane target so submission/dispatch consume
            # the same (provider, model) pair the resolver decided.
            _target_meta: dict[str, Any] = {}
            try:
                _target = resolve_llm_target(type_, session, override=model if _pinned else None)
                workflow["role"] = _target.role
                _target_meta["llm_model"] = _target.model_id
                _target_meta["llm_role"] = _target.role
                _target_meta["llm_target_source"] = _target.source
                if _target.provider_id:
                    _target_meta["preferred_provider_id"] = _target.provider_id
            except Exception:
                try:
                    from services.llm_router import get_router

                    workflow["role"] = get_router().role_for_kind(type_)
                except Exception:
                    pass
        else:
            from services.llm_router import get_router

            chain = get_router().models_for_kind(type_)
            if chain:
                ids = [m.id for m in chain[:8]]
                # If the caller named a concrete model already in the chain, rotate
                # the chain to start there so the pin is honoured but fallback still works.
                # A genuine per-chat pin (chat/story.llm_model) is passed by the caller as
                # `model`; it collapses the chain to that single model.
                if _pinned and model in ids:
                    idx = ids.index(model)
                    workflow["_llm_fallback_models"] = ids[idx:] + ids[:idx]
                elif not _pinned and ids:
                    workflow["_llm_fallback_models"] = ids
                elif _pinned:
                    workflow["_llm_fallback_models"] = [model]
    except Exception:
        pass
    if samplers:
        workflow.update(samplers)
    if response_format is not None:
        workflow["response_format"] = response_format
    if chat_id is not None:
        workflow["chat_id"] = chat_id
    if story_id is not None:
        workflow["story_id"] = story_id
    if chapter_id is not None:
        workflow["chapter_id"] = chapter_id

    metadata: dict[str, Any] = {
        "chat_id": chat_id,
        "character_id": character_id,
        "workspace": workspace,
        "type": type_,
        # Lower number = earlier claim. Interactive is 0; background is 10.
        # The Postgres claim query orders ascending by this so a chat reply
        # does not sit behind memory extraction or a batch story job.
        "queue_priority": 10 if background else 0,
    }
    if story_id is not None:
        metadata["story_id"] = story_id
    if chapter_id is not None:
        metadata["chapter_id"] = chapter_id
    if source is not None:
        metadata["source"] = source
    if parent_job_id is not None:
        metadata["parent_job_id"] = parent_job_id
    if extra_metadata:
        metadata.update(extra_metadata)
    if background:
        metadata["background"] = True
    if "_target_meta" in locals():
        metadata.update(_target_meta)

    return workflow, metadata


def build_chat_llm_workflow(
    messages: list[dict[str, Any]],
    *,
    chat_id: str,
    character_id: str | None = None,
    model: str | None = None,
    type_: str = "chat_reply",
    workspace: str = "chat",
    source: str | None = None,
    samplers: dict[str, Any] | None = None,
    response_format: dict[str, Any] | None = None,
    extra_metadata: dict[str, Any] | None = None,
    session: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build an LLM workflow for a chat reply with pre-filled common metadata.

    Pre-fills chat_id, character_id, workspace, and type so callers don't have
    to repeat them on every route.

    The character card is the first message in `messages` — put it there by
    `context_builder.build_context`, which is the single place the prompt is
    assembled. There is no separate "system prompt" argument, because a
    separate argument is a second source of truth for the same text, and the
    last one written was the one nothing read.
    """
    metadata: dict[str, Any] = {
        "chat_id": chat_id,
        "character_id": character_id,
        "workspace": workspace,
        "type": type_,
    }
    if source is not None:
        metadata["source"] = source
    if extra_metadata:
        metadata.update(extra_metadata)

    return build_llm_workflow(
        messages=messages,
        type_=type_,
        chat_id=chat_id,
        character_id=character_id,
        model=model,
        workspace=workspace,
        source=source,
        samplers=samplers,
        response_format=response_format,
        extra_metadata=metadata,
        session=session,
    )
