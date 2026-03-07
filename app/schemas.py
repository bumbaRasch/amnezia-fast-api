"""Pydantic schemas for request / response bodies.

Security: strict regex on name field to prevent path traversal and injection.
Separate response models: IssueResponse includes secrets, ReadResponse does not.
"""

from __future__ import annotations

import datetime
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Strict safe pattern for client names: letters, digits, hyphens, underscores, dots
_SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")


# ── Requests ──────────────────────────────────────────────────────


class ClientIssueRequest(BaseModel):
    """Issue a new client config."""

    name: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Unique human-readable client name (letters, digits, hyphens, underscores, dots)",
    )
    user_id: str | None = Field(
        None, max_length=128, description="External user ID (e.g. Telegram ID)"
    )
    request_id: str | None = Field(None, max_length=128, description="Idempotency key")
    dns: str | None = Field(
        None, description="Override DNS for client (default from settings)"
    )
    wg_allowed_ips: str | None = Field(
        None,
        description="Client WireGuard AllowedIPs override (default 0.0.0.0/0, ::/0)",
    )
    expires_at: datetime.datetime | None = Field(
        None, description="Optional expiry timestamp (UTC)"
    )
    server_id: int | None = Field(
        None,
        description="Explicit server ID for admin override. "
        "If omitted, the least-loaded server is auto-selected.",
    )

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

    reason: str | None = Field(None, max_length=512)


class BatchIssueRequest(BaseModel):
    """Batch-issue multiple client configs at once."""

    clients: list[ClientIssueRequest] = Field(..., min_length=1, max_length=100)


# ── Responses ─────────────────────────────────────────────────────


class ClientIssueResponse(BaseModel):
    """Returned ONLY on initial issuance — includes secret material."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    server_id: int | None = None
    name: str
    user_id: str | None = None
    vpn_ip: str
    public_key: str
    server_public_key: str | None = None
    dns: str | None = None
    endpoint: str | None = None
    wg_allowed_ips: str | None = None
    status: str
    config_text: str
    vpn_link: str
    qr_svg: str
    created_at: datetime.datetime
    expires_at: datetime.datetime | None = None


class ClientReadResponse(BaseModel):
    """Returned on GET — NO secret material (no config_text, no vpn_link, no QR)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    server_id: int | None = None
    name: str
    user_id: str | None = None
    vpn_ip: str
    public_key: str
    server_public_key: str | None = None
    dns: str | None = None
    endpoint: str | None = None
    wg_allowed_ips: str | None = None
    status: str
    created_at: datetime.datetime
    deactivated_at: datetime.datetime | None = None
    expires_at: datetime.datetime | None = None


# ARCH-2: paginated response with total count
class PaginatedClientsResponse(BaseModel):
    items: list[ClientReadResponse]
    total: int
    page: int
    page_size: int


class BatchIssueResponse(BaseModel):
    issued: list[ClientIssueResponse]
    errors: list[dict] = []


class HealthResponse(BaseModel):
    status: str
    db_ok: bool
    active_clients: int = 0
    active_servers: int = 0
    free_ips: int = 0
    version: str = "1.0.0"


class AuditLogItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    action: str
    client_name: str | None = None
    server_id: int | None = None
    details: str | None = None
    ip_address: str | None = None
    created_at: datetime.datetime


class PaginatedAuditResponse(BaseModel):
    items: list[AuditLogItem]
    total: int
    page: int
    page_size: int
