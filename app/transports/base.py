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
    def from_settings(cls, _settings: object | None = None) -> ServerParams:
        """Build from global singleton settings (single-server backward compat).

        An explicit *_settings* object can be passed to honour module-level
        patches in unit tests (``patch("app.wg.settings")`` etc.).
        """
        if _settings is None:
            from app.config import settings as _settings

        return cls(
            endpoint=_settings.awg_endpoint,
            dns=_settings.awg_dns,
            interface=_settings.awg_interface,
            config_path=_settings.awg_config_path,
            clients_dir=_settings.awg_clients_dir,
            subnet=_settings.awg_subnet,
            jc=_settings.awg_jc,
            jmin=_settings.awg_jmin,
            jmax=_settings.awg_jmax,
            s1=_settings.awg_s1,
            s2=_settings.awg_s2,
            s3=_settings.awg_s3,
            s4=_settings.awg_s4,
            h1=_settings.awg_h1,
            h2=_settings.awg_h2,
            h3=_settings.awg_h3,
            h4=_settings.awg_h4,
            i1=_settings.awg_i1,
            i2=_settings.awg_i2,
            i3=_settings.awg_i3,
            i4=_settings.awg_i4,
            i5=_settings.awg_i5,
        )

    @classmethod
    def from_orm(cls, server: object) -> ServerParams:
        """Build from a Server ORM model (multi-server mode, Day 3+)."""
        return cls(
            endpoint=server.awg_endpoint,
            dns=server.awg_dns,
            interface=server.awg_interface,
            config_path=server.awg_config_path,
            clients_dir=server.awg_clients_dir,
            subnet=server.awg_subnet,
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
            i1=getattr(server, "awg_i1", ""),
            i2=getattr(server, "awg_i2", ""),
            i3=getattr(server, "awg_i3", ""),
            i4=getattr(server, "awg_i4", ""),
            i5=getattr(server, "awg_i5", ""),
        )
