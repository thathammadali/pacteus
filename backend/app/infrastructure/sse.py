"""SSE broker with Redis Pub/Sub cross-process fan-out when Redis is active (TRD §3.5)."""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any

from app.infrastructure.cache import cache_backend

EVENTS_CHANNEL = "pacteus:events"


class SSEBroker:
    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[str]] = set()

    def subscribe(self) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=100)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        self._subscribers.discard(queue)

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        payload = json.dumps({"event_type": event_type, "data": data}, default=str)
        # Fan out over Redis Pub/Sub when Redis is connected (no-op on memory backend)
        cache_backend.publish_pubsub(EVENTS_CHANNEL, payload)
        for q in list(self._subscribers):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    async def stream(self) -> AsyncGenerator[str, None]:
        queue = self.subscribe()
        try:
            yield f"event: connected\ndata: {json.dumps({'status': 'ok', 'cache_mode': cache_backend.mode})}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"event: domain_event\ndata: {msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            self.unsubscribe(queue)


sse_broker = SSEBroker()
