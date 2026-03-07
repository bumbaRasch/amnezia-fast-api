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


async def refresh_gauges() -> None:
    """Query the DB and update gauge values.

    Imports are deferred to avoid circular dependencies with database/models.
    """
    from app.database import async_session, engine
    from app.models import Client, ClientStatus, Server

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

            # IP pool capacity — aggregate across all active servers
            servers_result = await db.execute(
                select(Server.id, Server.subnet).where(Server.is_active.is_(True))
            )
            total_usable = 0
            total_used = 0
            for server_id, subnet in servers_result.all():
                net = ipaddress.IPv4Network(subnet, strict=False)
                total_usable += net.num_addresses - 3  # -network -broadcast -gateway
                per_server = (
                    await db.execute(
                        select(func.count(Client.id)).where(
                            Client.server_id == server_id,
                            Client.status == ClientStatus.active.value,
                        )
                    )
                ).scalar_one()
                total_used += per_server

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
