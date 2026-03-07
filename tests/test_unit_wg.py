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
    assert f"S2 = {settings.awg_s2}" in conf
    assert f"S3 = {settings.awg_s3}" in conf
    assert f"S4 = {settings.awg_s4}" in conf
    assert f"H1 = {settings.awg_h1}" in conf
    assert f"H2 = {settings.awg_h2}" in conf
    assert "PersistentKeepalive = 25" in conf
    # I-params should NOT appear when awg_i1 is empty (default)
    assert "I1 =" not in conf


def test_build_client_config_with_cps():
    """When awg_i1 is set, I-params appear in the config. I2-I5 are optional."""
    from app.wg import build_client_config

    with patch("app.wg.settings") as mock_settings:
        mock_settings.awg_dns = "8.8.8.8"
        mock_settings.awg_jc = 5
        mock_settings.awg_jmin = 100
        mock_settings.awg_jmax = 500
        mock_settings.awg_s1 = 50
        mock_settings.awg_s2 = 40
        mock_settings.awg_s3 = 30
        mock_settings.awg_s4 = 20
        mock_settings.awg_h1 = "956725763"
        mock_settings.awg_h2 = "1815549167"
        mock_settings.awg_h3 = "3739528785"
        mock_settings.awg_h4 = "1269349381"
        mock_settings.awg_endpoint = "vpn.example.com:443"
        mock_settings.awg_i1 = "<b 0xc700000001><r 50><t><c>"
        mock_settings.awg_i2 = "<r 30>"
        mock_settings.awg_i3 = ""
        mock_settings.awg_i4 = ""
        mock_settings.awg_i5 = ""

        conf = build_client_config(
            private_key="PRIV",
            address="10.8.1.5",
            server_public_key="PUB",
            preshared_key="PSK",
        )
    assert "I1 = <b 0xc700000001><r 50><t><c>" in conf
    assert "I2 = <r 30>" in conf
    assert "I3 =" not in conf
    assert "I4 =" not in conf
    assert "I5 =" not in conf
    # Verify [Peer] still follows I-params
    assert conf.index("I1 =") < conf.index("[Peer]")


def test_build_client_config_h_ranges():
    """H1-H4 can be string ranges (e.g., '100-999') — they pass through to config."""
    from app.wg import build_client_config

    with patch("app.wg.settings") as mock_settings:
        mock_settings.awg_dns = "8.8.8.8"
        mock_settings.awg_jc = 5
        mock_settings.awg_jmin = 100
        mock_settings.awg_jmax = 500
        mock_settings.awg_s1 = 50
        mock_settings.awg_s2 = 40
        mock_settings.awg_s3 = 30
        mock_settings.awg_s4 = 20
        mock_settings.awg_h1 = "100000000-200000000"
        mock_settings.awg_h2 = "300000000-400000000"
        mock_settings.awg_h3 = "500000000-600000000"
        mock_settings.awg_h4 = "700000000-800000000"
        mock_settings.awg_endpoint = "vpn.example.com:443"
        mock_settings.awg_i1 = ""

        conf = build_client_config(
            private_key="PRIV",
            address="10.8.1.5",
            server_public_key="PUB",
            preshared_key="PSK",
        )
    assert "H1 = 100000000-200000000" in conf
    assert "H2 = 300000000-400000000" in conf


def _mock_awg_settings(mock):
    """Helper: set all AWG settings on a mock object."""
    mock.awg_dns = "8.8.8.8"
    mock.awg_jc = 5
    mock.awg_jmin = 100
    mock.awg_jmax = 500
    mock.awg_s1 = 50
    mock.awg_s2 = 40
    mock.awg_s3 = 30
    mock.awg_s4 = 20
    mock.awg_h1 = "956725763"
    mock.awg_h2 = "1815549167"
    mock.awg_h3 = "3739528785"
    mock.awg_h4 = "1269349381"
    mock.awg_endpoint = "vpn.example.com:443"


def test_build_client_config_cps_i1_only():
    """I1 alone without I2-I5 should produce only I1 line."""
    from app.wg import build_client_config

    with patch("app.wg.settings") as m:
        _mock_awg_settings(m)
        m.awg_i1 = "<b 0xc700000001><r 50><t><c>"
        m.awg_i2 = ""
        m.awg_i3 = ""
        m.awg_i4 = ""
        m.awg_i5 = ""
        conf = build_client_config(
            private_key="P",
            address="10.8.1.5",
            server_public_key="S",
            preshared_key="K",
        )
    assert "I1 = <b 0xc700000001><r 50><t><c>" in conf
    assert "I2 =" not in conf
    assert "I3 =" not in conf
    assert conf.index("I1 =") < conf.index("[Peer]")


def test_build_client_config_cps_full_chain():
    """All I1-I5 set should emit all five lines in order."""
    from app.wg import build_client_config

    with patch("app.wg.settings") as m:
        _mock_awg_settings(m)
        m.awg_i1 = "<b 0xc7AABB><r 50><t><c>"
        m.awg_i2 = "<r 30>"
        m.awg_i3 = "<r 20>"
        m.awg_i4 = "<r 10>"
        m.awg_i5 = "<r 5>"
        conf = build_client_config(
            private_key="P",
            address="10.8.1.5",
            server_public_key="S",
            preshared_key="K",
        )
    for i in range(1, 6):
        assert f"I{i} =" in conf
    # All I-params must be before [Peer]
    assert conf.index("I5 =") < conf.index("[Peer]")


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
    """Encode/decode a full AmneziaWG config with Jc/Jmin/Jmax/S1-S4/H1-H4."""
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
        "S3 = 30\n"
        "S4 = 20\n"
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
    assert "S3 = 30" in decoded
    assert "S4 = 20" in decoded


# ── AWG config validators ────────────────────────────────────────


def test_validator_s4_rejects_negative():
    """S4 must be non-negative (u16 transport padding)."""
    import os

    from pydantic import ValidationError

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_S4": "-1",
    }
    with patch.dict(os.environ, env):
        with pytest.raises(ValidationError, match="awg_s4"):
            from app.config import Settings

            Settings()


def test_validator_s1_s2_collision():
    """S1 + 56 == S2 must be rejected."""
    import os

    from pydantic import ValidationError

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_S1": "10",
        "AWG_S2": "66",  # 10 + 56 = 66
    }
    with patch.dict(os.environ, env):
        with pytest.raises(ValidationError, match="collision"):
            from app.config import Settings

            Settings()


def test_validator_h_rejects_invalid_format():
    """H values must be 'N' or 'N-M' integer format."""
    import os

    from pydantic import ValidationError

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_H1": "not-a-number",
    }
    with patch.dict(os.environ, env):
        with pytest.raises(ValidationError, match="H value"):
            from app.config import Settings

            Settings()


def test_validator_h_accepts_range():
    """H values in range format 'lo-hi' must pass validation."""
    import os

    from app.config import Settings

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_H1": "100-999",
    }
    with patch.dict(os.environ, env):
        s = Settings()
    assert s.awg_h1 == "100-999"


def test_validator_i_rejects_newlines():
    """I-param with newlines must be rejected (config injection)."""
    import os

    from pydantic import ValidationError

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_I1": "legit\n[Peer]\nPublicKey = evil",
    }
    with patch.dict(os.environ, env):
        with pytest.raises(ValidationError, match="injection"):
            from app.config import Settings

            Settings()


# ── Jc / Jmin / Jmax validators (kernel UAPI limits) ────────────


def test_validator_jc_rejects_zero():
    """Jc must be >= 1."""
    import os

    from pydantic import ValidationError

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_JC": "0",
    }
    with patch.dict(os.environ, env):
        with pytest.raises(ValidationError, match="awg_jc"):
            from app.config import Settings

            Settings()


def test_validator_jc_rejects_over_128():
    """Jc must be <= 128."""
    import os

    from pydantic import ValidationError

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_JC": "129",
    }
    with patch.dict(os.environ, env):
        with pytest.raises(ValidationError, match="awg_jc"):
            from app.config import Settings

            Settings()


def test_validator_jmin_rejects_over_1279():
    """Jmin must be <= 1279."""
    import os

    from pydantic import ValidationError

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_JMIN": "1280",
    }
    with patch.dict(os.environ, env):
        with pytest.raises(ValidationError, match="awg_jmin"):
            from app.config import Settings

            Settings()


def test_validator_jmax_rejects_over_1280():
    """Jmax must be <= 1280."""
    import os

    from pydantic import ValidationError

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_JMAX": "1281",
    }
    with patch.dict(os.environ, env):
        with pytest.raises(ValidationError, match="awg_jmax"):
            from app.config import Settings

            Settings()


def test_validator_jmax_must_exceed_jmin():
    """Jmax must be > Jmin (cross-field model validator)."""
    import os

    from pydantic import ValidationError

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_JMIN": "200",
        "AWG_JMAX": "200",  # equal, not greater
    }
    with patch.dict(os.environ, env):
        with pytest.raises(ValidationError, match="awg_jmax.*must be.*awg_jmin"):
            from app.config import Settings

            Settings()


# ── H validator: hex support + min=5 ─────────────────────────────


def test_validator_h_rejects_value_below_5():
    """H values 1-4 (original WG message types) must be rejected."""
    import os

    from pydantic import ValidationError

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_H1": "4",
    }
    with patch.dict(os.environ, env):
        with pytest.raises(ValidationError, match="H value"):
            from app.config import Settings

            Settings()


def test_validator_h_accepts_hex():
    """H values in 0x hex format must pass validation."""
    import os

    from app.config import Settings

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_H1": "0x12345678",
    }
    with patch.dict(os.environ, env):
        s = Settings()
    assert s.awg_h1 == "0x12345678"


def test_validator_h_accepts_value_5():
    """Minimum H value (5) must be accepted."""
    import os

    from app.config import Settings

    env = {
        "API_BEARER_TOKEN": "test-token-that-is-definitely-longer-than-32-chars",
        "AWG_H1": "5",
    }
    with patch.dict(os.environ, env):
        s = Settings()
    assert s.awg_h1 == "5"
