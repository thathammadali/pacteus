"""Tests for real Temporal workflows/activities/signals, pgvector dialect & hybrid search, and Redis coordination."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Column, MetaData, Table
from sqlalchemy.dialects import postgresql
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from app.infrastructure.cache import InMemoryCacheBackend, RedisCacheBackend
from app.infrastructure.models import PortableVector
from app.infrastructure.sse import EVENTS_CHANNEL, SSEBroker
from app.jobs.temporal_activities import (
    AuthorizedCloseInput,
    EnforcementWarningInput,
    FocusFollowupInput,
)
from app.jobs.temporal_workflows import (
    EnforcementSequenceWorkflow,
    FocusSessionFollowupWorkflow,
    InterventionResponseWorkflow,
)
from app.memory import service as memory_svc


def test_pgvector_column_compiles_to_vector_on_postgres() -> None:
    md = MetaData()
    tbl = Table("vec_test", md, Column("embedding", PortableVector(768)))
    pg_sql = str(tbl.c.embedding.type.compile(dialect=postgresql.dialect()))
    assert pg_sql.upper() == "VECTOR(768)"


def test_hybrid_semantic_memory_stores_768_dim_vectors_and_ranks_matches(db_session) -> None:
    import pytest

    if memory_svc.embed_text("probe") is None:
        pytest.skip(f"no embedding engine available here: {memory_svc.get_last_embedding_error()}")
    m1, _ = memory_svc.add_memory(
        db_session,
        category="identity_preference",
        statement="Prefers quiet morning deep-work coding blocks before noon",
    )
    m2, _ = memory_svc.add_memory(
        db_session,
        category="project",
        statement="Organizing annual university robotics competition",
    )
    assert m1.embedding is not None and len(m1.embedding) == 768
    assert m2.embedding is not None and len(m2.embedding) == 768

    hits = memory_svc.search_memories(db_session, "deep coding mornings")
    assert len(hits) >= 1
    assert hits[0]["id"] == m1.id
    assert hits[0]["has_vector"] is True
    assert hits[0]["provenance"] == "user_report"


def test_redis_locks_and_pubsub_with_graceful_fallback() -> None:
    mem_cache = InMemoryCacheBackend()
    tok = mem_cache.acquire_lock("collector:aw", ttl_seconds=5)
    assert tok is not None
    assert mem_cache.acquire_lock("collector:aw", ttl_seconds=5) is None
    assert mem_cache.release_lock("collector:aw", "wrong-token") is False
    assert mem_cache.release_lock("collector:aw", tok) is True
    assert mem_cache.acquire_lock("collector:aw", ttl_seconds=5) is not None

    # Verify RedisCacheBackend delegates pub/sub & falls back safely when Redis raises
    rb = RedisCacheBackend("redis://127.0.0.1:6399/0")
    mock_client = MagicMock()
    mock_client.publish.return_value = 2
    rb._client = mock_client
    assert rb.publish_pubsub(EVENTS_CHANNEL, '{"ok":true}') == 2
    mock_client.publish.assert_called_once_with(EVENTS_CHANNEL, '{"ok":true}')

    # Simulate Redis outage -> falls back to InMemoryCacheBackend without crashing
    mock_client.set.side_effect = ConnectionError("Redis down")
    mock_client.get.side_effect = ConnectionError("Redis down")
    rb.set("k1", "v1", ttl_seconds=30)
    assert rb.get("k1") == "v1"


@pytest.mark.asyncio
async def test_temporal_enforcement_sequence_honors_cancel_signal_and_timer_execution() -> None:
    """Executes real Temporal @workflow.defn workflows on Temporal's time-skipping test server."""
    warn_calls: list[str] = []
    exec_calls: list[str] = []

    @activity.defn(name="send_enforcement_warning_activity")
    async def mock_warn(inp: EnforcementWarningInput) -> dict:
        warn_calls.append(inp.idempotency_key)
        return {"warned": True, "target": inp.target}

    @activity.defn(name="execute_authorized_close_activity")
    async def mock_exec(inp: AuthorizedCloseInput) -> dict:
        exec_calls.append(inp.idempotency_key)
        return {"executed": True, "decision": "dry_run_ok", "target": inp.target}

    @activity.defn(name="record_focus_followup_activity")
    async def mock_focus(inp: FocusFollowupInput) -> dict:
        return {"followup_recorded": True, "session_id": inp.session_id}

    try:
        env = await WorkflowEnvironment.start_time_skipping()
    except Exception as exc:
        pytest.skip(f"Temporal test server binary unavailable in offline sandbox: {exc}")

    async with env:
        async with Worker(
            env.client,
            task_queue="test-personal-os",
            workflows=[EnforcementSequenceWorkflow, FocusSessionFollowupWorkflow, InterventionResponseWorkflow],
            activities=[mock_warn, mock_exec, mock_focus],
        ):
            # Case 1: Grace period expires naturally -> executes authorized close once
            res_exec = await env.client.execute_workflow(
                EnforcementSequenceWorkflow.run,
                args=["Spotify", 60, True],
                id="wf-enforce-exec-1",
                task_queue="test-personal-os",
            )
            assert res_exec["status"] == "completed"
            assert len(warn_calls) == 1
            assert len(exec_calls) == 1

            # Case 2: User sends cancel signal during grace period -> aborts without executing close
            handle = await env.client.start_workflow(
                EnforcementSequenceWorkflow.run,
                args=["Spotify", 300, True],
                id="wf-enforce-cancel-2",
                task_queue="test-personal-os",
            )
            await handle.signal(EnforcementSequenceWorkflow.cancel)
            res_cancel = await handle.result()
            assert res_cancel["status"] == "cancelled"
            assert len(exec_calls) == 1  # Still 1; second workflow NEVER executed close!

            # Case 3: Focus session durable follow-up fires on early end signal
            f_handle = await env.client.start_workflow(
                FocusSessionFollowupWorkflow.run,
                args=["sess-42", "Deep coding", 1500],
                id="wf-focus-42",
                task_queue="test-personal-os",
            )
            await f_handle.signal(FocusSessionFollowupWorkflow.end_session)
            f_res = await f_handle.result()
            assert f_res["followup_recorded"] is True
