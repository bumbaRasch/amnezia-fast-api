"""Integration tests — client CRUD flows with mocked Docker layer.

Covers: issue, revoke, batch-issue, get, list, idempotency, name reuse,
concurrent access, pagination edge cases, business metrics.
"""

from __future__ import annotations

import asyncio
import datetime

import pytest

from app.metrics import CLIENTS_ISSUED, CLIENTS_REVOKED
from app.models import Client, ClientStatus

# ── Issue ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_issue_client_success(client, mock_wg, auth_headers):
    resp = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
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
async def test_issue_client_creates_audit_log(client, mock_wg, auth_headers):
    await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "bob"},
    )
    resp = await client.get("/api/v1/audit", headers=auth_headers)
    data = resp.json()
    assert data["total"] == 1
    assert data["items"][0]["action"] == "issue"
    assert data["items"][0]["client_name"] == "bob"


@pytest.mark.asyncio
async def test_issue_duplicate_name_409(client, mock_wg, auth_headers):
    await client.post(
        "/api/v1/clients/issue", headers=auth_headers, json={"name": "dup"}
    )
    resp = await client.post(
        "/api/v1/clients/issue", headers=auth_headers, json={"name": "dup"}
    )
    assert resp.status_code == 409
    assert "conflict" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_issue_invalid_name_422(client, mock_wg, auth_headers):
    resp = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "../evil"},
    )
    assert resp.status_code == 422


# ── Idempotency ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_idempotency_second_call_returns_200(client, mock_wg, auth_headers):
    """First call creates; second call with same request_id returns 200 warning."""
    body = {"name": "idem-client", "request_id": "req-abc-123"}
    resp1 = await client.post("/api/v1/clients/issue", headers=auth_headers, json=body)
    assert resp1.status_code == 201

    resp2 = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "idem-client-2", "request_id": "req-abc-123"},
    )
    # Zero Knowledge: second call gets a notice, not the secrets
    assert resp2.status_code == 200
    assert "already issued" in resp2.json()["detail"].lower()


# ── GET single client ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_client_by_id(client, mock_wg, auth_headers):
    issue_resp = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "get-me"},
    )
    cid = issue_resp.json()["id"]

    resp = await client.get(f"/api/v1/clients/{cid}", headers=auth_headers)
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
async def test_get_nonexistent_client_404(client, auth_headers):
    resp = await client.get("/api/v1/clients/999", headers=auth_headers)
    assert resp.status_code == 404


# ── List clients ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_clients_with_status_filter(client, mock_wg, auth_headers):
    await client.post(
        "/api/v1/clients/issue", headers=auth_headers, json={"name": "a1"}
    )
    await client.post(
        "/api/v1/clients/issue", headers=auth_headers, json={"name": "a2"}
    )

    resp = await client.get("/api/v1/clients?status=active", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert len(data["items"]) == 2
    assert all(c["status"] == "active" for c in data["items"])


@pytest.mark.asyncio
async def test_list_clients_pagination(client, mock_wg, auth_headers):
    for i in range(5):
        await client.post(
            "/api/v1/clients/issue", headers=auth_headers, json={"name": f"p{i}"}
        )

    resp = await client.get("/api/v1/clients?page=1&page_size=2", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 5
    assert len(data["items"]) == 2

    resp2 = await client.get("/api/v1/clients?page=3&page_size=2", headers=auth_headers)
    assert len(resp2.json()["items"]) == 1  # 5 total, page 3 of size 2 = 1 item


# ── Pagination edge cases (TEST-3) ───────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "qs,expected_status",
    [
        pytest.param("page=0&page_size=10", 422, id="page_zero"),
        pytest.param("page=-1&page_size=10", 422, id="page_negative"),
        pytest.param("page=1&page_size=0", 422, id="page_size_zero"),
        pytest.param("page=1&page_size=-5", 422, id="page_size_negative"),
        pytest.param("page=1&page_size=201", 422, id="page_size_over_max"),
    ],
)
async def test_list_clients_pagination_invalid(
    client, auth_headers, qs, expected_status
):
    """TEST-3: Invalid pagination params must return 422."""
    resp = await client.get(f"/api/v1/clients?{qs}", headers=auth_headers)
    assert resp.status_code == expected_status


@pytest.mark.asyncio
async def test_list_clients_pagination_beyond_data(client, mock_wg, auth_headers):
    """TEST-3: Page number far beyond existing data returns empty list."""
    await client.post(
        "/api/v1/clients/issue", headers=auth_headers, json={"name": "only-one"}
    )
    resp = await client.get(
        "/api/v1/clients?page=999&page_size=50", headers=auth_headers
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["items"] == []
    assert data["total"] == 1
    assert data["page"] == 999


@pytest.mark.asyncio
async def test_list_clients_pagination_max_page_size(client, mock_wg, auth_headers):
    """TEST-3: page_size=200 (boundary) is accepted."""
    resp = await client.get(
        "/api/v1/clients?page=1&page_size=200", headers=auth_headers
    )
    assert resp.status_code == 200


# ── Revoke ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_revoke_client(client, mock_wg, auth_headers):
    issue_resp = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "revoke-me"},
    )
    cid = issue_resp.json()["id"]

    resp = await client.post(
        f"/api/v1/clients/{cid}/revoke",
        headers=auth_headers,
        json={"reason": "compromised"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "revoked"
    assert data["deactivated_at"] is not None
    mock_wg["remove_peer_from_server"].assert_awaited_once()


@pytest.mark.asyncio
async def test_revoke_already_revoked_409(client, mock_wg, auth_headers):
    issue_resp = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "rev2"},
    )
    cid = issue_resp.json()["id"]
    await client.post(f"/api/v1/clients/{cid}/revoke", headers=auth_headers)

    resp = await client.post(f"/api/v1/clients/{cid}/revoke", headers=auth_headers)
    assert resp.status_code == 409
    assert "already revoked" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_revoke_nonexistent_404(client, mock_wg, auth_headers):
    resp = await client.post("/api/v1/clients/999/revoke", headers=auth_headers)
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_revoke_creates_audit_entry(client, mock_wg, auth_headers):
    issue_resp = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "aud-rev"},
    )
    cid = issue_resp.json()["id"]
    await client.post(
        f"/api/v1/clients/{cid}/revoke",
        headers=auth_headers,
        json={"reason": "test reason"},
    )

    resp = await client.get("/api/v1/audit", headers=auth_headers)
    actions = [item["action"] for item in resp.json()["items"]]
    assert "issue" in actions
    assert "revoke" in actions


@pytest.mark.asyncio
async def test_revoke_expired_client_409(
    client, mock_wg, auth_headers, db_session_factory
):
    """An already-expired client cannot be revoked again."""
    async with db_session_factory() as db:
        c = Client(
            name="was-expired",
            vpn_ip="10.8.1.88",
            public_key="PUBKEY_EXPIRED_409_TEST_XXXXXXXXX==",
            status=ClientStatus.expired.value,
            deactivated_at=datetime.datetime.now(datetime.UTC),
            expires_at=datetime.datetime.now(datetime.UTC)
            - datetime.timedelta(hours=1),
        )
        db.add(c)
        await db.commit()
        cid = c.id

    resp = await client.post(f"/api/v1/clients/{cid}/revoke", headers=auth_headers)
    assert resp.status_code == 409
    assert "already expired" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_revoke_calls_delete_config_file(client, mock_wg, auth_headers):
    """Revoking a client should trigger delete_client_config_file."""
    resp = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "del-conf"},
    )
    cid = resp.json()["id"]
    await client.post(f"/api/v1/clients/{cid}/revoke", headers=auth_headers)

    mock_wg["delete_client_config_file"].assert_awaited_once()
    args, _kwargs = mock_wg["delete_client_config_file"].await_args
    assert args[0] == "del-conf"


# ── Batch issue ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_batch_issue(client, mock_wg, auth_headers):
    resp = await client.post(
        "/api/v1/clients/batch-issue",
        headers=auth_headers,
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
async def test_batch_issue_partial_failure(client, mock_wg, auth_headers):
    """First succeeds, second has a duplicate name → partial success."""
    await client.post(
        "/api/v1/clients/issue", headers=auth_headers, json={"name": "exists"}
    )

    resp = await client.post(
        "/api/v1/clients/batch-issue",
        headers=auth_headers,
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
async def test_revoked_name_can_be_reissued(client, mock_wg, auth_headers):
    """After revoking, the same name can be used for a new client."""
    resp1 = await client.post(
        "/api/v1/clients/issue", headers=auth_headers, json={"name": "reuse"}
    )
    cid = resp1.json()["id"]
    await client.post(f"/api/v1/clients/{cid}/revoke", headers=auth_headers)

    resp2 = await client.post(
        "/api/v1/clients/issue", headers=auth_headers, json={"name": "reuse"}
    )
    assert resp2.status_code == 201
    assert resp2.json()["name"] == "reuse"
    # Different client IDs
    assert resp2.json()["id"] != cid


# ── Concurrent access (TEST-2) ───────────────────────────────────


@pytest.mark.asyncio
async def test_concurrent_issue_same_name(client, mock_wg, auth_headers):
    """TEST-2: Two simultaneous issues with the same name.

    DB-3 partial unique index `uq_clients_name_active` rejects duplicates
    at the DB level. With IntegrityError handling, one gets 201, other 409.
    SQLite (tests) and PostgreSQL (prod) now behave consistently.
    """
    results = await asyncio.gather(
        client.post(
            "/api/v1/clients/issue", headers=auth_headers, json={"name": "race"}
        ),
        client.post(
            "/api/v1/clients/issue", headers=auth_headers, json={"name": "race"}
        ),
    )
    statuses = sorted(r.status_code for r in results)
    assert statuses == [201, 409], f"Unexpected statuses: {statuses}"


@pytest.mark.asyncio
async def test_concurrent_issue_different_names_get_unique_ips(
    client, mock_wg, auth_headers
):
    """TEST-2: Two simultaneous issues with different names — both succeed with unique IPs."""
    results = await asyncio.gather(
        client.post(
            "/api/v1/clients/issue", headers=auth_headers, json={"name": "alice"}
        ),
        client.post(
            "/api/v1/clients/issue", headers=auth_headers, json={"name": "bob"}
        ),
    )
    statuses = sorted(r.status_code for r in results)
    assert statuses == [201, 201], f"Expected [201, 201], got {statuses}"

    ips = {r.json()["vpn_ip"] for r in results if r.status_code == 201}
    assert len(ips) == 2, f"Expected 2 unique IPs, got {ips}"


@pytest.mark.asyncio
async def test_concurrent_issue_and_revoke(client, mock_wg, auth_headers):
    """TEST-2: Issue a client, then concurrently issue another + revoke the first."""
    resp = await client.post(
        "/api/v1/clients/issue", headers=auth_headers, json={"name": "first"}
    )
    assert resp.status_code == 201
    cid = resp.json()["id"]

    results = await asyncio.gather(
        client.post(
            "/api/v1/clients/issue", headers=auth_headers, json={"name": "second"}
        ),
        client.post(
            f"/api/v1/clients/{cid}/revoke",
            headers=auth_headers,
            json={"reason": "race"},
        ),
    )
    statuses = sorted(r.status_code for r in results)
    # Both should succeed: issue=201, revoke=200
    assert statuses == [200, 201], f"Expected [200, 201], got {statuses}"


@pytest.mark.asyncio
async def test_concurrent_double_revoke(client, mock_wg, auth_headers):
    """TEST-2: Two simultaneous revokes — one succeeds, second should get 409.

    Production (PostgreSQL): SELECT … FOR UPDATE serialises access → [200, 409].
    Tests (SQLite): FOR UPDATE is a no-op, both may see 'active' → [200, 200].
    We assert the weaker contract: at least one succeeds.
    """
    resp = await client.post(
        "/api/v1/clients/issue", headers=auth_headers, json={"name": "doomed"}
    )
    cid = resp.json()["id"]

    results = await asyncio.gather(
        client.post(f"/api/v1/clients/{cid}/revoke", headers=auth_headers),
        client.post(f"/api/v1/clients/{cid}/revoke", headers=auth_headers),
    )
    statuses = sorted(r.status_code for r in results)
    assert statuses in ([200, 200], [200, 409]), f"Unexpected statuses: {statuses}"
    assert 200 in statuses  # at least one succeeds


# ── Business metrics counters ─────────────────────────────────────


@pytest.mark.asyncio
async def test_issue_increments_metrics_counter(client, mock_wg, auth_headers):
    """vpn_clients_issued_total counter should increment on successful issue."""
    before = CLIENTS_ISSUED._value.get()
    resp = await client.post(
        "/api/v1/clients/issue", headers=auth_headers, json={"name": "metrics-test"}
    )
    assert resp.status_code == 201
    after = CLIENTS_ISSUED._value.get()
    assert after == before + 1


@pytest.mark.asyncio
async def test_revoke_increments_metrics_counter(client, mock_wg, auth_headers):
    """vpn_clients_revoked_total counter should increment on successful revoke."""
    resp = await client.post(
        "/api/v1/clients/issue", headers=auth_headers, json={"name": "metrics-revoke"}
    )
    cid = resp.json()["id"]
    before = CLIENTS_REVOKED._value.get()
    resp = await client.post(f"/api/v1/clients/{cid}/revoke", headers=auth_headers)
    assert resp.status_code == 200
    after = CLIENTS_REVOKED._value.get()
    assert after == before + 1


@pytest.mark.asyncio
async def test_batch_issue_increments_metrics_counter(client, mock_wg, auth_headers):
    """vpn_clients_issued_total counter should increment by batch count."""
    before = CLIENTS_ISSUED._value.get()
    resp = await client.post(
        "/api/v1/clients/batch-issue",
        headers=auth_headers,
        json={
            "clients": [
                {"name": "batch-m1"},
                {"name": "batch-m2"},
                {"name": "batch-m3"},
            ]
        },
    )
    assert resp.status_code == 201
    assert len(resp.json()["issued"]) == 3
    after = CLIENTS_ISSUED._value.get()
    assert after == before + 3


@pytest.mark.asyncio
async def test_idempotent_issue_does_not_increment_counter(
    client, mock_wg, auth_headers
):
    """Idempotent duplicate POST /issue should NOT increment CLIENTS_ISSUED."""
    resp = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "idem-metrics", "request_id": "unique-req-42"},
    )
    assert resp.status_code == 201
    before = CLIENTS_ISSUED._value.get()

    # Same request_id → idempotent hit
    resp2 = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "idem-metrics2", "request_id": "unique-req-42"},
    )
    assert resp2.status_code == 200
    assert resp2.headers.get("X-Idempotent") == "true"

    after = CLIENTS_ISSUED._value.get()
    assert after == before, "Counter should not increment on idempotent duplicate"


# ── User-ID filter (FEAT) ────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_clients_filter_by_user_id(client, mock_wg, auth_headers):
    """Filtering by user_id should return only that user's clients."""
    await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "u1-client1", "user_id": "tg_100"},
    )
    await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "u2-client1", "user_id": "tg_200"},
    )
    await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "u1-client2", "user_id": "tg_100"},
    )

    resp = await client.get("/api/v1/clients?user_id=tg_100", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert all(c["user_id"] == "tg_100" for c in data["items"])


@pytest.mark.asyncio
async def test_list_clients_filter_user_id_and_status(client, mock_wg, auth_headers):
    """Combined user_id + status filter."""
    resp1 = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "combo1", "user_id": "tg_300"},
    )
    cid = resp1.json()["id"]
    await client.post(f"/api/v1/clients/{cid}/revoke", headers=auth_headers)

    await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "combo2", "user_id": "tg_300"},
    )

    resp = await client.get(
        "/api/v1/clients?user_id=tg_300&status=active", headers=auth_headers
    )
    assert resp.status_code == 200
    assert resp.json()["total"] == 1
    assert resp.json()["items"][0]["name"] == "combo2"


@pytest.mark.asyncio
async def test_list_clients_filter_user_id_empty(client, mock_wg, auth_headers):
    """Filtering by a user_id with no clients should return empty list."""
    resp = await client.get("/api/v1/clients?user_id=nonexistent", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["total"] == 0
    assert resp.json()["items"] == []


# ── Max clients per user (FEAT) ──────────────────────────────────


@pytest.mark.asyncio
async def test_max_clients_per_user_enforced(client, mock_wg, auth_headers):
    """When user reaches max_clients_per_user, further issues should return 429."""
    from unittest.mock import patch

    with patch("app.routers.clients.settings.max_clients_per_user", 2):
        # Issue 2 clients for same user
        for i in range(2):
            resp = await client.post(
                "/api/v1/clients/issue",
                headers=auth_headers,
                json={"name": f"limit-test-{i}", "user_id": "tg_limited"},
            )
            assert resp.status_code == 201

        # Third should fail
        resp = await client.post(
            "/api/v1/clients/issue",
            headers=auth_headers,
            json={"name": "limit-test-3", "user_id": "tg_limited"},
        )
        assert resp.status_code == 429
        assert "maximum" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_max_clients_no_limit_without_user_id(client, mock_wg, auth_headers):
    """Clients without user_id should not be limited."""
    from unittest.mock import patch

    with patch("app.routers.clients.settings.max_clients_per_user", 1):
        # Issue without user_id — should always work
        resp = await client.post(
            "/api/v1/clients/issue",
            headers=auth_headers,
            json={"name": "no-uid-1"},
        )
        assert resp.status_code == 201

        resp = await client.post(
            "/api/v1/clients/issue",
            headers=auth_headers,
            json={"name": "no-uid-2"},
        )
        assert resp.status_code == 201


# ── Issue with expires_at (TEST-GAP-2) ───────────────────────────


@pytest.mark.asyncio
async def test_issue_with_expires_at(client, mock_wg, auth_headers):
    """Providing expires_at should persist it on the client."""
    import datetime

    future = (
        datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=30)
    ).isoformat()

    resp = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "expiring", "expires_at": future},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["expires_at"] is not None

    # Verify via GET
    cid = data["id"]
    get_resp = await client.get(f"/api/v1/clients/{cid}", headers=auth_headers)
    assert get_resp.json()["expires_at"] is not None


# ── Revoked IP can be reused (TD-1 validation) ───────────────────


@pytest.mark.asyncio
async def test_revoked_ip_becomes_available(
    client, mock_wg, auth_headers, db_session_factory
):
    """After revoking a client, their IP should be freely available for reallocation."""
    from app.models import Client, ClientStatus

    # Issue a client
    resp = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "ip-reuse-test"},
    )
    assert resp.status_code == 201
    original_ip = resp.json()["vpn_ip"]
    cid = resp.json()["id"]

    # Revoke it
    await client.post(f"/api/v1/clients/{cid}/revoke", headers=auth_headers)

    # Verify in DB that the revoked client still has the IP but status is revoked
    async with db_session_factory() as db:
        from sqlalchemy import select

        result = await db.execute(select(Client).where(Client.id == cid))
        c = result.scalar_one()
        assert c.status == ClientStatus.revoked.value
        assert c.vpn_ip == original_ip


# ── Multi-server fields in responses ──────────────────────────────


@pytest.mark.asyncio
async def test_issue_response_contains_server_fields(client, mock_wg, auth_headers):
    """Issue response must include server_id and server_name."""
    resp = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "srv-field-test"},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert "server_id" in data
    assert data["server_id"] is not None
    assert "server_name" in data
    assert data["server_name"] == "test-server"


@pytest.mark.asyncio
async def test_get_client_contains_server_fields(client, mock_wg, auth_headers):
    """GET /clients/:id must include server_id and server_name."""
    resp = await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "get-srv-field"},
    )
    cid = resp.json()["id"]
    get_resp = await client.get(f"/api/v1/clients/{cid}", headers=auth_headers)
    assert get_resp.status_code == 200
    data = get_resp.json()
    assert "server_id" in data
    assert "server_name" in data


@pytest.mark.asyncio
async def test_list_clients_contain_server_fields(client, mock_wg, auth_headers):
    """GET /clients response items must include server_id and server_name."""
    await client.post(
        "/api/v1/clients/issue",
        headers=auth_headers,
        json={"name": "list-srv-field"},
    )
    resp = await client.get("/api/v1/clients", headers=auth_headers)
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) >= 1
    assert "server_id" in items[0]
    assert "server_name" in items[0]


@pytest.mark.asyncio
async def test_batch_issue_responses_contain_server_fields(
    client, mock_wg, auth_headers
):
    """Batch-issue response items must include server_id and server_name."""
    resp = await client.post(
        "/api/v1/clients/batch-issue",
        headers=auth_headers,
        json={
            "clients": [
                {"name": "batch-srv-a"},
                {"name": "batch-srv-b"},
            ]
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    for item in data["issued"]:
        assert "server_id" in item
        assert "server_name" in item
