"""Comprehensive security tests for Pacteus user auth (password policy, scrypt, JWT, lockout, middleware 401)."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import auth as auth_routes
from app.config import settings
from app.infrastructure.db import get_db
from app.infrastructure.models import AuthUser
from app.security.auth import TokenAuthMiddleware
from app.security.user_auth import (
    AuthError,
    change_user_password,
    hash_password,
    login_user,
    logout_user,
    signup_user,
    validate_strong_password,
    verify_jwt_token,
    verify_password,
)


@pytest.fixture()
def auth_db(monkeypatch):
    """Isolated in-memory SQLite DB with just auth_users so security tests run fast without Docker."""
    eng = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    AuthUser.__table__.create(bind=eng)
    Session = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
    monkeypatch.setattr(settings, "jwt_secret", "test-super-secret-jwt-key-for-unit-tests-2026")
    monkeypatch.setattr(settings, "require_user_auth", True)
    monkeypatch.setattr(settings, "api_token", None)
    db = Session()
    try:
        yield db, Session
    finally:
        db.close()
        eng.dispose()


def test_strong_password_policy():
    weak_cases = [
        ("Short1!", "a@b.com"),               # too short (< 12)
        ("alllowercase123!", "a@b.com"),       # no uppercase
        ("ALLUPPERCASE123!", "a@b.com"),       # no lowercase
        ("NoDigitsHere!!", "a@b.com"),         # no digit
        ("NoSpecialChars12", "a@b.com"),       # no symbol
        ("password123!", "a@b.com"),           # common weak
        ("AnasStrong99!#", "anas@example.com"),  # contains email prefix
    ]
    for pw, email in weak_cases:
        with pytest.raises(AuthError):
            validate_strong_password(pw, email=email)

    # Valid strong password passes cleanly
    validate_strong_password("Tr0pic@l#Orbit99!", email="anas@example.com")


def test_salted_scrypt_hashing():
    pw = "Tr0pic@l#Orbit99!"
    h1 = hash_password(pw)
    h2 = hash_password(pw)
    assert h1.startswith("scrypt$")
    assert h1 != h2  # unique random salt each time
    assert verify_password(pw, h1) is True
    assert verify_password(pw, h2) is True
    assert verify_password("WrongPass123!@#", h1) is False


def test_signup_login_logout_revocation_and_lockout(auth_db):
    db, _ = auth_db
    user, token1 = signup_user(
        db,
        name="Anas Admin",
        email="anas@pacteus.dev",
        password="Tr0pic@l#Orbit99!",
    )
    db.commit()

    assert verify_jwt_token(db, token1).id == user.id

    # Duplicate email rejected with 409
    with pytest.raises(AuthError) as dup:
        signup_user(db, name="Anas 2", email="ANAS@pacteus.dev", password="An0ther#Strong99!")
    assert dup.value.status_code == 409

    # Logout increments token_version and immediately revokes token1
    logout_user(db, user)
    db.commit()
    assert verify_jwt_token(db, token1) is None

    # 5 failed logins trigger 5-minute brute-force lockout (429)
    for attempt in range(4):
        with pytest.raises(AuthError) as exc:
            login_user(db, email="anas@pacteus.dev", password="WrongPassword!99")
        assert exc.value.status_code == 401
        db.commit()

    with pytest.raises(AuthError) as locked:
        login_user(db, email="anas@pacteus.dev", password="WrongPassword!99")
    assert locked.value.status_code == 429
    assert locked.value.retry_after_seconds is not None
    db.commit()

    # Even the correct password is blocked while locked out
    with pytest.raises(AuthError) as still_locked:
        login_user(db, email="anas@pacteus.dev", password="Tr0pic@l#Orbit99!")
    assert still_locked.value.status_code == 429

    # Clear lock and test password change revoking previous JWT
    user.locked_until = None
    db.commit()
    _, token2 = login_user(db, email="anas@pacteus.dev", password="Tr0pic@l#Orbit99!")
    db.commit()
    assert verify_jwt_token(db, token2).id == user.id

    token3 = change_user_password(
        db,
        user,
        current_password="Tr0pic@l#Orbit99!",
        new_password="N3w#Fortress!2026",
    )
    db.commit()
    assert verify_jwt_token(db, token2) is None  # old token revoked
    assert verify_jwt_token(db, token3).id == user.id


def test_middleware_guards_direct_api_routes(auth_db, monkeypatch):
    _, Session = auth_db
    monkeypatch.setattr("app.infrastructure.db.SessionLocal", Session)

    test_app = FastAPI()
    test_app.add_middleware(TokenAuthMiddleware)
    test_app.include_router(auth_routes.router)

    @test_app.get("/api/v1/protected-goals")
    def protected_goals():
        return {"goals": ["Win Hackathon"]}

    def _override_db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    test_app.dependency_overrides[get_db] = _override_db
    client = TestClient(test_app)

    # 1. Public status endpoint works without auth
    st = client.get("/api/v1/auth/status")
    assert st.status_code == 200
    assert st.json()["auth_required"] is True
    assert st.json()["has_users"] is False

    # 2. Direct access to protected API without token returns 401
    r_unauth = client.get("/api/v1/protected-goals")
    assert r_unauth.status_code == 401

    # 3. Direct access with forged JWT returns 401
    r_forged = client.get("/api/v1/protected-goals", headers={"Authorization": "Bearer forged.jwt.token"})
    assert r_forged.status_code == 401

    # 4. Signup returns valid JWT
    r_signup = client.post(
        "/api/v1/auth/signup",
        json={"name": "Judge User", "email": "judge@pacteus.dev", "password": "Str0ng#Orbit!2026"},
    )
    assert r_signup.status_code == 200
    token = r_signup.json()["token"]

    # 5. Protected route succeeds with valid JWT
    r_ok = client.get("/api/v1/protected-goals", headers={"Authorization": f"Bearer {token}"})
    assert r_ok.status_code == 200
    assert r_ok.json() == {"goals": ["Win Hackathon"]}

    # 6. Logout revokes JWT -> protected route immediately returns 401 again
    r_logout = client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"})
    assert r_logout.status_code == 200
    r_after = client.get("/api/v1/protected-goals", headers={"Authorization": f"Bearer {token}"})
    assert r_after.status_code == 401
