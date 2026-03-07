"""Transport protocol and server-parameter value object."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@runtime_checkable
class ServerTransport(Protocol):
    """Minimal surface for executing commands and managing files on an AWG host."""

    async def exec_safe(self, args: list[str]) -> str: ...
    async def exec_shell(self, cmd: str) -> str: ...
    async def read_file(self, path: str) -> str: ...
    async def write_file(self, path: str, content: str) -> None: ...
    async def append_file(self, path: str, content: str) -> None: ...
    async def file_exists(self, path: str) -> bool: ...
    async def is_alive(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class ServerParams:
    """Immutable snapshot of AWG server obfuscation and network parameters."""

    endpoint: str
    dns: str
    interface: str
    config_path: str
    clients_dir: str
    subnet: str

    jc: int
    jmin: int
    jmax: int

    s1: int
    s2: int
    s3: int
    s4: int

    h1: str
    h2: str
    h3: str
    h4: str

    i1: str
    i2: str
    i3: str
    i4: str
    i5: str

    @classmethod
    def from_orm(cls, server: object) -> ServerParams:
        """Build from a Server ORM model."""
        return cls(
            endpoint=server.awg_endpoint,
            dns=server.awg_dns,
            interface=server.awg_interface,
            config_path=server.awg_config_path,
            clients_dir=server.awg_clients_dir,
            subnet=server.subnet,
            jc=server.awg_jc,
            jmin=server.awg_jmin,
            jmax=server.awg_jmax,
            s1=server.awg_s1,
            s2=server.awg_s2,
            s3=server.awg_s3,
            s4=server.awg_s4,
            h1=server.awg_h1,
            h2=server.awg_h2,
            h3=server.awg_h3,
            h4=server.awg_h4,
            i1=server.awg_i1,
            i2=server.awg_i2,
            i3=server.awg_i3,
            i4=server.awg_i4,
            i5=server.awg_i5,
        )
