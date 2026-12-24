"""The model can propose operations, never an arbitrary state patch or a causal link."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.pipeline_limits import WORLD_DECISION_MAX_OPERATIONS
from services.timeline_state import NpcPlan


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class PlaceChange(_Strict):
    status: str = Field(min_length=1, max_length=80)
    summary: str = Field(max_length=240)


class Thread(_Strict):
    id: str = Field(min_length=1, max_length=64)
    summary: str = Field(min_length=1, max_length=220)
    scope: Literal["local", "faction", "world"] = "local"
    due_day: int | None = Field(None, ge=1)
    due_tick: int | None = Field(None, ge=0)
    deadline_label: str | None = None


class Relationship(_Strict):
    stage: str = Field(min_length=1, max_length=48)
    impression: str = Field(max_length=180)
    last_shift_reason: str = Field(max_length=140)
    trust: int | None = Field(None, ge=0, le=100)
    affection: int | None = Field(None, ge=0, le=100)
    tension: int | None = Field(None, ge=0, le=100)
    affinity: int | None = Field(None, ge=0, le=100)


_VALUES = {"change_place": PlaceChange, "open_thread": Thread, "set_relationship": Relationship, "plan": NpcPlan}
_REQUIRED = {
    "inspect": {"object_id"},
    "take": {"object_id"},
    "drop": {"object_id"},
    "break": {"object_id"},
    "repair": {"object_id"},
    "give": {"object_id", "target_id"},
    "tell": {"thread_id", "target_id"},
    "arrive": {"location_id"},
    "leave": {"location_id"},
    "change_place": {"location_id", "value"},
    "open_thread": {"value"},
    "resolve_thread": {"thread_id"},
    "set_relationship": {"target_id", "value"},
    "plan": {"value"},
}


class Operation(_Strict):
    action: Literal[
        "inspect",
        "take",
        "drop",
        "give",
        "break",
        "repair",
        "tell",
        "arrive",
        "leave",
        "change_place",
        "open_thread",
        "resolve_thread",
        "set_relationship",
        "plan",
    ]
    actor_id: str = Field(min_length=1)
    object_id: str | None = Field(None, min_length=1)
    target_id: str | None = Field(None, min_length=1)
    thread_id: str | None = Field(None, min_length=1)
    location_id: str | None = Field(None, min_length=1)
    value: PlaceChange | Thread | Relationship | NpcPlan | None = None

    @model_validator(mode="after")
    def check_shape(self):
        fields = set(self.model_dump(exclude_none=True)) - {"actor_id", "action"}
        if fields != _REQUIRED[self.action]:
            raise ValueError("Provide only the required targets for this action.")
        if self.action in _VALUES and not isinstance(self.value, _VALUES[self.action]):
            raise ValueError("This value does not describe the proposed operation.")
        return self


class PlanResult(_Strict):
    id: str = Field(min_length=1)
    outcome: Literal["completed", "missed"]


class Conflict(_Strict):
    field: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=420)


class TurnDecision(_Strict):
    operations: list[Operation] = Field(max_length=WORLD_DECISION_MAX_OPERATIONS)
    plan_results: list[PlanResult]
    risk: float = Field(ge=0, le=1)
    difficulty: int = Field(ge=1, le=5)
    conflicts: list[Conflict]
    outcome: Literal["success", "complication", "failure"] | None = None
