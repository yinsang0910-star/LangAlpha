"""Pydantic shapes of constraint assets (``policy``/``constraint`` kinds).

A constraint asset's ``structured`` payload is validated here:

    {
      "v": 1,
      "name": "Stop loss requires approval",
      "when": {"all": [
        {"indicator": "pnl_pct", "op": "<=", "value": -0.05, "unit": "ratio"}
      ]},
      "effect": "require_approval",
      "priority": 10,
      "reason": "Loss beyond 5% needs the owner's OK"
    }

Every field has a default: ``v=1``, ``name=""`` (the asset title is the
fallback label), ``when={"all": []}`` (always true), ``effect="allow"``,
``priority=0``, ``reason=""``. Unknown keys are refused so a misspelt field
does not silently change what a rule does.

A condition is one of: ``{"all": [cond, ...]}`` (empty is true),
``{"any": [cond, ...]}`` (empty is false), ``{"not": cond}``, or a leaf
``{"indicator": str, "op": "<=|<|==|!=|>|>=", "value": number|str|bool,
"unit": str?, "window": str?}``. Ordering operators require a numeric value.
An indicator is a key in the evaluation facts, or a dotted path into nested
objects; a missing fact makes the leaf false.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Effect = Literal["allow", "require_approval", "deny", "notify"]
Verdict = Literal["allow", "require_approval", "deny"]
Operator = Literal["<=", "<", "==", "!=", ">", ">="]
_ORDERING = frozenset({"<=", "<", ">", ">="})
_BOX_KEYS = frozenset({"all", "any", "not"})
_LEAF_KEYS = frozenset({"indicator", "op", "value", "unit", "window"})


class Condition(BaseModel):
    """One recursive condition node: all / any / not / leaf."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    all: list[Condition] | None = None
    any: list[Condition] | None = None
    not_: Condition | None = Field(default=None, alias="not")

    indicator: str | None = None
    op: Operator | None = None
    value: int | float | str | bool | None = None
    unit: str | None = None
    window: str | None = None

    @model_validator(mode="after")
    def _one_form(self) -> Condition:
        boxes = {
            "all": self.all is not None,
            "any": self.any is not None,
            "not": self.not_ is not None,
        }
        leaf = self.indicator is not None
        present = sum(boxes.values()) + int(leaf)
        if present != 1:
            raise ValueError(
                "a condition is exactly one of all, any, not, or an indicator leaf"
            )
        if leaf:
            if not self.indicator.strip():
                raise ValueError("indicator must not be blank")
            if self.op is None:
                raise ValueError("a leaf condition needs op")
            if self.value is None:
                raise ValueError("a leaf condition needs value")
            if self.op in _ORDERING and (
                isinstance(self.value, bool) or not isinstance(self.value, (int, float))
            ):
                raise ValueError(f"op {self.op!r} needs a numeric value")
        else:
            stray = sorted(k for k in _LEAF_KEYS if getattr(self, k) is not None)
            if stray:
                raise ValueError(
                    f"body condition cannot carry leaf fields: {', '.join(stray)}"
                )
        return self


Condition.model_rebuild()


class PolicySpec(BaseModel):
    """The validated ``structured`` payload of a ``policy``/``constraint`` asset."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    v: Literal[1] = 1
    name: str = ""
    when: Condition = Field(default_factory=lambda: Condition(all=[]))
    effect: Effect = "allow"
    priority: int = 0
    reason: str = ""


class MatchedPolicy(BaseModel):
    """One policy asset that matched scope and ``when``."""

    asset_id: str
    version: int
    effect: Effect
    priority: int
    reason: str


class PolicyEvaluation(BaseModel):
    """The outcome of evaluating the owner's active policies for one action."""

    verdict: Verdict
    matched: list[MatchedPolicy]
    reasons: list[str]
    input_digest: str


__all__ = [
    "Condition",
    "Effect",
    "MatchedPolicy",
    "Operator",
    "PolicyEvaluation",
    "PolicySpec",
    "Verdict",
]
