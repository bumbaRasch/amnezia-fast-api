# Day 4: Servers CRUD API, Updated Schemas & Metrics

## Status: ✅ IMPLEMENTED
## Date: 2026-03-07
## Prerequisites: Day 1 (Server model + migration), Day 2 (Transport abstraction), Day 3 (Server selection + IP allocation)

---

## Table of Contents

1. [Overview & Goals](#1-overview--goals)
2. [Server Pydantic Schemas](#2-server-pydantic-schemas)
3. [Updated Client Schemas](#3-updated-client-schemas)
4. [Servers CRUD Router](#4-servers-crud-router)
5. [Registration in main.py](#5-registration-in-mainpy)
6. [Updated Health Endpoint](#6-updated-health-endpoint)
7. [Updated Metrics with Per-Server Labels](#7-updated-metrics-with-per-server-labels)
8. [Updated Audit Router](#8-updated-audit-router)
9. [OpenAPI Documentation](#9-openapi-documentation)
10. [SOLID Analysis](#10-solid-analysis)
11. [Security Considerations](#11-security-considerations)
12. [Error Handling Patterns](#12-error-handling-patterns)
13. [Cross-File Dependency Map](#13-cross-file-dependency-map)
14. [Test Strategy](#14-test-strategy)
15. [Migration Checklist](#15-migration-checklist)

---

## 1. Overview & Goals

Day 4 introduces a full CRUD API for managing VPN servers and updates all existing schemas and metrics to be multi-server aware. After this day, operators can:

- Register, update, and decommission AWG servers via the API
- Trigger on-demand sync (fetch public key, peer count) and health checks per server
- See per-server metrics in Prometheus/Grafana dashboards
- Filter audit logs by `server_id`
- Receive `server_id` and `server_name` in all client-related API responses

### What changes

| Component | Before (Day 3) | After (Day 4) |
|---|---|---|
| Server management | Servers seeded manually or via data migration | Full CRUD API: create, read, update, soft-delete, sync, health |
| Client schemas | `server_id` only in DB model | `server_id` + `server_name` in all response schemas |
| Client issue request | `server_id` planned but no schema field | `server_id: int \| None` in `ClientIssueRequest` |
| Metrics | Global counters/gauges only | Per-server labeled gauges + aggregate (backward compat) |
| Audit log | No server filtering | `?server_id=N` query param on GET /api/v1/audit |
| Health endpoint | Single server Docker check | Aggregate + per-server `?server_id=N` |
| OpenAPI | No server tag | `servers` tag with full descriptions and examples |

### Invariants preserved

- **Zero Knowledge**: private keys, PSKs, config_text never stored in DB — unchanged
- **`ServerRead` never exposes `ssh_key_path`** — security invariant, enforced at schema level
- **Status comparisons**: `ServerStatus.active.value` / `ClientStatus.active.value` (string), not enum
- **No auto-commit**: all explicit `await db.commit()`
- **Metrics imported from `app.metrics`** — never `prometheus_client` directly
- **Logger**: `from app.logging_config import get_logger` — never `logging.getLogger`

---

## 2. Server Pydantic Schemas

### 2.1 File: `app/schemas.py` — new schemas

All new schemas follow project conventions: `from __future__ import annotations`, `ConfigDict(from_attributes=True)`, `X | None` union syntax, field validators with descriptive error messages.

```python
# ── Server schemas ────────────────────────────────────────────────

import ipaddress
import re

_HOSTNAME_RE = re.compile(
    r"^(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.[A-Za-z0-9-]{1,63})*$"
)
_IPV4_RE = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$")
_SAFE_SERVER_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
_IFACE_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")
_ENDPOINT_RE = re.compile(r"^[a-zA-Z0-9._-]+:\d{1,5}$")


class ServerCreate(BaseModel):
    """Create a new AWG server.

    All connection, network, and obfuscation parameters.
    ssh_key_path validation: must be absolute POSIX path.
    """

    name: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Unique human-readable server name",
        examples=["eu-west-1", "us-east-prod"],
    )

    # ── Connection ────────────────────────────────────────────────
    ssh_host: str = Field(
        ...,
        max_length=256,
        description="SSH hostname or IPv4 address of the server",
        examples=["10.0.0.5", "vpn-eu.example.com"],
    )
    ssh_port: int = Field(
        22,
        ge=1,
        le=65535,
        description="SSH port (1–65535)",
    )
    ssh_user: str = Field(
        "root",
        max_length=64,
        description="SSH username",
    )
    ssh_key_path: str = Field(
        "/root/.ssh/id_ed25519",
        max_length=512,
        description="Absolute path to SSH private key on the API host",
        examples=["/root/.ssh/id_ed25519", "/etc/amnezia/keys/server1.key"],
    )
    awg_container_name: str = Field(
        "amnezia-awg2",
        max_length=128,
        description="Docker container name running AmneziaWG on the server",
    )

    # ── Network ───────────────────────────────────────────────────
    awg_endpoint: str = Field(
        ...,
        max_length=256,
        description="Public endpoint (host:port) clients connect to",
        examples=["vpn.example.com:443"],
    )
    subnet: str = Field(
        ...,
        max_length=45,
        description="VPN subnet in CIDR notation (e.g. 10.8.1.0/24)",
        examples=["10.8.1.0/24", "10.8.2.0/24"],
    )
    awg_interface: str = Field(
        "awg0",
        max_length=32,
        description="AWG interface name on the server",
    )
    awg_config_path: str = Field(
        "/opt/amnezia/awg/awg0.conf",
        max_length=512,
        description="Absolute path to AWG server config on the remote host",
    )
    awg_clients_dir: str = Field(
        "/opt/amnezia/awg/clients",
        max_length=512,
        description="Directory for client .conf files on the remote host",
    )
    awg_dns: str = Field(
        "8.8.8.8",
        max_length=256,
        description="DNS server(s) to push to clients",
    )
    awg_server_listen_port: int = Field(
        443,
        ge=1,
        le=65535,
        description="AWG listen port on the server (1–65535)",
    )

    # ── Obfuscation: AWG 2.0 ─────────────────────────────────────
    awg_jc: int = Field(5, ge=1, le=128, description="Junk packet count (1–128)")
    awg_jmin: int = Field(100, ge=0, le=1279, description="Min junk size (0–1279)")
    awg_jmax: int = Field(500, ge=1, le=1280, description="Max junk size (1–1280, must be > jmin)")
    awg_s1: int = Field(50, ge=0, le=1132, description="Init message padding (0–1132)")
    awg_s2: int = Field(40, ge=0, le=1188, description="Response message padding (0–1188)")
    awg_s3: int = Field(30, ge=0, description="Cookie message padding (≥0)")
    awg_s4: int = Field(20, ge=0, description="Transport message padding (≥0)")
    awg_h1: str = Field("956725763", max_length=64, description="Header magic H1")
    awg_h2: str = Field("1815549167", max_length=64, description="Header magic H2")
    awg_h3: str = Field("3739528785", max_length=64, description="Header magic H3")
    awg_h4: str = Field("1269349381", max_length=64, description="Header magic H4")

    # AWG 2.0 CPS — client-side only (server stores for config gen)
    awg_i1: str = Field("", max_length=256, description="CPS I1 (empty = no CPS)")
    awg_i2: str = Field("", max_length=256, description="CPS I2")
    awg_i3: str = Field("", max_length=256, description="CPS I3")
    awg_i4: str = Field("", max_length=256, description="CPS I4")
    awg_i5: str = Field("", max_length=256, description="CPS I5")

    # ── Capacity ──────────────────────────────────────────────────
    capacity: int = Field(
        253,
        gt=0,
        description="Max number of active clients (default 253 for /24 subnet)",
    )

    # ── Validators ────────────────────────────────────────────────

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        if not _SAFE_SERVER_NAME_RE.match(v):
            raise ValueError(
                "name must start with a letter/digit and contain only "
                "letters, digits, hyphens, underscores and dots"
            )
        return v

    @field_validator("ssh_host")
    @classmethod
    def _validate_ssh_host(cls, v: str) -> str:
        """Accept valid IPv4 address or hostname (RFC 952 / RFC 1123)."""
        if _IPV4_RE.match(v):
            try:
                ipaddress.IPv4Address(v)
                return v
            except ValueError:
                raise ValueError(f"Invalid IPv4 address: {v}") from None
        if not _HOSTNAME_RE.match(v):
            raise ValueError(
                "ssh_host must be a valid IPv4 address or hostname"
            )
        return v

    @field_validator("ssh_key_path")
    @classmethod
    def _validate_ssh_key_path(cls, v: str) -> str:
        """Must be an absolute POSIX path — no relative paths, no traversal."""
        if not v.startswith("/"):
            raise ValueError("ssh_key_path must be an absolute path (starts with /)")
        if ".." in v.split("/"):
            raise ValueError("ssh_key_path must not contain '..' path traversal")
        return v

    @field_validator("awg_endpoint")
    @classmethod
    def _validate_endpoint(cls, v: str) -> str:
        """Validate host:port format."""
        if not _ENDPOINT_RE.match(v):
            raise ValueError(
                "awg_endpoint must be in host:port format (e.g. vpn.example.com:443)"
            )
        _, port_str = v.rsplit(":", 1)
        port = int(port_str)
        if not 1 <= port <= 65535:
            raise ValueError("awg_endpoint port must be 1–65535")
        return v

    @field_validator("subnet")
    @classmethod
    def _validate_subnet(cls, v: str) -> str:
        """Must be a valid IPv4 CIDR notation."""
        try:
            net = ipaddress.IPv4Network(v, strict=False)
        except (ValueError, ipaddress.AddressValueError) as e:
            raise ValueError(f"Invalid subnet CIDR: {v} — {e}") from None
        # Sanity: at least /30 (2 usable hosts) to be meaningful
        if net.prefixlen > 30:
            raise ValueError(
                f"Subnet /{net.prefixlen} is too small — at least /30 required"
            )
        return v

    @field_validator("awg_interface")
    @classmethod
    def _validate_interface(cls, v: str) -> str:
        if not _IFACE_RE.match(v):
            raise ValueError(
                "awg_interface must start with a letter and contain only "
                "letters, digits, hyphens, and underscores"
            )
        return v

    @field_validator("awg_config_path", "awg_clients_dir")
    @classmethod
    def _validate_absolute_path(cls, v: str) -> str:
        if not v.startswith("/"):
            raise ValueError("Path must be absolute (starts with /)")
        if ".." in v.split("/"):
            raise ValueError("Path must not contain '..' traversal")
        return v

    @field_validator("awg_h1", "awg_h2", "awg_h3", "awg_h4")
    @classmethod
    def _validate_h_value(cls, v: str) -> str:
        """Same H-param validation as app/config.py — decimal, hex, or range."""
        _H_MAX = 4_294_967_295
        parts = v.split("-", 1)
        try:
            lo = int(parts[0].strip(), 16) if parts[0].strip().startswith(("0x", "0X")) else int(parts[0].strip())
            hi = int(parts[1].strip(), 16) if len(parts) == 2 and parts[1].strip().startswith(("0x", "0X")) else int(parts[-1].strip()) if len(parts) == 2 else lo
        except ValueError:
            raise ValueError(f"H value must be integer or range (N-M), got: {v}") from None
        if lo < 5 or hi > _H_MAX:
            raise ValueError(f"H value endpoints must be in [5, {_H_MAX}]")
        if 1 <= lo <= 4 or 1 <= hi <= 4:
            raise ValueError("H values 1–4 are original WG message types (zero obfuscation) — rejected")
        if hi < lo:
            raise ValueError(f"H range lo must be <= hi, got: {v}")
        return v

    @field_validator("awg_i1", "awg_i2", "awg_i3", "awg_i4", "awg_i5")
    @classmethod
    def _validate_i_param(cls, v: str) -> str:
        """CPS injection protection — same as config.py."""
        if v and ("\n" in v or "\r" in v or "[" in v):
            raise ValueError(
                "I-param values must not contain newlines or '[' "
                "(config injection protection)"
            )
        return v

    @model_validator(mode="after")
    def _check_cross_params(self) -> ServerCreate:
        """Cross-field validation: Jmax > Jmin, S1+56 ≠ S2."""
        if self.awg_jmax <= self.awg_jmin:
            raise ValueError(
                f"awg_jmax ({self.awg_jmax}) must be > awg_jmin ({self.awg_jmin})"
            )
        if self.awg_s1 + 56 == self.awg_s2:
            raise ValueError(
                f"awg_s1 ({self.awg_s1}) + 56 == awg_s2 ({self.awg_s2}): "
                "init/response packet size collision — change S1 or S2"
            )
        return self


class ServerUpdate(BaseModel):
    """Partial update of an existing server. All fields optional.

    Security: ssh_key_path is updatable (admin may rotate keys),
    but ServerRead never exposes it in responses.
    """

    name: str | None = Field(None, min_length=1, max_length=128)

    # Connection
    ssh_host: str | None = Field(None, max_length=256)
    ssh_port: int | None = Field(None, ge=1, le=65535)
    ssh_user: str | None = Field(None, max_length=64)
    ssh_key_path: str | None = Field(None, max_length=512)
    awg_container_name: str | None = Field(None, max_length=128)

    # Network
    awg_endpoint: str | None = Field(None, max_length=256)
    subnet: str | None = Field(None, max_length=45)
    awg_interface: str | None = Field(None, max_length=32)
    awg_config_path: str | None = Field(None, max_length=512)
    awg_clients_dir: str | None = Field(None, max_length=512)
    awg_dns: str | None = Field(None, max_length=256)
    awg_server_listen_port: int | None = Field(None, ge=1, le=65535)

    # Obfuscation
    awg_jc: int | None = Field(None, ge=1, le=128)
    awg_jmin: int | None = Field(None, ge=0, le=1279)
    awg_jmax: int | None = Field(None, ge=1, le=1280)
    awg_s1: int | None = Field(None, ge=0, le=1132)
    awg_s2: int | None = Field(None, ge=0, le=1188)
    awg_s3: int | None = Field(None, ge=0)
    awg_s4: int | None = Field(None, ge=0)
    awg_h1: str | None = Field(None, max_length=64)
    awg_h2: str | None = Field(None, max_length=64)
    awg_h3: str | None = Field(None, max_length=64)
    awg_h4: str | None = Field(None, max_length=64)
    awg_i1: str | None = Field(None, max_length=256)
    awg_i2: str | None = Field(None, max_length=256)
    awg_i3: str | None = Field(None, max_length=256)
    awg_i4: str | None = Field(None, max_length=256)
    awg_i5: str | None = Field(None, max_length=256)

    # Capacity / operational
    capacity: int | None = Field(None, gt=0)
    is_active: bool | None = None

    # Re-use the same validators from ServerCreate where field is not None
    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str | None) -> str | None:
        if v is not None and not _SAFE_SERVER_NAME_RE.match(v):
            raise ValueError("name must match [a-zA-Z0-9][a-zA-Z0-9._-]*")
        return v

    @field_validator("ssh_host")
    @classmethod
    def _validate_ssh_host(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if _IPV4_RE.match(v):
            ipaddress.IPv4Address(v)  # raises on invalid
            return v
        if not _HOSTNAME_RE.match(v):
            raise ValueError("ssh_host must be a valid IPv4 address or hostname")
        return v

    @field_validator("ssh_key_path")
    @classmethod
    def _validate_ssh_key_path(cls, v: str | None) -> str | None:
        if v is not None:
            if not v.startswith("/"):
                raise ValueError("ssh_key_path must be absolute")
            if ".." in v.split("/"):
                raise ValueError("ssh_key_path must not contain '..' traversal")
        return v

    @field_validator("awg_endpoint")
    @classmethod
    def _validate_endpoint(cls, v: str | None) -> str | None:
        if v is not None and not _ENDPOINT_RE.match(v):
            raise ValueError("awg_endpoint must be host:port format")
        return v

    @field_validator("subnet")
    @classmethod
    def _validate_subnet(cls, v: str | None) -> str | None:
        if v is not None:
            try:
                net = ipaddress.IPv4Network(v, strict=False)
            except ValueError as e:
                raise ValueError(f"Invalid subnet: {e}") from None
            if net.prefixlen > 30:
                raise ValueError("Subnet too small — at least /30 required")
        return v

    @field_validator("awg_interface")
    @classmethod
    def _validate_interface(cls, v: str | None) -> str | None:
        if v is not None and not _IFACE_RE.match(v):
            raise ValueError("invalid interface name")
        return v

    @field_validator("awg_config_path", "awg_clients_dir")
    @classmethod
    def _validate_absolute_path(cls, v: str | None) -> str | None:
        if v is not None:
            if not v.startswith("/"):
                raise ValueError("Path must be absolute")
            if ".." in v.split("/"):
                raise ValueError("Path must not contain '..' traversal")
        return v

    @field_validator("awg_h1", "awg_h2", "awg_h3", "awg_h4")
    @classmethod
    def _validate_h_value(cls, v: str | None) -> str | None:
        if v is None:
            return v
        # Delegate to same logic as ServerCreate
        _H_MAX = 4_294_967_295
        parts = v.split("-", 1)
        try:
            lo = int(parts[0].strip(), 16) if parts[0].strip().startswith(("0x", "0X")) else int(parts[0].strip())
            hi = int(parts[1].strip(), 16) if len(parts) == 2 and parts[1].strip().startswith(("0x", "0X")) else int(parts[-1].strip()) if len(parts) == 2 else lo
        except ValueError:
            raise ValueError(f"Invalid H value: {v}") from None
        if lo < 5 or hi > _H_MAX:
            raise ValueError(f"H value out of range [5, {_H_MAX}]")
        if hi < lo:
            raise ValueError("H range lo must be <= hi")
        return v

    @field_validator("awg_i1", "awg_i2", "awg_i3", "awg_i4", "awg_i5")
    @classmethod
    def _validate_i_param(cls, v: str | None) -> str | None:
        if v is not None and v and ("\n" in v or "\r" in v or "[" in v):
            raise ValueError("I-param must not contain newlines or '['")
        return v

    @model_validator(mode="after")
    def _check_cross_params(self) -> ServerUpdate:
        """Cross-field validation only when both related fields are present."""
        jmax = self.awg_jmax
        jmin = self.awg_jmin
        if jmax is not None and jmin is not None and jmax <= jmin:
            raise ValueError(f"awg_jmax ({jmax}) must be > awg_jmin ({jmin})")
        s1 = self.awg_s1
        s2 = self.awg_s2
        if s1 is not None and s2 is not None and s1 + 56 == s2:
            raise ValueError(f"S1 ({s1}) + 56 == S2 ({s2}): packet size collision")
        return self


class ServerRead(BaseModel):
    """Public server representation. NEVER includes ssh_key_path.

    Security: ssh_key_path is intentionally excluded — analogous to how
    ClientReadResponse never includes private_key or config_text.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str

    # Connection (public subset)
    ssh_host: str
    ssh_port: int
    ssh_user: str
    # ssh_key_path: EXCLUDED — security invariant
    awg_container_name: str

    # Network
    awg_endpoint: str
    subnet: str
    awg_interface: str
    awg_config_path: str
    awg_clients_dir: str
    awg_dns: str
    awg_server_listen_port: int

    # Obfuscation
    awg_jc: int
    awg_jmin: int
    awg_jmax: int
    awg_s1: int
    awg_s2: int
    awg_s3: int
    awg_s4: int
    awg_h1: str
    awg_h2: str
    awg_h3: str
    awg_h4: str
    awg_i1: str
    awg_i2: str
    awg_i3: str
    awg_i4: str
    awg_i5: str

    # Capacity / operational
    capacity: int
    is_active: bool
    status: str

    # Cache / health
    cached_public_key: str | None = None
    last_health_check: datetime.datetime | None = None

    # Timestamps
    created_at: datetime.datetime
    updated_at: datetime.datetime | None = None


class PaginatedServersResponse(BaseModel):
    """Paginated list of servers."""

    items: list[ServerRead]
    total: int
    page: int
    page_size: int


class ServerHealthResponse(BaseModel):
    """Per-server health check result."""

    model_config = ConfigDict(from_attributes=True)

    server_id: int
    server_name: str
    status: str                     # "ok" | "degraded" | "unreachable"
    is_active: bool
    container_running: bool
    active_peers: int
    free_ips: int
    cached_public_key: str | None = None
    last_health_check: datetime.datetime | None = None
    error: str | None = None        # non-None when status != "ok"


class ServerSyncResponse(BaseModel):
    """Result of a server sync operation."""

    server_id: int
    server_name: str
    cached_public_key: str | None = None
    active_peers: int
    free_ips: int
    synced_at: datetime.datetime
```

### 2.2 Design Decisions

| Decision | Rationale |
|---|---|
| `ServerRead` excludes `ssh_key_path` | Security invariant — analogous to `ClientReadResponse` excluding `private_key`. The SSH key path is sensitive deployment infrastructure. |
| `ServerCreate` validates `ssh_key_path` as absolute path | Defence against relative path injection or `..` traversal |
| `ServerUpdate` has all fields optional | PATCH semantics — only supplied fields are updated |
| `ServerUpdate` cross-field validation is conditional | Only fires when both related fields are present in the partial update |
| `ServerHealthResponse.error` field | Allows API to return structured error information without raising HTTPException on partial failures |
| Separate `ServerSyncResponse` from `ServerHealthResponse` | Sync is an operational action (update cache); health is a read-only probe — different semantics |
| H-param validation duplicated from `config.py` | Schema-level validation runs before any DB write; config.py validates the *global* settings at startup. Both layers needed for defence-in-depth. A shared `_validate_h_value()` helper in a `app/validators.py` module is a future refactor candidate. |

### 2.3 Validator Extraction (Recommended Refactor)

To avoid duplicating H/I/subnet validators between `ServerCreate`, `ServerUpdate`, and `config.py`, extract shared validation functions into `app/validators.py`:

```python
# app/validators.py (NEW file — optional DRY refactor)
"""Shared field validators used by both Pydantic schemas and config.py."""

from __future__ import annotations

import ipaddress
import re

_H_MAX = 4_294_967_295

def validate_h_value(v: str) -> str:
    """Validate an AWG H-param value (decimal, hex, or N-M range)."""
    parts = v.split("-", 1)
    try:
        lo = int(parts[0].strip(), 16) if parts[0].strip().startswith(("0x", "0X")) else int(parts[0].strip())
        hi = (int(parts[1].strip(), 16) if parts[1].strip().startswith(("0x", "0X")) else int(parts[1].strip())) if len(parts) == 2 else lo
    except ValueError:
        raise ValueError(f"H value must be integer or range (N-M), got: {v}") from None
    if lo < 5 or hi > _H_MAX:
        raise ValueError(f"H value endpoints must be in [5, {_H_MAX}]")
    if 1 <= lo <= 4 or 1 <= hi <= 4:
        raise ValueError("H values 1–4 are reserved WG message types")
    if hi < lo:
        raise ValueError(f"H range lo must be <= hi, got: {v}")
    return v


def validate_subnet(v: str) -> str:
    """Validate IPv4 CIDR subnet notation."""
    try:
        net = ipaddress.IPv4Network(v, strict=False)
    except (ValueError, ipaddress.AddressValueError) as e:
        raise ValueError(f"Invalid subnet CIDR: {v} — {e}") from None
    if net.prefixlen > 30:
        raise ValueError(f"Subnet /{net.prefixlen} too small — at least /30 required")
    return v


def validate_i_param(v: str) -> str:
    """CPS injection protection."""
    if v and ("\n" in v or "\r" in v or "[" in v):
        raise ValueError("I-param must not contain newlines or '['")
    return v
```

This is an **optional** refactor — the plan works without it, but it reduces code duplication across 3 files.

---

## 3. Updated Client Schemas

### 3.1 `ClientIssueRequest` — add `server_id`

```diff
 class ClientIssueRequest(BaseModel):
     """Issue a new client config."""

     name: str = Field(...)
     user_id: str | None = Field(None, ...)
     request_id: str | None = Field(None, ...)
     dns: str | None = Field(None, ...)
     wg_allowed_ips: str | None = Field(None, ...)
     expires_at: datetime.datetime | None = Field(None, ...)
+    server_id: int | None = Field(
+        None,
+        description="Explicit server ID for admin override. "
+        "If omitted, the least-loaded server is auto-selected.",
+    )
```

### 3.2 `ClientIssueResponse` — add `server_id`, `server_name`

```diff
 class ClientIssueResponse(BaseModel):
     """Returned ONLY on initial issuance — includes secret material."""

     model_config = ConfigDict(from_attributes=True)

     id: int
     name: str
     user_id: str | None = None
+    server_id: int | None = None
+    server_name: str | None = None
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
```

### 3.3 `ClientReadResponse` — add `server_id`, `server_name`

```diff
 class ClientReadResponse(BaseModel):
     """Returned on GET — NO secret material."""

     model_config = ConfigDict(from_attributes=True)

     id: int
     name: str
     user_id: str | None = None
+    server_id: int | None = None
+    server_name: str | None = None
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
```

### 3.4 ORM → Pydantic mapping for `server_name`

The `Client` ORM model has `server_id` (FK column) and a `server` relationship (`lazy="joined"` from Day 1). The `server_name` field in Pydantic does **NOT** exist as a column on `Client` — it comes from the joined `Server.name`.

Two approaches:

**Option A: Computed property on Client model** (recommended)

```python
# app/models.py — add to Client class

@property
def server_name(self) -> str | None:
    """Derived from the joined server relationship for Pydantic mapping."""
    return self.server.name if self.server else None
```

With `from_attributes=True`, Pydantic's `model_validate()` reads Python properties, so `ClientReadResponse.model_validate(client, from_attributes=True)` will automatically pick up `server_name`.

**Option B: Manual construction in router** (fallback if relationship not always loaded)

```python
# Only if server relationship is not eager-loaded
def _client_to_read_response(client: Client) -> ClientReadResponse:
    data = {c.key: getattr(client, c.key) for c in Client.__table__.columns}
    data["server_name"] = client.server.name if client.server else None
    return ClientReadResponse(**data)
```

**Recommendation**: Option A — it's simpler, idiomatic, and the `lazy="joined"` setting from Day 1 ensures the relationship is always loaded. Update `_client_to_read_response` in `clients.py` to continue using `model_validate`:

```python
def _client_to_read_response(client: Client) -> ClientReadResponse:
    """Safe response — no private key material. Uses from_attributes for ORM mapping."""
    return ClientReadResponse.model_validate(client, from_attributes=True)
```

No change needed — the property is picked up automatically.

### 3.5 Impact on `_issue_one()` return construction

In `_issue_one()` (from Day 3), the response is built manually (not via `model_validate`) because in-memory secrets are injected. Add `server_id` and `server_name`:

```diff
     return ClientIssueResponse(
         id=client.id,
         name=client.name,
         user_id=client.user_id,
+        server_id=server.id,
+        server_name=server.name,
         vpn_ip=client.vpn_ip,
         public_key=client.public_key,
         server_public_key=server_pub,
         ...
     )
```

### 3.6 BatchIssueResponse — no changes needed

`BatchIssueResponse.issued` is `list[ClientIssueResponse]` — the new fields propagate automatically.

---

## 4. Servers CRUD Router

### 4.1 File: `app/routers/servers.py`

```python
"""Server management CRUD endpoints.

Allows creating, listing, updating, and soft-deleting AWG server entries.
Also provides sync (fetch public key, count peers) and health check actions.
"""

from __future__ import annotations

import datetime

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.auth import AuthIP
from app.database import DB
from app.logging_config import get_logger
from app.metrics import (
    SERVER_HEALTH_STATUS,
    SERVER_ACTIVE_PEERS,
    SERVER_FREE_IPS,
    SERVERS_CREATED,
    SERVERS_DELETED,
)
from app.models import AuditLog, Client, ClientStatus, Server, ServerStatus
from app.schemas import (
    PaginatedServersResponse,
    ServerCreate,
    ServerHealthResponse,
    ServerRead,
    ServerSyncResponse,
    ServerUpdate,
)

logger = get_logger(__name__)
router = APIRouter(prefix="/servers", tags=["servers"])


# ── Helpers ───────────────────────────────────────────────────────


def _server_to_read(server: Server) -> ServerRead:
    """ORM → Pydantic (never includes ssh_key_path)."""
    return ServerRead.model_validate(server, from_attributes=True)


async def _get_server_or_404(db, server_id: int) -> Server:
    """Fetch a server by ID or raise 404."""
    result = await db.execute(select(Server).where(Server.id == server_id))
    server = result.scalar_one_or_none()
    if server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Server {server_id} not found",
        )
    return server


async def _count_active_clients(db, server_id: int) -> int:
    """Count active clients on a specific server."""
    result = await db.execute(
        select(func.count(Client.id)).where(
            Client.server_id == server_id,
            Client.status == ClientStatus.active.value,
        )
    )
    return result.scalar_one()


# ── POST /api/v1/servers — Create server ─────────────────────────


@router.post(
    "",
    response_model=ServerRead,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new AWG server",
    description=(
        "Register a new AmneziaWG server. Validates field formats but does NOT "
        "test SSH connectivity synchronously (use POST /sync for that). "
        "The server starts in 'active' status and is immediately eligible "
        "for client provisioning."
    ),
)
async def create_server(
    request: Request,
    body: ServerCreate,
    db: DB,
    client_ip: AuthIP,
):
    """Create a new AWG server entry."""
    server = Server(
        **body.model_dump(),
        status=ServerStatus.active.value,
        is_active=True,
    )
    db.add(server)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        logger.warning("server creation integrity error", name=body.name, error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Server name '{body.name}' already exists",
        ) from exc

    # Audit log
    db.add(
        AuditLog(
            action="server_create",
            client_name=None,
            server_id=server.id,
            details=f"name={server.name} endpoint={server.awg_endpoint} subnet={server.subnet}",
            ip_address=client_ip,
        )
    )

    await db.commit()
    SERVERS_CREATED.inc()
    logger.info(
        "server created",
        server_id=server.id,
        server_name=server.name,
        endpoint=server.awg_endpoint,
    )
    return _server_to_read(server)


# ── GET /api/v1/servers — List servers (paginated) ───────────────


@router.get(
    "",
    response_model=PaginatedServersResponse,
    summary="List all registered servers",
    description="Paginated list of all AWG servers. Supports filtering by active status.",
)
async def list_servers(
    request: Request,
    db: DB,
    _ip: AuthIP,
    is_active: bool | None = Query(None, description="Filter by active status"),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(50, ge=1, le=200, description="Items per page"),
):
    """List all servers with optional filtering."""
    # Count total
    count_q = select(func.count(Server.id))
    if is_active is not None:
        count_q = count_q.where(Server.is_active == is_active)
    total = (await db.execute(count_q)).scalar_one()

    # Fetch page
    q = select(Server).order_by(Server.created_at.desc())
    if is_active is not None:
        q = q.where(Server.is_active == is_active)
    q = q.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(q)

    return PaginatedServersResponse(
        items=[_server_to_read(s) for s in result.scalars().all()],
        total=total,
        page=page,
        page_size=page_size,
    )


# ── GET /api/v1/servers/{server_id} — Get single server ─────────


@router.get(
    "/{server_id}",
    response_model=ServerRead,
    summary="Get server details",
    description="Retrieve a single server by ID. Never includes ssh_key_path.",
)
async def get_server(
    request: Request,
    server_id: int,
    db: DB,
    _ip: AuthIP,
):
    """Get a single server's details (NO ssh_key_path — security)."""
    server = await _get_server_or_404(db, server_id)
    return _server_to_read(server)


# ── PATCH /api/v1/servers/{server_id} — Partial update ───────────


@router.patch(
    "/{server_id}",
    response_model=ServerRead,
    summary="Partially update a server",
    description=(
        "Update one or more fields on an existing server. "
        "Only provided fields are changed (PATCH semantics). "
        "Changing subnet on a server with active clients is rejected."
    ),
)
async def update_server(
    request: Request,
    server_id: int,
    body: ServerUpdate,
    db: DB,
    client_ip: AuthIP,
):
    """Partial update of a server's configuration."""
    server = await _get_server_or_404(db, server_id)

    update_data = body.model_dump(exclude_unset=True)
    if not update_data:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No fields to update",
        )

    # Guard: don't allow subnet change if server has active clients
    if "subnet" in update_data and update_data["subnet"] != server.subnet:
        active_count = await _count_active_clients(db, server.id)
        if active_count > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot change subnet: server has {active_count} active clients. "
                "Revoke or migrate them first.",
            )

    # Guard: cross-field validation when only one of Jmin/Jmax is updated
    new_jmax = update_data.get("awg_jmax", server.awg_jmax)
    new_jmin = update_data.get("awg_jmin", server.awg_jmin)
    if new_jmax <= new_jmin:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"awg_jmax ({new_jmax}) must be > awg_jmin ({new_jmin})",
        )

    new_s1 = update_data.get("awg_s1", server.awg_s1)
    new_s2 = update_data.get("awg_s2", server.awg_s2)
    if new_s1 + 56 == new_s2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"S1 ({new_s1}) + 56 == S2 ({new_s2}): packet size collision",
        )

    # Apply updates
    for key, value in update_data.items():
        setattr(server, key, value)

    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        logger.warning("server update integrity error", server_id=server_id, error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Server name conflict",
        ) from exc

    # Audit log
    changed_fields = ", ".join(sorted(update_data.keys()))
    db.add(
        AuditLog(
            action="server_update",
            server_id=server.id,
            details=f"updated fields: {changed_fields}",
            ip_address=client_ip,
        )
    )

    await db.commit()
    logger.info(
        "server updated",
        server_id=server.id,
        server_name=server.name,
        changed_fields=changed_fields,
    )
    return _server_to_read(server)


# ── DELETE /api/v1/servers/{server_id} — Soft-delete ─────────────


@router.delete(
    "/{server_id}",
    response_model=ServerRead,
    summary="Soft-delete (decommission) a server",
    description=(
        "Mark a server as decommissioned. Rejected if the server still has active clients — "
        "revoke or migrate them first. The server row is NOT physically deleted."
    ),
)
async def delete_server(
    request: Request,
    server_id: int,
    db: DB,
    client_ip: AuthIP,
):
    """Soft-delete a server (only if no active clients)."""
    server = await _get_server_or_404(db, server_id)

    if server.status == ServerStatus.decommissioned.value:
        # Idempotent: already decommissioned — return 200
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"detail": "Server already decommissioned"},
            headers={"X-Idempotent": "true"},
        )

    # Guard: reject if active clients exist
    active_count = await _count_active_clients(db, server.id)
    if active_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot decommission server: {active_count} active clients remain. "
            "Revoke or migrate them first.",
        )

    server.status = ServerStatus.decommissioned.value
    server.is_active = False

    db.add(
        AuditLog(
            action="server_decommission",
            server_id=server.id,
            details=f"name={server.name}",
            ip_address=client_ip,
        )
    )

    await db.commit()
    SERVERS_DELETED.inc()
    logger.info("server decommissioned", server_id=server.id, server_name=server.name)
    return _server_to_read(server)


# ── POST /api/v1/servers/{server_id}/sync — Sync server state ────


@router.post(
    "/{server_id}/sync",
    response_model=ServerSyncResponse,
    summary="Sync server state",
    description=(
        "Fetch the server's public key and count active peers via the transport layer. "
        "Updates cached_public_key and last_health_check."
    ),
)
async def sync_server(
    request: Request,
    server_id: int,
    db: DB,
    client_ip: AuthIP,
):
    """Sync server: fetch public key, count peers, update cache."""
    from app.transports.factory import get_transport

    server = await _get_server_or_404(db, server_id)

    try:
        transport = get_transport(server)

        # Fetch server public key
        pub_key_output = await transport.exec_safe(
            ["awg", "show", server.awg_interface, "public-key"]
        )
        cached_public_key = pub_key_output.strip()

        # Count active peers
        peers_output = await transport.exec_safe(
            ["awg", "show", server.awg_interface, "peers"]
        )
        active_peers = len([line for line in peers_output.strip().splitlines() if line.strip()])

    except Exception as exc:
        logger.error(
            "server sync failed",
            server_id=server.id,
            server_name=server.name,
            error=str(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Failed to sync server {server.name}: {exc}",
        ) from exc

    # Calculate free IPs
    import ipaddress
    net = ipaddress.IPv4Network(server.subnet, strict=False)
    total_usable = net.num_addresses - 3  # network, broadcast, gateway
    free_ips = max(total_usable - active_peers, 0)

    # Update server cache
    now = datetime.datetime.now(datetime.UTC)
    server.cached_public_key = cached_public_key
    server.last_health_check = now

    db.add(
        AuditLog(
            action="server_sync",
            server_id=server.id,
            details=f"peers={active_peers} free_ips={free_ips} pubkey={cached_public_key[:8]}...",
            ip_address=client_ip,
        )
    )

    await db.commit()

    # Update per-server metrics
    SERVER_ACTIVE_PEERS.labels(
        server_id=str(server.id), server_name=server.name
    ).set(active_peers)
    SERVER_FREE_IPS.labels(
        server_id=str(server.id), server_name=server.name
    ).set(free_ips)

    logger.info(
        "server synced",
        server_id=server.id,
        server_name=server.name,
        active_peers=active_peers,
        free_ips=free_ips,
        cached_public_key=cached_public_key[:8],
    )

    return ServerSyncResponse(
        server_id=server.id,
        server_name=server.name,
        cached_public_key=cached_public_key,
        active_peers=active_peers,
        free_ips=free_ips,
        synced_at=now,
    )


# ── POST /api/v1/servers/{server_id}/health — Health check ───────


@router.post(
    "/{server_id}/health",
    response_model=ServerHealthResponse,
    summary="Run health check on a server",
    description=(
        "Test SSH/Docker connectivity, verify AWG container is running, "
        "count peers, check IP pool availability."
    ),
)
async def health_check_server(
    request: Request,
    server_id: int,
    db: DB,
    client_ip: AuthIP,
):
    """Run a health check against a specific server."""
    from app.transports.factory import get_transport
    import ipaddress

    server = await _get_server_or_404(db, server_id)

    container_running = False
    active_peers = 0
    free_ips = 0
    error_msg = None
    health_status = "ok"

    try:
        transport = get_transport(server)

        # Check container is alive
        container_running = await transport.is_alive()

        if container_running:
            # Count peers
            peers_output = await transport.exec_safe(
                ["awg", "show", server.awg_interface, "peers"]
            )
            active_peers = len([
                line for line in peers_output.strip().splitlines() if line.strip()
            ])

            # Calculate free IPs
            net = ipaddress.IPv4Network(server.subnet, strict=False)
            total_usable = net.num_addresses - 3
            free_ips = max(total_usable - active_peers, 0)
        else:
            health_status = "degraded"
            error_msg = "AWG container is not running"

    except Exception as exc:
        health_status = "unreachable"
        error_msg = f"Transport error: {exc}"
        logger.error(
            "server health check failed",
            server_id=server.id,
            server_name=server.name,
            error=str(exc),
        )

    # Update server last_health_check timestamp
    now = datetime.datetime.now(datetime.UTC)
    server.last_health_check = now
    await db.commit()

    # Update per-server Prometheus gauges
    _health_value = 1.0 if health_status == "ok" else (0.5 if health_status == "degraded" else 0.0)
    SERVER_HEALTH_STATUS.labels(
        server_id=str(server.id), server_name=server.name
    ).set(_health_value)
    SERVER_ACTIVE_PEERS.labels(
        server_id=str(server.id), server_name=server.name
    ).set(active_peers)
    SERVER_FREE_IPS.labels(
        server_id=str(server.id), server_name=server.name
    ).set(free_ips)

    logger.info(
        "server health check completed",
        server_id=server.id,
        server_name=server.name,
        status=health_status,
        container_running=container_running,
        active_peers=active_peers,
        free_ips=free_ips,
    )

    return ServerHealthResponse(
        server_id=server.id,
        server_name=server.name,
        status=health_status,
        is_active=server.is_active,
        container_running=container_running,
        active_peers=active_peers,
        free_ips=free_ips,
        cached_public_key=server.cached_public_key,
        last_health_check=now,
        error=error_msg,
    )
```

### 4.2 Key Design Decisions

| Decision | Rationale |
|---|---|
| `POST` for create, `PATCH` for update | Standard REST. POST = new resource, PATCH = partial update. Not PUT (would require all fields). |
| `DELETE` is soft-delete | Hard deletion would orphan FK references in `clients` and `audit_log`. Set `status=decommissioned`, `is_active=False`. |
| Delete rejected if active clients exist | `ondelete="RESTRICT"` in `Client.server_id` FK enforces this at DB level too, but checking at app layer gives a better error message. |
| `POST /sync` and `POST /health` are separate | Sync actively updates `cached_public_key` (write operation). Health is a lightweight probe. Sync is called manually after deploying a new server; health is called periodically or on demand. |
| `get_transport` imported inside endpoint functions | Avoids circular imports with `app.transports.factory` which imports `Server` model. Lazy import is a common pattern in FastAPI routers. |
| `_server_to_read()` helper | Mirrors `_client_to_read_response()` pattern from `clients.py`. Ensures `ssh_key_path` is never leaked — `ServerRead` simply doesn't have the field. |
| Cross-field validation in `update_server` endpoint | `ServerUpdate` model_validator only fires when both fields are provided. The endpoint must also validate cross-field constraints when one field is updated against the existing DB value (e.g., updating `awg_jmin` with existing `awg_jmax`). |

---

## 5. Registration in main.py

### 5.1 Diff

```diff
 # ── API v1 router ────────────────────────────────────────────────
-from app.routers import audit, clients, health  # noqa: E402
+from app.routers import audit, clients, health, servers  # noqa: E402
 from app.routers.health import ping_router  # noqa: E402

 app.include_router(ping_router)  # unauthenticated liveness probe at /ping
 app.include_router(health.router, prefix="/api/v1")
 app.include_router(clients.router, prefix="/api/v1")
 app.include_router(audit.router, prefix="/api/v1")
+app.include_router(servers.router, prefix="/api/v1")
```

### 5.2 Router Registration Order

Servers router is registered last because its routes (`/api/v1/servers/*`) don't overlap with existing routes. Order doesn't affect functionality with distinct prefixes, but placing the most commonly called routers first can marginally speed up route matching in production.

---

## 6. Updated Health Endpoint

### 6.1 Goal

- Keep existing `/api/v1/health` for backward compatibility (aggregate health)
- Add optional `?server_id=N` query parameter for per-server health
- Use the transport layer to check each server's health rather than local Docker only

### 6.2 Updated `app/routers/health.py`

```python
"""Health-check endpoint with DB connectivity and multi-server support."""

from __future__ import annotations

import ipaddress

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text

from app.auth import AuthIP
from app.database import DB
from app.logging_config import get_logger
from app.models import Client, ClientStatus, Server, ServerStatus
from app.schemas import HealthResponse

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
    server_id: int | None = Query(
        None,
        description="Optional server ID for per-server health. "
        "If omitted, returns aggregate health across all active servers.",
    ),
):
    """Health endpoint — aggregate or per-server.

    Aggregate mode (no server_id):
    - DB connectivity check
    - Total active peers and free IPs summed across all active servers
    - Container status = True if at least one server's transport is reachable

    Per-server mode (server_id=N):
    - DB connectivity + specific server transport check
    """
    # DB health check
    db_ok = False
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        logger.error("database health check failed")

    if server_id is not None:
        # ── Per-server health ──
        return await _single_server_health(db, server_id, db_ok)

    # ── Aggregate health ──
    return await _aggregate_health(db, db_ok)


async def _single_server_health(db, server_id: int, db_ok: bool) -> HealthResponse:
    """Health check for a single server via transport layer."""
    from app.transports.factory import get_transport
    from fastapi import HTTPException, status

    result = await db.execute(select(Server).where(Server.id == server_id))
    server = result.scalar_one_or_none()
    if server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Server {server_id} not found",
        )

    container_running = False
    active_peers = 0
    free_ips = 0

    try:
        transport = get_transport(server)
        container_running = await transport.is_alive()

        if container_running:
            peers_output = await transport.exec_safe(
                ["awg", "show", server.awg_interface, "peers"]
            )
            active_peers = len([
                line for line in peers_output.strip().splitlines() if line.strip()
            ])

            net = ipaddress.IPv4Network(server.subnet, strict=False)
            total_usable = net.num_addresses - 3
            free_ips = max(total_usable - active_peers, 0)
    except Exception:
        logger.error("health check failed for server", server_id=server_id)

    return HealthResponse(
        status="ok" if (container_running and db_ok) else "degraded",
        container_running=container_running,
        active_peers=active_peers,
        free_ips=free_ips,
        db_ok=db_ok,
    )


async def _aggregate_health(db, db_ok: bool) -> HealthResponse:
    """Aggregate health across all active servers.

    Uses DB-based counts for reliability (doesn't require transport
    connectivity to all servers just for the health probe).
    """
    # Count active peers from DB (active clients across all servers)
    active_result = await db.execute(
        select(func.count(Client.id)).where(
            Client.status == ClientStatus.active.value
        )
    )
    total_active_peers = active_result.scalar_one()

    # Calculate total free IPs across all active servers
    servers_result = await db.execute(
        select(Server.id, Server.subnet).where(
            Server.is_active.is_(True),
            Server.status == ServerStatus.active.value,
        )
    )
    total_free = 0
    any_server_exists = False
    for row in servers_result.all():
        any_server_exists = True
        net = ipaddress.IPv4Network(row.subnet, strict=False)
        total_usable = net.num_addresses - 3
        # Count active clients on this server
        server_active = (
            await db.execute(
                select(func.count(Client.id)).where(
                    Client.server_id == row.id,
                    Client.status == ClientStatus.active.value,
                )
            )
        ).scalar_one()
        total_free += max(total_usable - server_active, 0)

    # container_running = True if at least one active server exists
    # (actual transport checks are expensive; use /health?server_id=N for per-server)
    container_running = any_server_exists

    return HealthResponse(
        status="ok" if (any_server_exists and db_ok) else "degraded",
        container_running=container_running,
        active_peers=total_active_peers,
        free_ips=total_free,
        db_ok=db_ok,
    )
```

### 6.3 Backward Compatibility

| Before | After |
|---|---|
| `GET /health` returns single Docker container status | `GET /health` returns aggregate across all DB servers |
| `container_running` = Docker exec result | `container_running` = at least one active server exists |
| `active_peers` from `awg show` | `active_peers` from DB (active client count) |
| `free_ips` from single subnet | `free_ips` summed across all server subnets |

The response schema (`HealthResponse`) is **unchanged** — existing monitoring integrations continue working. The `?server_id=N` parameter is purely additive.

### 6.4 Future Enhancement

Consider adding a `HealthAggregateResponse` with a `servers: list[ServerHealthResponse]` field for dashboards that need per-server breakdown in a single call. This is **not** part of Day 4 to keep the scope contained.

---

## 7. Updated Metrics with Per-Server Labels

### 7.1 New and Modified Metrics in `app/metrics.py`

```python
# ── Per-server gauges (new) ───────────────────────────────────────

SERVER_ACTIVE_PEERS = Gauge(
    "vpn_server_active_peers",
    "Active peers on a specific server",
    ["server_id", "server_name"],
)

SERVER_FREE_IPS = Gauge(
    "vpn_server_free_ips",
    "Free IP addresses on a specific server",
    ["server_id", "server_name"],
)

SERVER_HEALTH_STATUS = Gauge(
    "vpn_server_health_status",
    "Server health status (1.0=ok, 0.5=degraded, 0.0=unreachable)",
    ["server_id", "server_name"],
)

SERVER_CAPACITY = Gauge(
    "vpn_server_capacity",
    "Max client capacity of a server",
    ["server_id", "server_name"],
)

# ── Operational counters (new) ────────────────────────────────────

SERVERS_CREATED = Counter(
    "vpn_servers_created_total",
    "Total number of servers registered",
)

SERVERS_DELETED = Counter(
    "vpn_servers_decommissioned_total",
    "Total number of servers decommissioned",
)

# ── Per-server client counters (new) ─────────────────────────────

CLIENTS_ISSUED_PER_SERVER = Counter(
    "vpn_clients_issued_per_server_total",
    "Clients issued per server",
    ["server_id", "server_name"],
)

CLIENTS_REVOKED_PER_SERVER = Counter(
    "vpn_clients_revoked_per_server_total",
    "Clients revoked per server",
    ["server_id", "server_name"],
)
```

### 7.2 Transition Plan: Old → New

| Old metric (keep) | New per-server metric | Relationship |
|---|---|---|
| `vpn_clients_active` | `vpn_server_active_peers{server_id, server_name}` | Old = sum of all new |
| `vpn_ip_pool_available` | `vpn_server_free_ips{server_id, server_name}` | Old = sum of all new |
| `vpn_clients_issued_total` | `vpn_clients_issued_per_server_total{...}` | Old = sum of all new |
| `vpn_clients_revoked_total` | `vpn_clients_revoked_per_server_total{...}` | Old = sum of all new |
| (none) | `vpn_server_health_status{...}` | New |
| (none) | `vpn_server_capacity{...}` | New |
| (none) | `vpn_servers_created_total` | New (no labels) |
| (none) | `vpn_servers_decommissioned_total` | New (no labels) |

**Old metrics are NOT removed** — they continue to work as aggregates for existing Grafana dashboards and alert rules. New per-server metrics provide drill-down capability.

### 7.3 Updated `refresh_gauges()` in `app/metrics.py`

```python
async def refresh_gauges() -> None:
    """Query the DB and update gauge values — both aggregate and per-server."""
    from app.config import settings
    from app.database import async_session, engine
    from app.models import Client, ClientStatus, Server, ServerStatus

    try:
        async with async_session() as db:
            # ── Aggregate client counts (existing) ────────────────
            result = await db.execute(
                select(Client.status, func.count(Client.id)).group_by(Client.status)
            )
            status_counts: dict[str, int] = dict(result.all())

            active_count = status_counts.get(ClientStatus.active.value, 0)
            revoked_count = status_counts.get(ClientStatus.revoked.value, 0)
            expired_count = status_counts.get(ClientStatus.expired.value, 0)

            CLIENTS_ACTIVE.set(active_count)
            CLIENTS_BY_STATUS.labels(status="active").set(active_count)
            CLIENTS_BY_STATUS.labels(status="revoked").set(revoked_count)
            CLIENTS_BY_STATUS.labels(status="expired").set(expired_count)

            # ── Per-server metrics (new) ──────────────────────────
            servers_result = await db.execute(
                select(Server).where(Server.status != ServerStatus.decommissioned.value)
            )
            servers = servers_result.scalars().all()

            total_free = 0
            for server in servers:
                sid = str(server.id)
                sname = server.name

                # Active clients on this server
                server_active = (
                    await db.execute(
                        select(func.count(Client.id)).where(
                            Client.server_id == server.id,
                            Client.status == ClientStatus.active.value,
                        )
                    )
                ).scalar_one()

                SERVER_ACTIVE_PEERS.labels(server_id=sid, server_name=sname).set(server_active)
                SERVER_CAPACITY.labels(server_id=sid, server_name=sname).set(server.capacity)

                # Free IPs
                import ipaddress
                net = ipaddress.IPv4Network(server.subnet, strict=False)
                total_usable = net.num_addresses - 3
                free = max(total_usable - server_active, 0)
                SERVER_FREE_IPS.labels(server_id=sid, server_name=sname).set(free)
                total_free += free

            # Aggregate IP pool
            IP_POOL_AVAILABLE.set(total_free)
            if servers:
                # Total pool = sum of all server capacities
                total_pool = sum(
                    ipaddress.IPv4Network(s.subnet, strict=False).num_addresses - 3
                    for s in servers
                )
                IP_POOL_TOTAL.set(total_pool)

        # DB pool metrics (unchanged)
        pool = engine.pool
        if hasattr(pool, "checkedout"):
            DB_POOL_CHECKED_OUT.set(pool.checkedout())
            DB_POOL_OVERFLOW.set(pool.overflow())
            DB_POOL_CHECKEDIN.set(pool.checkedin())

        GAUGE_REFRESH_LAST_SUCCESS.set(time.time())
    except Exception:
        GAUGE_REFRESH_ERRORS.inc()
        logger.warning("metrics_gauge_refresh_failed", exc_info=True)
```

### 7.4 Metric Usage in Routers

When issuing/revoking a client, increment both aggregate and per-server counters:

```python
# In clients.py — after successful issue:
CLIENTS_ISSUED.inc()
CLIENTS_ISSUED_PER_SERVER.labels(
    server_id=str(server.id), server_name=server.name
).inc()

# In clients.py — after successful revoke:
CLIENTS_REVOKED.inc()
if client.server:
    CLIENTS_REVOKED_PER_SERVER.labels(
        server_id=str(client.server.id), server_name=client.server.name
    ).inc()
```

### 7.5 Stale Label Cleanup

When a server is decommissioned, its per-server gauge labels become stale. Prometheus handles this via metric expiry (`honor_labels: true` in scrape config), but for clean dashboards:

```python
# In servers.py — after decommissioning server:
def _clear_server_metrics(server: Server) -> None:
    """Remove per-server gauge labels after decommission."""
    labels = {"server_id": str(server.id), "server_name": server.name}
    for gauge in (SERVER_ACTIVE_PEERS, SERVER_FREE_IPS, SERVER_HEALTH_STATUS, SERVER_CAPACITY):
        try:
            gauge.remove(*labels.values())
        except KeyError:
            pass  # label combination never set — OK
```

---

## 8. Updated Audit Router

### 8.1 Diff — Add `server_id` Filter

```diff
 @router.get("", response_model=PaginatedAuditResponse)
 async def list_audit(
     db: DB,
     _ip: AuthIP,
+    server_id: int | None = Query(None, description="Filter by server ID"),
     page: int = Query(1, ge=1, description="Page number"),
     page_size: int = Query(50, ge=1, le=200, description="Items per page"),
 ):
     """Return paginated audit log entries."""
-    total_result = await db.execute(select(func.count(AuditLog.id)))
+    # Count total (with optional server_id filter)
+    count_q = select(func.count(AuditLog.id))
+    if server_id is not None:
+        count_q = count_q.where(AuditLog.server_id == server_id)
+    total_result = await db.execute(count_q)
     total = total_result.scalar_one()

     # Fetch page
-    result = await db.execute(
-        select(AuditLog)
-        .order_by(AuditLog.created_at.desc())
-        .offset((page - 1) * page_size)
-        .limit(page_size)
-    )
+    q = select(AuditLog).order_by(AuditLog.created_at.desc())
+    if server_id is not None:
+        q = q.where(AuditLog.server_id == server_id)
+    q = q.offset((page - 1) * page_size).limit(page_size)
+    result = await db.execute(q)
     rows = result.scalars().all()
     items = [AuditLogItem.model_validate(r, from_attributes=True) for r in rows]
     return PaginatedAuditResponse(
         items=items,
         total=total,
         page=page,
         page_size=page_size,
     )
```

### 8.2 AuditLogItem Schema Update

Optionally add `server_id` to the audit response schema:

```diff
 class AuditLogItem(BaseModel):
     model_config = ConfigDict(from_attributes=True)

     id: int
     action: str
     client_name: str | None = None
+    server_id: int | None = None
     details: str | None = None
     ip_address: str | None = None
     created_at: datetime.datetime
```

This is backward-compatible — existing consumers can ignore the new field.

---

## 9. OpenAPI Documentation

### 9.1 Tags in `app/main.py`

```python
app = FastAPI(
    title="AmneziaWG Provisioning API",
    description=(
        "REST API for mass-provisioning AmneziaWG 2.0 client configurations. "
        "Supports multi-server management, zero-knowledge key handling, "
        "and per-server metrics."
    ),
    version="1.1.0",  # bumped from 1.0.0 for multi-server
    openapi_tags=[
        {
            "name": "clients",
            "description": "Client provisioning: issue, revoke, list, batch-issue. "
            "Configs are generated in memory and returned once (zero-knowledge).",
        },
        {
            "name": "servers",
            "description": "AWG server management: register, configure, decommission, "
            "sync state, and health-check servers.",
        },
        {
            "name": "health",
            "description": "Liveness/readiness probes and aggregate health status.",
        },
        {
            "name": "audit",
            "description": "Audit log with pagination and filtering by server.",
        },
    ],
    # ... rest unchanged
)
```

### 9.2 Example Values in Schemas

Pydantic `Field(examples=[...])` and `model_config = ConfigDict(json_schema_extra={...})` provide inline examples in the OpenAPI spec:

```python
class ServerCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "name": "eu-west-1",
                    "ssh_host": "10.0.0.5",
                    "awg_endpoint": "vpn-eu.example.com:443",
                    "subnet": "10.8.1.0/24",
                    "capacity": 253,
                }
            ]
        }
    )
    # ... fields ...
```

### 9.3 Response Examples in Router Decorators

```python
@router.post(
    "",
    response_model=ServerRead,
    status_code=status.HTTP_201_CREATED,
    responses={
        201: {"description": "Server registered successfully"},
        409: {"description": "Server name already exists"},
        422: {"description": "Validation error (field format, cross-field constraint)"},
    },
)
```

---

## 10. SOLID Analysis

### 10.1 Single Responsibility Principle (SRP)

| Component | Responsibility |
|---|---|
| `app/schemas.py` — `ServerCreate/Update/Read` | Validation and serialization of server data |
| `app/routers/servers.py` | HTTP-level server CRUD orchestration |
| `app/models.py` — `Server` | ORM mapping and DB constraints |
| `app/transports/` | SSH/Docker communication abstraction |
| `app/metrics.py` | Prometheus metric definitions and refresh logic |

Each module has a single axis of change. Router changes don't require schema changes unless fields change. Transport layer changes don't affect the router layer.

### 10.2 Open/Closed Principle (OCP)

- **New server types**: Adding a new transport type (e.g., Kubernetes-based AWG) requires only implementing the `ServerTransport` protocol — no changes to routers or schemas.
- **New health checks**: Adding a new health check dimension (e.g., disk space) requires only updating the health endpoint — schemas can add optional fields without breaking existing consumers.
- **New server fields**: Adding a field to `Server` model requires updating `ServerCreate/Read/Update`, but **not** the router logic (thanks to `model_dump()`/`model_validate()` pattern).

### 10.3 Liskov Substitution Principle (LSP)

- `ServerCreate` and `ServerUpdate` share validator logic but are NOT inheritance-related. `ServerUpdate` has all-optional fields — a valid `ServerCreate` is NOT a valid `ServerUpdate` and vice versa. This is correct: they serve different purposes (POST vs PATCH).
- `ServerRead.model_validate(server, from_attributes=True)` works for any `Server` ORM object regardless of its `status` — no LSP violations.

### 10.4 Interface Segregation Principle (ISP)

- Clients of the server API only see `ServerRead` — they don't need to know about `ssh_key_path` or transport details.
- The transport protocol (`ServerTransport`) exposes only the 7 methods needed — not the full `asyncssh` or `docker` API surface.
- Per-server metrics use separate labeled gauges — consumers can subscribe to just the metrics they need.

### 10.5 Dependency Inversion Principle (DIP)

- Router depends on `ServerTransport` protocol (abstraction), not on `SSHDockerTransport` or `DockerLocalTransport` (concrete).
- `get_transport(server)` factory resolves the concrete transport at runtime — routers neither know nor care about the transport implementation.
- DB session injected via `DB` annotated dependency — router doesn't create sessions directly.

---

## 11. Security Considerations

### 11.1 `ssh_key_path` Protection

| Layer | Protection |
|---|---|
| Schema (Pydantic) | `ServerRead` does NOT include `ssh_key_path` field — cannot be leaked via API response |
| Schema (Pydantic) | `ServerCreate.ssh_key_path` validated: must be absolute, no `..` traversal |
| DB | `ssh_key_path` is stored as `String(512)` — the path, never the key content |
| Transport | SSH key file is read by `asyncssh` at connection time — key material never enters app memory beyond transport use |
| Audit | Server create/update audit logs do NOT include `ssh_key_path` in `details` field |

### 11.2 SSH Key File Existence Check

Validating that `ssh_key_path` exists on the filesystem at creation time is **not recommended** in the schema validator because:

1. The API host's filesystem is checked, but the key may be deployed later (e.g., Ansible → API restart)
2. Schema validators should be pure (no I/O side effects)

Instead, existence is checked at **first use** (during `sync` or `health` operations). If the key file is missing, the transport layer raises a clear error.

### 11.3 Authorization

All server management endpoints use the **same** `AuthIP` dependency as client endpoints:

- `API_BEARER_TOKEN` (single shared token for v1)
- `AUTH_IP_ALLOWLIST_CSV` restricts which IPs can call the API

**Future consideration**: role-based access control (RBAC) with separate tokens for `admin` (server management) vs `operator` (client provisioning). This is out of scope for Day 4 but should be planned for before production multi-server deployment.

### 11.4 `ServerRead` NEVER Exposes `ssh_key_path`

This is the **most critical security invariant** of the servers API. It is enforced structurally:

```python
class ServerRead(BaseModel):
    # 30+ fields listed explicitly
    # ssh_key_path: INTENTIONALLY ABSENT
    ...
```

Because Pydantic's `model_validate(server, from_attributes=True)` only reads fields that exist in the schema, `ssh_key_path` is silently dropped. This is the same pattern used for `ClientReadResponse` not including `private_key`.

**Test enforcement**:

```python
def test_server_read_excludes_ssh_key_path():
    """Security: ServerRead must NEVER include ssh_key_path."""
    assert "ssh_key_path" not in ServerRead.model_fields
```

### 11.5 Input Validation Summary

| Field | Validation | Rejects |
|---|---|---|
| `name` | `^[a-zA-Z0-9][a-zA-Z0-9._-]*$` | Injection, path traversal |
| `ssh_host` | IPv4 or hostname regex | Shell injection via hostname |
| `ssh_key_path` | Absolute path, no `..` | Path traversal attacks |
| `subnet` | `IPv4Network(strict=False)`, ≥ /30 | Invalid CIDR, tiny subnets |
| `awg_endpoint` | `host:port` regex, port 1–65535 | Malformed endpoints |
| `awg_interface` | `^[a-zA-Z][a-zA-Z0-9_-]*$` | Command injection via interface name |
| `awg_h1–h4` | Same as config.py validator | Invalid magic values, reserved WG types |
| `awg_i1–i5` | No newlines, no `[` | Config file injection |
| Cross-field | Jmax > Jmin, S1+56 ≠ S2 | Packet size collisions |

---

## 12. Error Handling Patterns

### 12.1 Standard HTTP Error Codes

| Scenario | Code | Detail | Pattern |
|---|---|---|---|
| Server not found | 404 | `Server {id} not found` | `raise HTTPException(status_code=404, detail=...)` |
| Name conflict on create/update | 409 | `Server name '{name}' already exists` | Catch `IntegrityError` → `rollback()` → `HTTPException(409)` |
| Delete with active clients | 409 | `Cannot decommission: {N} active clients remain` | Check count before status change |
| Subnet change with active clients | 409 | `Cannot change subnet: {N} active clients` | Check count in PATCH handler |
| Already decommissioned (idempotent) | 200 | `Server already decommissioned` | `JSONResponse(200, headers={"X-Idempotent": "true"})` |
| Transport/SSH failure on sync | 503 | `Failed to sync server {name}: {error}` | `raise HTTPException(503, ...)` |
| Transport failure on health | 200 ✱ | Returns `ServerHealthResponse` with `status="unreachable"` | **NOT** an HTTPException — health endpoint reports status, doesn't fail |
| No fields in PATCH body | 422 | `No fields to update` | Check `model_dump(exclude_unset=True)` emptiness |
| Cross-field validation fail in PATCH | 422 | `awg_jmax must be > awg_jmin` | Validate new value against existing DB value |
| Empty subnet (pool exhausted) | 503 | `IP pool exhausted on server {name}` | Same as Day 3 |

✱ **Important distinction**: The `POST /health` endpoint returns `ServerHealthResponse` with `status="unreachable"` and `error="..."` — it does **NOT** raise an HTTPException. The health check endpoint's job is to *report* health, not to fail when things are unhealthy. This matches the existing `/api/v1/health` behavior which returns `"status": "degraded"` rather than 5xx.

### 12.2 Error Flow for `POST /sync` vs `POST /health`

```
POST /sync → transport error → HTTPException(503)    # sync is an ACTION — failure = error
POST /health → transport error → 200 + status=unreachable  # health is a PROBE — failure = data point
```

### 12.3 IntegrityError Handling Pattern

```python
try:
    await db.flush()
except IntegrityError as exc:
    await db.rollback()
    logger.warning("server creation integrity error", name=body.name, error=str(exc))
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"Server name '{body.name}' already exists",
    ) from exc
```

This mirrors the existing pattern in `clients.py` for duplicate name conflicts.

---

## 13. Cross-File Dependency Map

| When editing… | Must also update… |
|---|---|
| `app/schemas.py` (new Server schemas) | `app/routers/servers.py` (imports), `app/main.py` (tags), tests |
| `app/schemas.py` (Client schema changes) | `app/routers/clients.py` (response construction), tests |
| `app/models.py` (`Server.server_name` property) | Nothing — picked up by `from_attributes=True` |
| `app/routers/servers.py` (new file) | `app/main.py` (import + include_router), `tests/conftest.py` (mocks) |
| `app/metrics.py` (new gauges/counters) | `app/routers/servers.py` (imports), `app/routers/clients.py` (per-server increments), `app/metrics.py` (refresh_gauges) |
| `app/routers/health.py` (refactor) | Tests for health endpoint |
| `app/routers/audit.py` (server_id filter) | `app/schemas.py` (AuditLogItem), tests |

---

## 14. Test Strategy

### 14.1 New Test File: `tests/test_api_servers.py`

```python
"""Tests for server CRUD endpoints.

All tests use in-memory SQLite + mocked transport layer.
No Docker or SSH connectivity required.
"""

# Env vars set BEFORE app import (per testing.instructions.md)
# conftest.py handles this

@pytest.mark.asyncio
async def test_create_server(client, auth_headers):
    """POST /api/v1/servers — happy path."""
    payload = {
        "name": "test-server-1",
        "ssh_host": "10.0.0.5",
        "awg_endpoint": "vpn.test.com:443",
        "subnet": "10.8.1.0/24",
    }
    resp = await client.post("/api/v1/servers", json=payload, headers=auth_headers)
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "test-server-1"
    assert "ssh_key_path" not in data  # Security invariant!


@pytest.mark.asyncio
async def test_create_server_duplicate_name(client, auth_headers):
    """POST /api/v1/servers — 409 on duplicate name."""
    payload = {"name": "dupe", "ssh_host": "10.0.0.5", "awg_endpoint": "vpn.test.com:443", "subnet": "10.8.1.0/24"}
    await client.post("/api/v1/servers", json=payload, headers=auth_headers)
    resp = await client.post("/api/v1/servers", json=payload, headers=auth_headers)
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_list_servers_paginated(client, auth_headers):
    """GET /api/v1/servers — paginated response."""
    # Create 3 servers, request page_size=2
    for i in range(3):
        await client.post("/api/v1/servers", json={
            "name": f"srv-{i}", "ssh_host": "10.0.0.5",
            "awg_endpoint": "vpn.test.com:443", "subnet": f"10.8.{i}.0/24",
        }, headers=auth_headers)
    resp = await client.get("/api/v1/servers?page=1&page_size=2", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 3
    assert len(data["items"]) == 2


@pytest.mark.asyncio
async def test_get_server_404(client, auth_headers):
    """GET /api/v1/servers/999 — 404."""
    resp = await client.get("/api/v1/servers/999", headers=auth_headers)
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_update_server_partial(client, auth_headers):
    """PATCH /api/v1/servers/{id} — partial update."""
    create_resp = await client.post("/api/v1/servers", json={
        "name": "patch-test", "ssh_host": "10.0.0.5",
        "awg_endpoint": "vpn.test.com:443", "subnet": "10.8.1.0/24",
    }, headers=auth_headers)
    server_id = create_resp.json()["id"]
    resp = await client.patch(f"/api/v1/servers/{server_id}", json={"capacity": 100}, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["capacity"] == 100


@pytest.mark.asyncio
async def test_delete_server_with_active_clients_409(client, auth_headers, mock_wg, db_session_factory):
    """DELETE /api/v1/servers/{id} — 409 when active clients exist."""
    # Create server, issue a client on it, then try to delete
    # ... (requires seeding a server_id on the client)


@pytest.mark.asyncio
async def test_delete_server_idempotent(client, auth_headers):
    """DELETE already-decommissioned server returns 200 + X-Idempotent."""
    create_resp = await client.post("/api/v1/servers", json={
        "name": "dead-srv", "ssh_host": "10.0.0.5",
        "awg_endpoint": "vpn.test.com:443", "subnet": "10.8.1.0/24",
    }, headers=auth_headers)
    server_id = create_resp.json()["id"]
    await client.delete(f"/api/v1/servers/{server_id}", headers=auth_headers)
    resp = await client.delete(f"/api/v1/servers/{server_id}", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.headers.get("X-Idempotent") == "true"


def test_server_read_excludes_ssh_key_path():
    """Security: ServerRead must NEVER include ssh_key_path."""
    from app.schemas import ServerRead
    assert "ssh_key_path" not in ServerRead.model_fields
```

### 14.2 Updated `conftest.py` — Transport Mocks

```python
# Add to _wg_mocks dict in conftest.py:
_transport_mocks = {
    "get_transport": AsyncMock(),
}

# Patch target: app.routers.servers.get_transport
# (import location, NOT definition location — per testing.instructions.md)
```

For the sync/health endpoints, mock the transport factory:

```python
@pytest.fixture
def mock_transport():
    """Mock ServerTransport for sync/health tests."""
    transport = AsyncMock()
    transport.is_alive.return_value = True
    transport.exec_safe.return_value = "mock_public_key_abcdef1234\n"
    with patch("app.routers.servers.get_transport", return_value=transport):
        yield transport
```

### 14.3 Updated Schema Tests in `tests/test_unit_schemas.py`

```python
def test_server_create_invalid_ssh_host():
    with pytest.raises(ValidationError):
        ServerCreate(name="test", ssh_host="not a valid host!!", ...)

def test_server_create_relative_ssh_key_path():
    with pytest.raises(ValidationError):
        ServerCreate(name="test", ssh_host="10.0.0.1", ssh_key_path="relative/path", ...)

def test_server_create_subnet_too_small():
    with pytest.raises(ValidationError):
        ServerCreate(name="test", ssh_host="10.0.0.1", subnet="10.0.0.0/31", ...)

def test_server_create_jmax_le_jmin():
    with pytest.raises(ValidationError):
        ServerCreate(name="test", ssh_host="10.0.0.1", awg_jmin=500, awg_jmax=100, ...)

def test_server_update_empty_body():
    """ServerUpdate with no fields set should have all None values."""
    update = ServerUpdate()
    assert update.model_dump(exclude_unset=True) == {}
```

### 14.4 Test Count Estimate

| Test file | New tests | Focus |
|---|---|---|
| `test_api_servers.py` | ~15 | CRUD happy path, validation errors, 409/404/503 |
| `test_unit_schemas.py` | ~10 | ServerCreate/Update validators, security invariants |
| `test_api_clients.py` | ~3 | Verify server_id/server_name in issue/read responses |
| `test_api_basic.py` | ~2 | Health endpoint with server_id param |
| **Total** | **~30** | |

---

## 15. Migration Checklist

### 15.1 Implementation Order

```
1. [ ] app/validators.py (optional) — shared validation functions
2. [ ] app/schemas.py — add Server schemas + update Client schemas
3. [ ] app/models.py — add server_name property to Client
4. [ ] app/metrics.py — add per-server gauges/counters, update refresh_gauges()
5. [ ] app/routers/servers.py — new file, full CRUD + sync + health
6. [ ] app/routers/health.py — refactor for multi-server aggregate + per-server
7. [ ] app/routers/audit.py — add server_id query filter
8. [ ] app/routers/clients.py — add per-server metric increments
9. [ ] app/main.py — register servers router, update OpenAPI tags
10. [ ] tests/test_api_servers.py — new file
11. [ ] tests/test_unit_schemas.py — server schema validators
12. [ ] tests/conftest.py — transport mocks
13. [ ] tests/test_api_clients.py — verify server_id in responses
14. [ ] tests/test_api_basic.py — health endpoint with server_id
```

### 15.2 Pre-Merge Verification

```bash
# Run full test suite
python -m pytest tests/ -v --tb=short

# Check for import errors (especially circular)
python -c "from app.routers.servers import router; print('OK')"

# Verify OpenAPI spec generates correctly
python -c "from app.main import app; import json; print(json.dumps(app.openapi(), indent=2))" | head -50

# Verify no ssh_key_path in any GET response
grep -r "ssh_key_path" app/schemas.py  # should ONLY appear in ServerCreate and ServerUpdate, NEVER in ServerRead

# Check metrics register without collisions
python -c "from app.metrics import *; print('Metrics OK')"
```

### 15.3 Backward Compatibility

| Endpoint | Change | Breaking? |
|---|---|---|
| `GET /health` | Aggregate instead of single Docker | No — same schema, different internal source |
| `GET /health?server_id=N` | New param | No — additive |
| `POST /api/v1/clients/issue` response | `+server_id, +server_name` | No — additive fields |
| `GET /api/v1/clients` response items | `+server_id, +server_name` | No — additive fields |
| `GET /api/v1/audit` | `+server_id` param | No — additive |
| `GET /api/v1/audit` response items | `+server_id` | No — additive |
| `/metrics` | New per-server metrics | No — additive, old metrics unchanged |
| `POST /api/v1/clients/issue` request | `+server_id` | No — optional field |
| All new `/api/v1/servers/*` | New routes | No — new prefix |

**Zero breaking changes** — all existing API consumers continue working unchanged.
