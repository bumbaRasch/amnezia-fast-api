# Copilot Instructions — AmneziaWG Provisioning API

## Architecture

REST API (FastAPI) for mass-provisioning AmneziaWG 2.0 VPN client configs. Communicates with AWG servers via a **Transport Layer** (Strategy pattern): `DockerLocalTransport` for co-located containers, `SSHDockerTransport` for remote servers over asyncssh.

**Zero Knowledge design**: private keys, PSKs, and config text are generated in memory, returned once on `POST /issue`, then discarded. **Never** stored in DB. GET endpoints return only metadata (`ClientReadResponse`). This is the core security invariant — do not break it. Two separate Pydantic response schemas enforce this: `ClientIssueResponse` (with secrets) vs `ClientReadResponse` (metadata only).

```
FastAPI (:8000) → Transport Layer → AWG server(s)
         │          ├─ DockerLocalTransport (subprocess → local container)
         │          └─ SSHDockerTransport   (asyncssh → remote container)
         ↓
   PostgreSQL (async via asyncpg)
         ↓
   Redis (rate limiting via fastapi-limiter + Lua scripts)
         ↓
   /opt/amnezia/awg/{awg0.conf, clients/*.conf}
```

## Key modules (with gotchas)

| Module | What you need to know |
|---|---|
| `app/routers/clients.py` | Core CRUD. `_issue_one()` returns `None` on idempotent hit — caller must return `JSONResponse(200)`, not `HTTPException`. `_allocate_ip_from_db()` uses `pg_advisory_xact_lock` |
| `app/wg.py` | Transport-aware provisioning functions. All public functions accept kw-only `transport: ServerTransport | None = None` and `params: ServerParams | None = None` (backward compat via None defaults). Two Docker exec modes: `_docker_exec_safe(args)` (exec form, **preferred**) and `_docker_exec_shell(cmd)` (validated strings only). All inputs pass strict regexes before any shell call |
| `app/transports/` | Strategy pattern: `ServerTransport` Protocol → `DockerLocalTransport` (local) / `SSHDockerTransport` (remote via asyncssh). `ServerParams` frozen dataclass (25 fields, `from_settings()` / `from_orm()` classmethods). `get_transport()` caches by server id. Lifecycle: `close_all_transports()` in lifespan shutdown |
| `app/auth.py` | Exports `AuthIP = Annotated[str, Depends(require_auth)]`. Token compared via `hmac.compare_digest` — never `==` |
| `app/database.py` | Exports `DB = Annotated[AsyncSession, Depends(get_db)]`. Auto-detects SQLite vs PG. Session **never auto-commits** — caller must `await db.commit()` |
| `app/models.py` | Status is `String(16)` + CHECK — **not** PG ENUM. Partial unique indexes on `name`/`vpn_ip` scoped to `status='active'` (allows reissue after revoke). `Server` model with `ServerStatus` enum (active/maintenance/decommissioned), 30+ columns. `server_id` nullable FK on `Client` and `AuditLog` |
| `app/schemas.py` | Two response schemas per entity: `ClientIssueResponse` (secrets) vs `ClientReadResponse` (metadata). Enforces zero-knowledge at schema level |
| `app/config.py` | pydantic-settings with AWG 2.0 validators (see below). CSV fields stored as `str`, exposed as `list[str]` via `@computed_field` |
| `app/metrics.py` | Business metrics: `vpn_` prefix. HTTP metrics: `awg_api_` namespace. **Import symbols from here, never `prometheus_client` directly** |
| `app/rate_limit.py` | `fastapi-limiter` + `pyrate_limiter` + Redis Lua scripts. **Not `slowapi`** (deprecated `asyncio.iscoroutinefunction` on Python 3.14) |
| `scripts/` | `generate-awg-params.py` (`--cps` for QUIC mimicry, `--no-ranges` for AWG 1.x), `preflight-check.sh` (pre-deploy validation) |

## AWG 2.0 obfuscation params

Settings in `app/config.py` with validators aligned to kernel UAPI (`amneziawg-linux-kernel-module`):

| Param | Type | Validator limits | Notes |
|---|---|---|---|
| `AWG_JC` | int | 1–128 | Junk packet count |
| `AWG_JMIN` | int | 0–1279 | Min junk packet size |
| `AWG_JMAX` | int | 1–1280, must be > Jmin | Max junk packet size (cross-field check) |
| `AWG_S1` | int | 0–1132 | Init message padding |
| `AWG_S2` | int | 0–1188, S1+56 ≠ S2 | Response message padding (cross-field collision check) |
| `AWG_S3` | int | (no explicit max) | Cookie message padding |
| `AWG_S4` | int | ≥ 0 | Transport message padding |
| `AWG_H1`–`H4` | str | 5–4294967295, decimal or `0x` hex | Header magic values. Range format `"lo-hi"` supported. Values 1–4 are original WG message types (zero obfuscation) — rejected |
| `AWG_I1`–`I5` | str | No newlines or `[` (injection protection) | CPS Custom Protocol Signature. **Client-side only** — do NOT put in server `awg0.conf`. Entire I-chain skipped if I1 is empty |

Cross-field model validators in `_check_awg_cross_params`: S1+56≠S2 (packet size collision) and Jmax>Jmin.

## Gotchas (will break things if ignored)

- **Status comparisons**: always `ClientStatus.active.value` (string `"active"`), **never** `ClientStatus.active` (enum) — DB column is `String(16)`, not PG ENUM
- **ORM field naming**: `wg_allowed_ips` (WireGuard routing) ≠ `auth_ip_allowlist` (API auth) — deliberately distinct. `deactivated_at` covers both revoke and auto-expire
- **Idempotent success**: `_issue_one()` returns `None` for duplicate `request_id` → caller returns `JSONResponse(200, headers={"X-Idempotent": "true"})`. **Not** `HTTPException`
- **Pydantic ORM mapping**: always `Model.model_validate(orm_obj, from_attributes=True)` — never manual field-by-field construction
- **Logging**: `from app.logging_config import get_logger; logger = get_logger(__name__)` with keyword args (`logger.info("msg", key=val)`) — **never** `logging.getLogger`
- **Client IP**: always `request.client.host` — **never** parse `X-Forwarded-For` manually (uvicorn `--proxy-headers` handles it)
- **Single config source**: host file if exists, else Docker exec — never dual-write
- **I1–I5 CPS params**: client-side only — **never** put in server `awg0.conf`

## Testing

```bash
python -m pytest tests/ -v --tb=short    # 97 tests (non-Docker), ~4s
python -m pytest tests/test_alembic_migrations.py -m docker -v  # 3 Docker/PG tests
```

- **In-memory SQLite** (`sqlite+aiosqlite://`) via `conftest.py` — no Docker/PG needed for tests
- **In-memory fakeredis** — `redis.asyncio.from_url` patched to return `fakeredis.FakeAsyncRedis()` before app import
- **Env vars set BEFORE any app import** in `conftest.py` — critical because pydantic-settings validates `SecretStr` at import time
- **All Docker/filesystem calls are mocked** via `mock_wg` fixture in `conftest.py` — patches `app.routers.clients.*` (the import location, NOT `app.wg.*` the definition location)
- IP allocator mock: `_sequential_ips()` returns `10.8.1.3`, `.4`, `.5`... — patch target is `app.routers.clients._allocate_ip_from_db`
- Expiry tests: patch `app.services.expiry.async_session` with test session, and `app.services.expiry.remove_peer_from_server` / `delete_client_config_file`
- Auth token for tests: `os.environ["API_BEARER_TOKEN"]` set in `conftest.py` before app import
- Env var name: `AUTH_IP_ALLOWLIST_CSV` (not ~~ALLOWED_IPS_CSV~~)
- 3 Docker-dependent Alembic tests are filtered by `addopts = "-m 'not docker'"` in `pyproject.toml`

## Database & migrations

- **Alembic** with async PG driver. Migrations in `alembic/versions/`
- Run: `alembic upgrade head` (applied automatically via deploy, not at app startup)
- Status column: `String(16)` + `CHECK` constraint — easier to extend than PG ENUM
- Naming convention enforced via `MetaData(naming_convention={...})` in `database.py`
- Session does not auto-commit — callers must explicitly `await db.commit()`
- `expire_on_commit=False` everywhere to allow reading ORM attributes after commit

## Cross-file dependency map

| When editing… | Must also update… |
|---|---|
| `app/models.py` (add column) | `app/schemas.py`, new Alembic migration, tests |
| `app/schemas.py` (rename field) | `app/routers/clients.py` (response construction), `app/models.py` (ORM attr) |
| `app/wg.py` (new function) | `app/routers/clients.py` (import), `tests/conftest.py` (`_wg_mocks` dict) |
| `app/config.py` (new setting) | `.env`, `tests/conftest.py` (env override), `docker-compose.yml` |
| `app/auth.py` | `tests/conftest.py` env vars (`API_BEARER_TOKEN`, `AUTH_IP_ALLOWLIST_CSV`) |
| `app/metrics.py` (new counter) | Router or service where incremented, tests to verify |
| `app/transports/` (new transport) | `app/wg.py` (import), `app/main.py` (shutdown), `tests/conftest.py` (mock factory if needed) |

## What NOT to do

- **Never store** private keys, PSKs, or config_text in the database — core zero-knowledge invariant
- **Never import** `prometheus_client` directly in routers — use symbols from `app.metrics`
- **Never use** `slowapi` — replaced by `fastapi-limiter` + Redis
