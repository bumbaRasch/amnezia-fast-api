"""Server management CRUD endpoints.

Allows creating, listing, updating, and soft-deleting AWG server entries.
Also provides sync (fetch public key, count peers) and health check actions.
"""

from __future__ import annotations

import datetime
import ipaddress

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.auth import AuthIP
from app.database import DB
from app.logging_config import get_logger
from app.metrics import (
    SERVER_ACTIVE_PEERS,
    SERVER_FREE_IPS,
    SERVER_HEALTH_STATUS,
    SERVERS_CREATED,
    SERVERS_DELETED,
    clear_server_metrics,
)
from app.models import AuditLog, Client, ClientStatus, Server, ServerStatus
from app.schemas import (
    PaginatedServersResponse,
    ServerCreate,
    ServerHealthResponse,
    ServerRead,
    ServerSyncResponse,
    ServerUpdate,
)

logger = get_logger(__name__)
router = APIRouter(prefix="/servers", tags=["servers"])


# ── Helpers ───────────────────────────────────────────────────────


def _server_to_read(server: Server) -> ServerRead:
    """ORM → Pydantic (never includes ssh_key_path)."""
    return ServerRead.model_validate(server, from_attributes=True)


async def _get_server_or_404(db: DB, server_id: int) -> Server:
    """Fetch a server by ID or raise 404."""
    result = await db.execute(select(Server).where(Server.id == server_id))
    server = result.scalar_one_or_none()
    if server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Server {server_id} not found",
        )
    return server


async def _count_active_clients(db: DB, server_id: int) -> int:
    """Count active clients on a specific server."""
    result = await db.execute(
        select(func.count(Client.id)).where(
            Client.server_id == server_id,
            Client.status == ClientStatus.active.value,
        )
    )
    return result.scalar_one()


# ── POST /api/v1/servers — Create server ─────────────────────────


@router.post(
    "",
    response_model=ServerRead,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new AWG server",
    description=(
        "Register a new AmneziaWG server. Validates field formats but does NOT "
        "test SSH connectivity synchronously (use POST /sync for that). "
        "The server starts in 'active' status and is immediately eligible "
        "for client provisioning."
    ),
    responses={
        201: {"description": "Server registered successfully"},
        409: {"description": "Server name already exists"},
        422: {"description": "Validation error"},
    },
)
async def create_server(
    request: Request,
    body: ServerCreate,
    db: DB,
    client_ip: AuthIP,
) -> ServerRead:
    """Create a new AWG server entry."""
    server = Server(
        **body.model_dump(),
        status=ServerStatus.active.value,
        is_active=True,
    )
    db.add(server)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        logger.warning(
            "server creation integrity error", name=body.name, error=str(exc)
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Server name '{body.name}' already exists",
        ) from exc

    # Audit log
    db.add(
        AuditLog(
            action="server_create",
            client_name=None,
            server_id=server.id,
            details=(
                f"name={server.name} endpoint={server.awg_endpoint} "
                f"subnet={server.subnet}"
            ),
            ip_address=client_ip,
        )
    )

    await db.commit()
    await db.refresh(server)
    SERVERS_CREATED.inc()
    logger.info(
        "server created",
        server_id=server.id,
        server_name=server.name,
        endpoint=server.awg_endpoint,
    )
    return _server_to_read(server)


# ── GET /api/v1/servers — List servers (paginated) ───────────────


@router.get(
    "",
    response_model=PaginatedServersResponse,
    summary="List all registered servers",
    description="Paginated list of all AWG servers. Supports filtering by active status.",
)
async def list_servers(
    request: Request,
    db: DB,
    _ip: AuthIP,
    is_active: bool | None = Query(None, description="Filter by active status"),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(50, ge=1, le=200, description="Items per page"),
) -> PaginatedServersResponse:
    """List all servers with optional filtering."""
    # Count total
    count_q = select(func.count(Server.id))
    if is_active is not None:
        count_q = count_q.where(Server.is_active == is_active)
    total = (await db.execute(count_q)).scalar_one()

    # Fetch page
    q = select(Server).order_by(Server.created_at.desc())
    if is_active is not None:
        q = q.where(Server.is_active == is_active)
    q = q.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(q)

    return PaginatedServersResponse(
        items=[_server_to_read(s) for s in result.scalars().all()],
        total=total,
        page=page,
        page_size=page_size,
    )


# ── GET /api/v1/servers/{server_id} — Get single server ─────────


@router.get(
    "/{server_id}",
    response_model=ServerRead,
    summary="Get server details",
    description="Retrieve a single server by ID. Never includes ssh_key_path.",
)
async def get_server(
    request: Request,
    server_id: int,
    db: DB,
    _ip: AuthIP,
) -> ServerRead:
    """Get a single server's details (NO ssh_key_path — security)."""
    server = await _get_server_or_404(db, server_id)
    return _server_to_read(server)


# ── PATCH /api/v1/servers/{server_id} — Partial update ───────────


@router.patch(
    "/{server_id}",
    response_model=ServerRead,
    summary="Partially update a server",
    description=(
        "Update one or more fields on an existing server. "
        "Only provided fields are changed (PATCH semantics). "
        "Changing subnet on a server with active clients is rejected."
    ),
)
async def update_server(
    request: Request,
    server_id: int,
    body: ServerUpdate,
    db: DB,
    client_ip: AuthIP,
) -> ServerRead:
    """Partial update of a server's configuration."""
    server = await _get_server_or_404(db, server_id)

    update_data = body.model_dump(exclude_unset=True)
    if not update_data:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No fields to update",
        )

    # Guard: don't allow subnet change if server has active clients
    if "subnet" in update_data and update_data["subnet"] != server.subnet:
        active_count = await _count_active_clients(db, server.id)
        if active_count > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Cannot change subnet: server has {active_count} active "
                    "clients. Revoke or migrate them first."
                ),
            )

    # Guard: cross-field validation when only one of Jmin/Jmax is updated
    new_jmax = update_data.get("awg_jmax", server.awg_jmax)
    new_jmin = update_data.get("awg_jmin", server.awg_jmin)
    if new_jmax <= new_jmin:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"awg_jmax ({new_jmax}) must be > awg_jmin ({new_jmin})",
        )

    new_s1 = update_data.get("awg_s1", server.awg_s1)
    new_s2 = update_data.get("awg_s2", server.awg_s2)
    if new_s1 + 56 == new_s2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"S1 ({new_s1}) + 56 == S2 ({new_s2}): packet size collision",
        )

    # Apply updates
    for key, value in update_data.items():
        setattr(server, key, value)

    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        logger.warning(
            "server update integrity error", server_id=server_id, error=str(exc)
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Server name conflict",
        ) from exc

    # Audit log
    changed_fields = ", ".join(sorted(update_data.keys()))
    db.add(
        AuditLog(
            action="server_update",
            server_id=server.id,
            details=f"updated fields: {changed_fields}",
            ip_address=client_ip,
        )
    )

    await db.commit()
    await db.refresh(server)
    logger.info(
        "server updated",
        server_id=server.id,
        server_name=server.name,
        changed_fields=changed_fields,
    )
    return _server_to_read(server)


# ── DELETE /api/v1/servers/{server_id} — Soft-delete ─────────────


@router.delete(
    "/{server_id}",
    response_model=ServerRead,
    summary="Soft-delete (decommission) a server",
    description=(
        "Mark a server as decommissioned. Rejected if the server still has "
        "active clients — revoke or migrate them first. "
        "The server row is NOT physically deleted."
    ),
)
async def delete_server(
    request: Request,
    server_id: int,
    db: DB,
    client_ip: AuthIP,
) -> ServerRead | JSONResponse:
    """Soft-delete a server (only if no active clients)."""
    server = await _get_server_or_404(db, server_id)

    if server.status == ServerStatus.decommissioned.value:
        # Idempotent: already decommissioned — return 200
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"detail": "Server already decommissioned"},
            headers={"X-Idempotent": "true"},
        )

    # Guard: reject if active clients exist
    active_count = await _count_active_clients(db, server.id)
    if active_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot decommission server: {active_count} active clients "
                "remain. Revoke or migrate them first."
            ),
        )

    server.status = ServerStatus.decommissioned.value
    server.is_active = False

    db.add(
        AuditLog(
            action="server_decommission",
            server_id=server.id,
            details=f"name={server.name}",
            ip_address=client_ip,
        )
    )

    await db.commit()
    await db.refresh(server)
    SERVERS_DELETED.inc()
    clear_server_metrics(server.id, server.name)
    logger.info("server decommissioned", server_id=server.id, server_name=server.name)
    return _server_to_read(server)


# ── POST /api/v1/servers/{server_id}/sync — Sync server state ────


@router.post(
    "/{server_id}/sync",
    response_model=ServerSyncResponse,
    summary="Sync server state",
    description=(
        "Fetch the server's public key and count active peers via the "
        "transport layer. Updates cached_public_key and last_health_check."
    ),
)
async def sync_server(
    request: Request,
    server_id: int,
    db: DB,
    client_ip: AuthIP,
) -> ServerSyncResponse:
    """Sync server: fetch public key, count peers, update cache."""
    from app.transports.factory import get_transport

    server = await _get_server_or_404(db, server_id)

    try:
        transport = get_transport(server)

        # Fetch server public key
        pub_key_output = await transport.exec_safe(
            ["awg", "show", server.awg_interface, "public-key"]
        )
        cached_public_key = pub_key_output.strip()

        # Count active peers
        peers_output = await transport.exec_safe(
            ["awg", "show", server.awg_interface, "peers"]
        )
        active_peers = len(
            [line for line in peers_output.strip().splitlines() if line.strip()]
        )

    except Exception as exc:
        logger.error(
            "server sync failed",
            server_id=server.id,
            server_name=server.name,
            error=str(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Failed to sync server {server.name}: {exc}",
        ) from exc

    # Calculate free IPs
    net = ipaddress.IPv4Network(server.subnet, strict=False)
    total_usable = net.num_addresses - 3  # network, broadcast, gateway
    free_ips = max(total_usable - active_peers, 0)

    # Update server cache
    now = datetime.datetime.now(datetime.UTC)
    server.cached_public_key = cached_public_key
    server.last_health_check = now

    db.add(
        AuditLog(
            action="server_sync",
            server_id=server.id,
            details=(
                f"peers={active_peers} free_ips={free_ips} "
                f"pubkey={cached_public_key[:8]}..."
            ),
            ip_address=client_ip,
        )
    )

    await db.commit()

    # Update per-server metrics
    SERVER_ACTIVE_PEERS.labels(server_id=str(server.id), server_name=server.name).set(
        active_peers
    )
    SERVER_FREE_IPS.labels(server_id=str(server.id), server_name=server.name).set(
        free_ips
    )

    logger.info(
        "server synced",
        server_id=server.id,
        server_name=server.name,
        active_peers=active_peers,
        free_ips=free_ips,
        cached_public_key=cached_public_key[:8],
    )

    return ServerSyncResponse(
        server_id=server.id,
        server_name=server.name,
        cached_public_key=cached_public_key,
        active_peers=active_peers,
        free_ips=free_ips,
        synced_at=now,
    )


# ── POST /api/v1/servers/{server_id}/health — Health check ───────


@router.post(
    "/{server_id}/health",
    response_model=ServerHealthResponse,
    summary="Run health check on a server",
    description=(
        "Test SSH/Docker connectivity, verify AWG container is running, "
        "count peers, check IP pool availability."
    ),
)
async def health_check_server(
    request: Request,
    server_id: int,
    db: DB,
    client_ip: AuthIP,
) -> ServerHealthResponse:
    """Run a health check against a specific server."""
    from app.transports.factory import get_transport

    server = await _get_server_or_404(db, server_id)

    container_running = False
    active_peers = 0
    free_ips = 0
    error_msg: str | None = None
    health_status = "ok"

    try:
        transport = get_transport(server)

        # Check container is alive
        container_running = await transport.is_alive()

        if container_running:
            # Count peers
            peers_output = await transport.exec_safe(
                ["awg", "show", server.awg_interface, "peers"]
            )
            active_peers = len(
                [line for line in peers_output.strip().splitlines() if line.strip()]
            )

            # Calculate free IPs
            net = ipaddress.IPv4Network(server.subnet, strict=False)
            total_usable = net.num_addresses - 3
            free_ips = max(total_usable - active_peers, 0)
        else:
            health_status = "degraded"
            error_msg = "AWG container is not running"

    except Exception as exc:
        health_status = "unreachable"
        error_msg = f"Transport error: {exc}"
        logger.error(
            "server health check failed",
            server_id=server.id,
            server_name=server.name,
            error=str(exc),
        )

    # Update server last_health_check timestamp
    now = datetime.datetime.now(datetime.UTC)
    server.last_health_check = now
    await db.commit()

    # Update per-server Prometheus gauges
    _health_value = (
        1.0 if health_status == "ok" else (0.5 if health_status == "degraded" else 0.0)
    )
    SERVER_HEALTH_STATUS.labels(server_id=str(server.id), server_name=server.name).set(
        _health_value
    )
    SERVER_ACTIVE_PEERS.labels(server_id=str(server.id), server_name=server.name).set(
        active_peers
    )
    SERVER_FREE_IPS.labels(server_id=str(server.id), server_name=server.name).set(
        free_ips
    )

    logger.info(
        "server health check completed",
        server_id=server.id,
        server_name=server.name,
        status=health_status,
        container_running=container_running,
        active_peers=active_peers,
        free_ips=free_ips,
    )

    return ServerHealthResponse(
        server_id=server.id,
        server_name=server.name,
        status=health_status,
        is_active=server.is_active,
        container_running=container_running,
        active_peers=active_peers,
        free_ips=free_ips,
        cached_public_key=server.cached_public_key,
        last_health_check=now,
        error=error_msg,
    )
