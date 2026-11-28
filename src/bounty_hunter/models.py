"""Pydantic data models for bounties, policy checks, gates, and circuit breakers."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

PolicyStatus = Literal["neutral", "disclose", "banned"]
ClaimModel = Literal["solve_first", "apply_first"]
BountyStatus = Literal[
    "scouted",
    "triaged",
    "active",
    "submitted",
    "merged",
    "closed",
    "disqualified",
]


class BountyCandidate(BaseModel):
    """Normalized representation of a bounty issue across all Phase 1 boards."""

    id: str = ""
    platform: str
    repo: str
    issue_number: int
    title: str
    url: str
    body: str = ""
    labels: list[str] = Field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    author: str = ""
    assignees: list[str] = Field(default_factory=list)
    comments_count: int = 0
    payout_usd: float | None = None
    payout_currency: str = "USD"
    payout_raw: str = ""
    payout_verified: bool = False
    claim_model: ClaimModel = "solve_first"
    competing_prs: int = 0
    attempt_comments: int = 0
    repo_stars: int = 0
    repo_language: str = ""
    default_branch: str = "main"
    policy_status: PolicyStatus = "neutral"
    policy_notes: str = ""
    pr_template_has_ai_question: bool = False
    stack_profile: str = "unknown"
    test_commands: list[str] = Field(default_factory=list)
    win_probability: float = 0.0
    effort_hours: float = 0.0
    ev_score: float = 0.0
    ev_breakdown: dict[str, float | str | bool] = Field(default_factory=dict)
    status: BountyStatus = "scouted"

    @model_validator(mode="after")
    def _ensure_id(self) -> BountyCandidate:
        if not self.id and self.repo and self.issue_number:
            self.id = f"{self.repo}#{self.issue_number}"
        return self


class PolicyCheck(BaseModel):
    """Result of scanning a repository's contribution and AI policies."""

    status: PolicyStatus = "neutral"
    notes: str = ""
    pr_template_has_ai_question: bool = False
    files_inspected: list[str] = Field(default_factory=list)


class StackDetection(BaseModel):
    """Result of detecting a repository's runtime stack and test commands."""

    stack_profile: str = "unknown"
    test_commands: list[str] = Field(default_factory=list)
    manifests_found: list[str] = Field(default_factory=list)


class GateDecision(BaseModel):
    """Result of enforcing submission guardrails prior to external GitHub writes."""

    allowed: bool
    requires_human_approval: bool
    reasons: list[str] = Field(default_factory=list)
    autonomy_mode: str


class CircuitBreakerState(BaseModel):
    """Persisted state of the safety circuit breaker."""

    tripped: bool
    consecutive_rejections: int
    maintainer_complaint: bool
    trip_reason: str | None = None
    updated_at: str
