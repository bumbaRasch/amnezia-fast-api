"""Unit tests — SSHDockerTransport: connect, exec, file ops, health, reconnect."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import asyncssh
import pytest

from app.transports.ssh import SSHDockerTransport

# ── helpers ───────────────────────────────────────────────────────


def _make_ssh_conn(*, run_stdout: str = "", run_raise: Exception | None = None):
    """Build a mock SSH connection.

    Returns (conn_mock, asyncssh_connect_coro) so tests can inject it via
    ``patch("asyncssh.connect", return_value=conn_mock)``.
    """
    conn = AsyncMock(spec=asyncssh.SSHClientConnection)

    if run_raise:
        conn.run = AsyncMock(side_effect=run_raise)
    else:
        result = MagicMock()
        result.stdout = run_stdout
        conn.run = AsyncMock(return_value=result)

    conn.close = MagicMock()
    return conn


def _transport(**kw) -> SSHDockerTransport:
    """Shortcut to build a transport with sensible defaults."""
    defaults = {
        "ssh_host": "10.0.0.5",
        "container_name": "awg",
        "ssh_port": 22,
        "ssh_username": "deploy",
        "ssh_key_path": "/home/deploy/.ssh/id_ed25519",
        "known_hosts": None,
        "connect_timeout": 5,
        "command_timeout": 10,
    }
    defaults.update(kw)
    return SSHDockerTransport(**defaults)


# ── _ensure_connected ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ensure_connected_creates_new_connection():
    t = _transport()
    conn = _make_ssh_conn(run_stdout="")

    with patch("app.transports.ssh.asyncssh.connect", return_value=conn):
        result = await t._ensure_connected()

    assert result is conn
    assert t._conn is conn


@pytest.mark.asyncio
async def test_ensure_connected_reuses_live_connection():
    """If an existing connection passes the liveness probe, reuse it."""
    t = _transport()
    conn = _make_ssh_conn(run_stdout="")
    t._conn = conn

    result = await t._ensure_connected()

    assert result is conn
    # run("true") called for liveness, no reconnect
    conn.run.assert_awaited()


@pytest.mark.asyncio
async def test_ensure_connected_reconnects_on_stale():
    """If the liveness probe fails, close old connection and reconnect."""
    t = _transport()
    old_conn = _make_ssh_conn(run_raise=OSError("broken pipe"))
    t._conn = old_conn

    new_conn = _make_ssh_conn(run_stdout="")

    with patch("app.transports.ssh.asyncssh.connect", return_value=new_conn):
        result = await t._ensure_connected()

    old_conn.close.assert_called_once()
    assert result is new_conn
    assert t._conn is new_conn


@pytest.mark.asyncio
async def test_ensure_connected_sets_client_keys():
    t = _transport(ssh_key_path="/root/.ssh/key")
    conn = _make_ssh_conn()

    with patch(
        "app.transports.ssh.asyncssh.connect", return_value=conn
    ) as mock_connect:
        await t._ensure_connected()

    call_kwargs = mock_connect.call_args[1]
    assert call_kwargs["client_keys"] == ["/root/.ssh/key"]


@pytest.mark.asyncio
async def test_ensure_connected_sets_known_hosts():
    t = _transport(known_hosts="/etc/ssh/known_hosts")
    conn = _make_ssh_conn()

    with patch(
        "app.transports.ssh.asyncssh.connect", return_value=conn
    ) as mock_connect:
        await t._ensure_connected()

    call_kwargs = mock_connect.call_args[1]
    assert call_kwargs["known_hosts"] == "/etc/ssh/known_hosts"


@pytest.mark.asyncio
async def test_ensure_connected_omits_optional_fields():
    """When username/key/known_hosts are None, they should not appear in kwargs."""
    t = _transport(ssh_username=None, ssh_key_path=None, known_hosts=None)
    conn = _make_ssh_conn()

    with patch(
        "app.transports.ssh.asyncssh.connect", return_value=conn
    ) as mock_connect:
        await t._ensure_connected()

    call_kwargs = mock_connect.call_args[1]
    assert "username" not in call_kwargs
    assert "client_keys" not in call_kwargs
    assert "known_hosts" not in call_kwargs


# ── close ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_close_disconnects():
    t = _transport()
    conn = _make_ssh_conn()
    t._conn = conn

    await t.close()

    conn.close.assert_called_once()
    assert t._conn is None


@pytest.mark.asyncio
async def test_close_noop_when_not_connected():
    t = _transport()
    assert t._conn is None
    await t.close()  # should not raise


# ── exec_safe ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_exec_safe_success():
    t = _transport()
    conn = _make_ssh_conn(run_stdout="OK\n")
    t._conn = conn

    result = await t.exec_safe(["wg", "show"])

    assert result == "OK\n"


@pytest.mark.asyncio
async def test_exec_safe_builds_correct_remote_cmd():
    t = _transport()
    conn = _make_ssh_conn(run_stdout="")
    t._conn = conn

    await t.exec_safe(["wg", "set", "awg0", "peer", "KEY="])

    # The _run call should produce: docker exec awg wg set awg0 peer 'KEY='
    run_call = conn.run.call_args_list[-1]  # last call (first is liveness probe)
    cmd = run_call[0][0]
    assert "docker" in cmd
    assert "exec" in cmd
    assert "awg" in cmd
    assert "wg" in cmd


@pytest.mark.asyncio
async def test_exec_safe_process_error_raises_runtime():
    t = _transport()
    conn = _make_ssh_conn()
    t._conn = conn

    # First call (liveness) succeeds, second call (actual command) fails
    exc = asyncssh.ProcessError(
        env="",
        command="docker exec ...",
        subsystem="",
        exit_status=1,
        exit_signal=None,
        returncode=1,
        stdout="",
        stderr="fatal error",
    )
    conn.run = AsyncMock(side_effect=[MagicMock(stdout=""), exc])

    with pytest.raises(RuntimeError, match="Server configuration command failed"):
        await t.exec_safe(["bad-cmd"])


# ── exec_shell ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_exec_shell_success():
    t = _transport()
    conn = _make_ssh_conn(run_stdout="iface awg0\n")
    t._conn = conn

    result = await t.exec_shell("wg show awg0")

    assert result == "iface awg0\n"


@pytest.mark.asyncio
async def test_exec_shell_process_error_raises():
    t = _transport()
    conn = _make_ssh_conn()
    t._conn = conn

    exc = asyncssh.ProcessError(
        env="",
        command="docker exec ...",
        subsystem="",
        exit_status=127,
        exit_signal=None,
        returncode=127,
        stdout="",
        stderr="command not found",
    )
    conn.run = AsyncMock(side_effect=[MagicMock(stdout=""), exc])

    with pytest.raises(RuntimeError, match="Server configuration command failed"):
        await t.exec_shell("nonexistent-cmd")


# ── file operations ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_read_file_delegates_to_exec_safe():
    t = _transport()
    t.exec_safe = AsyncMock(return_value="[Interface]\n")

    result = await t.read_file("/opt/amnezia/awg/awg0.conf")

    assert result == "[Interface]\n"
    t.exec_safe.assert_awaited_once_with(["cat", "/opt/amnezia/awg/awg0.conf"])


@pytest.mark.asyncio
async def test_write_file_delegates_to_exec_shell():
    t = _transport()
    t.exec_shell = AsyncMock()

    await t.write_file("/opt/awg/client.conf", "content")

    t.exec_shell.assert_awaited_once()
    cmd = t.exec_shell.call_args[0][0]
    assert ">" in cmd
    assert "/opt/awg/client.conf" in cmd


@pytest.mark.asyncio
async def test_append_file_delegates_to_exec_shell():
    t = _transport()
    t.exec_shell = AsyncMock()

    await t.append_file("/opt/awg/peers.conf", "[Peer]\n")

    t.exec_shell.assert_awaited_once()
    cmd = t.exec_shell.call_args[0][0]
    assert ">>" in cmd


@pytest.mark.asyncio
async def test_file_exists_true():
    t = _transport()
    t.exec_safe = AsyncMock(return_value="")

    result = await t.file_exists("/opt/awg/file.conf")

    assert result is True
    t.exec_safe.assert_awaited_once_with(["test", "-f", "/opt/awg/file.conf"])


@pytest.mark.asyncio
async def test_file_exists_false():
    t = _transport()
    t.exec_safe = AsyncMock(side_effect=RuntimeError("non-zero exit"))

    result = await t.file_exists("/opt/awg/missing.conf")

    assert result is False


# ── is_alive ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_is_alive_true():
    t = _transport()
    conn = _make_ssh_conn(run_stdout="")
    t._conn = conn

    # _run needs to return "true" for the is_alive docker inspect call
    # There will be a liveness probe (run("true")) then the actual run
    liveness_result = MagicMock(stdout="")
    inspect_result = MagicMock(stdout="true\n")
    conn.run = AsyncMock(side_effect=[liveness_result, inspect_result])

    assert await t.is_alive() is True


@pytest.mark.asyncio
async def test_is_alive_false_when_not_running():
    t = _transport()
    conn = _make_ssh_conn(run_stdout="")
    t._conn = conn

    liveness_result = MagicMock(stdout="")
    inspect_result = MagicMock(stdout="false\n")
    conn.run = AsyncMock(side_effect=[liveness_result, inspect_result])

    assert await t.is_alive() is False


@pytest.mark.asyncio
async def test_is_alive_exception_returns_false():
    t = _transport()

    with patch(
        "app.transports.ssh.asyncssh.connect",
        side_effect=OSError("connection refused"),
    ):
        assert await t.is_alive() is False
