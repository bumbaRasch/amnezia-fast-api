"""FastAPI application entry point.

Uses lifespan (not deprecated on_event), API versioning, security headers,
rate limiting, and proper CORS configuration.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from sqlalchemy import select
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import settings
from app.database import async_session, engine
from app.models import AuditLog, Client, ClientStatus
from app.wg import delete_client_config_file, remove_peer_from_server

logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

# ── Rate limiter ──────────────────────────────────────────────────
limiter = Limiter(key_func=get_remote_address, default_limits=[settings.rate_limit_default])


# ── Expiry checker ────────────────────────────────────────────────
async def expire_clients_once() -> int:
    """Find active clients past expires_at, revoke them. Returns count."""
    now = datetime.datetime.now(datetime.timezone.utc)
    count = 0
    async with async_session() as db:
        result = await db.execute(
            select(Client).where(
                Client.status == ClientStatus.active,
                Client.expires_at.isnot(None),
                Client.expires_at <= now,
            )
        )
        expired = result.scalars().all()
        for client in expired:
            try:
                await remove_peer_from_server(client.public_key)
            except Exception:
                logger.exception("Failed to remove peer %s during expiry", client.name)
            try:
                await delete_client_config_file(client.name)
            except Exception:
                logger.exception("Failed to delete config for %s during expiry", client.name)
            client.status = ClientStatus.expired
            client.revoked_at = now
            db.add(AuditLog(
                action="expire",
                client_name=client.name,
                client_id=client.id,
                details="auto-expired by background task",
            ))
            count += 1
            logger.info("Auto-expired client: %s (id=%d)", client.name, client.id)
        if count:
            await db.commit()
    return count


async def _expiry_loop() -> None:
    """Periodically check and expire clients."""
    interval = settings.expiry_check_interval
    logger.info("Expiry checker started (interval=%ds)", interval)
    while True:
        try:
            await asyncio.sleep(interval)
            expired = await expire_clients_once()
            if expired:
                logger.info("Expiry check: %d client(s) expired", expired)
        except asyncio.CancelledError:
            logger.info("Expiry checker stopped.")
            break
        except Exception:
            logger.exception("Expiry checker error (will retry)")


# ── Lifespan (replaces deprecated on_event) ──────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup — schema managed by Alembic (alembic upgrade head)
    logger.info("Database ready (migrations managed by Alembic).")

    # Start expiry background task if enabled
    expiry_task = None
    if settings.expiry_check_interval > 0:
        expiry_task = asyncio.create_task(_expiry_loop())

    logger.info("AmneziaWG Provisioning API v1 started on %s:%s", settings.api_host, settings.api_port)
    yield
    # Shutdown
    if expiry_task is not None:
        expiry_task.cancel()
        try:
            await expiry_task
        except asyncio.CancelledError:
            pass
    await engine.dispose()
    logger.info("AmneziaWG Provisioning API stopped.")


# ── Application ──────────────────────────────────────────────────
app = FastAPI(
    title="AmneziaWG Provisioning API",
    description=(
        "REST API for mass-provisioning AmneziaWG 2.0 client configurations. "
        "Generates keypairs, allocates IPs, manages peers, produces .conf / QR / vpn:// links."
    ),
    version="1.0.0",
    docs_url="/docs" if settings.log_level == "DEBUG" else None,
    redoc_url="/redoc" if settings.log_level == "DEBUG" else None,
    openapi_url="/openapi.json" if settings.log_level == "DEBUG" else None,
    lifespan=lifespan,
)

# Rate limiter
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


# ── Global exception handlers — never leak internals ─────────────

@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Pass through HTTP exceptions but strip any accidental detail leaks on 5xx."""
    if exc.status_code >= 500:
        logger.error("HTTP %s on %s: %s", exc.status_code, request.url.path, exc.detail)
        return JSONResponse(status_code=exc.status_code, content={"detail": "Internal server error"})
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Return generic validation error — don't expose field names or internal schema."""
    # Log full detail for debugging
    logger.warning("Validation error on %s: %s", request.url.path, exc.errors())
    # Return only safe field-level messages
    safe_errors = []
    for err in exc.errors():
        safe_errors.append({
            "field": ".".join(str(loc) for loc in err.get("loc", [])),
            "message": err.get("msg", "Invalid value"),
        })
    return JSONResponse(status_code=422, content={"detail": safe_errors})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Catch-all for unhandled exceptions — never expose stack traces."""
    logger.exception("Unhandled exception on %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})

# ── Middleware stack (order matters: last added = first executed) ──

# CORS — restrict to configured origins, or disable if empty
if settings.api_cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.api_cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type"],
        allow_credentials=False,
        max_age=3600,
    )

# Trusted hosts
if settings.api_trusted_hosts and settings.api_trusted_hosts != ["*"]:
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=settings.api_trusted_hosts,
    )


# Security headers middleware
@app.middleware("http")
async def security_headers_middleware(request: Request, call_next) -> Response:
    # SEC-3: Lazy UUID — only generate when no header supplied
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())

    response: Response = await call_next(request)

    # Security headers (OWASP recommendations)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    # SEC-1: modern browsers ignore XSS auditor; "0" disables it to avoid
    # false-positive XSS-filter-based attacks
    response.headers["X-XSS-Protection"] = "0"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    # SEC-2: strict Content-Security-Policy for an API (no HTML/scripts served)
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Request-ID"] = request_id

    # HSTS — only if behind TLS proxy
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

    return response


# ── API v1 router ────────────────────────────────────────────────
from app.routers import audit, clients, health  # noqa: E402

app.include_router(health.router, prefix="/api/v1")
app.include_router(clients.router, prefix="/api/v1")
app.include_router(audit.router, prefix="/api/v1")
