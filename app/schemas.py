"""Pydantic schemas for request / response bodies.

Security: strict regex on name field to prevent path traversal and injection.
Separate response models: IssueResponse includes secrets, ReadResponse does not.
"""

from __future__ import annotations

import datetime
import re
from typing import Optional

from pydantic import BaseModel, Field, field_validator

# Strict safe pattern for client names: letters, digits, hyphens, underscores, dots
_SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")


# ── Requests ──────────────────────────────────────────────────────


class ClientIssueRequest(BaseModel):
    """Issue a new client config."""

    name: str = Field(
        ..., min_length=1, max_length=128,
        description="Unique human-readable client name (letters, digits, hyphens, underscores, dots)",
    )
    user_id: Optional[str] = Field(None, max_length=128, description="External user ID (e.g. Telegram ID)")
    request_id: Optional[str] = Field(None, max_length=128, description="Idempotency key")
    dns: Optional[str] = Field(None, description="Override DNS for client (default from settings)")
    allowed_ips: Optional[str] = Field(None, description="Client AllowedIPs override (default 0.0.0.0/0, ::/0)")
    expires_at: Optional[datetime.datetime] = Field(None, description="Optional expiry timestamp (UTC)")

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        if not _SAFE_NAME_RE.match(v):
            raise ValueError(
                "name must start with a letter/digit and contain only "
                "letters, digits, hyphens, underscores and dots"
            )
        return v


class ClientRevokeRequest(BaseModel):
    """Optionally provide a reason."""

    reason: Optional[str] = Field(None, max_length=512)


class BatchIssueRequest(BaseModel):
    """Batch-issue multiple client configs at once."""

    clients: list[ClientIssueRequest] = Field(..., min_length=1, max_length=100)


# ── Responses ─────────────────────────────────────────────────────


class ClientIssueResponse(BaseModel):
    """Returned ONLY on initial issuance — includes secret material."""

    id: int
    name: str
    user_id: Optional[str] = None
    vpn_ip: str
    public_key: str
    server_public_key: Optional[str] = None
    dns: Optional[str] = None
    endpoint: Optional[str] = None
    allowed_ips: Optional[str] = None
    status: str
    config_text: str
    vpn_link: str
    qr_svg: str
    created_at: datetime.datetime
    expires_at: Optional[datetime.datetime] = None


class ClientReadResponse(BaseModel):
    """Returned on GET — NO secret material (no config_text, no vpn_link, no QR)."""

    id: int
    name: str
    user_id: Optional[str] = None
    vpn_ip: str
    public_key: str
    server_public_key: Optional[str] = None
    dns: Optional[str] = None
    endpoint: Optional[str] = None
    allowed_ips: Optional[str] = None
    status: str
    created_at: datetime.datetime
    revoked_at: Optional[datetime.datetime] = None
    expires_at: Optional[datetime.datetime] = None


# Alias — same shape used for list and detail endpoints
ClientListItem = ClientReadResponse


class BatchIssueResponse(BaseModel):
    issued: list[ClientIssueResponse]
    errors: list[dict] = []


class HealthResponse(BaseModel):
    status: str
    container_running: bool
    active_peers: int
    free_ips: int
    version: str = "1.0.0"


class AuditLogItem(BaseModel):
    id: int
    action: str
    client_name: Optional[str] = None
    details: Optional[str] = None
    ip_address: Optional[str] = None
    created_at: datetime.datetime


class PaginatedAuditResponse(BaseModel):
    items: list[AuditLogItem]
    total: int
    page: int
    page_size: int
