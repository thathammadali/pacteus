"""Eight PRD Cores, numeric scoring (-100..100), evidence-backed assessments, and Discipline-only adaptive strictness."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import dispatcher
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import (
    CoreAssessment,
    CoreAssessmentEvidence,
    CoreDefinition,
    EvidenceRecord,
    StrictnessAdjustment,
    StrictnessState,
)
from app.infrastructure.sse import sse_broker
from app.permissions.service import record_audit

SCORE_MIN = -100.0
SCORE_MAX = 100.0

IMPACT_BASE_DELTAS: dict[str, float] = {
    "tiny": 0.50,
    "minor": 1.75,
    "moderate": 4.50,
    "major": 10.00,
    "transformative": 20.00,
}

STATE_INITIAL_SCORES: dict[str, float] = {
    "needs_attention": -15.00,
    "steady": 0.00,
    "improving": 20.00,
}

INITIAL_CORES = [
    ("health", "Health", "Physical and mental well-being, recovery, and healthy routines.", False),
    ("honor", "Honor", "Integrity, honesty, kindness, fairness, and moral responsibility. Moral assessment only.", False),
    ("credibility", "Credibility", "Reliability in fulfilling commitments, deadlines, and renegotiation.", False),
    ("discipline", "Discipline", "Consistency of effort despite resistance or inconvenience. Governs adaptive strictness.", True),
    ("wisdom", "Wisdom", "Decision-making and learning from experience.", False),
    ("mastery", "Mastery", "Development of meaningful skills, projects, and expertise.", False),
    ("relationships", "Relationships", "Responsibility, care, communication, and commitments involving other people.", False),
    ("financial_responsibility", "Financial Responsibility", "Income, expenses, savings, obligations, and financial discipline.", False),
]


def seed_cores(db: Session) -> None:
    existing = {c.slug for c in db.query(CoreDefinition).all()}
    for slug, name, meaning, controls_strictness in INITIAL_CORES:
        if slug not in existing:
            db.add(
                CoreDefinition(
                    slug=slug,
                    name=name,
                    meaning=meaning,
                    controls_strictness=controls_strictness,
                )
            )
    if db.query(StrictnessState).first() is None:
        db.add(StrictnessState(current_level=2, floor_level=1, ceiling_level=3))
    db.flush()


def clamp_score(val: float) -> float:
    return round(max(SCORE_MIN, min(SCORE_MAX, float(val))), 2)


def score_to_qualitative_state(score: float) -> str:
    s = clamp_score(score)
    if s <= -15.0:
        return "needs_attention"
    if s >= 15.0:
        return "improving"
    return "steady"


def compute_damped_delta(current_score: float, raw_delta: float) -> tuple[float, float]:
    """
    Apply scale-proportional delta with smooth damping when pushing toward ±100 extremes
    so extreme mastery or deficits require sustained action, while recovery toward 0 stays responsive.
    """
    cur = clamp_score(current_score)
    if raw_delta == 0:
        return 0.0, cur
    pushing_extreme = (cur > 0 and raw_delta > 0) or (cur < 0 and raw_delta < 0)
    if pushing_extreme:
        damping = 1.0 - 0.5 * ((abs(cur) / 100.0) ** 2)
        effective = round(raw_delta * damping, 2)
    else:
        effective = round(raw_delta, 2)
    new_score = clamp_score(cur + effective)
    actual_delta = round(new_score - cur, 2)
    return actual_delta, new_score


def get_current_score(db: Session, core_slug: str) -> float:
    latest = (
        db.query(CoreAssessment)
        .filter(CoreAssessment.core_slug == core_slug)
        .order_by(CoreAssessment.assessed_at.desc())
        .first()
    )
    if latest is None:
        return 0.0
    return clamp_score(float(latest.score))


def preview_score_event(
    db: Session,
    *,
    core_slug: str,
    signal: str,
    impact_scale: str = "minor",
    raw_delta_override: float | None = None,
) -> dict[str, Any]:
    cur = get_current_score(db, core_slug)
    scale = impact_scale if impact_scale in IMPACT_BASE_DELTAS else "minor"
    raw_mag = abs(float(raw_delta_override)) if raw_delta_override is not None else IMPACT_BASE_DELTAS[scale]
    sign = 1.0 if signal == "positive" else (-1.0 if signal == "negative" else 0.0)
    actual_delta, new_score = compute_damped_delta(cur, sign * raw_mag)
    return {
        "core_slug": core_slug,
        "current_score": cur,
        "projected_delta": actual_delta,
        "projected_score": new_score,
        "projected_state": score_to_qualitative_state(new_score),
        "impact_scale": scale,
        "signal": signal,
    }


def _sync_discipline_strictness_from_score(db: Session, score: float, explanation: str = "") -> None:
    state = get_strictness_state(db)
    target = 3 if score <= -15.0 else (1 if score >= 25.0 else 2)
    bounded = max(state.floor_level, min(state.ceiling_level, target))
    if bounded == state.current_level:
        return
    prev = state.current_level
    state.current_level = bounded
    adj = StrictnessAdjustment(
        previous_level=prev,
        new_level=bounded,
        core_slug="discipline",
        rubric_version="v1.0",
        explanation=explanation or f"Discipline score ({score:+.2f}) shifted strictness from {prev} to {bounded}.",
    )
    db.add(adj)
    db.flush()
    record_audit(
        db,
        "strictness.adjusted_by_score",
        actor="system",
        target="discipline",
        allowed=True,
        details={"previous": prev, "new": bounded, "score": score},
    )


def list_cores_with_latest(db: Session) -> list[dict]:
    seed_cores(db)
    cores = db.query(CoreDefinition).all()
    order = {slug: i for i, (slug, *_rest) in enumerate(INITIAL_CORES)}
    cores.sort(key=lambda c: order.get(c.slug, 99))

    out = []
    for c in cores:
        latest = (
            db.query(CoreAssessment)
            .filter(CoreAssessment.core_slug == c.slug)
            .order_by(CoreAssessment.assessed_at.desc())
            .first()
        )
        out.append({"definition": c, "latest_assessment": latest})
    return out


def create_evidence(
    db: Session,
    *,
    evidence_type: str,
    source_type: str,
    summary: str,
    source_record_id: str | None = None,
    user_confirmed: bool = False,
    confidence: float | None = None,
    related_entities: dict | None = None,
) -> EvidenceRecord:
    ev = EvidenceRecord(
        evidence_type=evidence_type,
        source_type=source_type,
        source_record_id=source_record_id,
        summary=summary,
        user_confirmed=user_confirmed,
        confidence=confidence,
        related_entities=related_entities or {},
    )
    db.add(ev)
    db.flush()
    return ev


def record_assessment(
    db: Session,
    *,
    core_slug: str,
    summary: str,
    qualitative_state: str | None = None,
    strengths: list[str] | None = None,
    areas_for_improvement: list[str] | None = None,
    recommended_actions: list[str] | None = None,
    confidence: str = "moderate",
    uncertainty_note: str = "",
    rubric_version: str = "v1.0",
    evidence_links: list[tuple[str, str]] | None = None,
    score: float | None = None,
    previous_score: float | None = None,
    delta: float | None = None,
    impact_scale: str = "minor",
    event_source: str = "user_report",
    derive_state_from_score: bool = True,
) -> CoreAssessment:
    """Create a timestamped CoreAssessment snapshot (never overwrites history)."""
    seed_cores(db)
    core = db.query(CoreDefinition).filter(CoreDefinition.slug == core_slug).first()
    if core is None:
        raise ValueError(f"Unknown core '{core_slug}'")

    latest = (
        db.query(CoreAssessment)
        .filter(CoreAssessment.core_slug == core_slug)
        .order_by(CoreAssessment.assessed_at.desc())
        .first()
    )
    prev_val = clamp_score(float(previous_score)) if previous_score is not None else (
        clamp_score(float(latest.score)) if latest is not None else 0.0
    )

    if score is not None:
        final_score = clamp_score(score)
        final_delta = round(final_score - prev_val, 2) if delta is None else round(float(delta), 2)
        final_state = (
            score_to_qualitative_state(final_score)
            if derive_state_from_score or not qualitative_state
            else qualitative_state
        )
    elif delta is not None:
        actual_delta, new_val = compute_damped_delta(prev_val, float(delta))
        final_score = new_val
        final_delta = actual_delta
        final_state = (
            score_to_qualitative_state(final_score)
            if derive_state_from_score or not qualitative_state
            else qualitative_state
        )
    else:
        chosen_state = qualitative_state or (latest.qualitative_state if latest is not None else "steady")
        if latest is None:
            final_score = STATE_INITIAL_SCORES.get(chosen_state, 0.0)
            final_delta = round(final_score - prev_val, 2)
        else:
            final_score = prev_val
            final_delta = 0.0
        final_state = chosen_state

    assessment = CoreAssessment(
        core_slug=core_slug,
        rubric_version=rubric_version,
        qualitative_state=final_state,
        score=final_score,
        previous_score=prev_val,
        delta=final_delta,
        impact_scale=impact_scale or "minor",
        event_source=event_source or "user_report",
        summary=summary,
        strengths=strengths or [],
        areas_for_improvement=areas_for_improvement or [],
        recommended_actions=recommended_actions or [],
        confidence=confidence,
        uncertainty_note=uncertainty_note,
    )
    db.add(assessment)
    db.flush()

    for ev_id, interp in evidence_links or []:
        db.add(
            CoreAssessmentEvidence(
                assessment_id=assessment.id,
                evidence_id=ev_id,
                core_interpretation=interp,
            )
        )
    db.flush()

    # INVARIANT: Only Discipline influences adaptive strictness; Honor and others NEVER modify it.
    if core_slug == "discipline" and (score is not None or delta is not None):
        _sync_discipline_strictness_from_score(db, final_score, summary)

    return assessment


def apply_score_event(
    db: Session,
    *,
    core_slug: str,
    signal: str,
    impact_scale: str = "minor",
    summary: str,
    event_source: str = "user_report",
    raw_delta_override: float | None = None,
    evidence_type: str = "core_event",
    source_type: str = "user_report",
    source_record_id: str | None = None,
    confidence: str = "moderate",
    user_confirmed: bool = True,
    cooldown_minutes: int = 0,
    related_entities: dict[str, Any] | None = None,
) -> CoreAssessment | None:
    """Apply a verified or approved score event with optional cooldown deduplication."""
    if cooldown_minutes > 0:
        cutoff = utc_now() - timedelta(minutes=cooldown_minutes)
        recent = (
            db.query(CoreAssessment)
            .filter(
                CoreAssessment.core_slug == core_slug,
                CoreAssessment.event_source == event_source,
            )
            .order_by(CoreAssessment.assessed_at.desc())
            .first()
        )
        if recent is not None:
            ts = ensure_utc(recent.assessed_at)
            if ts is not None and ts >= cutoff:
                return None

    preview = preview_score_event(
        db,
        core_slug=core_slug,
        signal=signal,
        impact_scale=impact_scale,
        raw_delta_override=raw_delta_override,
    )
    ev = create_evidence(
        db,
        evidence_type=evidence_type,
        source_type=source_type,
        source_record_id=source_record_id,
        summary=summary[:400],
        user_confirmed=user_confirmed,
        related_entities={"impact_scale": preview["impact_scale"], "signal": signal, **(related_entities or {})},
    )
    ass = record_assessment(
        db,
        core_slug=core_slug,
        summary=summary,
        score=preview["projected_score"],
        previous_score=preview["current_score"],
        delta=preview["projected_delta"],
        impact_scale=preview["impact_scale"],
        event_source=event_source,
        confidence=confidence,
        uncertainty_note=f"Score shift {preview['projected_delta']:+.2f} ({preview['impact_scale']})",
        evidence_links=[(ev.id, f"{signal} ({preview['impact_scale']}): {preview['projected_delta']:+.2f}")],
        derive_state_from_score=True,
    )
    dispatcher.emit(
        db,
        DomainEventEnvelope(
            event_type="core.score_updated",
            source=source_type,
            subject_id=ass.id,
            payload={
                "core_slug": core_slug,
                "previous_score": ass.previous_score,
                "score": ass.score,
                "delta": ass.delta,
                "impact_scale": ass.impact_scale,
                "event_source": event_source,
            },
        ),
    )
    sse_broker.publish(
        "cores.updated",
        {
            "core_slug": core_slug,
            "score": ass.score,
            "delta": ass.delta,
            "qualitative_state": ass.qualitative_state,
        },
    )
    return ass


def calibrate_core_score(
    db: Session,
    *,
    core_slug: str,
    target_score: float,
    reason: str,
    actor: str = "user",
) -> CoreAssessment:
    """Explicitly calibrate a Core's numeric score in [-100.00, 100.00] with audit trail."""
    cur = get_current_score(db, core_slug)
    clamped = clamp_score(target_score)
    delta = round(clamped - cur, 2)
    ev = create_evidence(
        db,
        evidence_type="user_calibration",
        source_type="user_report",
        summary=reason[:400],
        user_confirmed=True,
        related_entities={"previous_score": cur, "target_score": clamped},
    )
    ass = record_assessment(
        db,
        core_slug=core_slug,
        summary=f"Calibrated to {clamped:+.2f}: {reason}",
        score=clamped,
        previous_score=cur,
        delta=delta,
        impact_scale="calibration",
        event_source="user_calibration",
        confidence="high",
        uncertainty_note=f"Direct user score calibration ({delta:+.2f})",
        evidence_links=[(ev.id, f"Calibrated from {cur:+.2f} to {clamped:+.2f}")],
        derive_state_from_score=True,
    )
    record_audit(
        db,
        "cores.calibrated",
        actor=actor,
        target=core_slug,
        allowed=True,
        details={"previous_score": cur, "score": clamped, "delta": delta, "reason": reason},
    )
    sse_broker.publish(
        "cores.updated",
        {"core_slug": core_slug, "score": ass.score, "delta": ass.delta, "qualitative_state": ass.qualitative_state},
    )
    return ass


def backfill_core_scores(db: Session) -> int:
    """Idempotently backfill legacy unscored assessments (preserves all existing summaries & history)."""
    rows = (
        db.query(CoreAssessment)
        .filter(CoreAssessment.event_source == "legacy_unscored")
        .order_by(CoreAssessment.assessed_at.asc())
        .all()
    )
    updated = 0
    for row in rows:
        mapped = STATE_INITIAL_SCORES.get(row.qualitative_state, 0.0)
        row.previous_score = 0.0
        row.score = clamp_score(mapped)
        row.delta = clamp_score(mapped)
        row.impact_scale = "onboarding"
        row.event_source = "legacy_backfill"
        updated += 1
    if updated:
        db.flush()
    return updated


def record_verified_event_shift(
    db: Session,
    *,
    event_kind: str,
    title: str = "",
    record_id: str | None = None,
    important: bool = False,
    on_time: bool = True,
    task_kind: str = "task",
    has_counterparty: bool = False,
    elapsed_seconds: int = 0,
    hall_kind: str = "fame",
    ongoing_outcome: str = "completed",
    severity: str = "medium",
    rule_id: str = "",
    polarity: str = "positive",
    impact_scale: str = "minor",
) -> list[CoreAssessment]:
    """Deterministically map verified in-app events to proportional Core score shifts."""
    applied: list[CoreAssessment] = []

    def _hit(
        slug: str,
        sig: str,
        scale: str,
        summary: str,
        source: str,
        *,
        cooldown_minutes: int = 0,
    ) -> None:
        res = apply_score_event(
            db,
            core_slug=slug,
            signal=sig,
            impact_scale=scale,
            summary=summary,
            event_source=source,
            evidence_type=event_kind,
            source_type="system_observed" if event_kind == "constitution_violation" else "user_report",
            source_record_id=record_id,
            confidence="high",
            user_confirmed=(event_kind != "constitution_violation"),
            cooldown_minutes=cooldown_minutes,
        )
        if res is not None:
            applied.append(res)

    if event_kind == "task_completed":
        disc_scale = "minor" if (on_time and important) else "tiny"
        _hit("discipline", "positive", disc_scale, f"Completed {task_kind}: {title}", "verified:task_completed")
        if task_kind == "commitment":
            if on_time:
                _hit("credibility", "positive", "minor", f"Fulfilled commitment on time: {title}", "verified:commitment_completed")
            else:
                _hit("credibility", "negative", "tiny", f"Completed commitment past deadline: {title}", "verified:commitment_late")
            if has_counterparty:
                _hit("relationships", "positive", "tiny", f"Delivered commitment involving person/org: {title}", "verified:commitment_relationship")

    elif event_kind == "commitment_renegotiated":
        _hit("credibility", "positive", "tiny", f"Proactively renegotiated commitment: {title}", "verified:commitment_renegotiated")

    elif event_kind == "commitment_broken":
        _hit("credibility", "negative", "minor", f"Cancelled/broke commitment: {title}", "verified:commitment_broken")
        if has_counterparty:
            _hit("relationships", "negative", "tiny", f"Cancelled commitment involving counterparty: {title}", "verified:commitment_broken_relationship")

    elif event_kind == "milestone_verified":
        _hit("mastery", "positive", "moderate", f"Verified goal milestone: {title}", "verified:milestone_verified")
        _hit("discipline", "positive", "minor", f"Sustained execution to reach milestone: {title}", "verified:milestone_verified")

    elif event_kind == "goal_completed":
        _hit("mastery", "positive", "major", f"Completed goal: {title}", "verified:goal_completed")
        _hit("credibility", "positive", "moderate", f"Followed through to finish goal: {title}", "verified:goal_completed")

    elif event_kind == "focus_completed":
        if elapsed_seconds >= 5400:
            scale = "moderate"
        elif elapsed_seconds >= 2400:
            scale = "minor"
        elif elapsed_seconds >= 900:
            scale = "tiny"
        else:
            return applied
        mins = round(elapsed_seconds / 60)
        _hit("discipline", "positive", scale, f"Completed {mins}m focus session: {title}", "verified:focus_completed")

    elif event_kind == "hall_record":
        if hall_kind == "fame":
            _hit("credibility", "positive", "moderate", f"Hall of Fame entry: {title}", "verified:hall_fame")
        else:
            _hit("discipline", "negative", "moderate", f"Hall of Shame entry: {title}", "verified:hall_shame")
            _hit("credibility", "negative", "tiny", f"Hall of Shame credibility impact: {title}", "verified:hall_shame_credibility")

    elif event_kind == "decision_outcome":
        # Smart Wisdom Rule:
        # - positive -> wisdom +moderate
        # - negative + lessons_learned -> wisdom -tiny (reflection cushions the drop)
        # - negative without lessons -> wisdom -minor
        # - mixed/neutral -> wisdom +tiny
        pol = (polarity or "mixed").strip().lower()
        has_lessons = impact_scale == "with_lessons"
        if pol == "positive":
            _hit("wisdom", "positive", "moderate", f"Positive decision outcome: {title}", "verified:decision_outcome_positive")
        elif pol == "negative":
            scale = "tiny" if has_lessons else "minor"
            msg = (
                f"Negative decision outcome with lessons learned: {title}"
                if has_lessons
                else f"Negative decision outcome (no lessons recorded): {title}"
            )
            _hit("wisdom", "negative", scale, msg, "verified:decision_outcome_negative")
        else:
            _hit("wisdom", "positive", "tiny", f"Mixed/neutral decision outcome & reflection: {title}", "verified:decision_outcome_mixed")

    elif event_kind == "ongoing_concluded":
        if ongoing_outcome == "completed":
            _hit("credibility", "positive", "moderate", f"Completed ongoing initiative: {title}", "verified:ongoing_completed")
            _hit("mastery", "positive", "minor", f"Built experience finishing: {title}", "verified:ongoing_completed")
        elif ongoing_outcome == "abandoned":
            _hit("discipline", "negative", "minor", f"Abandoned ongoing initiative: {title}", "verified:ongoing_abandoned")
            _hit("credibility", "negative", "tiny", f"Abandoned ongoing initiative: {title}", "verified:ongoing_abandoned_credibility")

    elif event_kind == "constitution_violation":
        scale = "minor" if severity == "high" else "tiny"
        _hit(
            "discipline",
            "negative",
            scale,
            f"Constitution rule triggered: {title}",
            f"constitution_violation:{rule_id or title[:32]}",
            cooldown_minutes=30,
        )

    elif event_kind == "moral_event":
        sig = "negative" if polarity == "negative" else ("unclear" if polarity == "unclear" else "positive")
        if sig != "unclear":
            _hit("honor", sig, impact_scale, f"Moral record: {title}", "verified:moral_event")

    return applied


def get_core_history(db: Session, core_slug: str | None = None) -> list[CoreAssessment]:
    q = db.query(CoreAssessment)
    if core_slug:
        q = q.filter(CoreAssessment.core_slug == core_slug)
    return q.order_by(CoreAssessment.assessed_at.desc()).all()


def get_assessment_with_evidence(db: Session, assessment_id: str) -> dict:
    """Return full traceable core assessment including rubric_version and linked evidence records (E2E #10)."""
    ass = db.query(CoreAssessment).filter(CoreAssessment.id == assessment_id).first()
    if ass is None:
        raise ValueError(f"CoreAssessment '{assessment_id}' not found")
    ev_ids = [link.evidence_id for link in ass.evidence_links]
    ev_map = {
        e.id: e
        for e in (db.query(EvidenceRecord).filter(EvidenceRecord.id.in_(ev_ids)).all() if ev_ids else [])
    }
    return {
        "id": ass.id,
        "core_slug": ass.core_slug,
        "rubric_version": ass.rubric_version,
        "qualitative_state": ass.qualitative_state,
        "summary": ass.summary,
        "strengths": ass.strengths,
        "areas_for_improvement": ass.areas_for_improvement,
        "recommended_actions": ass.recommended_actions,
        "confidence": ass.confidence,
        "uncertainty_note": ass.uncertainty_note,
        "assessed_at": ass.assessed_at.isoformat(),
        "evidence": [
            {
                "evidence_id": link.evidence_id,
                "core_interpretation": link.core_interpretation,
                "source_type": ev_map[link.evidence_id].source_type if link.evidence_id in ev_map else "unknown",
                "summary": ev_map[link.evidence_id].summary if link.evidence_id in ev_map else "",
                "user_confirmed": ev_map[link.evidence_id].user_confirmed if link.evidence_id in ev_map else False,
            }
            for link in ass.evidence_links
        ],
    }


def challenge_assessment(
    db: Session,
    assessment_id: str,
    *,
    user_note: str,
    corrected_state: str | None = None,
) -> CoreAssessment:
    """Allow user to challenge/correct an assessment by recording a new snapshot (never overwriting history)."""
    prior = db.query(CoreAssessment).filter(CoreAssessment.id == assessment_id).first()
    if prior is None:
        raise ValueError(f"CoreAssessment '{assessment_id}' not found")
    ev = create_evidence(
        db,
        evidence_type="assessment_challenge",
        source_type="user_report",
        source_record_id=assessment_id,
        summary=user_note,
        user_confirmed=True,
    )
    new_ass = record_assessment(
        db,
        core_slug=prior.core_slug,
        summary=f"User revision of prior assessment: {user_note}",
        qualitative_state=corrected_state or prior.qualitative_state,
        strengths=prior.strengths,
        areas_for_improvement=prior.areas_for_improvement,
        recommended_actions=prior.recommended_actions,
        confidence="high",
        uncertainty_note="User-corrected assessment snapshot",
        rubric_version=prior.rubric_version,
        evidence_links=[(ev.id, f"User challenged assessment {assessment_id}")],
    )
    record_audit(
        db,
        "cores.assessment_challenged",
        actor="user",
        target=assessment_id,
        allowed=True,
        details={"new_assessment_id": new_ass.id, "core_slug": prior.core_slug},
    )
    return new_ass


def get_strictness_state(db: Session) -> StrictnessState:
    seed_cores(db)
    state = db.query(StrictnessState).first()
    assert state is not None
    return state


def update_strictness_bounds(db: Session, floor_level: int, ceiling_level: int) -> StrictnessState:
    if floor_level < 1 or ceiling_level > 3 or floor_level > ceiling_level:
        raise ValueError("Strictness bounds must satisfy 1 <= floor <= ceiling <= 3")
    state = get_strictness_state(db)
    state.floor_level = floor_level
    state.ceiling_level = ceiling_level
    state.current_level = max(floor_level, min(ceiling_level, state.current_level))
    db.flush()
    record_audit(
        db,
        "strictness.bounds_updated",
        actor="user",
        target="discipline",
        allowed=True,
        details={"floor": floor_level, "ceiling": ceiling_level, "current": state.current_level},
    )
    return state


def adjust_strictness_from_core(
    db: Session,
    *,
    core_slug: str,
    change: str,  # declined | improved
    explanation: str = "",
    rubric_version: str = "v1.0",
) -> tuple[StrictnessState, StrictnessAdjustment | None]:
    """
    Only Discipline may influence adaptive strictness, clamped within [floor, ceiling].
    Honor and all other cores must NEVER modify enforcement strictness (PRD §5.4, TRD §10.3).
    """
    state = get_strictness_state(db)
    if core_slug != "discipline":
        record_audit(
            db,
            "strictness.adjustment_blocked",
            actor="system",
            target=core_slug,
            allowed=False,
            details={"reason": "Only discipline may influence adaptive strictness; honor is moral-only."},
        )
        return state, None

    prev = state.current_level
    delta = 1 if change == "declined" else -1 if change == "improved" else 0
    candidate = max(state.floor_level, min(state.ceiling_level, prev + delta))
    if candidate == prev:
        return state, None

    state.current_level = candidate
    adj = StrictnessAdjustment(
        previous_level=prev,
        new_level=candidate,
        core_slug=core_slug,
        rubric_version=rubric_version,
        explanation=explanation or f"Discipline {change}; strictness adjusted from {prev} to {candidate}.",
    )
    db.add(adj)
    db.flush()
    record_audit(
        db,
        "strictness.adjusted",
        actor="system",
        target="discipline",
        allowed=True,
        details={"previous": prev, "new": candidate, "change": change},
    )
    return state, adj


def list_strictness_adjustments(db: Session, limit: int = 50) -> list[StrictnessAdjustment]:
    return db.query(StrictnessAdjustment).order_by(StrictnessAdjustment.created_at.desc()).limit(limit).all()
