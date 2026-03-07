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
from unittest.mock import AsyncMock, MagicMock, patch  # noqa: E402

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


def _mock_server():
    """Return a MagicMock Server for test isolation (no real DB row needed)."""
    server = MagicMock()
    server.id = 1
    server.name = "test-server"
    server.ssh_host = "localhost"
    server.ssh_port = 22
    server.ssh_user = "root"
    server.ssh_key_path = "/root/.ssh/id_ed25519"
    server.awg_container_name = "amnezia-awg2"
    server.awg_endpoint = "vpn.test.com:443"
    server.subnet = "10.8.1.0/24"
    server.awg_interface = "awg0"
    server.awg_config_path = "/opt/amnezia/awg/awg0.conf"
    server.awg_clients_dir = "/opt/amnezia/awg/clients"
    server.awg_dns = "8.8.8.8"
    server.capacity = 254
    server.is_active = True
    server.cached_public_key = "MOCK_SERVER_PUB_KEY_BASE64_AAAAAAAAAAAAA="
    server.awg_jc = 5
    server.awg_jmin = 100
    server.awg_jmax = 500
    server.awg_s1 = 50
    server.awg_s2 = 40
    server.awg_s3 = 30
    server.awg_s4 = 20
    server.awg_h1 = "956725763"
    server.awg_h2 = "1815549167"
    server.awg_h3 = "3739528785"
    server.awg_h4 = "1269349381"
    server.awg_i1 = ""
    server.awg_i2 = ""
    server.awg_i3 = ""
    server.awg_i4 = ""
    server.awg_i5 = ""
    return server


def _sequential_ips():
    """Generator-based side_effect for _allocate_ip_from_db returning sequential IPs."""
    counter = 3  # start after .1 (server) and .2 (existing peer)

    async def _next(db, server, extra_used=None):
        nonlocal counter
        ip = f"10.8.1.{counter}"
        counter += 1
        return ip

    return _next


def _wg_mocks():
    """Return a dict of patches for all Docker/filesystem calls in wg module."""
    return {
        "select_server": patch(
            "app.routers.clients._select_server",
            new_callable=AsyncMock,
            return_value=_mock_server(),
        ),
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


async def _seed_test_server() -> int:
    """Insert a Server row into the test DB. Returns the server id."""
    async with async_session_test() as db:
        from app.models import Server

        server = Server(
            name="test-server",
            ssh_host="localhost",
            awg_endpoint="vpn.test.com:443",
            subnet="10.8.1.0/24",
            cached_public_key="MOCK_SERVER_PUB_KEY_BASE64_AAAAAAAAAAAAA=",
        )
        db.add(server)
        await db.commit()
        await db.refresh(server)
        return server.id


@pytest_asyncio.fixture
async def mock_wg():
    """Patch all wg Docker/filesystem calls for integration tests."""
    server_id = await _seed_test_server()
    # Update select_server mock to return a MagicMock with the real DB id
    mock_server = _mock_server()
    mock_server.id = server_id

    patches = _wg_mocks()
    patches["select_server"] = patch(
        "app.routers.clients._select_server",
        new_callable=AsyncMock,
        return_value=mock_server,
    )
    mocks = {}
    for name, p in patches.items():
        mocks[name] = p.start()
    yield mocks
    for p in patches.values():
        p.stop()


# ── Multi-server helpers ──────────────────────────────────────────


class MockTransport:
    """In-memory transport implementing the ServerTransport protocol.

    All methods are ``AsyncMock`` instances — assertions like
    ``transport.exec_safe.assert_awaited_once_with(...)`` work out of the box.
    """

    def __init__(self, *, alive: bool = True) -> None:
        self.exec_safe = AsyncMock(return_value="")
        self.exec_shell = AsyncMock(return_value="")
        self.read_file = AsyncMock(return_value="")
        self.write_file = AsyncMock()
        self.append_file = AsyncMock()
        self.file_exists = AsyncMock(return_value=False)
        self.is_alive = AsyncMock(return_value=alive)


@pytest_asyncio.fixture
async def server_factory(db_session_factory):
    """Factory-as-fixture: create real Server rows with sane defaults.

    Usage::

        server_a = await server_factory(name="srv-a", subnet="10.1.0.0/24")
        server_b = await server_factory(name="srv-b", subnet="10.2.0.0/24")
    """

    async def _create(**overrides) -> Server:
        from app.models import Server as ServerModel

        defaults = {
            "name": "factory-server",
            "ssh_host": "localhost",
            "awg_endpoint": "vpn.test.com:443",
            "subnet": "10.8.1.0/24",
            "cached_public_key": "MOCK_SERVER_PUB_KEY_BASE64_AAAAAAAAAAAAA=",
            "capacity": 253,
            "is_active": True,
        }
        defaults.update(overrides)
        async with db_session_factory() as db:
            server = ServerModel(**defaults)
            db.add(server)
            await db.commit()
            await db.refresh(server)
            return server

    return _create
