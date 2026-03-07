"""Health-check endpoint with DB connectivity check."""

from __future__ import annotations

import ipaddress

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text

from app.auth import AuthIP
from app.database import DB
from app.logging_config import get_logger
from app.models import Client, ClientStatus, Server
from app.schemas import HealthResponse

logger = get_logger(__name__)

router = APIRouter(tags=["health"])

# ── Liveness probe (unauthenticated, for orchestrators) ──────────
ping_router = APIRouter()


@ping_router.get("/ping", include_in_schema=False)
async def ping() -> JSONResponse:
    """Lightweight liveness probe — no auth, no DB, no Docker calls."""
    return JSONResponse({"status": "ok"})


@router.get("/health", response_model=HealthResponse)
async def health(
    db: DB,
    client_ip: AuthIP,
):
    # DB health check: verify connectivity with a lightweight query
    db_ok = False
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        logger.error("database health check failed")

    # Count active clients from DB
    active_count = 0
    active_servers = 0
    free_ips = 0
    try:
        active_count = (
            await db.execute(
                select(func.count(Client.id)).where(
                    Client.status == ClientStatus.active.value
                )
            )
        ).scalar_one()

        # Count active servers
        active_servers = (
            await db.execute(
                select(func.count(Server.id)).where(Server.is_active.is_(True))
            )
        ).scalar_one()

        # Aggregate free IPs across all active servers
        servers_result = await db.execute(
            select(Server.id, Server.subnet, Server.capacity).where(
                Server.is_active.is_(True)
            )
        )
        for server_id, subnet, _capacity in servers_result.all():
            net = ipaddress.IPv4Network(subnet, strict=False)
            total_usable = net.num_addresses - 3  # -network -broadcast -gateway
            per_server_active = (
                await db.execute(
                    select(func.count(Client.id)).where(
                        Client.server_id == server_id,
                        Client.status == ClientStatus.active.value,
                    )
                )
            ).scalar_one()
            free_ips += max(total_usable - per_server_active, 0)
    except Exception:
        logger.exception("health check query failed")

    return HealthResponse(
        status="ok" if db_ok else "degraded",
        db_ok=db_ok,
        active_clients=active_count,
        active_servers=active_servers,
        free_ips=free_ips,
    )
