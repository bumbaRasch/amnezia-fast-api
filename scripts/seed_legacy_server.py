#!/usr/bin/env python3
"""Seed the database with a Server row derived from env/settings.

Usage (one-shot, idempotent):

    python scripts/seed_legacy_server.py          # uses .env / env vars
    python scripts/seed_legacy_server.py --name my-vpn-de
    python scripts/seed_legacy_server.py --dry-run # print SQL, don't commit

This is intended for migrating a single-server deployment (pre-multi-server)
into the `servers` table so that existing clients can be associated with it.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

# Ensure project root is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings  # noqa: E402
from app.database import async_session  # noqa: E402
from app.logging_config import get_logger  # noqa: E402
from app.models import Server  # noqa: E402

logger = get_logger(__name__)


async def seed(name: str, *, dry_run: bool = False) -> None:
    """Insert one Server row from current settings (idempotent by name)."""
    async with async_session() as db:
        from sqlalchemy import select

        existing = await db.execute(select(Server).where(Server.name == name))
        if existing.scalar_one_or_none():
            logger.info("server already exists — skipping", name=name)
            return

        server = Server(
            name=name,
            ssh_host="localhost",
            awg_container_name=settings.awg_container_name,
            awg_endpoint=settings.awg_endpoint,
            subnet=settings.awg_subnet,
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

        if dry_run:
            logger.info(
                "DRY RUN — would insert server", name=name, endpoint=server.awg_endpoint
            )
            return

        db.add(server)
        await db.commit()
        await db.refresh(server)
        logger.info("server seeded", id=server.id, name=server.name)


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed legacy server into DB")
    parser.add_argument(
        "--name",
        default="legacy-server",
        help="Server name (default: legacy-server)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be done without committing",
    )
    args = parser.parse_args()
    asyncio.run(seed(args.name, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
