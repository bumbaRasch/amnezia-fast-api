"""Bearer-token + IP-allowlist security dependency.

- Constant-time token comparison (hmac.compare_digest) vs timing attacks
- Audit logging for failed auth attempts
- Client IP from request.client.host (set by uvicorn --proxy-headers)
"""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings
from app.logging_config import get_logger

logger = get_logger(__name__)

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
        logger.warning("auth failure: invalid token", client_ip=client_ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token"
        )
    return credentials.credentials


def _get_client_ip(request: Request) -> str:
    """Return the caller's IP address.

    SEC-4: Do NOT parse X-Forwarded-For manually — that is the job of
    uvicorn's ``--proxy-headers`` flag.  When ``--proxy-headers`` is
    enabled, ``request.client.host`` already contains the *real* client
    IP extracted from the trusted proxy header.  Parsing the header
    ourselves would let an attacker spoof their IP by injecting a fake
    X-Forwarded-For value.
    """
    return request.client.host if request.client else "unknown"


async def verify_ip(request: Request) -> str:
    """CQ-3: Check against auth_ip_allowlist (renamed from allowed_ips)."""
    client_ip = _get_client_ip(request)
    if settings.auth_ip_allowlist and client_ip not in settings.auth_ip_allowlist:
        logger.warning("auth failure: blocked IP", client_ip=client_ip)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="IP not allowed"
        )
    return client_ip


async def require_auth(
    request: Request,
    _token: str = Depends(verify_token),
    client_ip: str = Depends(verify_ip),
) -> str:
    """Combined auth dependency. Returns the caller's IP.

    CQ-2: Renamed from ``auth`` to avoid name collision with the module.
    """
    return client_ip


# ── Annotated DI types (modern FastAPI pattern) ──────────────────

AuthIP = Annotated[str, Depends(require_auth)]
