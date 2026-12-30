"""Request and response models for the allocation planning API."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class AllocationPlanIn(BaseModel):
    total_capital: float = Field(gt=0)
    config: dict[str, Any] | None = None


class StrategyAllocationOut(BaseModel):
    name: str
    enabled: bool
    weight: float
    max_weight: float
    normalized_weight: float
    max_positions: int | None = None
    allocated_amount: float
    per_position_cap: float


class AllocationPlanOut(BaseModel):
    owner_id: str
    total_capital: float
    reserve_pct: float
    reserve_amount: float
    deployable_amount: float
    per_position_max_pct: float
    per_position_max_amount: float
    strategies: list[StrategyAllocationOut] = Field(default_factory=list)
    allocated_total: float
    total_with_reserve: float
    within_total_capital: bool


class AllocationConfigOut(BaseModel):
    config: dict[str, Any]
