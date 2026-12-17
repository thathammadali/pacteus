"""Tests for autonomous allowlisted app control from chat, raw collector logs API, and SQLite WAL."""
from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.runtime import orchestrator
from app.infrastructure.db import build_engine, get_db
from app.infrastructure.models import Conversation, Message
from app.integrations.os.app_controller import AppControlResult
from app.main import app
from app.memory import service as memory_svc
from app.permissions import service as permissions_svc


class OfflineTrapProvider:
    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(available=True, provider="fake", model="fake-model")

    async def complete_json(self, **_kwargs: Any) -> ProviderResponse:
        raise AssertionError("Pure deterministic close should not need intent_routing LLM call")

    async def complete_text(self, **_kwargs: Any) -> ProviderResponse:
        raise AssertionError("Pure deterministic close should not invoke reply LLM with unrelated memory")


@pytest.mark.asyncio
async def test_chat_closes_allowlisted_spotify_and_resolves_close_it(db_session, monkeypatch) -> None:
    # Seed an unrelated 3D/Blender memory to verify it is NOT pulled into Spotify close replies
    memory_svc.add_memory(
        db_session,
        category="identity_preference",
        statement="User enjoys 3D modeling in Blender and Houdini.",
        basis="user_stated",
        provenance="user_report",
    )
    permissions_svc.set_grant(db_session, "close_app", granted=True, allowlist=["Spotify", "Discord"])

    called_targets: list[str] = []

    def fake_close(db, *, target: str, actor: str = "user_chat", warned: bool = True, confirm_unsaved_work: bool = False, **_kw):
        called_targets.append(target)
        return AppControlResult(True, "closed_gracefully", "Spotify", "Sent graceful SIGTERM to 1 process(es)", [9991])

    monkeypatch.setattr(orchestrator, "request_graceful_close", fake_close)

    # 1. Explicit named request: "Please close spotify. It is trapping me"
    res1 = await orchestrator.handle_chat_message(
        db_session,
        content="Please close spotify. It is trapping me",
        provider=OfflineTrapProvider(),
    )
    assert called_targets == ["spotify"]
    assert res1["assistant_message"].content == "Closed Spotify gracefully."
    assert "blender" not in res1["assistant_message"].content.lower()
    assert len(res1["proposals"]) == 1
    assert res1["proposals"][0].command_type == "os.close_app"
    assert res1["proposals"][0].status == "auto_executed"

    # 2. Pronoun follow-up "Close it" right after a Constitution intervention mentioning Spotify
    conv = Conversation(title="[No music] Spotify")
    db_session.add(conv)
    db_session.flush()
    db_session.add(
        Message(
            conversation_id=conv.id,
            role="assistant",
            content="[No music] Spotify was opened and is explicitly prohibited by 'No music'.",
            metadata_json={"kind": "intervention"},
        )
    )
    db_session.flush()

    res2 = await orchestrator.handle_chat_message(
        db_session,
        content="Close it",
        conversation_id=conv.id,
        provider=OfflineTrapProvider(),
    )
    assert called_targets == ["spotify", "spotify"]
    assert res2["assistant_message"].content == "Closed Spotify gracefully."


@pytest.mark.asyncio
async def test_chat_blocks_untrusted_and_ungranted_apps(db_session) -> None:
    permissions_svc.set_grant(db_session, "close_app", granted=True, allowlist=["Spotify", "systemd"])
    res_sys = await orchestrator.handle_chat_message(
        db_session,
        content="Close systemd",
        provider=OfflineTrapProvider(),
    )
    assert "trusted app allowlist" in res_sys["assistant_message"].content

    permissions_svc.set_grant(db_session, "close_app", granted=False, allowlist=["Spotify"])
    res_denied = await orchestrator.handle_chat_message(
        db_session,
        content="Close Spotify",
        provider=OfflineTrapProvider(),
    )
    assert "don't have permission to close Spotify" in res_denied["assistant_message"].content
    assert "Settings -> Permissions" in res_denied["assistant_message"].content


def test_postgres_build_engine_rejects_sqlite_and_connects() -> None:
    import pytest
    from app.config import settings

    with pytest.raises(ValueError, match="PostgreSQL"):
        build_engine("sqlite:///tmp.db")

    eng = build_engine(settings.test_database_url)
    try:
        assert eng.dialect.name == "postgresql"
        with eng.connect() as conn:
            has_vec = conn.execute(
                text("SELECT COUNT(*) FROM pg_extension WHERE extname = 'vector'")
            ).scalar()
        assert int(has_vec or 0) >= 1
    finally:
        eng.dispose()


def test_integrations_logs_endpoint_returns_expected_structure(db_session, monkeypatch) -> None:
    async def fake_aw(aw_url: str, enabled: bool, limit: int) -> dict[str, Any]:
        return {
            "endpoint": aw_url,
            "enabled": enabled,
            "connected": True,
            "error": None,
            "buckets": [{"id": "aw-watcher-window_test", "type": "currentwindow"}],
            "raw_events": [{"bucket_id": "aw-watcher-window_test", "data": {"app": "firefox"}}],
            "service_logs": ["aw service ready"],
        }

    async def fake_sp(sp_url: str, enabled: bool, limit: int) -> dict[str, Any]:
        return {
            "endpoint": sp_url,
            "enabled": enabled,
            "connected": True,
            "error": None,
            "health": {"status": "healthy", "frame_status": "ok"},
            "raw_items": [{"type": "OCR", "app_name": "firefox", "text": "hello", "is_empty_ocr": False, "raw": {}}],
            "log_file": None,
            "service_logs": [],
        }

    from app.api.routes import integrations_diagnostics as diag_routes

    monkeypatch.setattr(diag_routes, "_fetch_raw_activitywatch", fake_aw)
    monkeypatch.setattr(diag_routes, "_fetch_raw_screenpipe", fake_sp)

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)
        resp = client.get("/api/v1/integrations/logs?limit=10")
        assert resp.status_code == 200
        body = resp.json()
        assert body["activitywatch"]["connected"] is True
        assert len(body["activitywatch"]["raw_events"]) == 1
        assert body["screenpipe"]["connected"] is True
        assert body["screenpipe"]["raw_items"][0]["app_name"] == "firefox"
        assert "ingested" in body
        assert "cursors" in body["ingested"]
        assert "observations" in body["ingested"]
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_database_not_working_returns_explicit_error_and_logs() -> None:
    from sqlalchemy.exc import OperationalError

    class BrokenSession:
        def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))

        def query(self, *_args: Any, **_kwargs: Any) -> Any:
            raise OperationalError("SELECT *", {}, Exception("connection refused"))

        def close(self) -> None:
            pass

    def _override_broken_db():
        yield BrokenSession()

    app.dependency_overrides[get_db] = _override_broken_db
    try:
        client = TestClient(app, raise_server_exceptions=False)
        health_resp = client.get("/api/v1/health")
        assert health_resp.status_code == 200
        h_body = health_resp.json()
        assert h_body["status"] == "error"
        assert h_body["database"] == "Database not working"
        assert "connection refused" in (h_body["database_error"] or "")
        assert any("connection refused" in line for line in h_body["database_logs"])

        tasks_resp = client.get("/api/v1/tasks")
        assert tasks_resp.status_code == 503
        t_body = tasks_resp.json()
        assert t_body["detail"] == "Database not working"
        assert any("connection refused" in line for line in t_body["logs"])
    finally:
        app.dependency_overrides.pop(get_db, None)
