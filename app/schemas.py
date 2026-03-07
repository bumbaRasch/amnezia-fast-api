"""Pydantic schemas for request / response bodies.

Security: strict regex on name field to prevent path traversal and injection.
Separate response models: IssueResponse includes secrets, ReadResponse does not.
ServerRead never exposes ssh_key_path — security invariant.
"""

from __future__ import annotations

import datetime
import ipaddress
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Strict safe pattern for client names: letters, digits, hyphens, underscores, dots
_SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")

# ── Shared regexes for server field validation ────────────────────
_HOSTNAME_RE = re.compile(r"^(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.[A-Za-z0-9-]{1,63})*$")
_IPV4_RE = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$")
_SAFE_SERVER_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
_IFACE_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")
_ENDPOINT_RE = re.compile(r"^[a-zA-Z0-9._-]+:\d{1,5}$")
_H_MAX = 4_294_967_295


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
    server_name: str | None = None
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
    server_name: str | None = None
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


# ── Shared validators (used by ServerCreate + ServerUpdate) ───────


def _validate_h_value_str(v: str) -> str:
    """Validate AWG H-param value (decimal, hex, or N-M range)."""
    parts = v.split("-", 1)
    try:
        lo = (
            int(parts[0].strip(), 16)
            if parts[0].strip().startswith(("0x", "0X"))
            else int(parts[0].strip())
        )
        hi = (
            (
                int(parts[1].strip(), 16)
                if parts[1].strip().startswith(("0x", "0X"))
                else int(parts[1].strip())
            )
            if len(parts) == 2
            else lo
        )
    except ValueError:
        raise ValueError(f"H value must be integer or range (N-M), got: {v}") from None
    if lo < 5 or hi > _H_MAX:
        raise ValueError(f"H value endpoints must be in [5, {_H_MAX}]")
    if 1 <= lo <= 4 or 1 <= hi <= 4:
        raise ValueError(
            "H values 1–4 are original WG message types (zero obfuscation) — rejected"
        )
    if hi < lo:
        raise ValueError(f"H range lo must be <= hi, got: {v}")
    return v


def _validate_i_param_str(v: str) -> str:
    """CPS injection protection."""
    if v and ("\n" in v or "\r" in v or "[" in v):
        raise ValueError(
            "I-param values must not contain newlines or '[' "
            "(config injection protection)"
        )
    return v


# ── Server schemas ────────────────────────────────────────────────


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
    ssh_port: int = Field(22, ge=1, le=65535, description="SSH port (1–65535)")
    ssh_user: str = Field("root", max_length=64, description="SSH username")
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
        "awg0", max_length=32, description="AWG interface name on the server"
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
        "8.8.8.8", max_length=256, description="DNS server(s) to push to clients"
    )
    awg_server_listen_port: int = Field(
        443, ge=1, le=65535, description="AWG listen port on the server (1–65535)"
    )

    # ── Obfuscation: AWG 2.0 ─────────────────────────────────────
    awg_jc: int = Field(5, ge=1, le=128, description="Junk packet count (1–128)")
    awg_jmin: int = Field(100, ge=0, le=1279, description="Min junk size (0–1279)")
    awg_jmax: int = Field(
        500, ge=1, le=1280, description="Max junk size (1–1280, must be > jmin)"
    )
    awg_s1: int = Field(50, ge=0, le=1132, description="Init message padding (0–1132)")
    awg_s2: int = Field(
        40, ge=0, le=1188, description="Response message padding (0–1188)"
    )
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
            raise ValueError("ssh_host must be a valid IPv4 address or hostname")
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
        return _validate_h_value_str(v)

    @field_validator("awg_i1", "awg_i2", "awg_i3", "awg_i4", "awg_i5")
    @classmethod
    def _validate_i_param(cls, v: str) -> str:
        return _validate_i_param_str(v)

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
        return _validate_h_value_str(v)

    @field_validator("awg_i1", "awg_i2", "awg_i3", "awg_i4", "awg_i5")
    @classmethod
    def _validate_i_param(cls, v: str | None) -> str | None:
        if v is not None and v:
            return _validate_i_param_str(v)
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


class ServerSyncResponse(BaseModel):
    """Result of a server sync operation."""

    server_id: int
    server_name: str
    cached_public_key: str | None = None
    active_peers: int
    free_ips: int
    synced_at: datetime.datetime


class ServerHealthResponse(BaseModel):
    """Per-server health check result."""

    model_config = ConfigDict(from_attributes=True)

    server_id: int
    server_name: str
    status: str
    is_active: bool
    container_running: bool
    active_peers: int
    free_ips: int
    cached_public_key: str | None = None
    last_health_check: datetime.datetime | None = None
    error: str | None = None
