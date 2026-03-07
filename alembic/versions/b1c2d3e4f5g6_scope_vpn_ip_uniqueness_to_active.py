"""scope_vpn_ip_uniqueness_to_active

Replace global unique constraint on clients.vpn_ip with a partial unique
index scoped to active clients only, so revoked/expired IPs can be reused.

Revision ID: b1c2d3e4f5g6
Revises: a1b2c3d4e5f6
Create Date: 2026-03-07 10:25:00

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "b1c2d3e4f5g6"
down_revision: Union[str, Sequence[str], None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Drop the old global unique constraint on vpn_ip
    op.drop_constraint("uq_clients_vpn_ip", "clients", type_="unique")
    # Create partial unique index — only one active client per vpn_ip
    op.create_index(
        "uq_clients_vpn_ip_active",
        "clients",
        ["vpn_ip"],
        unique=True,
        postgresql_where="status = 'active'",
    )


def downgrade() -> None:
    # Remove the partial unique index
    op.drop_index("uq_clients_vpn_ip_active", table_name="clients")
    # Restore the global unique constraint on vpn_ip
    op.create_unique_constraint("uq_clients_vpn_ip", "clients", ["vpn_ip"])
