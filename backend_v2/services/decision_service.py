"""System 1 Decision Maker ("Director") service with 4-tier provider cascade.

Cascade order:
  1. Remote Agent (`remote_hybrid` / `remote_llm` / Colab) via `POST /v1/decisions`
     running Laya on CPU/RAM (`/dev/shm/tnh_ram_cache/decisions`) with 0 MB GPU VRAM.
  2. Backend In-Process CPU `LayaRunner` (`services/laya_runner.py`) when `laya` is
     installed locally or when using cloud/API providers (`modal_llm`, `beam_llm`,
     `openai_compat`, `ollama`, `anthropic`, `google`).
  3. Structured Generative JSON Fallback on the active `util` LLM provider (when
     `active_decisions == "same_as_util"` or when Laya is not installed locally).
  4. Fail closed (`ServiceUnavailableError`): when every LLM tier above has
     failed, the turn errors instead of silently substituting heuristic
     routing. The heuristic survives only as the explicit "disabled"
     decisions-model setting, where rules ARE the chosen behavior.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Iterable, List, Optional

import httpx
from sqlmodel import Session, select

from core.exceptions import ServiceUnavailableError
from core.entities import Provider
from core.pipeline_limits import DIRECTOR_TIMEOUT_SECONDS, TRIAGE_TIMEOUT_SECONDS
from infrastructure.logging import get_logger
from services.decision_schema import (
    DirectorDecisionResult,
    build_generative_fallback_prompt,
    format_director_context,
    heuristic_director_decision,
    parse_director_result,
    parse_generative_fallback_json,
    resolve_fate_check,
)
from services.laya_questions import resolve_stage_questions
from services.laya_runner import get_laya_runner
from services.llm_config import ResolvedLLMTarget, resolve_llm_target

logger = get_logger("decision_service")


class DecisionService:
    """Evaluates the 13-question Director rubric across any configured provider."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def _active_decisions_model(self) -> str:
        """The `decisions` role target's model id (incl. sentinels)."""
        try:
            return resolve_llm_target("decisions", self.session).model_id
        except Exception as exc:
            logger.warning("director_decisions_target_resolve_failed", error=str(exc))
            return "laya_multilingual"

    def _find_remote_agent_targets(self, provider_id: str | None = None) -> List[tuple[str, str, str]]:
        """Return `[(provider_id, agent_url, agent_token), ...]` for enabled remote workers."""
        targets: List[tuple[str, str, str]] = []
        try:
            from services.engines.engine_factory import get_engine

            providers = self.session.exec(
                select(Provider)
                .where(
                    Provider.worker_type.in_(["llm", "hybrid"]),
                    Provider.enabled == True,  # noqa: E712
                )
                .order_by(Provider.priority, Provider.id)
            ).all()
            for provider in providers:
                if provider_id and provider.id != provider_id:
                    continue
                if provider.type not in ("remote_hybrid", "remote_llm"):
                    continue
                engine = get_engine(provider.id, provider)
                if engine is None:
                    continue
                agent_url = getattr(engine, "agent_url", None) or getattr(engine, "base_url", None)
                agent_token = getattr(engine, "agent_token", None) or ""
                if agent_url:
                    targets.append((provider.id, str(agent_url).rstrip("/"), str(agent_token)))
        except Exception as exc:
            logger.warning("director_remote_agent_lookup_failed", error=str(exc))
        return targets

    async def _try_remote_agent(
        self,
        *,
        context_text: str,
        questions: List[Dict[str, Any]],
        model_id: str,
        allow_image_generation: bool,
        state_snapshot: Optional[Dict[str, Any]] = None,
        provider_id: str | None = None,
        timeout: float = DIRECTOR_TIMEOUT_SECONDS,
    ) -> Optional[DirectorDecisionResult]:
        """Tier 1: Dispatch to `remote_agent` `/v1/decisions` on CPU/RAM."""
        targets = self._find_remote_agent_targets(provider_id)
        if not targets:
            return None
        for provider_id, agent_url, agent_token in targets:
            headers: Dict[str, str] = {"Content-Type": "application/json"}
            if agent_token:
                headers["X-Worker-Token"] = agent_token
                headers["Authorization"] = f"Bearer {agent_token}"

            started = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.post(
                        f"{agent_url}/v1/decisions",
                        headers=headers,
                        json={
                            "model": model_id,
                            "context": context_text,
                            "questions": questions,
                        },
                    )
                if resp.status_code >= 400:
                    logger.warning(
                        "director_remote_agent_unavailable",
                        provider_id=provider_id,
                        status_code=resp.status_code,
                    )
                    continue
                payload = resp.json()
                answers = payload.get("answers") or payload
                latency_ms = float(payload.get("latency_ms") or ((time.perf_counter() - started) * 1000))
                agent_engine = str(payload.get("engine_used") or f"remote_laya_{payload.get('device', 'cpu')}")
                engine_used_str = agent_engine if ":" in agent_engine else f"{agent_engine}:{provider_id}"
                return parse_director_result(
                    answers,
                    engine_used=engine_used_str,
                    model_id=str(payload.get("model_id") or model_id),
                    latency_ms=latency_ms,
                    allow_image_generation=allow_image_generation,
                    state_snapshot=state_snapshot,
                    context_text=context_text,
                )
            except Exception as exc:
                logger.warning(
                    "director_remote_agent_call_failed",
                    provider_id=provider_id,
                    error=str(exc),
                )
        return None

    async def _try_modal_laya(
        self,
        *,
        context_text: str,
        questions: List[Dict[str, Any]],
        model_id: str,
        allow_image_generation: bool,
        state_snapshot: Optional[Dict[str, Any]] = None,
        provider_id: str | None = None,
        timeout: float = DIRECTOR_TIMEOUT_SECONDS,
    ) -> Optional[DirectorDecisionResult]:
        """Dispatch to Modal CPU function `evaluate_decisions`."""
        try:
            from services.engines.engine_factory import get_engine

            providers = self.session.exec(
                select(Provider)
                .where(
                    Provider.type == "modal_llm",
                    Provider.enabled == True,  # noqa: E712
                )
                .order_by(Provider.priority, Provider.id)
            ).all()
            for provider in providers:
                if provider_id and provider.id != provider_id:
                    continue
                engine = get_engine(provider.id, provider)
                if engine and hasattr(engine, "evaluate_decisions"):
                    started = time.perf_counter()
                    res = await engine.evaluate_decisions(
                        model_id=model_id,
                        context_text=context_text,
                        questions=questions,
                        timeout=timeout,
                    )
                    if res and res.get("status") == "success":
                        answers = res.get("answers") or res
                        latency_ms = float(res.get("latency_ms") or ((time.perf_counter() - started) * 1000))
                        return parse_director_result(
                            answers,
                            engine_used=f"modal_laya_cpu:{provider.id}",
                            model_id=str(res.get("model_id") or model_id),
                            latency_ms=latency_ms,
                            allow_image_generation=allow_image_generation,
                            state_snapshot=state_snapshot,
                            context_text=context_text,
                        )
        except Exception as exc:
            logger.warning("director_modal_laya_call_failed", error=str(exc))
        return None

    async def _try_beam_laya(
        self,
        *,
        context_text: str,
        questions: List[Dict[str, Any]],
        model_id: str,
        allow_image_generation: bool,
        state_snapshot: Optional[Dict[str, Any]] = None,
        provider_id: str | None = None,
        timeout: float = DIRECTOR_TIMEOUT_SECONDS,
    ) -> Optional[DirectorDecisionResult]:
        """Dispatch to Beam `/v1/decisions` on CPU."""
        try:
            from services.engines.engine_factory import get_engine

            providers = self.session.exec(
                select(Provider)
                .where(
                    Provider.type == "beam_llm",
                    Provider.enabled == True,  # noqa: E712
                )
                .order_by(Provider.priority, Provider.id)
            ).all()
            for provider in providers:
                if provider_id and provider.id != provider_id:
                    continue
                engine = get_engine(provider.id, provider)
                if engine and hasattr(engine, "evaluate_decisions"):
                    started = time.perf_counter()
                    res = await engine.evaluate_decisions(
                        model_id=model_id,
                        context_text=context_text,
                        questions=questions,
                        timeout=timeout,
                    )
                    if res and res.get("status") == "success":
                        answers = res.get("answers") or res
                        latency_ms = float(res.get("latency_ms") or ((time.perf_counter() - started) * 1000))
                        return parse_director_result(
                            answers,
                            engine_used=f"beam_laya_cpu:{provider.id}",
                            model_id=str(res.get("model_id") or model_id),
                            latency_ms=latency_ms,
                            allow_image_generation=allow_image_generation,
                            state_snapshot=state_snapshot,
                            context_text=context_text,
                        )
        except Exception as exc:
            logger.warning("director_beam_laya_call_failed", error=str(exc))
        return None

    async def _try_local_laya(
        self,
        *,
        context_text: str,
        questions: List[Dict[str, Any]],
        model_id: str,
        allow_image_generation: bool,
        state_snapshot: Optional[Dict[str, Any]] = None,
        timeout: float = TRIAGE_TIMEOUT_SECONDS,
    ) -> Optional[DirectorDecisionResult]:
        """Tier 2: Evaluate in-process on backend CPU via `LayaRunner`."""
        runner = get_laya_runner()
        if not runner.is_available():
            logger.warning("director_local_laya_unavailable", model_id=model_id)
            return None
        try:
            import asyncio

            # Cap local CPU Laya wait so a slow/stalled fallback cannot block
            # post-turn audit/overseer pipelines for 150s and let stale snapshots
            # collide with newer pulses.
            eff_timeout = min(float(timeout), 30.0)
            res = await asyncio.wait_for(
                asyncio.to_thread(
                    runner.evaluate,
                    context_text=context_text,
                    questions=questions,
                    model_id=model_id,
                ),
                timeout=eff_timeout,
            )
            return parse_director_result(
                res.get("answers") or {},
                engine_used="local_laya_cpu",
                model_id=str(res.get("model_id") or model_id),
                latency_ms=float(res.get("latency_ms") or 0.0),
                allow_image_generation=allow_image_generation,
                state_snapshot=state_snapshot,
                context_text=context_text,
            )
        except TimeoutError:
            logger.warning("director_local_laya_timeout", model_id=model_id, timeout=timeout)
            return None
        except Exception as exc:
            logger.warning(
                "director_local_laya_failed",
                model_id=model_id,
                error=f"{type(exc).__name__}: {exc}",
            )
            return None

    async def _try_generative_json(
        self,
        *,
        target: "ResolvedLLMTarget",
        context_text: str,
        has_secondary_character: bool,
        allow_image_generation: bool,
        allow_narration: bool,
        state_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Optional[DirectorDecisionResult]:
        """Evaluate via a resolved target using JSON output."""
        provider = await self._select_healthy_llm_provider(provider_id=target.provider_id, model_id=target.model_id)
        if not provider:
            return None
        provider_id = provider.id

        try:
            from services.engines.engine_factory import get_engine

            engine = get_engine(provider.id, provider)
            if engine is None:
                return None

            util_model = target.model_id
            prompt = build_generative_fallback_prompt(
                context_text,
                has_secondary_character=has_secondary_character,
                allow_narration=allow_narration,
            )
            workflow = {
                "type": "decisions",
                "model": util_model,
                "messages": [
                    {
                        "role": "system",
                        "content": "You are a precise JSON-only roleplay scene router. Output valid JSON only.",
                    },
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.1,
                "max_output_tokens": 1200,
            }

            started = time.perf_counter()
            full_text = ""
            async for event in engine.inference(workflow, timeout=DIRECTOR_TIMEOUT_SECONDS):
                if not isinstance(event, dict):
                    continue
                # Canonical TaskEvent dialect. The engines emit `delta` and
                # `completed`; the older `event == "token"` / `status ==
                # "success"` dialect this used to read is emitted by nothing in
                # the backend, so `full_text` stayed empty and Tier 3 always
                # returned None — the cascade fell through to the Tier 4
                # heuristic every single time, whatever the provider was doing.
                event_kind = event.get("event")
                if event_kind == "delta":
                    if event.get("text"):
                        full_text += str(event["text"])
                elif event_kind == "completed":
                    outputs = event.get("outputs") or []
                    first = outputs[0] if outputs and isinstance(outputs[0], dict) else {}
                    content = first.get("content") or first.get("text")
                    if content:
                        full_text = str(content)

            if not full_text.strip():
                return None

            parsed = parse_generative_fallback_json(full_text)
            latency_ms = (time.perf_counter() - started) * 1000
            return parse_director_result(
                parsed,
                engine_used=f"util_llm_json:{provider_id}",
                model_id=util_model,
                latency_ms=latency_ms,
                allow_image_generation=allow_image_generation,
                state_snapshot=state_snapshot,
                context_text=context_text,
            )
        except Exception as exc:
            logger.warning("director_generative_fallback_failed", error=str(exc))
            return None

    async def _try_generative_util_fallback(
        self,
        *,
        context_text: str,
        has_secondary_character: bool,
        allow_image_generation: bool,
        allow_narration: bool,
        state_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Optional[DirectorDecisionResult]:
        """Legacy wrapper: the `util` target using JSON output."""
        try:
            target = resolve_llm_target("tool_call", self.session)
        except Exception as exc:
            logger.warning("director_util_target_resolve_failed", error=str(exc))
            return None
        return await self._try_generative_json(
            target=target,
            context_text=context_text,
            has_secondary_character=has_secondary_character,
            allow_image_generation=allow_image_generation,
            allow_narration=allow_narration,
            state_snapshot=state_snapshot,
        )

    async def _try_remote_decisions(
        self,
        *,
        provider_id: str,
        model_id: str,
        path: str,
        timeout: float,
        context_text: str,
        questions: List[Dict[str, Any]],
        allow_image_generation: bool,
        state_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Optional[DirectorDecisionResult]:
        """POST to a provider's own decisions endpoint (`/v1/decisions`)."""
        provider = self.session.get(Provider, provider_id)
        if provider is None or not provider.enabled:
            return None
        try:
            from services.engines.engine_factory import get_engine

            engine = get_engine(provider.id, provider)
            if engine is None:
                return None
            base = (
                getattr(engine, "agent_url", None)
                or getattr(engine, "base_url", None)
                or getattr(engine, "api_base", None)
            )
            if not base:
                return None
            token = getattr(engine, "agent_token", None) or getattr(engine, "api_key", None) or ""
            headers: Dict[str, str] = {"Content-Type": "application/json"}
            if token:
                headers["X-Worker-Token"] = str(token)
                headers["Authorization"] = f"Bearer {token}"
            started = time.perf_counter()
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{str(base).rstrip('/')}{path}",
                    headers=headers,
                    json={"model": model_id, "context": context_text, "questions": questions},
                )
            if resp.status_code >= 400:
                return None
            payload = resp.json()
            answers = payload.get("answers") or payload
            latency_ms = float(payload.get("latency_ms") or ((time.perf_counter() - started) * 1000))
            return parse_director_result(
                answers,
                engine_used=f"remote_decisions:{provider_id}",
                model_id=str(payload.get("model_id") or model_id),
                latency_ms=latency_ms,
                allow_image_generation=allow_image_generation,
                state_snapshot=state_snapshot,
                context_text=context_text,
            )
        except Exception as exc:
            logger.warning("director_remote_decisions_failed", provider_id=provider_id, error=str(exc))
            return None

    async def _select_healthy_llm_provider(
        self, *, provider_id: str | None = None, model_id: str | None = None
    ) -> Optional[Provider]:
        """Pick an LLM provider for Tier 3, preferring one that is actually up.

        The LB chooses only among providers that can serve `model_id`
        (hard filter), preferring `provider_id` when given — the resolved
        `util` target. Falls back to that target's provider row, never the
        legacy default provider.
        """
        try:
            from services.load_balancer_factory import create_load_balancer

            lb = create_load_balancer(self.session, task_type="llm")
            # `track=False`: this is a routing *answer*, not a dispatch. The
            # LoadBalancer's `provider_job_counts` is only decremented by
            # `release_job`, which the job runner calls when the job it
            # dispatched finishes — the Director never dispatches, so counting
            # its pick here leaked one in-flight slot per decision (up to three
            # per turn) into least-connections and the persisted snapshot.
            provider = await lb.get_next_provider(
                task_type="llm", track=False, preferred_provider_id=provider_id, required_model_id=model_id
            )
            if provider is not None:
                return provider
        except Exception as exc:
            logger.warning("director_llm_provider_selection_failed", error=str(exc))

        # Fallback: the resolved target's provider, only when it can serve
        # the exact model. (Never the legacy default provider.)
        fallback_id = provider_id
        if not fallback_id:
            try:
                fallback_id = resolve_llm_target("tool_call", self.session).provider_id
            except Exception as exc:
                logger.warning("director_util_target_lookup_failed", error=str(exc))
                return None
        if not fallback_id:
            return None
        provider = self.session.get(Provider, fallback_id)
        if not provider or not provider.enabled:
            return None
        from services.llm_config import can_provider_serve_model

        if model_id and not can_provider_serve_model(provider, model_id):
            return None
        return provider

    def _get_available_agents(self) -> List[Dict[str, Any]]:
        """Fetch enabled AgentProfile rows from the database."""
        if not self.session:
            return []
        try:
            from core.entities import AgentProfile

            stmt = select(AgentProfile).where(AgentProfile.enabled == True)  # noqa: E712
            rows = self.session.exec(stmt).all()
            return [
                {
                    "id": a.id,
                    "slug": a.slug,
                    "name": a.name,
                    "agent_type": a.agent_type,
                    "description": a.description,
                    "system_prompt_template": a.system_prompt_template,
                    "model_target": a.model_target,
                    "model_override": a.model_override,
                }
                for a in rows
            ]
        except Exception as exc:
            logger.warning("get_available_agents_failed", error=str(exc))
            return []

    def _finalize_result(
        self,
        res: DirectorDecisionResult,
        *,
        stage: str,
        questions: List[Dict[str, Any]],
        state_snapshot: Optional[Dict[str, Any]],
        context_text: str,
        chat_id: Optional[str] = None,
        message_id: Optional[str] = None,
        turn: int = 1,
        attempts: Optional[List[Dict[str, Any]]] = None,
    ) -> DirectorDecisionResult:
        res.workflow_stage = stage
        res = resolve_fate_check(res, state_snapshot=state_snapshot, context_text=context_text)

        # Inspect raw_answers for sub-variant choice if not already resolved
        if not res.selected_variant and res.raw_answers:
            target_variant_key = f"{res.selected_agent}_variant"
            if target_variant_key in res.raw_answers:
                choice = res.raw_answers[target_variant_key]
                val = (choice.get("choice") or choice.get("selected")) if isinstance(choice, dict) else choice
                if val and val != "default":
                    res.selected_variant = str(val)
            elif res.selected_agent == "narrator" and "narrator_variant" in res.raw_answers:
                choice = res.raw_answers["narrator_variant"]
                val = (choice.get("choice") or choice.get("selected")) if isinstance(choice, dict) else choice
                if val and val != "default":
                    res.selected_variant = str(val)
            elif "character_variant" in res.raw_answers and res.selected_agent not in ("narrator", "user"):
                choice = res.raw_answers["character_variant"]
                val = (choice.get("choice") or choice.get("selected")) if isinstance(choice, dict) else choice
                if val and val != "default":
                    res.selected_variant = str(val)

        # Process custom directives from custom questions
        if res.raw_answers:
            for q in questions:
                if q.get("is_custom") and q.get("directive"):
                    k = q["key"]
                    ans = res.raw_answers.get(k)
                    prob = 0.0
                    if isinstance(ans, dict):
                        raw_prob = ans.get("probability", ans.get("true_probability", ans.get("yes", 0.0)))
                        # `.get(k, default)` does not cover a present `null`:
                        # `{"probability": null}` from a worker or the Tier-3
                        # LLM made `float(None)` raise out of the cascade, and
                        # every `_finalize_result` call site is outside the try
                        # below, so the whole turn 500'd.
                        try:
                            prob = float(raw_prob)
                        except (TypeError, ValueError):
                            prob = 0.0
                    elif isinstance(ans, bool):
                        # `bool` is an `int`: test it before the numeric branch,
                        # and answer the same 0.85/0.15 that
                        # `decision_schema._noul` uses — "yes, but not
                        # certainly". Two normalisers for one answer that
                        # disagreed is how a gate and a custom directive could
                        # read the same `true` differently.
                        prob = 0.85 if ans else 0.15
                    elif isinstance(ans, (int, float)):
                        prob = float(ans)
                    try:
                        threshold = float(q.get("threshold", 0.60))
                    except (TypeError, ValueError):
                        threshold = 0.60
                    if prob >= threshold:
                        res.custom_directives.append(
                            {
                                "key": k,
                                "directive": q["directive"],
                                "probability": prob,
                            }
                        )

        # Record DirectorTrace if chat_id provided
        if chat_id and self.session:
            try:
                from core.entities import AgentPromptVariant, DirectorTrace

                # Which model (or gate) the chosen variant was scoped to.
                #
                # Without it the trace says WHICH variant was used but not
                # which situation it was written for, so a prompt that was
                # selected because it suits this model is indistinguishable
                # from one that suits every model.
                variant_scope: Dict[str, Any] = {}
                if res.selected_variant:
                    try:
                        v = self.session.exec(
                            select(AgentPromptVariant).where(AgentPromptVariant.slug == res.selected_variant)
                        ).first()
                        if v is not None:
                            variant_scope = {
                                "model_scope": v.model_scope,
                                "gate_scope": v.gate_scope,
                            }
                    except Exception:
                        variant_scope = {}

                trace = DirectorTrace(
                    chat_id=chat_id,
                    message_id=message_id,
                    stage=stage,
                    turn=turn,
                    selected_agent=res.selected_agent,
                    selected_variant=res.selected_variant,
                    decision=res.to_dict(),
                    extra={
                        "engine_used": res.engine_used,
                        "model_id": res.model_id,
                        "latency_ms": res.latency_ms,
                        "variant_scope": variant_scope,
                        "pipeline_attempts": attempts or [],
                    },
                )
                self.session.add(trace)
                self.session.commit()
            except Exception as exc:
                logger.warning("record_director_trace_failed", chat_id=chat_id, error=str(exc))

        if attempts:
            res.pipeline_attempts = attempts
        return res

    async def _run_cascade(
        self,
        *,
        context_text: str,
        questions: List[Dict[str, Any]],
        state_snapshot: Optional[Dict[str, Any]] = None,
        last_speaker: str = "user",
        has_secondary_character: bool = False,
        allow_image_generation: bool = True,
        allow_narration: bool = True,
        model_override: Optional[str] = None,
        stage: str = "full",
        chat_id: Optional[str] = None,
        message_id: Optional[str] = None,
        turn: int = 1,
    ) -> DirectorDecisionResult:
        started = time.perf_counter()
        active_model = model_override or self._active_decisions_model()
        from services.llm_config import get_decision_pipeline

        pipeline = get_decision_pipeline(self.session)
        if active_model == "disabled":
            pipeline = {"steps": [], "on_exhausted": "heuristic", "deadline_seconds": None}
        elif active_model == "same_as_util":
            pipeline = {
                "steps": [
                    {
                        "kind": "generative_json",
                        "provider_id": None,
                        "model_id": None,
                        "target": "util",
                        "path": "/v1/decisions",
                        "enabled": True,
                        "timeout_seconds": 15,
                    }
                ],
                "on_exhausted": "fail",
                "deadline_seconds": None,
            }
        elif model_override:
            pipeline = {
                **pipeline,
                "steps": [
                    {**step, "model_id": model_override}
                    if step.get("kind") in ("remote_laya", "modal_laya", "beam_laya", "local_laya")
                    else step
                    for step in pipeline.get("steps", [])
                ],
            }

        attempts: List[Dict[str, Any]] = []
        import asyncio as _asyncio

        deadline = pipeline.get("deadline_seconds")
        if not deadline:
            # No stored deadline: bound the whole cascade with headroom for
            # the slowest step's own budget (local_laya measured ~100s warm
            # on the evaluate union set) instead of sprawling unbounded.
            deadline = 240.0
        deadline_at = time.monotonic() + float(deadline)

        for step in pipeline.get("steps", []):
            if not step.get("enabled", True):
                continue
            if deadline_at is not None and time.monotonic() > deadline_at:
                logger.warning("director_pipeline_deadline_reached", stage=stage, deadline=deadline)
                break
            kind = step.get("kind")
            provider_id = step.get("provider_id")
            model_id = step.get("model_id")
            step_timeout = float(step.get("timeout_seconds") or DIRECTOR_TIMEOUT_SECONDS)
            remaining = deadline_at - time.monotonic()
            if remaining <= 0:
                logger.warning("director_pipeline_deadline_reached", stage=stage, deadline=deadline)
                break
            effective_timeout = min(step_timeout, remaining)
            step_started = time.perf_counter()
            res: Optional[DirectorDecisionResult] = None
            error_text: Optional[str] = None
            try:
                if kind == "generative_json":
                    from services.llm_config import resolve_llm_target

                    role = "decisions" if step.get("target") == "decisions" else "tool_call"
                    if model_id:
                        target = ResolvedLLMTarget(
                            role=role,
                            model_id=str(model_id),
                            provider_id=provider_id,
                            source="pipeline",
                        )
                    else:
                        target = resolve_llm_target(role, self.session)
                    res = await _asyncio.wait_for(
                        self._try_generative_json(
                            target=target,
                            context_text=context_text,
                            has_secondary_character=has_secondary_character,
                            allow_image_generation=allow_image_generation,
                            allow_narration=allow_narration,
                            state_snapshot=state_snapshot,
                        ),
                        timeout=effective_timeout,
                    )
                else:
                    from services.llm_config import resolve_llm_target

                    if not model_id or not provider_id:
                        target = resolve_llm_target("decisions", self.session)
                        model_id = model_id or target.model_id
                        provider_id = provider_id or target.provider_id
                    if kind == "remote_decisions":
                        if not provider_id:
                            raise ValueError("remote_decisions step needs a provider")
                        res = await self._try_remote_decisions(
                            provider_id=provider_id,
                            model_id=str(model_id),
                            path=str(step.get("path") or "/v1/decisions"),
                            timeout=effective_timeout,
                            context_text=context_text,
                            questions=questions,
                            allow_image_generation=allow_image_generation,
                            state_snapshot=state_snapshot,
                        )
                    else:
                        if kind == "local_laya" and stage == "audit":
                            # Post-turn audit is best-effort; skip slow local CPU
                            # Laya inference so turns do not stall waiting on a
                            # fallback when no remote/modal/beam worker responded.
                            logger.info("director_local_laya_skipped_for_audit", model_id=model_id)
                            attempts.append(
                                {
                                    "kind": kind,
                                    "provider_id": provider_id,
                                    "model_id": model_id,
                                    "ok": False,
                                    "latency_ms": 0.0,
                                    "error": "skipped for post-turn audit",
                                }
                            )
                            continue
                        tier = {
                            "remote_laya": self._try_remote_agent,
                            "modal_laya": self._try_modal_laya,
                            "beam_laya": self._try_beam_laya,
                            "local_laya": self._try_local_laya,
                        }.get(kind)
                        if tier is None:
                            raise ValueError(f"unknown pipeline step {kind!r}")
                        res = await _asyncio.wait_for(
                            tier(
                                context_text=context_text,
                                questions=questions,
                                model_id=str(model_id),
                                allow_image_generation=allow_image_generation,
                                state_snapshot=state_snapshot,
                                timeout=effective_timeout,
                                **({"provider_id": provider_id} if kind != "local_laya" else {}),
                            ),
                            timeout=effective_timeout + 5,
                        )
            except TimeoutError:
                error_text = f"timeout after {effective_timeout:.0f}s"
                logger.warning("director_pipeline_step_timeout", kind=kind, timeout=effective_timeout)
            except Exception as exc:
                error_text = f"{type(exc).__name__}: {exc}"
                logger.warning("director_pipeline_step_failed", kind=kind, error=error_text)
            attempts.append(
                {
                    "kind": kind,
                    "provider_id": provider_id,
                    "model_id": model_id,
                    "ok": res is not None,
                    "latency_ms": (time.perf_counter() - step_started) * 1000,
                    "error": error_text,
                }
            )
            if res is not None:
                return self._finalize_result(
                    res,
                    stage=stage,
                    questions=questions,
                    state_snapshot=state_snapshot,
                    context_text=context_text,
                    chat_id=chat_id,
                    message_id=message_id,
                    turn=turn,
                    attempts=attempts,
                )

        if pipeline.get("on_exhausted") == "heuristic":
            res = heuristic_director_decision(
                context_text,
                last_speaker=last_speaker,
                has_secondary_character=has_secondary_character,
                allow_image_generation=allow_image_generation,
                allow_narration=allow_narration,
                latency_ms=(time.perf_counter() - started) * 1000,
                state_snapshot=state_snapshot,
            )
            res.engine_used = "heuristic"
            res.model_id = "heuristic"
            return self._finalize_result(
                res,
                stage=stage,
                questions=questions,
                state_snapshot=state_snapshot,
                context_text=context_text,
                chat_id=chat_id,
                message_id=message_id,
                turn=turn,
                attempts=attempts,
            )

        tried = ", ".join(str(a.get("kind")) for a in attempts) or "no steps"
        reasons = "; ".join(f"{a.get('kind')}: {a.get('error') or 'no result'}" for a in attempts if not a.get("ok"))
        raise ServiceUnavailableError(
            f"Director unavailable at stage {stage!r}: pipeline exhausted "
            f"({tried}) for model {active_model!r}. {reasons} Check the decisions pipeline.",
            service="director",
        )

    async def evaluate_pre_generation_triage(
        self,
        *,
        character_name: str = "Character",
        user_name: str = "User",
        story_location: Optional[str] = None,
        story_time: Optional[str] = None,
        state_snapshot: Optional[Dict[str, Any]] = None,
        recent_messages: Optional[List[Dict[str, str]]] = None,
        last_speaker: str = "user",
        has_secondary_character: bool = False,
        allow_narration: bool = True,
        model_override: Optional[str] = None,
        primary_character_slug: str = "character",
        model_scopes: Optional[Dict[str, Iterable[str]]] = None,
        chat_id: Optional[str] = None,
        message_id: Optional[str] = None,
        turn: int = 1,
    ) -> DirectorDecisionResult:
        """Stage 1: Pre-generation triage routing to Character, Narrator, or Custom Agents."""
        context_text = format_director_context(
            character_name=character_name,
            user_name=user_name,
            story_location=story_location,
            story_time=story_time,
            state_snapshot=state_snapshot,
            recent_messages=recent_messages,
            last_speaker=last_speaker,
        )
        available_agents = self._get_available_agents()
        questions = resolve_stage_questions(
            self.session,
            "triage",
            available_agents=available_agents,
            has_secondary_character=has_secondary_character,
            allow_narration=allow_narration,
            primary_character_slug=primary_character_slug,
            model_scopes=model_scopes,
        )
        return await self._run_cascade(
            context_text=context_text,
            questions=questions,
            state_snapshot=state_snapshot,
            last_speaker=last_speaker,
            has_secondary_character=has_secondary_character,
            allow_image_generation=False,
            allow_narration=allow_narration,
            model_override=model_override,
            stage="triage",
            chat_id=chat_id,
            message_id=message_id,
            turn=turn,
        )

    async def evaluate_post_generation_audit(
        self,
        *,
        generated_text: str,
        character_name: str = "Character",
        user_name: str = "User",
        story_location: Optional[str] = None,
        story_time: Optional[str] = None,
        state_snapshot: Optional[Dict[str, Any]] = None,
        recent_messages: Optional[List[Dict[str, str]]] = None,
        last_speaker: str = "character",
        allow_image_generation: bool = True,
        model_override: Optional[str] = None,
        chat_id: Optional[str] = None,
        message_id: Optional[str] = None,
        turn: int = 1,
    ) -> DirectorDecisionResult:
        """Stage 2: Post-generation audit evaluating completion, illustration triggers, and 16 gates."""
        msgs = list(recent_messages or [])
        if generated_text:
            msgs.append({"role": last_speaker, "content": generated_text})
        context_text = format_director_context(
            character_name=character_name,
            user_name=user_name,
            story_location=story_location,
            story_time=story_time,
            state_snapshot=state_snapshot,
            recent_messages=msgs,
            last_speaker=last_speaker,
        )
        questions = resolve_stage_questions(self.session, "audit")
        return await self._run_cascade(
            context_text=context_text,
            questions=questions,
            state_snapshot=state_snapshot,
            last_speaker=last_speaker,
            allow_image_generation=allow_image_generation,
            model_override=model_override,
            stage="audit",
            chat_id=chat_id,
            message_id=message_id,
            turn=turn,
        )

    async def evaluate_turn_chaining(
        self,
        *,
        character_name: str = "Character",
        user_name: str = "User",
        story_location: Optional[str] = None,
        story_time: Optional[str] = None,
        state_snapshot: Optional[Dict[str, Any]] = None,
        recent_messages: Optional[List[Dict[str, str]]] = None,
        last_speaker: str = "character",
        has_secondary_character: bool = False,
        allow_narration: bool = True,
        model_override: Optional[str] = None,
        chat_id: Optional[str] = None,
        message_id: Optional[str] = None,
        turn: int = 1,
    ) -> DirectorDecisionResult:
        """Stage 3: Turn chaining check deciding who should take the next autonomous turn."""
        context_text = format_director_context(
            character_name=character_name,
            user_name=user_name,
            story_location=story_location,
            story_time=story_time,
            state_snapshot=state_snapshot,
            recent_messages=recent_messages,
            last_speaker=last_speaker,
        )
        available_agents = self._get_available_agents()
        questions = resolve_stage_questions(
            self.session,
            "chaining",
            available_agents=available_agents,
            has_secondary_character=has_secondary_character,
            allow_narration=allow_narration,
        )
        return await self._run_cascade(
            context_text=context_text,
            questions=questions,
            state_snapshot=state_snapshot,
            last_speaker=last_speaker,
            has_secondary_character=has_secondary_character,
            allow_narration=allow_narration,
            model_override=model_override,
            stage="chaining",
            chat_id=chat_id,
            message_id=message_id,
            turn=turn,
        )

    async def evaluate_scene(
        self,
        *,
        character_name: str = "Character",
        user_name: str = "User",
        story_location: Optional[str] = None,
        story_time: Optional[str] = None,
        state_snapshot: Optional[Dict[str, Any]] = None,
        recent_messages: Optional[List[Dict[str, str]]] = None,
        last_speaker: str = "user",
        has_secondary_character: bool = False,
        allow_image_generation: bool = True,
        allow_narration: bool = True,
        model_override: Optional[str] = None,
        chat_id: Optional[str] = None,
        message_id: Optional[str] = None,
        turn: int = 1,
    ) -> DirectorDecisionResult:
        """Unified Director evaluation across all questions for backward compatibility."""
        context_text = format_director_context(
            character_name=character_name,
            user_name=user_name,
            story_location=story_location,
            story_time=story_time,
            state_snapshot=state_snapshot,
            recent_messages=recent_messages,
            last_speaker=last_speaker,
        )
        available_agents = self._get_available_agents()
        # The playground asks the same questions the pipeline asks.
        #
        # It used to call `build_director_questions` — a third question list,
        # hardcoded and separate from both the stage builders and the
        # override system. So an override made in the LLM Studio's Laya
        # Questions tab had no effect on what the playground ran, and the
        # playground was the one place a user could try a change and see
        # nothing happen.
        #
        # The union of the three stages' RESOLVED questions is what the
        # playground means by "the whole workflow", and resolving them means
        # the user's overrides are in force.
        questions: List[Dict[str, Any]] = []
        seen_keys: set[str] = set()
        for stage in ("triage", "audit", "chaining"):
            for q in resolve_stage_questions(
                self.session,
                stage,
                available_agents=available_agents,
                has_secondary_character=has_secondary_character,
                allow_narration=allow_narration,
            ):
                if q["key"] in seen_keys:
                    continue
                seen_keys.add(q["key"])
                questions.append(q)
        return await self._run_cascade(
            context_text=context_text,
            questions=questions,
            state_snapshot=state_snapshot,
            last_speaker=last_speaker,
            has_secondary_character=has_secondary_character,
            allow_image_generation=allow_image_generation,
            allow_narration=allow_narration,
            model_override=model_override,
            stage="full",
            chat_id=chat_id,
            message_id=message_id,
            turn=turn,
        )
