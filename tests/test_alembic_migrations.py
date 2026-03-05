"""TEST-5: Alembic migration tests — require Docker (PostgreSQL container).

These tests spin up a real PostgreSQL container, run migrations
(upgrade → downgrade → re-upgrade), and verify that the final schema
matches the ORM models (autogenerate diff == empty).

Implementation notes:
  - Alembic CLI is called via subprocess to avoid asyncpg/asyncio.run() conflicts
    when these tests run in the same pytest session as async SQLite tests.
  - Schema comparison uses a synchronous psycopg2 connection.
  - The PostgreSQL container is module-scoped (one container per test file run).

Skip automatically when Docker is unavailable.
"""

from __future__ import annotations

import os
import subprocess
import time

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

_PG_CONTAINER = "pytest_alembic_pg"
_PG_USER = "test"
_PG_PASS = "test"
_PG_DB = "test"
_PG_PORT = 35432


def _docker_available() -> bool:
    """Return True if Docker daemon is reachable."""
    try:
        result = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            timeout=5,
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(not _docker_available(), reason="Docker not available"),
]


@pytest.fixture(scope="module")
def pg_sync_url():
    """Start a throwaway PostgreSQL 16 container, yield sync psycopg2 URL, remove it."""
    subprocess.run(["docker", "rm", "-f", _PG_CONTAINER], capture_output=True)

    subprocess.check_call(
        [
            "docker",
            "run",
            "--rm",
            "-d",
            "--name",
            _PG_CONTAINER,
            "-e",
            f"POSTGRES_USER={_PG_USER}",
            "-e",
            f"POSTGRES_PASSWORD={_PG_PASS}",
            "-e",
            f"POSTGRES_DB={_PG_DB}",
            "-p",
            f"{_PG_PORT}:5432",
            "postgres:16-alpine",
        ],
        stdout=subprocess.DEVNULL,
    )

    for _ in range(60):
        ret = subprocess.run(
            ["docker", "exec", _PG_CONTAINER, "pg_isready", "-U", _PG_USER],
            capture_output=True,
        )
        if ret.returncode == 0:
            break
        time.sleep(0.5)
    else:
        subprocess.run(["docker", "rm", "-f", _PG_CONTAINER], capture_output=True)
        pytest.fail("PostgreSQL container did not become ready within 30s")

    sync_url = (
        f"postgresql+psycopg2://{_PG_USER}:{_PG_PASS}@localhost:{_PG_PORT}/{_PG_DB}"
    )
    yield sync_url

    subprocess.run(["docker", "rm", "-f", _PG_CONTAINER], capture_output=True)


def _alembic_run(command: str, pg_sync_url: str) -> subprocess.CompletedProcess:
    """Run an alembic CLI command in a subprocess with DATABASE_URL overridden.

    Using subprocess avoids asyncio.run() re-entrancy issues when these tests
    run alongside pytest-asyncio tests in the same session.
    Clears alembic/versions/__pycache__ before each invocation to prevent
    stale .pyc files from causing MultipleHeads errors after migration file
    renames/deletes.
    """
    import shutil

    pycache = os.path.join(
        os.path.dirname(__file__), "..", "alembic", "versions", "__pycache__"
    )
    shutil.rmtree(pycache, ignore_errors=True)

    async_url = pg_sync_url.replace("+psycopg2", "+asyncpg")
    env = {**os.environ, "DATABASE_URL": async_url}
    result = subprocess.run(
        ["python", "-m", "alembic"] + command.split(),
        capture_output=True,
        text=True,
        env=env,
    )
    return result


def _alembic(command: str, pg_sync_url: str) -> None:
    """Run an alembic CLI command and assert it succeeded."""
    result = _alembic_run(command, pg_sync_url)
    if result.returncode != 0:
        pytest.fail(
            f"alembic {command!r} failed (exit {result.returncode}):\n"
            f"stdout: {result.stdout}\n"
            f"stderr: {result.stderr}"
        )


# ── Tests ─────────────────────────────────────────────────────────


def test_upgrade_downgrade_cycle(pg_sync_url):
    """Verify all migrations apply and revert cleanly.

    Sequence: downgrade to base → upgrade to head → downgrade to base →
              re-upgrade to head (idempotency check).
    """
    _alembic("downgrade base", pg_sync_url)
    _alembic("upgrade head", pg_sync_url)
    _alembic("downgrade base", pg_sync_url)
    _alembic("upgrade head", pg_sync_url)


def test_schema_matches_orm_after_upgrade(pg_sync_url):
    """After upgrade to head, DB schema must match ORM metadata exactly.

    Uses alembic's compare_metadata() against the synchronous psycopg2
    connection. An empty diff means no migration is missing.
    """
    _alembic("downgrade base", pg_sync_url)
    _alembic("upgrade head", pg_sync_url)

    from app.database import Base

    sync_engine = create_engine(pg_sync_url)
    with sync_engine.connect() as conn:
        mc = MigrationContext.configure(conn)
        diff = compare_metadata(mc, Base.metadata)
    sync_engine.dispose()

    if diff:
        readable = "\n".join(str(op) for op in diff)
        pytest.fail(
            f"Schema drift detected (autogenerate diff is not empty):\n{readable}"
        )


def test_current_head_matches_alembic_history(pg_sync_url):
    """Verify 'alembic current' reports head after full upgrade."""
    _alembic("downgrade base", pg_sync_url)
    _alembic("upgrade head", pg_sync_url)

    async_url = pg_sync_url.replace("+psycopg2", "+asyncpg")
    env = {**os.environ, "DATABASE_URL": async_url}
    result = subprocess.run(
        ["python", "-m", "alembic", "current"],
        capture_output=True,
        text=True,
        env=env,
    )
    combined = result.stdout + result.stderr
    assert "head" in combined, f"Expected 'head' in alembic current output:\n{combined}"
