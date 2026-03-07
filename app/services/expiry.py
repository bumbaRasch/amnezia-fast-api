"""Background task: auto-expire clients past their expires_at timestamp.

ARCH-6: Extracted from main.py into a dedicated service module
for single-responsibility and easier testing.
"""

from __future__ import annotations

import asyncio
import datetime

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.database import async_session
from app.logging_config import get_logger
from app.metrics import CLIENTS_EXPIRED
from app.models import AuditLog, Client, ClientStatus
from app.transports.base import ServerParams
from app.transports.factory import get_transport
from app.wg import delete_client_config_file, remove_peer_from_server

logger = get_logger(__name__)


async def expire_clients_once() -> int:
    """Find active clients past expires_at, mark them expired. Returns count."""
    now = datetime.datetime.now(datetime.UTC)
    count = 0
    async with async_session() as db:
        result = await db.execute(
            select(Client)
            .where(
                Client.status == ClientStatus.active.value,
                Client.expires_at.isnot(None),
                Client.expires_at <= now,
            )
            .options(selectinload(Client.server))
        )
        expired = result.scalars().all()
        for client in expired:
            # Determine transport and params from server association
            transport = None
            params = None
            if client.server and client.server.is_active:
                transport = get_transport(client.server)
                params = ServerParams.from_orm(client.server)
            else:
                logger.warning(
                    "cannot reach server for expiry — peer removal skipped",
                    client_name=client.name,
                    server_id=client.server_id,
                )

            if transport and params:
                try:
                    await remove_peer_from_server(
                        client.public_key, transport=transport, params=params
                    )
                except Exception:
                    logger.exception(
                        "failed to remove peer during expiry",
                        client_name=client.name,
                    )
                try:
                    await delete_client_config_file(
                        client.name,
                        transport=transport,
                        clients_dir=params.clients_dir,
                    )
                except Exception:
                    logger.exception(
                        "failed to delete config during expiry",
                        client_name=client.name,
                    )
            client.status = ClientStatus.expired.value
            client.deactivated_at = now
            server_detail = f" server={client.server.name}" if client.server else ""
            db.add(
                AuditLog(
                    action="expire",
                    client_name=client.name,
                    client_id=client.id,
                    server_id=client.server_id,
                    details=f"auto-expired by background task{server_detail}",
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
