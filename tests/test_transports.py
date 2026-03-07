"""Unit tests — transport layer: factory caching, protocol compliance, constructors."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.transports.base import ServerParams, ServerTransport
from app.transports.docker import DockerLocalTransport
from app.transports.factory import _cache, close_all_transports, get_transport
from app.transports.ssh import SSHDockerTransport

# ── DockerLocalTransport constructor ──────────────────────────────


def test_docker_local_stores_container_name():
    t = DockerLocalTransport("my-awg-container")
    assert t._container == "my-awg-container"


def test_docker_local_implements_protocol():
    """DockerLocalTransport must satisfy the ServerTransport protocol."""
    assert isinstance(DockerLocalTransport("c"), ServerTransport)


# ── SSHDockerTransport constructor ────────────────────────────────


def test_ssh_stores_params():
    t = SSHDockerTransport(
        "10.0.0.5",
        "awg2",
        ssh_port=2222,
        ssh_username="deploy",
        ssh_key_path="/home/deploy/.ssh/id_ed25519",
    )
    assert t._ssh_host == "10.0.0.5"
    assert t._ssh_port == 2222
    assert t._container == "awg2"
    assert t._ssh_username == "deploy"
    assert t._ssh_key_path == "/home/deploy/.ssh/id_ed25519"


def test_ssh_defaults():
    t = SSHDockerTransport("host.example.com", "awg")
    assert t._ssh_port == 22
    assert t._ssh_username is None
    assert t._ssh_key_path is None
    assert t._conn is None


def test_ssh_implements_protocol():
    assert isinstance(SSHDockerTransport("h", "c"), ServerTransport)


# ── Factory: get_transport ────────────────────────────────────────


@pytest.fixture(autouse=True)
def _clear_transport_cache():
    """Ensure a clean factory cache for every test in this module."""
    _cache.clear()
    yield
    _cache.clear()


def _fake_server(*, server_id: int = 1, ssh_host: str | None = "10.0.0.1") -> MagicMock:
    s = MagicMock()
    s.id = server_id
    s.ssh_host = ssh_host
    s.ssh_port = 22
    s.ssh_username = "root"
    s.ssh_key_path = "/root/.ssh/id_ed25519"
    s.awg_container_name = "amnezia-awg2"
    return s


def test_factory_creates_ssh_transport_when_ssh_host_present():
    server = _fake_server(ssh_host="10.0.0.5")
    t = get_transport(server)
    assert isinstance(t, SSHDockerTransport)
    assert t._ssh_host == "10.0.0.5"


def test_factory_creates_docker_local_when_no_ssh_host():
    server = _fake_server(ssh_host=None)
    t = get_transport(server)
    assert isinstance(t, DockerLocalTransport)


def test_factory_caches_by_server_id():
    server = _fake_server(server_id=42)
    t1 = get_transport(server)
    t2 = get_transport(server)
    assert t1 is t2
    assert 42 in _cache


def test_factory_different_ids_get_different_transports():
    s1 = _fake_server(server_id=1)
    s2 = _fake_server(server_id=2)
    t1 = get_transport(s1)
    t2 = get_transport(s2)
    assert t1 is not t2


# ── Factory: close_all_transports ─────────────────────────────────


@pytest.mark.asyncio
async def test_close_all_transports_calls_close():
    mock_transport = AsyncMock()
    mock_transport.close = AsyncMock()
    _cache[99] = mock_transport

    await close_all_transports()

    mock_transport.close.assert_awaited_once()
    assert len(_cache) == 0


@pytest.mark.asyncio
async def test_close_all_transports_handles_missing_close():
    """Transports without a close() method should not raise."""
    obj = MagicMock(spec=[])  # no attributes at all
    _cache[1] = obj
    await close_all_transports()
    assert len(_cache) == 0


@pytest.mark.asyncio
async def test_close_all_transports_handles_exception():
    """If close() raises, it should be swallowed and cache still cleared."""
    failing = AsyncMock()
    failing.close = AsyncMock(side_effect=RuntimeError("conn lost"))
    _cache[1] = failing
    await close_all_transports()
    assert len(_cache) == 0


# ── ServerParams.from_orm ─────────────────────────────────────────


def test_server_params_from_orm():
    server = _fake_server()
    server.awg_endpoint = "vpn.de.example.com:443"
    server.awg_dns = "1.1.1.1"
    server.awg_interface = "awg0"
    server.awg_config_path = "/opt/amnezia/awg/awg0.conf"
    server.awg_clients_dir = "/opt/amnezia/awg/clients"
    server.subnet = "10.8.1.0/24"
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

    params = ServerParams.from_orm(server)

    assert params.endpoint == "vpn.de.example.com:443"
    assert params.jc == 5
    assert params.s2 == 40
    assert params.h1 == "956725763"
    assert params.i1 == ""


def test_server_params_frozen():
    """ServerParams is frozen — attributes should be immutable."""
    server = _fake_server()
    for attr in (
        "awg_endpoint",
        "awg_dns",
        "awg_interface",
        "awg_config_path",
        "awg_clients_dir",
        "subnet",
        "awg_jc",
        "awg_jmin",
        "awg_jmax",
        "awg_s1",
        "awg_s2",
        "awg_s3",
        "awg_s4",
        "awg_h1",
        "awg_h2",
        "awg_h3",
        "awg_h4",
        "awg_i1",
        "awg_i2",
        "awg_i3",
        "awg_i4",
        "awg_i5",
    ):
        setattr(server, attr, getattr(server, attr, "x"))
    params = ServerParams.from_orm(server)
    with pytest.raises(AttributeError):
        params.jc = 99  # type: ignore[misc]


# ── MockTransport from conftest satisfies protocol ────────────────


def test_mock_transport_satisfies_protocol():
    from tests.conftest import MockTransport

    mt = MockTransport()
    assert isinstance(mt, ServerTransport)
