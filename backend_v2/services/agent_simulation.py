# Idle simulation service
#
# Periodically generates in-character replies for chats that opted into idle
# simulation (Chat.idle_sim_enabled) and have been inactive for a while. The
# character "keeps the scene alive" while the user is away.
#
# Gated by COMFY_IDLE_SIM_ENABLED; registered in api/lifecycle.py.

from datetime import datetime, timedelta, timezone

from sqlalchemy import exists
from sqlmodel import select

from core.entities import ACTIVE_JOB_STATUSES, Character, Chat, Job, JobStatus, Message
from infrastructure.db_executor import run_db
from infrastructure.logging import get_logger
from services.chat_utils import history_row_limit, resolve_context_tokens as _resolve_context_tokens

logger = get_logger("idle_simulation")


def _idle_sim_model(chat, session) -> str:
    """The model an idle reply for this chat should run on.

    Same authority as every `chats.py` reply path: the per-chat pin first, then
    the rp/util router, then the default. It used to be
    `chat.llm_model or get_default_llm_model()`, which skipped the role router
    entirely — so an idle reply and a normal reply could resolve to two
    different models in the same chat.
    """
    from services.llm_config import resolve_llm_target

    pin = None
    if getattr(chat, "llm_model", None):
        pin = {
            "model_id": chat.llm_model,
            "provider_id": getattr(chat, "llm_provider_id", None),
            "fallbacks": getattr(chat, "llm_fallback_targets", None) or [],
        }
    return resolve_llm_target("chat_reply", session, pin=pin).model_id


IDLE_SIM_ACTIVITY_AGE_MINUTES = 30
IDLE_SIM_IN_FLIGHT_LOOKBACK_MINUTES = 120
MAX_CONTEXT_MESSAGES = 200

# How many chats one tick may bill for.
#
# The loop had no ceiling, and its input is every `Chat` with idle simulation
# enabled and no bound on the query. So N dormant chats meant N paid LLM calls
# every tick, on top of the N paid memory-extraction calls each one triggers —
# a cost multiplier on a feature that is off by default and easy to forget is
# on. The default interval is 600 s, so an account with 50 idle-enabled chats
# spent 50 generations every ten minutes for messages nobody asked for.
#
# Deliberately checked BEFORE the per-chat work rather than after the increment,
# so the last iteration does not bill one more than the cap allows. The overflow
# is not deferred to the next tick: each tick re-evaluates dormency, and a chat
# that is skipped now may be re-engaged by the next one. The cap is a spend
# ceiling, not a queue.
IDLE_SIM_MAX_JOBS_PER_TICK = 5

# The statuses that mean "a reply is already on its way". Named here because
# the previous form of this check listed them inside a Python `any()`, which is
# why the set is easy to forget to extend when a status is added.
IN_FLIGHT_JOB_STATUSES = (JobStatus.PENDING, *ACTIVE_JOB_STATUSES)

_IDLE_SIM_TRIGGER = (
    "[Idle simulation] The user has been away for a while. Act on your own "
    "as {character}: continue the scene with a brief in-character message, "
    "take a small initiative, or simply muse aloud. Do not narrate for the "
    "user or speak as them."
)


async def run_idle_simulation_tick(min_activity_age_minutes: int = IDLE_SIM_ACTIVITY_AGE_MINUTES) -> int:
    """Scan chats with idle simulation enabled and spawn an LLM reply job for
    those that have been dormant long enough and have no work in flight.

    Always registered in the scheduler; checks config at runtime so the
    toggle takes effect without a backend restart.

    Returns the number of jobs spawned.
    """

    from config import get_config

    idle_sim_enabled = bool(get_config().get("ai", {}).get("idleSimEnabled", False))
    if not idle_sim_enabled:
        return 0

    from infrastructure.deps import get_session_context
    from services.context_builder import build_chat_context_async
    from services.job_queue import queue_manager
    from services.job_service import JobService
    from services.llm_workflow import build_chat_llm_workflow, sampler_overrides

    spawned = 0
    eligible = 0
    now = datetime.now(timezone.utc)
    activity_cutoff = now - timedelta(minutes=min_activity_age_minutes)
    inflight_cutoff = now - timedelta(minutes=IDLE_SIM_IN_FLIGHT_LOOKBACK_MINUTES)

    async with get_session_context() as session:
        chats = session.exec(select(Chat).where(Chat.idle_sim_enabled.is_(True))).all()
        eligible = len(chats)

        # One character query for the whole tick instead of one `session.get`
        # per chat (plus one per additional character). The loop only reads.
        character_ids: set[str] = set()
        for chat in chats:
            if chat.character_id:
                character_ids.add(chat.character_id)
            character_ids.update(chat.additional_character_ids or [])
        characters_by_id = (
            {
                character.id: character
                for character in session.exec(select(Character).where(Character.id.in_(list(character_ids)))).all()
            }
            if character_ids
            else {}
        )

        for chat in chats:
            # Before any per-chat work, so the cap is a real ceiling on spend
            # rather than a post-hoc report of how much was already spent.
            if spawned >= IDLE_SIM_MAX_JOBS_PER_TICK:
                logger.warning(
                    "idle_sim_tick_capped",
                    spawned=spawned,
                    cap=IDLE_SIM_MAX_JOBS_PER_TICK,
                    eligible_chats=eligible,
                )
                break
            if chat.chat_type not in ("chat", "story"):
                continue

            # The per-chat reads (last message, in-flight check, history)
            # are sync queries inside the async tick — offloaded as one
            # unit so the loop doesn't stall per idle chat. `_past`
            # returns ORM Message objects across the thread boundary
            # (sequential hand-off: the tick's commit expires them, and
            # `build_chat_context_async` only reads fields afterwards);
            # everything else crossing back is plain data.
            def _load_chat_inputs(_chat_id=chat.id):
                _last = session.exec(
                    select(Message).where(Message.chat_id == _chat_id).order_by(Message.created_at.desc()).limit(1)
                ).first()
                _busy = session.exec(
                    select(
                        exists(
                            select(Job.id).where(
                                Job.task_type == "llm",
                                Job.created_at >= inflight_cutoff,
                                Job.status.in_(IN_FLIGHT_JOB_STATUSES),
                                Job.metadata_["chat_id"].as_string() == _chat_id,
                            )
                        )
                    )
                ).one()
                _budget = _resolve_context_tokens(chat, session)
                _past = list(
                    session.exec(
                        select(Message)
                        .where(Message.chat_id == _chat_id)
                        .order_by(Message.created_at.desc())
                        .limit(history_row_limit(_budget))
                    ).all()
                )
                _past.reverse()
                return (
                    _last.created_at if _last else None,
                    bool(_busy),
                    _budget,
                    _past,
                )

            last_activity_ts, busy, context_budget, past_messages = await run_db(_load_chat_inputs)
            last_activity = last_activity_ts if last_activity_ts is not None else chat.updated_at
            if last_activity is not None and last_activity.tzinfo is None:
                last_activity = last_activity.replace(tzinfo=timezone.utc)
            if not last_activity or last_activity > activity_cutoff:
                continue

            # Skip chats that already have an LLM job pending/running — the
            # reply is likely still landing or the user just re-engaged.
            # (`exists()` in SQL, answered by the database in one round
            # trip — see the comment this replaced.)
            if busy:
                continue

            characters: list[Character] = []
            if chat.character_id:
                primary = characters_by_id.get(chat.character_id)
                if primary:
                    characters.append(primary)
            for cid in chat.additional_character_ids or []:
                if cid == chat.character_id:
                    continue
                extra = characters_by_id.get(cid)
                if extra and extra not in characters:
                    characters.append(extra)
            # One living-world tick per eligible idle chat, BEFORE the reply
            # context is built, so the idle reply reads the post-tick clock
            # and whereabouts. Failure-isolated: a tick failure never blocks
            # the idle reply job below.
            try:
                from services.world_onboarding_service import run_world_tick

                await run_world_tick(
                    session,
                    world_id=chat.world_id,
                    time_advance_label="+1 Phase",
                    active_chat_id=chat.id,
                )
                session.refresh(chat)
            except Exception as _tick_exc:
                logger.warning("idle_sim_world_tick_failed", chat_id=chat.id, error=str(_tick_exc))
                try:
                    session.rollback()
                except Exception:
                    pass

            from services.context_builder import chat_context_kwargs

            # `session` is not optional in practice: it is what resolves
            # chat.persona_id into a persona name and description. Without it a
            # chat linked to a Persona row got its persona in every user-facing
            # path (all three chats.py call sites pass it) and silently lost it
            # here — a divergence visible only as the idle simulation replying
            # out of character.
            ctx_kwargs = chat_context_kwargs(chat, characters=characters, session=session)
            # `resolve_context_tokens`, not `chat.max_context_tokens`. The old form
            # only set the per-chat override, so a chat that had not set one fell
            # through to `build_chat_context`'s `DEFAULT_MAX_TOKENS` (4096) and
            # ignored the global `ai.maxContextTokens` setting entirely — while all
            # seven `chats.py` reply paths resolved the same value through this
            # helper, which reads per-chat first and config second. The idle
            # simulation is a paid generation like any other reply.
            ctx_kwargs["max_context_tokens"] = context_budget

            system_prompt, context = await build_chat_context_async(
                past_messages,
                **ctx_kwargs,
            )

            character_display = characters[0].name if characters else (chat.persona_name or "character")
            workflow, metadata = build_chat_llm_workflow(
                messages=[
                    *context,
                    {"role": "user", "content": _IDLE_SIM_TRIGGER.format(character=character_display)},
                ],
                chat_id=chat.id,
                character_id=chat.character_id,
                # The character card is the first system message in `messages`.
                model=_idle_sim_model(chat, session),
                session=session,
                pin_provider_id=chat.llm_provider_id,
                pin_fallbacks=chat.llm_fallback_targets,
                type_="chat_reply",
                source="idle_simulation",
                # Honour the chat's own sampler settings. Every other
                # Chat-bearing reply path passes this (7 call sites in
                # `chats.py`); this one did not, so a chat configured for
                # `temperature: 0.2` and `max_output_tokens: 300` — deliberately
                # short, low-variance idle chatter — got the global default
                # instead: an unbounded, high-temperature, long-form generation
                # the user neither configured nor wanted, billed every tick.
                samplers=sampler_overrides(chat),
                extra_metadata={"idle_simulation": True},
            )

            job = await JobService(session).create_job(
                task_type="llm",
                workflow=workflow,
                metadata=metadata,
            )
            await queue_manager.enqueue(job.id, task_type="llm")
            spawned += 1
            logger.info("idle_sim_job_spawned", chat_id=chat.id, job_id=job.id)

    if spawned:
        logger.info("idle_sim_tick_complete", spawned=spawned)
    return spawned
