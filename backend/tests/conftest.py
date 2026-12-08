"""Pytest fixtures: an embedded PostgreSQL with the real migrations plus fakeredis.

The application code is exercised end to end against a genuine PostgreSQL server
(the same DDL files the container runs) so transaction semantics, partial unique
indexes and row locks are really tested. Redis is replaced by fakeredis because
the environment ships no redis-server; only quota counting and a wake-up list
depend on it.

The server is started and DATABASE_URL is exported at import time, before any
``src`` module is imported, because ``src.database`` builds its connection pool
from that variable when the module is first imported (during test collection).
"""
import os
import tempfile
from pathlib import Path

_RUNTIME = Path("/tmp/runtime-pytest")
_RUNTIME.mkdir(parents=True, exist_ok=True)
_RUNTIME.chmod(0o700)
os.environ["XDG_RUNTIME_DIR"] = str(_RUNTIME)
os.environ.setdefault("JWT_SECRET", "test-secret-" + "x" * 40)
os.environ.setdefault("SEED_DEMO", "false")

import fakeredis  # noqa: E402
import psycopg  # noqa: E402
import pytest  # noqa: E402
from embedded_postgres import PostgresServer  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]
import sys  # noqa: E402

sys.path.insert(0, str(BACKEND))

# Start the real server and export its URL before importing anything from src.
_PGDATA = Path(tempfile.mkdtemp(prefix="pgdata-test-"))
_server = PostgresServer(_PGDATA, cleanup_mode="delete")
with psycopg.connect(_server.get_uri(), autocommit=True) as _conn:
    _conn.execute("DROP DATABASE IF EXISTS lab")
    _conn.execute("CREATE DATABASE lab")
DB_URI = _server.get_uri("lab")
os.environ["DATABASE_URL"] = DB_URI


@pytest.fixture(scope="session")
def pg_server():
    return DB_URI


@pytest.fixture(scope="session")
def configured_app():
    from src import cache

    fake = fakeredis.FakeRedis(decode_responses=False)
    # Routes do `from src.cache import client/write_allowed/wake_worker`, so patch
    # the names on the cache module before the app (and its routers) is imported.
    cache.client = fake
    cache.write_allowed = lambda *args, **kwargs: True
    cache.wake_worker = lambda: None

    from src.database import migrate, pool

    pool.open(wait=True)
    migrate()
    from src.app import app

    # The pool stays open for the whole session; TestClient is created without a
    # context manager so the lifespan (which would close the pool) is not run.
    yield app


@pytest.fixture
def clean_db():
    """Truncate business tables between tests while keeping the schema intact."""
    from src.database import pool

    with pool.connection() as conn:
        conn.execute(
            """TRUNCATE TABLE audit_events, reviews, handoffs, runs, datasets, users
            RESTART IDENTITY CASCADE"""
        )
    yield


@pytest.fixture
def client(configured_app, clean_db):
    from fastapi.testclient import TestClient

    yield TestClient(configured_app)
