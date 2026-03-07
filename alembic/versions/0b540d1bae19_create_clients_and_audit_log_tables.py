"""create_clients_and_audit_log_tables

Revision ID: 0b540d1bae19
Revises:
Create Date: 2026-03-05 19:33:10.153897

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0b540d1bae19"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# ENUM type created explicitly so downgrade can drop it
_client_status = sa.Enum("active", "revoked", "expired", name="clientstatus")


def upgrade() -> None:
    """Create clients and audit_log tables."""
    op.create_table(
        "clients",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=True),
        sa.Column("vpn_ip", sa.String(length=45), nullable=False),
        sa.Column("public_key", sa.String(length=64), nullable=False),
        sa.Column("server_public_key", sa.String(length=64), nullable=True),
        sa.Column("dns", sa.String(length=256), nullable=True),
        sa.Column("endpoint", sa.String(length=256), nullable=True),
        sa.Column("allowed_ips", sa.String(length=256), nullable=True),
        sa.Column("status", _client_status, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("request_id", sa.String(length=128), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_clients")),
        sa.UniqueConstraint("vpn_ip", name=op.f("uq_clients_vpn_ip")),
        sa.UniqueConstraint("public_key", name=op.f("uq_clients_public_key")),
        sa.UniqueConstraint("request_id", name=op.f("uq_clients_request_id")),
    )
    op.create_index(op.f("ix_clients_name"), "clients", ["name"])
    op.create_index(op.f("ix_clients_user_id"), "clients", ["user_id"])

    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("client_name", sa.String(length=128), nullable=True),
        sa.Column("details", sa.Text(), nullable=True),
        sa.Column("ip_address", sa.String(length=45), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
    )
    op.create_index(op.f("ix_audit_log_action"), "audit_log", ["action"])


def downgrade() -> None:
    """Drop clients and audit_log tables."""
    op.drop_index(op.f("ix_audit_log_action"), table_name="audit_log")
    op.drop_table("audit_log")
    op.drop_index(op.f("ix_clients_user_id"), table_name="clients")
    op.drop_index(op.f("ix_clients_name"), table_name="clients")
    op.drop_table("clients")
    _client_status.drop(op.get_bind(), checkfirst=True)
