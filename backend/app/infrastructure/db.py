"""Database engine, session factory, and timezone-aware helpers."""
from __future__ import annotations

from collections import deque
from collections.abc import Generator
from datetime import datetime, timezone
import logging
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import normalize_database_url, settings

logger = logging.getLogger(__name__)
_DB_ERROR_LOGS: deque[str] = deque(maxlen=40)


def record_db_error(context: str, exc: BaseException) -> str:
    entry = f"[{datetime.now(timezone.utc).isoformat()}] {context}: {type(exc).__name__}: {exc}"
    _DB_ERROR_LOGS.append(entry)
    logger.error("Database not working (%s): %s", context, exc)
    return entry


def get_recent_db_errors(limit: int = 15) -> list[str]:
    if limit <= 0:
        return []
    return list(_DB_ERROR_LOGS)[-limit:]


def check_postgres_health(db: Session) -> tuple[bool, str | None]:
    """Verify PostgreSQL connectivity and pgvector extension without any cheap fallback."""
    try:
        db.execute(text("SELECT 1"))
        has_vec = db.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).scalar()
        if not has_vec:
            err = "pgvector extension is not installed in this PostgreSQL database"
            _DB_ERROR_LOGS.append(f"[{datetime.now(timezone.utc).isoformat()}] health_check: RuntimeError: {err}")
            logger.error("Database not working (health_check): %s", err)
            return False, err
        return True, None
    except Exception as exc:
        record_db_error("health_check", exc)
        return False, f"{type(exc).__name__}: {exc}"


def new_id() -> str:
    return str(uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class Base(DeclarativeBase):
    pass


def build_engine(db_url: str | None = None) -> Engine:
    url = normalize_database_url(db_url or settings.database_url)
    if not url.startswith("postgresql"):
        raise ValueError("Pacteus requires a PostgreSQL database URL (postgresql+psycopg://...)")
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
        future=True,
    )


def ensure_postgres_extensions(eng: Engine | None = None) -> None:
    """Ensure required PostgreSQL extensions (pgvector) are installed before creating tables."""
    target = eng or engine
    with target.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))


def ensure_postgres_schema_upgrades(eng: Engine | None = None) -> None:
    """Idempotently add newly introduced columns and constraints on existing PostgreSQL databases."""
    target = eng or engine
    with target.begin() as conn:
        conn.execute(text("ALTER TABLE conversations ADD COLUMN IF NOT EXISTS kind VARCHAR(32) NOT NULL DEFAULT 'general'"))
        conn.execute(text("ALTER TABLE conversations ADD COLUMN IF NOT EXISTS daily_date VARCHAR(16)"))
        conn.execute(text("ALTER TABLE conversations ADD COLUMN IF NOT EXISTS is_protected BOOLEAN NOT NULL DEFAULT FALSE"))
        conn.execute(text("ALTER TABLE conversations ADD COLUMN IF NOT EXISTS metadata_json JSON NOT NULL DEFAULT '{}'::json"))

        # Migrate old single-daily constraint to per-day unique daily chat (kind='daily', daily_date='YYYY-MM-DD')
        conn.execute(text("DROP INDEX IF EXISTS uq_conversations_single_daily"))
        conn.execute(
            text(
                "UPDATE conversations SET daily_date = TO_CHAR(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') "
                "WHERE kind = 'daily' AND daily_date IS NULL"
            )
        )
        dup_daily_rows = conn.execute(
            text(
                "SELECT id, daily_date FROM conversations "
                "WHERE kind = 'daily' AND daily_date IS NOT NULL "
                "ORDER BY daily_date ASC, created_at ASC, id ASC"
            )
        ).fetchall()
        seen_dates: dict[str, str] = {}
        for row_id, d_str in dup_daily_rows:
            if d_str not in seen_dates:
                seen_dates[d_str] = row_id
                continue
            keep_id = seen_dates[d_str]
            conn.execute(
                text("UPDATE messages SET conversation_id = :keep_id WHERE conversation_id = :dup_id"),
                {"keep_id": keep_id, "dup_id": row_id},
            )
            conn.execute(
                text("UPDATE command_proposals SET conversation_id = :keep_id WHERE conversation_id = :dup_id"),
                {"keep_id": keep_id, "dup_id": row_id},
            )
            conn.execute(
                text("DELETE FROM conversations WHERE id = :dup_id"),
                {"dup_id": row_id},
            )
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_conversations_daily_per_date "
                "ON conversations(kind, daily_date) WHERE kind = 'daily' AND daily_date IS NOT NULL"
            )
        )

        conn.execute(text("ALTER TABLE app_settings ADD COLUMN IF NOT EXISTS floating_max_width INTEGER NOT NULL DEFAULT 560"))
        conn.execute(text("ALTER TABLE app_settings ADD COLUMN IF NOT EXISTS floating_max_height INTEGER NOT NULL DEFAULT 760"))
        conn.execute(text("ALTER TABLE app_settings ADD COLUMN IF NOT EXISTS intervention_mode VARCHAR(16) NOT NULL DEFAULT 'balanced'"))

        conn.execute(text("ALTER TABLE messages ADD COLUMN IF NOT EXISTS message_type VARCHAR(24) NOT NULL DEFAULT 'assistant'"))
        conn.execute(
            text(
                "UPDATE messages SET message_type = CASE "
                "WHEN role = 'user' THEN 'user' "
                "WHEN metadata_json->>'kind' = 'intervention' THEN 'intervention' "
                "ELSE 'assistant' END "
                "WHERE message_type = 'assistant' AND (role = 'user' OR metadata_json->>'kind' = 'intervention')"
            )
        )

        conn.execute(text("ALTER TABLE interventions ADD COLUMN IF NOT EXISTS source_context JSON NOT NULL DEFAULT '{}'::json"))
        conn.execute(text("ALTER TABLE interventions ADD COLUMN IF NOT EXISTS lifecycle_state VARCHAR(24) NOT NULL DEFAULT 'active'"))
        conn.execute(text("ALTER TABLE interventions ADD COLUMN IF NOT EXISTS dedupe_key VARCHAR(160)"))
        conn.execute(text("ALTER TABLE interventions ADD COLUMN IF NOT EXISTS priority_score DOUBLE PRECISION NOT NULL DEFAULT 10.0"))
        conn.execute(text("ALTER TABLE interventions ADD COLUMN IF NOT EXISTS is_critical BOOLEAN NOT NULL DEFAULT FALSE"))
        conn.execute(text("ALTER TABLE interventions ADD COLUMN IF NOT EXISTS requires_response BOOLEAN NOT NULL DEFAULT FALSE"))
        conn.execute(text("ALTER TABLE interventions ADD COLUMN IF NOT EXISTS message_id VARCHAR(36)"))
        conn.execute(text("ALTER TABLE interventions ADD COLUMN IF NOT EXISTS resolution_reason VARCHAR(40)"))
        conn.execute(text("ALTER TABLE interventions ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMPTZ"))
        conn.execute(text("ALTER TABLE interventions ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1"))
        conn.execute(text("ALTER TABLE interventions ADD COLUMN IF NOT EXISTS history_json JSON NOT NULL DEFAULT '[]'::json"))
        conn.execute(text("ALTER TABLE interventions ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_interventions_dedupe_key ON interventions (dedupe_key)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_interventions_lifecycle_state ON interventions (lifecycle_state)"))

        conn.execute(text("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS subtasks JSON NOT NULL DEFAULT '[]'::json"))
        conn.execute(text("ALTER TABLE command_proposals ADD COLUMN IF NOT EXISTS revision_count INTEGER NOT NULL DEFAULT 1"))
        conn.execute(text("ALTER TABLE command_proposals ADD COLUMN IF NOT EXISTS revision_history JSON NOT NULL DEFAULT '[]'::json"))
        conn.execute(text("ALTER TABLE decision_records ADD COLUMN IF NOT EXISTS outcome_polarity VARCHAR(24)"))
        conn.execute(text("ALTER TABLE decision_records ADD COLUMN IF NOT EXISTS wisdom_delta DOUBLE PRECISION"))
        conn.execute(text("ALTER TABLE decision_records ADD COLUMN IF NOT EXISTS outcome_recorded_at TIMESTAMPTZ"))
        conn.execute(text("ALTER TABLE ongoing_items ADD COLUMN IF NOT EXISTS milestone_id VARCHAR(36)"))
        conn.execute(text("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS milestone_id VARCHAR(36)"))
        conn.execute(text("ALTER TABLE reminders ADD COLUMN IF NOT EXISTS task_id VARCHAR(36)"))
        conn.execute(text("ALTER TABLE core_assessments ADD COLUMN IF NOT EXISTS score DOUBLE PRECISION NOT NULL DEFAULT 0.0"))
        conn.execute(text("ALTER TABLE core_assessments ADD COLUMN IF NOT EXISTS previous_score DOUBLE PRECISION NOT NULL DEFAULT 0.0"))
        conn.execute(text("ALTER TABLE core_assessments ADD COLUMN IF NOT EXISTS delta DOUBLE PRECISION NOT NULL DEFAULT 0.0"))
        conn.execute(text("ALTER TABLE core_assessments ADD COLUMN IF NOT EXISTS impact_scale VARCHAR(24) NOT NULL DEFAULT 'minor'"))
        conn.execute(text("ALTER TABLE core_assessments ADD COLUMN IF NOT EXISTS event_source VARCHAR(64) NOT NULL DEFAULT 'legacy_unscored'"))
        conn.execute(text("ALTER TABLE app_settings ADD COLUMN IF NOT EXISTS jwt_secret VARCHAR(128)"))


engine = build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
