"""Tests run in local mode against the Postgres from compose.yaml, in their own
database (lgc_test). They prove business logic only. They say nothing about
EasyAuth, OBO, ADLS ACLs, Cosmos or Container Apps: those need a real tenant."""

import os

os.environ.update({
    "LGC_MODE": "local", "LGC_LLM_PROVIDER": "fake", "LGC_ALLOW_NO_TRACING": "1",
    "LGC_PG_HOST": "127.0.0.1", "LGC_PG_PORT": "5433", "LGC_PG_USER": "lgc",
    "LGC_PG_PASSWORD": "lgc-local-only", "LGC_PG_DATABASE": "lgc_test",
    "LGC_RUNTIME_API_URL": "http://runtime.invalid",
})

import psycopg
import pytest

from shared import db, settings


@pytest.fixture(scope="session", autouse=True)
def _database():
    try:
        admin = psycopg.connect(host="127.0.0.1", port=5433, user="lgc", password="lgc-local-only", dbname="lgc", autocommit=True)
    except psycopg.OperationalError as err:
        pytest.exit(f"Postgres is not reachable on 127.0.0.1:5433. Start it with `docker compose up -d`. ({err})", 2)
    with admin:
        if not admin.execute("SELECT 1 FROM pg_database WHERE datname = 'lgc_test'").fetchone():
            admin.execute("CREATE DATABASE lgc_test")
    with db.connect() as conn:
        db.apply_schema(conn)


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    """Every test starts with empty tables and its own data directory."""
    monkeypatch.setattr(settings, "DATA_DIR", str(tmp_path))
    with db.connect() as conn:
        conn.execute("TRUNCATE users, graphs, schedules, runs, failed_transcripts RESTART IDENTITY CASCADE")
    return tmp_path
