"""Unit tests for backend configuration and DATABASE_URL loading from backend/.env."""
from __future__ import annotations

import configparser
from pathlib import Path

import pytest

from app.config import BACKEND_ENV_FILE, Settings, normalize_database_url

_ENV_KEYS = ("PACTEUS_DATABASE_URL", "PERSONAL_OS_DATABASE_URL", "DATABASE_URL")


def _clear_db_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_backend_env_file_path_points_to_backend_dotenv() -> None:
    repo_backend_env = Path(__file__).resolve().parents[1] / ".env"
    assert BACKEND_ENV_FILE == repo_backend_env


def test_database_url_loads_from_dotenv_regardless_of_cwd(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_db_env(monkeypatch)
    dotenv = tmp_path / "backend" / ".env"
    dotenv.parent.mkdir()
    dotenv.write_text("DATABASE_URL=postgresql://user:pass@db.example:5432/pacteus\n", encoding="utf-8")

    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    cfg = Settings(_env_file=dotenv)
    assert cfg.database_url == "postgresql+psycopg://user:pass@db.example:5432/pacteus"


def test_database_url_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_db_env(monkeypatch)
    empty_env = tmp_path / "empty.env"
    empty_env.write_text("", encoding="utf-8")

    # Default
    assert (
        Settings(_env_file=empty_env).database_url
        == "postgresql+psycopg://personal_os:personal_os_dev@127.0.0.1:5432/personal_os"
    )

    # dotenv DATABASE_URL
    dotenv = tmp_path / ".env"
    dotenv.write_text("DATABASE_URL=postgresql://u:p@dotenv-bare:5432/db\n", encoding="utf-8")
    assert Settings(_env_file=dotenv).database_url == "postgresql+psycopg://u:p@dotenv-bare:5432/db"

    # dotenv PERSONAL_OS_DATABASE_URL > dotenv DATABASE_URL
    dotenv.write_text(
        "DATABASE_URL=postgresql://u:p@dotenv-bare:5432/db\n"
        "PERSONAL_OS_DATABASE_URL=postgresql://u:p@dotenv-personal:5432/db\n",
        encoding="utf-8",
    )
    assert Settings(_env_file=dotenv).database_url == "postgresql+psycopg://u:p@dotenv-personal:5432/db"

    # dotenv PACTEUS_DATABASE_URL > dotenv PERSONAL_OS_DATABASE_URL
    dotenv.write_text(
        "DATABASE_URL=postgresql://u:p@dotenv-bare:5432/db\n"
        "PERSONAL_OS_DATABASE_URL=postgresql://u:p@dotenv-personal:5432/db\n"
        "PACTEUS_DATABASE_URL=postgresql://u:p@dotenv-pacteus:5432/db\n",
        encoding="utf-8",
    )
    assert Settings(_env_file=dotenv).database_url == "postgresql+psycopg://u:p@dotenv-pacteus:5432/db"

    # env DATABASE_URL > dotenv PACTEUS_DATABASE_URL
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@env-bare:5432/db")
    assert Settings(_env_file=dotenv).database_url == "postgresql+psycopg://u:p@env-bare:5432/db"

    # env PERSONAL_OS_DATABASE_URL > env DATABASE_URL
    monkeypatch.setenv("PERSONAL_OS_DATABASE_URL", "postgresql://u:p@env-personal:5432/db")
    assert Settings(_env_file=dotenv).database_url == "postgresql+psycopg://u:p@env-personal:5432/db"

    # env PACTEUS_DATABASE_URL > env PERSONAL_OS_DATABASE_URL
    monkeypatch.setenv("PACTEUS_DATABASE_URL", "postgresql://u:p@env-pacteus:5432/db")
    assert Settings(_env_file=dotenv).database_url == "postgresql+psycopg://u:p@env-pacteus:5432/db"

    # explicit init kwarg > all env/dotenv sources
    assert (
        Settings(_env_file=dotenv, database_url="postgresql://u:p@init:5432/db").database_url
        == "postgresql+psycopg://u:p@init:5432/db"
    )


def test_normalize_database_url() -> None:
    assert (
        normalize_database_url("  postgres://user:pass@host:5432/db  ")
        == "postgresql+psycopg://user:pass@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql://user:pass@host:5432/db")
        == "postgresql+psycopg://user:pass@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql+psycopg://user:pass@host:5432/db")
        == "postgresql+psycopg://user:pass@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql+asyncpg://user:pass@host:5432/db")
        == "postgresql+asyncpg://user:pass@host:5432/db"
    )
    assert normalize_database_url("sqlite:///tmp/test.db") == "sqlite:///tmp/test.db"


def test_alembic_ini_uses_empty_sqlalchemy_url() -> None:
    alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
    parser = configparser.ConfigParser()
    parser.read(alembic_ini, encoding="utf-8")
    assert parser.get("alembic", "sqlalchemy.url").strip() == ""
