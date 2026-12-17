"""Relationships, Balance Engine, Planning Recommendations, and Daily Greeting routes."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent.providers.factory import get_default_provider
from app.balance import service as balance_svc
from app.chat import service as chat_svc
from app.infrastructure.db import get_db, new_id
from app.integrations.base import NormalizedActivityEvent
from app.interventions.pipeline import process_activity_event
from app.jobs import workflow_runtime as wf_rt
from app.planning import service as planning_svc
from app.relationships import service as rel_svc

router = APIRouter(prefix="/api/v1", tags=["relationships_planning"])


class PersonIn(BaseModel):
    name: str
    role_or_relation: str | None = None
    notes: str | None = None


class OrganizationIn(BaseModel):
    name: str
    org_type: str | None = None
    role: str | None = None


class RelationshipIn(BaseModel):
    person_id: str | None = None
    organization_id: str | None = None
    relation_type: str = "collaborator"
    context_notes: str | None = None


class BalanceIn(BaseModel):
    available_minutes: int = Field(ge=15, default=180)
    extra_minutes_on_task_id: str | None = None
    extra_minutes: int = Field(ge=0, default=0)


class RecommendNextIn(BaseModel):
    available_minutes: int = Field(ge=10, default=60)
    fatigue_level: str = "moderate"
    use_llm: bool = False


class ActivityDriftIn(BaseModel):
    application: str
    duration_seconds: int = Field(ge=0)
    stated_intent: str | None = None
    intent_completed: bool = False
    window_title: str | None = None
    use_llm: bool = False


@router.get("/relationships/people")
def list_people(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return rel_svc.list_people_with_commitments(db)


@router.post("/relationships/people")
def create_person(body: PersonIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    p = rel_svc.get_or_create_person(db, **body.model_dump())
    db.commit()
    return {"id": p.id, "name": p.name, "role_or_relation": p.role_or_relation}


@router.get("/relationships/organizations")
def list_orgs(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return rel_svc.list_organizations_with_commitments(db)


@router.post("/relationships/organizations")
def create_org(body: OrganizationIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    o = rel_svc.get_or_create_organization(db, **body.model_dump())
    db.commit()
    return {"id": o.id, "name": o.name, "org_type": o.org_type, "role": o.role}


@router.post("/relationships")
def link_relationship(body: RelationshipIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    rel = rel_svc.create_relationship(db, **body.model_dump())
    db.commit()
    return {"id": rel.id, "relation_type": rel.relation_type}


@router.post("/planning/balance")
def evaluate_balance(body: BalanceIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    res = balance_svc.evaluate_schedule_balance(
        db,
        available_minutes=body.available_minutes,
        extra_minutes_on_task_id=body.extra_minutes_on_task_id,
        extra_minutes=body.extra_minutes,
    )
    db.commit()
    return res


@router.post("/planning/recommend-next")
async def recommend_next(body: RecommendNextIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    provider = get_default_provider() if body.use_llm else None
    res = await planning_svc.recommend_next_action(
        db,
        available_minutes=body.available_minutes,
        fatigue_level=body.fatigue_level,
        provider=provider,
    )
    db.commit()
    return res


@router.get("/planning/daily-greeting")
def get_daily_greeting(db: Session = Depends(get_db)) -> dict[str, Any]:
    delivered = chat_svc.ensure_daily_greeting_if_due(db)
    res = delivered if delivered is not None else wf_rt.generate_daily_greeting(db)
    db.commit()
    return res


@router.post("/planning/evaluate-activity")
async def evaluate_activity_drift(body: ActivityDriftIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    provider = get_default_provider() if body.use_llm else None
    ev = NormalizedActivityEvent(
        event_id=f"manual:{new_id()}",
        event_type="activity.window_changed",
        source="manual",
        application=body.application,
        window_title=body.window_title,
        duration_seconds=body.duration_seconds,
    )
    res = await process_activity_event(
        db,
        ev,
        stated_intent=body.stated_intent,
        intent_completed=body.intent_completed,
        allow_llm=body.use_llm,
        provider=provider,
    )
    db.commit()
    return res
