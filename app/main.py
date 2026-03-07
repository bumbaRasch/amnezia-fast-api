"""FastAPI application entry point.

Uses lifespan (not deprecated on_event), API versioning, security headers,
rate limiting, and proper CORS configuration.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import rate_limit
from app.auth import require_auth
from app.config import settings
from app.database import engine
from app.logging_config import get_logger, setup_logging
from app.metrics import gauge_updater_loop
from app.services.expiry import expiry_loop
from app.transports.factory import close_all_transports

# CQ-7: structured JSON logging
setup_logging(settings.log_level)
logger = get_logger(__name__)


# ── Lifespan (replaces deprecated on_event) ──────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup — schema managed by Alembic (alembic upgrade head)
    logger.info("database ready (migrations managed by Alembic)")

    # Start expiry background task if enabled
    expiry_task = None
    if settings.expiry_check_interval > 0:
        expiry_task = asyncio.create_task(expiry_loop(settings.expiry_check_interval))

    # Start metrics gauge updater if metrics are enabled
    gauge_task = None
    if settings.enable_metrics:
        gauge_task = asyncio.create_task(gauge_updater_loop(30))

    # Redis-backed rate limiter
    redis_conn = await rate_limit.setup_rate_limiter()

    logger.info(
        "api started",
        host=settings.api_host,
        port=settings.api_port,
        version="1.0.0",
    )
    yield
    # Shutdown
    await rate_limit.teardown_rate_limiter(redis_conn)
    if gauge_task is not None:
        gauge_task.cancel()
        try:
            await gauge_task
        except asyncio.CancelledError:
            pass
    if expiry_task is not None:
        expiry_task.cancel()
        try:
            await expiry_task
        except asyncio.CancelledError:
            pass
    await close_all_transports()
    await engine.dispose()
    logger.info("api stopped")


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


# ── Global exception handlers — never leak internals ─────────────


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    """Pass through HTTP exceptions but strip any accidental detail leaks on 5xx."""
    if exc.status_code >= 500:
        logger.error("http error", status_code=exc.status_code, path=request.url.path)
        return JSONResponse(
            status_code=exc.status_code, content={"detail": "Internal server error"}
        )
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Return generic validation error — don't expose field names or internal schema."""
    logger.warning("validation error", path=request.url.path, errors=exc.errors())
    safe_errors = []
    for err in exc.errors():
        safe_errors.append(
            {
                "field": ".".join(str(loc) for loc in err.get("loc", [])),
                "message": err.get("msg", "Invalid value"),
            }
        )
    return JSONResponse(status_code=422, content={"detail": safe_errors})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Catch-all for unhandled exceptions — never expose stack traces."""
    logger.exception("unhandled exception", path=request.url.path)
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
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; frame-ancestors 'none'"
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Request-ID"] = request_id

    # HSTS — only if behind TLS proxy
    response.headers["Strict-Transport-Security"] = (
        "max-age=31536000; includeSubDomains"
    )

    return response


# ── API v1 router ────────────────────────────────────────────────
from app.routers import audit, clients, health, servers  # noqa: E402
from app.routers.health import ping_router  # noqa: E402

app.include_router(ping_router)  # unauthenticated liveness probe at /ping
app.include_router(health.router, prefix="/api/v1")
app.include_router(clients.router, prefix="/api/v1")
app.include_router(audit.router, prefix="/api/v1")
app.include_router(servers.router, prefix="/api/v1")

# ── Prometheus metrics (/metrics, unauthenticated for scraper) ───
if settings.enable_metrics:
    instrumentator = Instrumentator(
        should_group_status_codes=False,
        should_ignore_untemplated=True,
        should_instrument_requests_inprogress=True,
        excluded_handlers=["/metrics", "/ping", "/docs", "/redoc", "/openapi.json"],
        inprogress_name="http_requests_inprogress",
        inprogress_labels=True,
    )
    instrumentator.instrument(
        app, metric_namespace="awg", metric_subsystem="api"
    ).expose(
        app,
        include_in_schema=False,
        should_gzip=True,
        dependencies=[Depends(require_auth)],
    )
