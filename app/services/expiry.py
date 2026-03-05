"""Background task: auto-expire clients past their expires_at timestamp.

ARCH-6: Extracted from main.py into a dedicated service module
for single-responsibility and easier testing.
"""

from __future__ import annotations

import asyncio
import datetime

from sqlalchemy import select

from app.database import async_session
from app.logging_config import get_logger
from app.metrics import CLIENTS_EXPIRED
from app.models import AuditLog, Client, ClientStatus
from app.wg import delete_client_config_file, remove_peer_from_server

logger = get_logger(__name__)


async def expire_clients_once() -> int:
    """Find active clients past expires_at, mark them expired. Returns count."""
    now = datetime.datetime.now(datetime.timezone.utc)
    count = 0
    async with async_session() as db:
        result = await db.execute(
            select(Client).where(
                Client.status == ClientStatus.active.value,
                Client.expires_at.isnot(None),
                Client.expires_at <= now,
            )
        )
        expired = result.scalars().all()
        for client in expired:
            try:
                await remove_peer_from_server(client.public_key)
            except Exception:
                logger.exception(
                    "failed to remove peer during expiry",
                    client_name=client.name,
                )
            try:
                await delete_client_config_file(client.name)
            except Exception:
                logger.exception(
                    "failed to delete config during expiry",
                    client_name=client.name,
                )
            client.status = ClientStatus.expired.value
            client.deactivated_at = now
            db.add(
                AuditLog(
                    action="expire",
                    client_name=client.name,
                    client_id=client.id,
                    details="auto-expired by background task",
                )
            )
            count += 1
            logger.info(
                "auto-expired client",
                client_name=client.name,
                client_id=client.id,
            )
        if count:
            await db.commit()
            CLIENTS_EXPIRED.inc(count)
    return count


async def expiry_loop(interval: int) -> None:
    """Periodically check and expire clients."""
    logger.info("expiry checker started", interval_seconds=interval)
    while True:
        try:
            await asyncio.sleep(interval)
            expired = await expire_clients_once()
            if expired:
                logger.info("expiry check completed", expired_count=expired)
        except asyncio.CancelledError:
            logger.info("expiry checker stopped")
            break
        except Exception:
            logger.exception("expiry checker error (will retry)")
