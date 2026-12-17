"""Integration tests for ActivityWatch, Screenpipe, CollectorManager, OS Capabilities & AppController."""
from __future__ import annotations

import signal
from datetime import timedelta

import httpx
import pytest

from app.constitution import service as constitution_svc
from app.infrastructure.db import utc_now
from app.infrastructure.models import ActivityObservation, Intervention
from app.infrastructure.telemetry import update_app_settings
from app.integrations.activitywatch.adapter import ActivityWatchAdapter
from app.integrations.collector_manager import CollectorManager, prune_expired_observations
from app.integrations.os.app_controller import request_graceful_close
from app.integrations.os.capabilities import detect_os_capabilities
from app.integrations.screenpipe.adapter import ScreenpipeAdapter, redact_sensitive_text
from app.permissions import service as permissions_svc


@pytest.mark.asyncio
async def test_activitywatch_adapter_polls_normalizes_filters_denied_and_deduplicates(db_session) -> None:
    now_iso = utc_now().isoformat()

    def aw_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/0/info":
            return httpx.Response(200, json={"hostname": "dev-linux", "version": "0.13.2"})
        if request.url.path == "/api/0/buckets/":
            return httpx.Response(
                200,
                json={
                    "aw-watcher-window_dev": {"type": "currentwindow"},
                    "aw-watcher-afk_dev": {"type": "afkstatus"},
                },
            )
        if "aw-watcher-window_dev/events" in request.url.path:
            return httpx.Response(
                200,
                json=[
                    {"id": 101, "timestamp": now_iso, "duration": 45.0, "data": {"app": "Spotify", "title": "Playlist"}},
                    {"id": 102, "timestamp": now_iso, "duration": 10.0, "data": {"app": "KeePassXC", "title": "Vault"}},
                ],
            )
        if "aw-watcher-afk_dev/events" in request.url.path:
            return httpx.Response(
                200,
                json=[{"id": 201, "timestamp": now_iso, "duration": 120.0, "data": {"status": "not-afk"}}],
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(aw_handler)
    constitution_svc.create_rule(
        db_session,
        title="No music",
        description="No Spotify",
        rule_type="explicit_prohibition",
        scope={"applications": ["Spotify"]},
        severity="high",
        user_approved=True,
        actor="user",
    )

    mgr = CollectorManager(aw_transport=transport)
    r1 = await mgr.poll_once(db_session, coalesce=False, send_os_notifications=False)
    assert r1["ingested"] == 2  # Spotify + AFK; KeePassXC filtered by denied_apps!
    assert r1["interventions"] == 1  # Spotify triggered constitutional challenge

    # Second poll with identical AW event IDs must deduplicate cleanly
    r2 = await mgr.poll_once(db_session, coalesce=False, send_os_notifications=False)
    assert r2["ingested"] == 0

    obs_apps = [o.application for o in db_session.query(ActivityObservation).all()]
    assert "Spotify" in obs_apps
    assert "KeePassXC" not in obs_apps


@pytest.mark.asyncio
async def test_screenpipe_requires_permission_redacts_secrets_and_avoids_false_shorts(db_session) -> None:
    now_iso = utc_now().isoformat()

    def sp_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "healthy"})
        if request.url.path == "/search":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "content": {
                                "frame_id": "f1",
                                "app_name": "Firefox",
                                "window_name": "YouTube - Lecture",
                                "browser_url": "https://www.youtube.com/watch?v=abc",
                                "text": "Lecture notes password=supersecret email user@example.com",
                                "timestamp": now_iso,
                            }
                        },
                        {
                            "content": {
                                "frame_id": "f2",
                                "app_name": "Firefox",
                                "window_name": "YouTube",
                                "browser_url": "https://www.youtube.com/shorts/xyz123",
                                "text": "Shorts feed",
                                "timestamp": now_iso,
                            }
                        },
                        {
                            "content": {
                                "frame_id": "f3",
                                "app_name": "Bitwarden",
                                "window_name": "Vault",
                                "text": "master password",
                                "timestamp": now_iso,
                            }
                        },
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(sp_handler)
    adapter = ScreenpipeAdapter(transport=transport)

    # Without explicit observe_screen_context permission -> blocked!
    evs_denied, h_denied = await adapter.poll(db_session, enabled=True, denied_apps=["bitwarden"])
    assert evs_denied == []
    assert h_denied.status == "permission_denied"

    # Grant observe_screen_context -> allowed, redacts secrets, distinguishes Shorts vs normal YouTube
    permissions_svc.set_grant(db_session, "observe_screen_context", granted=True)
    evs, h_ok = await adapter.poll(db_session, enabled=True, denied_apps=["bitwarden"])
    assert h_ok.status == "ok"
    assert len(evs) == 2  # Bitwarden skipped

    normal_yt = next(e for e in evs if e.source_record_id == "f1")
    shorts_yt = next(e for e in evs if e.source_record_id == "f2")
    assert normal_yt.content_label is None  # General YouTube NEVER marked Shorts
    assert "supersecret" not in (normal_yt.content_snippet or "")
    assert "user@example.com" not in (normal_yt.content_snippet or "")
    assert shorts_yt.content_label == "youtube_shorts"


@pytest.mark.asyncio
async def test_screenpipe_adapter_sends_bearer_auth_header(db_session) -> None:
    permissions_svc.set_grant(db_session, "observe_screen_context", granted=True)
    seen_auth: list[str | None] = []
    now_iso = utc_now().isoformat()

    def sp_handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization"))
        if request.headers.get("authorization") != "Bearer test-sp-token":
            return httpx.Response(403, json={"error": "unauthorized"})
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "content": {
                            "frame_id": "auth-f1",
                            "app_name": "Code",
                            "window_name": "orchestrator.py",
                            "text": "def handle_chat_message",
                            "timestamp": now_iso,
                        }
                    }
                ]
            },
        )

    adapter = ScreenpipeAdapter(api_key="test-sp-token", transport=httpx.MockTransport(sp_handler))
    evs, health = await adapter.poll(db_session, enabled=True)
    assert seen_auth == ["Bearer test-sp-token"]
    assert health.status == "ok"
    assert health.connected is True
    assert len(evs) == 1
    assert evs[0].application == "Code"
    assert evs[0].source_record_id == "auth-f1"


def test_retention_pruning_removes_expired_observations(db_session) -> None:
    old = ActivityObservation(
        source="activitywatch",
        application="Firefox",
        observed_at=utc_now() - timedelta(days=120),
    )
    recent = ActivityObservation(source="activitywatch", application="Code", observed_at=utc_now())
    db_session.add_all([old, recent])
    db_session.flush()

    pruned = prune_expired_observations(db_session, retention_days=90)
    assert pruned == 1
    assert db_session.query(ActivityObservation).count() == 1


def test_os_capability_matrix_independently_profiles_wayland_x11_and_windows() -> None:
    wayland = detect_os_capabilities(system_name="Linux", env={"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0"})
    x11 = detect_os_capabilities(system_name="Linux", env={"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"})
    win = detect_os_capabilities(system_name="Windows", env={})

    assert wayland.platform_profile == "linux_wayland"
    assert wayland.absolute_window_placement.status == "unsupported"
    assert wayland.global_shortcut.status == "limited"

    assert x11.platform_profile == "linux_x11"
    assert x11.absolute_window_placement.status == "supported"
    assert x11.always_on_top.status == "supported"

    assert win.platform_profile == "windows"
    assert win.global_shortcut.status == "supported"
    assert win.startup_autostart.status == "supported"


def test_app_controller_enforces_trusted_registry_emergency_override_and_graceful_sigterm(db_session) -> None:
    permissions_svc.set_grant(db_session, "close_app", granted=True, allowlist=["Spotify", "Steam", "arbitrary-llm-bin"])

    # Arbitrary process not in trusted registry rejected even if passed in allowlist
    res_untrusted = request_graceful_close(db_session, target="arbitrary-llm-bin", dry_run=True)
    assert res_untrusted.executed is False
    assert res_untrusted.decision == "untrusted_target"

    # Unsaved work risk safeguard blocks Steam unless confirmed
    res_steam = request_graceful_close(db_session, target="Steam", confirm_unsaved_work=False, dry_run=True)
    assert res_steam.executed is False
    assert res_steam.decision == "unsaved_work_safeguard"

    # Emergency override blocks even allowlisted Spotify
    update_app_settings(db_session, {"emergency_override": True})
    res_em = request_graceful_close(db_session, target="Spotify", dry_run=True)
    assert res_em.executed is False
    assert res_em.decision == "blocked_emergency_override"

    # Turn off override -> graceful SIGTERM delivered via signal_fn
    update_app_settings(db_session, {"emergency_override": False})
    sent_signals: list[tuple[int, int]] = []
    res_ok = request_graceful_close(
        db_session,
        target="Spotify",
        warned=True,
        dry_run=False,
        pid_finder=lambda _names: [4242],
        signal_fn=lambda pid, sig: sent_signals.append((pid, sig)),
    )
    assert res_ok.executed is True
    assert res_ok.decision == "closed_gracefully"
    assert sent_signals == [(4242, signal.SIGTERM)]
