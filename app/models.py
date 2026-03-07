"""SQLAlchemy ORM models."""

from __future__ import annotations

import datetime
import enum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

# ── Enums ─────────────────────────────────────────────────────────


class ClientStatus(enum.StrEnum):
    active = "active"
    revoked = "revoked"
    expired = "expired"


class ServerStatus(enum.StrEnum):
    active = "active"
    maintenance = "maintenance"
    decommissioned = "decommissioned"


# ── Server ────────────────────────────────────────────────────────


class Server(Base):
    """AWG server instance.

    Stores connection details, network config, and obfuscation parameters
    that were previously global in app/config.py Settings.

    Security:
    - ssh_key_path points to a file on the API host — key content is NEVER
      stored in DB (analogous to the zero-knowledge invariant for client keys).
    - cached_public_key is the *server* WG public key (not secret) —
      safe to store for fast provisioning without Docker exec.
    """

    __tablename__ = "servers"
    __table_args__ = (
        CheckConstraint("capacity > 0", name="ck_servers_capacity_positive"),
        CheckConstraint(
            "status IN ('active','maintenance','decommissioned')",
            name="ck_servers_status",
        ),
        CheckConstraint(
            "ssh_port > 0 AND ssh_port <= 65535", name="ck_servers_ssh_port"
        ),
        CheckConstraint("awg_jc >= 1 AND awg_jc <= 128", name="ck_servers_awg_jc"),
        CheckConstraint(
            "awg_jmin >= 0 AND awg_jmin <= 1279", name="ck_servers_awg_jmin"
        ),
        CheckConstraint(
            "awg_jmax >= 1 AND awg_jmax <= 1280 AND awg_jmax > awg_jmin",
            name="ck_servers_awg_jmax",
        ),
        CheckConstraint("awg_s1 >= 0 AND awg_s1 <= 1132", name="ck_servers_awg_s1"),
        CheckConstraint("awg_s2 >= 0 AND awg_s2 <= 1188", name="ck_servers_awg_s2"),
        CheckConstraint("awg_s4 >= 0", name="ck_servers_awg_s4"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)

    # ── Connection ────────────────────────────────────────────────
    ssh_host: Mapped[str] = mapped_column(String(256), nullable=False)
    ssh_port: Mapped[int] = mapped_column(
        default=22,
        server_default="22",
        nullable=False,
    )
    ssh_user: Mapped[str] = mapped_column(
        String(64),
        default="root",
        server_default="root",
        nullable=False,
    )
    ssh_key_path: Mapped[str] = mapped_column(
        String(512),
        default="/root/.ssh/id_ed25519",
        server_default="/root/.ssh/id_ed25519",
        nullable=False,
    )
    awg_container_name: Mapped[str] = mapped_column(
        String(128),
        default="amnezia-awg2",
        server_default="amnezia-awg2",
        nullable=False,
    )

    # ── Network ───────────────────────────────────────────────────
    awg_endpoint: Mapped[str] = mapped_column(String(256), nullable=False)
    subnet: Mapped[str] = mapped_column(String(45), nullable=False)
    awg_interface: Mapped[str] = mapped_column(
        String(32),
        default="awg0",
        server_default="awg0",
        nullable=False,
    )
    awg_config_path: Mapped[str] = mapped_column(
        String(512),
        default="/opt/amnezia/awg/awg0.conf",
        server_default="/opt/amnezia/awg/awg0.conf",
        nullable=False,
    )
    awg_clients_dir: Mapped[str] = mapped_column(
        String(512),
        default="/opt/amnezia/awg/clients",
        server_default="/opt/amnezia/awg/clients",
        nullable=False,
    )
    awg_dns: Mapped[str] = mapped_column(
        String(256),
        default="8.8.8.8",
        server_default="8.8.8.8",
        nullable=False,
    )
    awg_server_listen_port: Mapped[int] = mapped_column(
        default=443,
        server_default="443",
        nullable=False,
    )

    # ── Obfuscation: AWG 2.0 ─────────────────────────────────────
    awg_jc: Mapped[int] = mapped_column(default=5, server_default="5", nullable=False)
    awg_jmin: Mapped[int] = mapped_column(
        default=100,
        server_default="100",
        nullable=False,
    )
    awg_jmax: Mapped[int] = mapped_column(
        default=500,
        server_default="500",
        nullable=False,
    )
    awg_s1: Mapped[int] = mapped_column(default=50, server_default="50", nullable=False)
    awg_s2: Mapped[int] = mapped_column(default=40, server_default="40", nullable=False)
    awg_s3: Mapped[int] = mapped_column(default=30, server_default="30", nullable=False)
    awg_s4: Mapped[int] = mapped_column(default=20, server_default="20", nullable=False)
    awg_h1: Mapped[str] = mapped_column(
        String(64),
        default="956725763",
        server_default="956725763",
        nullable=False,
    )
    awg_h2: Mapped[str] = mapped_column(
        String(64),
        default="1815549167",
        server_default="1815549167",
        nullable=False,
    )
    awg_h3: Mapped[str] = mapped_column(
        String(64),
        default="3739528785",
        server_default="3739528785",
        nullable=False,
    )
    awg_h4: Mapped[str] = mapped_column(
        String(64),
        default="1269349381",
        server_default="1269349381",
        nullable=False,
    )
    awg_i1: Mapped[str] = mapped_column(
        String(256),
        default="",
        server_default="",
        nullable=False,
    )
    awg_i2: Mapped[str] = mapped_column(
        String(256),
        default="",
        server_default="",
        nullable=False,
    )
    awg_i3: Mapped[str] = mapped_column(
        String(256),
        default="",
        server_default="",
        nullable=False,
    )
    awg_i4: Mapped[str] = mapped_column(
        String(256),
        default="",
        server_default="",
        nullable=False,
    )
    awg_i5: Mapped[str] = mapped_column(
        String(256),
        default="",
        server_default="",
        nullable=False,
    )

    # ── Capacity / operational ────────────────────────────────────
    capacity: Mapped[int] = mapped_column(
        default=253,
        server_default="253",
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(
        default=True,
        server_default=text("true"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(16),
        default=ServerStatus.active.value,
        server_default="active",
        nullable=False,
        index=True,
    )

    # ── Cache ─────────────────────────────────────────────────────
    cached_public_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_health_check: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # ── Timestamps ────────────────────────────────────────────────
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), nullable=True
    )

    # ── Relationships ─────────────────────────────────────────────
    clients: Mapped[list[Client]] = relationship(
        "Client", back_populates="server", lazy="selectin"
    )
    audit_logs: Mapped[list[AuditLog]] = relationship(
        "AuditLog", back_populates="server", lazy="noload"
    )

    def __repr__(self) -> str:
        return (
            f"<Server id={self.id} name={self.name!r} "
            f"endpoint={self.awg_endpoint!r} status={self.status}>"
        )


# ── Client ────────────────────────────────────────────────────────


class Client(Base):
    """Persistent client record.

    Security (Zero Knowledge): private_key, preshared_key, and config_text
    are NEVER stored in the database.  They are generated, returned once
    in the issue response, and then discarded from server memory.
    The preshared_key lives only in the server's awg0.conf (filesystem).
    The client config file is optionally saved to disk in clients_dir/.
    """

    __tablename__ = "clients"
    __table_args__ = (
        # DB-4: CHECK instead of native PG ENUM — easier to add new values
        CheckConstraint(
            "status IN ('active','revoked','expired')",
            name="ck_clients_status",
        ),
        # DB-1 + DB-2: composite index for expiry checker
        Index("ix_clients_status_expires_at", "status", "expires_at"),
        # DB-3: partial unique index — only one active client per name
        Index(
            "uq_clients_name_active",
            "name",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
        # Multi-server: vpn_ip uniqueness scoped to (server_id, vpn_ip)
        Index(
            "uq_clients_server_vpn_ip_active",
            "server_id",
            "vpn_ip",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    server_id: Mapped[int | None] = mapped_column(
        ForeignKey("servers.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    user_id: Mapped[str | None] = mapped_column(String(128), index=True)
    vpn_ip: Mapped[str] = mapped_column(String(45), nullable=False)
    public_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)

    # Per-client provisioning metadata (for auditing / server rebuild reference)
    server_public_key: Mapped[str | None] = mapped_column(String(64))
    dns: Mapped[str | None] = mapped_column(String(256))
    endpoint: Mapped[str | None] = mapped_column(String(256))
    # CQ-3: renamed from allowed_ips to avoid confusion with auth IP allowlist
    wg_allowed_ips: Mapped[str | None] = mapped_column(String(256))

    # DB-4: String(16) + CheckConstraint instead of native PG ENUM
    status: Mapped[str] = mapped_column(
        String(16), default=ClientStatus.active.value, nullable=False, index=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # CQ-5: renamed from revoked_at — covers both manual revoke and auto-expire
    deactivated_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    request_id: Mapped[str | None] = mapped_column(String(128), unique=True)

    # ── Relationships ─────────────────────────────────────────────
    server: Mapped[Server | None] = relationship(
        "Server", back_populates="clients", lazy="joined"
    )

    @property
    def server_name(self) -> str | None:
        """Derived from the joined server relationship for Pydantic mapping."""
        return self.server.name if self.server else None

    def __repr__(self) -> str:
        return f"<Client id={self.id} name={self.name!r} status={self.status}>"


# ── AuditLog ──────────────────────────────────────────────────────


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    # DB-5: denormalised name snapshot + FK to clients for referential integrity
    client_name: Mapped[str | None] = mapped_column(String(128))
    client_id: Mapped[int | None] = mapped_column(
        ForeignKey("clients.id", ondelete="SET NULL"),
    )
    server_id: Mapped[int | None] = mapped_column(
        ForeignKey("servers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    details: Mapped[str | None] = mapped_column(Text)
    ip_address: Mapped[str | None] = mapped_column(String(45))
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # ── Relationships ─────────────────────────────────────────────
    server: Mapped[Server | None] = relationship(
        "Server", back_populates="audit_logs", lazy="noload"
    )

    def __repr__(self) -> str:
        return f"<AuditLog id={self.id} action={self.action!r} client={self.client_name!r}>"
