"""Health-check endpoint with DB connectivity check."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.auth import AuthIP
from app.database import DB
from app.logging_config import get_logger
from app.schemas import HealthResponse
from app.wg import count_active_peers, count_free_ips, is_container_running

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
    container = await is_container_running()
    peers = await count_active_peers() if container else 0
    free = await count_free_ips()

    # DB health check: verify connectivity with a lightweight query
    db_ok = False
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        logger.error("database health check failed")

    return HealthResponse(
        status="ok" if (container and db_ok) else "degraded",
        container_running=container,
        active_peers=peers,
        free_ips=free,
        db_ok=db_ok,
    )
