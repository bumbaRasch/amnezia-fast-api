# Day 3: Server Selection Strategy & IP Allocation Refactoring

## Status: ✅ IMPLEMENTED
## Date: 2026-03-07
## Prerequisites: Day 1 (Server model + migration), Day 2 (Transport abstraction layer)

---

## Table of Contents

1. [Overview & Goals](#1-overview--goals)
2. [Server Selection Algorithm](#2-server-selection-algorithm)
3. [Per-Server IP Allocation](#3-per-server-ip-allocation)
4. [Refactored `_issue_one()` Flow](#4-refactored-_issue_one-flow)
5. [Refactored Batch Issue](#5-refactored-batch-issue)
6. [Refactored Revoke](#6-refactored-revoke)
7. [Refactored Expiry Service](#7-refactored-expiry-service)
8. [Health Endpoint Changes](#8-health-endpoint-changes)
9. [`count_free_ips()` and `count_active_peers()` Refactoring](#9-count_free_ips-and-count_active_peers-refactoring)
10. [Edge Cases & Failure Modes](#10-edge-cases--failure-modes)
11. [SOLID Analysis](#11-solid-analysis)
12. [Performance Considerations](#12-performance-considerations)
13. [Test Strategy](#13-test-strategy)
14. [Migration Checklist](#14-migration-checklist)

---

## 1. Overview & Goals

Day 3 rewires the core provisioning pipeline — server selection, IP allocation, issue, revoke, and expiry — to operate against a specific `Server` row instead of global `settings.*` singletons.

### What changes

| Component | Before (single-server) | After (multi-server) |
|---|---|---|
| Server selection | Implicit — one server from `settings` | Explicit — `_select_server(db)` with least-loaded strategy |
| IP allocation | `settings.awg_subnet` (global) | `server.subnet` (per-row) |
| Advisory lock | Single `_ALLOC_LOCK_ID` (global) | Per-server lock ID derived from `server.id` |
| `_issue_one()` | Reads `settings.awg_endpoint`, `settings.awg_jc`, etc. | Reads from `Server` ORM object |
| Config builder | `build_client_config()` with global settings | `build_client_config()` with `ServerParams` dataclass |
| Peer add/remove | `docker exec` against `settings.awg_container_name` | Transport abstraction: `get_transport(server).add_peer(...)` |
| Revoke / expire | No server context — uses global Docker settings | Loads `client.server` relationship → gets transport |
| Health / metrics | Global `count_free_ips()` / `count_active_peers()` | Per-server + aggregate |
| `Client` model | No `server_id` column | `server_id` FK → `servers.id` |

### Invariants preserved

- **Zero Knowledge**: private keys, PSKs, config_text never stored in DB — unchanged
- **Idempotency**: `request_id` check unchanged
- **No auto-commit**: all explicit `await db.commit()`
- **Status comparisons**: `ClientStatus.active.value` (string), not enum

---

## 2. Server Selection Algorithm

### 2.1 Core: `_select_server()`

Least-loaded strategy: server with the lowest `active_clients / capacity` ratio and room for at least one more client.

```python
# app/routers/clients.py (new function)

from sqlalchemy import case, func, select
from sqlalchemy.orm import selectinload

from app.models import Client, ClientStatus, Server


async def _select_server(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    explicit_server_id: int | None = None,
) -> Server:
    """Select the best server for a new client.

    Priority:
    1. Explicit server_id (admin override) — validates it exists & has capacity
    2. Sticky server — if user_id already has active clients, reuse their server
    3. Least-loaded — server with lowest active_clients/capacity ratio

    Raises HTTPException(503) if no servers are available.
    """
    # ── Case 1: Explicit admin override ──
    if explicit_server_id is not None:
        result = await db.execute(
            select(Server).where(
                Server.id == explicit_server_id,
                Server.is_active.is_(True),
            )
        )
        server = result.scalar_one_or_none()
        if server is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Server {explicit_server_id} not found or inactive",
            )
        # Verify capacity
        count = (
            await db.execute(
                select(func.count(Client.id)).where(
                    Client.server_id == server.id,
                    Client.status == ClientStatus.active.value,
                )
            )
        ).scalar_one()
        if count >= server.capacity:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Server {server.name} is at capacity ({server.capacity})",
            )
        return server

    # ── Case 2: Sticky server (same user stays on same server) ──
    if user_id:
        existing = await db.execute(
            select(Client.server_id)
            .where(
                Client.user_id == user_id,
                Client.status == ClientStatus.active.value,
                Client.server_id.isnot(None),
            )
            .limit(1)
        )
        sticky_server_id = existing.scalar_one_or_none()
        if sticky_server_id is not None:
            result = await db.execute(
                select(Server).where(
                    Server.id == sticky_server_id,
                    Server.is_active.is_(True),
                )
            )
            server = result.scalar_one_or_none()
            if server is not None:
                # Verify capacity before reusing
                count = (
                    await db.execute(
                        select(func.count(Client.id)).where(
                            Client.server_id == server.id,
                            Client.status == ClientStatus.active.value,
                        )
                    )
                ).scalar_one()
                if count < server.capacity:
                    return server
                # Sticky server at capacity — fall through to least-loaded
                logger.warning(
                    "sticky server at capacity, selecting new server",
                    user_id=user_id,
                    server_id=sticky_server_id,
                )

    # ── Case 3: Least-loaded strategy ──
    #
    # SQL equivalent:
    #   SELECT s.*, COALESCE(counts.active_count, 0) AS active_count
    #   FROM servers s
    #   LEFT JOIN (
    #       SELECT server_id, COUNT(*) AS active_count
    #       FROM clients
    #       WHERE status = 'active'
    #       GROUP BY server_id
    #   ) counts ON s.id = counts.server_id
    #   WHERE s.is_active = true
    #     AND COALESCE(counts.active_count, 0) < s.capacity
    #   ORDER BY COALESCE(counts.active_count, 0)::float / s.capacity ASC
    #   LIMIT 1
    #   FOR UPDATE OF s SKIP LOCKED
    #
    active_counts = (
        select(
            Client.server_id,
            func.count(Client.id).label("active_count"),
        )
        .where(Client.status == ClientStatus.active.value)
        .group_by(Client.server_id)
        .subquery("active_counts")
    )

    active_count_col = func.coalesce(active_counts.c.active_count, 0)

    stmt = (
        select(Server)
        .outerjoin(active_counts, Server.id == active_counts.c.server_id)
        .where(
            Server.is_active.is_(True),
            active_count_col < Server.capacity,
        )
        .order_by(
            # Cast to float for proper ratio calculation:
            # least loaded = lowest (active_count / capacity)
            (active_count_col * 1.0 / Server.capacity).asc()
        )
        .limit(1)
        # SKIP LOCKED: if another worker is selecting the same row,
        # skip it and try the next one — prevents thundering herd
        .with_for_update(skip_locked=True)
    )

    result = await db.execute(stmt)
    server = result.scalar_one_or_none()

    if server is None:
        logger.error("no available servers for new client")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No VPN servers available — all at capacity or offline",
        )

    return server
```

### 2.2 SQLite compatibility note

`FOR UPDATE SKIP LOCKED` is PostgreSQL-only. For SQLite (tests), the query must degrade. The recommended pattern:

```python
# Build the base statement without FOR UPDATE
stmt = _build_least_loaded_stmt()

# Add FOR UPDATE only on PostgreSQL
dialect = db.bind.dialect.name if db.bind else "unknown"
if dialect == "postgresql":
    stmt = stmt.with_for_update(skip_locked=True)
```

This mirrors the existing `_acquire_allocation_lock()` dialect-check pattern.

### 2.3 Request schema change

```python
# app/schemas.py — update ClientIssueRequest

class ClientIssueRequest(BaseModel):
    name: str = Field(...)
    user_id: str | None = Field(None, ...)
    request_id: str | None = Field(None, ...)
    dns: str | None = Field(None, ...)
    wg_allowed_ips: str | None = Field(None, ...)
    expires_at: datetime.datetime | None = Field(None, ...)
    # NEW: optional admin override for server placement
    server_id: int | None = Field(
        None,
        description="Explicit server ID for admin override. "
        "If omitted, the least-loaded server is auto-selected.",
    )
```

---

## 3. Per-Server IP Allocation

### 3.1 Refactored `_allocate_ip_from_db()`

Key changes:
- Accepts `server: Server` parameter instead of using `settings.awg_subnet`
- Filters active client IPs by `Client.server_id == server.id`
- Per-server advisory lock ID (allows parallel allocation across different servers)

```python
# app/routers/clients.py — replaces the existing _allocate_ip_from_db

_ALLOC_LOCK_BASE = 0xA110C10  # base for per-server advisory lock IDs


def _server_lock_id(server_id: int) -> int:
    """Derive a per-server advisory lock ID.

    Uses a simple XOR to produce unique lock IDs per server while staying
    within PostgreSQL's bigint range. Two different server_ids will
    (with overwhelming probability) produce different lock IDs.
    """
    return _ALLOC_LOCK_BASE ^ (server_id * 0x9E3779B9) & 0x7FFFFFFFFFFFFFFF


async def _acquire_allocation_lock(db: AsyncSession, server_id: int) -> None:
    """Acquire a per-server PostgreSQL advisory lock for IP allocation.

    Different servers get different lock IDs, allowing parallel allocation
    across servers while serialising within the same server's subnet.
    """
    dialect = db.bind.dialect.name if db.bind else "unknown"
    if dialect == "postgresql":
        from sqlalchemy import text

        lock_id = _server_lock_id(server_id)
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": lock_id},
        )


async def _allocate_ip_from_db(
    db: AsyncSession,
    server: Server,
    extra_used: set[ipaddress.IPv4Address] | None = None,
) -> str:
    """Allocate the next free IP from the server's subnet.

    Scoped to a specific server: only considers IPs of active clients
    on that server, and iterates hosts within server.subnet.
    """
    result = await db.execute(
        select(Client.vpn_ip).where(
            Client.server_id == server.id,
            Client.status == ClientStatus.active.value,
        )
    )
    used: set[ipaddress.IPv4Address] = {
        ipaddress.IPv4Address(row[0]) for row in result.all()
    }
    if extra_used:
        used |= extra_used

    net = ipaddress.IPv4Network(server.subnet, strict=False)
    # First host (.1) is reserved for the server gateway — never allocate it
    gateway = next(net.hosts())
    used.add(gateway)

    for host in sorted(net.hosts()):
        if host not in used:
            return str(host)

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=f"IP address pool exhausted on server {server.name}",
    )
```

### 3.2 Diff summary

| Aspect | Before | After |
|---|---|---|
| Signature | `_allocate_ip_from_db(db, extra_used)` | `_allocate_ip_from_db(db, server, extra_used)` |
| IP query filter | `Client.status == active` (global) | `+ Client.server_id == server.id` |
| Subnet source | `settings.awg_subnet` | `server.subnet` |
| Lock acquisition | `_acquire_allocation_lock(db)` (global lock) | `_acquire_allocation_lock(db, server.id)` (per-server) |
| Exhaustion error | `RuntimeError` | `HTTPException(503)` with server name |

### 3.3 Backward compatibility for legacy clients

Existing clients with `server_id=NULL` are NOT included in any server-scoped IP query. This is correct: they belong to the "legacy" single-server era. The migration (see §10) will backfill `server_id` for these rows.

---

## 4. Refactored `_issue_one()` Flow

### 4.1 New helper: `ServerParams` dataclass

Extracts AWG obfuscation parameters from the `Server` ORM object into a plain dataclass to decouple config building from the ORM layer.

```python
# app/schemas.py (or app/server_params.py — new file if preferred)

from __future__ import annotations

import dataclasses


@dataclasses.dataclass(frozen=True, slots=True)
class ServerParams:
    """AWG server parameters extracted from a Server ORM object.

    Used by build_client_config() to generate client .conf files
    with server-specific obfuscation settings.
    """

    endpoint: str          # e.g. "vpn.example.com:443"
    dns: str               # e.g. "8.8.8.8"
    public_key: str        # server's WireGuard public key
    subnet: str            # e.g. "10.8.1.0/24"
    interface: str         # e.g. "awg0"
    container_name: str    # e.g. "amnezia-awg2"

    # Obfuscation params
    jc: int
    jmin: int
    jmax: int
    s1: int
    s2: int
    s3: int
    s4: int
    h1: str
    h2: str
    h3: str
    h4: str

    # CPS (client-side only)
    i1: str = ""
    i2: str = ""
    i3: str = ""
    i4: str = ""
    i5: str = ""

    @classmethod
    def from_orm(cls, server: Server) -> ServerParams:
        """Construct from a Server ORM object."""
        return cls(
            endpoint=server.awg_endpoint,
            dns=server.awg_dns,
            public_key=server.cached_public_key or "",
            subnet=server.subnet,
            interface=server.awg_interface,
            container_name=server.awg_container_name,
            jc=server.awg_jc,
            jmin=server.awg_jmin,
            jmax=server.awg_jmax,
            s1=server.awg_s1,
            s2=server.awg_s2,
            s3=server.awg_s3,
            s4=server.awg_s4,
            h1=server.awg_h1,
            h2=server.awg_h2,
            h3=server.awg_h3,
            h4=server.awg_h4,
            i1=server.awg_i1 or "",
            i2=server.awg_i2 or "",
            i3=server.awg_i3 or "",
            i4=server.awg_i4 or "",
            i5=server.awg_i5 or "",
        )
```

### 4.2 Updated `build_client_config()`

```python
# app/wg.py — updated signature

def build_client_config(
    *,
    private_key: str,
    address: str,
    server_public_key: str,
    preshared_key: str,
    dns: str | None = None,
    allowed_ips: str | None = None,
    params: ServerParams | None = None,      #  NEW
) -> str:
    """Build the full client .conf with AmneziaWG obfuscation parameters.

    If `params` is provided, uses server-specific values.
    If None, falls back to global `settings.*` for backward compatibility.
    """
    dns = dns or (params.dns if params else settings.awg_dns)
    allowed_ips = allowed_ips or "0.0.0.0/0, ::/0"
    endpoint = params.endpoint if params else settings.awg_endpoint

    jc   = params.jc   if params else settings.awg_jc
    jmin = params.jmin  if params else settings.awg_jmin
    jmax = params.jmax  if params else settings.awg_jmax
    s1   = params.s1    if params else settings.awg_s1
    s2   = params.s2    if params else settings.awg_s2
    s3   = params.s3    if params else settings.awg_s3
    s4   = params.s4    if params else settings.awg_s4
    h1   = params.h1    if params else settings.awg_h1
    h2   = params.h2    if params else settings.awg_h2
    h3   = params.h3    if params else settings.awg_h3
    h4   = params.h4    if params else settings.awg_h4

    i1 = params.i1 if params else settings.awg_i1
    i2 = params.i2 if params else settings.awg_i2
    i3 = params.i3 if params else settings.awg_i3
    i4 = params.i4 if params else settings.awg_i4
    i5 = params.i5 if params else settings.awg_i5

    config = (
        f"[Interface]\n"
        f"PrivateKey = {private_key}\n"
        f"Address = {address}/32\n"
        f"DNS = {dns}\n"
        f"Jc = {jc}\n"
        f"Jmin = {jmin}\n"
        f"Jmax = {jmax}\n"
        f"S1 = {s1}\n"
        f"S2 = {s2}\n"
        f"S3 = {s3}\n"
        f"S4 = {s4}\n"
        f"H1 = {h1}\n"
        f"H2 = {h2}\n"
        f"H3 = {h3}\n"
        f"H4 = {h4}\n"
    )
    if i1:
        config += f"I1 = {i1}\n"
        if i2:
            config += f"I2 = {i2}\n"
        if i3:
            config += f"I3 = {i3}\n"
        if i4:
            config += f"I4 = {i4}\n"
        if i5:
            config += f"I5 = {i5}\n"

    config += (
        f"\n[Peer]\n"
        f"PublicKey = {server_public_key}\n"
        f"PresharedKey = {preshared_key}\n"
        f"Endpoint = {endpoint}\n"
        f"AllowedIPs = {allowed_ips}\n"
        f"PersistentKeepalive = 25\n"
    )
    return config
```

### 4.3 Complete refactored `_issue_one()`

```python
# app/routers/clients.py — complete replacement

async def _issue_one(
    req: ClientIssueRequest,
    db: AsyncSession,
    client_ip: str,
    server: Server,                                        # NEW: required
    extra_used_ips: set[ipaddress.IPv4Address] | None = None,
) -> ClientIssueResponse | None:
    """Core logic to issue a single client on a specific server.

    Returns None when the request is idempotent (already issued).
    Zero Knowledge: secrets exist only in local variables during this call.
    """
    # ── 1. Idempotency check ──
    if req.request_id:
        existing = await db.execute(
            select(Client).where(Client.request_id == req.request_id)
        )
        if existing.scalar_one_or_none():
            return None

    # ── 2. Name uniqueness among active clients ──
    name_check = await db.execute(
        select(Client).where(
            Client.name == req.name,
            Client.status == ClientStatus.active.value,
        )
    )
    if name_check.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Client name conflict",
        )

    # ── 3. Per-user active client limit ──
    if req.user_id and settings.max_clients_per_user > 0:
        user_count = (
            await db.execute(
                select(func.count(Client.id)).where(
                    Client.user_id == req.user_id,
                    Client.status == ClientStatus.active.value,
                )
            )
        ).scalar_one()
        if user_count >= settings.max_clients_per_user:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"User has reached the maximum of "
                f"{settings.max_clients_per_user} active clients",
            )

    # ── 4. Generate keys (in memory only — zero knowledge) ──
    private_key, public_key = generate_keypair()
    psk = generate_psk()

    # ── 5. Allocate IP from server's subnet ──
    vpn_ip = await _allocate_ip_from_db(db, server, extra_used_ips)

    # ── 6. Get server parameters ──
    params = ServerParams.from_orm(server)

    # ── 7. Server public key: prefer cached, else fetch via transport ──
    if server.cached_public_key:
        server_pub = server.cached_public_key
    else:
        transport = get_transport(server)
        server_pub = await transport.get_server_public_key()
        # Cache for future use (will persist on next commit)
        server.cached_public_key = server_pub

    # ── 8. Build config with server-specific params ──
    dns_val = req.dns or params.dns
    wg_allowed_val = req.wg_allowed_ips or "0.0.0.0/0, ::/0"

    config_text = build_client_config(
        private_key=private_key,
        address=vpn_ip,
        server_public_key=server_pub,
        preshared_key=psk,
        dns=dns_val,
        allowed_ips=wg_allowed_val,
        params=params,
    )

    # ── 9. Add peer to the server via transport ──
    transport = get_transport(server)
    await transport.add_peer(public_key, psk, vpn_ip)

    # ── 10. Save config file (operational backup) ──
    await save_client_config_file(req.name, config_text)

    # ── 11. Persist to DB — NO secrets stored ──
    client = Client(
        name=req.name,
        user_id=req.user_id,
        vpn_ip=vpn_ip,
        public_key=public_key,
        server_public_key=server_pub,
        dns=dns_val,
        endpoint=params.endpoint,        # from server, not global settings
        wg_allowed_ips=wg_allowed_val,
        status=ClientStatus.active.value,
        request_id=req.request_id,
        expires_at=req.expires_at,
        server_id=server.id,             # NEW: FK to servers table
    )
    db.add(client)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        logger.warning("issue_integrity_error", name=req.name, error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Client name conflict",
        ) from exc

    # ── 12. Audit log ──
    db.add(
        AuditLog(
            action="issue",
            client_name=req.name,
            client_id=client.id,
            details=f"vpn_ip={vpn_ip} user_id={req.user_id} server={server.name}",
            ip_address=client_ip,
        )
    )

    # ── 13. Return response with in-memory secrets (once only) ──
    CLIENTS_ISSUED.inc()
    return ClientIssueResponse(
        id=client.id,
        name=client.name,
        user_id=client.user_id,
        vpn_ip=client.vpn_ip,
        public_key=client.public_key,
        server_public_key=server_pub,
        dns=dns_val,
        endpoint=params.endpoint,
        wg_allowed_ips=wg_allowed_val,
        status=client.status,
        config_text=config_text,
        vpn_link=conf_to_vpn_link(config_text),
        qr_svg=config_to_qr_svg(config_text),
        created_at=client.created_at,
        expires_at=client.expires_at,
    )
```

### 4.4 Updated `issue_client` endpoint

```python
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
    # Select server (auto or explicit)
    server = await _select_server(
        db,
        user_id=req.user_id,
        explicit_server_id=req.server_id,
    )
    await _acquire_allocation_lock(db, server.id)

    result = await _issue_one(req, db, client_ip, server)
    if result is None:
        await db.commit()
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "detail": "Already issued. Config was returned once and is "
                "no longer available. Revoke and re-issue if a new config is needed.",
            },
            headers={"X-Idempotent": "true"},
        )
    await db.commit()
    return result
```

---

## 5. Refactored Batch Issue

### 5.1 Strategy: group by server, lock per server

In the single-server world, batch issue acquired one global lock. With multiple servers, we:

1. **Pre-assign** each client request to a server (via `_select_server`)
2. **Group** by `server_id`
3. **Acquire** one advisory lock per unique server (allows parallel batches to different servers)
4. **Issue** clients within each server group

```python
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
    """Batch-issue multiple client configurations (up to 100).

    Clients are assigned to servers using the least-loaded strategy.
    Advisory locks are acquired per-server for parallel safety.
    """
    issued: list[ClientIssueResponse] = []
    errors: list[dict] = []

    # ── Phase 1: Assign servers ──
    # Map: index → Server object. Errors go to the errors list.
    assigned: dict[int, Server] = {}
    for i, client_req in enumerate(req.clients):
        try:
            server = await _select_server(
                db,
                user_id=client_req.user_id,
                explicit_server_id=client_req.server_id,
            )
            assigned[i] = server
        except HTTPException as he:
            errors.append({"index": i, "name": client_req.name, "error": he.detail})

    # ── Phase 2: Group by server and acquire locks ──
    server_ids_seen: set[int] = set()
    for server in assigned.values():
        if server.id not in server_ids_seen:
            await _acquire_allocation_lock(db, server.id)
            server_ids_seen.add(server.id)

    # ── Phase 3: Issue, tracking extra_used per server ──
    extra_used_per_server: dict[int, set[ipaddress.IPv4Address]] = {}

    for i, client_req in enumerate(req.clients):
        if i not in assigned:
            continue  # already errored in phase 1
        server = assigned[i]
        extra_used = extra_used_per_server.setdefault(server.id, set())

        try:
            result = await _issue_one(client_req, db, client_ip, server, extra_used)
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

    # ── Phase 4: Commit or rollback ──
    if issued:
        try:
            await db.commit()
        except Exception:
            logger.exception("batch commit failed — rolling back AWG peers")
            for resp in issued:
                try:
                    # Need to identify which server this client was on
                    # to route the remove to the right transport.
                    # We stored it in assigned[index] — but we don't have
                    # index here. Solution: add server_id to the response
                    # or maintain a parallel map.
                    await _rollback_peer(resp, assigned, req.clients)
                except Exception:
                    logger.warning(
                        "failed to rollback peer",
                        public_key=resp.public_key[:8],
                    )
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Batch commit failed — changes rolled back",
            ) from None
    return BatchIssueResponse(issued=issued, errors=errors)
```

### 5.2 Rollback helper

```python
async def _rollback_peer(
    resp: ClientIssueResponse,
    assigned: dict[int, Server],
    req_clients: list[ClientIssueRequest],
) -> None:
    """Best-effort: remove a peer that was added but whose DB commit failed.

    Looks up the server from the assignment map by matching client name.
    """
    for i, creq in enumerate(req_clients):
        if creq.name == resp.name and i in assigned:
            transport = get_transport(assigned[i])
            await transport.remove_peer(resp.public_key)
            return
    # Fallback: can't determine server — log and skip
    logger.warning(
        "cannot determine server for rollback peer",
        public_key=resp.public_key[:8],
    )
```

---

## 6. Refactored Revoke

### 6.1 Changes

- Load `Client` with eager-loaded `server` relationship
- Use transport from `client.server` to remove peer
- Handle edge case: server deleted but client still exists

```python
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
    """Revoke an active client — remove peer from server, mark as revoked."""
    result = await db.execute(
        select(Client)
        .options(selectinload(Client.server))    # eager load server
        .where(Client.id == client_id)
        .with_for_update()
    )
    client = result.scalar_one_or_none()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    if client.status != ClientStatus.active.value:
        raise HTTPException(status_code=409, detail=f"Client already {client.status}")

    # ── Remove peer from the correct server ──
    if client.server and client.server.is_active:
        try:
            transport = get_transport(client.server)
            await transport.remove_peer(client.public_key)
        except Exception:
            logger.exception(
                "failed to remove peer from server",
                client_name=client.name,
                server_name=client.server.name,
            )
    elif client.server_id is not None:
        # Server exists but is inactive, or server was deleted (FK SET NULL)
        logger.warning(
            "cannot remove peer — server unavailable",
            client_name=client.name,
            server_id=client.server_id,
        )
    else:
        # Legacy client with no server_id — use old global path
        try:
            await remove_peer_from_server(client.public_key)
        except Exception:
            logger.exception(
                "failed to remove legacy peer from server",
                client_name=client.name,
            )

    # Delete client .conf file (best-effort)
    try:
        await delete_client_config_file(client.name)
    except Exception:
        logger.exception("failed to delete config", client_name=client.name)

    client.status = ClientStatus.revoked.value
    client.deactivated_at = datetime.datetime.now(datetime.UTC)

    db.add(
        AuditLog(
            action="revoke",
            client_name=client.name,
            client_id=client.id,
            details=f"reason={body.reason if body else 'none'} server={client.server.name if client.server else 'legacy'}",
            ip_address=client_ip,
        )
    )

    await db.commit()
    CLIENTS_REVOKED.inc()
    return _client_to_read_response(client)
```

### 6.2 Relationship on Client model

```python
# app/models.py — add to Client class

from sqlalchemy.orm import relationship

class Client(Base):
    # ... existing columns ...

    server_id: Mapped[int | None] = mapped_column(
        ForeignKey("servers.id", ondelete="SET NULL"),
        index=True,
    )
    server: Mapped[Server | None] = relationship(
        "Server", back_populates="clients", lazy="selectin",
    )
```

And on the `Server` model:

```python
class Server(Base):
    # ... existing columns ...

    clients: Mapped[list[Client]] = relationship(
        "Client", back_populates="server", lazy="noload",
    )
```

> **Note on `ondelete="SET NULL"`**: If a server row is deleted, all its clients get `server_id=NULL`. The revoke handler checks for this case. An alternative is `ondelete="RESTRICT"` which prevents deleting a server that still has clients — choose based on operational preference.

---

## 7. Refactored Expiry Service

### 7.1 Group by server for batch transport calls

The current expiry service iterates all expired clients and calls `remove_peer_from_server()` one at a time using the global Docker settings. The refactored version groups by `server_id` to:

1. Minimise transport connection overhead (one connection per server)
2. Handle different server transports correctly

```python
# app/services/expiry.py — refactored

from __future__ import annotations

import asyncio
import datetime
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.database import async_session
from app.logging_config import get_logger
from app.metrics import CLIENTS_EXPIRED
from app.models import AuditLog, Client, ClientStatus, Server
from app.wg import delete_client_config_file, remove_peer_from_server

# Day 2 transport import (assumed from Day 2 plan)
# from app.transport import get_transport

logger = get_logger(__name__)


async def expire_clients_once() -> int:
    """Find active clients past expires_at, mark them expired.

    Groups expired clients by server_id for efficient batch removal.
    Returns total count of expired clients.
    """
    now = datetime.datetime.now(datetime.UTC)
    count = 0

    async with async_session() as db:
        result = await db.execute(
            select(Client)
            .options(selectinload(Client.server))
            .where(
                Client.status == ClientStatus.active.value,
                Client.expires_at.isnot(None),
                Client.expires_at <= now,
            )
        )
        expired_clients = result.scalars().all()
        if not expired_clients:
            return 0

        # ── Group by server_id ──
        by_server: dict[int | None, list[Client]] = defaultdict(list)
        for client in expired_clients:
            by_server[client.server_id].append(client)

        # ── Process each server group ──
        for server_id, clients in by_server.items():
            # Resolve transport once per server
            transport = None
            if server_id is not None and clients[0].server and clients[0].server.is_active:
                try:
                    transport = get_transport(clients[0].server)
                except Exception:
                    logger.exception(
                        "failed to get transport for expiry batch",
                        server_id=server_id,
                    )

            for client in clients:
                # Remove peer from server
                try:
                    if transport is not None:
                        await transport.remove_peer(client.public_key)
                    elif server_id is None:
                        # Legacy client — use global remove
                        await remove_peer_from_server(client.public_key)
                    else:
                        logger.warning(
                            "skipping peer removal — server unavailable",
                            client_name=client.name,
                            server_id=server_id,
                        )
                except Exception:
                    logger.exception(
                        "failed to remove peer during expiry",
                        client_name=client.name,
                    )

                # Delete config file (best-effort)
                try:
                    await delete_client_config_file(client.name)
                except Exception:
                    logger.exception(
                        "failed to delete config during expiry",
                        client_name=client.name,
                    )

                # Mark expired
                client.status = ClientStatus.expired.value
                client.deactivated_at = now
                db.add(
                    AuditLog(
                        action="expire",
                        client_name=client.name,
                        client_id=client.id,
                        details=f"auto-expired by background task (server={client.server.name if client.server else 'legacy'})",
                    )
                )
                count += 1
                logger.info(
                    "auto-expired client",
                    client_name=client.name,
                    client_id=client.id,
                    server_id=server_id,
                )

        if count:
            await db.commit()
            CLIENTS_EXPIRED.inc(count)

    return count
```

### 7.2 Key differences from current implementation

| Aspect | Before | After |
|---|---|---|
| Server resolution | None — uses global `settings` | Eager-loads `client.server` |
| Transport | `remove_peer_from_server()` (global Docker) | `get_transport(server).remove_peer()` |
| Grouping | None — sequential per-client | Groups by `server_id` — one transport per group |
| Legacy fallback | N/A | `server_id=NULL` → old global `remove_peer_from_server()` |
| Server offline | Uses global settings regardless | Logs warning, skips removal |

---

## 8. Health Endpoint Changes

### 8.1 Strategy: aggregate + optional per-server

The health endpoint currently returns a single `active_peers` and `free_ips` count. With multiple servers, it should:

- Default: return **aggregate** across all active servers
- Optional `?server_id=N` query param: return stats for a specific server

### 8.2 Updated endpoint

```python
# app/routers/health.py

@router.get("/health", response_model=HealthResponse)
async def health(
    db: DB,
    client_ip: AuthIP,
    server_id: int | None = Query(
        None,
        description="Optional: get health for a specific server. "
        "If omitted, returns aggregate across all servers.",
    ),
):
    """Health check with DB connectivity and per-server or aggregate VPN stats."""
    # DB check
    db_ok = False
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        logger.error("database health check failed")

    if server_id is not None:
        # ── Per-server health ──
        server = (
            await db.execute(select(Server).where(Server.id == server_id))
        ).scalar_one_or_none()
        if server is None:
            raise HTTPException(status_code=404, detail="Server not found")

        container = await _check_server_container(server)
        peers = await _count_active_peers_for_server(server) if container else 0
        free = await _count_free_ips_for_server(db, server)
    else:
        # ── Aggregate health ──
        container = await _any_server_container_running(db)
        peers = await _count_active_peers_aggregate(db)
        free = await _count_free_ips_aggregate(db)

    return HealthResponse(
        status="ok" if (container and db_ok) else "degraded",
        container_running=container,
        active_peers=peers,
        free_ips=free,
        db_ok=db_ok,
    )
```

### 8.3 Updated response schema (optional enhancement)

```python
# app/schemas.py — enhanced HealthResponse

class ServerHealthDetail(BaseModel):
    server_id: int
    server_name: str
    container_running: bool
    active_peers: int
    free_ips: int
    capacity: int
    utilisation_pct: float


class HealthResponse(BaseModel):
    status: str
    container_running: bool    # True if ANY server container is running
    active_peers: int          # aggregate
    free_ips: int              # aggregate
    db_ok: bool
    version: str = "1.0.0"
    servers: list[ServerHealthDetail] | None = None  # populated if ?detail=true
```

---

## 9. `count_free_ips()` and `count_active_peers()` Refactoring

### 9.1 Per-server `count_free_ips()`

```python
# app/wg.py — new per-server version

async def count_free_ips_for_server(db: AsyncSession, server: Server) -> int:
    """Count remaining free IPs in a specific server's subnet."""
    count = (
        await db.execute(
            select(func.count(Client.id)).where(
                Client.server_id == server.id,
                Client.status == ClientStatus.active.value,
            )
        )
    ).scalar_one()

    net = ipaddress.IPv4Network(server.subnet, strict=False)
    total_usable = net.num_addresses - 3  # -network -broadcast -gateway
    return max(total_usable - count, 0)


async def count_free_ips_aggregate(db: AsyncSession) -> int:
    """Count remaining free IPs across ALL active servers."""
    from app.models import Server

    servers = (
        await db.execute(
            select(Server).where(Server.is_active.is_(True))
        )
    ).scalars().all()

    total_free = 0
    for server in servers:
        total_free += await count_free_ips_for_server(db, server)
    return total_free
```

### 9.2 Per-server `count_active_peers()`

```python
async def count_active_peers_for_server(server: Server) -> int:
    """Count active peers on a specific server via its transport."""
    try:
        transport = get_transport(server)
        return await transport.count_active_peers()
    except Exception:
        logger.warning(
            "failed to count peers",
            server_name=server.name,
        )
        return 0


async def count_active_peers_aggregate(db: AsyncSession) -> int:
    """Count active peers across ALL active servers."""
    from app.models import Server

    servers = (
        await db.execute(
            select(Server).where(Server.is_active.is_(True))
        )
    ).scalars().all()

    total = 0
    for server in servers:
        total += await count_active_peers_for_server(server)
    return total
```

### 9.3 Backward-compatible `count_free_ips()` wrapper

The existing `count_free_ips()` in `app/wg.py` is called from the health endpoint and metrics gauge updater. To avoid breaking the existing call sites during migration:

```python
async def count_free_ips() -> int:
    """Backward-compatible aggregate count.

    Uses the new per-server logic internally.
    """
    try:
        from app.database import async_session
        async with async_session() as db:
            return await count_free_ips_aggregate(db)
    except Exception:
        return -1
```

---

## 10. Edge Cases & Failure Modes

### 10.1 Server goes offline during issue

**Scenario**: `_issue_one()` calls `transport.add_peer()` but the server Docker container is unreachable.

**Handling**:
```
Step 4 (generate keys)    ✓  in memory
Step 5 (allocate IP)      ✓  in DB (not committed yet)
Step 9 (add_peer)         ✗  transport.add_peer() raises
→ Exception propagates up
→ db.rollback() via get_db() context manager
→ No client row persisted, IP allocation reverted
→ Keys discarded (never left local scope)
```

**No additional handling needed** — the existing get_db() rollback-on-exception pattern covers this naturally. The advisory lock is released on rollback.

### 10.2 Server removed → orphan clients

**Scenario**: Admin deletes a `Server` row. FK `ondelete="SET NULL"` sets `client.server_id = NULL`.

**Impact**:
- Revoke: falls back to legacy `remove_peer_from_server()` path (global settings)
- Expiry: same fallback
- List/GET: returns `server_id: null` — client metadata still accessible
- IP allocation: orphaned IPs are not counted against any server

**Recommended operational procedure**:
1. Deactivate server (`is_active = false`) first
2. Revoke all active clients on that server via batch revoke endpoint
3. Only then delete the server row (no active clients remain)

**Optional safeguard** — change FK to `ondelete="RESTRICT"`:
```python
server_id: Mapped[int | None] = mapped_column(
    ForeignKey("servers.id", ondelete="RESTRICT"),
    index=True,
)
```
This prevents deleting a server that still has clients (active or not).

### 10.3 Subnet overlap between servers

**Scenario**: Two servers are configured with the same subnet (e.g., both `10.8.1.0/24`).

**Risk**: Two clients on different servers get the same VPN IP. This is **not a problem at the IP allocation level** (IPs are scoped per-server in the DB). But it could cause confusion in logs/metrics and break routing if both servers are on the same network.

**Prevention — DB-level constraint**:
```python
# app/models.py — Server table args
__table_args__ = (
    Index(
        "uq_servers_subnet_active",
        "subnet",
        unique=True,
        postgresql_where=text("is_active = true"),
        sqlite_where=text("is_active = true"),
    ),
)
```

This partial unique index ensures no two **active** servers share the same subnet. Deactivated servers (historical) can overlap.

**Alternative — allow overlap**: If servers are in different datacenters with separate routing domains, subnet overlap is safe. Make this a configuration choice:

```python
# app/config.py
allow_subnet_overlap: bool = False  # default: prevent overlap
```

Validate at server creation time:
```python
# app/routers/servers.py (new endpoint)
if not settings.allow_subnet_overlap:
    existing = await db.execute(
        select(Server).where(
            Server.subnet == req.subnet,
            Server.is_active.is_(True),
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(409, detail="Subnet already in use by another active server")
```

### 10.4 Migration: existing clients with `server_id=NULL`

**Scenario**: Deploying the multi-server code against a DB with existing single-server clients.

**Alembic migration** (data migration after adding the column):

```python
# alembic/versions/xxxx_backfill_legacy_server_id.py

def upgrade() -> None:
    # Step 1: add server_id column (nullable)
    op.add_column("clients", sa.Column("server_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_clients_server_id_servers",
        "clients", "servers",
        ["server_id"], ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_clients_server_id", "clients", ["server_id"])

    # Step 2: backfill — assign all existing clients to server id=1 (the legacy server)
    # The legacy server must be inserted first (by a preceding migration or seed script)
    op.execute(
        "UPDATE clients SET server_id = 1 WHERE server_id IS NULL"
    )
```

**Seed the legacy server** before running the backfill:

```python
# Can be done in the same migration or a preceding one
op.execute("""
    INSERT INTO servers (id, name, ssh_host, ssh_port, ssh_user, ssh_key_path,
                         awg_container_name, awg_endpoint, subnet, awg_interface,
                         capacity, is_active, cached_public_key,
                         awg_jc, awg_jmin, awg_jmax, awg_s1, awg_s2, awg_s3, awg_s4,
                         awg_h1, awg_h2, awg_h3, awg_h4)
    SELECT 1, 'legacy', 'localhost', 22, 'root', '/root/.ssh/id_ed25519',
           %(container)s, %(endpoint)s, %(subnet)s, %(interface)s,
           254, true, NULL,
           %(jc)s, %(jmin)s, %(jmax)s, %(s1)s, %(s2)s, %(s3)s, %(s4)s,
           %(h1)s, %(h2)s, %(h3)s, %(h4)s
    WHERE NOT EXISTS (SELECT 1 FROM servers WHERE id = 1)
""")
```

> **Note**: The exact SQL will use current `settings.*` values injected at migration time, or hard-coded from the `.env` at deployment. Use `op.get_bind()` to access the connection if needed.

### 10.5 Partial batch failure

**Scenario**: In a batch of 10 clients across 2 servers, client #7 (on server B) fails at `transport.add_peer()`.

**Current behaviour** (preserved): Clients 1–6 are in the `issued` list. Client 7 goes to `errors`. Clients 8–10 continue. All successful clients are committed in one transaction. If the final `db.commit()` fails, all peers are rolled back via `_rollback_peer()`.

### 10.6 Race condition: two workers select the same server

**Scenario**: Two API workers simultaneously call `_select_server()` and both get the same least-loaded server.

**Mitigation**: The `FOR UPDATE SKIP LOCKED` on the server selection query ensures the second worker skips the locked row and picks the next-best server. Combined with per-server advisory locks on IP allocation, this is safe.

### 10.7 Capacity exceeded between selection and allocation

**Scenario**: Server selected with 1 free slot. Between selection and `_allocate_ip_from_db()`, another worker fills it.

**Handling**: `_allocate_ip_from_db()` will raise `HTTPException(503)` when no IPs are available. The advisory lock prevents this race within a single server: only one worker allocates at a time per server. But the capacity check in `_select_server()` is a best-effort optimistic check — the lock + allocation is the authoritative guard.

---

## 11. SOLID Analysis

### S — Single Responsibility Principle

| Component | Responsibility | Verdict |
|---|---|---|
| `_select_server()` | Server selection strategy only | ✅ Clean — one function, one job |
| `_allocate_ip_from_db()` | IP allocation within a given server's subnet | ✅ No longer coupled to global settings |
| `_issue_one()` | Orchestrates one client issuance | ⚠️ Still large (13 steps) — but each step delegates to a focused helper. Further decomposition (e.g., extracting validation checks) is possible but would add indirection without clear benefit at this scale |
| `ServerParams` | Data transfer object for config building | ✅ Decouples ORM from config generation |
| `expire_clients_once()` | Expiry scanning + batch removal | ⚠️ Groups by server (good), but mixing DB queries + transport calls + status updates in one function. Acceptable for a background task but could extract `_expire_client(client, transport)` |

**Day 3 improvements to SRP**:
- `_allocate_ip_from_db()` no longer depends on global `settings` → pure function of its inputs
- `_acquire_allocation_lock()` parameterised by server → reusable
- Config building decoupled from ORM via `ServerParams` dataclass

### O — Open/Closed Principle

**Server selection strategy** is currently hardcoded (least-loaded). To support future strategies (round-robin, geo-based, weighted):

```python
# Future: Strategy pattern
class ServerSelector(Protocol):
    async def select(self, db: AsyncSession, user_id: str | None) -> Server: ...

class LeastLoadedSelector:
    async def select(self, db: AsyncSession, user_id: str | None) -> Server: ...

class GeoBasedSelector:
    async def select(self, db: AsyncSession, user_id: str | None) -> Server: ...
```

**For Day 3**: The function-based `_select_server()` is sufficient. The Protocol approach is noted for Day N when a second strategy is needed. Premature abstraction would violate YAGNI.

### L — Liskov Substitution Principle

The `Transport` abstraction (from Day 2) must ensure all transport implementations are substitutable:

```python
class Transport(Protocol):
    async def add_peer(self, public_key: str, psk: str, vpn_ip: str) -> None: ...
    async def remove_peer(self, public_key: str) -> None: ...
    async def get_server_public_key(self) -> str: ...
    async def count_active_peers(self) -> int: ...
```

`DockerTransport`, `SSHTransport`, and future implementations must all satisfy this contract without behavioral surprises. The caller (`_issue_one`, `revoke_client`, etc.) never knows which concrete transport is in use.

### I — Interface Segregation Principle

The `Transport` protocol is minimal (4 methods) — no client is forced to depend on methods it doesn't use. If health-check methods diverge from peer-management methods in the future, split into:

```python
class PeerTransport(Protocol):
    async def add_peer(...): ...
    async def remove_peer(...): ...

class InfoTransport(Protocol):
    async def get_server_public_key(self) -> str: ...
    async def count_active_peers(self) -> int: ...
```

**For Day 3**: Not needed — the combined protocol is small enough.

### D — Dependency Inversion Principle

**Before Day 3**: `_issue_one()` depends on concrete functions (`add_peer_to_server`, `get_server_public_key`) imported directly from `app.wg`.

**After Day 3**: `_issue_one()` depends on the abstract `Transport` protocol via `get_transport(server)`. The concrete transport implementation is resolved at runtime based on the server's connection type.

```
_issue_one() → Transport (abstract) ← DockerTransport / SSHTransport (concrete)
                    ↑
              get_transport(server) — factory function
```

This inverts the dependency: the high-level policy (provisioning logic) no longer depends on low-level Docker exec details.

---

## 12. Performance Considerations

### 12.1 N+1 query risks

| Operation | Risk | Mitigation |
|---|---|---|
| `_select_server()` — least loaded query | 1 query (subquery join) | ✅ Single query with LEFT JOIN + GROUP BY |
| `_issue_one()` — server params | Could be N+1 if server loaded lazily per client | ✅ Server passed as parameter, loaded once before the loop |
| Batch issue — IP allocation | N queries (one per client) | ⚠️ Acceptable — each allocation must see the latest state. Cannot batch because IP N depends on IP N-1 |
| `expire_clients_once()` | Could load server per client | ✅ Uses `selectinload(Client.server)` — 2 queries total |
| `count_free_ips_aggregate()` | N queries (one per server) | ⚠️ Acceptable for small N (≤20 servers). For 100+ servers, refactor to single aggregate query |
| List clients | Could lazy-load server per client | Must add `selectinload(Client.server)` to list query if server info is needed in response |

### 12.2 Optimised aggregate free IPs (single query)

For large server counts, replace the loop with:

```python
async def count_free_ips_aggregate_optimized(db: AsyncSession) -> int:
    """Single-query aggregate free IPs across all active servers.

    SQL:
        SELECT SUM(
            (host(broadcast(subnet::inet)) - host(network(subnet::inet)) - 2)  -- total usable
            - COALESCE(active_count, 0)
        )
        FROM servers s
        LEFT JOIN (...active counts...) ON ...
        WHERE s.is_active = true
    """
    # For PostgreSQL with inet type this could be done in SQL.
    # For portability (SQLite tests), Python-side is safer:
    servers_result = await db.execute(
        select(
            Server.id,
            Server.subnet,
            func.coalesce(
                select(func.count(Client.id))
                .where(
                    Client.server_id == Server.id,
                    Client.status == ClientStatus.active.value,
                )
                .correlate(Server)
                .scalar_subquery(),
                0,
            ).label("active_count"),
        ).where(Server.is_active.is_(True))
    )
    total_free = 0
    for row in servers_result.all():
        net = ipaddress.IPv4Network(row.subnet, strict=False)
        usable = net.num_addresses - 3
        total_free += max(usable - row.active_count, 0)
    return total_free
```

### 12.3 Connection pooling across servers

Each `Transport` (Docker exec, SSH) manages its own connection lifecycle:

- **DockerTransport**: `asyncio.create_subprocess_exec` per call — no pooling needed (local socket)
- **SSHTransport**: Should maintain a persistent connection (asyncssh session) with reconnect logic. One SSH connection per server, shared across requests.

```python
# Day 2 transport layer concern, but noted here:
class SSHTransport:
    _connection: asyncssh.SSHClientConnection | None = None

    async def _get_connection(self) -> asyncssh.SSHClientConnection:
        if self._connection is None or self._connection.is_closed():
            self._connection = await asyncssh.connect(
                self.server.ssh_host,
                port=self.server.ssh_port,
                username=self.server.ssh_user,
                client_keys=[self.server.ssh_key_path],
                known_hosts=None,  # or known_hosts file
            )
        return self._connection
```

### 12.4 Advisory lock contention

With per-server locks, contention drops from O(total_workers) to O(workers_per_server). For 4 workers and 5 servers, each lock contends with ~0.8 workers on average vs 4 workers on the global lock.

### 12.5 Server selection under load

The `FOR UPDATE SKIP LOCKED` ensures that under high concurrency, workers spread across servers naturally. If all workers try to claim the least-loaded server simultaneously:

1. Worker 1 locks Server A (least loaded)
2. Worker 2 sees Server A locked → picks Server B
3. Worker 3 sees A and B locked → picks Server C
4. This creates natural load-spreading

---

## 13. Test Strategy

### 13.1 New fixtures needed in `conftest.py`

```python
# tests/conftest.py — additions

from app.models import Server

@pytest_asyncio.fixture
async def test_server(db_session_factory) -> Server:
    """Create a test server in the DB for multi-server tests."""
    async with db_session_factory() as db:
        server = Server(
            name="test-server-1",
            ssh_host="10.0.0.1",
            ssh_port=22,
            ssh_user="root",
            ssh_key_path="/root/.ssh/id_ed25519",
            awg_container_name="amnezia-awg2",
            awg_endpoint="vpn.test.com:443",
            subnet="10.8.1.0/24",
            awg_interface="awg0",
            capacity=254,
            is_active=True,
            cached_public_key="MOCK_SERVER_PUB_KEY_BASE64_AAAAAAAAAAAAA=",
            awg_jc=5, awg_jmin=100, awg_jmax=500,
            awg_s1=50, awg_s2=40, awg_s3=30, awg_s4=20,
            awg_h1="956725763", awg_h2="1815549167",
            awg_h3="3739528785", awg_h4="1269349381",
        )
        db.add(server)
        await db.commit()
        await db.refresh(server)
        return server


@pytest_asyncio.fixture
async def test_servers(db_session_factory) -> list[Server]:
    """Create multiple test servers for load-balancing tests."""
    async with db_session_factory() as db:
        servers = []
        for i in range(3):
            s = Server(
                name=f"test-server-{i+1}",
                ssh_host=f"10.0.0.{i+1}",
                ssh_port=22,
                ssh_user="root",
                ssh_key_path="/root/.ssh/id_ed25519",
                awg_container_name=f"amnezia-awg{i+1}",
                awg_endpoint=f"vpn{i+1}.test.com:443",
                subnet=f"10.8.{i+1}.0/24",
                awg_interface="awg0",
                capacity=254,
                is_active=True,
                cached_public_key="MOCK_SERVER_PUB_KEY_BASE64_AAAAAAAAAAAAA=",
                awg_jc=5, awg_jmin=100, awg_jmax=500,
                awg_s1=50, awg_s2=40, awg_s3=30, awg_s4=20,
                awg_h1="956725763", awg_h2="1815549167",
                awg_h3="3739528785", awg_h4="1269349381",
            )
            db.add(s)
            servers.append(s)
        await db.commit()
        for s in servers:
            await db.refresh(s)
        return servers
```

### 13.2 Test cases for `_select_server()`

```python
# tests/test_server_selection.py

@pytest.mark.asyncio
async def test_select_least_loaded(test_servers, db_session_factory):
    """Server with fewest active clients is selected."""

@pytest.mark.asyncio
async def test_select_explicit_server_id(test_server, db_session_factory):
    """Admin override selects the specified server."""

@pytest.mark.asyncio
async def test_select_explicit_server_not_found(db_session_factory):
    """HTTPException(404) when explicit server_id doesn't exist."""

@pytest.mark.asyncio
async def test_select_all_at_capacity(test_servers, db_session_factory):
    """HTTPException(503) when all servers are full."""

@pytest.mark.asyncio
async def test_select_no_active_servers(db_session_factory):
    """HTTPException(503) when no servers have is_active=True."""

@pytest.mark.asyncio
async def test_select_sticky_user(test_servers, db_session_factory):
    """User with existing client stays on the same server."""

@pytest.mark.asyncio
async def test_select_sticky_user_server_at_capacity(test_servers, db_session_factory):
    """If sticky server is full, fall through to least-loaded."""

@pytest.mark.asyncio
async def test_select_sticky_user_server_inactive(test_servers, db_session_factory):
    """If sticky server is deactivated, fall through to least-loaded."""
```

### 13.3 Test cases for per-server IP allocation

```python
# tests/test_ip_allocation.py

@pytest.mark.asyncio
async def test_allocate_ip_per_server(test_servers, db_session_factory):
    """Each server allocates from its own subnet independently."""

@pytest.mark.asyncio
async def test_allocate_ip_excludes_other_server_clients(test_servers, db_session_factory):
    """Server A's allocation ignores clients on Server B."""

@pytest.mark.asyncio
async def test_allocate_ip_pool_exhausted(test_server, db_session_factory):
    """HTTPException(503) when server's subnet is full."""

@pytest.mark.asyncio
async def test_server_lock_id_uniqueness():
    """Different server IDs produce different lock IDs."""
    ids = {_server_lock_id(i) for i in range(1000)}
    assert len(ids) == 1000
```

### 13.4 Updated mock_wg fixture

The `_wg_mocks` dict needs updates for the new function signatures:

```python
def _wg_mocks():
    return {
        "allocate_ip": patch(
            "app.routers.clients._allocate_ip_from_db",
            new_callable=AsyncMock,
            side_effect=_sequential_ips_with_server(),  # accepts (db, server, extra_used)
        ),
        "select_server": patch(
            "app.routers.clients._select_server",
            new_callable=AsyncMock,
            return_value=_mock_server(),  # returns a mock Server object
        ),
        "get_transport": patch(
            "app.routers.clients.get_transport",
            return_value=_mock_transport(),
        ),
        # ... existing mocks for save_client_config_file, etc.
    }

def _sequential_ips_with_server():
    counter = 3
    async def _next(db, server, extra_used=None):
        nonlocal counter
        ip = f"10.8.1.{counter}"
        counter += 1
        return ip
    return _next

def _mock_server():
    """Return a mock Server for tests."""
    server = MagicMock()
    server.id = 1
    server.name = "test-server"
    server.awg_endpoint = "vpn.test.com:443"
    server.subnet = "10.8.1.0/24"
    server.cached_public_key = "MOCK_SERVER_PUB_KEY_BASE64_AAAAAAAAAAAAA="
    # ... all AWG params
    return server
```

### 13.5 Updated `conftest.py` mock patching

All `app.routers.clients.*` patch targets remain the same (rule: patch the import location). New additions:

```python
# New patch targets:
"app.routers.clients._select_server"       # server selection
"app.routers.clients.get_transport"         # transport factory (imported in clients.py)
"app.services.expiry.get_transport"         # transport factory (imported in expiry.py)
```

---

## 14. Migration Checklist

### Files to modify

| File | Changes |
|---|---|
| `app/models.py` | Add `server_id` + `server` relationship to `Client`. Import `Server` model. Update partial unique index on `vpn_ip` to be per-server |
| `app/schemas.py` | Add `server_id` to `ClientIssueRequest`, `ClientIssueResponse`, `ClientReadResponse`. Add `ServerParams` dataclass. Update `HealthResponse` |
| `app/routers/clients.py` | Rewrite `_acquire_allocation_lock()`, `_allocate_ip_from_db()`, `_issue_one()`, `batch_issue_clients()`, `revoke_client()`. Add `_select_server()`. Import `Server`, `ServerParams`, `get_transport` |
| `app/wg.py` | Update `build_client_config()` to accept `ServerParams`. Refactor `count_free_ips()` and `count_active_peers()` to support per-server + aggregate |
| `app/routers/health.py` | Add optional `server_id` param. Use per-server or aggregate stats |
| `app/services/expiry.py` | Group by server_id. Use transport per server group |
| `app/metrics.py` | Update `refresh_gauges()` to iterate servers for IP pool metrics |
| `tests/conftest.py` | Add `test_server` / `test_servers` fixtures. Update `_wg_mocks`. Add `_mock_server()` |
| `tests/test_server_selection.py` | NEW: tests for `_select_server()` |
| `tests/test_ip_allocation.py` | NEW: tests for per-server IP allocation |
| `tests/test_api_clients.py` | Update existing issue/revoke/batch tests to work with server selection |
| `tests/test_expiry.py` | Update to test server-grouped expiry |
| `alembic/versions/xxxx_add_server_id_to_clients.py` | NEW: Alembic migration for `server_id` column + backfill |

### Partial unique index update

The current `uq_clients_vpn_ip_active` index ensures one active client per VPN IP globally. With multi-server, the same IP can exist on different servers:

```python
# BEFORE: global uniqueness
Index(
    "uq_clients_vpn_ip_active",
    "vpn_ip",
    unique=True,
    postgresql_where=text("status = 'active'"),
)

# AFTER: per-server uniqueness (compound)
Index(
    "uq_clients_server_vpn_ip_active",
    "server_id", "vpn_ip",
    unique=True,
    postgresql_where=text("status = 'active'"),
    sqlite_where=text("status = 'active'"),
)
```

### Deployment order

1. Deploy Day 1 (Server model + migration) — creates `servers` table
2. Deploy Day 2 (Transport abstraction) — new `app/transport.py`
3. Seed legacy server row (`INSERT INTO servers ...`)
4. Deploy Day 3 migration — adds `server_id` to `clients`, backfills
5. Deploy Day 3 code — all provisioning now multi-server aware
6. Smoke test: issue a client (should auto-select legacy server)
7. Add second server via admin endpoint
8. Issue client → should go to least-loaded server

### Rollback plan

If Day 3 code has issues:
1. Revert code to Day 2
2. `alembic downgrade -1` (removes `server_id` column)
3. All provisioning falls back to global `settings.*`

The `server_id` column is nullable, so partial migration state (some clients have it, some don't) is safe.

---

## Summary

Day 3 transforms the IP allocation and client provisioning pipeline from a single-server singleton model to a multi-server architecture. The key changes are:

1. **Server selection**: Least-loaded strategy with sticky-user and admin-override options
2. **Per-server IP allocation**: Scoped by `server_id` with per-server advisory locks
3. **Transport routing**: `get_transport(server)` replaces direct Docker calls
4. **Backward compatibility**: `server_id=NULL` clients fall back to legacy paths
5. **No breaking changes to the external API**: `server_id` in request is optional; existing clients work unchanged

The refactoring preserves all existing invariants (zero knowledge, idempotency, explicit commits, status string comparisons) while enabling horizontal scaling across multiple AWG servers.
