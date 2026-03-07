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
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ClientStatus(str, enum.Enum):
    active = "active"
    revoked = "revoked"
    expired = "expired"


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
        # TD-1: partial unique index — only one active client per vpn_ip
        Index(
            "uq_clients_vpn_ip_active",
            "vpn_ip",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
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

    def __repr__(self) -> str:
        return f"<Client id={self.id} name={self.name!r} status={self.status}>"


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    # DB-5: denormalised name snapshot + FK to clients for referential integrity
    client_name: Mapped[str | None] = mapped_column(String(128))
    client_id: Mapped[int | None] = mapped_column(
        ForeignKey("clients.id", ondelete="SET NULL"),
    )
    details: Mapped[str | None] = mapped_column(Text)
    ip_address: Mapped[str | None] = mapped_column(String(45))
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<AuditLog id={self.id} action={self.action!r} client={self.client_name!r}>"
