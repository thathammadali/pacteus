"""Standalone Temporal Worker process for Pacteus durable workflows & schedules.

Run:
    cd backend && ./.venv/bin/python -m app.jobs.temporal_worker
"""
from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor

from temporalio.worker import Worker

from app.jobs.temporal_activities import ALL_TEMPORAL_ACTIVITIES
from app.jobs.temporal_client import (
    TEMPORAL_TASK_QUEUE,
    connect_temporal,
    ensure_temporal_schedules,
    get_temporal_address,
)
from app.jobs.temporal_workflows import ALL_TEMPORAL_WORKFLOWS

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("pacteus.temporal_worker")


async def run_worker(address: str | None = None) -> None:
    target = get_temporal_address(address)
    logger.info("Connecting Pacteus Temporal worker to %s (queue=%s)", target, TEMPORAL_TASK_QUEUE)
    client = await connect_temporal(target)
    schedules = await ensure_temporal_schedules(client)
    logger.info("Registered Temporal schedules: %s", schedules)

    with ThreadPoolExecutor(max_workers=8) as executor:
        worker = Worker(
            client,
            task_queue=TEMPORAL_TASK_QUEUE,
            workflows=ALL_TEMPORAL_WORKFLOWS,
            activities=ALL_TEMPORAL_ACTIVITIES,
            activity_executor=executor,
        )
        logger.info("Pacteus Temporal worker running...")
        await worker.run()


if __name__ == "__main__":
    asyncio.run(run_worker())
