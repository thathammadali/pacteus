"""Single shared API token (bearer) authentication as a pure ASGI middleware.

The same middleware guards HTTP and WebSocket traffic. Browsers cannot attach headers to
`EventSource` or `WebSocket`, so those two transports (and only those) also accept `?token=`.
"""
from __future__ import annotations

import hmac
import json
from typing import Any
from urllib.parse import parse_qs

from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import settings

# Reachable without a token: the health probe, auth bootstrap/login/signup endpoints, and CORS preflights.
PUBLIC_PATHS = frozenset({
    "/api/v1/health",
    "/api/v1/auth/status",
    "/api/v1/auth/signup",
    "/api/v1/auth/login",
    "/api/v1/downloads/status",
    "/api/v1/downloads/desktop",
    "/api/v1/downloads/mobile",
})
QUERY_TOKEN_HTTP_PATHS = frozenset({"/api/v1/events/stream"})


def token_matches(candidate: str | None, expected: str | None) -> bool:
    if not expected:
        return True
    if not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return value.decode("latin-1")
    return None


def extract_token(scope: Scope) -> str | None:
    auth = _header(scope, b"authorization")
    if auth and auth[:7].lower() == "bearer ":
        return auth[7:].strip() or None
    allow_query = scope["type"] == "websocket" or scope.get("path") in QUERY_TOKEN_HTTP_PATHS
    if allow_query:
        raw = scope.get("query_string", b"").decode("latin-1")
        values = parse_qs(raw).get("token")
        if values:
            return values[0] or None
    return None


class TokenAuthMiddleware:
    """Rejects `/api/*` requests that lack the configured token. Reads settings at request time."""

    def __init__(self, app: ASGIApp, token: str | None = None) -> None:
        self.app = app
        self._token = token

    @property
    def expected(self) -> str | None:
        return self._token if self._token is not None else settings.api_token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        expected = self.expected
        require_user_auth = bool(settings.require_user_auth)
        path: str = scope.get("path", "")
        if (
            (not expected and not require_user_auth)
            or not path.startswith("/api/")
            or path in PUBLIC_PATHS
            or (scope["type"] == "http" and scope.get("method") == "OPTIONS")
        ):
            await self.app(scope, receive, send)
            return

        candidate = extract_token(scope)
        if expected and token_matches(candidate, expected):
            await self.app(scope, receive, send)
            return

        if require_user_auth and candidate:
            from app.infrastructure.db import SessionLocal
            from app.security.user_auth import verify_jwt_token

            db = SessionLocal()
            try:
                user = verify_jwt_token(db, candidate)
            finally:
                db.close()
            if user is not None:
                await self.app(scope, receive, send)
                return

        await self._reject(scope, receive, send)

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await receive()  # websocket.connect
            await send({"type": "websocket.close", "code": 4401, "reason": "unauthorized"})
            return
        body = json.dumps({"detail": "Authentication required. Please sign in."}).encode()
        headers: list[tuple[bytes, bytes]] = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"www-authenticate", b"Bearer"),
        ]
        origin = _header(scope, b"origin")
        if origin:  # let browsers read the 401 (CORS middleware sits inside this one)
            headers.append((b"access-control-allow-origin", origin.encode("latin-1")))
            headers.append((b"vary", b"Origin"))
        await send({"type": "http.response.start", "status": 401, "headers": headers})
        await send({"type": "http.response.body", "body": body})


def request_is_authenticated(scope: Scope[Any] | dict[str, Any]) -> bool:
    return token_matches(extract_token(scope), settings.api_token)  # type: ignore[arg-type]
