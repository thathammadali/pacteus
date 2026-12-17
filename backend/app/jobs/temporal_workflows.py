"""Durable Temporal Workflows (TRD §3.4, §7.3, §16)."""
from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from app.jobs.temporal_activities import (
        AuthorizedCloseInput,
        DeliverInterventionInput,
        EnforcementWarningInput,
        FocusFollowupInput,
        deliver_intervention_activity,
        execute_authorized_close_activity,
        record_focus_followup_activity,
        run_daily_greeting_activity,
        run_deadline_monitor_activity,
        run_weekly_review_activity,
        send_enforcement_warning_activity,
    )

DEFAULT_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=3,
)


@workflow.defn
class DailyGreetingWorkflow:
    @workflow.run
    async def run(self, date_key: str) -> dict[str, Any]:
        return await workflow.execute_activity(
            run_daily_greeting_activity,
            f"daily_greeting:{date_key}",
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=DEFAULT_RETRY,
        )


@workflow.defn
class DeadlineMonitorWorkflow:
    @workflow.run
    async def run(self, run_key: str) -> dict[str, Any]:
        return await workflow.execute_activity(
            run_deadline_monitor_activity,
            f"deadline_monitor:{run_key}",
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=DEFAULT_RETRY,
        )


@workflow.defn
class WeeklyReviewWorkflow:
    @workflow.run
    async def run(self, week_key: str) -> dict[str, Any]:
        return await workflow.execute_activity(
            run_weekly_review_activity,
            f"weekly_review:{week_key}",
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=DEFAULT_RETRY,
        )


@workflow.defn
class FocusSessionFollowupWorkflow:
    """Durable focus-session lifecycle workflow with pause/end signals (TRD §3.4)."""

    def __init__(self) -> None:
        self._ended = False

    @workflow.signal
    def end_session(self) -> None:
        self._ended = True

    @workflow.query
    def is_ended(self) -> bool:
        return self._ended

    @workflow.run
    async def run(self, session_id: str, label: str, duration_seconds: int = 1500) -> dict[str, Any]:
        try:
            await workflow.wait_condition(
                lambda: self._ended,
                timeout=timedelta(seconds=max(1, duration_seconds)),
            )
        except asyncio.TimeoutError:
            pass
        return await workflow.execute_activity(
            record_focus_followup_activity,
            FocusFollowupInput(
                idempotency_key=f"focus_followup:{session_id}",
                session_id=session_id,
                label=label,
            ),
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=DEFAULT_RETRY,
        )


@workflow.defn
class InterventionResponseWorkflow:
    """Durable intervention sequence waiting for human response signal with timeout (TRD §3.4)."""

    def __init__(self) -> None:
        self._response: str | None = None

    @workflow.signal
    def user_response(self, response: str) -> None:
        self._response = response

    @workflow.query
    def current_response(self) -> str | None:
        return self._response

    @workflow.run
    async def run(
        self,
        category: str,
        level: int,
        urgency: str,
        message: str,
        timeout_seconds: int = 1800,
    ) -> dict[str, Any]:
        wf_id = workflow.info().workflow_id
        delivered = await workflow.execute_activity(
            deliver_intervention_activity,
            DeliverInterventionInput(
                idempotency_key=f"iv:{wf_id}",
                category=category,
                level=level,
                urgency=urgency,
                message=message,
            ),
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=DEFAULT_RETRY,
        )
        timed_out = False
        try:
            await workflow.wait_condition(
                lambda: self._response is not None,
                timeout=timedelta(seconds=max(1, timeout_seconds)),
            )
        except asyncio.TimeoutError:
            timed_out = True
        return {
            "delivered": delivered,
            "user_response": self._response,
            "timed_out": timed_out,
        }


@workflow.defn
class EnforcementSequenceWorkflow:
    """
    Permissioned enforcement sequence (TRD §3.4, §7.3):
    1. Deliver warning intervention.
    2. Durable grace-period timer interruptible by user cancel/execute_now signal.
    3. Final authorization & emergency-override re-check immediately before execution.
    """

    def __init__(self) -> None:
        self._cancelled = False
        self._execute_now = False

    @workflow.signal
    def cancel(self) -> None:
        self._cancelled = True

    @workflow.signal
    def execute_now(self) -> None:
        self._execute_now = True

    @workflow.query
    def status_flags(self) -> dict[str, bool]:
        return {"cancelled": self._cancelled, "execute_now": self._execute_now}

    @workflow.run
    async def run(self, target: str, grace_seconds: int = 60, dry_run: bool = True) -> dict[str, Any]:
        wf_id = workflow.info().workflow_id
        warn_res = await workflow.execute_activity(
            send_enforcement_warning_activity,
            EnforcementWarningInput(
                idempotency_key=f"warn:{wf_id}",
                target=target,
                grace_seconds=grace_seconds,
            ),
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=DEFAULT_RETRY,
        )

        try:
            await workflow.wait_condition(
                lambda: self._cancelled or self._execute_now,
                timeout=timedelta(seconds=max(1, grace_seconds)),
            )
        except asyncio.TimeoutError:
            pass

        if self._cancelled:
            return {"status": "cancelled", "warning": warn_res, "execution": None}

        exec_res = await workflow.execute_activity(
            execute_authorized_close_activity,
            AuthorizedCloseInput(
                idempotency_key=f"exec:{wf_id}",
                target=target,
                dry_run=dry_run,
            ),
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=DEFAULT_RETRY,
        )
        return {
            "status": "completed" if exec_res.get("executed") else "denied_or_aborted",
            "warning": warn_res,
            "execution": exec_res,
        }


ALL_TEMPORAL_WORKFLOWS = [
    DailyGreetingWorkflow,
    DeadlineMonitorWorkflow,
    WeeklyReviewWorkflow,
    FocusSessionFollowupWorkflow,
    InterventionResponseWorkflow,
    EnforcementSequenceWorkflow,
]
