"""Tests for server CRUD endpoints.

All tests use in-memory SQLite + mocked transport layer.
No Docker or SSH connectivity required.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

# ── Minimal valid server payload ──────────────────────────────────

_BASE_SERVER = {
    "name": "test-server-1",
    "ssh_host": "10.0.0.5",
    "awg_endpoint": "vpn.test.com:443",
    "subnet": "10.8.1.0/24",
}


def _server_payload(**overrides: object) -> dict:
    """Return a valid ServerCreate payload with optional overrides."""
    return {**_BASE_SERVER, **overrides}


# ── CREATE ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_server(client, auth_headers):
    """POST /api/v1/servers — happy path."""
    resp = await client.post(
        "/api/v1/servers", json=_server_payload(), headers=auth_headers
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "test-server-1"
    assert data["ssh_host"] == "10.0.0.5"
    assert data["subnet"] == "10.8.1.0/24"
    assert data["is_active"] is True
    assert data["status"] == "active"
    # Security: ssh_key_path must NEVER appear in response
    assert "ssh_key_path" not in data


@pytest.mark.asyncio
async def test_create_server_duplicate_name_409(client, auth_headers):
    """POST /api/v1/servers — 409 on duplicate name."""
    payload = _server_payload(name="dupe")
    await client.post("/api/v1/servers", json=payload, headers=auth_headers)
    resp = await client.post("/api/v1/servers", json=payload, headers=auth_headers)
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_create_server_invalid_ssh_host_422(client, auth_headers):
    """POST /api/v1/servers — 422 on invalid ssh_host."""
    resp = await client.post(
        "/api/v1/servers",
        json=_server_payload(ssh_host="not valid!!"),
        headers=auth_headers,
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_create_server_invalid_subnet_422(client, auth_headers):
    """POST /api/v1/servers — 422 on invalid subnet."""
    resp = await client.post(
        "/api/v1/servers",
        json=_server_payload(subnet="garbage"),
        headers=auth_headers,
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_create_server_relative_ssh_key_path_422(client, auth_headers):
    """POST /api/v1/servers — 422 on relative ssh_key_path."""
    resp = await client.post(
        "/api/v1/servers",
        json=_server_payload(ssh_key_path="relative/path"),
        headers=auth_headers,
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_create_server_jmax_le_jmin_422(client, auth_headers):
    """POST /api/v1/servers — 422 when awg_jmax <= awg_jmin."""
    resp = await client.post(
        "/api/v1/servers",
        json=_server_payload(awg_jmin=500, awg_jmax=100),
        headers=auth_headers,
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_create_server_s1_s2_collision_422(client, auth_headers):
    """POST /api/v1/servers — 422 when S1+56 == S2."""
    resp = await client.post(
        "/api/v1/servers",
        json=_server_payload(awg_s1=100, awg_s2=156),
        headers=auth_headers,
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_create_server_no_auth_401(client):
    """POST /api/v1/servers — 401 without auth token."""
    resp = await client.post("/api/v1/servers", json=_server_payload())
    assert resp.status_code == 401


# ── LIST ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_servers_empty(client, auth_headers):
    """GET /api/v1/servers — empty list initially."""
    resp = await client.get("/api/v1/servers", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 0
    assert data["items"] == []


@pytest.mark.asyncio
async def test_list_servers_paginated(client, auth_headers):
    """GET /api/v1/servers — paginated response."""
    for i in range(3):
        await client.post(
            "/api/v1/servers",
            json=_server_payload(name=f"srv-{i}", subnet=f"10.8.{i}.0/24"),
            headers=auth_headers,
        )
    resp = await client.get("/api/v1/servers?page=1&page_size=2", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 3
    assert len(data["items"]) == 2
    assert data["page"] == 1
    assert data["page_size"] == 2


@pytest.mark.asyncio
async def test_list_servers_filter_active(client, auth_headers):
    """GET /api/v1/servers?is_active=true — only active servers."""
    # Create 2 servers, decommission one
    await client.post(
        "/api/v1/servers",
        json=_server_payload(name="active-srv"),
        headers=auth_headers,
    )
    r2 = await client.post(
        "/api/v1/servers",
        json=_server_payload(name="dead-srv", subnet="10.8.2.0/24"),
        headers=auth_headers,
    )
    sid = r2.json()["id"]
    await client.delete(f"/api/v1/servers/{sid}", headers=auth_headers)

    resp = await client.get("/api/v1/servers?is_active=true", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["items"][0]["name"] == "active-srv"


# ── GET ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_server(client, auth_headers):
    """GET /api/v1/servers/{id} — happy path."""
    create_resp = await client.post(
        "/api/v1/servers", json=_server_payload(), headers=auth_headers
    )
    server_id = create_resp.json()["id"]
    resp = await client.get(f"/api/v1/servers/{server_id}", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["name"] == "test-server-1"
    assert "ssh_key_path" not in resp.json()


@pytest.mark.asyncio
async def test_get_server_404(client, auth_headers):
    """GET /api/v1/servers/999 — 404."""
    resp = await client.get("/api/v1/servers/999", headers=auth_headers)
    assert resp.status_code == 404


# ── PATCH ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_update_server_partial(client, auth_headers):
    """PATCH /api/v1/servers/{id} — partial update."""
    create_resp = await client.post(
        "/api/v1/servers", json=_server_payload(), headers=auth_headers
    )
    server_id = create_resp.json()["id"]
    resp = await client.patch(
        f"/api/v1/servers/{server_id}",
        json={"capacity": 100},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["capacity"] == 100


@pytest.mark.asyncio
async def test_update_server_name_conflict_409(client, auth_headers):
    """PATCH /api/v1/servers/{id} — 409 on name conflict."""
    await client.post(
        "/api/v1/servers",
        json=_server_payload(name="srv-a"),
        headers=auth_headers,
    )
    r2 = await client.post(
        "/api/v1/servers",
        json=_server_payload(name="srv-b", subnet="10.8.2.0/24"),
        headers=auth_headers,
    )
    sid = r2.json()["id"]
    resp = await client.patch(
        f"/api/v1/servers/{sid}",
        json={"name": "srv-a"},
        headers=auth_headers,
    )
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_update_server_empty_body_422(client, auth_headers):
    """PATCH /api/v1/servers/{id} — 422 on empty body."""
    create_resp = await client.post(
        "/api/v1/servers", json=_server_payload(), headers=auth_headers
    )
    server_id = create_resp.json()["id"]
    resp = await client.patch(
        f"/api/v1/servers/{server_id}",
        json={},
        headers=auth_headers,
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_update_server_404(client, auth_headers):
    """PATCH /api/v1/servers/999 — 404."""
    resp = await client.patch(
        "/api/v1/servers/999",
        json={"capacity": 50},
        headers=auth_headers,
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_update_server_subnet_with_active_clients_409(
    client, auth_headers, mock_wg
):
    """PATCH — 409 when changing subnet on server with active clients."""
    # Issue a client (mock_wg seeds server with id == mock_wg server_id)
    await client.post(
        "/api/v1/clients/issue",
        json={"name": "c1"},
        headers=auth_headers,
    )
    # Get the mock server's id from the DB
    mock_server = mock_wg["select_server"].return_value
    resp = await client.patch(
        f"/api/v1/servers/{mock_server.id}",
        json={"subnet": "10.9.0.0/24"},
        headers=auth_headers,
    )
    assert resp.status_code == 409
    assert "active clients" in resp.json()["detail"].lower()


# ── DELETE ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_delete_server(client, auth_headers):
    """DELETE /api/v1/servers/{id} — happy path (no active clients)."""
    create_resp = await client.post(
        "/api/v1/servers", json=_server_payload(), headers=auth_headers
    )
    server_id = create_resp.json()["id"]
    resp = await client.delete(f"/api/v1/servers/{server_id}", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "decommissioned"
    assert data["is_active"] is False


@pytest.mark.asyncio
async def test_delete_server_idempotent(client, auth_headers):
    """DELETE already-decommissioned server returns 200 + X-Idempotent."""
    create_resp = await client.post(
        "/api/v1/servers", json=_server_payload(), headers=auth_headers
    )
    server_id = create_resp.json()["id"]
    await client.delete(f"/api/v1/servers/{server_id}", headers=auth_headers)
    resp = await client.delete(f"/api/v1/servers/{server_id}", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.headers.get("x-idempotent") == "true"


@pytest.mark.asyncio
async def test_delete_server_with_active_clients_409(client, auth_headers, mock_wg):
    """DELETE — 409 when server has active clients."""
    # Issue a client first (mock_wg already seeded a server)
    await client.post(
        "/api/v1/clients/issue",
        json={"name": "c1"},
        headers=auth_headers,
    )
    mock_server = mock_wg["select_server"].return_value
    resp = await client.delete(
        f"/api/v1/servers/{mock_server.id}", headers=auth_headers
    )
    assert resp.status_code == 409
    assert "active clients" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_delete_server_404(client, auth_headers):
    """DELETE /api/v1/servers/999 — 404."""
    resp = await client.delete("/api/v1/servers/999", headers=auth_headers)
    assert resp.status_code == 404


# ── SYNC ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_sync_server(client, auth_headers):
    """POST /api/v1/servers/{id}/sync — happy path with mocked transport."""
    create_resp = await client.post(
        "/api/v1/servers", json=_server_payload(), headers=auth_headers
    )
    server_id = create_resp.json()["id"]

    mock_transport = AsyncMock()
    mock_transport.exec_safe.side_effect = [
        "MOCK_PUBLIC_KEY_1234567890abcdef=\n",  # public-key
        "peer1_pubkey\npeer2_pubkey\n",  # peers list
    ]

    with patch("app.transports.factory.get_transport", return_value=mock_transport):
        resp = await client.post(
            f"/api/v1/servers/{server_id}/sync", headers=auth_headers
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["server_id"] == server_id
    assert data["active_peers"] == 2
    assert data["cached_public_key"] == "MOCK_PUBLIC_KEY_1234567890abcdef="


@pytest.mark.asyncio
async def test_sync_server_transport_failure_503(client, auth_headers):
    """POST /api/v1/servers/{id}/sync — 503 on transport error."""
    create_resp = await client.post(
        "/api/v1/servers", json=_server_payload(), headers=auth_headers
    )
    server_id = create_resp.json()["id"]

    mock_transport = AsyncMock()
    mock_transport.exec_safe.side_effect = ConnectionError("SSH failed")

    with patch("app.transports.factory.get_transport", return_value=mock_transport):
        resp = await client.post(
            f"/api/v1/servers/{server_id}/sync", headers=auth_headers
        )
    assert resp.status_code == 503


# ── HEALTH CHECK ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_health_check_server_ok(client, auth_headers):
    """POST /api/v1/servers/{id}/health — healthy server."""
    create_resp = await client.post(
        "/api/v1/servers", json=_server_payload(), headers=auth_headers
    )
    server_id = create_resp.json()["id"]

    mock_transport = AsyncMock()
    mock_transport.is_alive.return_value = True
    mock_transport.exec_safe.return_value = "peer1\npeer2\npeer3\n"

    with patch("app.transports.factory.get_transport", return_value=mock_transport):
        resp = await client.post(
            f"/api/v1/servers/{server_id}/health", headers=auth_headers
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["container_running"] is True
    assert data["active_peers"] == 3
    assert data["is_active"] is True


@pytest.mark.asyncio
async def test_health_check_server_degraded(client, auth_headers):
    """POST /api/v1/servers/{id}/health — container not running."""
    create_resp = await client.post(
        "/api/v1/servers", json=_server_payload(), headers=auth_headers
    )
    server_id = create_resp.json()["id"]

    mock_transport = AsyncMock()
    mock_transport.is_alive.return_value = False

    with patch("app.transports.factory.get_transport", return_value=mock_transport):
        resp = await client.post(
            f"/api/v1/servers/{server_id}/health", headers=auth_headers
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "degraded"
    assert data["container_running"] is False
    assert data["error"] == "AWG container is not running"


@pytest.mark.asyncio
async def test_health_check_server_unreachable(client, auth_headers):
    """POST /api/v1/servers/{id}/health — transport failure returns unreachable."""
    create_resp = await client.post(
        "/api/v1/servers", json=_server_payload(), headers=auth_headers
    )
    server_id = create_resp.json()["id"]

    mock_transport = AsyncMock()
    mock_transport.is_alive.side_effect = ConnectionError("SSH timeout")

    with patch("app.transports.factory.get_transport", return_value=mock_transport):
        resp = await client.post(
            f"/api/v1/servers/{server_id}/health", headers=auth_headers
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "unreachable"
    assert "Transport error" in data["error"]


# ── AUDIT LOG INTEGRATION ────────────────────────────────────────


@pytest.mark.asyncio
async def test_server_crud_creates_audit_entries(client, auth_headers):
    """Server CRUD operations create audit log entries."""
    # Create
    create_resp = await client.post(
        "/api/v1/servers", json=_server_payload(), headers=auth_headers
    )
    server_id = create_resp.json()["id"]

    # Update
    await client.patch(
        f"/api/v1/servers/{server_id}",
        json={"capacity": 100},
        headers=auth_headers,
    )

    # Delete
    await client.delete(f"/api/v1/servers/{server_id}", headers=auth_headers)

    # Check audit log
    resp = await client.get("/api/v1/audit", headers=auth_headers)
    data = resp.json()
    actions = [item["action"] for item in data["items"]]
    assert "server_create" in actions
    assert "server_update" in actions
    assert "server_decommission" in actions


@pytest.mark.asyncio
async def test_audit_filter_by_server_id(client, auth_headers):
    """GET /api/v1/audit?server_id=N — filters audit by server."""
    # Create two servers
    r1 = await client.post(
        "/api/v1/servers",
        json=_server_payload(name="srv-a"),
        headers=auth_headers,
    )
    r2 = await client.post(
        "/api/v1/servers",
        json=_server_payload(name="srv-b", subnet="10.8.2.0/24"),
        headers=auth_headers,
    )
    sid_a = r1.json()["id"]
    sid_b = r2.json()["id"]

    # Filter audit by server A
    resp = await client.get(f"/api/v1/audit?server_id={sid_a}", headers=auth_headers)
    data = resp.json()
    assert data["total"] >= 1
    for item in data["items"]:
        assert item["server_id"] == sid_a

    # Filter by server B
    resp = await client.get(f"/api/v1/audit?server_id={sid_b}", headers=auth_headers)
    data = resp.json()
    assert data["total"] >= 1
    for item in data["items"]:
        assert item["server_id"] == sid_b


# ── SECURITY INVARIANT ────────────────────────────────────────────


def test_server_read_excludes_ssh_key_path():
    """Security: ServerRead must NEVER include ssh_key_path."""
    from app.schemas import ServerRead

    assert "ssh_key_path" not in ServerRead.model_fields
