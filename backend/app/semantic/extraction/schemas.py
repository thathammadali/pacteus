"""Compact strictly-typed structured output schemas for Stage 2 Dynamic Extraction."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


CoreSlugLiteral = Literal[
    "health",
    "honor",
    "credibility",
    "discipline",
    "wisdom",
    "mastery",
    "relationships",
    "financial_responsibility",
]


class CoreLinkCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    core: CoreSlugLiteral
    signal: Literal["positive", "negative", "unclear"]
    impact_scale: Literal["tiny", "minor", "moderate", "major", "transformative"] = "minor"


class CandidatePayload(BaseModel):
    """Flat, strictly-typed union payload compatible with constrained GBNF decoding."""

    model_config = ConfigDict(extra="forbid")

    # Common identity / naming / text
    title: str | None = None
    name: str | None = None
    description: str | None = None
    content: str | None = None
    statement: str | None = None
    summary: str | None = None
    target_ref: str | None = None
    kind: str | None = None
    category: str | None = None
    status: str | None = None

    # Present: tasks, reminders, commitments, matrix, focus, ongoing
    due_phrase: str | None = None
    remind_at_phrase: str | None = None
    target_phrase: str | None = None
    quadrant: Literal["do_now", "schedule", "delegate", "eliminate"] | None = None
    is_important: bool | None = None
    is_urgent_override: bool | None = None
    subtasks: list[str] = Field(default_factory=list)
    counterparty: str | None = None
    label: str | None = None
    outcome: str | None = None
    record_to_hall: bool | None = None

    # Relationships
    role_or_relation: str | None = None
    organization_name: str | None = None
    org_type: str | None = None
    role: str | None = None
    associated_people: list[str] = Field(default_factory=list)
    associated_orgs: list[str] = Field(default_factory=list)

    # Finance
    tx_type: Literal["income", "expense"] | None = None
    amount_text: str | None = None
    currency: str | None = None

    # Cores
    core_slug: CoreSlugLiteral | None = None
    target_score: float | None = None
    reason: str | None = None
    links: list[CoreLinkCandidate] = Field(default_factory=list)

    # Future: goals & milestones
    milestones: list[str] = Field(default_factory=list)

    # Rules: Constitution
    rule_type: Literal["explicit_prohibition", "explicit_limit", "value_principle"] | None = None
    applications: list[str] = Field(default_factory=list)
    content_patterns: list[str] = Field(default_factory=list)
    trigger_mode: Literal["always", "during_focus", "when_urgent_due", "after_minutes"] | None = None
    grace_minutes: int | None = None
    severity: Literal["low", "medium", "high"] | None = None
    allow_close: bool | None = None
    exceptions: list[str] = Field(default_factory=list)

    # Opportunities & Past history
    fit_assessment: Literal["strong", "possible", "weak", "misaligned"] | None = None
    blockers: list[str] = Field(default_factory=list)
    decision: Literal["undecided", "pursue", "dismiss"] | None = None
    context: str | None = None
    alternatives: list[str] = Field(default_factory=list)
    reasoning: str | None = None
    expected_outcome: str | None = None
    actual_outcome: str | None = None
    lessons_learned: str | None = None
    lesson: str | None = None
    polarity: Literal["positive", "negative", "unclear"] | None = None
    impact_scale: Literal["tiny", "minor", "moderate", "major", "transformative"] | None = None
    reflection: str | None = None

    # System
    target: str | None = None

    # Agent preferences
    response_length: Literal["short", "balanced", "detailed"] | None = None
    tone: str | None = None
    include_references: bool | None = None
    custom_rules: list[str] = Field(default_factory=list)

    # Profile fields
    user_name: str | None = None
    age: int | None = None
    education: str | None = None
    occupation: str | None = None
    background: str | None = None
    interests: list[str] = Field(default_factory=list)
    personal_values: list[str] = Field(default_factory=list)
    timezone: str | None = None
    default_currency: str | None = None

    # Memory metadata & clarification slots
    memory_basis: Literal["user_stated", "inferred"] | None = None
    missing_fields: list[str] = Field(default_factory=list)


class ExtractionCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capability_id: str
    operation: str
    evidence: str = Field(description="Exact substring or grounded paraphrase directly from the user message.")
    disposition: Literal["PROPOSE", "CLARIFY"] = "PROPOSE"
    clarification_question: str | None = None
    payload: CandidatePayload = Field(default_factory=CandidatePayload)


class DynamicExtractionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["PROPOSE", "NO_ACTION", "CLARIFY"]
    clarification_question: str | None = None
    candidates: list[ExtractionCandidate] = Field(default_factory=list)
