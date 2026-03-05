"""Health-check endpoint with DB connectivity check."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import require_auth
from app.database import get_db
from app.logging_config import get_logger
from app.schemas import HealthResponse
from app.wg import count_active_peers, count_free_ips, is_container_running

logger = get_logger(__name__)

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health(
    db: AsyncSession = Depends(get_db),
    client_ip: str = Depends(require_auth),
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
