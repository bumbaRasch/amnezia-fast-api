"""Unit tests — WireGuard config building, IP parsing, peer removal, config file ops, IP allocation."""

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


# ── _allocate_ip_from_db ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_allocate_ip_skips_gateway():
    """_allocate_ip_from_db must never return the gateway IP (.1)."""
    from unittest.mock import AsyncMock, MagicMock

    from app.routers.clients import _allocate_ip_from_db

    # Create a mock DB session that returns no active clients (empty pool)
    mock_result = MagicMock()
    mock_result.all.return_value = []
    mock_db = AsyncMock()
    mock_db.execute = AsyncMock(return_value=mock_result)

    ip = await _allocate_ip_from_db(mock_db)
    # .1 is the gateway — first allocated must be .2
    assert ip == "10.8.1.2"


@pytest.mark.asyncio
async def test_allocate_ip_skips_used_ips():
    """_allocate_ip_from_db skips IPs already assigned to active clients."""
    import ipaddress
    from unittest.mock import AsyncMock, MagicMock

    from app.routers.clients import _allocate_ip_from_db

    # Simulate .2 and .3 already in use
    mock_result = MagicMock()
    mock_result.all.return_value = [("10.8.1.2",), ("10.8.1.3",)]
    mock_db = AsyncMock()
    mock_db.execute = AsyncMock(return_value=mock_result)

    ip = await _allocate_ip_from_db(mock_db)
    assert ip == "10.8.1.4"

    # Also respects extra_used
    mock_db.execute = AsyncMock(return_value=mock_result)
    ip2 = await _allocate_ip_from_db(
        mock_db,
        extra_used={ipaddress.IPv4Address("10.8.1.4")},
    )
    assert ip2 == "10.8.1.5"


# ── _remove_peer_block edge cases (TD-6) ─────────────────────────


def test_remove_peer_block_last_in_file():
    """Remove the last [Peer] block — no trailing section."""
    from app.wg import _remove_peer_block

    config = """[Interface]
PrivateKey = SERVKEY
Address = 10.8.1.1/24

[Peer]
PublicKey = KEEP
AllowedIPs = 10.8.1.2/32

[Peer]
PublicKey = REMOVE_LAST
PresharedKey = psk
AllowedIPs = 10.8.1.3/32
"""
    result = _remove_peer_block(config, "REMOVE_LAST")
    assert "KEEP" in result
    assert "REMOVE_LAST" not in result
    assert "10.8.1.3" not in result


def test_remove_peer_block_only_peer():
    """Remove the only [Peer] block — should leave just [Interface]."""
    from app.wg import _remove_peer_block

    config = """[Interface]
PrivateKey = SERVKEY
Address = 10.8.1.1/24

[Peer]
PublicKey = ONLY_PEER
AllowedIPs = 10.8.1.2/32
"""
    result = _remove_peer_block(config, "ONLY_PEER")
    assert "SERVKEY" in result
    assert "ONLY_PEER" not in result
    assert "[Peer]" not in result


def test_remove_peer_block_no_trailing_newline():
    """Config without trailing newline should still work."""
    from app.wg import _remove_peer_block

    config = "[Interface]\nPrivateKey = KEY\n\n[Peer]\nPublicKey = REMOVE\nAllowedIPs = 10.0.0.2/32"
    result = _remove_peer_block(config, "REMOVE")
    assert "KEY" in result
    assert "REMOVE" not in result


def test_remove_peer_block_no_spaces_around_equals():
    """PublicKey=VALUE (no spaces) should also match."""
    from app.wg import _remove_peer_block

    config = """[Interface]
PrivateKey = KEY

[Peer]
PublicKey=NOSPACES
AllowedIPs = 10.0.0.2/32
"""
    result = _remove_peer_block(config, "NOSPACES")
    assert "NOSPACES" not in result


# ── vpn_link roundtrip with full AWG config (TEST-GAP-3) ─────────


def test_vpn_link_roundtrip_with_awg_obfuscation():
    """Encode/decode a full AmneziaWG config with Jc/Jmin/Jmax/S1/S2/H1-H4."""
    from app.vpn_link import conf_to_vpn_link, vpn_link_to_conf

    full_config = (
        "[Interface]\n"
        "PrivateKey = CLIENT_PRIV_KEY_BASE64_HERE_AAAAAAAAA=\n"
        "Address = 10.8.1.5/32\n"
        "DNS = 1.1.1.1\n"
        "Jc = 4\n"
        "Jmin = 40\n"
        "Jmax = 70\n"
        "S1 = 55\n"
        "S2 = 24\n"
        "H1 = 956725763\n"
        "H2 = 1815549167\n"
        "H3 = 3739528785\n"
        "H4 = 1269349381\n"
        "\n"
        "[Peer]\n"
        "PublicKey = SERVER_PUB_KEY_BASE64_HERE_AAAAAAAAA=\n"
        "PresharedKey = PSK_BASE64_HERE_AAAAAAAAAAAAAAAAAAAAA=\n"
        "Endpoint = wgde0.example.com:45173\n"
        "AllowedIPs = 0.0.0.0/0, ::/0\n"
        "PersistentKeepalive = 25\n"
    )
    link = conf_to_vpn_link(full_config)
    assert link.startswith("vpn://")
    decoded = vpn_link_to_conf(link)
    assert decoded == full_config
    # Verify all obfuscation params survive the roundtrip
    assert "Jc = 4" in decoded
    assert "H1 = 956725763" in decoded
    assert "S2 = 24" in decoded
