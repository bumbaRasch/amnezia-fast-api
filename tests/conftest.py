"""Shared fixtures for the AmneziaWG Provisioning API test suite.

conftest.py is auto-discovered by pytest and makes every fixture defined
here available to all test modules in this directory (no imports needed).
See: https://docs.pytest.org/en/stable/reference/fixtures.html#conftest-py
"""

from __future__ import annotations

import os

# ── Override env BEFORE importing app code (SecretStr validation) ──
os.environ["API_BEARER_TOKEN"] = "test-token-that-is-definitely-longer-than-32-chars"
os.environ["AUTH_IP_ALLOWLIST_CSV"] = ""  # allow all for tests
os.environ["DATABASE_URL"] = "sqlite+aiosqlite://"  # in-memory
os.environ["REDIS_URL"] = "redis://fake"  # overridden by fakeredis in setup
os.environ["RATE_LIMIT_ISSUE_TIMES"] = "9999"
os.environ["RATE_LIMIT_ISSUE_WINDOW"] = "1"
os.environ["RATE_LIMIT_BATCH_TIMES"] = "9999"
os.environ["RATE_LIMIT_BATCH_WINDOW"] = "1"
os.environ["RATE_LIMIT_DEFAULT_TIMES"] = "9999"
os.environ["RATE_LIMIT_DEFAULT_WINDOW"] = "1"
os.environ["EXPIRY_CHECK_INTERVAL"] = "0"  # disable background expiry task in tests
os.environ["AWG_I1"] = ""  # CPS I-params empty by default — tests must opt-in via mock

# Patch redis.asyncio.from_url → fakeredis BEFORE app import.
# This ensures the lifespan connects to in-memory fakeredis, not real Redis.
from unittest.mock import patch as _mock_patch

import fakeredis

_mock_patch(
    "redis.asyncio.from_url",
    side_effect=lambda *a, **kw: fakeredis.FakeAsyncRedis(),
).start()

from pathlib import Path  # noqa: E402
from unittest.mock import AsyncMock, patch  # noqa: E402

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import settings  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Server  # noqa: E402, F401 — register Server with Base

# ── In-memory SQLite for tests ────────────────────────────────────

TEST_DB_URL = "sqlite+aiosqlite://"

engine_test = create_async_engine(
    TEST_DB_URL, connect_args={"check_same_thread": False}
)
async_session_test = async_sessionmaker(
    engine_test, class_=AsyncSession, expire_on_commit=False
)


async def override_get_db():
    async with async_session_test() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


app.dependency_overrides[get_db] = override_get_db


# ── Fixtures replacing fragile `from conftest import …` (TEST-4) ─


@pytest.fixture
def auth_headers():
    """Auth headers for API requests — auto-injected by pytest, no import needed."""
    return {"Authorization": f"Bearer {settings.api_bearer_token.get_secret_value()}"}


@pytest.fixture
def db_session_factory():
    """Return the test async session factory for direct DB access / patching.

    Usage in tests:
        async with db_session_factory() as db: …
        patch("app.services.expiry.async_session", db_session_factory)
    """
    return async_session_test


# ── DB lifecycle (autouse — runs for every test) ──────────────────


@pytest_asyncio.fixture(autouse=True)
async def setup_db():
    """Create tables before each test, drop after."""
    async with engine_test.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with engine_test.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


# ── HTTP client ───────────────────────────────────────────────────


@pytest_asyncio.fixture
async def client():
    """Async HTTP client wired to the FastAPI app via ASGI transport."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


# ── WG mock helpers ───────────────────────────────────────────────


def _sequential_ips():
    """Generator-based side_effect for _allocate_ip_from_db returning sequential IPs."""
    counter = 3  # start after .1 (server) and .2 (existing peer)

    async def _next(db, extra_used=None):
        nonlocal counter
        ip = f"10.8.1.{counter}"
        counter += 1
        return ip

    return _next


def _wg_mocks():
    """Return a dict of patches for all Docker/filesystem calls in wg module."""
    return {
        "allocate_ip": patch(
            "app.routers.clients._allocate_ip_from_db",
            new_callable=AsyncMock,
            side_effect=_sequential_ips(),
        ),
        "get_server_public_key": patch(
            "app.routers.clients.get_server_public_key",
            new_callable=AsyncMock,
            return_value="MOCK_SERVER_PUB_KEY_BASE64_AAAAAAAAAAAAA=",
        ),
        "add_peer_to_server": patch(
            "app.routers.clients.add_peer_to_server",
            new_callable=AsyncMock,
        ),
        "save_client_config_file": patch(
            "app.routers.clients.save_client_config_file",
            new_callable=AsyncMock,
            return_value=Path("/tmp/fake.conf"),
        ),
        "remove_peer_from_server": patch(
            "app.routers.clients.remove_peer_from_server",
            new_callable=AsyncMock,
        ),
        "delete_client_config_file": patch(
            "app.routers.clients.delete_client_config_file",
            new_callable=AsyncMock,
            return_value=True,
        ),
    }


@pytest_asyncio.fixture
def mock_wg():
    """Patch all wg Docker/filesystem calls for integration tests."""
    patches = _wg_mocks()
    mocks = {}
    for name, p in patches.items():
        mocks[name] = p.start()
    yield mocks
    for p in patches.values():
        p.stop()
