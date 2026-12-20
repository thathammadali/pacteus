"""Shared pytest fixtures using an isolated PostgreSQL + pgvector test database."""
from __future__ import annotations

import os

_TEST_DB_URL = os.environ.get(
    "PERSONAL_OS_TEST_DATABASE_URL",
    "postgresql+psycopg://personal_os:personal_os_dev@127.0.0.1:5432/personal_os_test",
)
# Ensure any app.* import binds to personal_os_test rather than the live personal_os DB.
os.environ["PERSONAL_OS_DATABASE_URL"] = _TEST_DB_URL
# Keep legacy-mocked test files isolated on the legacy pipeline unless a test overrides it (e.g. test_semantic_architecture.py).
os.environ.setdefault("PERSONAL_OS_SEMANTIC_PIPELINE_MODE", "legacy")
# Older chat tests mock the fixed pipeline's capabilities; the agent has its own tests (test_agent_core.py).
os.environ.setdefault("PERSONAL_OS_CHAT_ENGINE", "legacy")
# Existing non-auth tests exercise routes directly; dedicated auth tests enable PACTEUS_REQUIRE_USER_AUTH=true.
os.environ.setdefault("PACTEUS_REQUIRE_USER_AUTH", "false")

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app.cores.service import seed_cores  # noqa: E402
from app.identity.service import get_or_create_profile  # noqa: E402
from app.infrastructure.db import Base, build_engine, ensure_postgres_extensions  # noqa: E402


@pytest.fixture(scope="session")
def _pg_test_engine():
    eng = build_engine(_TEST_DB_URL)
    ensure_postgres_extensions(eng)
    Base.metadata.drop_all(bind=eng)
    Base.metadata.create_all(bind=eng)
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture()
def db_session(_pg_test_engine) -> Session:
    table_names = ", ".join(f'"{t.name}"' for t in reversed(Base.metadata.sorted_tables))
    if table_names:
        with _pg_test_engine.begin() as conn:
            conn.execute(text(f"TRUNCATE TABLE {table_names} RESTART IDENTITY CASCADE"))
    TestingSession = sessionmaker(bind=_pg_test_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    session = TestingSession()
    get_or_create_profile(session)
    seed_cores(session)
    session.commit()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def _no_real_model_downloads(monkeypatch):
    """Tests never fetch the built-in embedding model; those that need vectors install a fake one."""
    from app.agent.providers import local_embedder

    monkeypatch.setattr(local_embedder.LocalEmbedder, "prepare", lambda self, model: self.status(model))
    yield
    local_embedder.LOCAL.unload()
