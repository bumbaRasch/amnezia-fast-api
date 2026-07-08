<div align="center">

# amnezia-fast-api

[![Python](https://img.shields.io/badge/Python-3.14-3776AB?style=flat&logo=python&logoColor=white)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?style=flat&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-336791?style=flat&logo=postgresql&logoColor=white)](https://postgresql.org)
[![Redis](https://img.shields.io/badge/Redis-rate%20limiting-DC382D?style=flat&logo=redis&logoColor=white)](https://redis.io)
[![CI](https://img.shields.io/badge/CI-GitHub%20Actions-2088FF?style=flat&logo=githubactions&logoColor=white)](https://github.com/bumbaRasch/amnezia-fast-api/actions)
[![Ruff](https://img.shields.io/badge/linter-Ruff-FCC21B?style=flat)](https://docs.astral.sh/ruff/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Production REST API for bulk provisioning of AmneziaWG 2.0 VPN client configurations across multiple servers.**

</div>

---

## What is this?

A backend service that automates the full lifecycle of AmneziaWG VPN client management — from key generation to peer revocation — via a secure, authenticated REST API. Built as the provisioning backend for a Telegram-based VPN subscription service.

Handles up to 100 client configs per request, multi-server deployments with automatic load balancing, idempotent operations, and background expiry — all without ever persisting private keys to the database.

## Architecture

```
amnezia-fast-api/
├── app/
│   ├── main.py              # FastAPI app, lifespan, middleware stack, metrics
│   ├── config.py            # Pydantic Settings — validates all AWG params at startup
│   ├── auth.py              # Bearer token (hmac.compare_digest) + IP allowlist
│   ├── crypto.py            # X25519 keypair + PSK generation
│   ├── wg.py                # Config builder, shell-safe validation regexes
│   ├── qr.py                # QR code SVG generation from .conf text
│   ├── vpn_link.py          # vpn:// deep link encoder for AmneziaVPN
│   ├── rate_limit.py        # Redis sliding-window rate limiter (fastapi-limiter)
│   ├── metrics.py           # Prometheus gauges: active clients, free IPs, server health
│   ├── models.py            # SQLAlchemy async ORM: Client, Server, AuditLog
│   ├── schemas.py           # Pydantic v2 request/response models
│   ├── database.py          # Async engine + session factory
│   ├── logging_config.py    # Structured JSON logging (structlog)
│   ├── routers/
│   │   ├── clients.py       # Issue, batch-issue, revoke, list, get
│   │   ├── servers.py       # Server CRUD, health check, peer sync
│   │   ├── audit.py         # Paginated audit log
│   │   └── health.py        # /ping (unauthenticated) + /api/v1/health
│   ├── transports/
│   │   ├── base.py          # ServerTransport Protocol + ServerParams value object
│   │   ├── docker.py        # DockerLocalTransport — local Docker socket
│   │   ├── ssh.py           # SSHDockerTransport — remote via asyncssh
│   │   └── factory.py       # Transport factory with per-server cache
│   └── services/
│       └── expiry.py        # Background loop: auto-revoke expired clients
├── alembic/                 # Database migrations (6 versions)
├── tests/                   # 13 test modules, ~4 400 lines
├── scripts/
│   ├── generate-awg-params.py   # Generate obfuscation params for a new server
│   └── preflight-check.sh       # Pre-deploy environment validation
├── .github/workflows/ci.yml     # 4-job CI pipeline
├── docker-compose.yml
└── Dockerfile
```

### Transport abstraction

Two pluggable strategies implement the same `ServerTransport` Protocol:

| Transport | Use case | Mechanism |
|-----------|----------|-----------|
| `DockerLocalTransport` | API on the same host as AWG | `docker exec` via local socket |
| `SSHDockerTransport` | API on a separate host | `asyncssh` → `docker exec` on remote |

The factory caches transport instances by `server_id` and switches automatically based on whether `ssh_host` is set on the Server model. Adding a new server requires no code changes.

### Server selection (multi-server)

When issuing a client, the API picks the target server automatically:

1. **Explicit override** — admin can specify `server_id` in the request
2. **Sticky user** — reuse the server where the user's existing active clients live
3. **Least-loaded** — pick the server with the lowest `active_clients / capacity` ratio (PostgreSQL `SKIP LOCKED` prevents race conditions under concurrent load)

### Zero-knowledge key handling

Private keys and PSKs are generated in memory, returned in the `POST /issue` response, and immediately discarded. The database stores only public keys and metadata — a database breach cannot expose client private keys.

```
POST /issue → [generate keypair in memory] → [add peer to AWG server] → [save .conf to disk]
           → [store public_key + metadata to DB — NO private_key, NO psk]
           → [return config_text + qr_svg + vpn_link in response — one time only]
```

### IP allocation

IP addresses are allocated from the server's configured subnet with `pg_advisory_xact_lock` — a per-server PostgreSQL advisory lock that serialises allocation across multiple API workers without table-level locking. The lock is released automatically on transaction commit/rollback.

For batch requests, IPs are tracked in an in-memory set (`extra_used`) across the batch loop to prevent duplicate allocation within the same request before the commit.

## API

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| `GET` | `/ping` | — | Unauthenticated liveness probe |
| `GET` | `/api/v1/health` | Bearer | Database + Redis connectivity check |
| `POST` | `/api/v1/clients/issue` | Bearer + IP | Issue one client config |
| `POST` | `/api/v1/clients/batch-issue` | Bearer + IP | Issue up to 100 configs |
| `POST` | `/api/v1/clients/{id}/revoke` | Bearer + IP | Revoke a client |
| `GET` | `/api/v1/clients` | Bearer + IP | List clients (paginated, filterable) |
| `GET` | `/api/v1/clients/{id}` | Bearer + IP | Get client metadata (no secrets) |
| `GET` | `/api/v1/servers` | Bearer + IP | List servers |
| `POST` | `/api/v1/servers` | Bearer + IP | Register a new AWG server |
| `PATCH` | `/api/v1/servers/{id}` | Bearer + IP | Update server config |
| `DELETE` | `/api/v1/servers/{id}` | Bearer + IP | Soft-delete server |
| `POST` | `/api/v1/servers/{id}/sync` | Bearer + IP | Fetch public key + peer count |
| `GET` | `/api/v1/servers/{id}/health` | Bearer + IP | Check server reachability |
| `GET` | `/api/v1/audit` | Bearer + IP | Paginated audit log |
| `GET` | `/metrics` | Bearer | Prometheus metrics |

Interactive docs available at `/docs` when `LOG_LEVEL=DEBUG`.

## Security model

| Concern | Implementation |
|---------|---------------|
| Authentication | Bearer token, `hmac.compare_digest` (constant-time, no timing oracle) |
| Token validation | Startup rejects `"change-me"` or tokens shorter than 32 chars |
| IP allowlist | `AUTH_IP_ALLOWLIST_CSV` — empty = all allowed, non-empty = strict |
| Rate limiting | Redis sliding window per IP: 10/min for issue, 3/min for batch |
| Config injection | All shell-passed values validated against strict regexes before use |
| Path traversal | `save_client_config_file` validates client name against `_SAFE_NAME_RE` |
| Secret exposure | 5xx responses return generic `"Internal server error"` — no stack traces |
| Security headers | `X-Content-Type-Options`, `X-Frame-Options`, `CSP: default-src 'none'`, `HSTS`, `Cache-Control: no-store` |
| CORS | Disabled by default; opt-in via `API_CORS_ORIGINS_CSV` |
| Docs endpoint | Hidden in production (`LOG_LEVEL=INFO`) — `/docs` only in `DEBUG` mode |

## AmneziaWG obfuscation parameters

AmneziaWG 2.0 extends WireGuard with traffic obfuscation parameters that make VPN traffic look like random noise to DPI systems (used for bypassing censorship in Russia, Iran, China, etc.).

The API validates all parameters at startup using Pydantic `field_validator`:

| Param | Kernel constraint | Purpose |
|-------|------------------|---------|
| `Jc` | 1–128 | Junk packet count |
| `Jmin` / `Jmax` | 0–1279 / 1–1280, `Jmax > Jmin` | Junk packet size range |
| `S1` / `S2` | 0–1132 / 0–1188, `S1+56 ≠ S2` | Init/response message padding |
| `H1`–`H4` | 5–4294967295, unique | Protocol header obfuscation values |
| `I1`–`I5` | No `\n`, `\r`, `[` | Custom Protocol Signature (QUIC mimicry) |

A cross-param validator catches `S1 + 56 == S2` (init/response size collision) before the server starts.

## CI pipeline

Four jobs on every push to `main` and every pull request:

```
test              — pytest (SQLite in-memory), coverage ≥ 75%
test-migrations   — alembic upgrade/downgrade/re-upgrade + drift check (real PostgreSQL 16)
lint              — ruff check + ruff format (Python 3.14 target)
docker            — build + push to GHCR (runs only on push to main, after all tests pass)
```

## Quick start

```bash
git clone https://github.com/bumbaRasch/amnezia-fast-api
cd amnezia-fast-api

cp .env.example .env
# Required: set API_BEARER_TOKEN, DATABASE_URL, PG_PASSWORD
# Optional: configure AWG obfuscation params for your server

docker compose up -d
```

API at `http://localhost:8000`. Health check: `GET /ping`.

## Running tests

```bash
pip install -r requirements.txt pytest pytest-asyncio pytest-cov

# Fast suite (SQLite, no Docker required)
API_BEARER_TOKEN=test-token-longer-than-32-chars \
DATABASE_URL=sqlite+aiosqlite:// \
pytest tests/ -v --ignore=tests/test_alembic_migrations.py

# Full suite including migration tests (requires PostgreSQL)
DATABASE_URL=postgresql+asyncpg://... pytest tests/ -v
```

## Key design decisions

**Async throughout** — `asyncpg` driver, SQLAlchemy async sessions, `asyncssh` for SSH transport. No blocking I/O on the event loop.

**Protocol-based transport** — `ServerTransport` is a `typing.Protocol` (`runtime_checkable`), not an ABC. This means any object with the right methods is a valid transport — easy to mock in tests without inheritance.

**Idempotency via `request_id`** — clients supply a `request_id`; if the same ID appears twice, the second call returns `200 X-Idempotent: true` instead of creating a duplicate. Safe to retry on network failure.

**Pydantic Settings for AWG params** — all 20+ obfuscation parameters are validated at startup with explicit error messages. The app refuses to start with invalid params rather than silently producing broken configs.

**Alembic for schema management** — `alembic check` in CI catches model/migration drift before it reaches production. CI runs full up/down/up cycle against a real PostgreSQL instance.

**Structured JSON logging** — structlog with key=value pairs throughout. No f-strings in log calls; log output is machine-parseable.
