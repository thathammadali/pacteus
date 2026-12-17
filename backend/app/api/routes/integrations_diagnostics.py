"""Integrations (ActivityWatch, Screenpipe, OS), Settings, Workflows, Jobs & Diagnostics routes."""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.infrastructure.cache import cache_backend
from app.infrastructure.db import get_db, utc_now
from app.infrastructure.models import ActivityObservation, CollectorCursor, RuntimeTelemetry
from app.infrastructure.telemetry import get_or_create_settings, summarize_telemetry, update_app_settings
from app.integrations.collector_manager import collector_manager
from app.integrations.os.app_controller import TRUSTED_APP_REGISTRY, request_graceful_close
from app.integrations.os.capabilities import detect_os_capabilities
from app.integrations.screenpipe.adapter import _resolve_screenpipe_api_key
from app.jobs import scheduler as job_scheduler
from app.jobs import temporal_client as temporal_cli
from app.jobs import workflow_runtime as wf_rt

router = APIRouter(prefix="/api/v1", tags=["integrations_diagnostics"])


class AppSettingsUpdateIn(BaseModel):
    monitoring_paused: bool | None = None
    emergency_override: bool | None = None
    quiet_hours_start: int | None = Field(default=None, ge=0, le=23)
    quiet_hours_end: int | None = Field(default=None, ge=0, le=23)
    activitywatch_enabled: bool | None = None
    activitywatch_url: str | None = None
    screenpipe_enabled: bool | None = None
    screenpipe_url: str | None = None
    denied_apps: list[str] | None = None
    retention_days: int | None = Field(default=None, ge=1, le=3650)
    floating_max_width: int | None = Field(default=None, ge=340, le=1600)
    floating_max_height: int | None = Field(default=None, ge=380, le=1400)
    intervention_mode: str | None = None


class CloseAppIn(BaseModel):
    target: str
    warned: bool = True
    confirm_unsaved_work: bool = False
    dry_run: bool = False


class StartWorkflowIn(BaseModel):
    workflow_type: str
    workflow_id: str | None = None
    record_refs: dict[str, Any] = Field(default_factory=dict)
    state_data: dict[str, Any] = Field(default_factory=dict)
    timeout_minutes: int | None = None


class SignalWorkflowIn(BaseModel):
    signal_name: str
    payload: dict[str, Any] = Field(default_factory=dict)


@router.get("/settings")
def get_settings(db: Session = Depends(get_db)) -> dict[str, Any]:
    st = get_or_create_settings(db)
    db.commit()
    return {
        "monitoring_paused": st.monitoring_paused,
        "emergency_override": st.emergency_override,
        "quiet_hours_start": st.quiet_hours_start,
        "quiet_hours_end": st.quiet_hours_end,
        "activitywatch_enabled": st.activitywatch_enabled,
        "activitywatch_url": st.activitywatch_url,
        "screenpipe_enabled": st.screenpipe_enabled,
        "screenpipe_url": st.screenpipe_url,
        "denied_apps": st.denied_apps,
        "retention_days": st.retention_days,
        "daily_greeting_last_date": st.daily_greeting_last_date,
        "floating_max_width": int(getattr(st, "floating_max_width", 560) or 560),
        "floating_max_height": int(getattr(st, "floating_max_height", 760) or 760),
        "intervention_mode": str(getattr(st, "intervention_mode", "balanced") or "balanced"),
        "last_backup_at": st.last_backup_at.isoformat() if st.last_backup_at else None,
    }


@router.patch("/settings")
def patch_settings(body: AppSettingsUpdateIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.companion import state_manager as comp_mgr
    from app.infrastructure.sse import sse_broker

    try:
        st = update_app_settings(db, body.model_dump(exclude_unset=True), actor="user")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if body.intervention_mode is not None:
        comp_mgr.sync_companion_state(db, intervention_mode=st.intervention_mode)
    db.commit()
    if body.floating_max_width is not None or body.floating_max_height is not None:
        sse_broker.publish(
            "settings.updated",
            {
                "floating_max_width": int(st.floating_max_width),
                "floating_max_height": int(st.floating_max_height),
                "intervention_mode": str(getattr(st, "intervention_mode", "balanced") or "balanced"),
            },
        )
    return get_settings(db)


@router.get("/integrations/status")
async def get_integrations_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    status = await collector_manager.get_status(db)
    db.commit()
    return status


@router.post("/integrations/poll")
async def poll_collectors(db: Session = Depends(get_db)) -> dict[str, Any]:
    res = await collector_manager.poll_once(db, coalesce=False, send_os_notifications=False)
    db.commit()
    return res


def _read_journal_tail(units: list[str], lines: int = 50) -> list[str]:
    cmd = ["journalctl", "--user", "--no-pager", "--output=short-iso", "-n", str(lines)]
    for u in units:
        cmd.extend(["-u", u])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=2.0, check=False)
        if proc.returncode == 0 and proc.stdout:
            return [ln[-500:] for ln in proc.stdout.splitlines() if ln.strip()][-lines:]
    except Exception:
        pass
    return []


def _read_screenpipe_log_tail(lines: int = 60) -> tuple[str | None, list[str]]:
    sp_dir = Path.home() / ".screenpipe"
    try:
        candidates = sorted(
            [p for p in sp_dir.glob("*.log") if p.is_file()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if candidates:
            log_path = candidates[0]
            with log_path.open("r", encoding="utf-8", errors="replace") as fh:
                content_lines = fh.readlines()[-lines:]
            return str(log_path), [ln.rstrip("\r\n")[-500:] for ln in content_lines if ln.strip()]
    except Exception:
        pass
    return None, _read_journal_tail(["pacteus-screenpipe", "personal-os-screenpipe"], lines=lines)


async def _fetch_raw_activitywatch(aw_url: str, enabled: bool, limit: int) -> dict[str, Any]:
    base = aw_url.rstrip("/")
    service_logs = await asyncio.to_thread(
        _read_journal_tail,
        ["pacteus-activitywatch", "pacteus-aw-watcher", "personal-os-activitywatch", "personal-os-aw-watcher"],
        50,
    )
    if not enabled:
        return {
            "endpoint": base,
            "enabled": False,
            "connected": False,
            "error": "Disabled in settings",
            "buckets": [],
            "raw_events": [],
            "service_logs": service_logs,
        }
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            buckets_resp = await client.get(f"{base}/api/0/buckets/")
            buckets_resp.raise_for_status()
            buckets_map: dict[str, Any] = buckets_resp.json()
            target_buckets = [
                bid
                for bid, meta in buckets_map.items()
                if str(meta.get("type", "")) in {"currentwindow", "afkstatus", "web.tab.current"}
                or bid.startswith(("aw-watcher-window", "aw-watcher-afk", "aw-watcher-web", "aw-awatcher"))
            ]
            if not target_buckets:
                target_buckets = list(buckets_map.keys())[:6]

            async def _fetch_bucket(bid: str) -> list[dict[str, Any]]:
                ev_r = await client.get(f"{base}/api/0/buckets/{bid}/events", params={"limit": limit})
                if ev_r.status_code != 200:
                    return []
                rows = ev_r.json()
                return [
                    {
                        "bucket_id": bid,
                        "id": r.get("id"),
                        "timestamp": r.get("timestamp"),
                        "duration": r.get("duration"),
                        "data": r.get("data") or {},
                    }
                    for r in rows
                    if isinstance(r, dict)
                ]

            results = await asyncio.gather(*(_fetch_bucket(bid) for bid in target_buckets), return_exceptions=True)
            raw_events: list[dict[str, Any]] = []
            for res in results:
                if isinstance(res, list):
                    raw_events.extend(res)
            raw_events.sort(key=lambda r: str(r.get("timestamp") or ""), reverse=True)
            bucket_summaries = [
                {
                    "id": bid,
                    "type": (meta or {}).get("type"),
                    "client": (meta or {}).get("client"),
                    "hostname": (meta or {}).get("hostname"),
                }
                for bid, meta in buckets_map.items()
            ]
            return {
                "endpoint": base,
                "enabled": True,
                "connected": True,
                "error": None,
                "buckets": bucket_summaries,
                "raw_events": raw_events[: limit * 2],
                "service_logs": service_logs,
            }
    except Exception as exc:
        return {
            "endpoint": base,
            "enabled": True,
            "connected": False,
            "error": str(exc),
            "buckets": [],
            "raw_events": [],
            "service_logs": service_logs,
        }


async def _fetch_raw_screenpipe(sp_url: str, enabled: bool, limit: int) -> dict[str, Any]:
    base = sp_url.rstrip("/")
    log_file, service_logs = await asyncio.to_thread(_read_screenpipe_log_tail, 60)
    if not enabled:
        return {
            "endpoint": base,
            "enabled": False,
            "connected": False,
            "error": "Disabled in settings",
            "health": None,
            "raw_items": [],
            "log_file": log_file,
            "service_logs": service_logs,
        }
    try:
        token = await asyncio.to_thread(_resolve_screenpipe_api_key, None, force_refresh=False)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with httpx.AsyncClient(timeout=2.5) as client:
            health_task = client.get(f"{base}/health")
            search_task = client.get(
                f"{base}/search",
                params={"content_type": "all", "limit": limit},
                headers=headers,
            )
            health_resp, search_resp = await asyncio.gather(health_task, search_task)
            if search_resp.status_code in {401, 403}:
                fresh = await asyncio.to_thread(_resolve_screenpipe_api_key, None, force_refresh=True)
                if fresh:
                    search_resp = await client.get(
                        f"{base}/search",
                        params={"content_type": "all", "limit": limit},
                        headers={"Authorization": f"Bearer {fresh}"},
                    )
            health_json = health_resp.json() if health_resp.status_code == 200 else {"status_code": health_resp.status_code}
            search_resp.raise_for_status()
            payload = search_resp.json()
            items = payload.get("data", []) if isinstance(payload, dict) else []
            raw_items: list[dict[str, Any]] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                content = item.get("content") or item
                text = str(content.get("text") or content.get("transcription") or "").strip()
                raw_items.append(
                    {
                        "type": item.get("type") or "OCR",
                        "timestamp": content.get("timestamp"),
                        "app_name": content.get("app_name") or content.get("app"),
                        "window_name": content.get("window_name") or content.get("window_title"),
                        "browser_url": content.get("browser_url") or content.get("url"),
                        "text": text,
                        "is_empty_ocr": len(text) == 0,
                        "raw": item,
                    }
                )
            return {
                "endpoint": base,
                "enabled": True,
                "connected": health_resp.status_code == 200,
                "error": None,
                "health": health_json,
                "raw_items": raw_items,
                "log_file": log_file,
                "service_logs": service_logs,
            }
    except Exception as exc:
        return {
            "endpoint": base,
            "enabled": True,
            "connected": False,
            "error": str(exc),
            "health": None,
            "raw_items": [],
            "log_file": log_file,
            "service_logs": service_logs,
        }


@router.get("/integrations/logs")
async def get_collector_logs(
    limit: int = Query(default=40, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Raw ActivityWatch + Screenpipe data/logs + Pacteus ingestion cursors & observations."""
    st = get_or_create_settings(db)
    aw_task = _fetch_raw_activitywatch(st.activitywatch_url, st.activitywatch_enabled, limit)
    sp_task = _fetch_raw_screenpipe(st.screenpipe_url, st.screenpipe_enabled, limit)

    cursors = (
        db.query(CollectorCursor)
        .order_by(CollectorCursor.source.asc(), CollectorCursor.bucket_id.asc())
        .all()
    )
    observations = (
        db.query(ActivityObservation)
        .order_by(ActivityObservation.observed_at.desc())
        .limit(limit)
        .all()
    )
    poll_telemetry = (
        db.query(RuntimeTelemetry)
        .filter(RuntimeTelemetry.metric_type == "collector_poll")
        .order_by(RuntimeTelemetry.created_at.desc())
        .limit(30)
        .all()
    )

    ingested = {
        "cursors": [
            {
                "source": c.source,
                "bucket_id": c.bucket_id,
                "last_status": c.last_status,
                "last_event_timestamp": c.last_event_timestamp.isoformat() if c.last_event_timestamp else None,
                "last_poll_at": c.last_poll_at.isoformat() if c.last_poll_at else None,
                "events_ingested": c.events_ingested,
                "last_error": c.last_error,
            }
            for c in cursors
        ],
        "observations": [
            {
                "id": o.id,
                "source": o.source,
                "application": o.application,
                "window_title": o.window_title,
                "content_label": o.content_label,
                "duration_seconds": o.duration_seconds,
                "interpretation_label": o.interpretation_label,
                "observed_at": o.observed_at.isoformat() if o.observed_at else None,
            }
            for o in observations
        ],
        "poll_telemetry": [
            {
                "component": t.component,
                "ok": t.ok,
                "detail_code": t.detail_code,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in poll_telemetry
        ],
    }

    aw_data, sp_data = await asyncio.gather(aw_task, sp_task)
    return {
        "fetched_at": utc_now().isoformat(),
        "activitywatch": aw_data,
        "screenpipe": sp_data,
        "ingested": ingested,
    }


@router.get("/integrations/os/capabilities")
def get_os_capabilities() -> dict[str, Any]:
    return detect_os_capabilities().to_dict()


@router.get("/integrations/os/trusted-apps")
def list_trusted_apps() -> list[dict[str, Any]]:
    return [
        {
            "app_id": e.app_id,
            "display_name": e.display_name,
            "category": e.category,
            "unsaved_work_risk": e.unsaved_work_risk,
        }
        for e in TRUSTED_APP_REGISTRY.values()
    ]


@router.post("/integrations/os/close-app")
def close_application(body: CloseAppIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    res = request_graceful_close(
        db,
        target=body.target,
        actor="api_request",
        warned=body.warned,
        confirm_unsaved_work=body.confirm_unsaved_work,
        dry_run=body.dry_run,
    )
    db.commit()
    return {
        "executed": res.executed,
        "decision": res.decision,
        "target": res.target,
        "reason": res.reason,
        "pids_signaled": res.pids_signaled,
    }


@router.get("/workflows")
def get_workflows(limit: int = 50, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return [
        {
            "workflow_id": w.workflow_id,
            "workflow_type": w.workflow_type,
            "version": w.version,
            "status": w.status,
            "current_step": w.current_step,
            "record_refs": w.record_refs,
            "state_data": w.state_data,
            "pending_approval": w.pending_approval,
            "retry_count": w.retry_count,
            "last_error": w.last_error,
            "updated_at": w.updated_at.isoformat(),
        }
        for w in wf_rt.list_workflows(db, limit=limit)
    ]


@router.post("/workflows/start")
async def start_workflow_route(body: StartWorkflowIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    # Prefer Temporal when server is reachable; cleanly fall back to durable SQLAlchemy workflow engine
    t_health = await temporal_cli.check_temporal_health()
    if t_health["connected"] and body.workflow_type in {
        "daily_greeting",
        "deadline_monitor",
        "weekly_review",
        "focus_followup",
        "intervention_response",
        "enforcement_sequence",
    }:
        try:
            client = await temporal_cli.connect_temporal()
            wf_id = body.workflow_id or f"{body.workflow_type}:{body.record_refs.get('target', 'run')}"
            args = list(body.state_data.get("args", []))
            if not args and body.workflow_type == "enforcement_sequence":
                args = [
                    str(body.record_refs.get("target") or body.state_data.get("target", "")),
                    int(body.state_data.get("grace_seconds", 60)),
                    bool(body.state_data.get("dry_run", True)),
                ]
            elif not args and body.workflow_type in {"daily_greeting", "deadline_monitor", "weekly_review"}:
                args = [wf_id]
            started_id = await temporal_cli.start_temporal_workflow(
                client,
                workflow_type=body.workflow_type,
                workflow_id=wf_id,
                args=args,
            )
            return {"workflow_id": started_id, "backend": "temporal", "status": "running"}
        except Exception:
            pass

    wf = wf_rt.start_workflow(
        db,
        workflow_type=body.workflow_type,
        workflow_id=body.workflow_id,
        record_refs=body.record_refs,
        state_data=body.state_data,
        timeout_minutes=body.timeout_minutes,
    )
    db.commit()
    return {
        "workflow_id": wf.workflow_id,
        "backend": "durable_db_fallback",
        "status": wf.status,
        "current_step": wf.current_step,
        "state_data": wf.state_data,
    }


@router.post("/workflows/{workflow_id}/signal")
def signal_workflow_route(workflow_id: str, body: SignalWorkflowIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        wf = wf_rt.signal_workflow(db, workflow_id, signal_name=body.signal_name, payload=body.payload)
        db.commit()
        return {"workflow_id": wf.workflow_id, "status": wf.status, "current_step": wf.current_step, "state_data": wf.state_data}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/workflows/recover")
def recover_workflows_route(db: Session = Depends(get_db)) -> dict[str, Any]:
    resumed = wf_rt.recover_pending_workflows(db)
    db.commit()
    return {"recovered_count": len(resumed), "workflow_ids": [w.workflow_id for w in resumed]}


@router.get("/jobs")
def list_scheduled_jobs(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    jobs = job_scheduler.list_jobs(db)
    db.commit()
    return [
        {
            "job_key": j.job_key,
            "job_type": j.job_type,
            "interval_minutes": j.interval_minutes,
            "catch_up_policy": j.catch_up_policy,
            "enabled": j.enabled,
            "next_run_at": j.next_run_at.isoformat(),
            "last_run_at": j.last_run_at.isoformat() if j.last_run_at else None,
            "last_status": j.last_status,
            "missed_runs_summarized": j.missed_runs_summarized,
        }
        for j in jobs
    ]


@router.post("/jobs/run-due")
def run_due_jobs_route(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    res = job_scheduler.run_due_jobs(db)
    db.commit()
    return res


@router.get("/diagnostics")
async def get_diagnostics(db: Session = Depends(get_db)) -> dict[str, Any]:
    """TRD §17 structured local diagnostics without raw conversation leakage."""
    st = get_or_create_settings(db)
    collectors = await collector_manager.get_status(db)
    telemetry = summarize_telemetry(db)
    workflows = wf_rt.list_workflows(db, limit=20)
    jobs = job_scheduler.list_jobs(db)
    temporal_status = await temporal_cli.check_temporal_health()
    db_dialect = db.get_bind().dialect.name if db.get_bind() is not None else "unknown"
    db.commit()
    return {
        "database_dialect": db_dialect,
        "vector_search_mode": "pgvector",
        "cache_mode": cache_backend.mode,
        "temporal": temporal_status,
        "emergency_override": st.emergency_override,
        "monitoring_paused": st.monitoring_paused,
        "screen_observation_active": collectors["screen_observation_active"],
        "last_backup_at": st.last_backup_at.isoformat() if st.last_backup_at else None,
        "os_capabilities": detect_os_capabilities().to_dict(),
        "collectors": collectors["sources"],
        "telemetry": telemetry,
        "active_workflows": sum(1 for w in workflows if w.status in {"running", "waiting_timer", "waiting_signal"}),
        "scheduled_jobs": len(jobs),
    }


@router.get("/diagnostics/semantic-shadow")
def get_semantic_shadow_diagnostics(limit: int = 50) -> dict[str, Any]:
    """Inspect Stage 1+2 semantic shadow comparison telemetry and registry status."""
    from app.semantic.registry.definitions import get_status_report
    from app.semantic.shadow import get_shadow_report

    return {
        "shadow": get_shadow_report(limit=max(1, min(limit, 200))),
        "registry_status": get_status_report(),
    }
