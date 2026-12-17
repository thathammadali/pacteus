"""Post-completion and next-action recommendation engine (PRD §6.1, TRD §11.4, E2E #5)."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.agent.prompts.loader import load_prompt_artifact
from app.agent.providers.base import ModelProvider, ProviderUnavailableError, StructuredOutputError
from app.agent.runtime.validator import get_output_schema, validate_capability_output
from app.constitution import service as constitution_svc
from app.goals import service as goals_svc
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import FocusSession, Task
from app.infrastructure.telemetry import record_telemetry
from app.tasks.service import classify_quadrant


def _recent_focus_minutes(db: Session, hours: int = 6) -> int:
    cutoff = utc_now() - timedelta(hours=hours)
    sessions = db.query(FocusSession).all()
    total_sec = 0
    for s in sessions:
        st = ensure_utc(s.started_at)
        if st and st >= cutoff:
            total_sec += s.elapsed_seconds
    return total_sec // 60


async def recommend_next_action(
    db: Session,
    *,
    available_minutes: int = 60,
    fatigue_level: str = "moderate",  # low | moderate | high
    recent_focus_minutes_override: int | None = None,
    provider: ModelProvider | None = None,
) -> dict[str, Any]:
    """
    Build bounded next-action candidates (including legitimate rest, goals, health, relationships,
    and permitted recreation) when tasks are open OR when the task queue is empty (PRD §6.1).
    Never invents fake tasks.
    """
    now = utc_now()
    focus_mins = recent_focus_minutes_override if recent_focus_minutes_override is not None else _recent_focus_minutes(db)
    open_tasks = db.query(Task).filter(Task.status.in_(["open", "in_progress"])).all()
    active_goals = [g for g in goals_svc.list_goals(db) if g.status == "active"]
    active_rules = constitution_svc.list_rules(db, active_only=True)

    candidates: list[dict[str, Any]] = []

    # 1. Open tasks/commitments fitting available time
    for t in open_tasks[:6]:
        est = t.estimated_minutes or 30
        if est <= available_minutes + 15:
            candidates.append(
                {
                    "id": f"task:{t.id}",
                    "kind": t.kind,
                    "title": t.title,
                    "quadrant": classify_quadrant(t, now=now),
                    "estimated_minutes": est,
                    "due_at": t.due_at.isoformat() if t.due_at else None,
                }
            )

    # 2. Long-term goal advancement when queue is empty or light
    for g in active_goals[:3]:
        next_ms = next((m.title for m in g.milestones if m.verification_status != "verified_complete"), None)
        candidates.append(
            {
                "id": f"goal:{g.id}",
                "kind": "goal_advancement",
                "title": f"Advance goal '{g.title}'" + (f": {next_ms}" if next_ms else ""),
                "estimated_minutes": min(45, available_minutes),
            }
        )

    # 3. Always include legitimate Rest & Recovery candidate (PRD §3.4, §6.1, TRD §11.4)
    candidates.append(
        {
            "id": "rest:recovery",
            "kind": "rest_and_recovery",
            "title": "Take a deliberate rest / recovery break (step away from screens, hydrate, recharge)",
            "estimated_minutes": min(25, available_minutes),
        }
    )

    # 4. Health / movement & constitution-permitted recreation when queue is empty
    if not open_tasks:
        candidates.append(
            {
                "id": "health:movement",
                "kind": "health",
                "title": "Short walk, stretch, or light exercise session",
                "estimated_minutes": min(30, available_minutes),
            }
        )
        prohibited = [r.title for r in active_rules if r.rule_type == "explicit_prohibition"]
        candidates.append(
            {
                "id": "recreation:permitted",
                "kind": "permitted_recreation",
                "title": "Intentional constitution-permitted recreation or connecting with a friend/family member",
                "estimated_minutes": min(45, available_minutes),
                "constitution_constraints": prohibited,
            }
        )

    valid_ids = {c["id"] for c in candidates}
    chosen_id: str | None = None
    reason_code = "balanced_priority"
    llm_used = False

    if provider is not None and candidates:
        try:
            art = load_prompt_artifact("next_action_recommendation")
            schema = get_output_schema("next_action_recommendation")
            resp = await provider.complete_json(
                capability="next_action_recommendation",
                system_prompt=art.instructions,
                user_payload={
                    "input": {
                        "candidates": candidates,
                        "available_minutes": available_minutes,
                        "fatigue_level": fatigue_level,
                        "recent_focus_minutes": focus_mins,
                        "queue_empty": len(open_tasks) == 0,
                    },
                    "context": {},
                },
                json_schema=schema,
                demos=art.demos,
            )
            validated = validate_capability_output("next_action_recommendation", resp.content)
            if validated["choice"] in valid_ids:
                chosen_id = validated["choice"]
                reason_code = validated["reason_code"]
                llm_used = True
            record_telemetry(
                db,
                metric_type="llm_call",
                component="next_action_recommendation",
                ok=True,
                latency_ms=resp.latency_ms,
                tokens_in=resp.prompt_tokens,
                tokens_out=resp.completion_tokens,
            )
        except (ProviderUnavailableError, StructuredOutputError):
            record_telemetry(db, metric_type="schema_failure", component="next_action_recommendation", ok=False)

    # Deterministic selection fallback (always reliable when LLM is offline)
    if chosen_id is None:
        if fatigue_level == "high" or focus_mins >= 120:
            chosen_id = "rest:recovery"
            reason_code = "recovery_needed"
        elif any(c.get("quadrant") == "do_now" for c in candidates):
            chosen_id = next(c["id"] for c in candidates if c.get("quadrant") == "do_now")
            reason_code = "urgent_important_commitment"
        elif open_tasks and any(c["id"].startswith("task:") for c in candidates):
            chosen_id = next(c["id"] for c in candidates if c["id"].startswith("task:"))
            reason_code = "next_scheduled_task"
        elif active_goals and available_minutes >= 25 and fatigue_level == "low":
            chosen_id = f"goal:{active_goals[0].id}"
            reason_code = "goal_progress"
        else:
            chosen_id = "rest:recovery"
            reason_code = "rest_or_permitted_break"

    chosen = next((c for c in candidates if c["id"] == chosen_id), candidates[0])
    return {
        "queue_empty": len(open_tasks) == 0,
        "available_minutes": available_minutes,
        "fatigue_level": fatigue_level,
        "recent_focus_minutes": focus_mins,
        "choice": chosen["id"],
        "recommended": chosen,
        "reason_code": reason_code,
        "llm_used": llm_used,
        "candidates": candidates,
    }
