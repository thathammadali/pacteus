"""Canonical relational ORM models for Pacteus (SQLite & PostgreSQL compatible)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.infrastructure.db import Base, new_id, utc_now


from pgvector.sqlalchemy import Vector as PgVector


class PortableVector(TypeDecorator):
    """Stores PostgreSQL pgvector Vector(dim) natively and normalizes values to Python list[float]."""

    impl = PgVector
    cache_ok = True
    comparator_factory = PgVector.Comparator

    def __init__(self, dim: int = 768) -> None:
        super().__init__(dim)
        self.dim = dim

    def load_dialect_impl(self, dialect: Any) -> Any:
        return dialect.type_descriptor(PgVector(self.dim))

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        return [float(x) for x in value]

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        return [float(x) for x in value]


# ---------------------------------------------------------------------------
# Identity & Policy
# ---------------------------------------------------------------------------


class UserProfile(Base):
    __tablename__ = "user_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), default="User")
    age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    education: Mapped[str | None] = mapped_column(String(255), nullable=True)
    occupation: Mapped[str | None] = mapped_column(String(255), nullable=True)
    background: Mapped[str | None] = mapped_column(Text, nullable=True)
    interests: Mapped[list[str]] = mapped_column(JSON, default=list)
    personal_values: Mapped[list[str]] = mapped_column(JSON, default=list)
    preferences: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Karachi")
    default_currency: Mapped[str] = mapped_column(String(12), default="PKR")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class PersonalityDescription(Base):
    __tablename__ = "personality_descriptions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    profile_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_profiles.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32))  # user_confirmed | inferred
    content: Mapped[str] = mapped_column(Text)
    provenance: Mapped[str] = mapped_column(String(64), default="user_report")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class ConstitutionRule(Base):
    __tablename__ = "constitution_rules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    rule_type: Mapped[str] = mapped_column(String(40))  # explicit_prohibition|explicit_limit|commitment_rule|value_principle|goal_priority
    scope: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    exceptions: Mapped[list[str]] = mapped_column(JSON, default=list)
    severity: Mapped[str] = mapped_column(String(24), default="medium")  # low|medium|high
    evaluation_mode: Mapped[str] = mapped_column(String(32), default="immediate")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    user_approved: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    versions: Mapped[list[ConstitutionRuleVersion]] = relationship(back_populates="rule", cascade="all, delete-orphan")


class ConstitutionRuleVersion(Base):
    __tablename__ = "constitution_rule_versions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    rule_id: Mapped[str] = mapped_column(String(36), ForeignKey("constitution_rules.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)
    change_reason: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    rule: Mapped[ConstitutionRule] = relationship(back_populates="versions")


class PermissionGrant(Base):
    __tablename__ = "permission_grants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    action_type: Mapped[str] = mapped_column(String(64), index=True)
    target_scope: Mapped[str | None] = mapped_column(String(128), nullable=True)
    granted: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_execute: Mapped[bool] = mapped_column(Boolean, default=False)
    allowlist: Mapped[list[str]] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class StrictnessState(Base):
    __tablename__ = "strictness_state"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    current_level: Mapped[int] = mapped_column(Integer, default=2)
    floor_level: Mapped[int] = mapped_column(Integer, default=1)
    ceiling_level: Mapped[int] = mapped_column(Integer, default=3)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class StrictnessAdjustment(Base):
    __tablename__ = "strictness_adjustments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    previous_level: Mapped[int] = mapped_column(Integer)
    new_level: Mapped[int] = mapped_column(Integer)
    core_slug: Mapped[str] = mapped_column(String(32))
    rubric_version: Mapped[str] = mapped_column(String(32), default="v1.0")
    explanation: Mapped[str] = mapped_column(Text)
    rollback_path: Mapped[str] = mapped_column(String(255), default="POST /api/v1/cores/strictness/rollback")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


# ---------------------------------------------------------------------------
# People & Finance
# ---------------------------------------------------------------------------


class Person(Base):
    __tablename__ = "people"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(150), index=True)
    role_or_relation: Mapped[str | None] = mapped_column(String(150), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    provenance: Mapped[str] = mapped_column(String(64), default="user_report")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(150), index=True)
    org_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    role: Mapped[str | None] = mapped_column(String(150), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


# ---------------------------------------------------------------------------
# Planning & Execution
# ---------------------------------------------------------------------------


class Goal(Base):
    __tablename__ = "goals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    motivation: Mapped[str | None] = mapped_column(Text, nullable=True)
    kind: Mapped[str] = mapped_column(String(32), default="goal")  # goal | aspiration
    status: Mapped[str] = mapped_column(String(32), default="active")  # active|paused|completed|abandoned
    target_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    target_phrase: Mapped[str | None] = mapped_column(String(120), nullable=True)
    progress_percent: Mapped[int] = mapped_column(Integer, default=0)
    provenance: Mapped[str] = mapped_column(String(64), default="user_report")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    milestones: Mapped[list[Milestone]] = relationship(back_populates="goal", cascade="all, delete-orphan")


class Milestone(Base):
    __tablename__ = "milestones"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    goal_id: Mapped[str] = mapped_column(String(36), ForeignKey("goals.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(255))
    verification_status: Mapped[str] = mapped_column(String(32), default="unverified")  # unverified|probable_complete|verified_complete
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    order_index: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    goal: Mapped[Goal] = relationship(back_populates="milestones")


class GoalDependency(Base):
    __tablename__ = "goal_dependencies"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    goal_id: Mapped[str] = mapped_column(String(36), ForeignKey("goals.id", ondelete="CASCADE"))
    depends_on_goal_id: Mapped[str] = mapped_column(String(36), ForeignKey("goals.id", ondelete="CASCADE"))


class OngoingItem(Base):
    __tablename__ = "ongoing_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str] = mapped_column(String(64), default="project")  # project|academic|organization|leadership|initiative|event|commitment
    status: Mapped[str] = mapped_column(String(32), default="active")  # active|completed|cancelled|abandoned|concluded
    start_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expected_end_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    concluded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    conclusion_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    goal_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("goals.id", ondelete="SET NULL"), nullable=True)
    milestone_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("milestones.id", ondelete="SET NULL"), nullable=True)
    associated_people: Mapped[list[str]] = mapped_column(JSON, default=list)
    associated_orgs: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class Task(Base):
    """Single source of truth for tasks, commitments, calendar blocks, and Eisenhower Matrix items."""

    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    kind: Mapped[str] = mapped_column(String(32), default="task")  # task | commitment | event
    status: Mapped[str] = mapped_column(String(32), default="open")  # open | in_progress | completed | renegotiated | cancelled
    is_important: Mapped[bool] = mapped_column(Boolean, default=False)
    is_urgent_override: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scheduled_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scheduled_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    estimated_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actual_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    counterparty: Mapped[str | None] = mapped_column(String(150), nullable=True)
    person_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("people.id", ondelete="SET NULL"), nullable=True)
    organization_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True)
    ongoing_item_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("ongoing_items.id", ondelete="SET NULL"), nullable=True)
    goal_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("goals.id", ondelete="SET NULL"), nullable=True)
    milestone_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("milestones.id", ondelete="SET NULL"), nullable=True)
    provenance: Mapped[str] = mapped_column(String(64), default="user_report")
    source_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    subtasks: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class Opportunity(Base):
    __tablename__ = "opportunities"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str] = mapped_column(String(64), default="learning")
    fit_assessment: Mapped[str] = mapped_column(String(32), default="possible")  # strong|possible|poor|insufficient_info
    blockers: Mapped[list[str]] = mapped_column(JSON, default=list)
    user_decision: Mapped[str] = mapped_column(String(32), default="undecided")  # undecided|pursue|dismiss
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


# ---------------------------------------------------------------------------
# Finance
# ---------------------------------------------------------------------------


class FinancialTransaction(Base):
    __tablename__ = "financial_transactions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tx_type: Mapped[str] = mapped_column(String(24))  # income | expense | unclear
    operation: Mapped[str] = mapped_column(String(24), default="record")  # record | correct
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(12), default="PKR")
    category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    corrected_transaction_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("financial_transactions.id", ondelete="SET NULL"), nullable=True
    )
    is_superseded: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_clarification: Mapped[bool] = mapped_column(Boolean, default=False)
    provenance: Mapped[str] = mapped_column(String(64), default="user_report")
    source_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class FinancialGoal(Base):
    __tablename__ = "financial_goals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(200))
    target_amount_minor: Mapped[int] = mapped_column(BigInteger)
    current_amount_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    currency: Mapped[str] = mapped_column(String(12), default="PKR")
    target_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


# ---------------------------------------------------------------------------
# Conversation, Memory, Evidence, History & Cores
# ---------------------------------------------------------------------------


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        Index(
            "uq_conversations_daily_per_date",
            "kind",
            "daily_date",
            unique=True,
            postgresql_where=text("kind = 'daily' AND daily_date IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(200), default="Pacteus Chat")
    kind: Mapped[str] = mapped_column(
        String(32), default="custom"
    )  # daily | onboarding | planning | learning | working | reflection | custom
    daily_date: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    is_protected: Mapped[bool] = mapped_column(Boolean, default=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(String(36), ForeignKey("conversations.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(24))  # user | assistant | system
    message_type: Mapped[str] = mapped_column(String(24), default="assistant")  # user | assistant | intervention
    content: Mapped[str] = mapped_column(Text)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class CommandProposal(Base):
    __tablename__ = "command_proposals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(String(36), ForeignKey("conversations.id", ondelete="CASCADE"))
    message_id: Mapped[str] = mapped_column(String(36), ForeignKey("messages.id", ondelete="CASCADE"))
    command_type: Mapped[str] = mapped_column(String(64))
    arguments_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="pending_approval")  # pending_approval|needs_clarification|approved|rejected|auto_executed
    rationale: Mapped[str] = mapped_column(Text, default="")
    created_record_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    revision_count: Mapped[int] = mapped_column(Integer, default=1)
    revision_history: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MemoryItem(Base):
    __tablename__ = "memory_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    category: Mapped[str] = mapped_column(String(64))
    statement: Mapped[str] = mapped_column(Text)
    basis: Mapped[str] = mapped_column(String(32), default="user_stated")  # user_stated | user_hypothesis
    provenance: Mapped[str] = mapped_column(String(64), default="user_report")
    status: Mapped[str] = mapped_column(String(32), default="active")  # active | superseded | conflict_pending | archived
    superseded_by_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    embedding: Mapped[list[float] | None] = mapped_column(PortableVector(768), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class EvidenceRecord(Base):
    __tablename__ = "evidence_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    evidence_type: Mapped[str] = mapped_column(String(64))
    source_type: Mapped[str] = mapped_column(String(64))  # user_report|direct_observation|imported_record|assistant_inference|user_confirmed_inference
    source_record_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    summary: Mapped[str] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    user_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    confidence: Mapped[float | None] = mapped_column(nullable=True)
    related_entities: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    privacy_class: Mapped[str] = mapped_column(String(32), default="personal")


class ActivityObservation(Base):
    __tablename__ = "activity_observations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source: Mapped[str] = mapped_column(String(64), default="manual")
    application: Mapped[str] = mapped_column(String(150))
    window_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_label: Mapped[str | None] = mapped_column(String(150), nullable=True)
    duration_seconds: Mapped[int] = mapped_column(Integer, default=0)
    interpretation_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provenance: Mapped[str] = mapped_column(String(64), default="direct_observation")
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class FocusSession(Base):
    __tablename__ = "focus_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    label: Mapped[str] = mapped_column(String(200), default="Focus Session")
    status: Mapped[str] = mapped_column(String(24), default="active")  # active | paused | ended
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    elapsed_seconds: Mapped[int] = mapped_column(Integer, default=0)
    pause_count: Mapped[int] = mapped_column(Integer, default=0)
    interruption_notes: Mapped[list[str]] = mapped_column(JSON, default=list)


class MoralEvent(Base):
    __tablename__ = "moral_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    provenance: Mapped[str] = mapped_column(String(64), default="user_report")
    reflection: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class DecisionRecord(Base):
    __tablename__ = "decision_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(200))
    context: Mapped[str] = mapped_column(Text)
    alternatives: Mapped[list[str]] = mapped_column(JSON, default=list)
    reasoning: Mapped[str] = mapped_column(Text)
    expected_outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    actual_outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome_polarity: Mapped[str | None] = mapped_column(String(24), nullable=True)  # positive | negative | mixed
    lessons_learned: Mapped[str | None] = mapped_column(Text, nullable=True)
    wisdom_delta: Mapped[float | None] = mapped_column(Float, nullable=True)
    outcome_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class HallRecord(Base):
    __tablename__ = "hall_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(16))  # fame | shame
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    lesson: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class CoreDefinition(Base):
    __tablename__ = "core_definitions"

    slug: Mapped[str] = mapped_column(String(48), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    meaning: Mapped[str] = mapped_column(Text)
    controls_strictness: Mapped[bool] = mapped_column(Boolean, default=False)


class CoreAssessment(Base):
    __tablename__ = "core_assessments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    core_slug: Mapped[str] = mapped_column(String(48), ForeignKey("core_definitions.slug", ondelete="CASCADE"))
    rubric_version: Mapped[str] = mapped_column(String(32), default="v1.0")
    qualitative_state: Mapped[str] = mapped_column(String(48), default="steady")
    score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    previous_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    delta: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    impact_scale: Mapped[str] = mapped_column(String(24), default="minor", nullable=False)
    event_source: Mapped[str] = mapped_column(String(64), default="user_report", nullable=False)
    summary: Mapped[str] = mapped_column(Text)
    strengths: Mapped[list[str]] = mapped_column(JSON, default=list)
    areas_for_improvement: Mapped[list[str]] = mapped_column(JSON, default=list)
    recommended_actions: Mapped[list[str]] = mapped_column(JSON, default=list)
    confidence: Mapped[str] = mapped_column(String(32), default="moderate")
    uncertainty_note: Mapped[str] = mapped_column(Text, default="")
    assessed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    evidence_links: Mapped[list[CoreAssessmentEvidence]] = relationship(
        back_populates="assessment", cascade="all, delete-orphan"
    )


class CoreAssessmentEvidence(Base):
    __tablename__ = "core_assessment_evidence"
    __table_args__ = (UniqueConstraint("assessment_id", "evidence_id", name="uq_assessment_evidence"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    assessment_id: Mapped[str] = mapped_column(String(36), ForeignKey("core_assessments.id", ondelete="CASCADE"))
    evidence_id: Mapped[str] = mapped_column(String(36), ForeignKey("evidence_records.id", ondelete="CASCADE"))
    core_interpretation: Mapped[str] = mapped_column(Text, default="")

    assessment: Mapped[CoreAssessment] = relationship(back_populates="evidence_links")


# ---------------------------------------------------------------------------
# Runtime, Events, Interventions & Audit
# ---------------------------------------------------------------------------


class DomainEvent(Base):
    __tablename__ = "domain_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    event_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    event_type: Mapped[str] = mapped_column(String(80), index=True)
    source: Mapped[str] = mapped_column(String(64))
    subject_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Intervention(Base):
    __tablename__ = "interventions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    trigger_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rule_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    category: Mapped[str] = mapped_column(String(64), default="general")
    level: Mapped[int] = mapped_column(Integer, default=1)  # 0..4
    urgency: Mapped[str] = mapped_column(String(24), default="low")
    decision: Mapped[str] = mapped_column(String(32), default="notify")  # ignore|record|queue|notify|suppress|request_approval
    message: Mapped[str] = mapped_column(Text)
    explanation: Mapped[str] = mapped_column(Text, default="")
    cooldown_decision: Mapped[str] = mapped_column(String(64), default="allowed")
    source_context: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    lifecycle_state: Mapped[str] = mapped_column(String(24), default="active", index=True)  # pending|active|updated|resolved|superseded|dismissed
    dedupe_key: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    priority_score: Mapped[float] = mapped_column(Float, default=10.0)
    is_critical: Mapped[bool] = mapped_column(Boolean, default=False)
    requires_response: Mapped[bool] = mapped_column(Boolean, default=False)
    message_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True)
    resolution_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    history_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class InterventionFeedback(Base):
    __tablename__ = "intervention_feedback"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    intervention_id: Mapped[str] = mapped_column(String(36), ForeignKey("interventions.id", ondelete="CASCADE"))
    response: Mapped[str] = mapped_column(String(32))  # accepted|dismissed|postponed|challenged
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class CooldownEntry(Base):
    __tablename__ = "cooldown_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    cooldown_key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class ActionAudit(Base):
    __tablename__ = "action_audits"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    action: Mapped[str] = mapped_column(String(80), index=True)
    actor: Mapped[str] = mapped_column(String(64), default="system")
    target: Mapped[str | None] = mapped_column(String(150), nullable=True)
    allowed: Mapped[bool] = mapped_column(Boolean, default=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Relationship(Base):
    __tablename__ = "relationships"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    person_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("people.id", ondelete="CASCADE"), nullable=True)
    organization_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True)
    relation_type: Mapped[str] = mapped_column(String(64), default="collaborator")
    context_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    provenance: Mapped[str] = mapped_column(String(64), default="user_report")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class InterventionCandidate(Base):
    """Full traceable decision record per TRD §6.5."""

    __tablename__ = "intervention_candidates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    trigger_event_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    rule_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    context_summary: Mapped[str] = mapped_column(Text, default="")
    evaluation_factors: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    confidence: Mapped[float] = mapped_column(default=1.0)
    decision: Mapped[str] = mapped_column(String(32))  # ignore|record|queue|notify|suppress|request_approval
    chosen_level: Mapped[int] = mapped_column(Integer, default=0)
    urgency: Mapped[str] = mapped_column(String(24), default="low")
    cooldown_decision: Mapped[str] = mapped_column(String(120), default="allowed")
    intervention_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("interventions.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class WorkflowRecord(Base):
    """Durable workflow persistence surviving restarts (TRD §7.3)."""

    __tablename__ = "workflows"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workflow_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    correlation_id: Mapped[str] = mapped_column(String(64), default=new_id)
    workflow_type: Mapped[str] = mapped_column(String(80), index=True)
    version: Mapped[str] = mapped_column(String(24), default="1.0")
    status: Mapped[str] = mapped_column(String(32), default="running")  # running|waiting_signal|waiting_timer|completed|failed|cancelled|compensated
    current_step: Mapped[str] = mapped_column(String(80), default="init")
    record_refs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    state_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    pending_approval: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    completed_idempotency_keys: Mapped[list[str]] = mapped_column(JSON, default=list)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, default=3)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    timeout_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class ScheduledJob(Base):
    """Durable recurring/scheduled job registry with explicit catch-up policy (TRD §16)."""

    __tablename__ = "scheduled_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_key: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    job_type: Mapped[str] = mapped_column(String(64))
    interval_minutes: Mapped[int] = mapped_column(Integer, default=60)
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Karachi")
    catch_up_policy: Mapped[str] = mapped_column(String(32), default="summarize")  # expire|summarize|run_once
    stale_after_minutes: Mapped[int] = mapped_column(Integer, default=120)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str] = mapped_column(String(40), default="scheduled")
    missed_runs_summarized: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class AppSettings(Base):
    """User-controlled monitoring, privacy, quiet hours, and emergency override settings."""

    __tablename__ = "app_settings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    monitoring_paused: Mapped[bool] = mapped_column(Boolean, default=False)
    emergency_override: Mapped[bool] = mapped_column(Boolean, default=False)
    quiet_hours_start: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 0..23 local hour
    quiet_hours_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    activitywatch_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    activitywatch_url: Mapped[str] = mapped_column(String(255), default="http://localhost:5600")
    screenpipe_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    screenpipe_url: Mapped[str] = mapped_column(String(255), default="http://localhost:3030")
    denied_apps: Mapped[list[str]] = mapped_column(
        JSON,
        default=lambda: ["1password", "keepassxc", "bitwarden", "gnome-keyring", "private browsing"],
    )
    retention_days: Mapped[int] = mapped_column(Integer, default=90)
    daily_greeting_last_date: Mapped[str | None] = mapped_column(String(16), nullable=True)
    floating_max_width: Mapped[int] = mapped_column(Integer, default=560)
    floating_max_height: Mapped[int] = mapped_column(Integer, default=760)
    intervention_mode: Mapped[str] = mapped_column(String(16), default="balanced")  # rapid | balanced | smooth
    last_backup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    jwt_secret: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class LLMConfig(Base):
    """Single-row store for the model-provider selection and API keys.

    Kept out of `app_settings` on purpose: that table is exported and described to the semantic layer, and this one
    holds secrets. It is never part of exports, prompts or API responses (keys are write-only)."""

    __tablename__ = "llm_config"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default="default")
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class DeferredObligation(Base):
    """Separate queue for Pacteus questions deferred when a higher-priority intervention interrupts."""

    __tablename__ = "deferred_obligations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(String(36), ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    message_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True)
    question_text: Mapped[str] = mapped_column(Text)
    context_summary: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(24), default="awaiting_response", index=True)  # awaiting_response|answered|cancelled
    priority: Mapped[int] = mapped_column(Integer, default=50)
    deferred_reason: Mapped[str] = mapped_column(String(120), default="interrupted_by_intervention")
    answered_by_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class TaskEngagement(Base):
    """Focused task engagement state attached to canonical Task records (one primary focus at a time)."""

    __tablename__ = "task_engagements"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    conversation_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True)
    state: Mapped[str] = mapped_column(String(36), default="awaiting_acceptance", index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    estimated_minutes: Mapped[int] = mapped_column(Integer, default=60)
    expected_progress_pct: Mapped[int] = mapped_column(Integer, default=0)
    reported_progress_pct: Mapped[int] = mapped_column(Integer, default=0)
    reported_progress_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    check_count: Mapped[int] = mapped_column(Integer, default=0)
    intervention_mode: Mapped[str] = mapped_column(String(16), default="balanced")
    active_intervention_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("interventions.id", ondelete="SET NULL"), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class CompanionState(Base):
    """Canonical backend projection driving both Main Daily Chat mascot and Minimized Companion."""

    __tablename__ = "companion_states"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True)
    daily_date: Mapped[str | None] = mapped_column(String(16), nullable=True)
    current_message_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True)
    display_text: Mapped[str] = mapped_column(Text, default="")
    is_summary_in_chat: Mapped[bool] = mapped_column(Boolean, default=False)
    requires_response: Mapped[bool] = mapped_column(Boolean, default=False)
    response_prompt: Mapped[str | None] = mapped_column(String(240), nullable=True)
    active_intervention_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("interventions.id", ondelete="SET NULL"), nullable=True)
    active_engagement_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("task_engagements.id", ondelete="SET NULL"), nullable=True)
    mascot_state: Mapped[str] = mapped_column(String(32), default="idle")
    intervention_mode: Mapped[str] = mapped_column(String(16), default="balanced")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class CollectorCursor(Base):
    """Incremental ingestion cursor & health per external collector source."""

    __tablename__ = "collector_cursors"
    __table_args__ = (UniqueConstraint("source", "bucket_id", name="uq_collector_source_bucket"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source: Mapped[str] = mapped_column(String(64), index=True)
    bucket_id: Mapped[str] = mapped_column(String(180))
    last_event_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_event_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    events_ingested: Mapped[int] = mapped_column(Integer, default=0)
    last_status: Mapped[str] = mapped_column(String(32), default="idle")  # ok|offline|permission_denied|paused|error
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class KnowledgeEmbedding(Base):
    """Unified 4-section pgvector index across Me, Present, Past, and Future entities."""

    __tablename__ = "knowledge_embeddings"
    __table_args__ = (UniqueConstraint("entity_type", "entity_id", name="uq_knowledge_embeddings_entity"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    section: Mapped[str] = mapped_column(String(16), index=True, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    embedding: Mapped[Any] = mapped_column(PortableVector(768), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class RuntimeTelemetry(Base):
    """Privacy-preserving structured diagnostics metrics (TRD §17; never stores raw chat text)."""

    __tablename__ = "runtime_telemetry"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    metric_type: Mapped[str] = mapped_column(String(64), index=True)
    component: Mapped[str] = mapped_column(String(80), index=True)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    latency_ms: Mapped[float | None] = mapped_column(nullable=True)
    tokens_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_out: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Reminder(Base):
    """Time-triggered user reminder that fires a proactive Pacteus intervention."""

    __tablename__ = "reminders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    remind_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="scheduled", index=True)  # scheduled|triggered|dismissed|cancelled
    urgency: Mapped[str] = mapped_column(String(16), default="medium")  # low|medium|high
    recurrence: Mapped[str | None] = mapped_column(String(32), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    source_conversation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    source_message_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    triggered_intervention_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("interventions.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class AuthUser(Base):
    """Registered user account for hardened password + revocable JWT authentication."""

    __tablename__ = "auth_users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    token_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)
