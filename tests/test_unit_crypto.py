"""Unit tests — cryptography, vpn deep-links, QR generation."""

from __future__ import annotations


def test_generate_keypair():
    from app.crypto import generate_keypair

    priv, pub = generate_keypair()
    assert len(priv) == 44  # base64 of 32 bytes
    assert len(pub) == 44
    assert priv != pub


def test_generate_psk():
    from app.crypto import generate_psk

    psk = generate_psk()
    assert len(psk) == 44


def test_vpn_link_roundtrip():
    from app.vpn_link import conf_to_vpn_link, vpn_link_to_conf

    original = "[Interface]\nPrivateKey = abc123\nAddress = 10.0.0.2/32\n"
    link = conf_to_vpn_link(original)
    assert link.startswith("vpn://")
    decoded = vpn_link_to_conf(link)
    assert decoded == original


def test_qr_svg_generation():
    from app.qr import config_to_qr_svg

    svg = config_to_qr_svg("test config data")
    assert "<svg" in svg.lower() or "<?xml" in svg.lower()
