"""Profile, Personality, Constitution, and Cores routes."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.schemas import (
    AgentPreferencesUpdateIn,
    ConstitutionRuleIn,
    ConstitutionRuleOut,
    ConstitutionRuleUpdateIn,
    CoreAssessmentIn,
    CoreAssessmentOut,
    CoreCalibrateIn,
    CoreSummaryOut,
    DistractionRuleIn,
    DistractionRuleUpdateIn,
    ObservationCheckIn,
    OnboardingAnswerIn,
    OnboardingPersonaImportIn,
    PersonalityNoteIn,
    PersonalityNoteOut,
    ProfileOut,
    ProfileUpdateIn,
    StrictnessAdjustIn,
    StrictnessBoundsIn,
    StrictnessStateOut,
)
from app.constitution import service as constitution_svc
from app.cores import service as cores_svc
from app.identity import service as identity_svc
from app.infrastructure.db import get_db
from app.infrastructure.models import ConstitutionRule, ConstitutionRuleVersion
from app.onboarding import service as onboarding_svc
from app.permissions import service as permissions_svc

router = APIRouter(prefix="/api/v1", tags=["me"])


# --- Profile & Personality ---
@router.get("/profile", response_model=ProfileOut)
def get_profile(db: Session = Depends(get_db)) -> ProfileOut:
    prof = identity_svc.get_or_create_profile(db)
    db.commit()
    return prof


@router.patch("/profile", response_model=ProfileOut)
def patch_profile(body: ProfileUpdateIn, db: Session = Depends(get_db)) -> ProfileOut:
    prof = identity_svc.update_profile(db, body.model_dump(exclude_none=True))
    db.commit()
    db.refresh(prof)
    return prof


@router.get("/profile/preferences")
def get_agent_preferences(db: Session = Depends(get_db)) -> dict[str, Any]:
    prof = identity_svc.get_or_create_profile(db)
    db.commit()
    return identity_svc.get_agent_preferences(prof)


@router.patch("/profile/preferences")
def patch_agent_preferences(body: AgentPreferencesUpdateIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    updated = identity_svc.update_agent_preferences(db, body.model_dump(exclude_unset=True), actor="user")
    db.commit()
    return updated


# --- Onboarding ---
@router.get("/onboarding")
def get_onboarding(db: Session = Depends(get_db)) -> dict[str, Any]:
    state = onboarding_svc.get_onboarding_state(db)
    db.commit()
    return state


@router.post("/onboarding/answer")
def answer_onboarding(body: OnboardingAnswerIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        state = onboarding_svc.submit_onboarding_answer(
            db,
            question_id=body.question_id,
            selected_value=body.selected_value,
            note=body.note,
        )
        db.commit()
        return state
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/onboarding/reset")
def reset_onboarding(db: Session = Depends(get_db)) -> dict[str, Any]:
    state = onboarding_svc.reset_onboarding_progress(db)
    db.commit()
    return state


@router.post("/onboarding/import-persona")
def import_onboarding_persona(body: OnboardingPersonaImportIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        res = onboarding_svc.import_persona_from_chatgpt(
            db,
            raw_text=body.raw_text,
            persona=body.persona,
            mark_onboarding_complete=body.mark_onboarding_complete,
        )
        db.commit()
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# --- Dynamic Distractions ---
DISTRACTION_PRESETS: list[dict[str, Any]] = [
    {"title": "No YouTube Shorts", "applications": ["Chrome", "Firefox"], "content_patterns": ["youtube.com/shorts", "#shorts"], "trigger_mode": "always", "grace_minutes": 0, "severity": "high", "allow_close": False},
    {"title": "No music (Spotify)", "applications": ["Spotify"], "content_patterns": [], "trigger_mode": "always", "grace_minutes": 0, "severity": "high", "allow_close": True},
    {"title": "Guard Instagram & Reels", "applications": ["Chrome", "Firefox"], "content_patterns": ["instagram.com"], "trigger_mode": "during_focus", "grace_minutes": 0, "severity": "medium", "allow_close": False},
    {"title": "Guard Reddit browsing", "applications": ["Chrome", "Firefox"], "content_patterns": ["reddit.com"], "trigger_mode": "after_minutes", "grace_minutes": 10, "severity": "medium", "allow_close": False},
    {"title": "Limit Discord during focus", "applications": ["Discord"], "content_patterns": [], "trigger_mode": "during_focus", "grace_minutes": 5, "severity": "medium", "allow_close": True},
    {"title": "No Steam when urgent tasks due", "applications": ["Steam"], "content_patterns": [], "trigger_mode": "when_urgent_due", "grace_minutes": 0, "severity": "high", "allow_close": True},
]


def _sync_close_allowlist(db: Session, apps: list[str], allow_close: bool) -> None:
    if not allow_close or not apps:
        return
    clean_apps = [a.strip() for a in apps if a and a.strip() and a.strip().lower() not in permissions_svc.PROTECTED_SYSTEM_TARGETS]
    if not clean_apps:
        return
    grants = [g for g in permissions_svc.list_grants(db) if g.action_type == "close_app"]
    cur_allow = list(grants[0].allowlist) if grants else []
    cur_granted = bool(grants[0].granted) if grants else True
    existing_low = {x.lower() for x in cur_allow}
    for app_name in clean_apps:
        if app_name.lower() not in existing_low:
            cur_allow.append(app_name)
            existing_low.add(app_name.lower())
    permissions_svc.set_grant(
        db,
        "close_app",
        granted=cur_granted,
        auto_execute=bool(grants[0].auto_execute) if grants else False,
        allowlist=cur_allow,
        actor="user",
    )


def _rule_to_distraction_dict(r: ConstitutionRule, close_allowlist: list[str]) -> dict[str, Any]:
    sc = r.scope if isinstance(r.scope, dict) else {}
    apps = [str(a) for a in sc.get("applications", []) if a]
    patterns = [str(p) for p in sc.get("content_patterns", []) if p]
    allow_low = {a.lower() for a in close_allowlist}
    return {
        "id": r.id,
        "title": r.title,
        "description": r.description,
        "rule_type": r.rule_type,
        "applications": apps,
        "content_patterns": patterns,
        "trigger_mode": str(sc.get("trigger_mode") or "always"),
        "grace_minutes": int(sc.get("grace_minutes") or 0),
        "severity": r.severity,
        "exceptions": r.exceptions or [],
        "active": r.active,
        "user_approved": r.user_approved,
        "allow_close": bool(sc.get("allow_close")) or any(a.lower() in allow_low for a in apps),
        "version": r.version,
    }


@router.get("/distractions")
def list_distractions(db: Session = Depends(get_db)) -> dict[str, Any]:
    rules = constitution_svc.list_rules(db, active_only=False)
    grants = [g for g in permissions_svc.list_grants(db) if g.action_type == "close_app"]
    close_allowlist = list(grants[0].allowlist) if grants else []
    close_granted = bool(grants[0].granted) if grants else False
    items = [
        _rule_to_distraction_dict(r, close_allowlist)
        for r in rules
        if r.rule_type in {"explicit_prohibition", "explicit_limit"}
        or bool((r.scope or {}).get("applications") or (r.scope or {}).get("content_patterns"))
    ]
    return {
        "rules": items,
        "presets": DISTRACTION_PRESETS,
        "close_app_granted": close_granted,
        "close_app_allowlist": close_allowlist,
    }


@router.post("/distractions")
def create_distraction_rule(body: DistractionRuleIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    apps = [a.strip() for a in body.applications if a.strip()]
    patterns = [p.strip() for p in body.content_patterns if p.strip()]
    scope = {
        "applications": apps,
        "content_patterns": patterns,
        "trigger_mode": body.trigger_mode,
        "grace_minutes": body.grace_minutes,
        "allow_close": body.allow_close,
    }
    rule_type = "explicit_limit" if body.grace_minutes > 0 or body.trigger_mode == "after_minutes" else "explicit_prohibition"
    rule = constitution_svc.create_rule(
        db,
        title=body.title.strip(),
        description=f"Dynamic distraction guardrail ({body.trigger_mode}, grace {body.grace_minutes}m)",
        rule_type=rule_type,
        scope=scope,
        exceptions=body.exceptions,
        severity=body.severity,
        user_approved=True,
        actor="user",
    )
    _sync_close_allowlist(db, apps, body.allow_close)
    db.commit()
    db.refresh(rule)
    grants = [g for g in permissions_svc.list_grants(db) if g.action_type == "close_app"]
    close_allowlist = list(grants[0].allowlist) if grants else []
    return _rule_to_distraction_dict(rule, close_allowlist)


@router.patch("/distractions/{rule_id}")
def update_distraction_rule(rule_id: str, body: DistractionRuleUpdateIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    rule = db.query(ConstitutionRule).filter(ConstitutionRule.id == rule_id).first()
    if rule is None:
        raise HTTPException(status_code=404, detail="Distraction rule not found")
    scope = dict(rule.scope if isinstance(rule.scope, dict) else {})
    if body.applications is not None:
        scope["applications"] = [a.strip() for a in body.applications if a.strip()]
    if body.content_patterns is not None:
        scope["content_patterns"] = [p.strip() for p in body.content_patterns if p.strip()]
    if body.trigger_mode is not None:
        scope["trigger_mode"] = body.trigger_mode
    if body.grace_minutes is not None:
        scope["grace_minutes"] = body.grace_minutes
    if body.allow_close is not None:
        scope["allow_close"] = body.allow_close

    updated = constitution_svc.update_rule(
        db,
        rule_id,
        title=body.title,
        scope=scope,
        exceptions=body.exceptions,
        severity=body.severity,
        active=body.active,
        change_reason="distraction_updated",
    )
    if body.allow_close:
        _sync_close_allowlist(db, list(scope.get("applications", [])), True)
    db.commit()
    db.refresh(updated)
    grants = [g for g in permissions_svc.list_grants(db) if g.action_type == "close_app"]
    close_allowlist = list(grants[0].allowlist) if grants else []
    return _rule_to_distraction_dict(updated, close_allowlist)


@router.delete("/distractions/{rule_id}")
def delete_distraction_rule(rule_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    rule = db.query(ConstitutionRule).filter(ConstitutionRule.id == rule_id).first()
    if rule is None:
        raise HTTPException(status_code=404, detail="Distraction rule not found")
    db.query(ConstitutionRuleVersion).filter(ConstitutionRuleVersion.rule_id == rule_id).delete(synchronize_session=False)
    db.delete(rule)
    db.commit()
    return {"deleted": True, "id": rule_id}


@router.get("/profile/personality", response_model=list[PersonalityNoteOut])
def list_personality(db: Session = Depends(get_db)) -> list[PersonalityNoteOut]:
    return identity_svc.list_personality_descriptions(db)


@router.post("/profile/personality", response_model=PersonalityNoteOut)
def add_personality(body: PersonalityNoteIn, db: Session = Depends(get_db)) -> PersonalityNoteOut:
    try:
        note = identity_svc.add_personality_description(
            db,
            kind=body.kind,
            content=body.content,
            provenance=body.provenance,
        )
        db.commit()
        db.refresh(note)
        return note
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/profile/personality/{note_id}/confirm", response_model=PersonalityNoteOut)
def confirm_personality(note_id: str, db: Session = Depends(get_db)) -> PersonalityNoteOut:
    try:
        note = identity_svc.confirm_personality_description(db, note_id)
        db.commit()
        db.refresh(note)
        return note
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# --- Constitution ---
@router.get("/constitution/rules", response_model=list[ConstitutionRuleOut])
def get_rules(active_only: bool = False, db: Session = Depends(get_db)) -> list[ConstitutionRuleOut]:
    return constitution_svc.list_rules(db, active_only=active_only)


@router.post("/constitution/rules", response_model=ConstitutionRuleOut)
def create_rule(body: ConstitutionRuleIn, db: Session = Depends(get_db)) -> ConstitutionRuleOut:
    rule = constitution_svc.create_rule(
        db,
        title=body.title,
        description=body.description,
        rule_type=body.rule_type,
        scope=body.scope,
        exceptions=body.exceptions,
        severity=body.severity,
        evaluation_mode=body.evaluation_mode,
        user_approved=body.user_approved,
        actor=body.actor,
    )
    db.commit()
    db.refresh(rule)
    return rule


@router.patch("/constitution/rules/{rule_id}", response_model=ConstitutionRuleOut)
def update_rule(rule_id: str, body: ConstitutionRuleUpdateIn, db: Session = Depends(get_db)) -> ConstitutionRuleOut:
    try:
        rule = constitution_svc.update_rule(
            db,
            rule_id,
            title=body.title,
            description=body.description,
            scope=body.scope,
            exceptions=body.exceptions,
            severity=body.severity,
            active=body.active,
            user_approved=body.user_approved,
            change_reason=body.change_reason,
        )
        db.commit()
        db.refresh(rule)
        return rule
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/constitution/rules/{rule_id}/versions")
def get_rule_versions(rule_id: str, db: Session = Depends(get_db)) -> list[dict]:
    versions = constitution_svc.list_rule_versions(db, rule_id)
    return [
        {
            "id": v.id,
            "version": v.version,
            "snapshot": v.snapshot,
            "change_reason": v.change_reason,
            "created_at": v.created_at,
        }
        for v in versions
    ]


@router.post("/constitution/evaluate")
def evaluate_rules(body: ObservationCheckIn, db: Session = Depends(get_db)) -> list[dict]:
    rules = constitution_svc.list_rules(db, active_only=False)
    results = []
    for r in rules:
        res = constitution_svc.evaluate_rule_against_observation(
            r,
            app=body.app,
            content=body.content,
            exception_active=body.exception_active,
        )
        results.append(
            {
                "rule_id": r.id,
                "rule_title": r.title,
                "decision": res.decision,
                "confidence": res.confidence,
                "explanation": res.explanation,
                "recommended_intervention": res.recommended_intervention,
            }
        )
    return results


# --- Cores & Strictness ---
@router.get("/cores", response_model=list[CoreSummaryOut])
def list_cores(db: Session = Depends(get_db)) -> list[CoreSummaryOut]:
    items = cores_svc.list_cores_with_latest(db)
    db.commit()
    return [CoreSummaryOut(**i) for i in items]


@router.post("/cores/assessments", response_model=CoreAssessmentOut)
def create_core_assessment(body: CoreAssessmentIn, db: Session = Depends(get_db)) -> CoreAssessmentOut:
    evidence_links = []
    if body.evidence_summary:
        ev = cores_svc.create_evidence(
            db,
            evidence_type="core_report",
            source_type=body.evidence_source_type,
            summary=body.evidence_summary,
            user_confirmed=(body.evidence_source_type == "user_report"),
        )
        evidence_links.append((ev.id, body.summary))
    try:
        ass = cores_svc.record_assessment(
            db,
            core_slug=body.core_slug,
            summary=body.summary,
            qualitative_state=body.qualitative_state,
            strengths=body.strengths,
            areas_for_improvement=body.areas_for_improvement,
            recommended_actions=body.recommended_actions,
            confidence=body.confidence,
            uncertainty_note=body.uncertainty_note,
            evidence_links=evidence_links,
        )
        db.commit()
        db.refresh(ass)
        return ass
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/cores/assessments/{assessment_id}")
def get_core_assessment_detail(assessment_id: str, db: Session = Depends(get_db)) -> dict:
    try:
        return cores_svc.get_assessment_with_evidence(db, assessment_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/cores/assessments/{assessment_id}/challenge", response_model=CoreAssessmentOut)
def challenge_core_assessment(
    assessment_id: str,
    user_note: str,
    corrected_state: str | None = None,
    db: Session = Depends(get_db),
) -> CoreAssessmentOut:
    try:
        ass = cores_svc.challenge_assessment(
            db,
            assessment_id,
            user_note=user_note,
            corrected_state=corrected_state,
        )
        db.commit()
        db.refresh(ass)
        return ass
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/cores/{core_slug}/calibrate", response_model=CoreAssessmentOut)
def calibrate_core(core_slug: str, body: CoreCalibrateIn, db: Session = Depends(get_db)) -> CoreAssessmentOut:
    try:
        ass = cores_svc.calibrate_core_score(
            db,
            core_slug=core_slug,
            target_score=body.target_score,
            reason=body.reason,
            actor="user",
        )
        db.commit()
        db.refresh(ass)
        return ass
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/cores/strictness", response_model=StrictnessStateOut)
def get_strictness(db: Session = Depends(get_db)) -> StrictnessStateOut:
    st = cores_svc.get_strictness_state(db)
    db.commit()
    return st


@router.patch("/cores/strictness/bounds", response_model=StrictnessStateOut)
def set_strictness_bounds(body: StrictnessBoundsIn, db: Session = Depends(get_db)) -> StrictnessStateOut:
    try:
        st = cores_svc.update_strictness_bounds(db, body.floor_level, body.ceiling_level)
        db.commit()
        db.refresh(st)
        return st
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/cores/strictness/adjust")
def adjust_strictness(body: StrictnessAdjustIn, db: Session = Depends(get_db)) -> dict:
    st, adj = cores_svc.adjust_strictness_from_core(
        db,
        core_slug=body.core_slug,
        change=body.change,
        explanation=body.explanation,
    )
    db.commit()
    return {
        "strictness": StrictnessStateOut.model_validate(st),
        "adjusted": adj is not None,
        "adjustment_id": adj.id if adj else None,
    }
