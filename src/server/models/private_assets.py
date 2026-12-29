"""Request and response models for the owner's private assets."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

AssetKind = Literal[
    "principle",
    "framework_rule",
    "framework",
    "parameter_threshold",
    "parameter",
    "strategy_version",
    "hypothesis",
    "review_case",
    "review",
    "private_note",
    "note",
    "constraint",
    "policy",
]
VersionStatus = Literal[
    "candidate", "approved", "rejected", "active", "superseded", "expired"
]


class ProposalIn(BaseModel):
    """A proposal: a new asset when ``asset_id`` is absent, else a new candidate
    version of that asset. Proposals never take effect before approval."""

    kind: AssetKind | None = None
    title: str = Field(min_length=1, max_length=500)
    body: str = ""
    structured: dict[str, Any] = Field(default_factory=dict)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    scope: dict[str, Any] = Field(default_factory=dict)
    change_reason: str | None = None
    effective_from: datetime | None = None
    effective_to: datetime | None = None


class RevisionIn(ProposalIn):
    """A candidate version proposed on an existing asset."""


class ApproveIn(BaseModel):
    version_no: int | None = Field(default=None, ge=1)
    effective_from: datetime | None = None
    effective_to: datetime | None = None


class RejectIn(BaseModel):
    version_no: int | None = Field(default=None, ge=1)
    reason: str | None = None


class RollbackIn(BaseModel):
    to_version_no: int = Field(ge=1)
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    reason: str | None = None


class UsageIn(BaseModel):
    version_no: int | None = Field(default=None, ge=1)
    used_by: str = Field(min_length=3, max_length=500)
    context: dict[str, Any] = Field(default_factory=dict)
    outcome: dict[str, Any] = Field(default_factory=dict)
    used_at: datetime | None = None


class VersionOut(BaseModel):
    asset_id: str
    version_no: int
    title: str
    body: str
    structured: dict[str, Any]
    content_hash: str
    parent_version_no: int | None
    change_reason: str | None
    evidence: list[Any]
    status: VersionStatus
    changed_by: str
    approved_by: str | None
    approved_at: datetime | None
    effective_from: datetime | None
    effective_to: datetime | None
    created_at: datetime


class AssetOut(BaseModel):
    asset_id: str
    owner_id: str
    kind: AssetKind
    title: str
    status: str
    current_version_no: int
    created_by: str
    effective_from: datetime | None
    effective_to: datetime | None
    scope: dict[str, Any]
    created_at: datetime
    updated_at: datetime
    version: VersionOut


class AssetListOut(BaseModel):
    assets: list[AssetOut]


class VersionListOut(BaseModel):
    versions: list[VersionOut]


class EventOut(BaseModel):
    event_id: int
    event: str
    detail: dict[str, Any]
    actor: str
    at: datetime


class EventListOut(BaseModel):
    events: list[EventOut]


class UsageOut(BaseModel):
    usage_id: int
    asset_id: str
    version_no: int
    used_by: str
    context: dict[str, Any]
    outcome: dict[str, Any]
    used_at: datetime


__all__ = [
    "ApproveIn",
    "AssetKind",
    "AssetListOut",
    "AssetOut",
    "EventListOut",
    "EventOut",
    "ProposalIn",
    "RejectIn",
    "RevisionIn",
    "RollbackIn",
    "UsageIn",
    "UsageOut",
    "VersionListOut",
    "VersionOut",
]
