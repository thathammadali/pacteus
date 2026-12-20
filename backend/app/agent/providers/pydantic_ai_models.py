"""Strict Pydantic v2 output models for Pydantic AI structured extraction (TRD §3, §3.6)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.semantic.extraction.schemas import DynamicExtractionOutput
from app.semantic.router.schemas import DomainRouterOutput


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# 1. intent_routing
IntentLabel = Literal[
    "task_or_commitment",
    "transaction",
    "goal",
    "event_report",
    "constitution_change",
    "history_question",
    "planning_help",
    "general_chat",
    "assistant_reply",
    "opportunity",
    "memory_management",
    "app_control_request",
    "focus_control",
    "reflection_request",
    "past_record",
    "profile_update",
    "core_check_in",
]


class IntentRoutingOutput(StrictModel):
    intents: list[IntentLabel] = Field(min_length=1)
    needs_clarification: bool


# 2. commitment_extraction
class CommitmentItem(StrictModel):
    kind: Literal[
        "commitment",
        "intention",
        "consideration",
        "task_update",
        "move_quadrant",
        "completion_report",
        "renegotiation",
        "cancellation",
    ]
    target_ref: str | None = Field(
        description=(
            "Short ref like 'T1' or 'P1' copied from context.open_tasks or "
            "context.pending_proposals when updating, moving, completing, or canceling "
            "an existing task; null only when creating a brand new task."
        ),
    )
    description: str
    due_phrase: str | None
    counterparty: str | None
    quadrant: Literal["do_now", "schedule", "delegate", "eliminate"] | None
    is_important: bool | None
    needs_clarification: bool


class CommitmentExtractionOutput(StrictModel):
    items: list[CommitmentItem]


# 3. finance_extraction
FinanceCategory = Literal[
    "freelance",
    "salary",
    "allowance",
    "groceries",
    "food",
    "transport",
    "education",
    "bills",
    "health",
    "shopping",
    "entertainment",
    "other",
]


class FinanceTransactionItem(StrictModel):
    operation: Literal["record", "correct"]
    type: Literal["income", "expense", "unclear"]
    amount_text: str | None
    currency: Literal["PKR", "USD", "EUR", "GBP"] | None
    category: FinanceCategory | None
    date_phrase: str | None
    needs_clarification: bool


class FinanceExtractionOutput(StrictModel):
    transactions: list[FinanceTransactionItem]


# 4. memory_extraction
class MemoryCandidate(StrictModel):
    category: Literal[
        "identity_preference",
        "project",
        "person_org",
        "event_decision",
        "reflection",
        "behavior_note",
    ]
    statement: str
    basis: Literal["user_stated", "user_hypothesis"]
    action: Literal["add", "update", "temporary_exception", "ask"]
    target_id: str | None


class MemoryExtractionOutput(StrictModel):
    memories: list[MemoryCandidate]


# 5. goal_extraction
class GoalCandidate(StrictModel):
    kind: Literal[
        "new_goal",
        "aspiration",
        "milestone_update",
        "milestone_added",
        "goal_change",
        "goal_paused",
        "goal_abandoned",
        "goal_completed",
    ]
    title: str
    target_phrase: str | None
    milestones: list[str]
    goal_id: str | None
    progress: Literal["complete", "partial"] | None


class GoalExtractionOutput(StrictModel):
    items: list[GoalCandidate]


# 6. constitution_interpretation
class ConstitutionInterpretationOutput(StrictModel):
    result: Literal["violation", "no_violation", "uncertain"]
    reason_code: Literal[
        "prohibited_act",
        "covered_by_exception",
        "mention_only",
        "no_prohibited_act",
        "content_unverified",
        "rule_ambiguous",
    ]


# 7. activity_interpretation
class ActivityInterpretationOutput(StrictModel):
    label: Literal[
        "on_task",
        "intentional_rest",
        "social_or_relationship",
        "possible_drift",
        "insufficient_evidence",
    ]
    ask_user: bool


# 8. core_evidence_classification
CoreSlug = Literal[
    "health",
    "honor",
    "credibility",
    "discipline",
    "wisdom",
    "mastery",
    "relationships",
    "financial_responsibility",
]


class CoreEvidenceLink(StrictModel):
    core: CoreSlug
    signal: Literal["positive", "negative", "unclear"]
    impact_scale: Literal["tiny", "minor", "moderate", "major", "transformative"] = "minor"


class CoreEvidenceClassificationOutput(StrictModel):
    links: list[CoreEvidenceLink]
    needs_more_info: bool


# 9. intervention_assessment (Level 4 deliberately impossible in schema)
class InterventionAssessmentOutput(StrictModel):
    level: Literal[0, 1, 2, 3]
    urgency: Literal["low", "medium", "high"]


# 10. intervention_message
class InterventionMessageOutput(StrictModel):
    message: str = Field(max_length=220)


# 11. next_action_recommendation
class NextActionRecommendationOutput(StrictModel):
    choice: str | None
    reason_code: str


class ContextOrgItem(StrictModel):
    name: str
    org_type: str | None
    role: str | None = Field(
        description=(
            "The USER's own role or position in this organization (e.g. 'President', "
            "'Secretary', 'undergraduate researcher'); null only if the user's own role is not mentioned. "
            "Never add 'User' as a person in `people`."
        )
    )


class ContextPersonItem(StrictModel):
    name: str = Field(description="Name of another person (NEVER 'User' or 'me').")
    role_or_relation: str | None = None
    organization_name: str | None = None
    relation_type: str | None = None
    notes: str | None = None


class ContextOngoingItem(StrictModel):
    name: str
    category: Literal["organization", "society", "project", "event", "initiative", "course", "other"]
    description: str | None = None
    associated_people: list[str]
    associated_orgs: list[str]


class ContextTaskUpdateItem(StrictModel):
    target_task_id: str | None = None
    target_proposal_id: str | None = None
    title: str | None = None
    description: str | None = None
    counterparty: str | None = None
    organization_name: str | None = None
    due_phrase: str | None = None
    quadrant: Literal["do_now", "schedule", "delegate", "eliminate"] | None = None
    is_important: bool | None = None
    is_urgent_override: bool | None = None
    subtasks: list[str] | None = None


class ContextSyncOutput(StrictModel):
    organizations: list[ContextOrgItem]
    people: list[ContextPersonItem]
    ongoing_items: list[ContextOngoingItem]
    task_updates: list[ContextTaskUpdateItem]


class ConstitutionRuleExtractionItem(StrictModel):
    title: str
    description: str
    rule_type: Literal["explicit_prohibition", "explicit_limit", "value_principle"]
    applications: list[str] = Field(default_factory=list)
    content_patterns: list[str] = Field(default_factory=list)
    trigger_mode: Literal["always", "during_focus", "when_urgent_due", "after_minutes"] = "always"
    grace_minutes: int = 0
    severity: Literal["low", "medium", "high"] = "medium"
    allow_close: bool = False
    exceptions: list[str] = Field(default_factory=list)


class OpportunityExtractionItem(StrictModel):
    action: Literal["create", "decide"]
    title: str
    description: str | None = None
    category: str = "learning"
    fit_assessment: Literal["strong", "possible", "weak", "misaligned"] = "possible"
    blockers: list[str] = Field(default_factory=list)
    decision: Literal["undecided", "pursue", "dismiss"] | None = None


class DecisionExtractionItem(StrictModel):
    action: Literal["create", "record_outcome"]
    title: str
    context: str = ""
    alternatives: list[str] = Field(default_factory=list)
    reasoning: str = ""
    expected_outcome: str | None = None
    actual_outcome: str | None = None
    lessons_learned: str | None = None


class HallRecordExtractionItem(StrictModel):
    kind: Literal["fame", "shame"]
    title: str
    description: str
    lesson: str | None = None


class MoralEventExtractionItem(StrictModel):
    title: str
    description: str
    polarity: Literal["positive", "negative", "unclear"] = "unclear"
    impact_scale: Literal["tiny", "minor", "moderate", "major", "transformative"] = "minor"
    reflection: str | None = None


class ProfileFieldsPatch(StrictModel):
    name: str | None = None
    age: int | None = None
    education: str | None = None
    occupation: str | None = None
    background: str | None = None
    interests: list[str] = Field(default_factory=list)
    personal_values: list[str] = Field(default_factory=list)


class ProfileUpdatesExtraction(StrictModel):
    profile_fields: ProfileFieldsPatch = Field(default_factory=ProfileFieldsPatch)
    personality_notes: list[str] = Field(default_factory=list)


class FocusActionExtractionItem(StrictModel):
    action: Literal["start", "end"]
    label: str


class FinancialGoalExtractionItem(StrictModel):
    title: str
    amount_text: str | None = None
    currency: str | None = None
    target_phrase: str | None = None


class OngoingConclusionExtractionItem(StrictModel):
    name: str
    outcome: Literal["completed", "cancelled", "abandoned", "concluded"]
    notes: str | None = None
    record_to_hall: bool = False


class StructuredRecordExtractionOutput(StrictModel):
    constitution_rules: list[ConstitutionRuleExtractionItem] = Field(default_factory=list)
    opportunities: list[OpportunityExtractionItem] = Field(default_factory=list)
    decisions: list[DecisionExtractionItem] = Field(default_factory=list)
    hall_records: list[HallRecordExtractionItem] = Field(default_factory=list)
    moral_events: list[MoralEventExtractionItem] = Field(default_factory=list)
    profile_updates: ProfileUpdatesExtraction = Field(default_factory=ProfileUpdatesExtraction)
    focus_actions: list[FocusActionExtractionItem] = Field(default_factory=list)
    financial_goals: list[FinancialGoalExtractionItem] = Field(default_factory=list)
    ongoing_conclusions: list[OngoingConclusionExtractionItem] = Field(default_factory=list)


# --- the agent (app/agent/core) ---------------------------------------------------------------------------------------
class AgentCall(StrictModel):
    tool: str = Field(max_length=80)
    args: dict[str, Any] = Field(default_factory=dict)


class AgentStepOutput(StrictModel):
    thought: str = Field(default="", max_length=600)
    calls: list[AgentCall] = Field(default_factory=list, max_length=8)
    then: Literal["reply", "continue"] = "reply"


class MemoryOp(StrictModel):
    op: Literal["add", "update", "forget"]
    fact: str = Field(default="", max_length=500)
    category: str = "identity_preference"
    ref: str = ""


class MemoryConsolidationOutput(StrictModel):
    ops: list[MemoryOp] = Field(default_factory=list, max_length=8)
    about: str = Field(default="", max_length=1500)


class MentorMessageOutput(StrictModel):
    send: bool = True
    message: str = Field(default="", max_length=600)


class CodeAuditOutput(StrictModel):
    verdict: Literal["safe", "unsure", "unsafe"]
    reason: str = Field(default="", max_length=400)


CAPABILITY_OUTPUT_MODELS: dict[str, type[BaseModel]] = {
    "intent_routing": IntentRoutingOutput,
    "commitment_extraction": CommitmentExtractionOutput,
    "finance_extraction": FinanceExtractionOutput,
    "memory_extraction": MemoryExtractionOutput,
    "goal_extraction": GoalExtractionOutput,
    "constitution_interpretation": ConstitutionInterpretationOutput,
    "activity_interpretation": ActivityInterpretationOutput,
    "core_evidence_classification": CoreEvidenceClassificationOutput,
    "intervention_assessment": InterventionAssessmentOutput,
    "intervention_message": InterventionMessageOutput,
    "next_action_recommendation": NextActionRecommendationOutput,
    "context_sync": ContextSyncOutput,
    "structured_record_extraction": StructuredRecordExtractionOutput,
    "domain_router": DomainRouterOutput,
    "dynamic_extraction": DynamicExtractionOutput,
    "agent_step": AgentStepOutput,
    "memory_consolidation": MemoryConsolidationOutput,
    "mentor_message": MentorMessageOutput,
    "code_audit": CodeAuditOutput,
}
