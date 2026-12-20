"""Authentication routes: status, signup, login, me, logout, change-password."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import settings
from app.infrastructure.db import get_db
from app.infrastructure.models import AuthUser
from app.security.auth import extract_token
from app.security.user_auth import (
    AuthError,
    MIN_PASSWORD_LENGTH,
    change_user_password,
    login_user,
    logout_user,
    serialize_user,
    signup_user,
    verify_jwt_token,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class SignupPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=256)


class LoginPayload(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=256)


class ChangePasswordPayload(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=1, max_length=256)


def _require_current_user(request: Request, db: Session) -> AuthUser:
    token = extract_token(request.scope)
    user = verify_jwt_token(db, token)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required. Please sign in.")
    return user


@router.get("/status")
def auth_status(db: Session = Depends(get_db)) -> dict:
    user_count = db.query(AuthUser).count()
    return {
        "auth_required": bool(settings.require_user_auth),
        "has_users": user_count > 0,
        "user_count": user_count,
        "password_policy": {
            "min_length": MIN_PASSWORD_LENGTH,
            "require_uppercase": True,
            "require_lowercase": True,
            "require_digit": True,
            "require_symbol": True,
        },
    }


@router.post("/signup")
def signup(payload: SignupPayload, db: Session = Depends(get_db)) -> dict:
    try:
        user, token = signup_user(
            db,
            name=payload.name,
            email=payload.email,
            password=payload.password,
        )
        db.commit()
        return {"token": token, "user": serialize_user(user)}
    except AuthError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.post("/login")
def login(payload: LoginPayload, db: Session = Depends(get_db)) -> dict:
    try:
        user, token = login_user(
            db,
            email=payload.email,
            password=payload.password,
        )
        db.commit()
        return {"token": token, "user": serialize_user(user)}
    except AuthError as exc:
        # Commit failed_attempts / locked_until updates so brute-force lockouts persist!
        db.commit()
        headers = {"Retry-After": str(exc.retry_after_seconds)} if exc.retry_after_seconds else None
        raise HTTPException(status_code=exc.status_code, detail=exc.message, headers=headers) from exc


@router.get("/me")
def me(request: Request, db: Session = Depends(get_db)) -> dict:
    user = _require_current_user(request, db)
    return {"user": serialize_user(user)}


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)) -> dict:
    user = _require_current_user(request, db)
    logout_user(db, user)
    db.commit()
    return {"ok": True}


@router.post("/change-password")
def change_password(
    payload: ChangePasswordPayload,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    user = _require_current_user(request, db)
    try:
        new_token = change_user_password(
            db,
            user,
            current_password=payload.current_password,
            new_password=payload.new_password,
        )
        db.commit()
        return {"token": new_token, "user": serialize_user(user)}
    except AuthError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
