"""Audit log endpoints with pagination."""

from __future__ import annotations

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from app.auth import AuthIP
from app.database import DB
from app.models import AuditLog
from app.schemas import AuditLogItem, PaginatedAuditResponse

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("", response_model=PaginatedAuditResponse)
async def list_audit(
    db: DB,
    _ip: AuthIP,
    server_id: int | None = Query(None, description="Filter by server ID"),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(50, ge=1, le=200, description="Items per page"),
):
    """Return paginated audit log entries."""
    # Count total (with optional server_id filter)
    count_q = select(func.count(AuditLog.id))
    if server_id is not None:
        count_q = count_q.where(AuditLog.server_id == server_id)
    total_result = await db.execute(count_q)
    total = total_result.scalar_one()

    # Fetch page
    q = select(AuditLog).order_by(AuditLog.created_at.desc())
    if server_id is not None:
        q = q.where(AuditLog.server_id == server_id)
    q = q.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(q)
    rows = result.scalars().all()
    # CQ-8: use model_validate directly instead of alias
    items = [AuditLogItem.model_validate(r, from_attributes=True) for r in rows]
    return PaginatedAuditResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    )
