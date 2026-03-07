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
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(50, ge=1, le=200, description="Items per page"),
):
    """Return paginated audit log entries."""
    # Count total
    total_result = await db.execute(select(func.count(AuditLog.id)))
    total = total_result.scalar_one()

    # Fetch page
    result = await db.execute(
        select(AuditLog)
        .order_by(AuditLog.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = result.scalars().all()
    # CQ-8: use model_validate directly instead of alias
    items = [AuditLogItem.model_validate(r, from_attributes=True) for r in rows]
    return PaginatedAuditResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    )
