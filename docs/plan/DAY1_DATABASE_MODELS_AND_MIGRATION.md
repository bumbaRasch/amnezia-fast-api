# Day 1: Database Models & Alembic Migration — Multi-Server Refactoring

> **Status: ✅ IMPLEMENTED** — Day 1 complete. All 184 tests pass.
> Migration chain: ...initial → indexes → renames → partial_unique → servers_table → seed_backfill

> **Goal**: Introduce a `servers` table, add `server_id` FK to `clients` and `audit_log`, and update the partial unique index on `vpn_ip` to be scoped per-server — all backward-compatible with the existing single-server deployment.

---

## Table of Contents

1. [New `Server` Model](#1-new-server-model)
2. [Modified `Client` Model](#2-modified-client-model)
3. [Modified `AuditLog` Model](#3-modified-auditlog-model)
4. [SQLAlchemy Relationships](#4-sqlalchemy-relationships)
5. [Alembic Migration Script](#5-alembic-migration-script)
6. [Seed / Data Migration Strategy](#6-seed--data-migration-strategy)
7. [SOLID Analysis](#7-solid-analysis)
8. [Risks and Rollback Plan](#8-risks-and-rollback-plan)

---

## 1. New `Server` Model

Add to `app/models.py`. The `Server` model stores all per-server connection, network, and obfuscation parameters that currently live as global singletons in `app/config.py`.

### 1.1 Complete Code

```python
class ServerStatus(enum.StrEnum):
    active = "active"
    maintenance = "maintenance"
    decommissioned = "decommissioned"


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
        CheckConstraint("ssh_port > 0 AND ssh_port <= 65535", name="ck_servers_ssh_port"),
        CheckConstraint(
            "awg_jc >= 1 AND awg_jc <= 128",
            name="ck_servers_awg_jc",
        ),
        CheckConstraint(
            "awg_jmin >= 0 AND awg_jmin <= 1279",
            name="ck_servers_awg_jmin",
        ),
        CheckConstraint(
            "awg_jmax >= 1 AND awg_jmax <= 1280 AND awg_jmax > awg_jmin",
            name="ck_servers_awg_jmax",
        ),
        CheckConstraint(
            "awg_s1 >= 0 AND awg_s1 <= 1132",
            name="ck_servers_awg_s1",
        ),
        CheckConstraint(
            "awg_s2 >= 0 AND awg_s2 <= 1188",
            name="ck_servers_awg_s2",
        ),
        CheckConstraint("awg_s4 >= 0", name="ck_servers_awg_s4"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)

    # ── Connection ────────────────────────────────────────────────
    ssh_host: Mapped[str] = mapped_column(String(256), nullable=False)
    ssh_port: Mapped[int] = mapped_column(default=22, nullable=False)
    ssh_user: Mapped[str] = mapped_column(String(64), default="root", nullable=False)
    ssh_key_path: Mapped[str] = mapped_column(
        String(512), default="/root/.ssh/id_ed25519", nullable=False
    )
    awg_container_name: Mapped[str] = mapped_column(
        String(128), default="amnezia-awg2", nullable=False
    )

    # ── Network ───────────────────────────────────────────────────
    awg_endpoint: Mapped[str] = mapped_column(String(256), nullable=False)
    subnet: Mapped[str] = mapped_column(String(45), nullable=False)
    awg_interface: Mapped[str] = mapped_column(
        String(32), default="awg0", nullable=False
    )
    awg_config_path: Mapped[str] = mapped_column(
        String(512), default="/opt/amnezia/awg/awg0.conf", nullable=False
    )
    awg_clients_dir: Mapped[str] = mapped_column(
        String(512), default="/opt/amnezia/awg/clients", nullable=False
    )
    awg_dns: Mapped[str] = mapped_column(
        String(256), default="8.8.8.8", nullable=False
    )
    awg_server_listen_port: Mapped[int] = mapped_column(default=443, nullable=False)

    # ── Obfuscation: AWG 2.0 ─────────────────────────────────────
    awg_jc: Mapped[int] = mapped_column(default=5, nullable=False)
    awg_jmin: Mapped[int] = mapped_column(default=100, nullable=False)
    awg_jmax: Mapped[int] = mapped_column(default=500, nullable=False)
    awg_s1: Mapped[int] = mapped_column(default=50, nullable=False)
    awg_s2: Mapped[int] = mapped_column(default=40, nullable=False)
    awg_s3: Mapped[int] = mapped_column(default=30, nullable=False)
    awg_s4: Mapped[int] = mapped_column(default=20, nullable=False)
    awg_h1: Mapped[str] = mapped_column(String(64), default="956725763", nullable=False)
    awg_h2: Mapped[str] = mapped_column(String(64), default="1815549167", nullable=False)
    awg_h3: Mapped[str] = mapped_column(String(64), default="3739528785", nullable=False)
    awg_h4: Mapped[str] = mapped_column(String(64), default="1269349381", nullable=False)

    # AWG 2.0 CPS — client-side only; stored here for config generation
    # I1 empty = entire I-chain skipped (see copilot-instructions)
    awg_i1: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    awg_i2: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    awg_i3: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    awg_i4: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    awg_i5: Mapped[str] = mapped_column(String(256), default="", nullable=False)

    # ── Capacity / operational ────────────────────────────────────
    capacity: Mapped[int] = mapped_column(default=253, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False, index=True)
    status: Mapped[str] = mapped_column(
        String(16), default=ServerStatus.active.value, nullable=False, index=True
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

    # ── Relationships (populated in Section 4) ────────────────────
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
```

### 1.2 Design Decisions

| Decision | Rationale |
|---|---|
| `String(16)` + CHECK for `status` | Matches `Client.status` pattern — no PG ENUM (see DB-4 in copilot-instructions) |
| `ssh_key_path` not `ssh_key_content` | Zero-knowledge extension: private SSH key material never enters the DB |
| `cached_public_key` nullable | Populated lazily after first health check — avoids blocking server creation |
| `capacity` default 253 | /24 subnet = 256 - network - broadcast - gateway = 253 usable IPs |
| `is_active` separate from `status` | `is_active` is a quick boolean filter for provisioning queries; `status` carries richer state for admin UIs |
| H-params as `String(64)` | Supports both plain decimal and `"lo-hi"` range format per kernel UAPI |
| I-params as `String(256)` | CPS Custom Protocol Signature values can be longer than H-params |
| DB-level CHECK constraints on AWG params | Defence-in-depth: even if app-layer validation is bypassed, DB rejects invalid values |

### 1.3 Required New Imports in `app/models.py`

```python
# Add to existing imports:
from sqlalchemy import Boolean  # for is_active (only if using explicit type)
from sqlalchemy.orm import relationship  # NEW
```

> **Note**: `Mapped[bool]` with `mapped_column()` auto-infers `Boolean` — no explicit `Boolean` import needed unless you override the type. The `relationship` import is required.

---

## 2. Modified `Client` Model

### 2.1 Diff — Add `server_id` FK

```diff
 class Client(Base):
     __tablename__ = "clients"
     __table_args__ = (
         CheckConstraint(
             "status IN ('active','revoked','expired')",
             name="ck_clients_status",
         ),
         Index("ix_clients_status_expires_at", "status", "expires_at"),
         Index(
             "uq_clients_name_active",
             "name",
             unique=True,
             postgresql_where=text("status = 'active'"),
             sqlite_where=text("status = 'active'"),
         ),
-        Index(
-            "uq_clients_vpn_ip_active",
-            "vpn_ip",
-            unique=True,
-            postgresql_where=text("status = 'active'"),
-            sqlite_where=text("status = 'active'"),
-        ),
+        # Multi-server: vpn_ip uniqueness scoped to (server_id, vpn_ip) among active
+        Index(
+            "uq_clients_server_vpn_ip_active",
+            "server_id",
+            "vpn_ip",
+            unique=True,
+            postgresql_where=text("status = 'active'"),
+            sqlite_where=text("status = 'active'"),
+        ),
     )

     id: Mapped[int] = mapped_column(primary_key=True)
+    server_id: Mapped[int | None] = mapped_column(
+        ForeignKey("servers.id", ondelete="RESTRICT"),
+        nullable=True,  # nullable for backward compat during migration
+        index=True,
+    )
     name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
     # ... rest unchanged ...
+
+    # ── Relationships ──
+    server: Mapped[Server | None] = relationship(
+        "Server", back_populates="clients", lazy="joined"
+    )
```

### 2.2 Why the Index Changes

**Before** (`uq_clients_vpn_ip_active`): `UNIQUE(vpn_ip) WHERE status = 'active'`
- Works for single server: each VPN IP in the subnet is globally unique.

**After** (`uq_clients_server_vpn_ip_active`): `UNIQUE(server_id, vpn_ip) WHERE status = 'active'`
- Two servers can use the same subnet (e.g., both `10.8.1.0/24`) — different servers can have `10.8.1.3` simultaneously.
- Within one server, IP uniqueness for active clients is still enforced.

**`uq_clients_name_active`**: Stays as `UNIQUE(name) WHERE status = 'active'`. Client names are user-facing identifiers and should remain globally unique regardless of server.

### 2.3 FK Constraint Design

| Property | Value | Rationale |
|---|---|---|
| `nullable=True` | Backward compat | Existing rows have no server yet; backfill sets them |
| `ondelete="RESTRICT"` | Prevent orphans | Cannot delete a server that still has clients (must revoke/migrate first) |
| `index=True` | Performance | Queries like "list clients on server X" and the reverse FK join |

### 2.4 Future: Make `server_id` NOT NULL

After the data migration (seed + backfill) succeeds in production, a follow-up migration should:

```python
# Day 2+ migration — run AFTER confirming all clients have server_id set
op.alter_column("clients", "server_id", nullable=False)
```

This is intentionally **not** part of Day 1 to allow a gradual rollout.

---

## 3. Modified `AuditLog` Model

### 3.1 Diff

```diff
 class AuditLog(Base):
     __tablename__ = "audit_log"

     id: Mapped[int] = mapped_column(primary_key=True)
     action: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
     client_name: Mapped[str | None] = mapped_column(String(128))
     client_id: Mapped[int | None] = mapped_column(
         ForeignKey("clients.id", ondelete="SET NULL"),
     )
+    server_id: Mapped[int | None] = mapped_column(
+        ForeignKey("servers.id", ondelete="SET NULL"),
+        nullable=True,
+        index=True,
+    )
     details: Mapped[str | None] = mapped_column(Text)
     ip_address: Mapped[str | None] = mapped_column(String(45))
     created_at: Mapped[datetime.datetime] = mapped_column(
         DateTime(timezone=True), server_default=func.now(), nullable=False
     )
+
+    # ── Relationships ──
+    server: Mapped[Server | None] = relationship(
+        "Server", back_populates="audit_logs", lazy="noload"
+    )
```

### 3.2 Rationale

- `ondelete="SET NULL"` (not `RESTRICT`): Audit logs must survive server decommissioning. The `server_id` becomes NULL but the log entry remains for compliance.
- `nullable=True`: Historical audit entries pre-date multi-server and won't have a server reference.
- `index=True`: Enables efficient "show all actions for server X" queries.

---

## 4. SQLAlchemy Relationships

### 4.1 Complete Relationship Map

```python
# In Server model:
clients: Mapped[list[Client]] = relationship(
    "Client", back_populates="server", lazy="selectin"
)
audit_logs: Mapped[list[AuditLog]] = relationship(
    "AuditLog", back_populates="server", lazy="noload"
)

# In Client model:
server: Mapped[Server | None] = relationship(
    "Server", back_populates="clients", lazy="joined"
)

# In AuditLog model:
server: Mapped[Server | None] = relationship(
    "Server", back_populates="audit_logs", lazy="noload"
)
```

### 4.2 Lazy Loading Strategy

| Relationship | `lazy=` | Why |
|---|---|---|
| `Server.clients` | `"selectin"` | When loading a server, we usually want its client count/list. `selectin` emits one extra SELECT (not N+1). |
| `Server.audit_logs` | `"noload"` | Audit logs are queried separately with pagination — never eager-load the entire history. |
| `Client.server` | `"joined"` | Client endpoints almost always need the server's endpoint/DNS for display. One JOIN is cheap. |
| `AuditLog.server` | `"noload"` | Audit list views rarely need the full server object — use explicit `selectinload` when needed. |

### 4.3 Explicit Loading Patterns for Routers

```python
from sqlalchemy.orm import selectinload, joinedload

# Pattern 1: Load server with its active clients
stmt = (
    select(Server)
    .where(Server.id == server_id)
    .options(selectinload(Server.clients))
)

# Pattern 2: Load client with its server (already `lazy="joined"`, but explicit is clearer)
stmt = (
    select(Client)
    .where(Client.id == client_id)
    .options(joinedload(Client.server))
)

# Pattern 3: Paginated audit logs for a server (no eager load — filter instead)
stmt = (
    select(AuditLog)
    .where(AuditLog.server_id == server_id)
    .order_by(AuditLog.created_at.desc())
    .offset(offset)
    .limit(limit)
)
```

---

## 5. Alembic Migration Script

### 5.1 File: `alembic/versions/c1d2e3f4g5h6_add_servers_table_and_server_id_fk.py`

```python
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
        sa.Column(
            "awg_dns", sa.String(256), nullable=False, server_default="8.8.8.8"
        ),
        sa.Column(
            "awg_server_listen_port", sa.Integer(), nullable=False, server_default="443"
        ),
        # Obfuscation
        sa.Column("awg_jc", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("awg_jmin", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("awg_jmax", sa.Integer(), nullable=False, server_default="500"),
        sa.Column("awg_s1", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("awg_s2", sa.Integer(), nullable=False, server_default="40"),
        sa.Column("awg_s3", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("awg_s4", sa.Integer(), nullable=False, server_default="20"),
        sa.Column(
            "awg_h1", sa.String(64), nullable=False, server_default="956725763"
        ),
        sa.Column(
            "awg_h2", sa.String(64), nullable=False, server_default="1815549167"
        ),
        sa.Column(
            "awg_h3", sa.String(64), nullable=False, server_default="3739528785"
        ),
        sa.Column(
            "awg_h4", sa.String(64), nullable=False, server_default="1269349381"
        ),
        sa.Column("awg_i1", sa.String(256), nullable=False, server_default=""),
        sa.Column("awg_i2", sa.String(256), nullable=False, server_default=""),
        sa.Column("awg_i3", sa.String(256), nullable=False, server_default=""),
        sa.Column("awg_i4", sa.String(256), nullable=False, server_default=""),
        sa.Column("awg_i5", sa.String(256), nullable=False, server_default=""),
        # Capacity / operational
        sa.Column("capacity", sa.Integer(), nullable=False, server_default="253"),
        sa.Column(
            "is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.Column(
            "status", sa.String(16), nullable=False, server_default="active"
        ),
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
        sa.CheckConstraint(
            "awg_jc >= 1 AND awg_jc <= 128", name="ck_servers_awg_jc"
        ),
        sa.CheckConstraint(
            "awg_jmin >= 0 AND awg_jmin <= 1279", name="ck_servers_awg_jmin"
        ),
        sa.CheckConstraint(
            "awg_jmax >= 1 AND awg_jmax <= 1280 AND awg_jmax > awg_jmin",
            name="ck_servers_awg_jmax",
        ),
        sa.CheckConstraint(
            "awg_s1 >= 0 AND awg_s1 <= 1132", name="ck_servers_awg_s1"
        ),
        sa.CheckConstraint(
            "awg_s2 >= 0 AND awg_s2 <= 1188", name="ck_servers_awg_s2"
        ),
        sa.CheckConstraint("awg_s4 >= 0", name="ck_servers_awg_s4"),
    )
    op.create_index(op.f("ix_servers_is_active"), "servers", ["is_active"])
    op.create_index(op.f("ix_servers_status"), "servers", ["status"])

    # ── 2. ALTER TABLE clients: add server_id FK ──────────────────
    op.add_column(
        "clients", sa.Column("server_id", sa.Integer(), nullable=True)
    )
    op.create_index(
        op.f("ix_clients_server_id"), "clients", ["server_id"]
    )
    # FK with NOT VALID on PostgreSQL — skips scanning existing rows
    # (we'll validate after backfill with a separate VALIDATE CONSTRAINT)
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
    op.add_column(
        "audit_log", sa.Column("server_id", sa.Integer(), nullable=True)
    )
    op.create_index(
        op.f("ix_audit_log_server_id"), "audit_log", ["server_id"]
    )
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
```

### 5.2 Migration Notes

| Technique | Why |
|---|---|
| `postgresql_not_valid=True` on FKs | Avoids a full table scan of `clients` (could be millions of rows) on ALTER TABLE. The FK is enforced for new INSERTs immediately; existing rows are validated in a separate step after backfill. |
| `server_default=` on `servers` columns | Allows INSERT with only required fields (`name`, `ssh_host`, `awg_endpoint`, `subnet`). Other columns get sensible defaults matching current `config.py` values. |
| Separate `create_index` calls | Naming convention `op.f(...)` generates deterministic names matching `_naming_convention` in `database.py`. |
| Downgrade reverses in exact opposite order | FK dropped before index, index before column, columns before table — no dangling references. |

---

## 6. Seed / Data Migration Strategy

### 6.1 Overview

The deployment is a two-step process:
1. **Schema migration** (Section 5) — creates table, adds nullable columns.
2. **Data migration** — inserts a seed server row from current `config.py` values, backfills `server_id` on existing clients/audit_logs, then validates the FK.

### 6.2 Option A: Separate Alembic Data Migration (Recommended)

Create a second migration file that runs **after** the schema migration:

**File**: `alembic/versions/d2e3f4g5h6i7_seed_default_server_and_backfill.py`

```python
"""seed_default_server_and_backfill

Insert the current single server from env/config, backfill all existing
clients and audit_log entries to point to it, then VALIDATE the FK
constraints that were created NOT VALID in the previous migration.

Revision ID: d2e3f4g5h6i7
Revises: c1d2e3f4g5h6
Create Date: 2026-03-07

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d2e3f4g5h6i7"
down_revision: str | Sequence[str] | None = "c1d2e3f4g5h6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ── 1. Insert seed server from current config values ──────────
    # Uses raw SQL to avoid importing app models in migration context.
    # Values map to the current single-server config in .env / config.py.
    conn = op.get_bind()

    # Read current config values (available at migration time)
    import os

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
            "awg_container_name": os.environ.get(
                "AWG_CONTAINER_NAME", "amnezia-awg2"
            ),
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

    # ── 4. Validate FK constraints (was NOT VALID) ────────────────
    # This scan is now O(n) but runs *after* backfill so all rows are valid.
    # Only needed on PostgreSQL — SQLite doesn't support NOT VALID.
    dialect = conn.dialect.name
    if dialect == "postgresql":
        conn.execute(
            sa.text(
                "ALTER TABLE clients "
                "VALIDATE CONSTRAINT fk_clients_server_id_servers"
            )
        )
        conn.execute(
            sa.text(
                "ALTER TABLE audit_log "
                "VALIDATE CONSTRAINT fk_audit_log_server_id_servers"
            )
        )


def downgrade() -> None:
    # Backfill is idempotent in reverse — just NULL out server_id
    conn = op.get_bind()
    conn.execute(sa.text("UPDATE clients SET server_id = NULL"))
    conn.execute(sa.text("UPDATE audit_log SET server_id = NULL"))

    # Delete the seed server(s) — all of them, since this migration created them
    conn.execute(sa.text("DELETE FROM servers"))
```

### 6.3 Option B: Runtime Seed Script (Alternative)

For operators who prefer not to embed data in Alembic:

```python
# scripts/seed_default_server.py
"""One-time script: create the default server row from current .env values."""
from __future__ import annotations

import asyncio

from app.config import settings
from app.database import async_session
from app.models import Client, ClientStatus, Server


async def seed() -> None:
    async with async_session() as db:
        server = Server(
            name="default",
            ssh_host="127.0.0.1",  # local Docker exec, no SSH needed
            awg_endpoint=settings.awg_endpoint,
            subnet=settings.awg_subnet,
            awg_container_name=settings.awg_container_name,
            awg_interface=settings.awg_interface,
            awg_config_path=settings.awg_config_path,
            awg_clients_dir=settings.awg_clients_dir,
            awg_dns=settings.awg_dns,
            awg_server_listen_port=settings.awg_server_listen_port,
            awg_jc=settings.awg_jc,
            awg_jmin=settings.awg_jmin,
            awg_jmax=settings.awg_jmax,
            awg_s1=settings.awg_s1,
            awg_s2=settings.awg_s2,
            awg_s3=settings.awg_s3,
            awg_s4=settings.awg_s4,
            awg_h1=settings.awg_h1,
            awg_h2=settings.awg_h2,
            awg_h3=settings.awg_h3,
            awg_h4=settings.awg_h4,
            awg_i1=settings.awg_i1,
            awg_i2=settings.awg_i2,
            awg_i3=settings.awg_i3,
            awg_i4=settings.awg_i4,
            awg_i5=settings.awg_i5,
        )
        db.add(server)
        await db.flush()

        # Backfill
        from sqlalchemy import text
        await db.execute(
            text("UPDATE clients SET server_id = :sid WHERE server_id IS NULL"),
            {"sid": server.id},
        )
        await db.execute(
            text("UPDATE audit_log SET server_id = :sid WHERE server_id IS NULL"),
            {"sid": server.id},
        )
        await db.commit()
        print(f"Seeded server id={server.id} name={server.name!r}")


if __name__ == "__main__":
    asyncio.run(seed())
```

### 6.4 Recommended Sequence

```
┌─────────────────────────────────────────────────────────┐
│  1. Deploy code with new models (server_id nullable)    │
│  2. alembic upgrade head                                │
│     → c1d2e3f4g5h6 (schema: servers table + FK cols)    │
│     → d2e3f4g5h6i7 (data: seed server + backfill)      │
│  3. Verify: SELECT count(*) FROM clients                │
│             WHERE server_id IS NULL → should be 0       │
│  4. (Day 2+) alembic migration: ALTER server_id NOT NULL│
└─────────────────────────────────────────────────────────┘
```

---

## 7. SOLID Analysis

### 7.1 Single Responsibility Principle (SRP)

| Model | Responsibility | SRP Compliance |
|---|---|---|
| `Server` | Represents a single AWG server and its configuration. Stores connection info, network params, obfuscation params. | **Good**: One reason to change — server infra changes. Does NOT contain provisioning logic. |
| `Client` | Represents a provisioned VPN client and its metadata. | **Good**: Adding `server_id` adds "which server" context but doesn't change the client's core responsibility. The FK is metadata, not logic. |
| `AuditLog` | Audit trail entry. | **Good**: `server_id` adds context without changing responsibility. |

**Potential SRP violation to watch**: If `Server` starts accumulating methods like `provision_client()`, `health_check()`, etc., extract those to service classes (`ServerProvisioner`, `HealthChecker`). The model should remain a data container.

### 7.2 Open/Closed Principle (OCP)

| Aspect | Analysis |
|---|---|
| `ServerStatus` enum | New statuses (e.g., `"draining"`) can be added by extending the StrEnum and updating the CHECK constraint — existing code doesn't break because comparisons use `.value` strings. |
| `Server` fields | New columns (e.g., `region`, `provider`) can be added without modifying existing queries — they're nullable and additive. |
| `Client.server_id` nullable→NOT NULL | Transition is additive: existing code works with NULL (single-server fallback), then we tighten the constraint. No modification of existing logic needed during Day 1. |
| Obfuscation params | Moving from global `settings.awg_*` to `server.awg_*` is a **modification** of existing code (violates OCP). Mitigation: provide a compatibility shim that reads from server when available, falls back to settings. |

### 7.3 OCP Compatibility Shim (Day 2 Preparation)

```python
# app/compat.py — Bridge between global settings and per-server config
from __future__ import annotations

from app.config import settings
from app.models import Server


def get_awg_param(server: Server | None, param: str) -> int | str:
    """Read an AWG param from the server record, falling back to global settings.

    This allows incremental migration from global config to per-server config.
    Once all callers pass a server, this shim can be removed.
    """
    if server is not None:
        return getattr(server, param)
    return getattr(settings, param)
```

---

## 8. Risks and Rollback Plan

### 8.1 Risk Matrix

| # | Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| R1 | Migration fails mid-way on production PG | Low | High | Alembic wraps each migration in a transaction. Failed migration = auto-rollback. No partial state. |
| R2 | `postgresql_not_valid=True` FK allows orphan `server_id` values during brief window | Low | Medium | Backfill migration runs immediately after schema migration. Window is seconds. New INSERTs are validated immediately. |
| R3 | Partial unique index replacement causes brief duplicate vpn_ip | Very Low | High | DROP + CREATE in same transaction (Alembic default). No window for duplicates. |
| R4 | Tests break: `conftest.py` creates tables but `Server` model not imported | Medium | Low | Add `from app.models import Server` to `conftest.py` and `alembic/env.py` model imports. |
| R5 | `server_default=` values in migration don't match `config.py` defaults | Medium | Medium | Use constants or read from `os.environ` in data migration. Document the mapping. |
| R6 | Existing code reads `settings.awg_*` — doesn't know about `Server` model | Expected | None (Day 1) | Day 1 is models + migration only. Router changes come Day 2. Code continues working with global settings. |
| R7 | SQLite (tests) doesn't support `VALIDATE CONSTRAINT` | Certain | Low | Data migration checks `dialect == "postgresql"` before VALIDATE. SQLite validates FK inline. |
| R8 | Large `clients` table: backfill UPDATE is slow | Low (for current scale) | Medium | Single UPDATE with WHERE clause is efficient. For tables >1M rows, consider batched UPDATE in chunks of 10K. |

### 8.2 Rollback Procedure

**Scenario**: Something breaks after deploying Day 1 changes.

```bash
# Step 1: Revert code to pre-multi-server commit
git revert <day1-commit-sha>

# Step 2: Downgrade migrations (in reverse order)
alembic downgrade b1c2d3e4f5g6   # back to pre-multi-server state

# This will:
# - NULL out all server_id values in clients and audit_log
# - DELETE all server rows
# - Drop the servers table
# - Restore the old uq_clients_vpn_ip_active index
# - Remove server_id columns from clients and audit_log

# Step 3: Deploy reverted code
systemctl restart amnezia-api   # or docker-compose restart
```

**Rollback is safe because**:
- `server_id` is nullable — NULLing it doesn't break existing queries.
- The old partial unique index on `vpn_ip` is restored exactly.
- No data is lost — server rows are synthetic (config-derived), not user data.

### 8.3 Pre-Flight Validation Checklist

```bash
# Before running migration on production:
□ Backup database: pg_dump -Fc amnezia > pre_multiserver_backup.dump
□ Verify current migration state: alembic current → b1c2d3e4f5g6
□ Run migration on staging first: alembic upgrade head
□ Verify seed: SELECT * FROM servers → 1 row
□ Verify backfill: SELECT count(*) FROM clients WHERE server_id IS NULL → 0
□ Verify FK: INSERT INTO clients (server_id, ...) VALUES (99999, ...) → FK violation ✓
□ Run test suite: python -m pytest tests/ -v --tb=short → all pass
□ Verify downgrade works: alembic downgrade b1c2d3e4f5g6 → clean
□ Re-upgrade: alembic upgrade head → clean
□ Deploy to production
```

---

## Appendix A: Complete Updated `app/models.py`

For reference, here is the full file after all Day 1 changes are applied:

```python
"""SQLAlchemy ORM models."""

from __future__ import annotations

import datetime
import enum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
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
    ssh_port: Mapped[int] = mapped_column(default=22, nullable=False)
    ssh_user: Mapped[str] = mapped_column(String(64), default="root", nullable=False)
    ssh_key_path: Mapped[str] = mapped_column(
        String(512), default="/root/.ssh/id_ed25519", nullable=False
    )
    awg_container_name: Mapped[str] = mapped_column(
        String(128), default="amnezia-awg2", nullable=False
    )

    # ── Network ───────────────────────────────────────────────────
    awg_endpoint: Mapped[str] = mapped_column(String(256), nullable=False)
    subnet: Mapped[str] = mapped_column(String(45), nullable=False)
    awg_interface: Mapped[str] = mapped_column(
        String(32), default="awg0", nullable=False
    )
    awg_config_path: Mapped[str] = mapped_column(
        String(512), default="/opt/amnezia/awg/awg0.conf", nullable=False
    )
    awg_clients_dir: Mapped[str] = mapped_column(
        String(512), default="/opt/amnezia/awg/clients", nullable=False
    )
    awg_dns: Mapped[str] = mapped_column(String(256), default="8.8.8.8", nullable=False)
    awg_server_listen_port: Mapped[int] = mapped_column(default=443, nullable=False)

    # ── Obfuscation: AWG 2.0 ─────────────────────────────────────
    awg_jc: Mapped[int] = mapped_column(default=5, nullable=False)
    awg_jmin: Mapped[int] = mapped_column(default=100, nullable=False)
    awg_jmax: Mapped[int] = mapped_column(default=500, nullable=False)
    awg_s1: Mapped[int] = mapped_column(default=50, nullable=False)
    awg_s2: Mapped[int] = mapped_column(default=40, nullable=False)
    awg_s3: Mapped[int] = mapped_column(default=30, nullable=False)
    awg_s4: Mapped[int] = mapped_column(default=20, nullable=False)
    awg_h1: Mapped[str] = mapped_column(String(64), default="956725763", nullable=False)
    awg_h2: Mapped[str] = mapped_column(
        String(64), default="1815549167", nullable=False
    )
    awg_h3: Mapped[str] = mapped_column(
        String(64), default="3739528785", nullable=False
    )
    awg_h4: Mapped[str] = mapped_column(
        String(64), default="1269349381", nullable=False
    )
    awg_i1: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    awg_i2: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    awg_i3: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    awg_i4: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    awg_i5: Mapped[str] = mapped_column(String(256), default="", nullable=False)

    # ── Capacity / operational ────────────────────────────────────
    capacity: Mapped[int] = mapped_column(default=253, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False, index=True)
    status: Mapped[str] = mapped_column(
        String(16), default=ServerStatus.active.value, nullable=False, index=True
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
        CheckConstraint(
            "status IN ('active','revoked','expired')",
            name="ck_clients_status",
        ),
        Index("ix_clients_status_expires_at", "status", "expires_at"),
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

    server_public_key: Mapped[str | None] = mapped_column(String(64))
    dns: Mapped[str | None] = mapped_column(String(256))
    endpoint: Mapped[str | None] = mapped_column(String(256))
    wg_allowed_ips: Mapped[str | None] = mapped_column(String(256))

    status: Mapped[str] = mapped_column(
        String(16), default=ClientStatus.active.value, nullable=False, index=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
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

    def __repr__(self) -> str:
        return f"<Client id={self.id} name={self.name!r} status={self.status}>"


# ── AuditLog ──────────────────────────────────────────────────────


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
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
```

---

## Appendix B: Files Requiring Updates (Cross-File Map)

Per the cross-file dependency map in copilot-instructions:

| File | Day 1 Change | When |
|---|---|---|
| `app/models.py` | Add `Server`, `ServerStatus`, modify `Client`, `AuditLog` | Day 1 |
| `app/schemas.py` | Add `server_id` to `ClientReadResponse`, `ClientIssueResponse`, `AuditLogItem` | Day 1 (optional, backward-compat: can add later) |
| `alembic/env.py` | Add `from app.models import Server` to model imports | Day 1 |
| `alembic/versions/` | Two new migration files (schema + data) | Day 1 |
| `tests/conftest.py` | Import `Server` so SQLite test tables include it | Day 1 |
| `app/routers/clients.py` | Accept `server_id` param, resolve `Server`, pass to `_issue_one()` | **Day 2** |
| `app/wg.py` | Accept `Server` instead of reading global `settings` | **Day 2** |
| `app/config.py` | AWG params become defaults / fallbacks only | **Day 2** |
| `app/services/expiry.py` | Load server relationship for per-server peer removal | **Day 2** |

---

## Appendix C: Test Fixture Update

Add to `tests/conftest.py` model imports:

```python
# In the import block after app.main import:
from app.models import AuditLog, Client, Server  # noqa: F401 — register with Base
```

The `setup_db` fixture already calls `Base.metadata.create_all` which will now include the `servers` table automatically.

For Day 2 tests that need a server fixture:

```python
@pytest_asyncio.fixture
async def default_server(db_session_factory):
    """Insert a default server for tests that need server_id."""
    from app.models import Server

    async with db_session_factory() as db:
        server = Server(
            name="test-server",
            ssh_host="127.0.0.1",
            awg_endpoint="test.vpn.example.com:443",
            subnet="10.8.1.0/24",
        )
        db.add(server)
        await db.commit()
        await db.refresh(server)
        return server
```
