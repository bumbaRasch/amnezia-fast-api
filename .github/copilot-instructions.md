# Copilot Instructions — AmneziaWG Provisioning API

## Architecture

REST API (FastAPI) for mass-provisioning AmneziaWG 2.0 VPN client configs. Interacts with an `amnezia-awg` Docker container via `docker exec`.

**Zero Knowledge design**: private keys, PSKs, and config text are generated in memory, returned once on `POST /issue`, then discarded. **Never** stored in DB. GET endpoints return only metadata. This is the core security invariant — do not break it.

```
FastAPI (:8000) → docker exec → amnezia-awg container (UDP :443)
         ↓
   PostgreSQL (async via asyncpg)
         ↓
   Redis (rate limiting via fastapi-limiter + Lua scripts)
         ↓
   /opt/amnezia/awg/{awg0.conf, clients/*.conf}
```

## Key modules

| Module | Responsibility |
|---|---|
| `app/routers/clients.py` | Issue, revoke, list, batch-issue endpoints. Contains `_allocate_ip_from_db()` and `_issue_one()` |
| `app/routers/health.py` | Health-check endpoint: API + DB connectivity + AWG container status |
| `app/routers/audit.py` | Paginated audit log endpoint |
| `app/wg.py` | WireGuard config generation, Docker interaction, peer add/remove, file I/O. All shell calls use exec form or `shlex.quote` |
| `app/crypto.py` | Pure-Python X25519 keypair + PSK generation (no `wg` binary needed) |
| `app/services/expiry.py` | Background task: auto-expire clients past `expires_at` |
| `app/auth.py` | Bearer token (timing-safe `hmac.compare_digest`) + IP allowlist |
| `app/logging_config.py` | structlog + `ProcessorFormatter` for unified JSON logging (structlog + foreign stdlib) |
| `app/schemas.py` | Pydantic v2 models. Uses `ConfigDict(from_attributes=True)` for ORM mapping |
| `app/models.py` | SQLAlchemy 2.0 async ORM. `Client` + `AuditLog`. Status is `String(16)` + CHECK constraint (not PG ENUM) |
| `app/config.py` | pydantic-settings `Settings` class. All env vars, validators, computed fields |
| `app/metrics.py` | Custom Prometheus business metrics: 4 counters + 8 gauges (incl. staleness timestamp, DB pool) + background refresh loop. HTTP metrics use `awg_api_` namespace prefix |
| `app/qr.py` | QR code SVG generation for client configs |
| `app/vpn_link.py` | `vpn://` deep-link encoding/decoding for mobile apps |
| `app/rate_limit.py` | Redis-backed rate limiting: `setup_rate_limiter()`, `teardown_rate_limiter()`, `require_issue_limit`, `require_batch_limit` dependencies |
| `scripts/` | `generate-awg-params.py` (obfuscation tuning), `preflight-check.sh` (pre-deploy validation) |

## Conventions & patterns

- **Python 3.14**, type hints use `X | None` (not `Optional[X]`), `list[T]` (not `typing.List`)
- **Async everywhere**: `asyncio.get_running_loop().run_in_executor(None, ...)` for sync file I/O in async functions
- **ORM field naming**: `wg_allowed_ips` (WireGuard routing) vs `auth_ip_allowlist` (API auth) — deliberately distinct to avoid confusion
- **Status comparisons**: always use `ClientStatus.active.value` (string), not `ClientStatus.active` (enum), because DB column is `String(16)`
- **IP allocation**: from DB (`SELECT vpn_ip FROM clients WHERE status='active'`), serialized via `pg_advisory_xact_lock`. Gateway IP (.1) is explicitly skipped
- **Single canonical config source**: host file if exists, else Docker exec — never dual-write
- **Idempotency**: `_issue_one()` returns `None` for duplicate `request_id`; caller returns `JSONResponse(200, headers={"X-Idempotent": "true"})`
- **Pydantic ORM mapping**: use `Model.model_validate(orm_obj, from_attributes=True)` — not manual field-by-field construction
- **Logging**: `from app.logging_config import get_logger; logger = get_logger(__name__)` — structlog with keyword args (`logger.info("msg", key=val)`)

## Testing

```bash
python -m pytest tests/ -v --tb=short    # 79 tests (non-Docker), ~2.3s
```

- **In-memory SQLite** (`sqlite+aiosqlite://`) via `conftest.py` — no Docker/PG needed for tests
- **In-memory fakeredis** — `redis.asyncio.from_url` patched to return `fakeredis.FakeAsyncRedis()` before app import
- **All Docker/filesystem calls are mocked** via `mock_wg` fixture in `conftest.py` (patches `app.routers.clients.*`)
- IP allocator mock: `_sequential_ips()` returns `10.8.1.3`, `.4`, `.5`... — patch target is `app.routers.clients._allocate_ip_from_db`
- Expiry tests: patch `app.services.expiry.async_session` with test session, and `app.services.expiry.remove_peer_from_server` / `delete_client_config_file`
- Auth token for tests: `os.environ["API_BEARER_TOKEN"]` set in `conftest.py` before app import
- Env var name: `AUTH_IP_ALLOWLIST_CSV` (not ~~ALLOWED_IPS_CSV~~)

## Database & migrations

- **Alembic** with async PG driver. Migrations in `alembic/versions/`
- Run: `alembic upgrade head` (applied automatically via deploy, not at app startup)
- Status column: `String(16)` + `CHECK` constraint — easier to extend than PG ENUM
- Naming convention enforced via `MetaData(naming_convention={...})` in `database.py`

## What NOT to do

- **Never store** private keys, PSKs, or config_text in the database
- **Never use** `ClientStatus.active` in SQL WHERE — use `.value` (`"active"`)
- **Never dual-write** config to both host file and container — pick one canonical source
- **Never use** `HTTPException` for success responses — use `JSONResponse`
- **Never use** `logging.getLogger` — use `get_logger()` from `app.logging_config`
- **Never import** `prometheus_client` directly in routers — use symbols from `app.metrics`
- **Never use** `slowapi` — replaced by fastapi-limiter + Redis (slowapi uses deprecated `asyncio.iscoroutinefunction`)
