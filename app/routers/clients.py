"""Client provisioning endpoints: issue, revoke, list, batch-issue.

Security (Zero Knowledge):
- Private keys, PSKs, and config_text are NEVER stored in the database
- They are generated in memory, returned once on POST /issue, then discarded
- The PSK persists only in the server's awg0.conf (filesystem)
- Client .conf files are saved to disk in clients_dir/ as operational backup
- GET endpoints return only non-secret metadata
- IP allocation serialized with asyncio.Lock
- Rate limiting on write endpoints
"""

from __future__ import annotations

import datetime
import ipaddress
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import auth
from app.config import settings
from app.crypto import generate_keypair, generate_psk
from app.database import get_db
from app.models import AuditLog, Client, ClientStatus
from app.qr import config_to_qr_svg
from app.schemas import (
    BatchIssueRequest,
    BatchIssueResponse,
    ClientIssueRequest,
    ClientIssueResponse,
    ClientReadResponse,
    ClientRevokeRequest,
)
from app.vpn_link import conf_to_vpn_link
from app.wg import (
    add_peer_to_server,
    allocate_ip,
    build_client_config,
    delete_client_config_file,
    get_server_public_key,
    remove_peer_from_server,
    save_client_config_file,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/clients", tags=["clients"])

limiter = Limiter(key_func=get_remote_address)

# Advisory lock ID for IP allocation serialisation (arbitrary constant).
_ALLOC_LOCK_ID = 0xA110C10


async def _acquire_allocation_lock(db: AsyncSession) -> None:
    """Acquire a PostgreSQL advisory lock for IP allocation.

    pg_advisory_xact_lock is automatically released on COMMIT/ROLLBACK,
    so no explicit unlock is needed.  For SQLite (tests), this is a no-op
    because SQLite serialises writes at the DB level anyway.
    """
    dialect = db.bind.dialect.name if db.bind else "unknown"
    if dialect == "postgresql":
        from sqlalchemy import text
        await db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": _ALLOC_LOCK_ID})
    # For SQLite (used in tests) — no advisory locks, single-writer is fine.


# ── Helpers ───────────────────────────────────────────────────────


async def _issue_one(
    req: ClientIssueRequest,
    db: AsyncSession,
    client_ip: str,
    extra_used_ips: set[ipaddress.IPv4Address] | None = None,
) -> ClientIssueResponse:
    """Core logic to issue a single client. Used by both single and batch endpoints.

    Zero Knowledge: secrets (private_key, preshared_key, config_text) exist
    only in local variables during this call.  They are returned in the
    response but NEVER written to the database.
    """

    # Idempotency: if request_id already used, return read-only response
    # (secrets were already returned once and discarded — cannot be re-downloaded)
    if req.request_id:
        existing = await db.execute(
            select(Client).where(Client.request_id == req.request_id)
        )
        row = existing.scalar_one_or_none()
        if row:
            raise HTTPException(
                status_code=status.HTTP_200_OK,
                detail="Already issued. Config was returned once and is no longer available. "
                       "Revoke and re-issue if a new config is needed.",
            )

    # Check name uniqueness
    name_check = await db.execute(
        select(Client).where(Client.name == req.name, Client.status == ClientStatus.active)
    )
    if name_check.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Client name conflict",
        )

    # Generate keys (in memory only)
    private_key, public_key = generate_keypair()
    psk = generate_psk()

    # Allocate IP (lock is held by caller)
    vpn_ip = await allocate_ip(extra_used_ips)

    # Get server public key
    server_pub = await get_server_public_key()

    # Build config (in memory only)
    config_text = build_client_config(
        private_key=private_key,
        address=vpn_ip,
        server_public_key=server_pub,
        preshared_key=psk,
        dns=req.dns,
        allowed_ips=req.allowed_ips,
    )

    # Add peer to running server (PSK persists in awg0.conf, not our DB)
    await add_peer_to_server(public_key, psk, vpn_ip)

    # Save config file to disk (operational backup, protected by umask 077)
    await save_client_config_file(req.name, config_text)

    # Persist to DB — NO secrets stored (no private_key, no psk, no config_text)
    dns_val = req.dns or settings.awg_dns
    allowed_val = req.allowed_ips or "0.0.0.0/0, ::/0"
    client = Client(
        name=req.name,
        user_id=req.user_id,
        vpn_ip=vpn_ip,
        public_key=public_key,
        server_public_key=server_pub,
        dns=dns_val,
        endpoint=settings.awg_endpoint,
        allowed_ips=allowed_val,
        status=ClientStatus.active,
        request_id=req.request_id,
        expires_at=req.expires_at,
    )
    db.add(client)

    # Audit log
    db.add(AuditLog(
        action="issue",
        client_name=req.name,
        details=f"vpn_ip={vpn_ip} user_id={req.user_id}",
        ip_address=client_ip,
    ))

    await db.flush()  # get client.id

    # Build response with in-memory secrets (returned once, then gone)
    return ClientIssueResponse(
        id=client.id,
        name=client.name,
        user_id=client.user_id,
        vpn_ip=client.vpn_ip,
        public_key=client.public_key,
        server_public_key=server_pub,
        dns=dns_val,
        endpoint=settings.awg_endpoint,
        allowed_ips=allowed_val,
        status=client.status.value if isinstance(client.status, ClientStatus) else client.status,
        config_text=config_text,
        vpn_link=conf_to_vpn_link(config_text),
        qr_svg=config_to_qr_svg(config_text),
        created_at=client.created_at,
        expires_at=client.expires_at,
    )


def _client_to_read_response(client: Client) -> ClientReadResponse:
    """Safe response — no private key material."""
    return ClientReadResponse(
        id=client.id,
        name=client.name,
        user_id=client.user_id,
        vpn_ip=client.vpn_ip,
        public_key=client.public_key,
        server_public_key=client.server_public_key,
        dns=client.dns,
        endpoint=client.endpoint,
        allowed_ips=client.allowed_ips,
        status=client.status.value if isinstance(client.status, ClientStatus) else client.status,
        created_at=client.created_at,
        revoked_at=client.revoked_at,
        expires_at=client.expires_at,
    )


# ── Endpoints ─────────────────────────────────────────────────────


@router.post("/issue", response_model=ClientIssueResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.rate_limit_issue)
async def issue_client(
    request: Request,
    req: ClientIssueRequest,
    db: AsyncSession = Depends(get_db),
    client_ip: str = Depends(auth),
):
    """Issue a new AmneziaWG client configuration."""
    await _acquire_allocation_lock(db)
    result = await _issue_one(req, db, client_ip)
    await db.commit()
    return result


@router.post("/batch-issue", response_model=BatchIssueResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.rate_limit_batch)
async def batch_issue_clients(
    request: Request,
    req: BatchIssueRequest,
    db: AsyncSession = Depends(get_db),
    client_ip: str = Depends(auth),
):
    """Batch-issue multiple client configurations at once (up to 100)."""
    issued: list[ClientIssueResponse] = []
    errors: list[dict] = []
    extra_used: set[ipaddress.IPv4Address] = set()

    await _acquire_allocation_lock(db)
    for i, client_req in enumerate(req.clients):
        try:
            result = await _issue_one(client_req, db, client_ip, extra_used)
            issued.append(result)
            extra_used.add(ipaddress.IPv4Address(result.vpn_ip))
        except HTTPException as he:
            errors.append({"index": i, "name": client_req.name, "error": he.detail})
        except Exception:
            errors.append({"index": i, "name": client_req.name, "error": "Provisioning failed"})
            logger.exception("Batch issue error for %s", client_req.name)

    if issued:
        await db.commit()
    return BatchIssueResponse(issued=issued, errors=errors)


@router.post("/{client_id}/revoke", response_model=ClientReadResponse)
@limiter.limit(settings.rate_limit_issue)
async def revoke_client(
    request: Request,
    client_id: int,
    body: ClientRevokeRequest | None = None,
    db: AsyncSession = Depends(get_db),
    client_ip: str = Depends(auth),
):
    """Revoke an existing client (remove peer, mark as revoked)."""
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    if client.status != ClientStatus.active:
        raise HTTPException(status_code=409, detail=f"Client already {client.status.value}")

    # Remove peer from server (best-effort: don't block revocation if Docker is down)
    try:
        await remove_peer_from_server(client.public_key)
    except Exception:
        logger.exception("Failed to remove peer %s from server (continuing revocation)", client.name)

    # Delete client .conf file from disk (best-effort)
    try:
        await delete_client_config_file(client.name)
    except Exception:
        logger.exception("Failed to delete config for %s (continuing revocation)", client.name)

    client.status = ClientStatus.revoked
    client.revoked_at = datetime.datetime.now(datetime.timezone.utc)

    db.add(AuditLog(
        action="revoke",
        client_name=client.name,
        details=f"reason={body.reason if body else 'none'}",
        ip_address=client_ip,
    ))

    await db.commit()
    return _client_to_read_response(client)


@router.get("", response_model=list[ClientReadResponse])
async def list_clients(
    request: Request,
    status_filter: Optional[ClientStatus] = Query(
        None, alias="status",
        description="Filter by status: active, revoked, expired",
    ),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(50, ge=1, le=200, description="Items per page"),
    db: AsyncSession = Depends(get_db),
    _ip: str = Depends(auth),
):
    """List all clients, optionally filtered by status. Paginated."""
    q = select(Client).order_by(Client.created_at.desc())
    if status_filter:
        q = q.where(Client.status == status_filter)
    q = q.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(q)
    return [_client_to_read_response(c) for c in result.scalars().all()]


@router.get("/{client_id}", response_model=ClientReadResponse)
async def get_client(
    request: Request,
    client_id: int,
    db: AsyncSession = Depends(get_db),
    _ip: str = Depends(auth),
):
    """Get a specific client's details (NO secret material — only metadata)."""
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    return _client_to_read_response(client)
