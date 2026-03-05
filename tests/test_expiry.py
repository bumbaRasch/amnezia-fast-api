"""Integration tests — expire_clients_once background task."""

from __future__ import annotations

import datetime
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.services.expiry import expire_clients_once
from app.models import AuditLog, Client, ClientStatus
from conftest import async_session_test


@pytest.mark.asyncio
async def test_expire_clients_once_expires_past_due(mock_wg):
    """expire_clients_once should set status=expired for past-due clients."""
    async with async_session_test() as db:
        c = Client(
            name="expire-me",
            vpn_ip="10.8.1.99",
            public_key="PUBKEY_EXPIRE_TEST_XXXXXXXXXXXXXX==",
            status=ClientStatus.active.value,
            expires_at=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1),
        )
        db.add(c)
        await db.commit()

    with (
        patch("app.services.expiry.remove_peer_from_server", new_callable=AsyncMock) as mock_remove,
        patch("app.services.expiry.delete_client_config_file", new_callable=AsyncMock, return_value=True) as mock_del,
        patch("app.services.expiry.async_session", async_session_test),
    ):
        count = await expire_clients_once()

    assert count == 1
    mock_remove.assert_awaited_once()
    mock_del.assert_awaited_once_with("expire-me")

    # Verify DB state
    async with async_session_test() as db:
        result = await db.execute(select(Client).where(Client.name == "expire-me"))
        client = result.scalar_one()
        assert client.status == ClientStatus.expired.value
        assert client.deactivated_at is not None

        # Verify audit log
        result = await db.execute(select(AuditLog).where(AuditLog.action == "expire"))
        log = result.scalar_one()
        assert log.client_name == "expire-me"


@pytest.mark.asyncio
async def test_expire_clients_once_ignores_future():
    """Clients with expires_at in the future should NOT be expired."""
    async with async_session_test() as db:
        c = Client(
            name="not-yet",
            vpn_ip="10.8.1.98",
            public_key="PUBKEY_FUTURE_TEST_XXXXXXXXXXXXXXX==",
            status=ClientStatus.active.value,
            expires_at=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=24),
        )
        db.add(c)
        await db.commit()

    with patch("app.services.expiry.async_session", async_session_test):
        count = await expire_clients_once()

    assert count == 0

    async with async_session_test() as db:
        result = await db.execute(select(Client).where(Client.name == "not-yet"))
        client = result.scalar_one()
        assert client.status == ClientStatus.active.value


@pytest.mark.asyncio
async def test_expire_clients_once_ignores_already_revoked():
    """Already revoked clients should not be touched by expiry checker."""
    async with async_session_test() as db:
        c = Client(
            name="already-gone",
            vpn_ip="10.8.1.97",
            public_key="PUBKEY_REVOKED_TEST_XXXXXXXXXXXXX==",
            status=ClientStatus.revoked.value,
            expires_at=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1),
            deactivated_at=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2),
        )
        db.add(c)
        await db.commit()

    with patch("app.services.expiry.async_session", async_session_test):
        count = await expire_clients_once()

    assert count == 0

    async with async_session_test() as db:
        result = await db.execute(select(Client).where(Client.name == "already-gone"))
        client = result.scalar_one()
        assert client.status == ClientStatus.revoked.value


@pytest.mark.asyncio
async def test_expire_clients_once_ignores_no_expiry():
    """Clients with no expires_at should not be expired."""
    async with async_session_test() as db:
        c = Client(
            name="forever",
            vpn_ip="10.8.1.96",
            public_key="PUBKEY_NOEXPIRY_TEST_XXXXXXXXXXXX==",
            status=ClientStatus.active.value,
            expires_at=None,
        )
        db.add(c)
        await db.commit()

    with patch("app.services.expiry.async_session", async_session_test):
        count = await expire_clients_once()

    assert count == 0

    async with async_session_test() as db:
        result = await db.execute(select(Client).where(Client.name == "forever"))
        client = result.scalar_one()
        assert client.status == ClientStatus.active.value
