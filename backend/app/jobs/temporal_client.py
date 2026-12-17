"""Temporal Client & Durable Schedule Registration (TRD §3.4, §16)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
)

from app.config import settings
from app.jobs.temporal_workflows import (
    DailyGreetingWorkflow,
    DeadlineMonitorWorkflow,
    EnforcementSequenceWorkflow,
    FocusSessionFollowupWorkflow,
    InterventionResponseWorkflow,
    WeeklyReviewWorkflow,
)

TEMPORAL_TASK_QUEUE = "pacteus-workflows"


def get_temporal_address(address: str | None = None) -> str:
    return address or settings.temporal_address or "localhost:7233"


async def connect_temporal(address: str | None = None) -> Client:
    return await Client.connect(get_temporal_address(address))


async def check_temporal_health(address: str | None = None) -> dict[str, Any]:
    target = get_temporal_address(address)
    if not address and not settings.temporal_address:
        # Still probe localhost:7233 quickly so diagnostics reflect reality
        pass
    try:
        client = await Client.connect(target)
        _ = client.identity
        return {
            "connected": True,
            "address": target,
            "task_queue": TEMPORAL_TASK_QUEUE,
            "backend": "temporal",
            "error": None,
        }
    except Exception as exc:
        return {
            "connected": False,
            "address": target,
            "task_queue": TEMPORAL_TASK_QUEUE,
            "backend": "durable_db_fallback",
            "error": str(exc),
        }


async def ensure_temporal_schedules(client: Client) -> list[str]:
    """Register idempotent Temporal Schedules with explicit catch-up windows (TRD §16)."""
    created_or_verified: list[str] = []
    now_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    schedules = [
        (
            "pacteus-daily-greeting",
            Schedule(
                action=ScheduleActionStartWorkflow(
                    DailyGreetingWorkflow.run,
                    now_key,
                    id="scheduled-daily-greeting",
                    task_queue=TEMPORAL_TASK_QUEUE,
                ),
                spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(hours=24))]),
                policy=SchedulePolicy(
                    overlap=ScheduleOverlapPolicy.SKIP,
                    catchup_window=timedelta(hours=3),
                ),
            ),
        ),
        (
            "pacteus-deadline-monitor",
            Schedule(
                action=ScheduleActionStartWorkflow(
                    DeadlineMonitorWorkflow.run,
                    now_key,
                    id="scheduled-deadline-monitor",
                    task_queue=TEMPORAL_TASK_QUEUE,
                ),
                spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(minutes=30))]),
                policy=SchedulePolicy(
                    overlap=ScheduleOverlapPolicy.SKIP,
                    catchup_window=timedelta(minutes=90),
                ),
            ),
        ),
        (
            "pacteus-weekly-review",
            Schedule(
                action=ScheduleActionStartWorkflow(
                    WeeklyReviewWorkflow.run,
                    now_key,
                    id="scheduled-weekly-review",
                    task_queue=TEMPORAL_TASK_QUEUE,
                ),
                spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(days=7))]),
                policy=SchedulePolicy(
                    overlap=ScheduleOverlapPolicy.SKIP,
                    catchup_window=timedelta(hours=24),
                ),
            ),
        ),
    ]

    for sched_id, sched in schedules:
        try:
            await client.create_schedule(sched_id, sched)
        except ScheduleAlreadyRunningError:
            pass
        created_or_verified.append(sched_id)
    return created_or_verified


async def start_temporal_workflow(
    client: Client,
    *,
    workflow_type: str,
    workflow_id: str,
    args: list[Any],
) -> str:
    wf_map = {
        "daily_greeting": DailyGreetingWorkflow.run,
        "deadline_monitor": DeadlineMonitorWorkflow.run,
        "weekly_review": WeeklyReviewWorkflow.run,
        "focus_followup": FocusSessionFollowupWorkflow.run,
        "intervention_response": InterventionResponseWorkflow.run,
        "enforcement_sequence": EnforcementSequenceWorkflow.run,
    }
    if workflow_type not in wf_map:
        raise ValueError(f"Unknown Temporal workflow_type '{workflow_type}'")
    handle = await client.start_workflow(
        wf_map[workflow_type],
        args=args,
        id=workflow_id,
        task_queue=TEMPORAL_TASK_QUEUE,
    )
    return handle.id


async def signal_temporal_workflow(
    client: Client,
    *,
    workflow_id: str,
    signal_name: str,
    arg: Any | None = None,
) -> None:
    handle = client.get_workflow_handle(workflow_id)
    if arg is None:
        await handle.signal(signal_name)
    else:
        await handle.signal(signal_name, arg)
