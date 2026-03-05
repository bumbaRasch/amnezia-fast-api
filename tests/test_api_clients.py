"""Integration tests — client CRUD flows with mocked Docker layer.

Covers: issue, revoke, batch-issue, get, list, idempotency, name reuse.
"""

from __future__ import annotations

import datetime

import pytest

from app.models import Client, ClientStatus
from conftest import HEADERS, async_session_test


# ── Issue ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_issue_client_success(client, mock_wg):
    resp = await client.post(
        "/api/v1/clients/issue",
        headers=HEADERS,
        json={"name": "alice", "user_id": "tg_111"},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "alice"
    assert data["user_id"] == "tg_111"
    assert data["vpn_ip"] == "10.8.1.3"
    assert data["status"] == "active"
    # Secrets are returned
    assert "config_text" in data
    assert "PrivateKey" in data["config_text"]
    assert data["vpn_link"].startswith("vpn://")
    assert "<svg" in data["qr_svg"].lower() or "<?xml" in data["qr_svg"].lower()
    # Server interactions happened
    mock_wg["add_peer_to_server"].assert_awaited_once()
    mock_wg["save_client_config_file"].assert_awaited_once()


@pytest.mark.asyncio
async def test_issue_client_creates_audit_log(client, mock_wg):
    await client.post(
        "/api/v1/clients/issue",
        headers=HEADERS,
        json={"name": "bob"},
    )
    resp = await client.get("/api/v1/audit", headers=HEADERS)
    data = resp.json()
    assert data["total"] == 1
    assert data["items"][0]["action"] == "issue"
    assert data["items"][0]["client_name"] == "bob"


@pytest.mark.asyncio
async def test_issue_duplicate_name_409(client, mock_wg):
    await client.post("/api/v1/clients/issue", headers=HEADERS, json={"name": "dup"})
    resp = await client.post("/api/v1/clients/issue", headers=HEADERS, json={"name": "dup"})
    assert resp.status_code == 409
    assert "conflict" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_issue_invalid_name_422(client, mock_wg):
    resp = await client.post(
        "/api/v1/clients/issue",
        headers=HEADERS,
        json={"name": "../evil"},
    )
    assert resp.status_code == 422


# ── Idempotency ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_idempotency_second_call_returns_200(client, mock_wg):
    """First call creates; second call with same request_id returns 200 warning."""
    body = {"name": "idem-client", "request_id": "req-abc-123"}
    resp1 = await client.post("/api/v1/clients/issue", headers=HEADERS, json=body)
    assert resp1.status_code == 201

    resp2 = await client.post(
        "/api/v1/clients/issue",
        headers=HEADERS,
        json={"name": "idem-client-2", "request_id": "req-abc-123"},
    )
    # Zero Knowledge: second call gets a notice, not the secrets
    assert resp2.status_code == 200
    assert "already issued" in resp2.json()["detail"].lower()


# ── GET single client ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_client_by_id(client, mock_wg):
    issue_resp = await client.post(
        "/api/v1/clients/issue",
        headers=HEADERS,
        json={"name": "get-me"},
    )
    cid = issue_resp.json()["id"]

    resp = await client.get(f"/api/v1/clients/{cid}", headers=HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["name"] == "get-me"
    assert data["status"] == "active"
    # No secrets in GET response
    assert "config_text" not in data
    assert "vpn_link" not in data
    assert "qr_svg" not in data
    assert "private_key" not in data


@pytest.mark.asyncio
async def test_get_nonexistent_client_404(client):
    resp = await client.get("/api/v1/clients/999", headers=HEADERS)
    assert resp.status_code == 404


# ── List clients ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_clients_with_status_filter(client, mock_wg):
    await client.post("/api/v1/clients/issue", headers=HEADERS, json={"name": "a1"})
    await client.post("/api/v1/clients/issue", headers=HEADERS, json={"name": "a2"})

    resp = await client.get("/api/v1/clients?status=active", headers=HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert len(data["items"]) == 2
    assert all(c["status"] == "active" for c in data["items"])


@pytest.mark.asyncio
async def test_list_clients_pagination(client, mock_wg):
    for i in range(5):
        await client.post("/api/v1/clients/issue", headers=HEADERS, json={"name": f"p{i}"})

    resp = await client.get("/api/v1/clients?page=1&page_size=2", headers=HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 5
    assert len(data["items"]) == 2

    resp2 = await client.get("/api/v1/clients?page=3&page_size=2", headers=HEADERS)
    assert len(resp2.json()["items"]) == 1  # 5 total, page 3 of size 2 = 1 item


# ── Revoke ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_revoke_client(client, mock_wg):
    issue_resp = await client.post(
        "/api/v1/clients/issue",
        headers=HEADERS,
        json={"name": "revoke-me"},
    )
    cid = issue_resp.json()["id"]

    resp = await client.post(
        f"/api/v1/clients/{cid}/revoke",
        headers=HEADERS,
        json={"reason": "compromised"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "revoked"
    assert data["deactivated_at"] is not None
    mock_wg["remove_peer_from_server"].assert_awaited_once()


@pytest.mark.asyncio
async def test_revoke_already_revoked_409(client, mock_wg):
    issue_resp = await client.post(
        "/api/v1/clients/issue", headers=HEADERS, json={"name": "rev2"},
    )
    cid = issue_resp.json()["id"]
    await client.post(f"/api/v1/clients/{cid}/revoke", headers=HEADERS)

    resp = await client.post(f"/api/v1/clients/{cid}/revoke", headers=HEADERS)
    assert resp.status_code == 409
    assert "already revoked" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_revoke_nonexistent_404(client, mock_wg):
    resp = await client.post("/api/v1/clients/999/revoke", headers=HEADERS)
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_revoke_creates_audit_entry(client, mock_wg):
    issue_resp = await client.post(
        "/api/v1/clients/issue", headers=HEADERS, json={"name": "aud-rev"},
    )
    cid = issue_resp.json()["id"]
    await client.post(
        f"/api/v1/clients/{cid}/revoke",
        headers=HEADERS,
        json={"reason": "test reason"},
    )

    resp = await client.get("/api/v1/audit", headers=HEADERS)
    actions = [item["action"] for item in resp.json()["items"]]
    assert "issue" in actions
    assert "revoke" in actions


@pytest.mark.asyncio
async def test_revoke_expired_client_409(client, mock_wg):
    """An already-expired client cannot be revoked again."""
    async with async_session_test() as db:
        c = Client(
            name="was-expired",
            vpn_ip="10.8.1.88",
            public_key="PUBKEY_EXPIRED_409_TEST_XXXXXXXXX==",
            status=ClientStatus.expired.value,
            deactivated_at=datetime.datetime.now(datetime.timezone.utc),
            expires_at=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1),
        )
        db.add(c)
        await db.commit()
        cid = c.id

    resp = await client.post(f"/api/v1/clients/{cid}/revoke", headers=HEADERS)
    assert resp.status_code == 409
    assert "already expired" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_revoke_calls_delete_config_file(client, mock_wg):
    """Revoking a client should trigger delete_client_config_file."""
    resp = await client.post(
        "/api/v1/clients/issue", headers=HEADERS, json={"name": "del-conf"},
    )
    cid = resp.json()["id"]
    await client.post(f"/api/v1/clients/{cid}/revoke", headers=HEADERS)

    mock_wg["delete_client_config_file"].assert_awaited_once_with("del-conf")


# ── Batch issue ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_batch_issue(client, mock_wg):
    resp = await client.post(
        "/api/v1/clients/batch-issue",
        headers=HEADERS,
        json={
            "clients": [
                {"name": "b1", "user_id": "u1"},
                {"name": "b2", "user_id": "u2"},
                {"name": "b3"},
            ]
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    assert len(data["issued"]) == 3
    assert data["errors"] == []
    names = {c["name"] for c in data["issued"]}
    assert names == {"b1", "b2", "b3"}


@pytest.mark.asyncio
async def test_batch_issue_partial_failure(client, mock_wg):
    """First succeeds, second has a duplicate name → partial success."""
    await client.post("/api/v1/clients/issue", headers=HEADERS, json={"name": "exists"})

    resp = await client.post(
        "/api/v1/clients/batch-issue",
        headers=HEADERS,
        json={
            "clients": [
                {"name": "new-one"},
                {"name": "exists"},  # conflict
            ]
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    assert len(data["issued"]) == 1
    assert len(data["errors"]) == 1
    assert data["errors"][0]["name"] == "exists"


# ── Revoked name can be reused ───────────────────────────────────


@pytest.mark.asyncio
async def test_revoked_name_can_be_reissued(client, mock_wg):
    """After revoking, the same name can be used for a new client."""
    resp1 = await client.post("/api/v1/clients/issue", headers=HEADERS, json={"name": "reuse"})
    cid = resp1.json()["id"]
    await client.post(f"/api/v1/clients/{cid}/revoke", headers=HEADERS)

    resp2 = await client.post("/api/v1/clients/issue", headers=HEADERS, json={"name": "reuse"})
    assert resp2.status_code == 201
    assert resp2.json()["name"] == "reuse"
    # Different client IDs
    assert resp2.json()["id"] != cid
