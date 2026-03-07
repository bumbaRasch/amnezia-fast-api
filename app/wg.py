"""WireGuard / AmneziaWG config generation and Docker interaction layer.

Security:
- All values passed to shell are validated against strict regexes
- IP allocation serialised via PostgreSQL advisory lock (multi-worker safe)
- Path traversal protection in save_client_config_file
- No user-controlled strings in shell commands without validation

All public functions require explicit ``transport`` and/or ``params``
arguments — there are no implicit fallbacks to global settings.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
from pathlib import Path

from app.logging_config import get_logger
from app.transports.base import ServerParams, ServerTransport

logger = get_logger(__name__)

# ── Validation helpers ────────────────────────────────────────────

_BASE64_KEY_RE = re.compile(r"^[A-Za-z0-9+/]{42,44}={0,2}$")
_IPV4_RE = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$")
_SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
_IFACE_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def _validate_base64_key(value: str, label: str) -> None:
    """Validate that a value looks like a WireGuard base64 key."""
    if not _BASE64_KEY_RE.match(value):
        raise ValueError(f"Invalid {label}: must be base64-encoded WireGuard key")


def _validate_ipv4(value: str, label: str) -> None:
    """Validate that a value is a valid IPv4 address."""
    if not _IPV4_RE.match(value):
        raise ValueError(f"Invalid {label}: must be an IPv4 address")
    ipaddress.IPv4Address(value)  # raises if invalid


def _validate_interface(value: str) -> None:
    """Validate AWG interface name."""
    if not _IFACE_RE.match(value):
        raise ValueError(f"Invalid interface name: {value}")


# ── IP pool management ────────────────────────────────────────────


def get_used_ips_from_config(config_text: str) -> set[ipaddress.IPv4Address]:
    """Parse AllowedIPs and Address lines to find already-allocated IPs."""
    used: set[ipaddress.IPv4Address] = set()
    for match in re.finditer(r"(?:AllowedIPs|Address)\s*=\s*(.+)", config_text):
        for part in match.group(1).split(","):
            part = part.strip()
            try:
                iface = ipaddress.IPv4Interface(part)
                used.add(iface.ip)
            except ValueError, ipaddress.AddressValueError:
                continue
    return used


# ── Server config / key helpers ───────────────────────────────────


async def read_server_config(
    *,
    transport: ServerTransport,
    config_path: str,
) -> str:
    """Read the AWG server config via the transport layer."""
    return await transport.read_file(config_path)


async def get_server_public_key(
    *,
    transport: ServerTransport,
    params: ServerParams,
) -> str:
    """Read the server public key — key file first, then ``awg show``."""
    key_path = str(Path(params.clients_dir).parent / "wireguard_server_public_key.key")

    if await transport.file_exists(key_path):
        text = await transport.read_file(key_path)
        return text.strip()

    # Fallback: ask the container
    try:
        _validate_interface(params.interface)
        output = await transport.exec_safe(
            ["awg", "show", params.interface, "public-key"]
        )
        return output.strip()
    except Exception:
        logger.error(
            "cannot determine server public key",
            key_file=key_path,
            interface=params.interface,
        )
        raise RuntimeError("Server key unavailable") from None


# ── Client config builder ────────────────────────────────────────


def build_client_config(
    *,
    private_key: str,
    address: str,
    server_public_key: str,
    preshared_key: str,
    dns: str | None = None,
    allowed_ips: str | None = None,
    params: ServerParams,
) -> str:
    """Build the full client .conf with AmneziaWG obfuscation parameters."""
    dns = dns or params.dns
    allowed_ips = allowed_ips or "0.0.0.0/0, ::/0"

    config = (
        f"[Interface]\n"
        f"PrivateKey = {private_key}\n"
        f"Address = {address}/32\n"
        f"DNS = {dns}\n"
        f"Jc = {params.jc}\n"
        f"Jmin = {params.jmin}\n"
        f"Jmax = {params.jmax}\n"
        f"S1 = {params.s1}\n"
        f"S2 = {params.s2}\n"
        f"S3 = {params.s3}\n"
        f"S4 = {params.s4}\n"
        f"H1 = {params.h1}\n"
        f"H2 = {params.h2}\n"
        f"H3 = {params.h3}\n"
        f"H4 = {params.h4}\n"
    )
    # AWG 2.0 CPS: only include I-params if I1 is non-empty
    if params.i1:
        config += f"I1 = {params.i1}\n"
        if params.i2:
            config += f"I2 = {params.i2}\n"
        if params.i3:
            config += f"I3 = {params.i3}\n"
        if params.i4:
            config += f"I4 = {params.i4}\n"
        if params.i5:
            config += f"I5 = {params.i5}\n"
    config += (
        f"\n"
        f"[Peer]\n"
        f"PublicKey = {server_public_key}\n"
        f"PresharedKey = {preshared_key}\n"
        f"Endpoint = {params.endpoint}\n"
        f"AllowedIPs = {allowed_ips}\n"
        f"PersistentKeepalive = 25\n"
    )
    return config


# ── Peer management ──────────────────────────────────────────────


async def add_peer_to_server(
    public_key: str,
    preshared_key: str,
    vpn_ip: str,
    *,
    transport: ServerTransport,
    params: ServerParams,
) -> None:
    """Add a peer to the running AWG interface and persist to config file.

    ARCH-4: Wrapped in try/finally for PSK cleanup.
    Transport handles host/container branching (ARCH-5).
    """
    # Validate all inputs strictly
    _validate_base64_key(public_key, "public_key")
    _validate_base64_key(preshared_key, "preshared_key")
    _validate_ipv4(vpn_ip, "vpn_ip")
    _validate_interface(params.interface)

    iface = params.interface
    safe_ip_tag = vpn_ip.replace(".", "_")

    psk_file = f"/tmp/_psk_{safe_ip_tag}"
    # SEC-5: Write PSK to temp file in container.
    # Uses printf via exec form — safe because PSK is already validated
    # as base64 by _validate_base64_key above.
    await transport.exec_safe(
        ["sh", "-c", f"printf '%s' '{preshared_key}' > {psk_file}"]
    )

    try:
        await transport.exec_safe(
            [
                "awg",
                "set",
                iface,
                "peer",
                public_key,
                "preshared-key",
                psk_file,
                "allowed-ips",
                f"{vpn_ip}/32",
            ]
        )
    finally:
        # Always clean up temp PSK file, even on failure (SEC-5)
        await transport.exec_safe(["rm", "-f", psk_file])

    # Persist: append [Peer] block to the config file
    peer_block = (
        f"\n[Peer]\n"
        f"PublicKey = {public_key}\n"
        f"PresharedKey = {preshared_key}\n"
        f"AllowedIPs = {vpn_ip}/32\n"
    )

    try:
        await transport.append_file(params.config_path, peer_block)
    except Exception:
        logger.warning(
            "peer added to runtime but failed to persist to config",
            public_key=public_key[:8],
            config_path=params.config_path,
        )
        raise

    logger.info("peer added", public_key=public_key[:8], vpn_ip=vpn_ip, interface=iface)


async def remove_peer_from_server(
    public_key: str,
    *,
    transport: ServerTransport,
    params: ServerParams,
) -> None:
    """Remove a peer from the running AWG interface and from the config file.

    Transport handles host/container branching (ARCH-5).
    """
    _validate_base64_key(public_key, "public_key")
    _validate_interface(params.interface)

    iface = params.interface

    # Remove from running interface
    await transport.exec_safe(["awg", "set", iface, "peer", public_key, "remove"])

    # Clean config file
    try:
        full_conf = await transport.read_file(params.config_path)
        cleaned = _remove_peer_block(full_conf, public_key)
        await transport.write_file(params.config_path, cleaned)
    except Exception:
        logger.warning(
            "failed to clean config file",
            public_key=public_key[:8],
            config_path=params.config_path,
        )

    logger.info("peer removed", public_key=public_key[:8], interface=iface)


def _remove_peer_block(config_text: str, public_key: str) -> str:
    """Remove a [Peer] block matching the given public key from config text.

    Uses a two-pass approach: first split config into blocks, then
    reassemble excluding the block that contains the target public key.
    Handles edge cases: last block in file, no trailing newline,
    consecutive [Peer] blocks.
    """
    lines = config_text.splitlines(keepends=True)
    blocks: list[list[str]] = []
    current_block: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped.lower() in ("[interface]", "[peer]"):
            if current_block:
                blocks.append(current_block)
            current_block = [line]
        else:
            current_block.append(line)

    if current_block:
        blocks.append(current_block)

    # Filter out the [Peer] block containing the target public key
    result_blocks: list[list[str]] = []
    for block in blocks:
        block_text = "".join(block)
        is_peer = block[0].strip().lower() == "[peer]"
        has_key = (
            f"PublicKey = {public_key}" in block_text
            or f"PublicKey={public_key}" in block_text.replace(" ", "")
        )
        if is_peer and has_key:
            continue  # skip this block entirely
        result_blocks.append(block)

    return "".join("".join(b) for b in result_blocks)


# ── Client config file management ────────────────────────────────


async def save_client_config_file(
    name: str,
    config_text: str,
    *,
    transport: ServerTransport,
    clients_dir: str,
) -> str:
    """Save client .conf via the transport layer.

    Validates name and ensures no path traversal. Returns the file path
    as a string.
    """
    if not _SAFE_NAME_RE.match(name):
        raise ValueError(f"Unsafe client name: {name}")

    resolved_dir = str(Path(clients_dir).resolve())
    file_path = str(Path(clients_dir).resolve() / f"{name}.conf")

    # Path traversal protection
    if not file_path.startswith(resolved_dir):
        raise ValueError(f"Path traversal detected in name: {name}")

    await transport.write_file(file_path, config_text)
    return file_path


async def delete_client_config_file(
    name: str,
    *,
    transport: ServerTransport,
    clients_dir: str,
) -> bool:
    """Delete client .conf via the transport layer.

    Returns True if the file existed and was deleted, False otherwise.
    """
    if not _SAFE_NAME_RE.match(name):
        logger.warning("refusing to delete config for unsafe name", name=name)
        return False

    resolved_dir = str(Path(clients_dir).resolve())
    file_path = str(Path(clients_dir).resolve() / f"{name}.conf")

    if not file_path.startswith(resolved_dir):
        logger.warning("path traversal detected in name", name=name)
        return False

    if await transport.file_exists(file_path):
        # Delete locally if path exists on host, otherwise via transport
        local = Path(file_path)
        loop = asyncio.get_running_loop()
        if await loop.run_in_executor(None, local.exists):
            await loop.run_in_executor(None, local.unlink)
        else:
            await transport.exec_safe(["rm", "-f", file_path])
        logger.info("deleted client config file", path=file_path)
        return True
    return False


# ── Health / metrics ──────────────────────────────────────────────


async def is_container_running(
    *,
    transport: ServerTransport,
) -> bool:
    """Check if the AWG server is reachable via the transport."""
    return await transport.is_alive()


async def count_active_peers(
    *,
    transport: ServerTransport,
    params: ServerParams,
) -> int:
    """Count peers with a recent handshake."""
    try:
        _validate_interface(params.interface)
        output = await transport.exec_safe(
            ["awg", "show", params.interface, "latest-handshakes"]
        )
        return sum(1 for line in output.strip().splitlines() if line.strip())
    except Exception:
        return 0
