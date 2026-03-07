"""enforce_client_status_and_add_indexes_fk

- DB-1+DB-2: composite index (status, expires_at) for expiry checker
- DB-3: partial unique index on (name) WHERE status = 'active'
- DB-4: convert status from PG ENUM to VARCHAR(16) + CHECK constraint
- DB-5: add audit_log.client_id FK → clients.id

Revision ID: 4e86f2d32cfd
Revises: 0b540d1bae19
Create Date: 2026-03-05 20:18:12

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "4e86f2d32cfd"
down_revision: Union[str, Sequence[str], None] = "0b540d1bae19"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Old PG ENUM type (to be dropped)
_old_enum = sa.Enum("active", "revoked", "expired", name="clientstatus")


def upgrade() -> None:
    # ── DB-4: ENUM → VARCHAR(16) + CHECK ──────────────────────────
    # 1. Add a temporary varchar column
    op.add_column("clients", sa.Column("status_new", sa.String(16), nullable=True))
    # 2. Copy values (enum → text)
    op.execute("UPDATE clients SET status_new = status::text")
    # 3. Drop old column (cascade removes the implicit enum constraint)
    op.drop_column("clients", "status")
    # 4. Rename new col → status
    op.alter_column("clients", "status_new", new_column_name="status", nullable=False)
    # 5. Add CHECK constraint
    op.create_check_constraint(
        "ck_clients_status",
        "clients",
        "status IN ('active','revoked','expired')",
    )
    # 6. Drop the PG ENUM type
    _old_enum.drop(op.get_bind(), checkfirst=True)
    # 7. Rebuild per-column index on status (was on the old enum column)
    op.create_index(op.f("ix_clients_status"), "clients", ["status"])

    # ── DB-1 + DB-2: composite index for expiry checker ───────────
    op.create_index("ix_clients_status_expires_at", "clients", ["status", "expires_at"])

    # ── DB-3: partial unique index (PG-only) ──────────────────────
    op.execute(
        "CREATE UNIQUE INDEX uq_clients_name_active "
        "ON clients (name) WHERE status = 'active'"
    )

    # ── DB-5: audit FK → clients ──────────────────────────────────
    op.add_column(
        "audit_log",
        sa.Column(
            "client_id",
            sa.Integer(),
            sa.ForeignKey("clients.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    # ── Undo DB-5 ─────────────────────────────────────────────────
    op.drop_column("audit_log", "client_id")

    # ── Undo DB-3 ─────────────────────────────────────────────────
    op.drop_index("uq_clients_name_active", table_name="clients")

    # ── Undo DB-1+DB-2 ───────────────────────────────────────────
    op.drop_index("ix_clients_status_expires_at", table_name="clients")

    # ── Undo DB-4 ─────────────────────────────────────────────────
    op.drop_index(op.f("ix_clients_status"), table_name="clients")
    op.drop_constraint("ck_clients_status", "clients", type_="check")
    # Recreate the PG ENUM type
    _old_enum.create(op.get_bind(), checkfirst=True)
    # Convert back: varchar → enum
    op.add_column("clients", sa.Column("status_old", _old_enum, nullable=True))
    op.execute("UPDATE clients SET status_old = status::clientstatus")
    op.drop_column("clients", "status")
    op.alter_column("clients", "status_old", new_column_name="status", nullable=False)
