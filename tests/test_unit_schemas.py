"""Unit tests — Pydantic schema validation (name regex, server schemas)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas import ClientIssueRequest, ServerCreate, ServerRead, ServerUpdate


def test_name_rejects_path_traversal():
    for bad in [
        "../etc/passwd",
        "foo/bar",
        "a b",
        "-startswithdash",
        ".hidden",
        "a;cmd",
    ]:
        with pytest.raises(ValidationError):
            ClientIssueRequest(name=bad)


def test_name_accepts_valid():
    for good in ["alice", "user-01", "device_2", "john.doe", "A123"]:
        req = ClientIssueRequest(name=good)
        assert req.name == good


# ── ServerCreate validators ───────────────────────────────────────

_VALID_SERVER = {
    "name": "test-srv",
    "ssh_host": "10.0.0.5",
    "awg_endpoint": "vpn.test.com:443",
    "subnet": "10.8.1.0/24",
}


def test_server_create_valid():
    s = ServerCreate(**_VALID_SERVER)
    assert s.name == "test-srv"
    assert s.capacity == 253  # default


def test_server_create_invalid_name():
    for bad in ["-bad", ".dot", "a b", "a;b"]:
        with pytest.raises(ValidationError):
            ServerCreate(**{**_VALID_SERVER, "name": bad})


def test_server_create_invalid_ssh_host():
    with pytest.raises(ValidationError):
        ServerCreate(**{**_VALID_SERVER, "ssh_host": "not a valid host!!"})


def test_server_create_relative_ssh_key_path():
    with pytest.raises(ValidationError):
        ServerCreate(**{**_VALID_SERVER, "ssh_key_path": "relative/path"})


def test_server_create_ssh_key_path_traversal():
    with pytest.raises(ValidationError):
        ServerCreate(**{**_VALID_SERVER, "ssh_key_path": "/etc/../root/key"})


def test_server_create_invalid_endpoint():
    with pytest.raises(ValidationError):
        ServerCreate(**{**_VALID_SERVER, "awg_endpoint": "no-port"})


def test_server_create_invalid_subnet():
    with pytest.raises(ValidationError):
        ServerCreate(**{**_VALID_SERVER, "subnet": "garbage"})


def test_server_create_subnet_too_small():
    with pytest.raises(ValidationError):
        ServerCreate(**{**_VALID_SERVER, "subnet": "10.0.0.0/31"})


def test_server_create_invalid_interface():
    with pytest.raises(ValidationError):
        ServerCreate(**{**_VALID_SERVER, "awg_interface": "1bad"})


def test_server_create_jmax_le_jmin():
    with pytest.raises(ValidationError):
        ServerCreate(**{**_VALID_SERVER, "awg_jmin": 500, "awg_jmax": 100})


def test_server_create_s1_s2_collision():
    with pytest.raises(ValidationError):
        ServerCreate(**{**_VALID_SERVER, "awg_s1": 100, "awg_s2": 156})


def test_server_create_h_value_reserved():
    """H values 1–4 are reserved WG message types."""
    with pytest.raises(ValidationError):
        ServerCreate(**{**_VALID_SERVER, "awg_h1": "3"})


def test_server_create_i_param_injection():
    """I-params must not contain newlines or '['."""
    with pytest.raises(ValidationError):
        ServerCreate(**{**_VALID_SERVER, "awg_i1": "bad\nvalue"})
    with pytest.raises(ValidationError):
        ServerCreate(**{**_VALID_SERVER, "awg_i2": "[Interface]"})


# ── ServerUpdate validators ───────────────────────────────────────


def test_server_update_empty_body():
    """ServerUpdate with no fields set should have all None values."""
    update = ServerUpdate()
    assert update.model_dump(exclude_unset=True) == {}


def test_server_update_partial_fields():
    update = ServerUpdate(capacity=100, awg_dns="1.1.1.1")
    data = update.model_dump(exclude_unset=True)
    assert data == {"capacity": 100, "awg_dns": "1.1.1.1"}


def test_server_update_invalid_ssh_host():
    with pytest.raises(ValidationError):
        ServerUpdate(ssh_host="bad host!!")


def test_server_update_cross_field_jmax_jmin():
    """Cross-field validation fires only when both present."""
    with pytest.raises(ValidationError):
        ServerUpdate(awg_jmin=500, awg_jmax=100)
    # Only one field — no cross-field error
    u = ServerUpdate(awg_jmin=500)
    assert u.awg_jmin == 500


# ── ServerRead security ──────────────────────────────────────────


def test_server_read_excludes_ssh_key_path():
    """Security: ServerRead must NEVER include ssh_key_path."""
    assert "ssh_key_path" not in ServerRead.model_fields
