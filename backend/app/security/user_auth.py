"""Hardened user authentication: salted scrypt password hashing, strong password policy, lockout, and revocable HS256 JWT."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
from typing import Any

import jwt
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import AuthUser

MIN_PASSWORD_LENGTH = 12
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 5
JWT_EXPIRY_DAYS = 7

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_COMMON_WEAK = frozenset({
    "password123!",
    "admin123456!",
    "qwerty123456!",
    "pacteus12345!",
    "welcome12345!",
    "letmein12345!",
})

_CACHED_JWT_SECRET: str | None = None


class AuthError(Exception):
    def __init__(self, message: str, status_code: int = 400, retry_after_seconds: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


def validate_email(raw: str) -> str:
    clean = (raw or "").strip().lower()
    if not clean or len(clean) > 250 or not _EMAIL_RE.match(clean):
        raise AuthError("Please enter a valid email address.", status_code=422)
    return clean


def validate_strong_password(password: str, email: str | None = None) -> None:
    pw = password or ""
    issues: list[str] = []
    if len(pw) < MIN_PASSWORD_LENGTH:
        issues.append(f"at least {MIN_PASSWORD_LENGTH} characters")
    if not any(c.isupper() for c in pw):
        issues.append("an uppercase letter (A-Z)")
    if not any(c.islower() for c in pw):
        issues.append("a lowercase letter (a-z)")
    if not any(c.isdigit() for c in pw):
        issues.append("a number (0-9)")
    if not any(not c.isalnum() for c in pw):
        issues.append("a special symbol (!@#$%^&*)")
    if issues:
        raise AuthError(f"Password must include {', '.join(issues)}.", status_code=422)
    if pw.lower() in _COMMON_WEAK:
        raise AuthError("This password is too common. Choose a stronger, unique password.", status_code=422)
    if email:
        local = email.split("@", 1)[0].lower()
        if len(local) >= 4 and local in pw.lower():
            raise AuthError("Password must not contain your email username.", status_code=422)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = 16384, 8, 1
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        parts = stored_hash.split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
        actual = hashlib.scrypt((password or "").encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def get_jwt_secret(db: Session) -> str:
    global _CACHED_JWT_SECRET
    if settings.jwt_secret:
        return settings.jwt_secret
    if _CACHED_JWT_SECRET:
        return _CACHED_JWT_SECRET
    row = db.execute(text("SELECT jwt_secret FROM app_settings ORDER BY id ASC LIMIT 1")).fetchone()
    if row and row[0]:
        _CACHED_JWT_SECRET = str(row[0])
        return _CACHED_JWT_SECRET
    generated = secrets.token_hex(32)
    try:
        db.execute(text("UPDATE app_settings SET jwt_secret = :sec WHERE jwt_secret IS NULL"), {"sec": generated})
        db.flush()
    except Exception:
        pass
    _CACHED_JWT_SECRET = generated
    return generated


def issue_jwt(db: Session, user: AuthUser) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user.id,
        "email": user.email,
        "name": user.name,
        "tv": int(user.token_version or 1),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(days=JWT_EXPIRY_DAYS)).timestamp()),
    }
    return jwt.encode(payload, get_jwt_secret(db), algorithm="HS256")


def verify_jwt_token(db: Session, token: str | None) -> AuthUser | None:
    if not token:
        return None
    try:
        payload = jwt.decode(token, get_jwt_secret(db), algorithms=["HS256"])
        uid = payload.get("sub")
        tv = payload.get("tv")
        if not uid or tv is None:
            return None
        user = db.query(AuthUser).filter(AuthUser.id == str(uid)).first()
        if user is None:
            return None
        if int(user.token_version or 1) != int(tv):
            return None
        return user
    except Exception:
        return None


def serialize_user(user: AuthUser) -> dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def signup_user(db: Session, *, name: str, email: str, password: str) -> tuple[AuthUser, str]:
    clean_name = " ".join((name or "").split()).strip()[:120]
    if len(clean_name) < 2:
        raise AuthError("Please enter your full name (at least 2 characters).", status_code=422)
    clean_email = validate_email(email)
    validate_strong_password(password, email=clean_email)

    existing = db.query(AuthUser).filter(AuthUser.email == clean_email).first()
    if existing is not None:
        raise AuthError("An account with this email already exists. Please sign in.", status_code=409)

    user = AuthUser(
        email=clean_email,
        name=clean_name,
        password_hash=hash_password(password),
        token_version=1,
        failed_attempts=0,
        last_login_at=utc_now(),
    )
    db.add(user)
    db.flush()

    # Populate UserProfile name if still blank
    try:
        from app.identity import service as identity_svc

        profile = identity_svc.get_or_create_profile(db)
        if not (profile.name or "").strip():
            profile.name = clean_name
            db.flush()
    except Exception:
        pass

    token = issue_jwt(db, user)
    return user, token


def login_user(db: Session, *, email: str, password: str) -> tuple[AuthUser, str]:
    clean_email = validate_email(email)
    user = db.query(AuthUser).filter(AuthUser.email == clean_email).first()
    if user is None:
        # Constant-time dummy work to avoid timing-based email enumeration
        hash_password(password or "dummy-password-for-timing")
        raise AuthError("Invalid email or password.", status_code=401)

    now = utc_now()
    locked_until = ensure_utc(user.locked_until)
    if locked_until and locked_until > now:
        remaining = max(1, int((locked_until - now).total_seconds()))
        raise AuthError(
            f"Too many failed attempts. Account temporarily locked for {remaining}s.",
            status_code=429,
            retry_after_seconds=remaining,
        )

    if not verify_password(password, user.password_hash):
        user.failed_attempts = int(user.failed_attempts or 0) + 1
        if user.failed_attempts >= MAX_FAILED_ATTEMPTS:
            user.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
            user.failed_attempts = 0
            db.flush()
            raise AuthError(
                f"Too many failed login attempts. Locked for {LOCKOUT_MINUTES} minutes.",
                status_code=429,
                retry_after_seconds=LOCKOUT_MINUTES * 60,
            )
        remaining_tries = MAX_FAILED_ATTEMPTS - user.failed_attempts
        db.flush()
        raise AuthError(
            f"Invalid email or password ({remaining_tries} attempt{'s' if remaining_tries != 1 else ''} remaining).",
            status_code=401,
        )

    user.failed_attempts = 0
    user.locked_until = None
    user.last_login_at = now
    db.flush()
    token = issue_jwt(db, user)
    return user, token


def logout_user(db: Session, user: AuthUser) -> None:
    user.token_version = int(user.token_version or 1) + 1
    db.flush()


def change_user_password(db: Session, user: AuthUser, *, current_password: str, new_password: str) -> str:
    if not verify_password(current_password, user.password_hash):
        raise AuthError("Current password is incorrect.", status_code=401)
    validate_strong_password(new_password, email=user.email)
    if verify_password(new_password, user.password_hash):
        raise AuthError("New password must be different from your current password.", status_code=422)
    user.password_hash = hash_password(new_password)
    user.token_version = int(user.token_version or 1) + 1
    user.failed_attempts = 0
    user.locked_until = None
    db.flush()
    return issue_jwt(db, user)
