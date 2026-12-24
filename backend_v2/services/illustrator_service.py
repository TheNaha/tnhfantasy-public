"""Illustrator Service — crafts ComfyUI generation prompts and dispatches image jobs."""

from __future__ import annotations

from typing import Any, Optional

from sqlmodel import Session, select

from core.entities import Character, Chat, Message
from infrastructure.logging import get_logger
from infrastructure.repositories.message_repo import resolve_effective_branch, thread_scope
from services.model_availability_service import ModelAvailabilityService

logger = get_logger("illustrator_service")

FALLBACK_ILLUSTRATOR_PROMPT = (
    "You are a visual director translating a scene beat into an image prompt. Choose the single most depictable moment. "
    "Compose in order: subjects (appearance, attire, distinguishing features), action and pose mid-gesture, setting with time of day and weather, light and camera, medium and mood. "
    "Write renderable descriptions (a woman in her forties, grey-streaked braid, oilskin coat, holding a lantern up against fog), not quality-word stuffing. Output ONLY the prompt text."
)

_RECENT_SCENE_MESSAGES = 6

# The instruction the Illustrator is given when it may author the scene's
# generation PARAMETERS and not just its prompt.
#
# The vocabulary is closed on purpose. The model picks the axes; the backend
# renders the graph, validates the numbers and resolves the model names. See
# `core/scene_graph.py` for why a raw graph is not something to accept from
# an LLM.
SCENE_GRAPH_INSTRUCTION = """Choose the image prompt AND the generation parameters for this scene.

Respond with ONE JSON object and nothing else. No prose, no markdown fences.

{
  "prompt": "comma-separated visual tags describing the scene",
  "negative_prompt": "comma-separated tags to avoid",
  "composition": {"width": 832, "height": 1216, "batch_size": 1},
  "sampler": {"name": "euler", "scheduler": "normal", "steps": 24, "cfg": 7.0, "denoise": 1.0, "seed": 0},
  "lora": {"name": "<one of the available LoRAs, or omit this field>", "strength": 0.8},
  "hires_fix": {"enabled": false, "upscaler": "latent", "scale_by": 1.5, "steps": 10, "denoise": 0.3},
  "controlnet": {"name": "<one of the available ControlNets, or omit this field>", "strength": 0.6},
  "ipadapter": {"name": "<one of the available IPAdapters, or omit this field>", "weight": 0.4},
  "detailer": {"enabled": false, "model": "<one of the available detailer models, or omit this field>", "steps": 20, "denoise": 0.4}
}

Rules:
- Omit a field entirely rather than inventing a value for it.
- `width` and `height` must be multiples of 8.
- `seed` of 0 means "pick one".
- Only use the model names listed below. A name that is not listed will be
  dropped, so inventing one wastes the setting.
"""

SCENE_GRAPH_MODEL_DIRECTORIES = {
    "LoRAs": "loras",
    "ControlNets": "controlnet",
    "IPAdapters": "ipadapter",
    "Detailer models": "unet",
}


def _illustration_context(
    chat: Chat,
    character: Character | None,
    *,
    recent_messages: list[Message] | None = None,
    viewer: str = "persona",
    catalog: dict | None = None,
    state_snapshot: dict | None = None,
    public_cast: list[dict[str, Any]] | None = None,
    speaker_names: dict[str, str] | None = None,
    cutaway_character_ids: list[str] | None = None,
    cutaway_location_id: str | None = None,
) -> str:
    from services.context_builder import _context_snapshot, _visible_prompt_messages

    catalog = catalog if isinstance(catalog, dict) else {}
    snapshot = (
        state_snapshot
        if isinstance(state_snapshot, dict)
        else _context_snapshot(
            None,
            getattr(chat, "state_snapshot", None),
            viewer=viewer,
            catalog=catalog,
            world_id=getattr(chat, "world_id", None),
            timeline_id=getattr(chat, "timeline_id", None),
            cutaway_character_ids=cutaway_character_ids,
            cutaway_location_id=cutaway_location_id,
        )
    )
    recent_messages = _visible_prompt_messages(
        recent_messages,
        viewer=viewer,
        cutaway_character_ids=cutaway_character_ids,
    )
    lines: list[str] = ["Current scene facts:"]

    if character:
        lines.append(f"- Character: {getattr(character, 'name', None) or 'Character'}")
        appearance = getattr(character, "summary", None) or getattr(character, "description", None)
        if appearance:
            description = " ".join(str(appearance).split())
            lines.append(f"- Appearance: {description[:600]}")
        visual_tags = getattr(character, "visual_tags", None) or []
        if visual_tags:
            lines.append(f"- Visual tags: {', '.join(str(tag) for tag in visual_tags[:20])}")

    for row in (public_cast or [])[:8]:
        if not isinstance(row, dict) or not row.get("name"):
            continue
        details = " ".join(str(row.get("summary") or row.get("description") or "").split())
        if details:
            lines.append(f"- Present: {row['name']} — {details[:400]}")
        else:
            lines.append(f"- Present: {row['name']}")
        tags = row.get("visual_tags") or []
        if tags:
            lines.append(f"  Visual tags: {', '.join(str(tag) for tag in tags[:20])}")

    if snapshot.get("character_outfit"):
        lines.append(f"- Outfit: {snapshot['character_outfit']}")
    expression = snapshot.get("character_expression")
    if expression:
        lines.append(f"- Expression: {expression}")
    clock = snapshot.get("world_clock") if isinstance(snapshot.get("world_clock"), dict) else {}
    location = None
    if cutaway_location_id:
        location = (catalog.get("locations") or {}).get(cutaway_location_id)
    if location is not None:
        location_label = getattr(location, "name", None)
    elif getattr(chat, "timeline_id", None):
        location_label = clock.get("location")
    else:
        location_label = getattr(chat, "story_location", None)
    if location_label:
        lines.append(f"- Location: {location_label}")
    story_time = clock.get("time_of_day") or getattr(chat, "story_time", None)
    if story_time:
        lines.append(f"- Time: {story_time}")
    weather = snapshot.get("weather")
    if weather:
        lines.append(f"- Weather / atmosphere: {weather}")

    scene_lines = []
    for message in recent_messages or []:
        content = " ".join((getattr(message, "content", None) or "").split())
        if not content:
            continue
        role = getattr(getattr(message, "role", None), "value", getattr(message, "role", None))
        kind = getattr(getattr(message, "kind", None), "value", getattr(message, "kind", None))
        if role == "user":
            speaker = "User" if cutaway_character_ids is not None else getattr(chat, "persona_name", None) or "User"
        elif role == "system" or role == "story" or kind in ("narrator", "prose"):
            speaker = "Narrator"
        else:
            speaker_id = getattr(message, "character_id", None)
            speaker = (speaker_names or {}).get(speaker_id) if speaker_id else None
            if not speaker:
                speaker = getattr(character, "name", None) if character else "Character"
        scene_lines.append(f"{speaker}: {content[:500]}")
    if scene_lines:
        lines.append("")
        lines.append("Recent scene:")
        lines.extend(scene_lines)
    if cutaway_character_ids is not None:
        lines.append("")
        lines.append(
            "Meanwhile scene: keep this separate from the persona's location and inventory; use only the listed "
            "participants' shared knowledge and do not treat this passage as witnessed by the persona."
        )

    lines.append("")
    lines.append("Write the image prompt now. Respond with the prompt text only (comma-separated Danbooru tags).")
    return "\n".join(lines)


def _scene_graph_context(
    chat: Chat,
    character: Character | None,
    *,
    recent_messages: list[Message] | None = None,
    available_models: dict[str, list[str]] | None = None,
    viewer: str = "persona",
    catalog: dict | None = None,
    state_snapshot: dict | None = None,
    public_cast: list[dict[str, Any]] | None = None,
    speaker_names: dict[str, str] | None = None,
    cutaway_character_ids: list[str] | None = None,
    cutaway_location_id: str | None = None,
) -> str:
    """The scene facts plus the model names, for the scene-graph mode.

    The model names are listed because a name the LLM invents is a name the
    backend has to drop: the spec is rendered with the model it names, and a
    model that is not installed fails the job's availability check at
    dispatch — after it was billed.
    """
    base = _illustration_context(
        chat,
        character,
        recent_messages=recent_messages,
        viewer=viewer,
        catalog=catalog,
        state_snapshot=state_snapshot,
        public_cast=public_cast,
        speaker_names=speaker_names,
        cutaway_character_ids=cutaway_character_ids,
        cutaway_location_id=cutaway_location_id,
    )
    # The prompt-text instruction at the end of the context is wrong for this
    # mode; the scene-graph instruction replaces it.
    marker = "Write the image prompt now."
    head = base.split(marker)[0].rstrip() if marker in base else base

    lines = [head, ""]
    for label, names in (available_models or {}).items():
        if not names:
            continue
        shown = names[:25]
        suffix = f" (+{len(names) - len(shown)} more)" if len(names) > len(shown) else ""
        lines.append(f"Available {label}: {', '.join(shown)}{suffix}")
    lines.append("")
    lines.append(SCENE_GRAPH_INSTRUCTION)
    return "\n".join(lines)


def _available_scene_models(session: Session) -> dict[str, list[str]]:
    """The model names the Illustrator may use, grouped by kind."""
    service = ModelAvailabilityService(session)
    out: dict[str, list[str]] = {}
    for label, directory in SCENE_GRAPH_MODEL_DIRECTORIES.items():
        try:
            out[label] = list(service.get_available_models(directory))
        except Exception as exc:
            # Warning, not debug: the prompt then lists no models for this kind
            # and the model picks a checkpoint unconstrained, which looks like a
            # creative choice rather than a failed query.
            logger.warning("illustrator_model_list_failed", directory=directory, error=str(exc))
            out[label] = []
    return out


def _load_session_messages(
    session: Session,
    chat_id: str,
    limit: int = _RECENT_SCENE_MESSAGES,
    branch_id: Optional[str] = None,
    *,
    viewer: str = "persona",
    cutaway_character_ids: list[str] | None = None,
) -> list[Message]:
    """Read the active, bounded, audience-visible history for an illustration."""
    from services.context_builder import _visible_prompt_messages

    chat = session.get(Chat, chat_id)
    if chat is None:
        return []
    if getattr(chat, "timeline_id", None):
        from services.chat_utils import history_at_head

        try:
            rows = history_at_head(
                session,
                chat,
                branch_id=branch_id if branch_id is not None else chat.active_branch_id,
                viewer=(f"character:{cutaway_character_ids[0]}" if cutaway_character_ids else "persona")
                if cutaway_character_ids is not None
                else viewer,
                limit=limit,
            )
        except Exception as exc:
            logger.warning("illustrator_active_history_failed chat_id=%s error=%s", chat_id, exc)
            return []
    else:
        thread = thread_scope(resolve_effective_branch(session, chat_id, branch_id))
        newest = list(
            session.exec(
                select(Message)
                .where(Message.chat_id == chat_id, thread)
                .order_by(Message.created_at.desc())
                .limit(limit)
            ).all()
        )
        newest.reverse()
        rows = newest
    return _visible_prompt_messages(rows, viewer=viewer, cutaway_character_ids=cutaway_character_ids)


async def enqueue_scene_illustration_job(
    session: Session,
    *,
    job_service: Any,
    chat_id: str,
    character_id: Optional[str] = None,
    branch_id: Optional[str] = None,
    source_job_id: Optional[str] = None,
    scene_graph: Optional[bool] = None,
    viewer: str | None = None,
    cutaway_character_ids: list[str] | None = None,
    cutaway_location_id: str | None = None,
) -> Optional[str]:
    """Queue the illustrator agent's LLM job, which chains into an image job.

    The agent profile (and its active prompt variant) decides the prompt, the
    camera and the expression; Laya only decides *that* an image is warranted. The
    job is marked `source: scene_prompt` and `background: true` so
    `job_processing` chains its returned prompt text into an image without
    rendering a reply bubble. The Illustrator never calls tools.

    With `scene_graph` on, the job is marked `source: scene_graph` instead and
    the agent is asked for a scene-graph SPEC rather than prompt text, so it
    may also choose the generation parameters. The default is the chat's own
    `scene_graph_enabled` flag, which is off unless the user turns it on.
    """
    chat = session.get(Chat, chat_id)
    if not chat:
        return None

    from services.owner_moments import resolved_owner

    chat = resolved_owner(session, chat)
    use_scene_graph = bool(chat.scene_graph_enabled) if scene_graph is None else bool(scene_graph)

    from services.context_builder import _context_copy_character, _context_snapshot, chat_context_kwargs

    scope_options = {
        "viewer": viewer or "persona",
        "cutaway_character_ids": cutaway_character_ids,
        "cutaway_location_id": cutaway_location_id,
    }
    if character_id is not None and cutaway_character_ids is None:
        scope_options["active_character_id"] = character_id
    scope_kwargs = chat_context_kwargs(chat, session=session, **scope_options)
    viewer = scope_kwargs.get("viewer") or "persona"
    catalog = scope_kwargs.get("catalog") or {}
    cutaway_character_ids = scope_kwargs.get("cutaway_character_ids")
    if cutaway_character_ids is not None and character_id is not None and character_id not in cutaway_character_ids:
        from core.exceptions import ValidationError

        raise ValidationError("Image subject is not present in the selected scene.", field="action")
    actor_id = scope_kwargs.get("active_character_id")
    scoped_characters = scope_kwargs.get("characters") or []
    character = next((row for row in scoped_characters if getattr(row, "id", None) == actor_id), None)
    if cutaway_character_ids is not None:
        focus_id = character_id or (cutaway_character_ids[0] if cutaway_character_ids else None)
        focus_row = session.get(Character, focus_id) if focus_id else None
        character = _context_copy_character(focus_row, public=True, strip_opening=True) if focus_row else None
    elif character is not None:
        character = _context_copy_character(character, public=True, strip_opening=bool(chat.timeline_id))

    state_snapshot = _context_snapshot(
        session,
        getattr(chat, "state_snapshot", None),
        viewer=viewer,
        catalog=catalog,
        world_id=getattr(chat, "world_id", None),
        timeline_id=getattr(chat, "timeline_id", None),
        cutaway_character_ids=cutaway_character_ids,
        cutaway_location_id=cutaway_location_id,
    )
    public_cast = scope_kwargs.get("public_cast") or []
    speaker_names = {
        getattr(row, "id", None): getattr(row, "name", None)
        for row in scoped_characters
        if getattr(row, "id", None) and getattr(row, "name", None)
    }
    speaker_names.update(
        {
            row.get("id"): row.get("name")
            for row in public_cast
            if isinstance(row, dict) and row.get("id") and row.get("name")
        }
    )
    clock = state_snapshot.get("world_clock") if isinstance(state_snapshot.get("world_clock"), dict) else {}
    story_location = clock.get("location") or (None if chat.timeline_id else chat.story_location) or ""
    story_time = clock.get("time_of_day") or chat.story_time or ""

    from services.agent_variants import resolve_agent

    resolved = resolve_agent(session, "illustrator", require_enabled=False)
    if resolved is not None and not resolved.profile.enabled:
        logger.info("illustrator_agent_disabled", chat_id=chat_id)
        return None

    from services.chat_utils import render_agent_template

    template = resolved.prompt_template if resolved is not None else FALLBACK_ILLUSTRATOR_PROMPT
    system_prompt = render_agent_template(
        template,
        character_name=getattr(character, "name", None) or "Narrator",
        user_name="User" if cutaway_character_ids is not None else getattr(chat, "persona_name", None) or "User",
        story_location=story_location,
        story_time=story_time,
    )
    system_prompt += (
        "\n\nFRAMING RULE: Write a complete, un-truncated prompt describing BOTH the focal subject "
        "and the surrounding setting/lighting/mood. If the latest beat focuses on a different character, "
        "drone, terminal, or location than the primary cast member (for example during a Narrative Beat or "
        "off-screen Cutaway), depict the latest beat's actual subject and location instead of forcing the "
        "primary character into frame. When the beat centers on a character interacting with a key prop "
        "(e.g., sealing a letter, pressing a signet ring, examining a relic), use a medium or medium-close "
        "shot framing that character and prop prominently in the foreground rather than a distant wide landscape."
    )

    recent_messages = _load_session_messages(
        session,
        chat_id,
        branch_id=branch_id,
        viewer=viewer,
        cutaway_character_ids=cutaway_character_ids,
    )
    if use_scene_graph:
        context = _scene_graph_context(
            chat,
            character,
            recent_messages=recent_messages,
            available_models=_available_scene_models(session),
            viewer=viewer,
            catalog=catalog,
            state_snapshot=state_snapshot,
            public_cast=public_cast,
            speaker_names=speaker_names,
            cutaway_character_ids=cutaway_character_ids,
            cutaway_location_id=cutaway_location_id,
        )
    else:
        context = _illustration_context(
            chat,
            character,
            recent_messages=recent_messages,
            viewer=viewer,
            catalog=catalog,
            state_snapshot=state_snapshot,
            public_cast=public_cast,
            speaker_names=speaker_names,
            cutaway_character_ids=cutaway_character_ids,
            cutaway_location_id=cutaway_location_id,
        )

    checkpoint = getattr(character, "checkpoint", None) if character else None
    if not checkpoint and not getattr(chat, "timeline_id", None):
        try:
            from services.chat_utils import resolve_scenario_defaults

            scenario_checkpoint, _ = resolve_scenario_defaults(session, chat)
            checkpoint = scenario_checkpoint
        except Exception as exc:
            logger.debug("illustrator_scenario_defaults_failed", chat_id=chat_id, error=str(exc))
    if not checkpoint:
        try:
            checkpoint = ModelAvailabilityService(session).resolve_checkpoint()
        except Exception as exc:
            logger.debug("illustrator_checkpoint_resolution_failed", chat_id=chat_id, error=str(exc))

    from services.job_queue import queue_manager
    from services.llm_workflow import build_llm_workflow

    workflow, metadata = build_llm_workflow(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": context},
        ],
        type_="illustrator",
        chat_id=chat_id,
        character_id=getattr(character, "id", None) if character else None,
        model=chat.llm_model or None,
        session=session,
        workspace="chat",
        source="scene_graph" if use_scene_graph else "scene_prompt",
        parent_job_id=source_job_id,
        background=True,
        samplers=resolved.sampler_overrides() if resolved is not None else None,
        pin_provider_id=chat.llm_provider_id,
        pin_fallbacks=chat.llm_fallback_targets,
        extra_metadata={
            "scene_checkpoint": checkpoint,
            "generator_checkpoint": checkpoint,
            "branch_id": branch_id,
            "agent_slug": "illustrator",
            "agent_variant_slug": resolved.variant_slug if resolved is not None else None,
        },
    )
    try:
        job = await job_service.create_job(task_type="llm", workflow=workflow, metadata=metadata)
        await queue_manager.enqueue(job.id, task_type="llm")
        logger.info(
            "illustrator_agent_job_queued",
            chat_id=chat_id,
            job_id=job.id,
            variant=metadata.get("agent_variant_slug"),
        )
        return job.id
    except Exception as exc:
        logger.error("illustrator_agent_job_failed", chat_id=chat_id, error=str(exc), exc_info=True)
        return None
