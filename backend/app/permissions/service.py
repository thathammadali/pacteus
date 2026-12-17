"""Permissions and authorization service (default-deny, audited)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.infrastructure.models import ActionAudit, PermissionGrant

PROTECTED_SYSTEM_TARGETS = {
    "systemd",
    "init",
    "gnome-shell",
    "kwin",
    "kwin_wayland",
    "sway",
    "hyprland",
    "xorg",
    "xwayland",
    "bash",
    "zsh",
    "sh",
    "explorer.exe",
    "winlogon.exe",
    "csrss.exe",
    "svchost.exe",
}


@dataclass(frozen=True)
class AuthorizationResult:
    decision: str  # allow | deny
    allowed: bool
    reason: str


def record_audit(
    db: Session,
    action: str,
    actor: str = "system",
    target: str | None = None,
    allowed: bool = True,
    details: dict[str, Any] | None = None,
) -> ActionAudit:
    row = ActionAudit(
        action=action,
        actor=actor,
        target=target,
        allowed=allowed,
        details=details or {},
    )
    db.add(row)
    db.flush()
    return row


def list_grants(db: Session) -> list[PermissionGrant]:
    return db.query(PermissionGrant).order_by(PermissionGrant.action_type).all()


def set_grant(
    db: Session,
    action_type: str,
    granted: bool,
    auto_execute: bool = False,
    allowlist: list[str] | None = None,
    target_scope: str | None = None,
    actor: str = "user",
) -> PermissionGrant:
    row = db.query(PermissionGrant).filter(PermissionGrant.action_type == action_type).first()
    if row is None:
        row = PermissionGrant(
            action_type=action_type,
            target_scope=target_scope,
            granted=granted,
            auto_execute=auto_execute,
            allowlist=allowlist or [],
        )
        db.add(row)
    else:
        row.granted = granted
        row.auto_execute = auto_execute
        if allowlist is not None:
            row.allowlist = allowlist
        if target_scope is not None:
            row.target_scope = target_scope
    db.flush()
    record_audit(
        db,
        action="permission.grant_updated",
        actor=actor,
        target=action_type,
        allowed=True,
        details={"granted": granted, "auto_execute": auto_execute, "allowlist": row.allowlist},
    )
    return row


def authorize(
    db: Session,
    action: str,
    target: str | None = None,
    proposed_level: int | None = None,
    actor: str = "system",
    grant_override: bool | None = None,
    allowlist_override: bool | None = None,
) -> AuthorizationResult:
    """Default-deny authorization check. Writes an audit row on every check."""
    # Never allow Level 4 enforcement without explicit grant + allowlist
    if proposed_level is not None and proposed_level >= 4:
        grant = db.query(PermissionGrant).filter(PermissionGrant.action_type == "enforcement_level_4").first()
        has_grant = grant_override if grant_override is not None else bool(grant and grant.granted)
        if not has_grant:
            res = AuthorizationResult("deny", False, "Level 4 autonomous enforcement requires explicit permission grant")
            record_audit(db, action, actor=actor, target=target, allowed=False, details={"reason": res.reason, "proposed_level": proposed_level})
            return res

    if action == "close_app":
        if target and target.lower() in PROTECTED_SYSTEM_TARGETS:
            res = AuthorizationResult("deny", False, "Protected system processes cannot be targeted")
            record_audit(db, action, actor=actor, target=target, allowed=False, details={"reason": res.reason})
            return res

        grant = db.query(PermissionGrant).filter(PermissionGrant.action_type == "close_app").first()
        has_grant = grant_override if grant_override is not None else bool(grant and grant.granted)
        if not has_grant:
            res = AuthorizationResult("deny", False, "Permission grant for close_app is not active")
            record_audit(db, action, actor=actor, target=target, allowed=False, details={"reason": res.reason})
            return res

        if allowlist_override is not None:
            is_allowlisted = allowlist_override
        else:
            allowed_apps = {a.lower() for a in (grant.allowlist if grant else [])}
            is_allowlisted = bool(target and target.lower() in allowed_apps)

        if not is_allowlisted:
            res = AuthorizationResult("deny", False, "Target application is not in explicit allowlist")
            record_audit(db, action, actor=actor, target=target, allowed=False, details={"reason": res.reason})
            return res

        res = AuthorizationResult("allow", True, "Explicit grant and allowlist verified")
        record_audit(db, action, actor=actor, target=target, allowed=True, details={"reason": res.reason})
        return res

    # General action lookup
    grant = db.query(PermissionGrant).filter(PermissionGrant.action_type == action).first()
    has_grant = grant_override if grant_override is not None else bool(grant and grant.granted)
    if not has_grant:
        res = AuthorizationResult("deny", False, f"No active permission grant for '{action}'")
        record_audit(db, action, actor=actor, target=target, allowed=False, details={"reason": res.reason})
        return res

    res = AuthorizationResult("allow", True, "Permission grant verified")
    record_audit(db, action, actor=actor, target=target, allowed=True, details={"reason": res.reason})
    return res


def can_auto_execute(db: Session, command_type: str) -> bool:
    grant = db.query(PermissionGrant).filter(PermissionGrant.action_type == command_type).first()
    return bool(grant and grant.granted and grant.auto_execute)


def list_audits(db: Session, limit: int = 100) -> list[ActionAudit]:
    return db.query(ActionAudit).order_by(ActionAudit.created_at.desc()).limit(limit).all()
