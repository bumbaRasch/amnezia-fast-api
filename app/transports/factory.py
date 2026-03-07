"""Transport factory — caches transports by server id."""

from __future__ import annotations

from app.logging_config import get_logger
from app.transports.base import ServerTransport
from app.transports.docker import DockerLocalTransport

logger = get_logger(__name__)

# Cache: server_id (None = default local) → transport instance
_cache: dict[int | None, ServerTransport] = {}


def get_transport(server: object | None = None) -> ServerTransport:
    """Return a cached transport for the given server (or the default local one).

    For *None* (single-server / backward-compat mode), a
    :class:`DockerLocalTransport` is created using the global
    ``settings.awg_container_name``.

    For a Server ORM object (multi-server, Day 3+), the transport type is
    determined by the presence of ``ssh_host`` on the model.
    """
    if server is None:
        if None not in _cache:
            from app.config import settings

            _cache[None] = DockerLocalTransport(settings.awg_container_name)
        return _cache[None]

    server_id: int = server.id
    if server_id not in _cache:
        ssh_host = getattr(server, "ssh_host", None)
        if ssh_host:
            from app.transports.ssh import SSHDockerTransport

            container = getattr(server, "awg_container_name", "amnezia-awg2")
            _cache[server_id] = SSHDockerTransport(
                ssh_host=ssh_host,
                container_name=container,
                ssh_port=getattr(server, "ssh_port", 22),
                ssh_username=getattr(server, "ssh_username", None),
                ssh_key_path=getattr(server, "ssh_key_path", None),
            )
        else:
            container = getattr(server, "awg_container_name", "amnezia-awg2")
            _cache[server_id] = DockerLocalTransport(container)

    return _cache[server_id]


async def close_all_transports() -> None:
    """Close all cached transports (call during app shutdown)."""
    for key, transport in list(_cache.items()):
        close = getattr(transport, "close", None)
        if close is not None:
            try:
                await close()
            except Exception:
                logger.warning("failed to close transport", server_id=key)
    _cache.clear()
    logger.info("all transports closed")
