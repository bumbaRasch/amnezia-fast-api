"""Health-check endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.auth import auth
from app.schemas import HealthResponse
from app.wg import count_active_peers, count_free_ips, is_container_running

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health(client_ip: str = Depends(auth)):
    container = await is_container_running()
    peers = await count_active_peers() if container else 0
    free = await count_free_ips()
    return HealthResponse(
        status="ok" if container else "degraded",
        container_running=container,
        active_peers=peers,
        free_ips=free,
    )
