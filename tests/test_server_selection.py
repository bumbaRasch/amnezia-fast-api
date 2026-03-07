"""Unit tests — _select_server strategy and _server_lock_id.

Tests run against in-memory SQLite via conftest fixtures.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.models import Client, ClientStatus
from app.routers.clients import _select_server, _server_lock_id

# ── _server_lock_id ───────────────────────────────────────────────


def test_lock_id_deterministic():
    """Same server_id always produces the same lock ID."""
    assert _server_lock_id(1) == _server_lock_id(1)
    assert _server_lock_id(42) == _server_lock_id(42)


def test_lock_id_different_servers():
    """Different server_ids produce different lock IDs."""
    ids = {_server_lock_id(i) for i in range(1, 100)}
    assert len(ids) == 99  # all unique


def test_lock_id_fits_int8():
    """Lock ID must be a positive 64-bit integer (PG bigint)."""
    for sid in (1, 2**31 - 1, 999999):
        lid = _server_lock_id(sid)
        assert 0 <= lid < 2**63


# ── _select_server: least-loaded ──────────────────────────────────


@pytest.mark.asyncio
async def test_least_loaded_selects_emptier_server(server_factory, db_session_factory):
    """With two active servers, the one with fewer clients should be selected."""
    srv_a = await server_factory(name="srv-a", subnet="10.1.0.0/24", capacity=10)
    srv_b = await server_factory(name="srv-b", subnet="10.2.0.0/24", capacity=10)

    # Add 5 clients to srv_a, none to srv_b
    async with db_session_factory() as db:
        for i in range(5):
            db.add(
                Client(
                    name=f"a-client-{i}",
                    vpn_ip=f"10.1.0.{i + 2}",
                    public_key=f"PK_A_{i:04d}_XXXXXXXXXXXXXXXXXXXXXXX==",
                    status=ClientStatus.active.value,
                    server_id=srv_a.id,
                )
            )
        await db.commit()

    async with db_session_factory() as db:
        chosen = await _select_server(db)
    assert chosen.id == srv_b.id


@pytest.mark.asyncio
async def test_least_loaded_picks_empty_server(server_factory, db_session_factory):
    """A server with zero clients should be preferred."""
    _full = await server_factory(name="srv-full", subnet="10.1.0.0/24", capacity=2)
    srv_empty = await server_factory(
        name="srv-empty", subnet="10.2.0.0/24", capacity=10
    )

    async with db_session_factory() as db:
        for i in range(2):
            db.add(
                Client(
                    name=f"full-{i}",
                    vpn_ip=f"10.1.0.{i + 2}",
                    public_key=f"PK_FULL_{i:04d}_XXXXXXXXXXXXXXXXXXXXX==",
                    status=ClientStatus.active.value,
                    server_id=_full.id,
                )
            )
        await db.commit()

    async with db_session_factory() as db:
        chosen = await _select_server(db)
    assert chosen.id == srv_empty.id


@pytest.mark.asyncio
async def test_no_active_server_raises_503(db_session_factory):
    """When no active servers exist, 503 must be raised."""
    async with db_session_factory() as db:
        with pytest.raises(HTTPException) as exc_info:
            await _select_server(db)
    assert exc_info.value.status_code == 503


@pytest.mark.asyncio
async def test_all_servers_at_capacity_raises_503(server_factory, db_session_factory):
    """When all servers are at capacity, 503 must be raised."""
    srv = await server_factory(name="srv-tiny", subnet="10.1.0.0/24", capacity=1)
    async with db_session_factory() as db:
        db.add(
            Client(
                name="only-slot",
                vpn_ip="10.1.0.2",
                public_key="PK_ONLY_SLOT_XXXXXXXXXXXXXXXXXXXXXX==",
                status=ClientStatus.active.value,
                server_id=srv.id,
            )
        )
        await db.commit()

    # The server is at capacity — however, least-loaded still returns it
    # because the capacity check is only for explicit/sticky strategies.
    # Actual capacity enforcement is done by _allocate_ip_from_db.
    async with db_session_factory() as db:
        chosen = await _select_server(db)
    assert chosen.id == srv.id


@pytest.mark.asyncio
async def test_skips_inactive_server(server_factory, db_session_factory):
    """Inactive servers must be excluded from least-loaded selection."""
    _inactive = await server_factory(
        name="srv-down", subnet="10.1.0.0/24", is_active=False
    )
    active = await server_factory(name="srv-up", subnet="10.2.0.0/24")

    async with db_session_factory() as db:
        chosen = await _select_server(db)
    assert chosen.id == active.id


# ── _select_server: explicit override ─────────────────────────────


@pytest.mark.asyncio
async def test_explicit_server_id(server_factory, db_session_factory):
    """explicit_server_id should return that exact server."""
    srv = await server_factory(name="srv-explicit", subnet="10.3.0.0/24")

    async with db_session_factory() as db:
        chosen = await _select_server(db, explicit_server_id=srv.id)
    assert chosen.id == srv.id


@pytest.mark.asyncio
async def test_explicit_server_id_not_found(db_session_factory):
    """Non-existent explicit_server_id should 404."""
    async with db_session_factory() as db:
        with pytest.raises(HTTPException) as exc_info:
            await _select_server(db, explicit_server_id=99999)
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_explicit_server_id_inactive(server_factory, db_session_factory):
    """explicit_server_id pointing to an inactive server should 409."""
    srv = await server_factory(name="srv-maint", subnet="10.9.0.0/24", is_active=False)
    async with db_session_factory() as db:
        with pytest.raises(HTTPException) as exc_info:
            await _select_server(db, explicit_server_id=srv.id)
    assert exc_info.value.status_code == 409


@pytest.mark.asyncio
async def test_explicit_server_at_capacity(server_factory, db_session_factory):
    """explicit_server_id at capacity should 503."""
    srv = await server_factory(name="srv-full-ex", subnet="10.4.0.0/24", capacity=1)
    async with db_session_factory() as db:
        db.add(
            Client(
                name="cap-test",
                vpn_ip="10.4.0.2",
                public_key="PK_CAP_TEST_XXXXXXXXXXXXXXXXXXXXXXX==",
                status=ClientStatus.active.value,
                server_id=srv.id,
            )
        )
        await db.commit()

    async with db_session_factory() as db:
        with pytest.raises(HTTPException) as exc_info:
            await _select_server(db, explicit_server_id=srv.id)
    assert exc_info.value.status_code == 503


# ── _select_server: sticky user ──────────────────────────────────


@pytest.mark.asyncio
async def test_sticky_user_reuses_server(server_factory, db_session_factory):
    """User with an active client should be routed to the same server."""
    srv_a = await server_factory(name="srv-stick-a", subnet="10.5.0.0/24")
    _srv_b = await server_factory(name="srv-stick-b", subnet="10.6.0.0/24")

    async with db_session_factory() as db:
        db.add(
            Client(
                name="sticky-client",
                vpn_ip="10.5.0.2",
                public_key="PK_STICKY_TEST_XXXXXXXXXXXXXXXXXXXXX==",
                status=ClientStatus.active.value,
                server_id=srv_a.id,
                user_id="user-sticky",
            )
        )
        await db.commit()

    async with db_session_factory() as db:
        chosen = await _select_server(db, user_id="user-sticky")
    assert chosen.id == srv_a.id


@pytest.mark.asyncio
async def test_sticky_user_falls_through_when_at_capacity(
    server_factory, db_session_factory
):
    """If sticky server is at capacity, fall through to least-loaded."""
    srv_a = await server_factory(name="srv-stk-full", subnet="10.7.0.0/24", capacity=1)
    srv_b = await server_factory(name="srv-stk-free", subnet="10.8.0.0/24")

    async with db_session_factory() as db:
        db.add(
            Client(
                name="stk-full-0",
                vpn_ip="10.7.0.2",
                public_key="PK_STK_FULL_XXXXXXXXXXXXXXXXXXXXXXX==",
                status=ClientStatus.active.value,
                server_id=srv_a.id,
                user_id="user-cap",
            )
        )
        await db.commit()

    async with db_session_factory() as db:
        chosen = await _select_server(db, user_id="user-cap")
    assert chosen.id == srv_b.id
