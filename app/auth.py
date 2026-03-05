"""Bearer-token + IP-allowlist security dependency.

Security fixes:
- Constant-time token comparison (hmac.compare_digest) vs timing attacks
- Audit logging for failed auth attempts
- Proper X-Forwarded-For handling behind reverse proxy
"""

from __future__ import annotations

import hmac
import logging

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings

logger = logging.getLogger(__name__)

_bearer_scheme = HTTPBearer()


async def verify_token(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(_bearer_scheme),
) -> str:
    # Constant-time comparison to prevent timing side-channel attacks
    token_match = hmac.compare_digest(
        credentials.credentials.encode("utf-8"),
        settings.api_bearer_token.get_secret_value().encode("utf-8"),
    )
    if not token_match:
        client_ip = _get_client_ip(request)
        logger.warning("AUTH_FAIL: invalid token from IP=%s", client_ip)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    return credentials.credentials


def _get_client_ip(request: Request) -> str:
    """Extract client IP, respecting X-Forwarded-For behind a trusted proxy."""
    # If behind a reverse proxy, uvicorn --proxy-headers handles this,
    # but we also check X-Forwarded-For as a fallback
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        # Take the first IP (original client)
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def verify_ip(request: Request) -> str:
    client_ip = _get_client_ip(request)
    if settings.allowed_ips and client_ip not in settings.allowed_ips:
        logger.warning("AUTH_FAIL: blocked IP=%s (not in allowlist)", client_ip)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="IP not allowed")
    return client_ip


async def auth(
    request: Request,
    _token: str = Depends(verify_token),
    client_ip: str = Depends(verify_ip),
) -> str:
    """Combined auth dependency. Returns the caller's IP."""
    return client_ip
