"""Typed Pydantic request/response schemas for Pacteus API v1."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- Health ---
class HealthOut(BaseModel):
    status: str
    database: str
    database_error: str | None = None
    database_logs: list[str] = Field(default_factory=list)
    cache_mode: str
    llm_available: bool
    llm_model: str
    llm_provider: str = ""
    llm_available_models: list[str] = Field(default_factory=list)
    llm_error: str | None = None
    embedding_error: str | None = None
    auth_required: bool = False
    authenticated: bool = True


# --- Chat & Proposals ---
class ChatMessageIn(BaseModel):
    conversation_id: str | None = None
    content: str = Field(min_length=1)
    kind: str | None = None
    title: str | None = None
    channel: str = "text"  # text | voice (voice replies are written to be spoken)


class ConversationCreateIn(BaseModel):
    kind: str = "custom"
    title: str | None = None


class MessageOut(ORMModel):
    id: str
    conversation_id: str
    role: str
    message_type: str = "assistant"
    content: str
    metadata_json: dict[str, Any]
    created_at: datetime


class ProposalOut(ORMModel):
    id: str
    conversation_id: str
    message_id: str
    command_type: str
    arguments_json: dict[str, Any]
    status: str
    rationale: str
    created_record_id: str | None = None
    revision_count: int = 1
    revision_history: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime
    resolved_at: datetime | None = None
    undoable: bool = False  # the assistant saved this itself (or it was approved) and it can be reversed

    @model_validator(mode="after")
    def _undo_flag(self) -> "ProposalOut":
        has = any(isinstance(e, dict) and "undo" in e for e in self.revision_history)
        self.undoable = has and self.status in ("auto_executed", "approved")
        # the change log itself stays on the server: it can be large and is of no use to a client
        self.revision_history = [{k: v for k, v in e.items() if k != "undo"} for e in self.revision_history if isinstance(e, dict) and ("version" in e or "undo" not in e)]
        return self


class ChatTurnOut(BaseModel):
    conversation_id: str
    user_message: MessageOut
    assistant_message: MessageOut
    proposals: list[ProposalOut]
    llm_offline: bool


class ConversationOut(ORMModel):
    id: str
    title: str
    kind: str = "general"
    daily_date: str | None = None
    is_protected: bool = False
    is_locked: bool = False
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class AgentPreferencesUpdateIn(BaseModel):
    response_length: str | None = None  # short | balanced | detailed
    include_references: bool | None = None
    tone: str | None = None
    proactivity: str | None = None
    custom_rules: list[str] | None = None


class OnboardingAnswerIn(BaseModel):
    question_id: str
    selected_value: str | None = None
    note: str | None = None


class OnboardingPersonaImportIn(BaseModel):
    raw_text: str | None = None
    persona: dict[str, Any] | None = None
    mark_onboarding_complete: bool = True


class DistractionRuleIn(BaseModel):
    title: str
    applications: list[str] = Field(default_factory=list)
    content_patterns: list[str] = Field(default_factory=list)
    trigger_mode: str = "always"  # always | during_focus | when_urgent_due | after_minutes
    grace_minutes: int = Field(default=0, ge=0, le=240)
    severity: str = "medium"
    exceptions: list[str] = Field(default_factory=list)
    allow_close: bool = False


class DistractionRuleUpdateIn(BaseModel):
    title: str | None = None
    applications: list[str] | None = None
    content_patterns: list[str] | None = None
    trigger_mode: str | None = None
    grace_minutes: int | None = Field(default=None, ge=0, le=240)
    severity: str | None = None
    exceptions: list[str] | None = None
    active: bool | None = None
    allow_close: bool | None = None


# --- Identity & Constitution ---
class ProfileOut(ORMModel):
    id: str
    name: str
    age: int | None = None
    education: str | None = None
    occupation: str | None = None
    background: str | None = None
    interests: list[str]
    personal_values: list[str]
    preferences: dict[str, Any]
    timezone: str
    default_currency: str
    updated_at: datetime


class ProfileUpdateIn(BaseModel):
    name: str | None = None
    age: int | None = None
    education: str | None = None
    occupation: str | None = None
    background: str | None = None
    interests: list[str] | None = None
    personal_values: list[str] | None = None
    preferences: dict[str, Any] | None = None
    timezone: str | None = None
    default_currency: str | None = None


class PersonalityNoteIn(BaseModel):
    kind: str = "user_confirmed"
    content: str
    provenance: str = "user_report"


class PersonalityNoteOut(ORMModel):
    id: str
    profile_id: str
    kind: str
    content: str
    provenance: str
    is_active: bool
    created_at: datetime


class ConstitutionRuleIn(BaseModel):
    title: str
    description: str
    rule_type: str = "explicit_prohibition"
    scope: dict[str, Any] = Field(default_factory=dict)
    exceptions: list[str] = Field(default_factory=list)
    severity: str = "medium"
    evaluation_mode: str = "immediate"
    user_approved: bool = True
    actor: str = "user"


class ConstitutionRuleUpdateIn(BaseModel):
    title: str | None = None
    description: str | None = None
    scope: dict[str, Any] | None = None
    exceptions: list[str] | None = None
    severity: str | None = None
    active: bool | None = None
    user_approved: bool | None = None
    change_reason: str = "updated"


class ConstitutionRuleOut(ORMModel):
    id: str
    title: str
    description: str
    rule_type: str
    scope: dict[str, Any]
    exceptions: list[str]
    severity: str
    evaluation_mode: str
    active: bool
    user_approved: bool
    version: int
    created_at: datetime
    updated_at: datetime


class ObservationCheckIn(BaseModel):
    app: str | None = None
    content: str | None = None
    exception_active: bool = False


# --- Cores ---
class CoreDefinitionOut(ORMModel):
    slug: str
    name: str
    meaning: str
    controls_strictness: bool


class CoreAssessmentOut(ORMModel):
    id: str
    core_slug: str
    rubric_version: str
    qualitative_state: str
    score: float = 0.0
    previous_score: float = 0.0
    delta: float = 0.0
    impact_scale: str = "minor"
    event_source: str = "user_report"
    summary: str
    strengths: list[str]
    areas_for_improvement: list[str]
    recommended_actions: list[str]
    confidence: str
    uncertainty_note: str
    assessed_at: datetime


class CoreCalibrateIn(BaseModel):
    target_score: float = Field(ge=-100.0, le=100.0)
    reason: str = Field(min_length=1)


class CoreSummaryOut(BaseModel):
    definition: CoreDefinitionOut
    latest_assessment: CoreAssessmentOut | None = None


class CoreAssessmentIn(BaseModel):
    core_slug: str
    summary: str
    qualitative_state: str = "steady"
    strengths: list[str] = Field(default_factory=list)
    areas_for_improvement: list[str] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)
    confidence: str = "moderate"
    uncertainty_note: str = ""
    evidence_summary: str | None = None
    evidence_source_type: str = "user_report"


class StrictnessStateOut(ORMModel):
    id: str
    current_level: int
    floor_level: int
    ceiling_level: int
    updated_at: datetime


class StrictnessBoundsIn(BaseModel):
    floor_level: int = Field(ge=1, le=3)
    ceiling_level: int = Field(ge=1, le=3)


class StrictnessAdjustIn(BaseModel):
    core_slug: str
    change: str  # declined | improved
    explanation: str = ""


# --- Tasks, Commitments, Matrix, Calendar ---
class SubtaskItem(BaseModel):
    title: str = Field(min_length=1)
    done: bool = False


class TaskIn(BaseModel):
    title: str
    kind: str = "task"
    description: str | None = None
    is_important: bool = False
    is_urgent_override: bool | None = None
    due_at: datetime | None = None
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None
    estimated_minutes: int | None = None
    counterparty: str | None = None
    person_id: str | None = None
    organization_id: str | None = None
    ongoing_item_id: str | None = None
    goal_id: str | None = None
    subtasks: list[SubtaskItem] = Field(default_factory=list)


class TaskUpdateIn(BaseModel):
    title: str | None = None
    description: str | None = None
    kind: str | None = None
    status: str | None = None
    is_important: bool | None = None
    is_urgent_override: bool | None = None
    due_at: datetime | None = None
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None
    estimated_minutes: int | None = None
    actual_minutes: int | None = None
    counterparty: str | None = None
    person_id: str | None = None
    organization_id: str | None = None
    ongoing_item_id: str | None = None
    goal_id: str | None = None
    subtasks: list[SubtaskItem] | None = None


class TaskOut(ORMModel):
    id: str
    title: str
    description: str | None = None
    kind: str
    status: str
    is_important: bool
    is_urgent_override: bool | None = None
    due_at: datetime | None = None
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None
    estimated_minutes: int | None = None
    actual_minutes: int | None = None
    counterparty: str | None = None
    person_id: str | None = None
    organization_id: str | None = None
    ongoing_item_id: str | None = None
    goal_id: str | None = None
    subtasks: list[SubtaskItem] = Field(default_factory=list)
    provenance: str
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class MatrixMoveIn(BaseModel):
    quadrant: str  # do_now | schedule | delegate | eliminate


class ReminderIn(BaseModel):
    title: str
    remind_at: datetime
    message: str | None = None
    urgency: str = "medium"  # low | medium | high
    recurrence: str | None = None
    task_id: str | None = None


class ReminderUpdateIn(BaseModel):
    title: str | None = None
    remind_at: datetime | None = None
    message: str | None = None
    urgency: str | None = None
    recurrence: str | None = None
    status: str | None = None


class ReminderSnoozeIn(BaseModel):
    minutes: int = Field(default=15, ge=1, le=10080)


class ReminderOut(ORMModel):
    id: str
    title: str
    message: str | None = None
    remind_at: datetime
    status: str
    urgency: str
    recurrence: str | None = None
    task_id: str | None = None
    source_conversation_id: str | None = None
    source_message_id: str | None = None
    triggered_at: datetime | None = None
    triggered_intervention_id: str | None = None
    created_at: datetime
    updated_at: datetime


# --- Goals, Ongoing, Opportunities ---
class MilestoneOut(ORMModel):
    id: str
    goal_id: str
    title: str
    verification_status: str
    due_at: datetime | None = None
    completed_at: datetime | None = None
    order_index: int


class GoalIn(BaseModel):
    title: str
    description: str | None = None
    motivation: str | None = None
    kind: str = "goal"
    target_date: datetime | None = None
    target_phrase: str | None = None
    milestones: list[str] = Field(default_factory=list)


class GoalUpdateIn(BaseModel):
    title: str | None = None
    description: str | None = None
    motivation: str | None = None
    kind: str | None = None
    status: str | None = None
    target_date: datetime | None = None
    target_phrase: str | None = None


class MilestoneCreateIn(BaseModel):
    title: str
    due_at: datetime | None = None


class GoalOut(ORMModel):
    id: str
    title: str
    description: str | None = None
    motivation: str | None = None
    kind: str
    status: str
    target_date: datetime | None = None
    target_phrase: str | None = None
    progress_percent: int
    provenance: str
    created_at: datetime
    milestones: list[MilestoneOut] = Field(default_factory=list)
    direction: str | None = None
    tasks_open: int = 0
    tasks_completed: int = 0
    minutes_invested: int = 0


class MilestoneStatusIn(BaseModel):
    verification_status: str
    actor: str = "user"


class OngoingItemIn(BaseModel):
    name: str
    description: str | None = None
    category: str = "project"
    expected_end_date: datetime | None = None
    goal_id: str | None = None
    milestone_id: str | None = None
    associated_people: list[str] = Field(default_factory=list)
    associated_orgs: list[str] = Field(default_factory=list)


class OngoingConcludeIn(BaseModel):
    outcome: str  # completed | cancelled | abandoned | concluded
    notes: str | None = None
    record_to_hall: bool = False


class OngoingItemOut(ORMModel):
    id: str
    name: str
    description: str | None = None
    category: str
    status: str
    start_date: datetime
    expected_end_date: datetime | None = None
    concluded_at: datetime | None = None
    conclusion_notes: str | None = None
    goal_id: str | None = None
    milestone_id: str | None = None
    associated_people: list[str]
    associated_orgs: list[str]


class OpportunityIn(BaseModel):
    title: str
    description: str | None = None
    category: str = "learning"
    fit_assessment: str = "possible"
    blockers: list[str] = Field(default_factory=list)
    deadline_at: datetime | None = None


class OpportunityOut(ORMModel):
    id: str
    title: str
    description: str | None = None
    category: str
    fit_assessment: str
    blockers: list[str]
    user_decision: str
    deadline_at: datetime | None = None
    created_at: datetime


# --- Finance ---
class TransactionIn(BaseModel):
    tx_type: str = "expense"
    amount_minor: int = Field(ge=0)
    currency: str = "PKR"
    category: str | None = None
    description: str = ""
    occurred_at: datetime | None = None
    operation: str = "record"
    corrected_transaction_id: str | None = None


class TransactionOut(ORMModel):
    id: str
    tx_type: str
    operation: str
    amount_minor: int
    currency: str
    category: str | None = None
    description: str
    occurred_at: datetime
    corrected_transaction_id: str | None = None
    is_superseded: bool
    needs_clarification: bool
    provenance: str


# --- Memory & History ---
class MemoryIn(BaseModel):
    category: str = "identity_preference"
    statement: str
    basis: str = "user_stated"
    action: str = "add"
    target_id: str | None = None


class MemoryOut(ORMModel):
    id: str
    category: str
    statement: str
    basis: str
    provenance: str
    status: str
    superseded_by_id: str | None = None
    valid_from: datetime
    valid_until: datetime | None = None
    created_at: datetime

    @computed_field
    @property
    def memory_type_label(self) -> str:
        from app.memory.service import get_memory_type_info

        return get_memory_type_info(self.category)[0]

    @computed_field
    @property
    def memory_scope(self) -> str:
        from app.memory.service import get_memory_type_info

        return get_memory_type_info(self.category)[1]


class FocusStartIn(BaseModel):
    label: str = "Focus Session"
    task_id: str | None = None


class FocusUpdateIn(BaseModel):
    action: str  # pause | resume | end
    elapsed_seconds: int | None = None
    interruption_note: str | None = None


class FocusSessionOut(ORMModel):
    id: str
    task_id: str | None = None
    label: str
    status: str
    started_at: datetime
    ended_at: datetime | None = None
    elapsed_seconds: int
    pause_count: int
    interruption_notes: list[str]


class MoralEventIn(BaseModel):
    title: str
    description: str
    provenance: str = "user_report"
    reflection: str | None = None


class DecisionIn(BaseModel):
    title: str
    context: str
    alternatives: list[str] = Field(default_factory=list)
    reasoning: str
    expected_outcome: str | None = None


class HallRecordIn(BaseModel):
    kind: str  # fame | shame
    title: str
    description: str
    lesson: str | None = None


# --- Interventions, Permissions & Events ---
class InterventionOut(ORMModel):
    id: str
    trigger_event_id: str | None = None
    rule_id: str | None = None
    category: str
    level: int
    urgency: str
    decision: str
    message: str
    explanation: str
    cooldown_decision: str
    lifecycle_state: str = "active"
    dedupe_key: str | None = None
    priority_score: float = 10.0
    is_critical: bool = False
    requires_response: bool = False
    message_id: str | None = None
    resolution_reason: str | None = None
    resolved_at: datetime | None = None
    version: int = 1
    history_json: list[dict[str, Any]] = Field(default_factory=list)
    source_context: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class InterventionFeedbackIn(BaseModel):
    response: str  # accepted | dismissed | postponed | challenged
    note: str | None = None


class PermissionGrantIn(BaseModel):
    action_type: str
    granted: bool
    auto_execute: bool = False
    allowlist: list[str] = Field(default_factory=list)
    target_scope: str | None = None


class PermissionGrantOut(ORMModel):
    id: str
    action_type: str
    target_scope: str | None = None
    granted: bool
    auto_execute: bool
    allowlist: list[str]
    updated_at: datetime


class ActivityEventIn(BaseModel):
    event_id: str | None = None
    source: str = "activitywatch"
    application: str
    window_title: str | None = None
    content_label: str | None = None
    duration_seconds: int = 0
    exception_active: bool = False
