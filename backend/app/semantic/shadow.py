"""Read-only Shadow Mode comparison, rollback reporting, and privacy-safe diagnostics."""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import threading
from typing import Any

from sqlalchemy.orm import Session

from app.agent.providers.base import ModelProvider
from app.config import settings
from app.infrastructure.models import CommandProposal
from app.infrastructure.telemetry import record_telemetry
from app.semantic.extraction.orchestrator import run_semantic_pipeline


@dataclass
class ShadowComparisonRecord:
    recorded_at: str
    conversation_id: str
    message_sha256_prefix: str
    message_length: int
    legacy_intents: list[str]
    v2_turn_kind: str
    v2_routed_groups: list[str]
    legacy_commands: list[str]
    v2_commands: list[str]
    agreed: bool
    extra_legacy_commands: list[str]
    extra_v2_commands: list[str]
    legacy_memory_count: int
    v2_memory_count: int
    memory_pollution_prevented: int
    rejected_candidates: list[dict[str, str]] = field(default_factory=list)
    telemetry: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


_LOCK = threading.Lock()
_SHADOW_RING: deque[ShadowComparisonRecord] = deque(maxlen=200)


def clear_shadow_history() -> None:
    """Clear in-memory shadow comparison buffer (used in isolated tests)."""
    with _LOCK:
        _SHADOW_RING.clear()


def _message_digest(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:12]


async def run_shadow_evaluation(
    db: Session,
    provider: ModelProvider,
    *,
    conv_id: str,
    user_msg_id: str | None,
    user_message: str,
    recent_messages: list[dict[str, str]] | None,
    pending_assistant_question: str | None,
    legacy_intents: list[str],
    legacy_proposals: list[CommandProposal],
    tz_name: str = "Asia/Karachi",
    default_currency: str = "PKR",
) -> dict[str, Any]:
    """
    Execute the Stage 1 + Stage 2 v2 pipeline strictly read-only beside legacy extraction.
    NEVER creates, updates, deletes, or executes CommandProposals or domain rows.
    """
    legacy_cmds = sorted(p.command_type for p in legacy_proposals)
    legacy_mem = sum(1 for p in legacy_proposals if p.command_type == "memory.add")
    digest = _message_digest(user_message)
    now_iso = datetime.now(timezone.utc).isoformat()

    try:
        res = await run_semantic_pipeline(
            db,
            provider,
            conv_id=conv_id,
            user_msg_id=user_msg_id,
            user_message=user_message,
            recent_messages=recent_messages,
            pending_assistant_question=pending_assistant_question,
            tz_name=tz_name,
            default_currency=default_currency,
        )
        accepted = res.extraction_outcome.accepted if res.extraction_outcome else []
        rejected = res.extraction_outcome.rejected if res.extraction_outcome else []
        v2_cmds = sorted(a.command_type for a in accepted)
        v2_mem = sum(1 for a in accepted if a.command_type == "memory.add")

        legacy_set = set(legacy_cmds)
        v2_set = set(v2_cmds)
        agreed = legacy_cmds == v2_cmds
        rec = ShadowComparisonRecord(
            recorded_at=now_iso,
            conversation_id=conv_id,
            message_sha256_prefix=digest,
            message_length=len(user_message or ""),
            legacy_intents=list(legacy_intents),
            v2_turn_kind=res.router_output.turn_kind,
            v2_routed_groups=list(res.routed_groups),
            legacy_commands=legacy_cmds,
            v2_commands=v2_cmds,
            agreed=agreed,
            extra_legacy_commands=sorted(legacy_set - v2_set),
            extra_v2_commands=sorted(v2_set - legacy_set),
            legacy_memory_count=legacy_mem,
            v2_memory_count=v2_mem,
            memory_pollution_prevented=max(0, legacy_mem - v2_mem),
            rejected_candidates=list(rejected),
            telemetry=dict(res.telemetry),
        )
        record_telemetry(
            db,
            metric_type="semantic_shadow",
            component="shadow_evaluator",
            ok=agreed,
            latency_ms=res.telemetry.get("total_semantic_ms"),
            detail_code="agree" if agreed else f"diff:leg={len(legacy_cmds)},v2={len(v2_cmds)}",
        )
    except Exception as exc:
        rec = ShadowComparisonRecord(
            recorded_at=now_iso,
            conversation_id=conv_id,
            message_sha256_prefix=digest,
            message_length=len(user_message or ""),
            legacy_intents=list(legacy_intents),
            v2_turn_kind="error",
            v2_routed_groups=[],
            legacy_commands=legacy_cmds,
            v2_commands=[],
            agreed=False,
            extra_legacy_commands=sorted(set(legacy_cmds)),
            extra_v2_commands=[],
            legacy_memory_count=legacy_mem,
            v2_memory_count=0,
            memory_pollution_prevented=0,
            error=type(exc).__name__,
        )

    with _LOCK:
        _SHADOW_RING.append(rec)

    return {
        "agreed": rec.agreed,
        "v2_turn_kind": rec.v2_turn_kind,
        "v2_routed_groups": rec.v2_routed_groups,
        "legacy_commands": rec.legacy_commands,
        "v2_commands": rec.v2_commands,
        "memory_pollution_prevented": rec.memory_pollution_prevented,
        "rejected_count": len(rec.rejected_candidates),
        "telemetry": rec.telemetry,
        "error": rec.error,
    }


def get_shadow_report(limit: int = 50) -> dict[str, Any]:
    """Summarize recent shadow comparisons without exposing raw user message content."""
    with _LOCK:
        items = list(_SHADOW_RING)

    total = len(items)
    agreed_count = sum(1 for r in items if r.agreed)
    error_count = sum(1 for r in items if r.error is not None)
    mem_prevented = sum(r.memory_pollution_prevented for r in items)
    latencies = [float(r.telemetry["total_semantic_ms"]) for r in items if r.telemetry.get("total_semantic_ms") is not None]
    avg_latency = round(sum(latencies) / len(latencies), 2) if latencies else None

    disagreements = [asdict(r) for r in reversed(items) if not r.agreed][:limit]
    recent = [asdict(r) for r in reversed(items)][:limit]

    return {
        "semantic_pipeline_mode": settings.semantic_pipeline_mode,
        "total_comparisons": total,
        "agreed_count": agreed_count,
        "disagreed_count": total - agreed_count,
        "error_count": error_count,
        "agreement_rate": round(agreed_count / total, 4) if total else None,
        "memory_pollution_prevented_total": mem_prevented,
        "avg_v2_semantic_ms": avg_latency,
        "recent_disagreements": disagreements,
        "recent": recent,
    }
