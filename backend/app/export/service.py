"""Versioned JSON and Markdown export + validated restore (framework-independent)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.infrastructure.db import utc_now
from app.infrastructure.models import (
    AppSettings,
    Base,
    ConstitutionRule,
    ConstitutionRuleVersion,
    CoreAssessment,
    CoreAssessmentEvidence,
    CoreDefinition,
    DecisionRecord,
    EvidenceRecord,
    FinancialGoal,
    FinancialTransaction,
    Goal,
    GoalDependency,
    HallRecord,
    MemoryItem,
    Milestone,
    MoralEvent,
    OngoingItem,
    Opportunity,
    Organization,
    PermissionGrant,
    Person,
    PersonalityDescription,
    Relationship,
    StrictnessAdjustment,
    StrictnessState,
    Task,
    UserProfile,
)
from app.permissions.service import record_audit

EXPORT_SCHEMA_VERSION = "1.0"

EXPORT_TABLES: list[tuple[str, Any]] = [
    ("user_profiles", UserProfile),
    ("personality_descriptions", PersonalityDescription),
    ("constitution_rules", ConstitutionRule),
    ("constitution_rule_versions", ConstitutionRuleVersion),
    ("permission_grants", PermissionGrant),
    ("strictness_state", StrictnessState),
    ("strictness_adjustments", StrictnessAdjustment),
    ("people", Person),
    ("organizations", Organization),
    ("relationships", Relationship),
    ("app_settings", AppSettings),
    ("goals", Goal),
    ("milestones", Milestone),
    ("goal_dependencies", GoalDependency),
    ("ongoing_items", OngoingItem),
    ("tasks", Task),
    ("opportunities", Opportunity),
    ("financial_transactions", FinancialTransaction),
    ("financial_goals", FinancialGoal),
    ("memory_items", MemoryItem),
    ("evidence_records", EvidenceRecord),
    ("moral_events", MoralEvent),
    ("decision_records", DecisionRecord),
    ("hall_records", HallRecord),
    ("core_definitions", CoreDefinition),
    ("core_assessments", CoreAssessment),
    ("core_assessment_evidence", CoreAssessmentEvidence),
]


def _serialize_row(row: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for col in row.__table__.columns:
        val = getattr(row, col.name)
        if isinstance(val, datetime):
            out[col.name] = val.isoformat()
        else:
            out[col.name] = val
    return out


def _deserialize_row(model_cls: Any, data: dict[str, Any]) -> Any:
    kwargs: dict[str, Any] = {}
    for col in model_cls.__table__.columns:
        if col.name not in data:
            continue
        val = data[col.name]
        if val is not None and col.type.__class__.__name__ == "DateTime":
            val = datetime.fromisoformat(val)
        kwargs[col.name] = val
    return model_cls(**kwargs)


def export_all_json(db: Session) -> dict[str, Any]:
    tables: dict[str, list[dict[str, Any]]] = {}
    for name, model_cls in EXPORT_TABLES:
        rows = db.query(model_cls).all()
        tables[name] = [_serialize_row(r) for r in rows]

    st = db.query(AppSettings).first()
    if st is not None:
        st.last_backup_at = utc_now()
        db.flush()
    record_audit(db, "export.json_created", actor="user", allowed=True, details={"tables": len(tables)})
    return {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "exported_at": utc_now().isoformat(),
        "tables": tables,
    }


def export_markdown_summary(db: Session) -> str:
    profile = db.query(UserProfile).first()
    rules = db.query(ConstitutionRule).all()
    goals = db.query(Goal).all()
    tasks = db.query(Task).all()
    memories = db.query(MemoryItem).filter(MemoryItem.status == "active").all()

    lines = [
        f"# Pacteus Export ({utc_now().date().isoformat()})",
        "",
        "## Profile",
        f"- Name: {profile.name if profile else 'Unconfigured'}",
        f"- Occupation: {profile.occupation if profile else 'N/A'}",
        "",
        "## Personal Constitution",
    ]
    for r in rules:
        lines.append(f"- **{r.title}** ({r.rule_type}, approved={r.user_approved}, active={r.active}): {r.description}")
    lines.extend(["", "## Goals"])
    for g in goals:
        lines.append(f"- **{g.title}** ({g.status}, {g.progress_percent}%)")
    lines.extend(["", "## Tasks & Commitments"])
    for t in tasks:
        lines.append(f"- [{t.status}] ({t.kind}) {t.title}")
    lines.extend(["", "## Active Memories"])
    for m in memories:
        lines.append(f"- [{m.category} / {m.basis}] {m.statement}")
    return "\n".join(lines) + "\n"


def restore_from_json(db: Session, payload: dict[str, Any], clear_existing: bool = True) -> dict[str, int]:
    if payload.get("schema_version") != EXPORT_SCHEMA_VERSION:
        raise ValueError(f"Unsupported export schema_version: {payload.get('schema_version')}")
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        raise ValueError("Invalid export payload: 'tables' missing")

    if clear_existing:
        for _name, model_cls in reversed(EXPORT_TABLES):
            db.query(model_cls).delete()
        db.flush()

    counts: dict[str, int] = {}
    for name, model_cls in EXPORT_TABLES:
        rows = tables.get(name, [])
        for item in rows:
            db.add(_deserialize_row(model_cls, item))
        counts[name] = len(rows)
    db.flush()
    record_audit(db, "export.restored", actor="user", allowed=True, details={"counts": counts})
    return counts
