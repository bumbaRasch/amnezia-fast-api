"""rename_allowed_ips_and_revoked_at

- CQ-3: rename clients.allowed_ips → wg_allowed_ips
- CQ-5: rename clients.revoked_at → deactivated_at

Revision ID: a1b2c3d4e5f6
Revises: 4e86f2d32cfd
Create Date: 2026-03-05 21:36:22

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "4e86f2d32cfd"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # CQ-3: allowed_ips → wg_allowed_ips (avoid confusion with auth IP allowlist)
    op.alter_column("clients", "allowed_ips", new_column_name="wg_allowed_ips")
    # CQ-5: revoked_at → deactivated_at (covers both manual revoke and auto-expire)
    op.alter_column("clients", "revoked_at", new_column_name="deactivated_at")


def downgrade() -> None:
    op.alter_column("clients", "deactivated_at", new_column_name="revoked_at")
    op.alter_column("clients", "wg_allowed_ips", new_column_name="allowed_ips")
