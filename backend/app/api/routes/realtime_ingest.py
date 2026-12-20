"""Realtime channels: server→client domain events (WebSocket) and desktop agent → server ingest."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.infrastructure.cache import cache_backend
from app.infrastructure.db import SessionLocal, get_db
from app.infrastructure.sse import sse_broker
from app.ingest import service as ingest_svc

router = APIRouter(prefix="/api/v1", tags=["realtime"])


@router.websocket("/events/ws")
async def events_ws(ws: WebSocket) -> None:
    """Pushes every domain event as `{"event_type": ..., "data": {...}}` text frames."""
    await ws.accept()
    queue = sse_broker.subscribe()
    await ws.send_text(json.dumps({"event_type": "connected", "data": {"status": "ok", "cache_mode": cache_backend.mode}}))

    async def pump() -> None:
        while True:
            try:
                msg = await asyncio.wait_for(queue.get(), timeout=25.0)
                await ws.send_text(msg)
            except asyncio.TimeoutError:
                await ws.send_text(json.dumps({"event_type": "ping", "data": {}}))

    async def drain() -> None:
        # Reading is required to notice disconnects; clients may send {"type":"ping"}.
        while True:
            await ws.receive_text()

    tasks = [asyncio.create_task(pump()), asyncio.create_task(drain())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        sse_broker.unsubscribe(queue)
        try:
            await ws.close()
        except Exception:
            pass


@router.get("/ingest/cursor")
def ingest_cursor(db: Session = Depends(get_db)) -> dict[str, Any]:
    """First-connect handshake: how far the server already has each collector's data."""
    return ingest_svc.get_cursors(db)


@router.post("/ingest/raw")
async def ingest_raw(batch: ingest_svc.RawIngestBatch, db: Session = Depends(get_db)) -> dict[str, Any]:
    """REST backfill / fallback path. Same payload and result as one WebSocket `batch` frame."""
    return await ingest_svc.ingest_raw(db, batch)


@router.websocket("/ingest/ws")
async def ingest_ws(ws: WebSocket) -> None:
    """Live stream from a desktop agent.

    Client → server: `{"type":"batch","seq":N, ...RawIngestBatch}` | `{"type":"ping"}`
    Server → client: `{"type":"hello","cursors":{...}}`, `{"type":"ack","seq":N,...result}`,
                     `{"type":"error","seq":N,"detail":"..."}`, `{"type":"pong"}`
    """
    await ws.accept()
    with SessionLocal() as db:
        await ws.send_text(ingest_svc.encode({"type": "hello", "cursors": ingest_svc.get_cursors(db)}))
    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await ws.send_text(ingest_svc.encode({"type": "error", "detail": "invalid json"}))
                continue
            kind = msg.get("type")
            if kind == "ping":
                await ws.send_text(ingest_svc.encode({"type": "pong"}))
                continue
            seq = msg.get("seq")
            if kind != "batch":
                await ws.send_text(ingest_svc.encode({"type": "error", "seq": seq, "detail": f"unknown type {kind!r}"}))
                continue
            try:
                batch = ingest_svc.RawIngestBatch.model_validate({k: v for k, v in msg.items() if k not in {"type", "seq"}})
            except ValidationError as exc:
                await ws.send_text(ingest_svc.encode({"type": "error", "seq": seq, "detail": str(exc)[:500]}))
                continue
            try:
                with SessionLocal() as db:
                    result = await ingest_svc.ingest_raw(db, batch)
                await ws.send_text(ingest_svc.encode({"type": "ack", "seq": seq, **result}))
            except Exception as exc:  # keep the stream alive; the agent can retry via REST
                await ws.send_text(ingest_svc.encode({"type": "error", "seq": seq, "detail": f"{type(exc).__name__}: {exc}"[:500]}))
    except WebSocketDisconnect:
        return


