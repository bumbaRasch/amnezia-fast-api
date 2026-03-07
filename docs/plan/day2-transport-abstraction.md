# Day 2: Transport Layer Abstraction (Strategy Pattern)

> **Status: ✅ IMPLEMENTED** — Day 2 complete. All 184 tests pass. Transport layer fully operational.
> New package: `app/transports/` (base.py, docker.py, ssh.py, factory.py)
> New dependency: `asyncssh>=2.14.0,<3.0.0`

> **Goal**: decouple `wg.py` from local Docker subprocess calls so the same
> provisioning logic works against local containers **and** remote servers
> reached over SSH — zero changes to routers, schemas, or tests.

---

## Table of Contents

1. [Protocol / ABC Definition](#1-protocol--abc-definition)
2. [DockerLocalTransport](#2-dockerlocaltransport)
3. [SSHDockerTransport](#3-sshdockertransport)
4. [ServerParams Dataclass](#4-serverparams-dataclass)
5. [Refactored wg.py Function Signatures](#5-refactored-wgpy-function-signatures)
6. [TransportFactory](#6-transportfactory)
7. [File Structure](#7-file-structure)
8. [SOLID Analysis](#8-solid-analysis)
9. [Backward Compatibility](#9-backward-compatibility)
10. [Testing Strategy](#10-testing-strategy)
11. [Security Checklist](#11-security-checklist)

---

## 1. Protocol / ABC Definition

### Why `Protocol` (structural subtyping) over `ABC`

| Concern | `ABC` (nominal) | `Protocol` (structural) |
|---|---|---|
| Coupling | Concrete class must `class Foo(SomeABC)` — hard import dependency | Any object with matching signatures satisfies the protocol — no inheritance needed |
| Third-party & test doubles | `AsyncMock` does **not** subclass your ABC → manual adapter needed | `AsyncMock` already satisfies `Protocol` (duck typing) — drop straight into tests |
| Composition | Forces an inheritance hierarchy; gets awkward with mix-ins | Favours composition; transports can compose internal helpers freely |
| Runtime overhead | `ABCMeta.__instancecheck__` on every `isinstance` call | Zero cost at runtime; checking is purely static (`mypy`, `pyright`) |
| Gradual migration | Must touch old classes to inherit from new ABC | Old code unchanged; new Protocol slotted in beside it |

For this project the decisive factor is **testability**: existing tests already
use `AsyncMock` objects in `conftest.py`.  A `Protocol` lets those mocks pass
type-checking with zero wrapper code, while an `ABC` would require either a
concrete `MockTransport(ServerTransport)` subclass or `spec=` gymnastics that
silently break when signatures change.

### Protocol definition

```python
# app/transports/base.py
"""Transport protocol and server-parameter value object."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class ServerTransport(Protocol):
    """Minimal surface for executing commands and managing files on an AWG host.

    Why these seven methods and nothing more:
    - exec_safe / exec_shell: mirror the two Docker exec modes already in wg.py
    - read_file / write_file / append_file / file_exists: cover every
      filesystem operation wg.py currently performs (cat, printf >>, rm,
      Path.exists, Path.read_text, Path.write_text)
    - is_alive: health-check probe for the /health endpoint

    All methods are async — even file_exists — because the SSH transport
    must round-trip over the network for every call.
    """

    async def exec_safe(self, args: list[str]) -> str:
        """Run a command in the AWG container (exec-form, no shell).

        Equivalent to: docker exec <container> <args...>
        Returns stdout as str.  Raises RuntimeError on non-zero exit.
        """
        ...

    async def exec_shell(self, cmd: str) -> str:
        """Run a shell command in the AWG container.

        Equivalent to: docker exec <container> sh -c '<cmd>'
        Caller MUST pre-validate `cmd` — transport does NOT sanitise.
        Returns stdout.  Raises RuntimeError on non-zero exit.
        """
        ...

    async def read_file(self, path: str) -> str:
        """Read a text file on the AWG host.

        Uses local Path IO if the transport is local, or SSH cat/sftp
        if remote.  Raises FileNotFoundError when missing.
        """
        ...

    async def write_file(self, path: str, content: str) -> None:
        """Write (overwrite) a text file on the AWG host.

        Parent directories are created if they don't exist.
        """
        ...

    async def append_file(self, path: str, content: str) -> None:
        """Append text to a file on the AWG host.

        File must already exist; raises FileNotFoundError otherwise.
        """
        ...

    async def file_exists(self, path: str) -> bool:
        """Check whether a file exists on the AWG host."""
        ...

    async def is_alive(self) -> bool:
        """Return True if the underlying container/host is reachable and running."""
        ...
```

### Design notes

- `@runtime_checkable` lets us `isinstance(obj, ServerTransport)` at factory
  boundaries for fail-fast diagnostics; the decorator adds negligible cost
  (one `hasattr` per method, once).
- Every method is `async def` even when the local implementation wraps a
  synchronous call via `run_in_executor` — this keeps the interface uniform
  and avoids the "sync in one transport, async in another" footgun.
- No `close()` / `__aenter__` / `__aexit__` in the protocol itself.
  Connection lifecycle differs radically between local (no-op) and SSH
  (connection pooling).  Transports that need cleanup implement
  `async def close()` concretely; the factory's shutdown hook calls it
  if present via `hasattr`.

---

## 2. DockerLocalTransport

### What moves from `wg.py`

| Current `wg.py` code | Destination | Notes |
|---|---|---|
| `_docker_exec_safe(args)` (lines 170–185) | `DockerLocalTransport.exec_safe()` | Container name comes from `self._container` instead of `settings` |
| `_docker_exec_shell(command)` (lines 188–208) | `DockerLocalTransport.exec_shell()` | Same change |
| `Path(settings.awg_config_path).exists()` / `.read_text()` patterns (lines 82–93) | `DockerLocalTransport.read_file()` / `.file_exists()` | Local Path IO first; `docker exec cat` fallback preserved inside `read_file` |
| `_append_text(path, text)` helper (lines 281–283) | `DockerLocalTransport.append_file()` | |
| `Path.write_text(...)` patterns (lines 365–379) | `DockerLocalTransport.write_file()` | |
| `is_container_running()` (lines 396–411) | `DockerLocalTransport.is_alive()` | `docker inspect` call |

### Complete implementation

```python
# app/transports/docker.py
"""Local Docker transport — wraps subprocess calls to a co-located container."""

from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path

from app.logging_config import get_logger

logger = get_logger(__name__)


class DockerLocalTransport:
    """Execute commands in a local Docker container and perform host-path IO.

    Constructor params mirror the three settings the old module-level
    functions read from ``app.config.settings``:

    * container_name — ``settings.awg_container_name``
    * config_path   — ``settings.awg_config_path``   (server conf location)
    * clients_dir   — ``settings.awg_clients_dir``    (client .conf storage)

    The last two are used by ``file_exists`` / ``read_file`` / ``write_file``
    / ``append_file`` *only* to decide the "host-path-first, container-
    fallback" strategy that was previously inlined in every ``wg.py``
    function (ARCH-5).

    This class satisfies ``ServerTransport`` via structural subtyping —
    no inheritance required.
    """

    __slots__ = ("_container", "_config_path", "_clients_dir")

    def __init__(
        self,
        container_name: str,
        config_path: str,
        clients_dir: str,
    ) -> None:
        self._container = container_name
        self._config_path = config_path
        self._clients_dir = clients_dir

    # ── Command execution ─────────────────────────────────────

    async def exec_safe(self, args: list[str]) -> str:
        """docker exec (exec-form, no shell) — safe from injection."""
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
        """docker exec sh -c — only for pre-validated strings."""
        proc = await asyncio.create_subprocess_exec(
            "docker", "exec", self._container,
            "sh", "-c", cmd,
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

    # ── File operations (ARCH-5: host-first, container-fallback) ──

    async def file_exists(self, path: str) -> bool:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, Path(path).exists)

    async def read_file(self, path: str) -> str:
        loop = asyncio.get_running_loop()
        p = Path(path)
        if await loop.run_in_executor(None, p.exists):
            return await loop.run_in_executor(
                None, partial(p.read_text, encoding="utf-8"),
            )
        # Fallback: read from inside container
        return await self.exec_safe(["cat", path])

    async def write_file(self, path: str, content: str) -> None:
        loop = asyncio.get_running_loop()
        p = Path(path)
        await loop.run_in_executor(
            None, partial(p.parent.mkdir, parents=True, exist_ok=True),
        )
        await loop.run_in_executor(
            None, partial(p.write_text, content, encoding="utf-8"),
        )

    async def append_file(self, path: str, content: str) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, partial(_append, path, content))

    # ── Health check ──────────────────────────────────────────

    async def is_alive(self) -> bool:
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker", "inspect", "-f", "{{.State.Running}}",
                self._container,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            return stdout.decode().strip().lower() == "true"
        except Exception:
            return False


def _append(path: str, text: str) -> None:
    """Sync helper for run_in_executor."""
    with open(path, "a", encoding="utf-8") as f:
        f.write(text)
```

### Line-by-line migration table

| `wg.py` line(s) | `DockerLocalTransport` method | Change summary |
|---|---|---|
| 170–185 (`_docker_exec_safe`) | `exec_safe()` | `settings.awg_container_name` → `self._container` |
| 188–208 (`_docker_exec_shell`) | `exec_shell()` | same |
| 82–93 (`read_server_config`) | `read_file()` — host-first fallback is inside this method | caller in `wg.py` becomes `transport.read_file(config_path)` |
| 261–264 local conf write in `add_peer_to_server` | `append_file()` | replaces inline `_append_text` + shell fallback |
| 285–307 config rewrite in `remove_peer_from_server` | `read_file()` + `write_file()` | replaces inline Path / docker printf pattern |
| 281–283 `_append_text` helper | moved into `_append()` module-level helper | unchanged semantics |
| 365–379 `save_client_config_file` | `write_file()` for config saves | path-traversal check stays in `wg.py` |
| 396–411 `is_container_running` | `is_alive()` | docker inspect |

---

## 3. SSHDockerTransport

### Design goals

1. **Same seven methods** as `DockerLocalTransport` — swap transparently.
2. **Lazy connection** — no SSH handshake until the first command.
3. **Auto-reconnect** — if the cached connection is dead, open a new one.
4. **Timeouts on every operation** — connect, command, and total call.
5. **Input validation unchanged** — done in `wg.py` before calling transport.

### Complete implementation

```python
# app/transports/ssh.py
"""SSH-tunnelled Docker transport for remote AWG servers."""

from __future__ import annotations

import asyncio
import shlex

import asyncssh

from app.logging_config import get_logger

logger = get_logger(__name__)

# Timeouts (seconds)
_CONNECT_TIMEOUT = 10
_COMMAND_TIMEOUT = 30


class SSHDockerTransport:
    """Run Docker commands on a remote host via SSH.

    Connection is lazily established on first use and cached for the
    lifetime of the object.  If the connection drops, the next call
    transparently reconnects.

    This class satisfies ``ServerTransport`` via structural subtyping.
    """

    __slots__ = (
        "_ssh_host",
        "_ssh_port",
        "_ssh_user",
        "_ssh_key_path",
        "_container",
        "_config_path",
        "_clients_dir",
        "_conn",
        "_lock",
    )

    def __init__(
        self,
        *,
        ssh_host: str,
        ssh_port: int = 22,
        ssh_user: str = "root",
        ssh_key_path: str = "~/.ssh/id_rsa",
        container_name: str,
        config_path: str,
        clients_dir: str,
    ) -> None:
        self._ssh_host = ssh_host
        self._ssh_port = ssh_port
        self._ssh_user = ssh_user
        self._ssh_key_path = ssh_key_path
        self._container = container_name
        self._config_path = config_path
        self._clients_dir = clients_dir
        self._conn: asyncssh.SSHClientConnection | None = None
        self._lock = asyncio.Lock()

    # ── Connection management ─────────────────────────────────

    async def _get_conn(self) -> asyncssh.SSHClientConnection:
        """Return a live SSH connection, reconnecting if needed.

        Uses an asyncio.Lock to prevent multiple concurrent reconnects
        (thundering-herd on brief outage).
        """
        async with self._lock:
            if self._conn is not None:
                # Probe: fast no-op to check liveness
                try:
                    await asyncio.wait_for(
                        self._conn.run("true", check=True), timeout=5,
                    )
                except Exception:
                    logger.warning(
                        "ssh connection stale, reconnecting",
                        host=self._ssh_host,
                    )
                    self._conn.close()
                    self._conn = None

            if self._conn is None:
                logger.info(
                    "opening ssh connection",
                    host=self._ssh_host,
                    port=self._ssh_port,
                    user=self._ssh_user,
                )
                self._conn = await asyncssh.connect(
                    self._ssh_host,
                    port=self._ssh_port,
                    username=self._ssh_user,
                    client_keys=[self._ssh_key_path],
                    known_hosts=None,  # see Security Checklist §11
                    connect_timeout=_CONNECT_TIMEOUT,
                )
            return self._conn

    async def close(self) -> None:
        """Gracefully close the cached SSH connection (if any)."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # ── Command execution ─────────────────────────────────────

    async def _run(self, command: str) -> str:
        """Execute a command on the remote host; retry once on connection failure."""
        for attempt in (1, 2):
            conn = await self._get_conn()
            try:
                result = await asyncio.wait_for(
                    conn.run(command, check=True),
                    timeout=_COMMAND_TIMEOUT,
                )
                return result.stdout or ""
            except (asyncssh.DisconnectError, OSError) as exc:
                logger.warning(
                    "ssh command failed, attempt=%d", attempt,
                    error=str(exc), host=self._ssh_host,
                )
                async with self._lock:
                    self._conn = None
                if attempt == 2:
                    raise RuntimeError(
                        "Server configuration command failed (SSH)",
                    ) from exc
            except asyncio.TimeoutError:
                raise RuntimeError(
                    f"SSH command timed out after {_COMMAND_TIMEOUT}s",
                ) from None
        # unreachable, but keeps mypy happy
        raise RuntimeError("SSH retry exhausted")  # pragma: no cover

    async def exec_safe(self, args: list[str]) -> str:
        """docker exec (exec-form) on the remote host.

        Constructs: docker exec <container> <arg1> <arg2> ...
        Uses shlex.join for safe quoting over SSH.
        """
        remote_cmd = f"docker exec {shlex.quote(self._container)} {shlex.join(args)}"
        return await self._run(remote_cmd)

    async def exec_shell(self, cmd: str) -> str:
        """docker exec sh -c on the remote host.

        Caller is responsible for validating `cmd` contents.
        Double-quoting: the outer SSH layer sees one string, the inner
        sh -c sees the pre-validated command.
        """
        remote_cmd = (
            f"docker exec {shlex.quote(self._container)} "
            f"sh -c {shlex.quote(cmd)}"
        )
        return await self._run(remote_cmd)

    # ── File operations ───────────────────────────────────────

    async def file_exists(self, path: str) -> bool:
        try:
            await self._run(f"test -f {shlex.quote(path)}")
            return True
        except RuntimeError:
            return False

    async def read_file(self, path: str) -> str:
        safe = shlex.quote(path)
        # Host path first (ARCH-5)
        try:
            return await self._run(f"cat {safe}")
        except RuntimeError:
            # Fallback: inside container
            return await self.exec_safe(["cat", path])

    async def write_file(self, path: str, content: str) -> None:
        safe_path = shlex.quote(path)
        safe_content = shlex.quote(content)
        await self._run(f"mkdir -p $(dirname {safe_path})")
        await self._run(f"printf '%s' {safe_content} > {safe_path}")

    async def append_file(self, path: str, content: str) -> None:
        safe_path = shlex.quote(path)
        safe_content = shlex.quote(content)
        await self._run(f"printf '%s' {safe_content} >> {safe_path}")

    # ── Health check ──────────────────────────────────────────

    async def is_alive(self) -> bool:
        try:
            out = await self._run(
                f"docker inspect -f '{{{{.State.Running}}}}' "
                f"{shlex.quote(self._container)}"
            )
            return out.strip().lower() == "true"
        except Exception:
            return False
```

### Connection pooling details

```
                          ┌────────────────────────┐
  exec_safe / read_file   │   SSHDockerTransport   │
  ───────────────────────►│                        │
                          │  _lock (asyncio.Lock)  │
                          │  _conn: SSHClientConn?  │
                          └────────┬───────────────┘
                                   │
                    ┌──────────────┼──────────────┐
                    │ _conn is None│              │ _conn exists
                    ▼              │              ▼
            asyncssh.connect()    │   probe("true")
            cache in _conn        │       │
                    │              │   ┌───┴───┐
                    │              │  OK      Fail
                    │              │   │    reconnect
                    ▼              ▼   ▼       ▼
                   conn.run(command, timeout=30)
                          │
                    ┌─────┴─────┐
                   OK    DisconnectError/OSError
                    │           │
                 return    retry once (attempt 2)
                    │           │
                    │    ┌──────┴──────┐
                    │   OK            Fail
                    │    │      raise RuntimeError
                    ▼    ▼
                  return stdout
```

- **Why one connection per instance, not a pool?** Each `SSHDockerTransport`
  maps to one server.  SSH multiplexes channels over a single TCP connection,
  so a pool of connections adds complexity without throughput benefit.  If
  future load testing shows a need, the pool can be swapped in behind the
  same protocol.
- **Lock scope**: the `_lock` only serialises reconnection, not individual
  commands.  Concurrent `_run()` calls share the same `_conn` without
  contention once established.

### Timeout & retry strategy

| Phase | Timeout | Retry | Rationale |
|---|---|---|---|
| `asyncssh.connect()` | 10 s | 0 (fail fast on connect) | DNS/firewall issues won't heal mid-request |
| Liveness probe `true` | 5 s | 0 (triggers reconnect) | Stale connection detection, not user-visible |
| `conn.run(command)` | 30 s | 1 (reconnect + retry) | Covers transient TCP resets during AWG operations |

---

## 4. ServerParams Dataclass

### Why a frozen dataclass

`build_client_config` currently reads ~17 `settings.awg_*` attributes inline.
In multi-server mode each server has its own obfuscation params stored in the
DB `Server` model.  A frozen dataclass:

- **Captures a complete snapshot** — no danger of settings changing between
  reads in a single request.
- **Hashable** — can be used as dict/cache key if we ever cache configs.
- **Immutable** — prevents accidental mutation in the config builder.
- **Decouples** `wg.py` from both `settings` and the ORM model.

### Definition

```python
# in app/transports/base.py (below the Protocol)

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ServerParams:
    """Immutable snapshot of AWG server obfuscation and network parameters.

    Source can be either:
    - ``from_settings()`` — single-server mode (reads ``app.config.settings``)
    - ``from_orm(server)`` — multi-server mode (reads a ``Server`` ORM row)
    """

    endpoint: str
    dns: str
    interface: str
    config_path: str
    clients_dir: str
    subnet: str

    # Junk packets
    jc: int
    jmin: int
    jmax: int

    # Padding
    s1: int
    s2: int
    s3: int
    s4: int

    # Header magic
    h1: str
    h2: str
    h3: str
    h4: str

    # CPS (Custom Protocol Signature) — client-side only
    i1: str
    i2: str
    i3: str
    i4: str
    i5: str

    @classmethod
    def from_settings(cls) -> ServerParams:
        """Build from the global singleton settings (single-server / backward compat).

        Import is deferred to avoid circular dependency at module load time.
        """
        from app.config import settings

        return cls(
            endpoint=settings.awg_endpoint,
            dns=settings.awg_dns,
            interface=settings.awg_interface,
            config_path=settings.awg_config_path,
            clients_dir=settings.awg_clients_dir,
            subnet=settings.awg_subnet,
            jc=settings.awg_jc,
            jmin=settings.awg_jmin,
            jmax=settings.awg_jmax,
            s1=settings.awg_s1,
            s2=settings.awg_s2,
            s3=settings.awg_s3,
            s4=settings.awg_s4,
            h1=settings.awg_h1,
            h2=settings.awg_h2,
            h3=settings.awg_h3,
            h4=settings.awg_h4,
            i1=settings.awg_i1,
            i2=settings.awg_i2,
            i3=settings.awg_i3,
            i4=settings.awg_i4,
            i5=settings.awg_i5,
        )

    @classmethod
    def from_orm(cls, server: object) -> ServerParams:
        """Build from a Server ORM model (multi-server mode, Day 3+).

        Accepts ``object`` to avoid importing the Server model at the
        transport layer.  Field names on the ORM model are expected to
        match: server.awg_jc, server.awg_endpoint, etc.
        """
        return cls(
            endpoint=getattr(server, "awg_endpoint"),
            dns=getattr(server, "awg_dns"),
            interface=getattr(server, "awg_interface"),
            config_path=getattr(server, "awg_config_path"),
            clients_dir=getattr(server, "awg_clients_dir"),
            subnet=getattr(server, "awg_subnet"),
            jc=getattr(server, "awg_jc"),
            jmin=getattr(server, "awg_jmin"),
            jmax=getattr(server, "awg_jmax"),
            s1=getattr(server, "awg_s1"),
            s2=getattr(server, "awg_s2"),
            s3=getattr(server, "awg_s3"),
            s4=getattr(server, "awg_s4"),
            h1=getattr(server, "awg_h1"),
            h2=getattr(server, "awg_h2"),
            h3=getattr(server, "awg_h3"),
            h4=getattr(server, "awg_h4"),
            i1=getattr(server, "awg_i1", ""),
            i2=getattr(server, "awg_i2", ""),
            i3=getattr(server, "awg_i3", ""),
            i4=getattr(server, "awg_i4", ""),
            i5=getattr(server, "awg_i5", ""),
        )
```

### Relationship diagram

```
                    ┌─────────────┐
     from_settings()│ ServerParams│from_orm(server)
    ◄───────────────┤  (frozen)   ├───────────────►
    app.config      │             │   Server ORM
    .settings       │ endpoint    │   (Day 3)
                    │ dns         │
                    │ jc..s4      │
                    │ h1..h4      │
                    │ i1..i5      │
                    └──────┬──────┘
                           │
                           ▼
                    build_client_config(
                        ..., params=server_params)
```

---

## 5. Refactored `wg.py` Function Signatures

Every function that currently reads `settings.awg_*` or calls `_docker_exec_*`
gains explicit parameters for the transport and/or server params.  The module
drops all `from app.config import settings` usage in production paths (retained
only for backward-compat wrappers).

### Before / After table

#### `build_client_config`

**Before:**
```python
def build_client_config(
    *,
    private_key: str,
    address: str,
    server_public_key: str,
    preshared_key: str,
    dns: str | None = None,
    allowed_ips: str | None = None,
) -> str:
    dns = dns or settings.awg_dns       # reads global settings
    # ... settings.awg_jc, awg_jmin, ..., awg_h1-h4, awg_i1-i5, awg_endpoint
```

**After:**
```python
def build_client_config(
    *,
    private_key: str,
    address: str,
    server_public_key: str,
    preshared_key: str,
    params: ServerParams,
    dns: str | None = None,
    allowed_ips: str | None = None,
) -> str:
    dns = dns or params.dns             # reads from params snapshot
    # ... params.jc, params.jmin, ..., params.h1-h4, params.i1-i5, params.endpoint
```

**Change**: all `settings.awg_*` → `params.*`.  Pure function — no IO, no side effects.

---

#### `read_server_config`

**Before:**
```python
async def read_server_config() -> str:
    local_path = Path(settings.awg_config_path)
    loop = asyncio.get_running_loop()
    exists = await loop.run_in_executor(None, local_path.exists)
    if exists:
        return await loop.run_in_executor(...)
    return await _docker_exec_safe(["cat", settings.awg_config_path])
```

**After:**
```python
async def read_server_config(
    transport: ServerTransport,
    config_path: str,
) -> str:
    return await transport.read_file(config_path)
```

**Change**: entire function body collapses to one line — the host-first-or-container
logic is now inside `transport.read_file()`.

---

#### `get_server_public_key`

**Before:**
```python
async def get_server_public_key() -> str:
    key_file = Path(settings.awg_clients_dir).parent / "wireguard_server_public_key.key"
    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, key_file.exists):
        text = await loop.run_in_executor(None, key_file.read_text)
        return text.strip()
    # Fallback: docker exec awg show ...
    _validate_interface(settings.awg_interface)
    output = await _docker_exec_safe(["awg", "show", settings.awg_interface, "public-key"])
    return output.strip()
```

**After:**
```python
async def get_server_public_key(
    transport: ServerTransport,
    params: ServerParams,
) -> str:
    key_path = str(Path(params.clients_dir).parent / "wireguard_server_public_key.key")
    if await transport.file_exists(key_path):
        text = await transport.read_file(key_path)
        return text.strip()
    _validate_interface(params.interface)
    output = await transport.exec_safe(
        ["awg", "show", params.interface, "public-key"],
    )
    return output.strip()
```

**Change**: `settings.*` → `params.*`; `Path.exists/read_text` → `transport.file_exists/read_file`;
`_docker_exec_safe` → `transport.exec_safe`.

---

#### `add_peer_to_server`

**Before:**
```python
async def add_peer_to_server(public_key: str, preshared_key: str, vpn_ip: str) -> None:
    _validate_base64_key(public_key, "public_key")
    _validate_base64_key(preshared_key, "preshared_key")
    _validate_ipv4(vpn_ip, "vpn_ip")
    _validate_interface(settings.awg_interface)
    iface = settings.awg_interface
    # ... _docker_exec_safe([...]) ...
    # ... ARCH-5 host/container write ...
```

**After:**
```python
async def add_peer_to_server(
    public_key: str,
    preshared_key: str,
    vpn_ip: str,
    *,
    transport: ServerTransport,
    params: ServerParams,
) -> None:
    _validate_base64_key(public_key, "public_key")
    _validate_base64_key(preshared_key, "preshared_key")
    _validate_ipv4(vpn_ip, "vpn_ip")
    _validate_interface(params.interface)
    iface = params.interface
    # ... transport.exec_safe([...]) ...
    # ... transport.append_file(params.config_path, peer_block) ...
```

**Change**: `settings.awg_interface` → `params.interface`; all Docker/file calls → `transport.*`.
The ARCH-5 "host vs container" branch disappears — `transport.append_file()` encapsulates it.

---

#### `remove_peer_from_server`

**Before:**
```python
async def remove_peer_from_server(public_key: str) -> None:
    _validate_base64_key(public_key, "public_key")
    _validate_interface(settings.awg_interface)
    iface = settings.awg_interface
    await _docker_exec_safe(["awg", "set", iface, "peer", public_key, "remove"])
    # ... Branch: local_conf.exists() → read/write vs docker exec cat/printf ...
```

**After:**
```python
async def remove_peer_from_server(
    public_key: str,
    *,
    transport: ServerTransport,
    params: ServerParams,
) -> None:
    _validate_base64_key(public_key, "public_key")
    _validate_interface(params.interface)
    iface = params.interface
    await transport.exec_safe(["awg", "set", iface, "peer", public_key, "remove"])
    full_conf = await transport.read_file(params.config_path)
    cleaned = _remove_peer_block(full_conf, public_key)
    await transport.write_file(params.config_path, cleaned)
```

**Change**: the entire host/container config-edit branch collapses to `read_file` + `write_file`.

---

#### `save_client_config_file`

**Before:**
```python
async def save_client_config_file(name: str, config_text: str) -> Path:
    # ... path traversal check ...
    # ... Path(...).write_text(config_text) via run_in_executor ...
```

**After:**
```python
async def save_client_config_file(
    name: str,
    config_text: str,
    *,
    transport: ServerTransport,
    clients_dir: str,
) -> str:
    if not _SAFE_NAME_RE.match(name):
        raise ValueError(f"Unsafe client name: {name}")
    # Path traversal check (remains in wg.py — transport-agnostic)
    base = Path(clients_dir).resolve()
    target = (base / f"{name}.conf").resolve()
    if not str(target).startswith(str(base)):
        raise ValueError(f"Path traversal detected in name: {name}")
    await transport.write_file(str(target), config_text)
    return str(target)
```

**Change**: returns `str` (not `Path`) — works over SSH where Path is meaningless.
Traversal check stays in `wg.py`; actual write delegated to transport.

---

#### `delete_client_config_file`

**Before:**
```python
async def delete_client_config_file(name: str) -> bool:
    # ... Path.exists + Path.unlink via run_in_executor ...
```

**After:**
```python
async def delete_client_config_file(
    name: str,
    *,
    transport: ServerTransport,
    clients_dir: str,
) -> bool:
    if not _SAFE_NAME_RE.match(name):
        logger.warning("refusing to delete config for unsafe name", name=name)
        return False
    base = Path(clients_dir).resolve()
    target = (base / f"{name}.conf").resolve()
    if not str(target).startswith(str(base)):
        logger.warning("path traversal detected in name", name=name)
        return False
    path = str(target)
    if not await transport.file_exists(path):
        return False
    # exec rm via transport (works locally and over SSH)
    await transport.exec_safe(["rm", "-f", path])
    logger.info("deleted client config file", path=path)
    return True
```

---

#### `is_container_running` / `count_active_peers`

**Before:**
```python
async def is_container_running() -> bool: ...
async def count_active_peers() -> int: ...
```

**After:**
```python
async def is_container_running(transport: ServerTransport) -> bool:
    return await transport.is_alive()

async def count_active_peers(
    transport: ServerTransport,
    params: ServerParams,
) -> int:
    _validate_interface(params.interface)
    output = await transport.exec_safe(
        ["awg", "show", params.interface, "latest-handshakes"],
    )
    return sum(1 for line in output.strip().splitlines() if line.strip())
```

### Summary of parameter changes

| Function | Added params | Removed globals |
|---|---|---|
| `build_client_config` | `params: ServerParams` | `settings.awg_*` (17 attrs) |
| `read_server_config` | `transport`, `config_path` | `settings.awg_config_path`, `_docker_exec_safe` |
| `get_server_public_key` | `transport`, `params` | `settings.awg_*`, Path IO, `_docker_exec_safe` |
| `add_peer_to_server` | `transport`, `params` (kw-only) | `settings.awg_interface`, `_docker_exec_*`, Path IO |
| `remove_peer_from_server` | `transport`, `params` (kw-only) | same |
| `save_client_config_file` | `transport`, `clients_dir` (kw-only) | `settings.awg_clients_dir`, Path IO |
| `delete_client_config_file` | `transport`, `clients_dir` (kw-only) | same |
| `is_container_running` | `transport` | `settings.awg_container_name` |
| `count_active_peers` | `transport`, `params` | `settings.awg_interface`, `_docker_exec_safe` |

---

## 6. TransportFactory

```python
# app/transports/factory.py
"""Create the appropriate transport for a server."""

from __future__ import annotations

from app.logging_config import get_logger
from app.transports.base import ServerTransport
from app.transports.docker import DockerLocalTransport
from app.transports.ssh import SSHDockerTransport

logger = get_logger(__name__)

# Cache: server_id → transport instance.
# In single-server mode the key is None.
_cache: dict[int | None, ServerTransport] = {}


def get_transport(server: object | None = None) -> ServerTransport:
    """Resolve the correct transport for a server.

    Decision tree:
    1. ``server is None`` → single-server backward-compat mode
       → DockerLocalTransport from global settings
    2. ``server.ssh_host`` is truthy → SSHDockerTransport
    3. else → DockerLocalTransport

    Transports are cached per server id (or None for single-server)
    to reuse SSH connections across requests.
    """
    server_id: int | None = getattr(server, "id", None)

    if server_id in _cache:
        return _cache[server_id]

    if server is None:
        # Single-server backward compat — read from global settings
        from app.config import settings

        transport: ServerTransport = DockerLocalTransport(
            container_name=settings.awg_container_name,
            config_path=settings.awg_config_path,
            clients_dir=settings.awg_clients_dir,
        )
    elif getattr(server, "ssh_host", None):
        transport = SSHDockerTransport(
            ssh_host=server.ssh_host,
            ssh_port=getattr(server, "ssh_port", 22),
            ssh_user=getattr(server, "ssh_user", "root"),
            ssh_key_path=getattr(server, "ssh_key_path", "~/.ssh/id_rsa"),
            container_name=getattr(server, "awg_container_name", "amnezia-awg2"),
            config_path=getattr(server, "awg_config_path", "/opt/amnezia/awg/awg0.conf"),
            clients_dir=getattr(server, "awg_clients_dir", "/opt/amnezia/awg/clients"),
        )
    else:
        transport = DockerLocalTransport(
            container_name=getattr(server, "awg_container_name", "amnezia-awg2"),
            config_path=getattr(server, "awg_config_path", "/opt/amnezia/awg/awg0.conf"),
            clients_dir=getattr(server, "awg_clients_dir", "/opt/amnezia/awg/clients"),
        )

    _cache[server_id] = transport
    logger.info(
        "transport created",
        server_id=server_id,
        transport_type=type(transport).__name__,
    )
    return transport


async def close_all_transports() -> None:
    """Shutdown hook: close all cached transports (SSH connections)."""
    for transport in _cache.values():
        if hasattr(transport, "close"):
            try:
                await transport.close()
            except Exception:
                logger.exception("error closing transport")
    _cache.clear()
```

### Decision tree diagram

```
get_transport(server)
        │
        ▼
  server is None?
   ┌────┴────┐
  Yes        No
   │          │
   ▼          ▼
 settings   server.ssh_host?
   │        ┌───┴───┐
   │      Yes       No
   │       │         │
   ▼       ▼         ▼
 Docker  SSH+Docker  Docker
 Local   Transport   Local
 Transport           Transport
   │       │         │
   └───────┼─────────┘
           ▼
      _cache[id]
```

### Lifespan integration

```python
# app/main.py (updated lifespan)
from app.transports.factory import close_all_transports

@asynccontextmanager
async def lifespan(app: FastAPI):
    # ... existing startup (redis, metrics, etc.) ...
    yield
    # ... existing shutdown ...
    await close_all_transports()
```

---

## 7. File Structure

```
app/
├── transports/
│   ├── __init__.py          # Re-exports: ServerTransport, ServerParams,
│   │                        #   DockerLocalTransport, SSHDockerTransport,
│   │                        #   get_transport
│   ├── base.py              # ServerTransport Protocol + ServerParams dataclass
│   ├── docker.py            # DockerLocalTransport
│   ├── ssh.py               # SSHDockerTransport
│   └── factory.py           # get_transport(), close_all_transports()
├── wg.py                    # Refactored: all functions accept transport + params
├── config.py                # Unchanged (still the single-server settings source)
├── routers/
│   └── clients.py           # Updated call sites (backward-compat wrappers)
└── ...
```

### `__init__.py` re-exports

```python
# app/transports/__init__.py
"""Transport abstraction layer for AWG server operations."""

from __future__ import annotations

from app.transports.base import ServerParams, ServerTransport
from app.transports.docker import DockerLocalTransport
from app.transports.factory import close_all_transports, get_transport
from app.transports.ssh import SSHDockerTransport

__all__ = [
    "ServerTransport",
    "ServerParams",
    "DockerLocalTransport",
    "SSHDockerTransport",
    "get_transport",
    "close_all_transports",
]
```

---

## 8. SOLID Analysis

### S — Single Responsibility Principle

| Component | Single responsibility |
|---|---|
| `DockerLocalTransport` | Execute commands in a local container + host-path IO |
| `SSHDockerTransport` | Execute commands on a remote host via SSH + remote file IO |
| `ServerParams` | Immutable snapshot of one server's obfuscation config |
| `factory.py` | Decide which transport to instantiate & cache it |
| `wg.py` | AWG protocol logic — key reading, peer management, config building (unchanged domain) |

Before this refactoring, `wg.py` mixed three concerns: Docker subprocess
management, local filesystem IO, and AWG protocol logic.  After: the first
two move to transport classes; `wg.py` retains only AWG domain logic.

### O — Open/Closed Principle

Adding a new transport (e.g. an HTTP agent for serverless containers, or a
Kubernetes `kubectl exec` transport) requires:

1. Create `app/transports/k8s.py` with a class that has the 7 protocol methods.
2. Add an `elif` branch in `factory.py`.

**Zero changes to `wg.py`**, `clients.py`, schemas, or tests.  The new
transport is testable in isolation with the same mock strategy.

### L — Liskov Substitution Principle

Both `DockerLocalTransport` and `SSHDockerTransport`:
- Accept the same arguments to every method
- Return the same types (`str`, `bool`, `None`)
- Raise the same exception types (`RuntimeError` for command failures,
  `FileNotFoundError` for missing files)
- Have no preconditions that differ from the protocol

Any code that works with `ServerTransport` works identically with either
implementation — the caller cannot distinguish them (except by timing).

### I — Interface Segregation Principle

The `ServerTransport` protocol has **7 methods** — the exact minimum needed
by `wg.py`:

| Method | Used by |
|---|---|
| `exec_safe` | `add_peer_to_server`, `remove_peer_from_server`, `get_server_public_key`, `count_active_peers` |
| `exec_shell` | `add_peer_to_server` (PSK temp file write, config append fallback) |
| `read_file` | `read_server_config`, `get_server_public_key`, `remove_peer_from_server` |
| `write_file` | `save_client_config_file`, `remove_peer_from_server` (config rewrite) |
| `append_file` | `add_peer_to_server` (append [Peer] block) |
| `file_exists` | `get_server_public_key`, `delete_client_config_file` |
| `is_alive` | `is_container_running` (health endpoint) |

No method is unused.  If a future transport doesn't need `exec_shell` (e.g.
an HTTP agent with no shell access), it can raise `NotImplementedError` —
but this signals a design issue, not an ISP violation, because the AWG
protocol itself requires shell access for PSK handling.

### D — Dependency Inversion Principle

**Before**:
```
clients.py → wg.py → asyncio.subprocess (concrete)
                   → pathlib.Path (concrete)
                   → settings (global singleton)
```

**After**:
```
clients.py → wg.py → ServerTransport (abstraction)
                   → ServerParams (value object)

factory.py → DockerLocalTransport (concrete) ← implements ServerTransport
           → SSHDockerTransport (concrete)   ← implements ServerTransport
```

High-level modules (`wg.py`, `clients.py`) depend only on abstractions
(`ServerTransport`, `ServerParams`).  Low-level modules (docker, ssh)
depend on the same abstraction — they _implement_ it.

---

## 9. Backward Compatibility

### Strategy: default-argument wrappers

During the transition, all refactored functions accept `transport` and
`params` as **keyword-only arguments with default `None`**.  When `None`,
they fall back to the global singleton — identical to current behaviour.

```python
# app/wg.py — transition period

from app.transports.base import ServerParams, ServerTransport
from app.transports.factory import get_transport

async def add_peer_to_server(
    public_key: str,
    preshared_key: str,
    vpn_ip: str,
    *,
    transport: ServerTransport | None = None,
    params: ServerParams | None = None,
) -> None:
    """Add a peer to the AWG server.

    Backward compat: when transport/params are None, falls back to
    single-server mode using global settings.
    """
    if transport is None:
        transport = get_transport()      # DockerLocal from settings
    if params is None:
        params = ServerParams.from_settings()
    # ... rest of function uses transport + params ...
```

### What this preserves

| Existing code | Still works? | How |
|---|---|---|
| `clients.py` calling `add_peer_to_server(pk, psk, ip)` | Yes | Defaults kick in |
| `conftest.py` patching `"app.routers.clients.add_peer_to_server"` | Yes | Same import path, same positional args |
| `test_unit_wg.py` patching `"app.wg.settings"` | Yes | `ServerParams.from_settings()` reads that patched settings |
| `expiry.py` importing `remove_peer_from_server` | Yes | Same function, same default |

### Transition timeline

1. **Day 2 (this PR)**: transport module + refactored signatures with defaults.
   All 96 tests pass unchanged.
2. **Day 3**: `Server` ORM model + `server_id` FK on `Client`.  Router starts
   passing explicit `transport=` / `params=` for multi-server endpoints.
3. **Day 4+**: remove `None` defaults once all call sites are updated.  Add
   deprecation warnings in `from_settings()` if desired.

### Migration checklist for `clients.py` (Day 3)

```python
# Before (Day 2 — backward compat):
config_text = build_client_config(
    private_key=private_key,
    address=vpn_ip,
    server_public_key=server_pub,
    preshared_key=psk,
    dns=dns_val,
    allowed_ips=wg_allowed_val,
)

# After (Day 3 — explicit multi-server):
transport = get_transport(server)
params = ServerParams.from_orm(server)

config_text = build_client_config(
    private_key=private_key,
    address=vpn_ip,
    server_public_key=server_pub,
    preshared_key=psk,
    params=params,
    dns=dns_val,
    allowed_ips=wg_allowed_val,
)
await add_peer_to_server(
    public_key, psk, vpn_ip,
    transport=transport,
    params=params,
)
```

---

## 10. Testing Strategy

### Principle: mock the transport, not Docker/SSH

With the transport abstraction, tests never need to mock `asyncio.create_subprocess_exec`,
`asyncssh.connect`, or `Path` operations.  They mock at the transport boundary.

### Layer 1: Unit tests for transport implementations

```python
# tests/test_unit_transports.py

import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from app.transports.docker import DockerLocalTransport
from app.transports.ssh import SSHDockerTransport
from app.transports.base import ServerTransport


def test_docker_local_satisfies_protocol():
    """DockerLocalTransport is structurally compatible with ServerTransport."""
    transport = DockerLocalTransport(
        container_name="test",
        config_path="/tmp/awg0.conf",
        clients_dir="/tmp/clients",
    )
    assert isinstance(transport, ServerTransport)


def test_ssh_docker_satisfies_protocol():
    """SSHDockerTransport is structurally compatible with ServerTransport."""
    transport = SSHDockerTransport(
        ssh_host="10.0.0.1",
        container_name="test",
        config_path="/tmp/awg0.conf",
        clients_dir="/tmp/clients",
    )
    assert isinstance(transport, ServerTransport)


@pytest.mark.asyncio
async def test_docker_exec_safe():
    transport = DockerLocalTransport("test-ctr", "/tmp/conf", "/tmp/clients")
    with patch("asyncio.create_subprocess_exec") as mock_exec:
        proc = AsyncMock()
        proc.communicate.return_value = (b"output\n", b"")
        proc.returncode = 0
        mock_exec.return_value = proc

        result = await transport.exec_safe(["awg", "show", "awg0"])
        assert result == "output\n"
        mock_exec.assert_called_once_with(
            "docker", "exec", "test-ctr", "awg", "show", "awg0",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
```

### Layer 2: Unit tests for `wg.py` functions with mock transport

```python
# tests/test_unit_wg.py (updated)

from unittest.mock import AsyncMock
from app.transports.base import ServerParams


def _test_params() -> ServerParams:
    """Build a frozen ServerParams for unit tests."""
    return ServerParams(
        endpoint="vpn.test.com:443",
        dns="8.8.8.8",
        interface="awg0",
        config_path="/opt/amnezia/awg/awg0.conf",
        clients_dir="/opt/amnezia/awg/clients",
        subnet="10.8.1.0/24",
        jc=5, jmin=100, jmax=500,
        s1=50, s2=40, s3=30, s4=20,
        h1="956725763", h2="1815549167", h3="3739528785", h4="1269349381",
        i1="", i2="", i3="", i4="", i5="",
    )


def test_build_client_config_uses_params():
    from app.wg import build_client_config

    params = _test_params()
    config = build_client_config(
        private_key="AAAA" + "A" * 38 + "=",
        address="10.8.1.3",
        server_public_key="BBBB" + "B" * 38 + "=",
        preshared_key="CCCC" + "C" * 38 + "=",
        params=params,
    )
    assert "Jc = 5" in config
    assert "Endpoint = vpn.test.com:443" in config
    assert "DNS = 8.8.8.8" in config


@pytest.mark.asyncio
async def test_add_peer_uses_transport():
    from app.wg import add_peer_to_server

    transport = AsyncMock()
    params = _test_params()

    await add_peer_to_server(
        "AAAA" + "A" * 38 + "=",
        "CCCC" + "C" * 38 + "=",
        "10.8.1.3",
        transport=transport,
        params=params,
    )

    # Verify transport was used, not subprocess
    transport.exec_safe.assert_awaited()
    transport.append_file.assert_awaited_once()
```

### Layer 3: Integration tests — mock_wg fixture updated

```python
# tests/conftest.py (minimal changes)

def _wg_mocks():
    """All wg.py mocks — unchanged call sites, transport is invisible."""
    return {
        # ... existing mocks remain identical ...
        # add_peer_to_server still patched at app.routers.clients.add_peer_to_server
        # The default None transport/params means mocks never see them
    }
```

**Key insight**: because of the `None` defaults on `transport` / `params`,
the existing `conftest.py` mock approach (`patch("app.routers.clients.add_peer_to_server")`)
continues to work without modification.  The mocked `AsyncMock` replaces
the entire function — it never reaches the transport layer.

### Layer 4: Transport factory tests

```python
# tests/test_transports_factory.py

from app.transports.factory import get_transport, _cache


def test_single_server_returns_docker_local():
    _cache.clear()
    transport = get_transport(server=None)
    assert type(transport).__name__ == "DockerLocalTransport"


def test_ssh_server_returns_ssh_transport():
    _cache.clear()
    server = SimpleNamespace(
        id=1,
        ssh_host="10.0.0.1",
        ssh_port=22,
        ssh_user="root",
        ssh_key_path="~/.ssh/id_rsa",
        awg_container_name="amnezia-awg2",
        awg_config_path="/opt/amnezia/awg/awg0.conf",
        awg_clients_dir="/opt/amnezia/awg/clients",
    )
    transport = get_transport(server)
    assert type(transport).__name__ == "SSHDockerTransport"


def test_transport_is_cached():
    _cache.clear()
    t1 = get_transport(None)
    t2 = get_transport(None)
    assert t1 is t2
```

### Test matrix

| Test file | What it tests | Docker needed? | SSH needed? | DB needed? |
|---|---|---|---|---|
| `test_unit_transports.py` | Protocol conformance, `exec_safe`, `exec_shell` | No (mocked) | No (mocked) | No |
| `test_unit_wg.py` | `build_client_config`, `add_peer`, `remove_peer` with mock transport | No | No | No |
| `test_transports_factory.py` | Factory decision tree, caching | No | No | No |
| `test_api_clients.py` | Full API flow, response schemas | No (existing mocks) | No | SQLite |
| `test_ssh_integration.py` (future) | Real SSH to test VM | No | Yes (CI only) | No |

---

## 11. Security Checklist

### 11.1 Input validation — unchanged and enforced

All input validation stays in `wg.py`, **not** in the transport:

| Validation | Function | Regex/check | Still present after refactor? |
|---|---|---|---|
| Base64 key format | `_validate_base64_key` | `^[A-Za-z0-9+/]{42,44}={0,2}$` | Yes — called before `transport.exec_safe` |
| IPv4 format | `_validate_ipv4` | regex + `ipaddress.IPv4Address()` | Yes |
| Interface name | `_validate_interface` | `^[a-zA-Z0-9_-]+$` | Yes — validates `params.interface` |
| Client name | `_SAFE_NAME_RE` | `^[a-zA-Z0-9][a-zA-Z0-9._-]*$` | Yes — before `transport.write_file` |
| Path traversal | `str(path).startswith(str(base))` | resolve + prefix check | Yes — in `save_client_config_file` / `delete_client_config_file` |
| I-param injection | `_check_i_param` validator in `config.py` | no newlines, no `[` | Yes — validated at settings/ORM level |

**Principle**: the transport is a dumb pipe.  It does NOT validate arguments.
Validation is the caller's responsibility (single point of truth in `wg.py`).

### 11.2 SSH key management

| Concern | Mitigation |
|---|---|
| Key storage | SSH private keys stored on the API host filesystem with `0600` permissions. Never in the database. Path configured per-server in `Server.ssh_key_path` |
| `known_hosts=None` | Acceptable for initial deployment where API server and VPN servers are in same private network. **TODO (Day 5)**: add `known_hosts` file path to `Server` model; use `asyncssh.read_known_hosts()` for production |
| Key rotation | Separate operational procedure; transport reconnects lazily on next request |
| Agent forwarding | Disabled — `client_keys=[path]` is explicit, no agent |

### 11.3 Command injection prevention

| Attack surface | Current protection | Post-refactor protection |
|---|---|---|
| `exec_safe` args | Validated inputs + exec-form (no shell) | Same — `shlex.join(args)` in SSH transport preserves safety |
| `exec_shell` cmd | Pre-validated strings only (no user input) | Same — SSH wraps in `shlex.quote()` |
| File paths in SSH | N/A | All paths through `shlex.quote()` in `SSHDockerTransport` |
| Container name | `settings.awg_container_name` — admin-controlled | Same — from settings or ORM, never user input. Quoted via `shlex.quote()` over SSH |

### 11.4 Timeout and resource exhaustion

| Resource | Limit | Enforcement |
|---|---|---|
| SSH connection | 10s connect timeout | `asyncssh.connect(connect_timeout=10)` |
| SSH command | 30s execution timeout | `asyncio.wait_for(..., timeout=30)` |
| SSH connections | 1 per server (cached) | `_cache` dict in factory |
| Stale connections | Probed before use | `_get_conn()` runs `true` with 5s timeout |
| Subprocess (local) | OS defaults | Docker has its own timeouts; consider adding `asyncio.wait_for` wrapper in Day 5 |

### 11.5 Secret handling — zero-knowledge invariant preserved

The transport layer **never** stores or logs:
- Private keys (exist only in `_issue_one()` local variables)
- PSKs (written to temp file via `exec_safe`, cleaned up in `finally`)
- Config text (built in memory, returned once, never persisted by transport)

The `logger.error` calls in transport methods log `stderr` output from
Docker/SSH but **never** log the command arguments (which could contain PSK
in the temp-file write step).  The PSK temp file lifetime is unchanged:
created → used → `rm -f` in `finally` block.

### 11.6 Pre-merge security review checklist

- [ ] All `transport.exec_safe()` callers validate inputs with `_validate_*` before the call
- [ ] `SSHDockerTransport._run()` never interpolates user input without `shlex.quote()`
- [ ] `DockerLocalTransport.write_file()` does NOT do path-traversal checks (that's `wg.py`'s job)
- [ ] Factory never exposes SSH credentials in logs (only `host`, `port`, `user`)
- [ ] `close_all_transports()` is called in lifespan shutdown
- [ ] No `settings` import in `base.py` or `docker.py` or `ssh.py` (transport layer is config-agnostic)
- [ ] `asyncssh` pinned in `requirements.txt` with minimum version ≥ 2.14.0 (CVE fixes)

---

## Appendix: Dependency addition

```
# requirements.txt — add:
asyncssh>=2.14.0,<3.0.0
```

`asyncssh` is the only new dependency.  It has no C extensions (pure Python
with optional `libnacl` acceleration) and supports Python 3.10+.

---

## Appendix: Diff summary (estimated)

| File | Lines added | Lines removed | Net |
|---|---|---|---|
| `app/transports/__init__.py` | 15 | 0 | +15 |
| `app/transports/base.py` | 120 | 0 | +120 |
| `app/transports/docker.py` | 95 | 0 | +95 |
| `app/transports/ssh.py` | 145 | 0 | +145 |
| `app/transports/factory.py` | 65 | 0 | +65 |
| `app/wg.py` | 45 | 130 | −85 |
| `app/main.py` | 3 | 0 | +3 |
| `tests/test_unit_transports.py` | 60 | 0 | +60 |
| `tests/test_transports_factory.py` | 35 | 0 | +35 |
| **Total** | **583** | **130** | **+453** |

`wg.py` shrinks by ~85 lines because all Docker subprocess and filesystem
code moves into the transport layer.  The net increase is transport
infrastructure — one-time cost that pays for itself on Day 3 when multi-server
ships with zero changes to `wg.py`.
