"""Ongoing items lifecycle and Opportunities management."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import dispatcher
from app.infrastructure.db import utc_now
from app.infrastructure.models import HallRecord, OngoingItem, Opportunity


def create_ongoing_item(
    db: Session,
    *,
    name: str,
    description: str | None = None,
    category: str = "project",
    expected_end_date: datetime | None = None,
    goal_id: str | None = None,
    milestone_id: str | None = None,
    associated_people: list[str] | None = None,
    associated_orgs: list[str] | None = None,
) -> OngoingItem:
    item = OngoingItem(
        name=name,
        description=description,
        category=category,
        expected_end_date=expected_end_date,
        goal_id=goal_id,
        milestone_id=milestone_id,
        associated_people=associated_people or [],
        associated_orgs=associated_orgs or [],
    )
    db.add(item)
    db.flush()
    return item


def _merge_str_list(existing: list[str] | None, additions: list[str] | None) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for val in [*(existing or []), *(additions or [])]:
        clean = (val or "").strip()
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            merged.append(clean)
    return merged


def upsert_ongoing_item(
    db: Session,
    *,
    name: str,
    description: str | None = None,
    category: str = "initiative",
    expected_end_date: datetime | None = None,
    goal_id: str | None = None,
    milestone_id: str | None = None,
    associated_people: list[str] | None = None,
    associated_orgs: list[str] | None = None,
) -> tuple[OngoingItem, bool]:
    """Find an ongoing item by case-insensitive name (or create) and merge details."""
    clean_name = name.strip()
    existing = db.query(OngoingItem).filter(OngoingItem.name.ilike(clean_name)).first()
    if existing is None:
        item = create_ongoing_item(
            db,
            name=clean_name,
            description=description.strip() if description else None,
            category=category or "initiative",
            expected_end_date=expected_end_date,
            goal_id=goal_id,
            milestone_id=milestone_id,
            associated_people=_merge_str_list([], associated_people),
            associated_orgs=_merge_str_list([], associated_orgs),
        )
        return item, True

    if category and existing.category in {"initiative", "other", ""}:
        existing.category = category
    if description and description.strip():
        desc_add = description.strip()
        cur_desc = (existing.description or "").strip()
        if not cur_desc or cur_desc.lower() in desc_add.lower():
            existing.description = desc_add
        elif desc_add.lower() not in cur_desc.lower():
            existing.description = f"{cur_desc}; {desc_add}"
    if expected_end_date is not None and existing.expected_end_date is None:
        existing.expected_end_date = expected_end_date
    if goal_id and not existing.goal_id:
        existing.goal_id = goal_id
    existing.associated_people = _merge_str_list(existing.associated_people, associated_people)
    existing.associated_orgs = _merge_str_list(existing.associated_orgs, associated_orgs)
    db.flush()
    return existing, False


def list_ongoing_items(db: Session, active_only: bool = False) -> list[OngoingItem]:
    q = db.query(OngoingItem)
    if active_only:
        q = q.filter(OngoingItem.status == "active")
    return q.order_by(OngoingItem.created_at.desc()).all()


def conclude_ongoing_item(
    db: Session,
    item_id: str,
    *,
    outcome: str,  # completed | cancelled | abandoned | concluded
    notes: str | None = None,
    record_to_hall: bool = False,
) -> OngoingItem:
    if outcome not in {"completed", "cancelled", "abandoned", "concluded"}:
        raise ValueError("outcome must be completed, cancelled, abandoned, or concluded")
    item = db.query(OngoingItem).filter(OngoingItem.id == item_id).first()
    if item is None:
        raise ValueError(f"Ongoing item '{item_id}' not found")

    item.status = outcome
    item.concluded_at = utc_now()
    item.conclusion_notes = notes
    db.flush()

    if record_to_hall and outcome in {"completed", "abandoned"}:
        db.add(
            HallRecord(
                kind="fame" if outcome == "completed" else "shame",
                title=item.name,
                description=notes or f"Ongoing item {outcome}",
                lesson=notes,
            )
        )
        db.flush()

    dispatcher.emit(
        db,
        DomainEventEnvelope(
            event_type="ongoing_item.concluded",
            source="user",
            subject_id=item.id,
            payload={"name": item.name, "outcome": outcome},
        ),
    )
    if outcome in {"completed", "abandoned"}:
        from app.cores import service as cores_svc

        cores_svc.record_verified_event_shift(
            db,
            event_kind="ongoing_concluded",
            title=item.name,
            record_id=item.id,
            ongoing_outcome=outcome,
        )
    return item


def create_opportunity(
    db: Session,
    *,
    title: str,
    description: str | None = None,
    category: str = "learning",
    fit_assessment: str = "possible",
    blockers: list[str] | None = None,
    deadline_at: datetime | None = None,
) -> Opportunity:
    opp = Opportunity(
        title=title,
        description=description,
        category=category,
        fit_assessment=fit_assessment,
        blockers=blockers or [],
        deadline_at=deadline_at,
    )
    db.add(opp)
    db.flush()
    return opp


def list_opportunities(db: Session) -> list[Opportunity]:
    return db.query(Opportunity).order_by(Opportunity.created_at.desc()).all()


def decide_opportunity(db: Session, opp_id: str, decision: str) -> Opportunity:
    if decision not in {"undecided", "pursue", "dismiss"}:
        raise ValueError("decision must be undecided, pursue, or dismiss")
    opp = db.query(Opportunity).filter(Opportunity.id == opp_id).first()
    if opp is None:
        raise ValueError(f"Opportunity '{opp_id}' not found")
    opp.user_decision = decision
    db.flush()
    return opp
