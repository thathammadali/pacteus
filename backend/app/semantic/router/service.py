"""Stage 1 Domain Router service."""
from __future__ import annotations

from datetime import datetime
import time
from typing import Any

from sqlalchemy.orm import Session

from app.agent.providers.base import ModelProvider
from app.agent.runtime.validator import get_output_schema, validate_capability_output
from app.application.time_context import format_local_clock
from app.infrastructure.db import utc_now
from app.infrastructure.telemetry import record_telemetry
from app.semantic.router.prompts import build_router_system_prompt
from app.semantic.router.schemas import DomainRouterOutput


async def route_message(
    db: Session,
    provider: ModelProvider,
    *,
    message: str,
    recent_messages: list[dict[str, str]] | None = None,
    pending_assistant_question: str | None = None,
    open_aliases: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
    tz_name: str = "Asia/Karachi",
    reasoning_sink: list[str] | None = None,
) -> tuple[DomainRouterOutput, dict[str, Any]]:
    """
    Invoke the lightweight Stage 1 Domain Router at temperature=0.0 using minimal context.
    Returns (DomainRouterOutput, telemetry_dict).
    """
    t0 = time.perf_counter()
    system_prompt = build_router_system_prompt()
    schema = get_output_schema("domain_router")
    trimmed_recent = [
        {**m, "content": str(m.get("content") or "")[:500]}
        for m in (recent_messages or [])[-2:]
    ]
    payload = {
        "input": {"message": message},
        "context": {
            "current_local_time": format_local_clock(now or utc_now(), tz_name),
            "pending_assistant_question": pending_assistant_question,
            "recent_messages": trimmed_recent,
            "open_aliases": (open_aliases or [])[:6],
        },
    }
    resp = await provider.complete_json(
        capability="domain_router",
        system_prompt=system_prompt,
        user_payload=payload,
        json_schema=schema,
        demos=[],
        temperature=0.0,
    )
    if reasoning_sink is not None and getattr(resp, "reasoning_text", None):
        reasoning_sink.append(str(resp.reasoning_text))

    validated = validate_capability_output("domain_router", resp.content)
    parsed = DomainRouterOutput.model_validate(validated)
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    record_telemetry(
        db,
        metric_type="llm_call",
        component="domain_router",
        ok=True,
        latency_ms=latency_ms,
        tokens_in=resp.prompt_tokens,
        tokens_out=resp.completion_tokens,
        detail_code=",".join(parsed.routing_groups) or parsed.turn_kind,
    )
    meta = {
        "router_ms": latency_ms,
        "router_tokens_in": resp.prompt_tokens or 0,
        "router_tokens_out": resp.completion_tokens or 0,
    }
    return parsed, meta
