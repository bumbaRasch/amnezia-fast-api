"""Encode a WireGuard / AmneziaWG .conf into a vpn:// deep-link.

Format used by AmneziaVPN client app:
  vpn://<base64url(zlib(conf_bytes))>
"""

from __future__ import annotations

import base64
import zlib


def conf_to_vpn_link(conf_text: str) -> str:
    """Encode a .conf string into a vpn:// deep-link."""
    compressed = zlib.compress(conf_text.encode("utf-8"))
    b64 = base64.urlsafe_b64encode(compressed).decode("ascii")
    return f"vpn://{b64}"


def vpn_link_to_conf(link: str) -> str:
    """Decode a vpn:// deep-link back to .conf text."""
    raw = link.removeprefix("vpn://")
    compressed = base64.urlsafe_b64decode(raw)
    return zlib.decompress(compressed).decode("utf-8")
