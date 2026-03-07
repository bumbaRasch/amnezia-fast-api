# AmneziaWG Provisioning API

REST API на FastAPI для массовой выдачи клиентских конфигураций AmneziaWG 2.0 с поддержкой нескольких серверов.

## Возможности

### Клиенты
- **Выдача клиентов** (`POST /api/v1/clients/issue`) — генерация ключей X25519, выделение IP, добавление peer на сервер
- **Массовая выдача** (`POST /api/v1/clients/batch-issue`) — до 100 клиентов за один запрос
- **Ревокация** (`POST /api/v1/clients/{id}/revoke`) — удаление peer, пометка как revoked
- **Списки** (`GET /api/v1/clients`) — все клиенты с фильтрацией по статусу + пагинация

### Multi-server
- **Управление серверами** — CRUD API для AWG серверов (`/api/v1/servers/`)
- **Transport Layer** — Strategy pattern: `DockerLocalTransport` (локальный) / `SSHDockerTransport` (удалённый через asyncssh)
- **Выбор сервера** — явный `server_id` → sticky по `user_id` → least-loaded
- **Sync** (`POST /api/v1/servers/{id}/sync`) — получение публичного ключа и подсчёт peers
- **Health-check** (`POST /api/v1/servers/{id}/health`) — проверка SSH/Docker/AWG контейнера

### Общее
- **Здоровье** (`GET /api/v1/health`) — проверка контейнера, количество активных peers, свободных IP
- **Аудит** (`GET /api/v1/audit`) — журнал всех операций с пагинацией
- **QR-коды** — SVG QR при каждой выдаче
- **vpn:// deep-links** — формат для AmneziaVPN клиентского приложения
- **Идемпотентность** — повторный запрос с тем же `request_id` возвращает уведомление (секреты выдаются только один раз)
- **Prometheus метрики** — HTTP + бизнес + per-server gauges
- **API Versioning** — все эндпоинты на `/api/v1/`

## Безопасность

| Мера | Реализация |
|------|------------|
| **Аутентификация** | Bearer-token (SecretStr, hmac.compare_digest — timing-safe) |
| **IP allowlist** | Настроен через `AUTH_IP_ALLOWLIST_CSV` |
| **Rate limiting** | fastapi-limiter + Redis — distributed лимиты для issue/batch/default |
| **CORS** | Отключён по умолчанию; включается через `API_CORS_ORIGINS_CSV` |
| **Trusted Hosts** | `TrustedHostMiddleware` |
| **Security headers** | X-Content-Type-Options, X-Frame-Options, HSTS, X-Request-ID |
| **Защита от инъекций** | Strict regex на имена, shlex.quote, docker exec form (без shell) |
| **Path traversal** | Валидация + resolve() для путей клиентских конфигов |
| **Race conditions** | `pg_advisory_xact_lock` для аллокации IP |
| **Zero Knowledge** | Приватные ключи, PSK и config_text **не хранятся в БД** — выдаются один раз и удаляются из памяти (OWASP CryptoStorage) |
| **Секреты** | Приватные ключи отдаются ТОЛЬКО при выдаче (POST), не при GET |
| **Контейнер** | Non-root user, read-only fs, no-new-privileges, tmpfs |

## Быстрый старт

### 1. Настройка

```bash
cp .env.example .env
# Сгенерировать надёжный токен:
python -c "import secrets; print(secrets.token_urlsafe(48))"
# Вставить его в API_BEARER_TOKEN в .env
# Указать GID docker сокета: stat -c '%g' /var/run/docker.sock → DOCKER_GID
```

### 2. Запуск через Docker Compose

```bash
docker compose up -d --build
```

### 3. Запуск без Docker (для разработки)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Отредактировать .env (обязательно API_BEARER_TOKEN)
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

## Переменные окружения

| Переменная | Описание | По умолчанию |
|------------|----------|-------------|
| `API_BEARER_TOKEN` | **Обязательно.** Токен ≥32 символов | — |
| `AUTH_IP_ALLOWLIST_CSV` | IP-адреса через запятую | _(пусто = все)_ |
| `API_HOST` | Хост привязки | `127.0.0.1` |
| `API_PORT` | Порт API | `8000` |
| `API_CORS_ORIGINS_CSV` | CORS origins через запятую | _(пусто = CORS off)_ |
| `API_TRUSTED_HOSTS_CSV` | Trusted hosts через запятую | `*` |
| `REDIS_URL` | URL Redis для rate limiting | `redis://localhost:6379/0` |
| `RATE_LIMIT_ISSUE_TIMES` | Кол-во запросов issue за окно | `10` |
| `RATE_LIMIT_ISSUE_WINDOW` | Окно лимита issue (сек) | `60` |
| `RATE_LIMIT_BATCH_TIMES` | Кол-во запросов batch за окно | `3` |
| `RATE_LIMIT_BATCH_WINDOW` | Окно лимита batch (сек) | `60` |
| `AWG_CONTAINER_NAME` | Имя Docker-контейнера AWG | `amnezia-awg2` |
| `AWG_ENDPOINT` | Внешний адрес:порт AWG | `vpn.example.com:443` |
| `AWG_SUBNET` | Подсеть для клиентов | `10.8.1.0/24` |
| `AWG_DNS` | DNS для клиентских конфигов | `8.8.8.8` |
| `AWG_SERVER_LISTEN_PORT` | Порт AWG сервера | `443` |
| `AWG_JC`–`AWG_H4` | Обфускация AWG 2.0 — дефолты для новых серверов (см. .env.example). В multi-server перенесены в `servers` таблицу | _(уникальны на каждый сервер)_ |
| `DATABASE_URL` | URL базы данных | `postgresql+asyncpg://…@localhost:5432/amnezia` |
| `MAX_CLIENTS_PER_USER` | Макс. клиентов на user_id (0 = ∞) | `5` |
| `ENABLE_METRICS` | Prometheus `/metrics` | `true` |
| `EXPIRY_CHECK_INTERVAL` | Интервал expiry-проверки (сек, 0 = откл.) | `300` |
| `RATE_LIMIT_DEFAULT_TIMES` | Общий лимит запросов за окно | `60` |
| `RATE_LIMIT_DEFAULT_WINDOW` | Окно общего лимита (сек) | `60` |
| `DB_POOL_SIZE` | Размер пула соединений | `5` |
| `DB_MAX_OVERFLOW` | Доп. соединения под нагрузкой | `10` |
| `DOCKER_GID` | GID docker сокета | `999` |
| `FORWARDED_ALLOW_IPS` | IP прокси для X-Forwarded-For | `172.17.0.1` |
| `LOG_LEVEL` | Уровень логирования | `INFO` |

## API Endpoints (v1)

### Клиенты

| Method | Path | Описание |
|--------|------|----------|
| `GET` | `/api/v1/health` | Health-check |
| `POST` | `/api/v1/clients/issue` | Выдача одного клиента |
| `POST` | `/api/v1/clients/batch-issue` | Массовая выдача (до 100) |
| `GET` | `/api/v1/clients` | Список клиентов |
| `GET` | `/api/v1/clients/{id}` | Детали клиента (без секретов) |
| `POST` | `/api/v1/clients/{id}/revoke` | Ревокация клиента |
| `GET` | `/api/v1/audit` | Журнал аудита (с пагинацией) |
| `GET` | `/metrics` | Prometheus-метрики (Bearer auth, `awg_api_` namespace) |

### Серверы

| Method | Path | Описание |
|--------|------|----------|
| `POST` | `/api/v1/servers` | Регистрация нового AWG сервера |
| `GET` | `/api/v1/servers` | Список серверов (пагинация + фильтр `is_active`) |
| `GET` | `/api/v1/servers/{id}` | Детали сервера (без `ssh_key_path`) |
| `PATCH` | `/api/v1/servers/{id}` | Частичное обновление сервера |
| `DELETE` | `/api/v1/servers/{id}` | Soft-delete (decommission) — только без активных клиентов |
| `POST` | `/api/v1/servers/{id}/sync` | Синхронизация: получить pubkey + подсчитать peers |
| `POST` | `/api/v1/servers/{id}/health` | Health-check: SSH, Docker, AWG контейнер, пул IP |

## Примеры запросов

### Выдача одного клиента

```bash
curl -X POST http://localhost:8000/api/v1/clients/issue \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "user-alice", "user_id": "tg_123456"}'
```

### Массовая выдача

```bash
curl -X POST http://localhost:8000/api/v1/clients/batch-issue \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "clients": [
      {"name": "user-01", "user_id": "1"},
      {"name": "user-02", "user_id": "2"},
      {"name": "user-03", "user_id": "3"}
    ]
  }'
```

### Ревокация

```bash
curl -X POST http://localhost:8000/api/v1/clients/5/revoke \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"reason": "ключ скомпрометирован"}'
```

### Список клиентов

```bash
curl "http://localhost:8000/api/v1/clients?status=active&page=1&page_size=50" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

### Аудит с пагинацией

```bash
curl "http://localhost:8000/api/v1/audit?page=1&page_size=100" \
  -H "Authorization: Bearer YOUR_TOKEN"
```

### Регистрация сервера

```bash
curl -X POST http://localhost:8000/api/v1/servers \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "de-frankfurt-01",
    "ssh_host": "203.0.113.10",
    "ssh_port": 22,
    "ssh_user": "root",
    "ssh_key_path": "/root/.ssh/id_ed25519",
    "awg_container_name": "amnezia-awg2",
    "awg_endpoint": "203.0.113.10:443",
    "subnet": "10.8.1.0/24",
    "awg_jc": 4, "awg_jmin": 50, "awg_jmax": 1000,
    "awg_s1": 41, "awg_s2": 126, "awg_s3": 0, "awg_s4": 0,
    "awg_h1": "956725763", "awg_h2": "1560317847",
    "awg_h3": "198097851", "awg_h4": "1018832681",
    "capacity": 253
  }'
```

### Синхронизация сервера

```bash
curl -X POST http://localhost:8000/api/v1/servers/1/sync \
  -H "Authorization: Bearer YOUR_TOKEN"
```

### Выдача клиента на конкретный сервер

```bash
curl -X POST http://localhost:8000/api/v1/clients/issue \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "user-alice", "user_id": "tg_123456", "server_id": 1}'
```

## Архитектура

```
┌─────────────┐     ┌──────────────────────────┐     ┌─────────────────────────┐
│ Telegram Bot │────▶│  FastAPI (:API_PORT)       │────▶│  AWG Server 1 (local)   │
│ (внешний)    │     │  /api/v1/                  │     │  DockerLocalTransport   │
└─────────────┘     │  Bearer + IP ACL + Rate    │     │  amnezia-awg2, UDP :443 │
                    │  Limiting + Sec Headers    │     └─────────────────────────┘
                    │                            │
                    │  Transport Layer           │     ┌─────────────────────────┐
                    │  ├─ DockerLocalTransport   │────▶│  AWG Server 2 (remote)  │
                    │  └─ SSHDockerTransport     │     │  SSHDockerTransport     │
                    │                            │     │  asyncssh → docker exec │
                    │  PostgreSQL (metadata)     │     └─────────────────────────┘
                    │  Redis (rate limiting)     │
                    └──────────────────────────┘     ┌─────────────────────────┐
                                                 ────▶│  AWG Server N (remote)  │
                                                      │  SSHDockerTransport     │
                                                      └─────────────────────────┘
```

### Ключевые решения

1. **Multi-server** — `Server` модель (30+ колонок), `server_id` FK в `clients`/`audit_log`, per-server AWG 2.0 параметры обфускации
2. **Transport Layer (Strategy pattern)** — `ServerTransport` Protocol → `DockerLocalTransport` / `SSHDockerTransport` (asyncssh), кэширование по `server.id`
3. **Выбор сервера** — явный `server_id` → sticky по `user_id` → least-loaded (по соотношению active_clients/capacity)
4. **Advisory locks per-server** — `pg_advisory_xact_lock(server_id)` для параллельной аллокации IP на разных серверах
5. **Pure Python X25519** — генерация ключей через `cryptography` без зависимости от `wg` бинарника
6. **Docker exec (exec form)** — управление peers через `docker exec` без shell-интерпретации
7. **PostgreSQL** — async БД для реестра клиентов, серверов и аудита
8. **Redis** — distributed rate limiting через fastapi-limiter + Lua scripts
9. **Двойная персистенция** — peer добавляется И в runtime (`wg set`), И в конфиг-файл
10. **vpn:// deep-links** — формат AmneziaVPN клиента (zlib + base64url)
11. **Timing-safe auth** — hmac.compare_digest предотвращает timing attacks

## Тесты

```bash
pip install pytest pytest-asyncio httpx aiosqlite fakeredis
python -m pytest tests/ -v --tb=short    # 184 теста (non-Docker), ~4s
python -m pytest tests/test_alembic_migrations.py -m docker -v  # 3 Docker/PG теста
```

- In-memory SQLite + fakeredis — Docker/PG не нужен для основного набора тестов
- Все Docker/filesystem вызовы мокаются в `conftest.py`
- Покрытие: ~80%

## Структура проекта

```
app/
├── main.py              # FastAPI app, lifespan, middleware
├── config.py            # pydantic-settings, AWG 2.0 валидаторы
├── models.py            # ORM: Client, Server, AuditLog
├── schemas.py           # Pydantic: Issue/Read responses, Server CRUD
├── database.py          # async session, engine
├── auth.py              # Bearer + IP allowlist
├── wg.py                # Transport-aware provisioning functions
├── crypto.py            # X25519 key generation
├── metrics.py           # Prometheus counters/gauges
├── rate_limit.py        # fastapi-limiter + Redis Lua scripts
├── qr.py                # SVG QR generation
├── vpn_link.py          # vpn:// deep-link encoder
├── logging_config.py    # structlog JSON logging
├── routers/
│   ├── clients.py       # /api/v1/clients/* CRUD
│   ├── servers.py       # /api/v1/servers/* CRUD + sync + health
│   ├── health.py        # /api/v1/health
│   └── audit.py         # /api/v1/audit
├── services/
│   └── expiry.py        # Background task: auto-expire clients
└── transports/
    ├── base.py           # ServerTransport Protocol + ServerParams
    ├── docker.py         # DockerLocalTransport (subprocess)
    ├── ssh.py            # SSHDockerTransport (asyncssh)
    └── factory.py        # get_transport() — кэширование по server.id
scripts/
├── generate-awg-params.py   # Генерация AWG 2.0 параметров
├── seed_legacy_server.py    # Миграция single→multi-server
└── preflight-check.sh       # Pre-deploy валидация
alembic/versions/
├── 0b540d1bae19_create_clients_and_audit_log_tables.py
├── 4e86f2d32cfd_enforce_client_status_and_add_indexes_fk.py
├── a1b2c3d4e5f6_rename_allowed_ips_and_revoked_at.py
├── b1c2d3e4f5g6_scope_vpn_ip_uniqueness_to_active.py
├── c1d2e3f4g5h6_add_servers_table_and_server_id_fk.py
└── d2e3f4g5h6i7_seed_default_server_and_backfill.py
```

## Интеграция с Telegram-ботом

API готов к интеграции с внешним Telegram-ботом:
1. Бот валидирует пользователя
2. `POST /api/v1/clients/issue` с `user_id` = Telegram ID
3. Получает в ответе `config_text`, `vpn_link`, `qr_svg`
4. Отправляет пользователю `.conf` файл + QR + deep-link

> **Важно (Zero Knowledge):** секреты (config_text, vpn_link, qr_svg, приватный ключ, PSK) **никогда не хранятся в БД**. Они генерируются в памяти, возвращаются ОДИН РАЗ в ответе на `POST /issue`, и затем удаляются. Повторное чтение через `GET /clients/{id}` возвращает только метаданные. Если клиент потерял конфиг — revoke + re-issue.

## Документация API

После запуска доступна по адресам:
- Swagger UI: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`
