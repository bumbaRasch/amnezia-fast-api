"""SSH + Docker transport — executes commands on a remote AWG host via SSH."""

from __future__ import annotations

import asyncio
import shlex

import asyncssh

from app.logging_config import get_logger

logger = get_logger(__name__)

# Default timeouts (seconds)
_CONNECT_TIMEOUT = 10
_COMMAND_TIMEOUT = 30


class SSHDockerTransport:
    """Transport that tunnels ``docker exec`` over an SSH connection.

    The SSH connection is established lazily on first use and reconnected
    automatically if the connection drops.
    """

    def __init__(
        self,
        ssh_host: str,
        container_name: str,
        *,
        ssh_port: int = 22,
        ssh_username: str | None = None,
        ssh_key_path: str | None = None,
        known_hosts: str | list[str] | None = None,
        connect_timeout: int = _CONNECT_TIMEOUT,
        command_timeout: int = _COMMAND_TIMEOUT,
    ) -> None:
        self._ssh_host = ssh_host
        self._ssh_port = ssh_port
        self._ssh_username = ssh_username
        self._ssh_key_path = ssh_key_path
        self._known_hosts = known_hosts
        self._container = container_name
        self._connect_timeout = connect_timeout
        self._command_timeout = command_timeout
        self._conn: asyncssh.SSHClientConnection | None = None
        self._lock = asyncio.Lock()

    # ── connection management ─────────────────────────────────────

    async def _ensure_connected(self) -> asyncssh.SSHClientConnection:
        """Return an active SSH connection, reconnecting if necessary."""
        async with self._lock:
            if self._conn is not None:
                # Quick liveness probe
                try:
                    await asyncio.wait_for(
                        self._conn.run("true", check=True),
                        timeout=5,
                    )
                    return self._conn
                except Exception:
                    logger.warning(
                        "ssh connection stale, reconnecting",
                        host=self._ssh_host,
                    )
                    self._conn.close()
                    self._conn = None

            kwargs: dict[str, object] = {
                "host": self._ssh_host,
                "port": self._ssh_port,
            }
            if self._ssh_username:
                kwargs["username"] = self._ssh_username
            if self._ssh_key_path:
                kwargs["client_keys"] = [self._ssh_key_path]
            if self._known_hosts is not None:
                kwargs["known_hosts"] = self._known_hosts

            self._conn = await asyncio.wait_for(
                asyncssh.connect(**kwargs),  # type: ignore[arg-type]
                timeout=self._connect_timeout,
            )
            logger.info("ssh connected", host=self._ssh_host, port=self._ssh_port)
            return self._conn

    async def close(self) -> None:
        """Gracefully close the SSH connection."""
        async with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
                logger.info("ssh disconnected", host=self._ssh_host)

    # ── command execution ─────────────────────────────────────────

    async def _run(self, remote_cmd: str) -> str:
        """Run a command on the remote host and return stdout."""
        conn = await self._ensure_connected()
        result = await asyncio.wait_for(
            conn.run(remote_cmd, check=True),
            timeout=self._command_timeout,
        )
        return result.stdout or ""

    async def exec_safe(self, args: list[str]) -> str:
        """Execute a command inside the remote container (exec form)."""
        parts = ["docker", "exec", self._container, *args]
        remote_cmd = " ".join(shlex.quote(a) for a in parts)
        try:
            return await self._run(remote_cmd)
        except asyncssh.ProcessError as exc:
            logger.error(
                "ssh docker exec failed",
                returncode=exc.returncode,
                stderr=exc.stderr,
                host=self._ssh_host,
            )
            raise RuntimeError("Server configuration command failed") from None

    async def exec_shell(self, cmd: str) -> str:
        """Execute a shell command inside the remote container."""
        remote_cmd = (
            f"docker exec {shlex.quote(self._container)} sh -c {shlex.quote(cmd)}"
        )
        try:
            return await self._run(remote_cmd)
        except asyncssh.ProcessError as exc:
            logger.error(
                "ssh docker exec shell failed",
                returncode=exc.returncode,
                stderr=exc.stderr,
                host=self._ssh_host,
            )
            raise RuntimeError("Server configuration command failed") from None

    # ── file operations ───────────────────────────────────────────

    async def read_file(self, path: str) -> str:
        """Read a file from inside the remote container."""
        return await self.exec_safe(["cat", path])

    async def write_file(self, path: str, content: str) -> None:
        """Write a file inside the remote container."""
        safe = shlex.quote(content)
        await self.exec_shell(f"printf '%s' {safe} > {shlex.quote(path)}")

    async def append_file(self, path: str, content: str) -> None:
        """Append content to a file inside the remote container."""
        safe = shlex.quote(content)
        await self.exec_shell(f"printf '%s' {safe} >> {shlex.quote(path)}")

    async def file_exists(self, path: str) -> bool:
        """Check if a file exists inside the remote container."""
        try:
            await self.exec_safe(["test", "-f", path])
            return True
        except RuntimeError:
            return False

    # ── health ────────────────────────────────────────────────────

    async def is_alive(self) -> bool:
        """Return True if the remote container is running."""
        try:
            result = await self._run(
                f"docker inspect -f '{{{{.State.Running}}}}' "
                f"{shlex.quote(self._container)}"
            )
            return result.strip().lower() == "true"
        except Exception:
            return False
