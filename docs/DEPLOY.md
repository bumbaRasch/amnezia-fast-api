# Deployment Guide — AmneziaWG Provisioning API

## Prerequisites

- Docker Engine ≥ 24 with Compose V2
- Running `amnezia-awg2` container (UDP :443)
- Domain/IP for the API endpoint
- Secrets: strong `API_BEARER_TOKEN` (≥ 32 chars) and `PG_PASSWORD`

## 1. Quick Start

```bash
# Clone & configure
git clone <repo> && cd amnezia-fast-api
cp .env.example .env
# Edit .env — set API_BEARER_TOKEN, PG_PASSWORD, AWG_ENDPOINT

# Launch
docker compose up -d

# Verify
curl -s http://localhost:8000/api/v1/health | python -m json.tool
```

## 2. Environment Variables

### Required

| Variable | Example | Description |
|---|---|---|
| `API_BEARER_TOKEN` | `$(openssl rand -hex 32)` | Auth token for all API calls, ≥ 32 chars |
| `PG_PASSWORD` | `$(openssl rand -hex 16)` | PostgreSQL password |

### Key Optional

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://amnezia_api:changeme@localhost:5432/amnezia` | Override for external DB |
| `AWG_ENDPOINT` | `vpn.example.com:443` | Public WG endpoint |
| `AWG_SUBNET` | `10.8.1.0/24` | VPN subnet |
| `AWG_CONTAINER_NAME` | `amnezia-awg2` | Docker container name |
| `API_HOST` | `127.0.0.1` | Bind address |
| `API_PORT` | `8000` | Bind port |
| `AUTH_IP_ALLOWLIST_CSV` | _(empty = all)_ | Restrict API access by IP |
| `LOG_LEVEL` | `INFO` | `DEBUG` enables /docs |
| `EXPIRY_CHECK_INTERVAL` | `300` | Auto-expire check (seconds, 0 = off) |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis URL for rate limiting |
| `RATE_LIMIT_ISSUE_TIMES` | `10` | Max issue requests per window |
| `RATE_LIMIT_ISSUE_WINDOW` | `60` | Window in seconds |
| `RATE_LIMIT_BATCH_TIMES` | `3` | Batch requests per window |
| `RATE_LIMIT_BATCH_WINDOW` | `60` | Batch window in seconds |
| `RATE_LIMIT_DEFAULT_TIMES` | `60` | Default requests per window |
| `RATE_LIMIT_DEFAULT_WINDOW` | `60` | Default window in seconds |
| `MAX_CLIENTS_PER_USER` | `5` | Max active clients per user_id (0 = unlimited) |
| `ENABLE_METRICS` | `true` | Prometheus /metrics endpoint |
| `DB_POOL_SIZE` | `5` | Connection pool size |
| `DB_MAX_OVERFLOW` | `10` | Extra connections under load |
| `DOCKER_GID` | `999` | Docker socket GID |
| `FORWARDED_ALLOW_IPS` | `172.17.0.1` | Trusted proxy IP for X-Forwarded-For |

> **Multi-server note**: The transport layer (v1.1) auto-detects local Docker vs SSH-tunnelled remote servers. For single-server deployments, no additional env vars are needed. Multi-server configuration is stored in the `servers` DB table (managed via API, coming in Day 4).

## 3. Architecture

```
                    ┌──────────────┐
    HTTPS ──────────▶  nginx/caddy │ (reverse proxy, TLS)
                    └──────┬───────┘
                           │ :8000
                    ┌──────▼───────┐
                    │  amnezia-api │ (FastAPI + uvicorn)
                    └──┬──┬────┬───┘
                       │  │    │ docker exec
                ┌──────▼┐ │  ┌─▼───────────┐
                │postgres│ │  │ amnezia-awg2│ (UDP :443)
                └────────┘ │  └─────────────┘
                     ┌─────▼──┐
                     │ redis  │ (rate limiting)
                     └────────┘
```

## 4. Database Migrations

Migrations run automatically on container start (`alembic upgrade head` in CMD).

Manual execution:

```bash
# Apply all pending migrations
docker compose exec amnezia-api alembic upgrade head

# Check for schema drift (CI uses this)
docker compose exec amnezia-api alembic check

# Rollback one step
docker compose exec amnezia-api alembic downgrade -1
```

## 5. Zero-Downtime Deploy

```bash
# Pull latest image
docker compose pull amnezia-api

# Recreate with new image (PG stays up, migration runs first)
docker compose up -d --no-deps amnezia-api

# Verify
curl -sf http://localhost:8000/api/v1/health
```

Rollback:

```bash
# Pin previous image version in docker-compose.yml or:
docker compose up -d --no-deps amnezia-api  # with previous image tag

# If migration needs reverting:
docker compose exec amnezia-api alembic downgrade -1
```

## 6. Reverse Proxy (Caddy)

Minimal `Caddyfile`:

```
vpn.example.com {
    reverse_proxy localhost:8000
}
```

This auto-provisions TLS via Let's Encrypt.

## 7. Backup & Restore

### PostgreSQL

```bash
# Backup
docker compose exec postgres pg_dump -U amnezia_api amnezia | gzip > backup_$(date +%F).sql.gz

# Restore
gunzip -c backup_2026-03-05.sql.gz | docker compose exec -T postgres psql -U amnezia_api amnezia
```

### AWG Configs

```bash
tar czf awg_backup_$(date +%F).tar.gz /opt/amnezia/awg/
```

## 8. Health Check

```bash
curl -s http://localhost:8000/api/v1/health
# Returns: {"status": "ok", "container_running": true, "active_peers": 0, "free_ips": 252, "db_ok": true, "version": "1.0.0"}
# Returns: {"status": "degraded", ...} if DB or container down
```

Use this endpoint for uptime monitoring (UptimeRobot, etc).

## 9. Security Checklist

- [ ] `API_BEARER_TOKEN` is random ≥ 32 chars
- [ ] `PG_PASSWORD` is random ≥ 16 chars  
- [ ] API binds to `127.0.0.1`, reverse proxy handles TLS
- [ ] `AUTH_IP_ALLOWLIST_CSV` restricts access in production
- [ ] Docker socket mounted read-only (`:ro`)
- [ ] PostgreSQL container is `read_only: true`
- [ ] `/docs` disabled (only enabled when `LOG_LEVEL=DEBUG`)
- [ ] Private keys never stored in DB (zero-knowledge design)
