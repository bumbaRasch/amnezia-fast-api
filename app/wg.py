"""WireGuard / AmneziaWG config generation and Docker interaction layer.

Security:
- All values passed to shell are validated against strict regexes
- IP allocation serialised via PostgreSQL advisory lock (multi-worker safe)
- Path traversal protection in save_client_config_file
- No user-controlled strings in shell commands without validation
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import shlex
from functools import partial
from pathlib import Path

from app.config import settings

logger = logging.getLogger(__name__)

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
            except (ValueError, ipaddress.AddressValueError):
                continue
    return used


async def read_server_config() -> str:
    """Read the AWG server config, either from local filesystem or via Docker."""
    local_path = Path(settings.awg_config_path)
    loop = asyncio.get_running_loop()
    exists = await loop.run_in_executor(None, local_path.exists)
    if exists:
        return await loop.run_in_executor(
            None, partial(local_path.read_text, encoding="utf-8")
        )
    # fallback: read from Docker container
    _validate_interface(settings.awg_interface)
    return await _docker_exec_safe(
        ["cat", f"/etc/amnezia/amneziawg/{settings.awg_interface}.conf"]
    )


async def allocate_ip(existing_used: set[ipaddress.IPv4Address] | None = None) -> str:
    """Find the next free IP in the subnet. Returns e.g. '10.8.1.5'.

    Must be called while holding _allocation_lock.
    """
    config_text = await read_server_config()
    used = get_used_ips_from_config(config_text)
    if existing_used:
        used |= existing_used
    net = ipaddress.IPv4Network(settings.awg_subnet, strict=False)
    # .1 is typically the server
    for host in sorted(net.hosts()):
        if host not in used:
            return str(host)
    raise RuntimeError("IP address pool exhausted")


async def get_server_public_key() -> str:
    """Read the server public key from config or key file."""
    key_file = Path(settings.awg_clients_dir).parent / "wireguard_server_public_key.key"
    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, key_file.exists):
        text = await loop.run_in_executor(None, key_file.read_text)
        return text.strip()
    # Fallback: ask the container
    try:
        _validate_interface(settings.awg_interface)
        output = await _docker_exec_safe(
            ["awg", "show", settings.awg_interface, "public-key"]
        )
        return output.strip()
    except Exception:
        logger.error(
            "Cannot determine server public key. Checked: %s and 'wg show %s'",
            key_file, settings.awg_interface,
        )
        raise RuntimeError("Server key unavailable")


def build_client_config(
    *,
    private_key: str,
    address: str,
    server_public_key: str,
    preshared_key: str,
    dns: str | None = None,
    allowed_ips: str | None = None,
) -> str:
    """Build the full client .conf with AmneziaWG obfuscation parameters."""
    dns = dns or settings.awg_dns
    allowed_ips = allowed_ips or "0.0.0.0/0, ::/0"

    return (
        f"[Interface]\n"
        f"PrivateKey = {private_key}\n"
        f"Address = {address}/32\n"
        f"DNS = {dns}\n"
        f"Jc = {settings.awg_jc}\n"
        f"Jmin = {settings.awg_jmin}\n"
        f"Jmax = {settings.awg_jmax}\n"
        f"S1 = {settings.awg_s1}\n"
        f"S2 = {settings.awg_s2}\n"
        f"H1 = {settings.awg_h1}\n"
        f"H2 = {settings.awg_h2}\n"
        f"H3 = {settings.awg_h3}\n"
        f"H4 = {settings.awg_h4}\n"
        f"\n"
        f"[Peer]\n"
        f"PublicKey = {server_public_key}\n"
        f"PresharedKey = {preshared_key}\n"
        f"Endpoint = {settings.awg_endpoint}\n"
        f"AllowedIPs = {allowed_ips}\n"
        f"PersistentKeepalive = 25\n"
    )


# ── Docker interaction (safe) ────────────────────────────────────


async def _docker_exec_safe(args: list[str]) -> str:
    """Execute a command inside the AWG container using exec form (no shell).

    This avoids shell injection entirely by passing args as a list.
    """
    cmd = ["docker", "exec", settings.awg_container_name] + args
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        # Log full stderr for debugging, but never expose it to the caller
        logger.error("docker exec failed (rc=%s): %s", proc.returncode, stderr.decode())
        raise RuntimeError("Server configuration command failed")
    return stdout.decode()


async def _docker_exec_shell(command: str) -> str:
    """Execute a shell command inside the AWG container.

    WARNING: Only use with fully-validated/safe strings.
    """
    proc = await asyncio.create_subprocess_exec(
        "docker", "exec", settings.awg_container_name, "sh", "-c", command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        logger.error("docker exec shell failed (rc=%s): %s", proc.returncode, stderr.decode())
        raise RuntimeError("Server configuration command failed")
    return stdout.decode()


async def add_peer_to_server(public_key: str, preshared_key: str, vpn_ip: str) -> None:
    """Add a peer to the running AWG interface and persist to config file.

    All inputs are validated before reaching any shell context.
    """
    # Validate all inputs strictly
    _validate_base64_key(public_key, "public_key")
    _validate_base64_key(preshared_key, "preshared_key")
    _validate_ipv4(vpn_ip, "vpn_ip")
    _validate_interface(settings.awg_interface)

    iface = settings.awg_interface
    safe_ip_tag = vpn_ip.replace(".", "_")

    # Write PSK to a temp file inside the container using safe exec form + shell echo
    psk_file = f"/tmp/_psk_{safe_ip_tag}"
    # Use printf with shlex-quoted PSK to prevent injection
    safe_psk = shlex.quote(preshared_key)
    await _docker_exec_shell(f"printf '%s' {safe_psk} > {shlex.quote(psk_file)}")

    try:
        # Add peer using exec form (no shell needed for wg set)
        await _docker_exec_safe([
            "awg", "set", iface, "peer", public_key,
            "preshared-key", psk_file,
            "allowed-ips", f"{vpn_ip}/32",
        ])
    finally:
        # Always clean up temp PSK file, even on failure (SEC-5)
        await _docker_exec_safe(["rm", "-f", psk_file])

    # Persist: append [Peer] block to the config file
    peer_block = (
        f"\n[Peer]\n"
        f"PublicKey = {public_key}\n"
        f"PresharedKey = {preshared_key}\n"
        f"AllowedIPs = {vpn_ip}/32\n"
    )
    config_path = f"/etc/amnezia/amneziawg/{iface}.conf"
    # Use tee -a with validated data piped via stdin-like approach
    safe_block = shlex.quote(peer_block)
    await _docker_exec_shell(f"printf '%s' {safe_block} >> {shlex.quote(config_path)}")

    # Also persist locally if the host path exists
    local_conf = Path(settings.awg_config_path)
    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, local_conf.exists):
        await loop.run_in_executor(
            None, partial(_append_text, local_conf, peer_block)
        )

    logger.info("Added peer %s (%s) to %s", public_key[:8], vpn_ip, iface)


def _append_text(path: Path, text: str) -> None:
    """Synchronous helper for appending text to a file (used via run_in_executor)."""
    with open(path, "a") as f:
        f.write(text)


async def remove_peer_from_server(public_key: str) -> None:
    """Remove a peer from the running AWG interface and from the config file."""
    _validate_base64_key(public_key, "public_key")
    _validate_interface(settings.awg_interface)

    iface = settings.awg_interface

    # Remove from running interface (exec form, no shell)
    await _docker_exec_safe(["awg", "set", iface, "peer", public_key, "remove"])

    # Remove from config file inside container
    config_path = f"/etc/amnezia/amneziawg/{iface}.conf"
    try:
        full_conf = await _docker_exec_safe(["cat", config_path])
        cleaned = _remove_peer_block(full_conf, public_key)
        # Write cleaned config via a safe approach: pipe through dd/tee
        safe_cleaned = shlex.quote(cleaned)
        await _docker_exec_shell(f"printf '%s' {safe_cleaned} > {shlex.quote(config_path)}")
    except Exception as e:
        logger.warning("Failed to clean config file in container: %s", e)

    # Also clean the local host copy
    local_conf = Path(settings.awg_config_path)
    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, local_conf.exists):
        text = await loop.run_in_executor(
            None, local_conf.read_text
        )
        cleaned = _remove_peer_block(text, public_key)
        await loop.run_in_executor(
            None, partial(local_conf.write_text, cleaned)
        )

    logger.info("Removed peer %s from %s", public_key[:8], iface)


def _remove_peer_block(config_text: str, public_key: str) -> str:
    """Remove a [Peer] block matching the given public key from config text."""
    lines = config_text.splitlines(keepends=True)
    result: list[str] = []
    skip = False
    for line in lines:
        stripped = line.strip()
        if stripped.lower() == "[peer]":
            skip = False
            result.append(line)
            continue
        if skip:
            if stripped.lower().startswith("[") and stripped.lower() != "[peer]":
                skip = False
                result.append(line)
            continue
        if f"PublicKey = {public_key}" in line or f"PublicKey={public_key}" in line.replace(" ", ""):
            while result and result[-1].strip().lower() in ("[peer]", ""):
                result.pop()
            skip = True
            continue
        result.append(line)
    return "".join(result)


async def save_client_config_file(name: str, config_text: str) -> Path:
    """Save client .conf to the clients directory.

    Validates name and ensures no path traversal.
    """
    if not _SAFE_NAME_RE.match(name):
        raise ValueError(f"Unsafe client name: {name}")

    clients_dir = Path(settings.awg_clients_dir).resolve()
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(
        None, partial(clients_dir.mkdir, parents=True, exist_ok=True)
    )

    path = (clients_dir / f"{name}.conf").resolve()

    # Path traversal protection: ensure the resolved path stays under clients_dir
    if not str(path).startswith(str(clients_dir)):
        raise ValueError(f"Path traversal detected in name: {name}")

    loop = asyncio.get_running_loop()
    await loop.run_in_executor(
        None, partial(path.write_text, config_text, encoding="utf-8")
    )
    return path


async def delete_client_config_file(name: str) -> bool:
    """Delete client .conf from the clients directory.

    Returns True if the file existed and was deleted, False otherwise.
    """
    if not _SAFE_NAME_RE.match(name):
        logger.warning("Refusing to delete config for unsafe name: %s", name)
        return False

    clients_dir = Path(settings.awg_clients_dir).resolve()
    path = (clients_dir / f"{name}.conf").resolve()

    if not str(path).startswith(str(clients_dir)):
        logger.warning("Path traversal detected in name: %s", name)
        return False

    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, path.exists):
        await loop.run_in_executor(None, path.unlink)
        logger.info("Deleted client config file: %s", path)
        return True
    return False


async def is_container_running() -> bool:
    """Check if the AWG Docker container is running."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", "inspect", "-f", "{{.State.Running}}", settings.awg_container_name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        return stdout.decode().strip().lower() == "true"
    except Exception:
        return False


async def count_active_peers() -> int:
    """Count peers with a recent handshake."""
    try:
        _validate_interface(settings.awg_interface)
        output = await _docker_exec_safe(
            ["awg", "show", settings.awg_interface, "latest-handshakes"]
        )
        return sum(1 for line in output.strip().splitlines() if line.strip())
    except Exception:
        return 0


async def count_free_ips() -> int:
    """Count remaining free IPs in the subnet."""
    try:
        config_text = await read_server_config()
        used = get_used_ips_from_config(config_text)
        net = ipaddress.IPv4Network(settings.awg_subnet, strict=False)
        total_hosts = sum(1 for _ in net.hosts())
        return total_hosts - len(used)
    except Exception:
        return -1
