"""Personal Constitution management, versioning, and deterministic rule evaluation."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import dispatcher
from app.infrastructure.models import ConstitutionRule, ConstitutionRuleVersion
from app.permissions.service import record_audit


def _short_label(text: str, max_len: int = 72) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


def _pattern_matches(pattern: str, haystack: str, title_lower: str) -> bool:
    pat = (pattern or "").strip().lower()
    if not pat:
        return False
    stripped = pat.strip("*")
    if stripped and stripped in haystack:
        return True
    if "://" in stripped or "." in stripped.split("/")[0]:
        candidate = stripped if "://" in stripped else f"https://{stripped}"
        parsed = urlparse(candidate)
        host = (parsed.netloc or "").split(":")[0].lower()
        for prefix in ("www.", "m.", "mobile."):
            if host.startswith(prefix):
                host = host[len(prefix) :]
        path = (parsed.path or "").strip("/").rstrip("*")
        label = host.split(".")[0] if host else ""
        if not path:
            if host and host in haystack:
                return True
            if host == "x.com" and (" / x" in title_lower or "twitter" in haystack):
                return True
            if len(label) >= 4 and re.search(rf"\b{re.escape(label)}\b", haystack):
                return True
        else:
            if host and f"{host}/{path}" in haystack:
                return True
            path_tok = path.split("/")[0]
            if len(label) >= 4 and len(path_tok) >= 3:
                has_site = bool(re.search(rf"\b{re.escape(label)}\b", haystack))
                has_seg = bool(re.search(rf"(?:#|\b){re.escape(path_tok)}\b", haystack))
                if has_site and has_seg:
                    return True
    return False


@dataclass(frozen=True)
class RuleEvaluationResult:
    rule_id: str | None
    decision: str  # violation_detected | rule_not_evaluated | allowed_by_exception | uncertain | no_violation
    confidence: float
    explanation: str
    recommended_intervention: str


def _snapshot(rule: ConstitutionRule) -> dict[str, Any]:
    return {
        "title": rule.title,
        "description": rule.description,
        "rule_type": rule.rule_type,
        "scope": rule.scope,
        "exceptions": rule.exceptions,
        "severity": rule.severity,
        "evaluation_mode": rule.evaluation_mode,
        "active": rule.active,
        "user_approved": rule.user_approved,
        "version": rule.version,
    }


def list_rules(db: Session, active_only: bool = False) -> list[ConstitutionRule]:
    q = db.query(ConstitutionRule)
    if active_only:
        q = q.filter(ConstitutionRule.active.is_(True), ConstitutionRule.user_approved.is_(True))
    return q.order_by(ConstitutionRule.created_at.desc()).all()


def create_rule(
    db: Session,
    title: str,
    description: str,
    rule_type: str,
    scope: dict[str, Any] | None = None,
    exceptions: list[str] | None = None,
    severity: str = "medium",
    evaluation_mode: str = "immediate",
    user_approved: bool = False,
    actor: str = "user",
) -> ConstitutionRule:
    # Assistant proposals can never silently activate a rule
    approved = bool(user_approved and actor == "user")
    rule = ConstitutionRule(
        title=title,
        description=description,
        rule_type=rule_type,
        scope=scope or {},
        exceptions=exceptions or [],
        severity=severity,
        evaluation_mode=evaluation_mode,
        active=True,
        user_approved=approved,
        version=1,
    )
    db.add(rule)
    db.flush()
    db.add(
        ConstitutionRuleVersion(
            rule_id=rule.id,
            version=1,
            snapshot=_snapshot(rule),
            change_reason="created",
        )
    )
    record_audit(db, "constitution.rule_created", actor=actor, target=rule.id, allowed=True, details={"title": title, "user_approved": approved})
    dispatcher.emit(
        db,
        DomainEventEnvelope(
            event_type="constitution.rule_created",
            source=actor,
            subject_id=rule.id,
            payload={"title": title, "rule_type": rule_type, "user_approved": approved},
        ),
    )
    return rule


def update_rule(
    db: Session,
    rule_id: str,
    *,
    title: str | None = None,
    description: str | None = None,
    scope: dict[str, Any] | None = None,
    exceptions: list[str] | None = None,
    severity: str | None = None,
    active: bool | None = None,
    user_approved: bool | None = None,
    change_reason: str = "updated",
    actor: str = "user",
) -> ConstitutionRule:
    rule = db.query(ConstitutionRule).filter(ConstitutionRule.id == rule_id).first()
    if rule is None:
        raise ValueError(f"Constitution rule '{rule_id}' not found")

    if title is not None:
        rule.title = title
    if description is not None:
        rule.description = description
    if scope is not None:
        rule.scope = scope
    if exceptions is not None:
        rule.exceptions = exceptions
    if severity is not None:
        rule.severity = severity
    if active is not None:
        rule.active = active
    if user_approved is not None and actor == "user":
        rule.user_approved = user_approved

    rule.version += 1
    db.flush()
    db.add(
        ConstitutionRuleVersion(
            rule_id=rule.id,
            version=rule.version,
            snapshot=_snapshot(rule),
            change_reason=change_reason,
        )
    )
    record_audit(
        db,
        "constitution.rule_updated",
        actor=actor,
        target=rule.id,
        allowed=True,
        details={"version": rule.version, "reason": change_reason, "active": rule.active, "user_approved": rule.user_approved},
    )
    dispatcher.emit(
        db,
        DomainEventEnvelope(
            event_type="constitution.rule_updated",
            source=actor,
            subject_id=rule.id,
            payload={"version": rule.version, "active": rule.active, "user_approved": rule.user_approved},
        ),
    )
    return rule


def list_rule_versions(db: Session, rule_id: str) -> list[ConstitutionRuleVersion]:
    return (
        db.query(ConstitutionRuleVersion)
        .filter(ConstitutionRuleVersion.rule_id == rule_id)
        .order_by(ConstitutionRuleVersion.version.desc())
        .all()
    )


def evaluate_observation(
    *,
    rule_id: str | None = None,
    rule_title: str = "",
    rule_active: bool = True,
    user_approved: bool = True,
    scope: dict[str, Any] | None = None,
    app: str | None = None,
    content: str | None = None,
    exception_active: bool = False,
    window_title: str | None = None,
    continuous_duration_seconds: int = 0,
    focus_active: bool = False,
    has_urgent_tasks: bool = False,
) -> RuleEvaluationResult:
    """Pure deterministic Constitution evaluator matching TRD §6.4 and dynamic distraction rules."""
    if not rule_active or not user_approved:
        reason = "Rule is suspended" if not rule_active else "Rule is not approved by user"
        return RuleEvaluationResult(
            rule_id=rule_id,
            decision="rule_not_evaluated",
            confidence=1.0,
            explanation=reason,
            recommended_intervention="none",
        )

    if exception_active:
        return RuleEvaluationResult(
            rule_id=rule_id,
            decision="allowed_by_exception",
            confidence=1.0,
            explanation="Approved scheduled exception is currently in force",
            recommended_intervention="none",
        )

    scope_data = scope or {}
    trigger_mode = str(scope_data.get("trigger_mode") or "always").strip().lower()
    if trigger_mode == "during_focus" and not focus_active:
        return RuleEvaluationResult(
            rule_id=rule_id,
            decision="no_violation",
            confidence=1.0,
            explanation=f"Rule '{rule_title}' applies only during active focus sessions.",
            recommended_intervention="none",
        )
    if trigger_mode == "when_urgent_due" and not has_urgent_tasks and not focus_active:
        return RuleEvaluationResult(
            rule_id=rule_id,
            decision="no_violation",
            confidence=1.0,
            explanation=f"Rule '{rule_title}' applies only when urgent tasks or focus are active.",
            recommended_intervention="none",
        )

    grace_minutes = int(scope_data.get("grace_minutes") or 0)
    prohibited_apps = [str(a).strip().lower() for a in scope_data.get("applications", []) if str(a).strip()]
    prohibited_content = [str(c).strip().lower() for c in scope_data.get("content_patterns", []) if str(c).strip()]
    app_lower = (app or "").strip().lower()
    title_lower = (window_title or "").strip().lower()

    def _app_matches(target_app: str) -> bool:
        if not app_lower:
            return False
        if app_lower == target_app:
            return True
        # Support dynamic browser/app variants (e.g. "google-chrome" matching "chrome")
        return len(target_app) >= 4 and (target_app in app_lower or app_lower in target_app)

    # Check grace period if rule specifies after_minutes or grace_minutes > 0
    def _within_grace() -> bool:
        return grace_minutes > 0 and continuous_duration_seconds < grace_minutes * 60

    # Content-specific rule (e.g., "No YouTube Shorts" where app="YouTube" is allowed unless Shorts confirmed)
    if prohibited_content or ("shorts" in rule_title.lower() and app_lower == "youtube"):
        # If applications are also scoped and current app doesn't match any scoped app (when title doesn't match either), skip
        app_matched = not prohibited_apps or any(_app_matches(a) for a in prohibited_apps)
        haystack = " ".join(part for part in ((content or "").lower(), title_lower) if part)
        if not haystack:
            if not app_matched:
                return RuleEvaluationResult(
                    rule_id=rule_id,
                    decision="no_violation",
                    confidence=1.0,
                    explanation="No constitutional rule violation detected.",
                    recommended_intervention="none",
                )
            return RuleEvaluationResult(
                rule_id=rule_id,
                decision="uncertain",
                confidence=0.3,
                explanation=f"Application '{app}' was opened, but content cannot be verified against rule '{rule_title}'.",
                recommended_intervention="cautious_clarification",
            )
        pattern_hit = any(_pattern_matches(pat, haystack, title_lower) for pat in prohibited_content) or (
            "shorts" in rule_title.lower() and "shorts" in haystack
        )
        if pattern_hit and (app_matched or any(_pattern_matches(pat, title_lower, title_lower) for pat in prohibited_content)):
            if _within_grace():
                return RuleEvaluationResult(
                    rule_id=rule_id,
                    decision="no_violation",
                    confidence=0.9,
                    explanation=f"Within {grace_minutes}m grace threshold.",
                    recommended_intervention="none",
                )
            matched_label = content or window_title or rule_title
            return RuleEvaluationResult(
                rule_id=rule_id,
                decision="violation_detected",
                confidence=1.0,
                explanation=f"Prohibited content `{_short_label(matched_label)}` matched this rule.",
                recommended_intervention="immediate_challenge",
            )
        if content is None and app_matched and "youtube" in app_lower:
            return RuleEvaluationResult(
                rule_id=rule_id,
                decision="uncertain",
                confidence=0.3,
                explanation=f"`{app}` was opened, but content cannot be verified against this rule.",
                recommended_intervention="cautious_clarification",
            )
        return RuleEvaluationResult(
            rule_id=rule_id,
            decision="no_violation",
            confidence=0.9,
            explanation=f"Observed content '{content or window_title or ''}' did not match prohibited patterns.",
            recommended_intervention="none",
        )

    # Explicit application prohibition
    if prohibited_apps and any(_app_matches(a) for a in prohibited_apps):
        if _within_grace():
            return RuleEvaluationResult(
                rule_id=rule_id,
                decision="no_violation",
                confidence=0.9,
                explanation=f"`{app}` is within {grace_minutes}m grace limit.",
                recommended_intervention="none",
            )
        return RuleEvaluationResult(
            rule_id=rule_id,
            decision="violation_detected",
            confidence=1.0,
            explanation=f"`{app}` was opened and is explicitly prohibited by this rule.",
            recommended_intervention="immediate_challenge",
        )

    # Fallback: if no explicit scope provided but app matches title keywords
    if not scope_data and app_lower and app_lower in rule_title.lower() and "shorts" not in rule_title.lower():
        return RuleEvaluationResult(
            rule_id=rule_id,
            decision="violation_detected",
            confidence=1.0,
            explanation=f"`{app}` matched this prohibition.",
            recommended_intervention="immediate_challenge",
        )

    return RuleEvaluationResult(
        rule_id=rule_id,
        decision="no_violation",
        confidence=1.0,
        explanation="No constitutional rule violation detected.",
        recommended_intervention="none",
    )


def evaluate_rule_against_observation(
    rule: ConstitutionRule,
    app: str | None = None,
    content: str | None = None,
    exception_active: bool = False,
    *,
    window_title: str | None = None,
    continuous_duration_seconds: int = 0,
    focus_active: bool = False,
    has_urgent_tasks: bool = False,
) -> RuleEvaluationResult:
    return evaluate_observation(
        rule_id=rule.id,
        rule_title=rule.title,
        rule_active=rule.active,
        user_approved=rule.user_approved,
        scope=rule.scope,
        app=app,
        content=content,
        exception_active=exception_active,
        window_title=window_title,
        continuous_duration_seconds=continuous_duration_seconds,
        focus_active=focus_active,
        has_urgent_tasks=has_urgent_tasks,
    )
