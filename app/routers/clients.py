"""Client provisioning endpoints: issue, revoke, list, batch-issue.

Security (Zero Knowledge):
- Private keys, PSKs, and config_text are NEVER stored in the database
- They are generated in memory, returned once on POST /issue, then discarded
- The PSK persists only in the server's awg0.conf (filesystem)
- Client .conf files are saved to disk in clients_dir/ as operational backup
- GET endpoints return only non-secret metadata
- IP allocation serialised via pg_advisory_xact_lock (multi-worker safe)
- Rate limiting on write endpoints
"""

from __future__ import annotations

import datetime
import ipaddress

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import require_auth, AuthIP
from app.config import settings
from app.crypto import generate_keypair, generate_psk
from app.database import get_db, DB
from app.logging_config import get_logger
from app.metrics import CLIENTS_ISSUED, CLIENTS_REVOKED
from app.models import AuditLog, Client, ClientStatus
from app.qr import config_to_qr_svg
from app.schemas import (
    BatchIssueRequest,
    BatchIssueResponse,
    ClientIssueRequest,
    ClientIssueResponse,
    ClientReadResponse,
    ClientRevokeRequest,
    PaginatedClientsResponse,
)
from app.rate_limit import require_batch_limit, require_issue_limit
from app.vpn_link import conf_to_vpn_link
from app.wg import (
    add_peer_to_server,
    build_client_config,
    delete_client_config_file,
    get_server_public_key,
    remove_peer_from_server,
    save_client_config_file,
)

logger = get_logger(__name__)
router = APIRouter(prefix="/clients", tags=["clients"])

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

        await db.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": _ALLOC_LOCK_ID}
        )
    # For SQLite (used in tests) — no advisory locks, single-writer is fine.


# ── ARCH-3: IP allocation from DB ────────────────────────────────


async def _allocate_ip_from_db(
    db: AsyncSession,
    extra_used: set[ipaddress.IPv4Address] | None = None,
) -> str:
    """Allocate the next free IP from the subnet using the DB as source of truth.

    ARCH-3: Replaces file-based allocation — queries active client IPs
    from the database instead of parsing the config file.
    """
    result = await db.execute(
        select(Client.vpn_ip).where(Client.status == ClientStatus.active.value)
    )
    used: set[ipaddress.IPv4Address] = {
        ipaddress.IPv4Address(row[0]) for row in result.all()
    }
    if extra_used:
        used |= extra_used

    net = ipaddress.IPv4Network(settings.awg_subnet, strict=False)
    # First host (.1) is reserved for the server gateway — never allocate it
    gateway = next(net.hosts())
    used.add(gateway)

    for host in sorted(net.hosts()):
        if host not in used:
            return str(host)
    raise RuntimeError("IP address pool exhausted")


# ── Helpers ───────────────────────────────────────────────────────


async def _issue_one(
    req: ClientIssueRequest,
    db: AsyncSession,
    client_ip: str,
    extra_used_ips: set[ipaddress.IPv4Address] | None = None,
) -> ClientIssueResponse | None:
    """Core logic to issue a single client.

    Returns None when the request is idempotent (already issued).
    Zero Knowledge: secrets (private_key, preshared_key, config_text) exist
    only in local variables during this call.
    """

    # ARCH-1: Idempotency check — return None to signal "already issued"
    if req.request_id:
        existing = await db.execute(
            select(Client).where(Client.request_id == req.request_id)
        )
        if existing.scalar_one_or_none():
            return None

    # Check name uniqueness among active clients
    name_check = await db.execute(
        select(Client).where(
            Client.name == req.name, Client.status == ClientStatus.active.value
        )
    )
    if name_check.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Client name conflict",
        )

    # Enforce per-user client limit
    if req.user_id and settings.max_clients_per_user > 0:
        user_count_result = await db.execute(
            select(func.count(Client.id)).where(
                Client.user_id == req.user_id,
                Client.status == ClientStatus.active.value,
            )
        )
        user_count = user_count_result.scalar_one()
        if user_count >= settings.max_clients_per_user:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"User has reached the maximum of {settings.max_clients_per_user} active clients",
            )

    # Generate keys (in memory only)
    private_key, public_key = generate_keypair()
    psk = generate_psk()

    # ARCH-3: Allocate IP from DB (not from config file)
    vpn_ip = await _allocate_ip_from_db(db, extra_used_ips)

    # Get server public key
    server_pub = await get_server_public_key()

    # Build config (in memory only)
    dns_val = req.dns or settings.awg_dns
    wg_allowed_val = req.wg_allowed_ips or "0.0.0.0/0, ::/0"

    config_text = build_client_config(
        private_key=private_key,
        address=vpn_ip,
        server_public_key=server_pub,
        preshared_key=psk,
        dns=dns_val,
        allowed_ips=wg_allowed_val,
    )

    # Add peer to running server (PSK persists in awg0.conf, not our DB)
    await add_peer_to_server(public_key, psk, vpn_ip)

    # Save config file to disk (operational backup, protected by umask 077)
    await save_client_config_file(req.name, config_text)

    # Persist to DB — NO secrets stored (no private_key, no psk, no config_text)
    client = Client(
        name=req.name,
        user_id=req.user_id,
        vpn_ip=vpn_ip,
        public_key=public_key,
        server_public_key=server_pub,
        dns=dns_val,
        endpoint=settings.awg_endpoint,
        wg_allowed_ips=wg_allowed_val,
        status=ClientStatus.active.value,
        request_id=req.request_id,
        expires_at=req.expires_at,
    )
    db.add(client)
    try:
        await db.flush()  # get client.id — needed for audit FK
    except IntegrityError as exc:
        await db.rollback()
        logger.warning("issue_integrity_error", name=req.name, error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Client name conflict",
        ) from exc

    # Audit log (DB-5: include FK)
    db.add(
        AuditLog(
            action="issue",
            client_name=req.name,
            client_id=client.id,
            details=f"vpn_ip={vpn_ip} user_id={req.user_id}",
            ip_address=client_ip,
        )
    )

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
        wg_allowed_ips=wg_allowed_val,
        status=client.status,
        config_text=config_text,
        vpn_link=conf_to_vpn_link(config_text),
        qr_svg=config_to_qr_svg(config_text),
        created_at=client.created_at,
        expires_at=client.expires_at,
    )


def _client_to_read_response(client: Client) -> ClientReadResponse:
    """Safe response — no private key material. Uses from_attributes for ORM mapping."""
    return ClientReadResponse.model_validate(client, from_attributes=True)


# ── Endpoints ─────────────────────────────────────────────────────


@router.post(
    "/issue",
    response_model=ClientIssueResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_issue_limit)],
)
async def issue_client(
    request: Request,
    req: ClientIssueRequest,
    db: DB,
    client_ip: AuthIP,
):
    """Issue a new AmneziaWG client configuration."""
    await _acquire_allocation_lock(db)
    result = await _issue_one(req, db, client_ip)
    if result is None:
        # ARCH-1: idempotent hit — return proper JSON (not HTTPException)
        await db.commit()
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "detail": "Already issued. Config was returned once and is no longer available. "
                "Revoke and re-issue if a new config is needed.",
            },
            headers={"X-Idempotent": "true"},
        )
    await db.commit()
    CLIENTS_ISSUED.inc()
    return result


@router.post(
    "/batch-issue",
    response_model=BatchIssueResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_batch_limit)],
)
async def batch_issue_clients(
    request: Request,
    req: BatchIssueRequest,
    db: DB,
    client_ip: AuthIP,
):
    """Batch-issue multiple client configurations at once (up to 100)."""
    issued: list[ClientIssueResponse] = []
    errors: list[dict] = []
    extra_used: set[ipaddress.IPv4Address] = set()

    await _acquire_allocation_lock(db)
    for i, client_req in enumerate(req.clients):
        try:
            result = await _issue_one(client_req, db, client_ip, extra_used)
            if result is None:
                errors.append(
                    {
                        "index": i,
                        "name": client_req.name,
                        "error": "Already issued (idempotent duplicate)",
                    }
                )
                continue
            issued.append(result)
            extra_used.add(ipaddress.IPv4Address(result.vpn_ip))
        except HTTPException as he:
            errors.append({"index": i, "name": client_req.name, "error": he.detail})
        except Exception:
            errors.append(
                {"index": i, "name": client_req.name, "error": "Provisioning failed"}
            )
            logger.exception("batch issue error", client_name=client_req.name)

    if issued:
        try:
            await db.commit()
        except Exception:
            logger.exception("batch commit failed — rolling back AWG peers")
            # Best-effort cleanup: remove peers that were added to AWG runtime
            for resp in issued:
                try:
                    await remove_peer_from_server(resp.public_key)
                except Exception:
                    logger.warning(
                        "failed to rollback peer from AWG",
                        public_key=resp.public_key[:8],
                    )
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Batch commit failed — changes rolled back",
            )
        CLIENTS_ISSUED.inc(len(issued))
    return BatchIssueResponse(issued=issued, errors=errors)


@router.post(
    "/{client_id}/revoke",
    response_model=ClientReadResponse,
    dependencies=[Depends(require_issue_limit)],
)
async def revoke_client(
    request: Request,
    client_id: int,
    body: ClientRevokeRequest | None = None,
    db: DB = None,
    client_ip: AuthIP = None,
):
    """Revoke an existing client (remove peer, mark as revoked).

    Uses SELECT ... FOR UPDATE to prevent concurrent double-revoke on PostgreSQL.
    On SQLite (tests) this is a no-op — SQLite serialises writes at the DB level.
    """
    result = await db.execute(
        select(Client).where(Client.id == client_id).with_for_update()
    )
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    if client.status != ClientStatus.active.value:
        raise HTTPException(status_code=409, detail=f"Client already {client.status}")

    # Remove peer from server (best-effort: don't block revocation if Docker is down)
    try:
        await remove_peer_from_server(client.public_key)
    except Exception:
        logger.exception("failed to remove peer from server", client_name=client.name)

    # Delete client .conf file from disk (best-effort)
    try:
        await delete_client_config_file(client.name)
    except Exception:
        logger.exception("failed to delete config", client_name=client.name)

    client.status = ClientStatus.revoked.value
    # CQ-5: deactivated_at covers both manual revoke and auto-expire
    client.deactivated_at = datetime.datetime.now(datetime.timezone.utc)

    db.add(
        AuditLog(
            action="revoke",
            client_name=client.name,
            client_id=client.id,
            details=f"reason={body.reason if body else 'none'}",
            ip_address=client_ip,
        )
    )

    await db.commit()
    CLIENTS_REVOKED.inc()
    return _client_to_read_response(client)


@router.get("", response_model=PaginatedClientsResponse)
async def list_clients(
    request: Request,
    db: DB,
    _ip: AuthIP,
    status_filter: ClientStatus | None = Query(
        None,
        alias="status",
        description="Filter by status: active, revoked, expired",
    ),
    user_id: str | None = Query(None, description="Filter by external user ID (e.g. Telegram ID)"),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(50, ge=1, le=200, description="Items per page"),
):
    """List all clients, optionally filtered by status. ARCH-2: Paginated with total."""
    # Count total
    count_q = select(func.count(Client.id))
    if status_filter:
        count_q = count_q.where(Client.status == status_filter.value)
    if user_id:
        count_q = count_q.where(Client.user_id == user_id)
    total = (await db.execute(count_q)).scalar_one()

    # Fetch page
    q = select(Client).order_by(Client.created_at.desc())
    if status_filter:
        q = q.where(Client.status == status_filter.value)
    if user_id:
        q = q.where(Client.user_id == user_id)
    q = q.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(q)

    return PaginatedClientsResponse(
        items=[_client_to_read_response(c) for c in result.scalars().all()],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{client_id}", response_model=ClientReadResponse)
async def get_client(
    request: Request,
    client_id: int,
    db: DB,
    _ip: AuthIP,
):
    """Get a specific client's details (NO secret material — only metadata)."""
    result = await db.execute(select(Client).where(Client.id == client_id))
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    return _client_to_read_response(client)
