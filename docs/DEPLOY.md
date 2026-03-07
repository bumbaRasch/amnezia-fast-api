# Deployment Guide — AmneziaWG Provisioning API

## Prerequisites

- Docker Engine ≥ 24 with Compose V2
- At least one running `amnezia-awg2` container (UDP :443) — local or remote
- Domain/IP for the API endpoint
- Secrets: strong `API_BEARER_TOKEN` (≥ 32 chars) and `PG_PASSWORD`
- For remote AWG servers: SSH key access (ed25519 recommended)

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

> **Multi-server**: AWG 2.0 obfuscation parameters (`AWG_JC`–`AWG_H4`) in `.env` serve as **defaults** for backward compatibility. In multi-server mode, each server has its own parameters stored in the `servers` DB table, managed via the Servers API (`/api/v1/servers/`). The Transport Layer auto-detects local Docker vs SSH-tunnelled remote servers.

## 3. Architecture

```
                    ┌──────────────┐
    HTTPS ──────────▶  nginx/caddy │ (reverse proxy, TLS)
                    └──────┬───────┘
                           │ :8000
                    ┌──────▼───────────────────────────┐
                    │  amnezia-api (FastAPI + uvicorn)  │
                    │                                   │
                    │  Transport Layer (Strategy)       │
                    │  ├─ DockerLocalTransport          │───▶ local amnezia-awg2 (UDP :443)
                    │  └─ SSHDockerTransport (asyncssh) │───▶ remote AWG servers via SSH
                    └──┬───────┬────────────────────────┘
                       │       │
                ┌──────▼┐ ┌────▼───┐
                │postgres│ │ redis  │ (rate limiting)
                └────────┘ └────────┘
```

### Server selection algorithm

1. **Explicit** — caller passes `server_id` in the request body
2. **Sticky** — if `user_id` already has active clients on a server, new clients go there
3. **Least-loaded** — pick the active server with lowest `active_clients / capacity` ratio

## 4. Database Migrations

Migrations run automatically on container start (`alembic upgrade head` in CMD).

Current migration chain (6 revisions):
```
initial → indexes/FK → column renames → vpn_ip partial unique → servers table + FK → seed & backfill
```

Manual execution:

```bash
# Apply all pending migrations
docker compose exec amnezia-api alembic upgrade head

# Check for schema drift (CI uses this)
docker compose exec amnezia-api alembic check

# Rollback one step
docker compose exec amnezia-api alembic downgrade -1
```

### Migrating from single-server to multi-server

The migration `d2e3f4g5h6i7_seed_default_server_and_backfill` automatically:
- Creates a default server from env vars
- Associates all existing clients with it

Alternatively, use the seed script manually:

```bash
# One-shot, idempotent — reads AWG params from .env
python scripts/seed_legacy_server.py --name my-vpn-de

# Dry run (print SQL, don't commit)
python scripts/seed_legacy_server.py --dry-run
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

## 10. Multi-Server Management

### Register a remote server

```bash
curl -X POST http://localhost:8000/api/v1/servers \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "nl-amsterdam-01",
    "ssh_host": "203.0.113.20",
    "ssh_port": 22,
    "ssh_user": "root",
    "ssh_key_path": "/root/.ssh/id_ed25519",
    "awg_container_name": "amnezia-awg2",
    "awg_endpoint": "203.0.113.20:443",
    "subnet": "10.8.2.0/24",
    "awg_jc": 4, "awg_jmin": 50, "awg_jmax": 1000,
    "awg_s1": 80, "awg_s2": 30, "awg_s3": 0, "awg_s4": 0,
    "awg_h1": "1234567890", "awg_h2": "987654321",
    "awg_h3": "111222333", "awg_h4": "444555666",
    "capacity": 253
  }'
```

### Sync & health check

```bash
# Fetch public key + count peers
curl -X POST http://localhost:8000/api/v1/servers/1/sync \
  -H "Authorization: Bearer $TOKEN"

# Full health check (SSH + Docker + AWG container + IP pool)
curl -X POST http://localhost:8000/api/v1/servers/1/health \
  -H "Authorization: Bearer $TOKEN"
```

### Decommission a server

```bash
# First revoke all active clients on the server
# Then soft-delete (row stays in DB, is_active=false)
curl -X DELETE http://localhost:8000/api/v1/servers/2 \
  -H "Authorization: Bearer $TOKEN"
```

### Servers API endpoints

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/api/v1/servers` | Register a new AWG server |
| `GET` | `/api/v1/servers` | List servers (paginated, filter by `is_active`) |
| `GET` | `/api/v1/servers/{id}` | Get server details (no `ssh_key_path`) |
| `PATCH` | `/api/v1/servers/{id}` | Partial update (can't change subnet with active clients) |
| `DELETE` | `/api/v1/servers/{id}` | Soft-delete / decommission |
| `POST` | `/api/v1/servers/{id}/sync` | Sync: fetch pubkey + count peers |
| `POST` | `/api/v1/servers/{id}/health` | Health check: SSH, Docker, AWG, IP pool |

### Per-server Prometheus metrics

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `vpn_server_active_peers` | Gauge | `server_id`, `server_name` | Active peers on server |
| `vpn_server_free_ips` | Gauge | `server_id`, `server_name` | Free IP addresses |
| `vpn_server_health_status` | Gauge | `server_id`, `server_name` | 1.0=ok, 0.5=degraded, 0.0=unreachable |
| `vpn_server_capacity` | Gauge | `server_id`, `server_name` | Max client capacity |
| `vpn_servers_created_total` | Counter | — | Total servers registered |
| `vpn_servers_decommissioned_total` | Counter | — | Total servers decommissioned |
- [ ] Private keys never stored in DB (zero-knowledge design)
