"""Local Docker transport — executes commands in a co-located AWG container."""

from __future__ import annotations

import asyncio
import shlex
from functools import partial
from pathlib import Path

from app.logging_config import get_logger

logger = get_logger(__name__)


class DockerLocalTransport:
    """Transport that runs ``docker exec`` on the local Docker daemon.

    ARCH-5 host/container branching is encapsulated here: file operations
    check the local (host) path first and fall back to Docker if the host
    path does not exist.
    """

    def __init__(self, container_name: str) -> None:
        self._container = container_name

    # ── command execution ─────────────────────────────────────────

    async def exec_safe(self, args: list[str]) -> str:
        """Execute a command inside the container using exec form (no shell)."""
        cmd = ["docker", "exec", self._container, *args]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            logger.error(
                "docker exec failed",
                returncode=proc.returncode,
                stderr=stderr.decode(),
            )
            raise RuntimeError("Server configuration command failed")
        return stdout.decode()

    async def exec_shell(self, cmd: str) -> str:
        """Execute a shell command inside the container.

        WARNING: Only use with fully-validated / safe strings.
        """
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "exec",
            self._container,
            "sh",
            "-c",
            cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            logger.error(
                "docker exec shell failed",
                returncode=proc.returncode,
                stderr=stderr.decode(),
            )
            raise RuntimeError("Server configuration command failed")
        return stdout.decode()

    # ── file operations (ARCH-5 host-first) ───────────────────────

    async def read_file(self, path: str) -> str:
        """Read a file — host path first, then Docker ``cat``."""
        local = Path(path)
        loop = asyncio.get_running_loop()
        if await loop.run_in_executor(None, local.exists):
            return await loop.run_in_executor(
                None, partial(local.read_text, encoding="utf-8")
            )
        return await self.exec_safe(["cat", path])

    async def write_file(self, path: str, content: str) -> None:
        """Write a file — host path first, then Docker ``printf``."""
        local = Path(path)
        loop = asyncio.get_running_loop()
        if await loop.run_in_executor(None, local.parent.exists):
            await loop.run_in_executor(
                None, partial(local.write_text, content, encoding="utf-8")
            )
            return
        safe = shlex.quote(content)
        await self.exec_shell(f"printf '%s' {safe} > {shlex.quote(path)}")

    async def append_file(self, path: str, content: str) -> None:
        """Append to a file — host path first, then Docker ``printf >>``."""
        local = Path(path)
        loop = asyncio.get_running_loop()
        if await loop.run_in_executor(None, local.exists):
            await loop.run_in_executor(None, partial(_append_text, local, content))
            return
        safe = shlex.quote(content)
        await self.exec_shell(f"printf '%s' {safe} >> {shlex.quote(path)}")

    async def file_exists(self, path: str) -> bool:
        """Check if a file exists — host first, then Docker ``test -f``."""
        local = Path(path)
        loop = asyncio.get_running_loop()
        if await loop.run_in_executor(None, local.exists):
            return True
        try:
            await self.exec_safe(["test", "-f", path])
            return True
        except RuntimeError:
            return False

    # ── health ────────────────────────────────────────────────────

    async def is_alive(self) -> bool:
        """Return True if the Docker container is running."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker",
                "inspect",
                "-f",
                "{{.State.Running}}",
                self._container,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            return stdout.decode().strip().lower() == "true"
        except Exception:
            return False


def _append_text(path: Path, text: str) -> None:
    """Synchronous helper for appending text (used via ``run_in_executor``)."""
    with open(path, "a", encoding="utf-8") as f:
        f.write(text)
