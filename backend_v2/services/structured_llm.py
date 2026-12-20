"""Validated Structured LLM JSON helper with automatic 1-retry schema repair.

Used by the 3-Wave World Architect, Lore Overseer Judge, and Deep Lorebook
Expansion so fast / reasoning models (like deepseek-v4.1-flash) never silently
degrade to crude string fallbacks due to a malformed JSON quote, high RP
temperature, or artificial output token caps.
"""

from __future__ import annotations

import json
import re
from typing import Type, TypeVar

from pydantic import BaseModel, ValidationError as PydanticValidationError
from sqlmodel import Session

from core.pipeline_limits import STRUCTURED_LLM_MAX_REPAIRS, STRUCTURED_LLM_TIMEOUT_SECONDS
from infrastructure.logging import get_logger

logger = get_logger("structured_llm")

M = TypeVar("M", bound=BaseModel)


def _extract_json_block(raw: str) -> str:
    txt = (raw or "").strip()
    if not txt:
        return ""
    # Strip markdown code fences if present
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt, re.IGNORECASE)
    if m:
        txt = m.group(1).strip()
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end > start:
        return txt[start : end + 1]
    return txt


async def _call_structured_llm_with_status(
    session: Session,
    *,
    system_prompt: str,
    user_content: str,
    max_tokens: int | None = None,
    temperature: float = 0.25,
    timeout: float = STRUCTURED_LLM_TIMEOUT_SECONDS,
) -> tuple[str, str]:
    """Invoke the configured `world_onboarding` LLM and return `(text, engine_label)`."""
    from services.world_onboarding_service import _field_token_budget, _run_llm_completion

    budget = _field_token_budget(session, kind="world_onboarding", floor=max_tokens or 1024, cap=None)
    text, engine = await _run_llm_completion(
        session,
        kind="world_onboarding",
        system_prompt=system_prompt,
        user_content=user_content,
        max_output_tokens=budget,
        temperature=temperature,
        timeout=timeout,
    )
    return (text or "").strip(), str(engine or "")


async def _call_structured_llm(
    session: Session,
    *,
    system_prompt: str,
    user_content: str,
    max_tokens: int | None = None,
    temperature: float = 0.25,
    timeout: float = STRUCTURED_LLM_TIMEOUT_SECONDS,
) -> str:
    """Invoke the configured `world_onboarding` LLM using the provider's true output token limit."""
    text, _engine = await _call_structured_llm_with_status(
        session,
        system_prompt=system_prompt,
        user_content=user_content,
        max_tokens=max_tokens,
        temperature=temperature,
        timeout=timeout,
    )
    return text


async def run_structured_json(
    session: Session,
    *,
    schema_model: Type[M],
    system_prompt: str,
    user_content: str,
    max_tokens: int | None = None,
    temperature: float = 0.25,
    timeout: float = STRUCTURED_LLM_TIMEOUT_SECONDS,
    max_repairs: int = STRUCTURED_LLM_MAX_REPAIRS,
) -> M | None:
    """Call the LLM and validate its JSON output against `schema_model`, with 1 error-guided repair pass.

    Always respects the provider's full `max_output_tokens` (never artificially capped)
    and uses a low structured-extraction temperature so global RP temperature settings
    (e.g. 1.8) never corrupt JSON syntax on reasoning models. Skips schema-repair when
    the upstream call returned no text due to a provider error/timeout (avoiding a
    wasted second call into a 429 rate limit).
    """
    schema_hint = json.dumps(schema_model.model_json_schema(), ensure_ascii=False)
    full_system = (
        f"{system_prompt.strip()}\n\n"
        "OUTPUT CONTRACT: Return ONLY a single valid JSON object matching this schema "
        "(no markdown code fences, no commentary before or after the JSON):\n"
        f"{schema_hint}"
    )

    raw, engine = await _call_structured_llm_with_status(
        session,
        system_prompt=full_system,
        user_content=user_content,
        max_tokens=max_tokens,
        temperature=temperature,
        timeout=timeout,
    )
    if not raw and engine in ("error", "timeout", "heuristic"):
        logger.warning(
            "structured_llm_upstream_unavailable",
            schema=schema_model.__name__,
            engine=engine,
        )
        return None
    last_err = ""
    for attempt in range(max_repairs + 1):
        candidate = _extract_json_block(raw)
        try:
            parsed = json.loads(candidate)
            return schema_model.model_validate(parsed)
        except (json.JSONDecodeError, PydanticValidationError, TypeError, ValueError) as exc:
            last_err = str(exc)[:400]
            if attempt >= max_repairs:
                logger.warning(
                    "structured_llm_validation_failed",
                    schema=schema_model.__name__,
                    error=last_err,
                )
                return None
            # Error-guided repair pass
            repair_prompt = (
                "Fix the malformed JSON below so it strictly validates against the required schema. "
                "Return ONLY the corrected JSON object, no markdown fences or explanation."
            )
            repair_user = (
                f"Validation error:\n{last_err}\n\n"
                f"Previous invalid output:\n{(raw or '')[:12000]}"
            )
            raw, repair_engine = await _call_structured_llm_with_status(
                session,
                system_prompt=repair_prompt,
                user_content=repair_user,
                max_tokens=max_tokens,
                temperature=0.15,
                timeout=timeout,
            )
            if not raw and repair_engine in ("error", "timeout", "heuristic"):
                logger.warning(
                    "structured_llm_repair_upstream_unavailable",
                    schema=schema_model.__name__,
                    engine=repair_engine,
                )
                return None
    return None
