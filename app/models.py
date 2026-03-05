"""SQLAlchemy ORM models."""

from __future__ import annotations

import datetime
import enum

from sqlalchemy import DateTime, Enum, Integer, String, Text, func  # Text used by AuditLog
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

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    user_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    vpn_ip: Mapped[str] = mapped_column(String(45), unique=True, nullable=False)
    public_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)

    # Per-client provisioning metadata (for auditing / server rebuild reference)
    server_public_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dns: Mapped[str | None] = mapped_column(String(256), nullable=True)
    endpoint: Mapped[str | None] = mapped_column(String(256), nullable=True)
    allowed_ips: Mapped[str | None] = mapped_column(String(256), nullable=True)

    status: Mapped[ClientStatus] = mapped_column(
        Enum(ClientStatus), default=ClientStatus.active, nullable=False
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    revoked_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    client_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
