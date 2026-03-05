"""Unit tests — WireGuard config building, IP parsing, peer removal, config file ops."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from app.config import settings


def test_build_client_config():
    from app.wg import build_client_config

    conf = build_client_config(
        private_key="CLIENT_PRIV",
        address="10.8.1.5",
        server_public_key="SERVER_PUB",
        preshared_key="PSK123",
    )
    assert "CLIENT_PRIV" in conf
    assert "10.8.1.5/32" in conf
    assert "SERVER_PUB" in conf
    assert "PSK123" in conf
    assert f"Jc = {settings.awg_jc}" in conf
    assert f"S1 = {settings.awg_s1}" in conf
    assert "PersistentKeepalive = 25" in conf


def test_get_used_ips_from_config():
    import ipaddress

    from app.wg import get_used_ips_from_config

    config = """[Interface]
Address = 10.8.1.1/24

[Peer]
PublicKey = abc
AllowedIPs = 10.8.1.2/32

[Peer]
PublicKey = def
AllowedIPs = 10.8.1.3/32
"""
    used = get_used_ips_from_config(config)
    assert ipaddress.IPv4Address("10.8.1.1") in used
    assert ipaddress.IPv4Address("10.8.1.2") in used
    assert ipaddress.IPv4Address("10.8.1.3") in used
    assert ipaddress.IPv4Address("10.8.1.4") not in used


def test_remove_peer_block():
    from app.wg import _remove_peer_block

    config = """[Interface]
PrivateKey = SERVKEY
Address = 10.8.1.1/24

[Peer]
PublicKey = KEEP_THIS
AllowedIPs = 10.8.1.2/32

[Peer]
PublicKey = REMOVE_THIS
PresharedKey = psk
AllowedIPs = 10.8.1.3/32

[Peer]
PublicKey = KEEP_ALSO
AllowedIPs = 10.8.1.4/32
"""
    result = _remove_peer_block(config, "REMOVE_THIS")
    assert "KEEP_THIS" in result
    assert "KEEP_ALSO" in result
    assert "REMOVE_THIS" not in result
    assert "10.8.1.3" not in result


# ── delete_client_config_file ─────────────────────────────────────


@pytest.mark.asyncio
async def test_delete_client_config_file_existing(tmp_path):
    from app.wg import delete_client_config_file

    conf = tmp_path / "testclient.conf"
    conf.write_text("[Interface]\nFoo=1\n")
    with patch("app.wg.settings") as mock_settings:
        mock_settings.awg_clients_dir = str(tmp_path)
        result = await delete_client_config_file("testclient")
    assert result is True
    assert not conf.exists()


@pytest.mark.asyncio
async def test_delete_client_config_file_missing(tmp_path):
    from app.wg import delete_client_config_file

    with patch("app.wg.settings") as mock_settings:
        mock_settings.awg_clients_dir = str(tmp_path)
        result = await delete_client_config_file("nonexistent")
    assert result is False


@pytest.mark.asyncio
async def test_delete_client_config_file_unsafe_name():
    from app.wg import delete_client_config_file

    result = await delete_client_config_file("../etc/passwd")
    assert result is False
