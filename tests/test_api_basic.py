"""Integration tests — auth, health, audit, security headers (no Docker mocks)."""

from __future__ import annotations

import pytest

from conftest import HEADERS


@pytest.mark.asyncio
async def test_list_clients_empty(client):
    resp = await client.get("/api/v1/clients", headers=HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["items"] == []
    assert data["total"] == 0
    assert data["page"] == 1
    assert "page_size" in data


@pytest.mark.asyncio
async def test_health_endpoint(client):
    resp = await client.get("/api/v1/health", headers=HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] in ("ok", "degraded")
    assert "version" in data


@pytest.mark.asyncio
async def test_auth_rejects_bad_token(client):
    resp = await client.get("/api/v1/clients", headers={"Authorization": "Bearer wrong"})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_auth_rejects_no_token(client):
    resp = await client.get("/api/v1/clients")
    assert resp.status_code in (401, 403)


@pytest.mark.asyncio
async def test_audit_empty_paginated(client):
    resp = await client.get("/api/v1/audit", headers=HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["items"] == []
    assert data["total"] == 0
    assert data["page"] == 1
    assert "page_size" in data


@pytest.mark.asyncio
async def test_security_headers_present(client):
    resp = await client.get("/api/v1/health", headers=HEADERS)
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert "X-Request-ID" in resp.headers
    assert resp.headers.get("Cache-Control") == "no-store"
    # SEC-1: XSS auditor disabled
    assert resp.headers.get("X-XSS-Protection") == "0"
    # SEC-2: strict CSP for API
    assert resp.headers.get("Content-Security-Policy") == "default-src 'none'; frame-ancestors 'none'"
