"""add_servers_table_and_server_id_fk

- Create `servers` table with connection, network, obfuscation, capacity fields
- Add `clients.server_id` FK → servers.id (nullable for backward compat)
- Add `audit_log.server_id` FK → servers.id (nullable)
- Replace `uq_clients_vpn_ip_active` partial index with
  `uq_clients_server_vpn_ip_active` scoped to (server_id, vpn_ip)

Revision ID: c1d2e3f4g5h6
Revises: b1c2d3e4f5g6
Create Date: 2026-03-07

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c1d2e3f4g5h6"
down_revision: str | Sequence[str] | None = "b1c2d3e4f5g6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ── 1. CREATE TABLE servers ───────────────────────────────────
    op.create_table(
        "servers",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        # Connection
        sa.Column("ssh_host", sa.String(256), nullable=False),
        sa.Column("ssh_port", sa.Integer(), nullable=False, server_default="22"),
        sa.Column("ssh_user", sa.String(64), nullable=False, server_default="root"),
        sa.Column(
            "ssh_key_path",
            sa.String(512),
            nullable=False,
            server_default="/root/.ssh/id_ed25519",
        ),
        sa.Column(
            "awg_container_name",
            sa.String(128),
            nullable=False,
            server_default="amnezia-awg2",
        ),
        # Network
        sa.Column("awg_endpoint", sa.String(256), nullable=False),
        sa.Column("subnet", sa.String(45), nullable=False),
        sa.Column(
            "awg_interface", sa.String(32), nullable=False, server_default="awg0"
        ),
        sa.Column(
            "awg_config_path",
            sa.String(512),
            nullable=False,
            server_default="/opt/amnezia/awg/awg0.conf",
        ),
        sa.Column(
            "awg_clients_dir",
            sa.String(512),
            nullable=False,
            server_default="/opt/amnezia/awg/clients",
        ),
        sa.Column("awg_dns", sa.String(256), nullable=False, server_default="8.8.8.8"),
        sa.Column(
            "awg_server_listen_port",
            sa.Integer(),
            nullable=False,
            server_default="443",
        ),
        # Obfuscation
        sa.Column("awg_jc", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("awg_jmin", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("awg_jmax", sa.Integer(), nullable=False, server_default="500"),
        sa.Column("awg_s1", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("awg_s2", sa.Integer(), nullable=False, server_default="40"),
        sa.Column("awg_s3", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("awg_s4", sa.Integer(), nullable=False, server_default="20"),
        sa.Column("awg_h1", sa.String(64), nullable=False, server_default="956725763"),
        sa.Column("awg_h2", sa.String(64), nullable=False, server_default="1815549167"),
        sa.Column("awg_h3", sa.String(64), nullable=False, server_default="3739528785"),
        sa.Column("awg_h4", sa.String(64), nullable=False, server_default="1269349381"),
        sa.Column("awg_i1", sa.String(256), nullable=False, server_default=""),
        sa.Column("awg_i2", sa.String(256), nullable=False, server_default=""),
        sa.Column("awg_i3", sa.String(256), nullable=False, server_default=""),
        sa.Column("awg_i4", sa.String(256), nullable=False, server_default=""),
        sa.Column("awg_i5", sa.String(256), nullable=False, server_default=""),
        # Capacity / operational
        sa.Column("capacity", sa.Integer(), nullable=False, server_default="253"),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        # Cache
        sa.Column("cached_public_key", sa.String(64), nullable=True),
        sa.Column("last_health_check", sa.DateTime(timezone=True), nullable=True),
        # Timestamps
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        # Constraints
        sa.PrimaryKeyConstraint("id", name=op.f("pk_servers")),
        sa.UniqueConstraint("name", name=op.f("uq_servers_name")),
        sa.CheckConstraint("capacity > 0", name="ck_servers_capacity_positive"),
        sa.CheckConstraint(
            "status IN ('active','maintenance','decommissioned')",
            name="ck_servers_status",
        ),
        sa.CheckConstraint(
            "ssh_port > 0 AND ssh_port <= 65535", name="ck_servers_ssh_port"
        ),
        sa.CheckConstraint("awg_jc >= 1 AND awg_jc <= 128", name="ck_servers_awg_jc"),
        sa.CheckConstraint(
            "awg_jmin >= 0 AND awg_jmin <= 1279", name="ck_servers_awg_jmin"
        ),
        sa.CheckConstraint(
            "awg_jmax >= 1 AND awg_jmax <= 1280 AND awg_jmax > awg_jmin",
            name="ck_servers_awg_jmax",
        ),
        sa.CheckConstraint("awg_s1 >= 0 AND awg_s1 <= 1132", name="ck_servers_awg_s1"),
        sa.CheckConstraint("awg_s2 >= 0 AND awg_s2 <= 1188", name="ck_servers_awg_s2"),
        sa.CheckConstraint("awg_s4 >= 0", name="ck_servers_awg_s4"),
    )
    op.create_index(op.f("ix_servers_is_active"), "servers", ["is_active"])
    op.create_index(op.f("ix_servers_status"), "servers", ["status"])

    # ── 2. ALTER TABLE clients: add server_id FK ──────────────────
    op.add_column("clients", sa.Column("server_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_clients_server_id"), "clients", ["server_id"])
    # FK with NOT VALID on PostgreSQL — skips scanning existing rows.
    # Validated after backfill in the next data migration.
    op.create_foreign_key(
        op.f("fk_clients_server_id_servers"),
        "clients",
        "servers",
        ["server_id"],
        ["id"],
        ondelete="RESTRICT",
        postgresql_not_valid=True,
    )

    # ── 3. Replace partial unique index on vpn_ip ─────────────────
    # Drop old: UNIQUE(vpn_ip) WHERE status = 'active'
    op.drop_index("uq_clients_vpn_ip_active", table_name="clients")
    # Create new: UNIQUE(server_id, vpn_ip) WHERE status = 'active'
    op.create_index(
        "uq_clients_server_vpn_ip_active",
        "clients",
        ["server_id", "vpn_ip"],
        unique=True,
        postgresql_where="status = 'active'",
    )

    # ── 4. ALTER TABLE audit_log: add server_id FK ────────────────
    op.add_column("audit_log", sa.Column("server_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_audit_log_server_id"), "audit_log", ["server_id"])
    op.create_foreign_key(
        op.f("fk_audit_log_server_id_servers"),
        "audit_log",
        "servers",
        ["server_id"],
        ["id"],
        ondelete="SET NULL",
        postgresql_not_valid=True,
    )


def downgrade() -> None:
    # ── Undo 4: audit_log.server_id ───────────────────────────────
    op.drop_constraint(
        op.f("fk_audit_log_server_id_servers"), "audit_log", type_="foreignkey"
    )
    op.drop_index(op.f("ix_audit_log_server_id"), table_name="audit_log")
    op.drop_column("audit_log", "server_id")

    # ── Undo 3: restore old partial unique index ──────────────────
    op.drop_index("uq_clients_server_vpn_ip_active", table_name="clients")
    op.create_index(
        "uq_clients_vpn_ip_active",
        "clients",
        ["vpn_ip"],
        unique=True,
        postgresql_where="status = 'active'",
    )

    # ── Undo 2: clients.server_id ─────────────────────────────────
    op.drop_constraint(
        op.f("fk_clients_server_id_servers"), "clients", type_="foreignkey"
    )
    op.drop_index(op.f("ix_clients_server_id"), table_name="clients")
    op.drop_column("clients", "server_id")

    # ── Undo 1: drop servers table ────────────────────────────────
    op.drop_index(op.f("ix_servers_status"), table_name="servers")
    op.drop_index(op.f("ix_servers_is_active"), table_name="servers")
    op.drop_table("servers")
