"""Custom Prometheus business metrics for VPN provisioning.

Exposes operational counters (issue / revoke / expire) and capacity gauges
(active clients, free IPs) that are critical for alerting and capacity planning.

Gauge values are refreshed periodically by a lightweight background task
(gauge_updater_loop) to avoid hitting the DB on every /metrics scrape.
"""

from __future__ import annotations

import asyncio
import ipaddress
import time

from prometheus_client import Counter, Gauge
from sqlalchemy import func, select

from app.logging_config import get_logger

logger = get_logger(__name__)

# ── Counters (incremented at event time) ──────────────────────────

CLIENTS_ISSUED = Counter(
    "vpn_clients_issued_total",
    "Total number of VPN client configs issued",
)

CLIENTS_REVOKED = Counter(
    "vpn_clients_revoked_total",
    "Total number of VPN clients revoked",
)

CLIENTS_EXPIRED = Counter(
    "vpn_clients_expired_total",
    "Total number of VPN clients auto-expired",
)

# ── Gauges (refreshed by background task) ─────────────────────────

CLIENTS_ACTIVE = Gauge(
    "vpn_clients_active",
    "Current number of active VPN clients",
)

IP_POOL_AVAILABLE = Gauge(
    "vpn_ip_pool_available",
    "Number of free IP addresses in the VPN subnet",
)

IP_POOL_TOTAL = Gauge(
    "vpn_ip_pool_total",
    "Total usable IP addresses in the VPN subnet (excludes network, broadcast, gateway)",
)

CLIENTS_BY_STATUS = Gauge(
    "vpn_clients",
    "Number of VPN clients by current status",
    ["status"],
)

# ── Operational health gauges ─────────────────────────────────────

GAUGE_REFRESH_LAST_SUCCESS = Gauge(
    "vpn_gauge_refresh_last_success_timestamp_seconds",
    "Unix timestamp of last successful gauge refresh from DB",
)

GAUGE_REFRESH_ERRORS = Counter(
    "vpn_gauge_refresh_errors_total",
    "Total number of failed gauge refresh attempts",
)

DB_POOL_CHECKED_OUT = Gauge(
    "vpn_db_pool_checked_out",
    "DB connections currently in use",
)

DB_POOL_OVERFLOW = Gauge(
    "vpn_db_pool_overflow",
    "DB connections in overflow above pool_size",
)

DB_POOL_CHECKEDIN = Gauge(
    "vpn_db_pool_checkedin",
    "DB connections available (idle) in pool",
)

# ── Per-server gauges (new — Day 4) ──────────────────────────────

SERVER_ACTIVE_PEERS = Gauge(
    "vpn_server_active_peers",
    "Active peers on a specific server",
    ["server_id", "server_name"],
)

SERVER_FREE_IPS = Gauge(
    "vpn_server_free_ips",
    "Free IP addresses on a specific server",
    ["server_id", "server_name"],
)

SERVER_HEALTH_STATUS = Gauge(
    "vpn_server_health_status",
    "Server health status (1.0=ok, 0.5=degraded, 0.0=unreachable)",
    ["server_id", "server_name"],
)

SERVER_CAPACITY = Gauge(
    "vpn_server_capacity",
    "Max client capacity of a server",
    ["server_id", "server_name"],
)

# ── Operational counters (new — Day 4) ───────────────────────────

SERVERS_CREATED = Counter(
    "vpn_servers_created_total",
    "Total number of servers registered",
)

SERVERS_DELETED = Counter(
    "vpn_servers_decommissioned_total",
    "Total number of servers decommissioned",
)


async def refresh_gauges() -> None:
    """Query the DB and update gauge values — both aggregate and per-server.

    Imports are deferred to avoid circular dependencies with database/models.
    """
    from app.database import async_session, engine
    from app.models import Client, ClientStatus, Server, ServerStatus

    try:
        async with async_session() as db:
            # Per-status client counts in one query
            result = await db.execute(
                select(Client.status, func.count(Client.id)).group_by(Client.status)
            )
            status_counts: dict[str, int] = dict(result.all())

            active_count = status_counts.get(ClientStatus.active.value, 0)
            revoked_count = status_counts.get(ClientStatus.revoked.value, 0)
            expired_count = status_counts.get(ClientStatus.expired.value, 0)

            # Legacy single gauge (kept for backward compatibility)
            CLIENTS_ACTIVE.set(active_count)

            # Labeled gauge — preferred for dashboards
            CLIENTS_BY_STATUS.labels(status="active").set(active_count)
            CLIENTS_BY_STATUS.labels(status="revoked").set(revoked_count)
            CLIENTS_BY_STATUS.labels(status="expired").set(expired_count)

            # ── Per-server metrics ────────────────────────────────
            servers_result = await db.execute(
                select(Server).where(Server.status != ServerStatus.decommissioned.value)
            )
            servers = servers_result.scalars().all()

            total_usable = 0
            total_used = 0
            for server in servers:
                sid = str(server.id)
                sname = server.name

                # Active clients on this server
                server_active = (
                    await db.execute(
                        select(func.count(Client.id)).where(
                            Client.server_id == server.id,
                            Client.status == ClientStatus.active.value,
                        )
                    )
                ).scalar_one()

                SERVER_ACTIVE_PEERS.labels(server_id=sid, server_name=sname).set(
                    server_active
                )
                SERVER_CAPACITY.labels(server_id=sid, server_name=sname).set(
                    server.capacity
                )

                # Free IPs
                net = ipaddress.IPv4Network(server.subnet, strict=False)
                usable = net.num_addresses - 3  # -network -broadcast -gateway
                free = max(usable - server_active, 0)
                SERVER_FREE_IPS.labels(server_id=sid, server_name=sname).set(free)
                total_usable += usable
                total_used += server_active

            # Aggregate IP pool
            IP_POOL_TOTAL.set(total_usable)
            IP_POOL_AVAILABLE.set(max(total_usable - total_used, 0))

        # DB pool metrics (only available for connection-pooled drivers like asyncpg)
        pool = engine.pool
        if hasattr(pool, "checkedout"):
            DB_POOL_CHECKED_OUT.set(pool.checkedout())
            DB_POOL_OVERFLOW.set(pool.overflow())
            DB_POOL_CHECKEDIN.set(pool.checkedin())

        # Mark successful refresh timestamp for staleness alerting
        GAUGE_REFRESH_LAST_SUCCESS.set(time.time())
    except Exception:
        GAUGE_REFRESH_ERRORS.inc()
        logger.warning("metrics_gauge_refresh_failed", exc_info=True)


def clear_server_metrics(server_id: int, server_name: str) -> None:
    """Remove per-server gauge labels after decommission."""
    labels = {"server_id": str(server_id), "server_name": server_name}
    for gauge in (
        SERVER_ACTIVE_PEERS,
        SERVER_FREE_IPS,
        SERVER_HEALTH_STATUS,
        SERVER_CAPACITY,
    ):
        try:
            gauge.remove(*labels.values())
        except KeyError:
            pass  # label combination never set — OK


async def gauge_updater_loop(interval: int = 30) -> None:
    """Periodically refresh gauge metrics from the database."""
    logger.info("metrics gauge updater started", interval_seconds=interval)
    while True:
        try:
            await refresh_gauges()
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            logger.info("metrics gauge updater stopped")
            break
        except Exception:
            logger.warning("metrics gauge updater error (will retry)", exc_info=True)
            await asyncio.sleep(interval)
