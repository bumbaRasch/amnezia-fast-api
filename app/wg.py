"""WireGuard / AmneziaWG config generation and Docker interaction layer.

Security:
- All values passed to shell are validated against strict regexes
- IP allocation serialised via PostgreSQL advisory lock (multi-worker safe)
- Path traversal protection in save_client_config_file
- No user-controlled strings in shell commands without validation

ARCH-5: Single canonical config source.  If the host path exists, we use it
exclusively.  Otherwise, we operate via Docker exec only.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import shlex
from functools import partial
from pathlib import Path

from app.config import settings
from app.logging_config import get_logger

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
            except (ValueError, ipaddress.AddressValueError):
                continue
    return used


async def read_server_config() -> str:
    """Read the AWG server config.

    ARCH-5: Single canonical source — host path if it exists, else Docker.
    """
    local_path = Path(settings.awg_config_path)
    loop = asyncio.get_running_loop()
    exists = await loop.run_in_executor(None, local_path.exists)
    if exists:
        return await loop.run_in_executor(
            None, partial(local_path.read_text, encoding="utf-8")
        )
    # Fallback: read from Docker container
    _validate_interface(settings.awg_interface)
    return await _docker_exec_safe(
        ["cat", f"/etc/amnezia/amneziawg/{settings.awg_interface}.conf"]
    )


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
            "cannot determine server public key",
            key_file=str(key_file),
            interface=settings.awg_interface,
        )
        raise RuntimeError("Server key unavailable") from None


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

    config = (
        f"[Interface]\n"
        f"PrivateKey = {private_key}\n"
        f"Address = {address}/32\n"
        f"DNS = {dns}\n"
        f"Jc = {settings.awg_jc}\n"
        f"Jmin = {settings.awg_jmin}\n"
        f"Jmax = {settings.awg_jmax}\n"
        f"S1 = {settings.awg_s1}\n"
        f"S2 = {settings.awg_s2}\n"
        f"S3 = {settings.awg_s3}\n"
        f"S4 = {settings.awg_s4}\n"
        f"H1 = {settings.awg_h1}\n"
        f"H2 = {settings.awg_h2}\n"
        f"H3 = {settings.awg_h3}\n"
        f"H4 = {settings.awg_h4}\n"
    )
    # AWG 2.0 CPS: only include I-params if I1 is non-empty
    if settings.awg_i1:
        config += f"I1 = {settings.awg_i1}\n"
        if settings.awg_i2:
            config += f"I2 = {settings.awg_i2}\n"
        if settings.awg_i3:
            config += f"I3 = {settings.awg_i3}\n"
        if settings.awg_i4:
            config += f"I4 = {settings.awg_i4}\n"
        if settings.awg_i5:
            config += f"I5 = {settings.awg_i5}\n"
    config += (
        f"\n"
        f"[Peer]\n"
        f"PublicKey = {server_public_key}\n"
        f"PresharedKey = {preshared_key}\n"
        f"Endpoint = {settings.awg_endpoint}\n"
        f"AllowedIPs = {allowed_ips}\n"
        f"PersistentKeepalive = 25\n"
    )
    return config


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
        logger.error(
            "docker exec failed", returncode=proc.returncode, stderr=stderr.decode()
        )
        raise RuntimeError("Server configuration command failed")
    return stdout.decode()


async def _docker_exec_shell(command: str) -> str:
    """Execute a shell command inside the AWG container.

    WARNING: Only use with fully-validated/safe strings.
    """
    proc = await asyncio.create_subprocess_exec(
        "docker",
        "exec",
        settings.awg_container_name,
        "sh",
        "-c",
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        logger.error(
            "docker exec shell failed",
            returncode=proc.returncode,
            stderr=stderr.decode(),
        )
        raise RuntimeError("Server configuration command failed")
    return stdout.decode()


async def add_peer_to_server(public_key: str, preshared_key: str, vpn_ip: str) -> None:
    """Add a peer to the running AWG interface and persist to config file.

    ARCH-4: Wrapped in try/finally for PSK cleanup. Desync between runtime
    and config is logged as WARNING for operator action.
    ARCH-5: Single canonical config source — writes to host OR container, not both.
    """
    # Validate all inputs strictly
    _validate_base64_key(public_key, "public_key")
    _validate_base64_key(preshared_key, "preshared_key")
    _validate_ipv4(vpn_ip, "vpn_ip")
    _validate_interface(settings.awg_interface)

    iface = settings.awg_interface
    safe_ip_tag = vpn_ip.replace(".", "_")

    psk_file = f"/tmp/_psk_{safe_ip_tag}"
    # SEC-5: Write PSK via stdin pipe — no shell invocation needed
    proc = await asyncio.create_subprocess_exec(
        "docker",
        "exec",
        "-i",
        settings.awg_container_name,
        "tee",
        psk_file,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate(input=preshared_key.encode())
    if proc.returncode != 0:
        logger.error("failed to write PSK file", stderr=stderr.decode())
        raise RuntimeError("Failed to write PSK to container")

    try:
        # Add peer using exec form (no shell needed for wg set)
        await _docker_exec_safe(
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
        await _docker_exec_safe(["rm", "-f", psk_file])

    # Persist: append [Peer] block to the config file
    peer_block = (
        f"\n[Peer]\n"
        f"PublicKey = {public_key}\n"
        f"PresharedKey = {preshared_key}\n"
        f"AllowedIPs = {vpn_ip}/32\n"
    )

    # ARCH-5: single canonical source — host file if it exists, else container
    local_conf = Path(settings.awg_config_path)
    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, local_conf.exists):
        try:
            await loop.run_in_executor(
                None, partial(_append_text, local_conf, peer_block)
            )
        except Exception:
            logger.warning(
                "failed to persist peer to host config — runtime/config desync possible",
                public_key=public_key[:8],
                config_path=str(local_conf),
            )
            raise
    else:
        # No host file — write to container config only
        config_path = f"/etc/amnezia/amneziawg/{iface}.conf"
        safe_block = shlex.quote(peer_block)
        try:
            await _docker_exec_shell(
                f"printf '%s' {safe_block} >> {shlex.quote(config_path)}"
            )
        except Exception:
            logger.warning(
                "peer added to runtime but failed to persist to container config",
                public_key=public_key[:8],
            )
            raise

    logger.info("peer added", public_key=public_key[:8], vpn_ip=vpn_ip, interface=iface)


def _append_text(path: Path, text: str) -> None:
    """Synchronous helper for appending text to a file (used via run_in_executor)."""
    with open(path, "a") as f:
        f.write(text)


async def remove_peer_from_server(public_key: str) -> None:
    """Remove a peer from the running AWG interface and from the config file.

    ARCH-5: Single canonical config source — host OR container, not both.
    """
    _validate_base64_key(public_key, "public_key")
    _validate_interface(settings.awg_interface)

    iface = settings.awg_interface

    # Remove from running interface (exec form, no shell)
    await _docker_exec_safe(["awg", "set", iface, "peer", public_key, "remove"])

    # ARCH-5: single canonical source
    local_conf = Path(settings.awg_config_path)
    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, local_conf.exists):
        text = await loop.run_in_executor(None, local_conf.read_text)
        cleaned = _remove_peer_block(text, public_key)
        await loop.run_in_executor(None, partial(local_conf.write_text, cleaned))
    else:
        # Fallback: clean config inside container
        config_path = f"/etc/amnezia/amneziawg/{iface}.conf"
        try:
            full_conf = await _docker_exec_safe(["cat", config_path])
            cleaned = _remove_peer_block(full_conf, public_key)
            safe_cleaned = shlex.quote(cleaned)
            await _docker_exec_shell(
                f"printf '%s' {safe_cleaned} > {shlex.quote(config_path)}"
            )
        except Exception:
            logger.warning(
                "failed to clean config file in container",
                public_key=public_key[:8],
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

    await loop.run_in_executor(
        None, partial(path.write_text, config_text, encoding="utf-8")
    )
    return path


async def delete_client_config_file(name: str) -> bool:
    """Delete client .conf from the clients directory.

    Returns True if the file existed and was deleted, False otherwise.
    """
    if not _SAFE_NAME_RE.match(name):
        logger.warning("refusing to delete config for unsafe name", name=name)
        return False

    clients_dir = Path(settings.awg_clients_dir).resolve()
    path = (clients_dir / f"{name}.conf").resolve()

    if not str(path).startswith(str(clients_dir)):
        logger.warning("path traversal detected in name", name=name)
        return False

    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, path.exists):
        await loop.run_in_executor(None, path.unlink)
        logger.info("deleted client config file", path=str(path))
        return True
    return False


async def is_container_running() -> bool:
    """Check if the AWG Docker container is running."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "inspect",
            "-f",
            "{{.State.Running}}",
            settings.awg_container_name,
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
    """Count remaining free IPs in the subnet using DB as source of truth.

    Matches _allocate_ip_from_db() — both use the database, not config file parsing.
    """
    try:
        from app.database import async_session
        from app.models import Client, ClientStatus

        async with async_session() as db:
            from sqlalchemy import func, select

            count = (
                await db.execute(
                    select(func.count(Client.id)).where(
                        Client.status == ClientStatus.active.value
                    )
                )
            ).scalar_one()

        net = ipaddress.IPv4Network(settings.awg_subnet, strict=False)
        # Total usable: all hosts minus network, broadcast, and gateway (.1)
        total_usable = net.num_addresses - 3  # -network -broadcast -gateway
        return max(total_usable - count, 0)
    except Exception:
        return -1
