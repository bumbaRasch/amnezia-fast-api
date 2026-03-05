"""Integration tests — auth, health, audit, security headers (no Docker mocks)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.database import get_db
from app.main import app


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
    # In test env: container is not running, but DB (in-memory SQLite) is alive
    assert data["status"] in ("ok", "degraded")
    assert data["db_ok"] is True
    assert isinstance(data["container_running"], bool)
    assert isinstance(data["active_peers"], int)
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
    # Standard prometheus-fastapi-instrumentator metric
    assert "http_request_duration_seconds" in body or "http_requests_total" in body


@pytest.mark.asyncio
async def test_metrics_contains_default_histogram(client, auth_headers):
    """After a real request, /metrics should contain the default histogram."""
    # Make a request so the histogram has data
    await client.get("/api/v1/clients", headers=auth_headers)
    resp = await client.get("/metrics", headers=auth_headers)
    assert resp.status_code == 200
    assert "http_request_duration" in resp.text
