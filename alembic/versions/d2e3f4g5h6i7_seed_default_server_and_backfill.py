"""seed_default_server_and_backfill

Insert the current single server from env/config, backfill all existing
clients and audit_log entries to point to it, then VALIDATE the FK
constraints that were created NOT VALID in the previous migration.

Revision ID: d2e3f4g5h6i7
Revises: c1d2e3f4g5h6
Create Date: 2026-03-07

"""

from __future__ import annotations

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d2e3f4g5h6i7"
down_revision: str | Sequence[str] | None = "c1d2e3f4g5h6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ── 1. Insert seed server from current config values ──────────
    conn = op.get_bind()

    result = conn.execute(
        sa.text("""
            INSERT INTO servers (
                name, ssh_host, ssh_port, ssh_user, ssh_key_path,
                awg_container_name, awg_endpoint, subnet, awg_interface,
                awg_config_path, awg_clients_dir, awg_dns,
                awg_server_listen_port,
                awg_jc, awg_jmin, awg_jmax,
                awg_s1, awg_s2, awg_s3, awg_s4,
                awg_h1, awg_h2, awg_h3, awg_h4,
                awg_i1, awg_i2, awg_i3, awg_i4, awg_i5,
                capacity, is_active, status
            ) VALUES (
                :name, :ssh_host, :ssh_port, :ssh_user, :ssh_key_path,
                :awg_container_name, :awg_endpoint, :subnet, :awg_interface,
                :awg_config_path, :awg_clients_dir, :awg_dns,
                :awg_server_listen_port,
                :awg_jc, :awg_jmin, :awg_jmax,
                :awg_s1, :awg_s2, :awg_s3, :awg_s4,
                :awg_h1, :awg_h2, :awg_h3, :awg_h4,
                :awg_i1, :awg_i2, :awg_i3, :awg_i4, :awg_i5,
                :capacity, true, 'active'
            )
            RETURNING id
        """),
        {
            "name": os.environ.get("SEED_SERVER_NAME", "default"),
            "ssh_host": os.environ.get("SEED_SSH_HOST", "127.0.0.1"),
            "ssh_port": int(os.environ.get("SEED_SSH_PORT", "22")),
            "ssh_user": os.environ.get("SEED_SSH_USER", "root"),
            "ssh_key_path": os.environ.get(
                "SEED_SSH_KEY_PATH", "/root/.ssh/id_ed25519"
            ),
            "awg_container_name": os.environ.get("AWG_CONTAINER_NAME", "amnezia-awg2"),
            "awg_endpoint": os.environ.get("AWG_ENDPOINT", "vpn.example.com:443"),
            "subnet": os.environ.get("AWG_SUBNET", "10.8.1.0/24"),
            "awg_interface": os.environ.get("AWG_INTERFACE", "awg0"),
            "awg_config_path": os.environ.get(
                "AWG_CONFIG_PATH", "/opt/amnezia/awg/awg0.conf"
            ),
            "awg_clients_dir": os.environ.get(
                "AWG_CLIENTS_DIR", "/opt/amnezia/awg/clients"
            ),
            "awg_dns": os.environ.get("AWG_DNS", "8.8.8.8"),
            "awg_server_listen_port": int(
                os.environ.get("AWG_SERVER_LISTEN_PORT", "443")
            ),
            "awg_jc": int(os.environ.get("AWG_JC", "5")),
            "awg_jmin": int(os.environ.get("AWG_JMIN", "100")),
            "awg_jmax": int(os.environ.get("AWG_JMAX", "500")),
            "awg_s1": int(os.environ.get("AWG_S1", "50")),
            "awg_s2": int(os.environ.get("AWG_S2", "40")),
            "awg_s3": int(os.environ.get("AWG_S3", "30")),
            "awg_s4": int(os.environ.get("AWG_S4", "20")),
            "awg_h1": os.environ.get("AWG_H1", "956725763"),
            "awg_h2": os.environ.get("AWG_H2", "1815549167"),
            "awg_h3": os.environ.get("AWG_H3", "3739528785"),
            "awg_h4": os.environ.get("AWG_H4", "1269349381"),
            "awg_i1": os.environ.get("AWG_I1", ""),
            "awg_i2": os.environ.get("AWG_I2", ""),
            "awg_i3": os.environ.get("AWG_I3", ""),
            "awg_i4": os.environ.get("AWG_I4", ""),
            "awg_i5": os.environ.get("AWG_I5", ""),
            "capacity": 253,
        },
    )
    server_id = result.scalar_one()

    # ── 2. Backfill all existing clients ──────────────────────────
    conn.execute(
        sa.text("UPDATE clients SET server_id = :sid WHERE server_id IS NULL"),
        {"sid": server_id},
    )

    # ── 3. Backfill all existing audit_log entries ────────────────
    conn.execute(
        sa.text("UPDATE audit_log SET server_id = :sid WHERE server_id IS NULL"),
        {"sid": server_id},
    )

    # ── 4. Validate FK constraints (was NOT VALID on PG) ──────────
    dialect = conn.dialect.name
    if dialect == "postgresql":
        conn.execute(
            sa.text(
                "ALTER TABLE clients VALIDATE CONSTRAINT fk_clients_server_id_servers"
            )
        )
        conn.execute(
            sa.text(
                "ALTER TABLE audit_log "
                "VALIDATE CONSTRAINT fk_audit_log_server_id_servers"
            )
        )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("UPDATE clients SET server_id = NULL"))
    conn.execute(sa.text("UPDATE audit_log SET server_id = NULL"))
    conn.execute(sa.text("DELETE FROM servers"))
