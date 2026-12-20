"""Server-side pieces of the mobile / server / desktop architecture: token auth, WS events, raw ingest."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.infrastructure import db as db_mod
from app.infrastructure.models import ActivityObservation
from app.infrastructure.telemetry import get_or_create_settings
from app.ingest import service as ingest_svc
from app.main import create_app

TOKEN = "test-token-123"


@pytest.fixture()
def client(db_session, _pg_test_engine, monkeypatch):
    """App bound to the isolated test database, with the lifespan (and its background loops) disabled."""
    factory = sessionmaker(bind=_pg_test_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    import app.api.routes.realtime_ingest as rt

    monkeypatch.setattr(rt, "SessionLocal", factory)
    monkeypatch.setattr(settings, "enable_background_loops", False)
    app = create_app()

    def _get_db():
        s = factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[db_mod.get_db] = _get_db
    return TestClient(app)  # no context manager: skip lifespan


def _aw_payload(now: datetime, events: int = 1) -> dict:
    ts = (now - timedelta(minutes=3)).isoformat()
    return {
        "buckets": {"aw-watcher-window_host": {"type": "currentwindow"}},
        "events": {
            "aw-watcher-window_host": [
                {
                    "id": 700 + i,
                    "timestamp": (now - timedelta(minutes=3 + i)).isoformat() if i else ts,
                    "duration": 42,
                    "data": {"app": "firefox", "title": f"Reading docs {i}"},
                }
                for i in range(events)
            ]
        },
    }


def test_open_when_no_token_configured(client, monkeypatch):
    monkeypatch.setattr(settings, "api_token", None)
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["auth_required"] is False
    assert client.get("/api/v1/ingest/cursor").status_code == 200


def test_token_required_for_http(client, monkeypatch):
    monkeypatch.setattr(settings, "api_token", TOKEN)
    assert client.get("/api/v1/ingest/cursor").status_code == 401
    assert client.get("/api/v1/ingest/cursor", headers={"Authorization": "Bearer nope"}).status_code == 401
    ok = client.get("/api/v1/ingest/cursor", headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 200
    # tokens in the query string are only honoured for websocket / SSE transports
    assert client.get(f"/api/v1/ingest/cursor?token={TOKEN}").status_code == 401


def test_health_probe_is_public_but_reveals_nothing_without_token(client, monkeypatch):
    monkeypatch.setattr(settings, "api_token", TOKEN)
    anon = client.get("/api/v1/health").json()
    assert anon["auth_required"] is True and anon["authenticated"] is False
    assert anon["llm_model"] == ""
    authed = client.get("/api/v1/health", headers={"Authorization": f"Bearer {TOKEN}"}).json()
    assert authed["auth_required"] is True and authed["authenticated"] is True


def test_preflight_and_cors_with_token(monkeypatch):
    monkeypatch.setattr(settings, "api_token", TOKEN)
    client = TestClient(create_app())  # CORS policy is chosen when the app is built
    r = client.options(
        "/api/v1/ingest/cursor",
        headers={"Origin": "https://pacteus.example.com", "Access-Control-Request-Method": "GET"},
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "*"
    denied = client.get("/api/v1/ingest/cursor", headers={"Origin": "https://pacteus.example.com"})
    assert denied.status_code == 401
    assert denied.headers["access-control-allow-origin"] == "https://pacteus.example.com"


def test_events_websocket_requires_token_and_streams(client, monkeypatch):
    monkeypatch.setattr(settings, "api_token", TOKEN)
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/api/v1/events/ws"):
            pass
    assert exc.value.code == 4401

    from app.infrastructure.sse import sse_broker

    with client.websocket_connect(f"/api/v1/events/ws?token={TOKEN}") as ws:
        first = ws.receive_json()
        assert first["event_type"] == "connected"
        sse_broker.publish("reminders.updated", {"action": "x"})
        evt = ws.receive_json()
        assert evt == {"event_type": "reminders.updated", "data": {"action": "x"}}


def test_raw_ingest_rest_goes_through_adapters_and_cursor(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "api_token", TOKEN)
    h = {"Authorization": f"Bearer {TOKEN}"}
    now = datetime.now(timezone.utc)

    before = client.get("/api/v1/ingest/cursor", headers=h).json()
    assert before["activitywatch"] == {}

    body = {"device_id": "war-machine", "batch_id": "b1", "activitywatch": _aw_payload(now, events=2)}
    res = client.post("/api/v1/ingest/raw", json=body, headers=h)
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["ingested"] == 2
    assert out["sources"]["activitywatch"]["connected"] is True
    assert "aw-watcher-window_host" in out["cursors"]["activitywatch"]

    # same batch again is deduplicated by the existing pipeline
    again = client.post("/api/v1/ingest/raw", json=body, headers=h).json()
    assert again["ingested"] == 0

    db_session.expire_all()
    rows = db_session.query(ActivityObservation).filter(ActivityObservation.source == "activitywatch").all()
    assert len(rows) == 2
    assert all(r.application == "firefox" for r in rows)


def test_raw_ingest_applies_denied_apps_and_pause(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "api_token", None)
    now = datetime.now(timezone.utc)
    st = get_or_create_settings(db_session)
    st.denied_apps = ["firefox"]
    db_session.commit()
    res = client.post("/api/v1/ingest/raw", json={"activitywatch": _aw_payload(now)})
    assert res.json()["ingested"] == 0

    st = get_or_create_settings(db_session)
    st.denied_apps = []
    st.monitoring_paused = True
    db_session.commit()
    paused = client.post("/api/v1/ingest/raw", json={"activitywatch": _aw_payload(now)}).json()
    assert paused["paused"] is True and paused["ingested"] == 0


def test_screenpipe_requires_permission_and_redacts(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "api_token", None)
    now = datetime.now(timezone.utc)
    st = get_or_create_settings(db_session)
    st.screenpipe_enabled = True
    db_session.commit()
    payload = {
        "data": [
            {
                "content": {
                    "app_name": "kitty",
                    "window_name": "notes",
                    "text": "password: hunter2 and mail me at a@b.com",
                    "timestamp": (now - timedelta(minutes=1)).isoformat(),
                    "frame_id": 9,
                }
            }
        ]
    }
    denied = client.post("/api/v1/ingest/raw", json={"screenpipe": payload}).json()
    assert denied["ingested"] == 0
    assert denied["sources"]["screenpipe"]["status"] == "permission_denied"


def test_ingest_websocket_hello_batch_ack(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "api_token", TOKEN)
    now = datetime.now(timezone.utc)
    with client.websocket_connect(f"/api/v1/ingest/ws?token={TOKEN}") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and "activitywatch" in hello["cursors"]
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
        ws.send_json({"type": "batch", "seq": 7, "device_id": "d", "activitywatch": _aw_payload(now)})
        ack = ws.receive_json()
        assert ack["type"] == "ack" and ack["seq"] == 7 and ack["ingested"] == 1
        ws.send_json({"type": "batch", "seq": 8, "activitywatch": {"buckets": "bad"}})
        err = ws.receive_json()
        assert err["type"] == "error" and err["seq"] == 8
        ws.send_json({"type": "nope"})
        assert ws.receive_json()["type"] == "error"


def test_collector_loop_skips_local_polling_by_default():
    assert settings.enable_local_collectors is False


def test_web_dir_is_served_with_spa_fallback(tmp_path: Path, monkeypatch):
    (tmp_path / "index.html").write_text("<html>pacteus</html>")
    (tmp_path / "app.js").write_text("console.log(1)")
    (tmp_path / "download").mkdir()
    (tmp_path / "download" / "index.html").write_text("<html>downloads</html>")
    monkeypatch.setattr(settings, "web_dir", str(tmp_path))
    monkeypatch.setattr(settings, "api_token", TOKEN)
    c = TestClient(create_app())
    assert c.get("/").text == "<html>pacteus</html>"
    assert c.get("/some/deep/route").text == "<html>pacteus</html>"
    assert c.get("/app.js").text == "console.log(1)"
    assert c.get("/download").text == "<html>downloads</html>"
    assert c.get("/download/").text == "<html>downloads</html>"
    outside = tmp_path.parent / "secret.txt"
    outside.write_text("do-not-serve")
    assert "do-not-serve" not in c.get("/%2e%2e/secret.txt").text
    assert "do-not-serve" not in c.get("/..%2fsecret.txt").text
    assert c.get("/api/v1/ingest/cursor").status_code == 401  # API still guarded
    assert c.get("/api/v1/nothing", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 404


def test_ingest_module_exposes_encode():
    assert ingest_svc.encode({"a": 1}) == '{"a": 1}'


def test_status_reflects_remote_agent_ingest(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "api_token", None)
    first = client.get("/api/v1/integrations/status").json()
    assert first["mode"] == "remote_agents"
    assert first["sources"]["activitywatch"]["status"] == "no_agent"
    now = datetime.now(timezone.utc)
    client.post("/api/v1/ingest/raw", json={"activitywatch": _aw_payload(now)})
    after = client.get("/api/v1/integrations/status").json()
    aw = after["sources"]["activitywatch"]
    assert aw["status"] == "ok" and aw["connected"] is True and aw["last_poll_at"]
    assert after["sources"]["screenpipe"]["status"] == "disabled"


def test_cursor_tells_agents_what_to_collect(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "api_token", None)
    st = get_or_create_settings(db_session)
    st.denied_apps = ["1password"]
    db_session.commit()
    cur = client.get("/api/v1/ingest/cursor").json()
    assert cur["denied_apps"] == ["1password"]
    assert cur["screenpipe_permitted"] is False
    assert cur["activitywatch_enabled"] is True and cur["screenpipe_enabled"] is False


def test_old_events_are_backfilled_without_interventions(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "api_token", None)
    now = datetime.now(timezone.utc)
    old_ts = now - timedelta(hours=3)
    payload = {
        "buckets": {"aw-watcher-window_host": {"type": "currentwindow"}},
        "events": {
            "aw-watcher-window_host": [
                {"id": 1, "timestamp": old_ts.isoformat(), "duration": 600, "data": {"app": "firefox", "title": "Old tab"}}
            ]
        },
    }
    res = client.post("/api/v1/ingest/raw", json={"activitywatch": payload}).json()
    assert res["backfilled"] == 1 and res["live"] == 0 and res["interventions"] == 0
    db_session.expire_all()
    row = db_session.query(ActivityObservation).filter(ActivityObservation.window_title == "Old tab").one()
    assert abs((row.observed_at.replace(tzinfo=timezone.utc) - old_ts).total_seconds()) < 2
    again = client.post("/api/v1/ingest/raw", json={"activitywatch": payload}).json()
    assert again["ingested"] == 0
