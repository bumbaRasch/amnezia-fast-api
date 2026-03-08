"""Unit tests — DockerLocalTransport: exec, file ops, health, error paths."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from app.transports.docker import DockerLocalTransport, _append_text

# ── helpers ───────────────────────────────────────────────────────


def _make_proc(*, returncode: int = 0, stdout: bytes = b"", stderr: bytes = b""):
    """Build an asyncio subprocess mock with the given return values."""
    proc = AsyncMock()
    proc.returncode = returncode
    proc.communicate = AsyncMock(return_value=(stdout, stderr))
    return proc


# ── exec_safe ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_exec_safe_success():
    t = DockerLocalTransport("awg-container")
    proc = _make_proc(stdout=b"OK\n")

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec", return_value=proc
    ) as mock_exec:
        result = await t.exec_safe(["wg", "show"])

    assert result == "OK\n"
    mock_exec.assert_awaited_once_with(
        "docker",
        "exec",
        "awg-container",
        "wg",
        "show",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


@pytest.mark.asyncio
async def test_exec_safe_nonzero_returncode_raises():
    t = DockerLocalTransport("awg")
    proc = _make_proc(returncode=1, stderr=b"fatal error")

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec", return_value=proc
    ):
        with pytest.raises(RuntimeError, match="Server configuration command failed"):
            await t.exec_safe(["bad-command"])


@pytest.mark.asyncio
async def test_exec_safe_passes_multiple_args():
    t = DockerLocalTransport("awg")
    proc = _make_proc(stdout=b"done")

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec", return_value=proc
    ) as mock_exec:
        await t.exec_safe(["wg", "set", "awg0", "peer", "KEY"])

    # Verify all args are forwarded as exec form (no shell)
    call_args = mock_exec.call_args[0]
    assert call_args == ("docker", "exec", "awg", "wg", "set", "awg0", "peer", "KEY")


# ── exec_shell ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_exec_shell_success():
    t = DockerLocalTransport("awg")
    proc = _make_proc(stdout=b"iface awg0\n")

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec", return_value=proc
    ) as mock_exec:
        result = await t.exec_shell("wg show awg0")

    assert result == "iface awg0\n"
    mock_exec.assert_awaited_once_with(
        "docker",
        "exec",
        "awg",
        "sh",
        "-c",
        "wg show awg0",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


@pytest.mark.asyncio
async def test_exec_shell_nonzero_returncode_raises():
    t = DockerLocalTransport("awg")
    proc = _make_proc(returncode=127, stderr=b"command not found")

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec", return_value=proc
    ):
        with pytest.raises(RuntimeError, match="Server configuration command failed"):
            await t.exec_shell("nonexistent-cmd")


# ── read_file ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_read_file_host_path_exists(tmp_path):
    """When the host file exists, read it directly — no Docker call."""
    target = tmp_path / "awg0.conf"
    target.write_text("[Interface]\nPrivateKey=...\n", encoding="utf-8")

    t = DockerLocalTransport("awg")
    with patch("app.transports.docker.asyncio.create_subprocess_exec") as mock_exec:
        result = await t.read_file(str(target))

    assert "[Interface]" in result
    mock_exec.assert_not_awaited()  # no Docker fallback


@pytest.mark.asyncio
async def test_read_file_fallback_to_docker():
    """When the host file does not exist, fall back to ``docker exec cat``."""
    t = DockerLocalTransport("awg")
    proc = _make_proc(stdout=b"[Interface]\nPrivateKey=...\n")

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec", return_value=proc
    ):
        result = await t.read_file("/nonexistent/awg0.conf")

    assert "[Interface]" in result


# ── write_file ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_write_file_host_path_exists(tmp_path):
    """When the host parent dir exists, write to host directly."""
    target = tmp_path / "client.conf"

    t = DockerLocalTransport("awg")
    with patch("app.transports.docker.asyncio.create_subprocess_exec") as mock_exec:
        await t.write_file(str(target), "config-content")

    assert target.read_text(encoding="utf-8") == "config-content"
    mock_exec.assert_not_awaited()


@pytest.mark.asyncio
async def test_write_file_fallback_to_docker():
    """When the host parent dir does not exist, write via Docker."""
    t = DockerLocalTransport("awg")
    proc = _make_proc()

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec", return_value=proc
    ) as mock_exec:
        await t.write_file("/no/such/dir/file.conf", "some content")

    # Should have called exec_shell with printf
    mock_exec.assert_awaited_once()
    call_args = mock_exec.call_args[0]
    assert "sh" in call_args
    assert "-c" in call_args


# ── append_file ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_append_file_host_path_exists(tmp_path):
    """When host file exists, append locally."""
    target = tmp_path / "peers.conf"
    target.write_text("[Peer]\n", encoding="utf-8")

    t = DockerLocalTransport("awg")
    with patch("app.transports.docker.asyncio.create_subprocess_exec") as mock_exec:
        await t.append_file(str(target), "PublicKey=...\n")

    assert target.read_text(encoding="utf-8") == "[Peer]\nPublicKey=...\n"
    mock_exec.assert_not_awaited()


@pytest.mark.asyncio
async def test_append_file_fallback_to_docker():
    """When host file does not exist, append via Docker exec."""
    t = DockerLocalTransport("awg")
    proc = _make_proc()

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec", return_value=proc
    ) as mock_exec:
        await t.append_file("/nonexistent/peers.conf", "[Peer]\n")

    mock_exec.assert_awaited_once()
    # exec_shell call: printf ... >> path
    shell_cmd = mock_exec.call_args[0][-1]  # last arg to sh -c
    assert ">>" in shell_cmd


# ── file_exists ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_file_exists_host_true(tmp_path):
    target = tmp_path / "exists.conf"
    target.write_text("x", encoding="utf-8")

    t = DockerLocalTransport("awg")
    result = await t.file_exists(str(target))
    assert result is True


@pytest.mark.asyncio
async def test_file_exists_docker_true():
    """File absent on host but found in Docker container."""
    t = DockerLocalTransport("awg")
    proc = _make_proc(returncode=0)

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec", return_value=proc
    ):
        result = await t.file_exists("/no/host/path/file.conf")

    assert result is True


@pytest.mark.asyncio
async def test_file_exists_docker_false():
    """File absent both on host and in Docker container."""
    t = DockerLocalTransport("awg")
    proc = _make_proc(returncode=1, stderr=b"not found")

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec", return_value=proc
    ):
        result = await t.file_exists("/no/host/path/missing.conf")

    assert result is False


# ── is_alive ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_is_alive_true():
    t = DockerLocalTransport("awg")
    proc = _make_proc(stdout=b"true\n")

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec", return_value=proc
    ):
        assert await t.is_alive() is True


@pytest.mark.asyncio
async def test_is_alive_false_not_running():
    t = DockerLocalTransport("awg")
    proc = _make_proc(stdout=b"false\n")

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec", return_value=proc
    ):
        assert await t.is_alive() is False


@pytest.mark.asyncio
async def test_is_alive_exception_returns_false():
    t = DockerLocalTransport("awg")

    with patch(
        "app.transports.docker.asyncio.create_subprocess_exec",
        side_effect=OSError("Docker daemon not running"),
    ):
        assert await t.is_alive() is False


# ── _append_text helper ──────────────────────────────────────────


def test_append_text_helper(tmp_path):
    target = tmp_path / "data.txt"
    target.write_text("line1\n", encoding="utf-8")

    _append_text(target, "line2\n")

    assert target.read_text(encoding="utf-8") == "line1\nline2\n"
