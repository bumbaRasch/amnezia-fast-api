"""Integration tests — auth, health, audit, security headers (no Docker mocks)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.database import get_db
from app.main import app
from app.metrics import (
    CLIENTS_ACTIVE,
    CLIENTS_BY_STATUS,
    GAUGE_REFRESH_LAST_SUCCESS,
    IP_POOL_AVAILABLE,
    IP_POOL_TOTAL,
)


@pytest.mark.asyncio
async def test_ping_no_auth(client):
    """Liveness probe /ping must respond 200 without any auth headers."""
    resp = await client.get("/ping")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_list_clients_empty(client, auth_headers):
    resp = await client.get("/api/v1/clients", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["items"] == []
    assert data["total"] == 0
    assert data["page"] == 1
    assert "page_size" in data


@pytest.mark.asyncio
async def test_health_endpoint(client, auth_headers):
    resp = await client.get("/api/v1/health", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    # In test env: DB (in-memory SQLite) is alive, no servers seeded
    assert data["status"] in ("ok", "degraded")
    assert data["db_ok"] is True
    assert isinstance(data["active_clients"], int)
    assert isinstance(data["active_servers"], int)
    assert isinstance(data["free_ips"], int)
    assert data["version"] == "1.0.0"


@pytest.mark.asyncio
async def test_health_db_failure_returns_degraded(client, auth_headers):
    """TEST-1: When DB is unreachable, health returns db_ok=false + status='degraded'."""
    original_override = app.dependency_overrides[get_db]

    async def _broken_db():
        """Yield a session whose execute() always raises."""
        mock_session = AsyncMock()
        mock_session.execute.side_effect = RuntimeError("DB connection refused")
        yield mock_session

    app.dependency_overrides[get_db] = _broken_db
    try:
        resp = await client.get("/api/v1/health", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["db_ok"] is False
        assert data["status"] == "degraded"
    finally:
        app.dependency_overrides[get_db] = original_override


@pytest.mark.asyncio
async def test_auth_rejects_bad_token(client):
    resp = await client.get(
        "/api/v1/clients", headers={"Authorization": "Bearer wrong"}
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_auth_rejects_no_token(client):
    resp = await client.get("/api/v1/clients")
    assert resp.status_code in (401, 403)


@pytest.mark.asyncio
async def test_audit_empty_paginated(client, auth_headers):
    resp = await client.get("/api/v1/audit", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["items"] == []
    assert data["total"] == 0
    assert data["page"] == 1
    assert "page_size" in data


@pytest.mark.asyncio
async def test_security_headers_present(client, auth_headers):
    resp = await client.get("/api/v1/health", headers=auth_headers)
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert "X-Request-ID" in resp.headers
    assert resp.headers.get("Cache-Control") == "no-store"
    # SEC-1: XSS auditor disabled
    assert resp.headers.get("X-XSS-Protection") == "0"
    # SEC-2: strict CSP for API
    assert (
        resp.headers.get("Content-Security-Policy")
        == "default-src 'none'; frame-ancestors 'none'"
    )


# ── Prometheus metrics ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_metrics_endpoint_requires_auth(client):
    """Prometheus /metrics must reject unauthenticated requests."""
    resp = await client.get("/metrics")
    assert resp.status_code in (401, 403)


@pytest.mark.asyncio
async def test_metrics_endpoint_accessible_with_auth(client, auth_headers):
    """Prometheus /metrics returns metrics when Bearer token is provided."""
    resp = await client.get("/metrics", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.text
    # Standard prometheus-fastapi-instrumentator metric (awg_api_ namespace)
    assert (
        "awg_api_http_request_duration_seconds" in body
        or "http_request_duration_seconds" in body
    )


@pytest.mark.asyncio
async def test_metrics_contains_default_histogram(client, auth_headers):
    """After a real request, /metrics should contain the default histogram."""
    # Make a request so the histogram has data
    await client.get("/api/v1/clients", headers=auth_headers)
    resp = await client.get("/metrics", headers=auth_headers)
    assert resp.status_code == 200
    assert (
        "awg_api_http_request_duration" in resp.text
        or "http_request_duration" in resp.text
    )


# ── Custom business metrics ───────────────────────────────────────


@pytest.mark.asyncio
async def test_metrics_endpoint_exposes_business_gauges(client, auth_headers):
    """Custom VPN gauges (vpn_clients_active, vpn_ip_pool_available) appear in /metrics."""
    # Set gauge values so they appear in output
    CLIENTS_ACTIVE.set(5)
    IP_POOL_AVAILABLE.set(248)
    IP_POOL_TOTAL.set(253)
    CLIENTS_BY_STATUS.labels(status="active").set(5)
    CLIENTS_BY_STATUS.labels(status="revoked").set(2)
    CLIENTS_BY_STATUS.labels(status="expired").set(1)
    resp = await client.get("/metrics", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.text
    assert "vpn_clients_active" in body
    assert "vpn_ip_pool_available" in body
    assert "vpn_ip_pool_total" in body
    # Labeled gauge: vpn_clients{status="active"} etc.
    assert 'vpn_clients{status="active"}' in body
    assert 'vpn_clients{status="revoked"}' in body
    assert 'vpn_clients{status="expired"}' in body


@pytest.mark.asyncio
async def test_metrics_endpoint_exposes_business_counters(client, auth_headers):
    """Custom VPN counters (issued, revoked) appear in /metrics."""
    # Counters exist even at 0
    resp = await client.get("/metrics", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.text
    assert "vpn_clients_issued_total" in body
    assert "vpn_clients_revoked_total" in body
    assert "vpn_clients_expired_total" in body


@pytest.mark.asyncio
async def test_metrics_exposes_staleness_gauge(client, auth_headers):
    """vpn_gauge_refresh_last_success_timestamp_seconds gauge appears in /metrics."""
    GAUGE_REFRESH_LAST_SUCCESS.set(1700000000.0)
    resp = await client.get("/metrics", headers=auth_headers)
    assert resp.status_code == 200
    assert "vpn_gauge_refresh_last_success_timestamp_seconds" in resp.text


@pytest.mark.asyncio
async def test_metrics_exposes_operational_counters(client, auth_headers):
    """Operational health metrics (refresh errors, DB pool) appear in /metrics."""
    resp = await client.get("/metrics", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.text
    assert "vpn_gauge_refresh_errors_total" in body


# ── refresh_gauges() integration ──────────────────────────────────


@pytest.mark.asyncio
async def test_refresh_gauges_sets_correct_values(db_session_factory):
    """refresh_gauges() should query DB and set accurate gauge values."""
    from unittest.mock import patch

    from app.metrics import GAUGE_REFRESH_LAST_SUCCESS, refresh_gauges
    from app.models import Client, ClientStatus, Server

    async with db_session_factory() as db:
        # Seed a Server so IP pool metrics can aggregate
        db.add(
            Server(
                name="gauge-server",
                ssh_host="localhost",
                awg_endpoint="vpn.test.com:443",
                subnet="10.8.1.0/24",
            )
        )
        await db.flush()

        db.add(
            Client(
                name="rg1",
                vpn_ip="10.8.1.2",
                public_key="PK_RG1_AAAAAAAAAAAAAAAAAAAAAAAAA==",
                status=ClientStatus.active.value,
                server_id=1,
            )
        )
        db.add(
            Client(
                name="rg2",
                vpn_ip="10.8.1.3",
                public_key="PK_RG2_BBBBBBBBBBBBBBBBBBBBBBBBB==",
                status=ClientStatus.revoked.value,
            )
        )
        db.add(
            Client(
                name="rg3",
                vpn_ip="10.8.1.4",
                public_key="PK_RG3_CCCCCCCCCCCCCCCCCCCCCCCCC==",
                status=ClientStatus.expired.value,
            )
        )
        await db.commit()

    with patch("app.database.async_session", db_session_factory):
        await refresh_gauges()

    assert CLIENTS_ACTIVE._value.get() == 1
    assert CLIENTS_BY_STATUS.labels(status="active")._value.get() == 1
    assert CLIENTS_BY_STATUS.labels(status="revoked")._value.get() == 1
    assert CLIENTS_BY_STATUS.labels(status="expired")._value.get() == 1
    assert IP_POOL_TOTAL._value.get() > 0
    assert GAUGE_REFRESH_LAST_SUCCESS._value.get() > 0
