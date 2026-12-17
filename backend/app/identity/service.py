"""Identity and Personality domain service."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.infrastructure.models import PersonalityDescription, UserProfile
from app.permissions.service import record_audit

DEFAULT_AGENT_PREFERENCES: dict[str, Any] = {
    "response_length": "balanced",  # short | balanced | detailed
    "include_references": False,
    "tone": "warm_direct",  # warm_direct | concise_direct | supportive | socratic
    "proactivity": "balanced",  # minimal | balanced | high
    "custom_rules": [],
}


def get_agent_preferences(profile: UserProfile) -> dict[str, Any]:
    raw = profile.preferences if isinstance(profile.preferences, dict) else {}
    merged = {
        **DEFAULT_AGENT_PREFERENCES,
        **raw,
    }
    if merged.get("response_length") not in {"short", "balanced", "detailed"}:
        merged["response_length"] = "balanced"
    merged["include_references"] = bool(merged.get("include_references", False))
    rules = merged.get("custom_rules")
    merged["custom_rules"] = [str(r).strip() for r in rules if str(r).strip()] if isinstance(rules, list) else []
    return merged


def update_agent_preferences(db: Session, patch: dict[str, Any], *, actor: str = "user") -> dict[str, Any]:
    profile = get_or_create_profile(db)
    current = get_agent_preferences(profile)
    for k in ("response_length", "include_references", "tone", "proactivity", "custom_rules"):
        if k in patch and patch[k] is not None:
            current[k] = patch[k]
    profile.preferences = dict(current)
    db.flush()
    record_audit(db, "identity.preferences_updated", actor=actor, target=profile.id, allowed=True, details=current)
    return get_agent_preferences(profile)


def get_or_create_profile(db: Session) -> UserProfile:
    profile = db.query(UserProfile).first()
    if profile is None:
        profile = UserProfile(
            name="Pacteus User",
            timezone=settings.default_timezone,
            default_currency=settings.default_currency,
            interests=[],
            personal_values=[],
            preferences={},
        )
        db.add(profile)
        db.flush()
    return profile


def update_profile(db: Session, updates: dict[str, Any]) -> UserProfile:
    profile = get_or_create_profile(db)
    allowed_fields = {
        "name",
        "age",
        "education",
        "occupation",
        "background",
        "interests",
        "personal_values",
        "preferences",
        "timezone",
        "default_currency",
    }
    for k, v in updates.items():
        if k in allowed_fields and v is not None:
            setattr(profile, k, v)
    db.flush()
    record_audit(db, "identity.profile_updated", actor="user", target=profile.id, allowed=True)
    return profile


def list_personality_descriptions(db: Session) -> list[PersonalityDescription]:
    profile = get_or_create_profile(db)
    return (
        db.query(PersonalityDescription)
        .filter(PersonalityDescription.profile_id == profile.id, PersonalityDescription.is_active.is_(True))
        .order_by(PersonalityDescription.created_at.desc())
        .all()
    )


def add_personality_description(
    db: Session,
    *,
    kind: str,  # user_confirmed | inferred
    content: str,
    provenance: str = "user_report",
) -> PersonalityDescription:
    if kind not in {"user_confirmed", "inferred"}:
        raise ValueError("kind must be 'user_confirmed' or 'inferred'")
    profile = get_or_create_profile(db)
    desc = PersonalityDescription(
        profile_id=profile.id,
        kind=kind,
        content=content,
        provenance=provenance,
    )
    db.add(desc)
    db.flush()
    return desc


def confirm_personality_description(db: Session, desc_id: str) -> PersonalityDescription:
    desc = db.query(PersonalityDescription).filter(PersonalityDescription.id == desc_id).first()
    if desc is None:
        raise ValueError(f"Personality description '{desc_id}' not found")
    desc.kind = "user_confirmed"
    desc.provenance = "user_confirmed_inference"
    db.flush()
    return desc
