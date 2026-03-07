# 02 Current Deployment (As-Is)

## Проверка текущего состояния
```bash
ssh xui-serv 'docker ps --format "{{.Names}}\t{{.Image}}\t{{.Ports}}"'
ssh xui-serv 'systemctl is-active wg-quick@wg0; systemctl is-enabled wg-quick@wg0'
ssh xui-serv 'sudo ls -la /opt/amnezia/awg'
```

Ожидаемо:
- Есть `amnezia-awg2`, `amnezia-api`
- `wg-quick@wg0` = `inactive`, `disabled`
- В `/opt/amnezia/awg` присутствуют `awg0.conf`, `clients/`, ключи

## Деплой Provisioning API

### 1. Подготовка .env
```bash
cd /path/to/amnezia-fast-api
cp .env.example .env

# Сгенерировать API-токен:
python -c "import secrets; print(secrets.token_urlsafe(48))"
# Вставить в API_BEARER_TOKEN

# Сгенерировать пароль PostgreSQL:
openssl rand -hex 24  # → PG_PASSWORD

# Указать GID docker сокета:
stat -c '%g' /var/run/docker.sock  # → DOCKER_GID

# Ограничить IP доступа (IP бота):
# AUTH_IP_ALLOWLIST_CSV=5.255.111.122
```

### 2. Запуск через Docker Compose
```bash
docker compose up -d --build
# PostgreSQL стартует первым (healthcheck),
# затем API выполняет `alembic upgrade head` и стартует uvicorn
```

### 3. Проверка
```bash
curl -s http://localhost:8000/api/v1/health \
  -H "Authorization: Bearer YOUR_TOKEN" | jq .

# Ожидаем:
# {"status": "ok", "db_ok": true, "container_running": true, "active_peers": N, "free_ips": M, "version": "1.0.0"}
```

## docker-compose.yml (структура)
```yaml
services:
  postgres:
    image: postgres:17-alpine
    container_name: amnezia-pg
    restart: unless-stopped
    environment:
      POSTGRES_USER: ${PG_USER}
      POSTGRES_PASSWORD: ${PG_PASSWORD}
      POSTGRES_DB: ${PG_DB}
    volumes:
      - pg_data:/var/lib/postgresql/data
    ports:
      - "127.0.0.1:5432:5432"
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ${PG_USER} -d ${PG_DB}"]
      interval: 5s
      timeout: 3s
      retries: 5
    security_opt: ["no-new-privileges:true"]
    read_only: true
    tmpfs: ["/run", "/tmp"]

  amnezia-api:
    build: .
    container_name: amnezia-api
    depends_on:
      postgres:
        condition: service_healthy
    ports:
      - "${API_HOST:-127.0.0.1}:${API_PORT:-8000}:${API_PORT:-8000}"
    env_file: .env
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
      - /opt/amnezia/awg:/opt/amnezia/awg
    security_opt: ["no-new-privileges:true"]
    read_only: true
    tmpfs: ["/tmp"]
    group_add: ["${DOCKER_GID:-999}"]

volumes:
  pg_data:
```

## Ключевые переменные .env

### Обязательные
| Переменная | Описание | По умолчанию |
|------------|----------|--------------|
| `API_BEARER_TOKEN` | **Обязательно.** Токен ≥32 символов | — |
| `PG_USER` | Пользователь PostgreSQL | — |
| `PG_PASSWORD` | Пароль PostgreSQL (`openssl rand -hex 24`) | — |
| `PG_DB` | Имя базы данных | `amnezia` |
| `DATABASE_URL` | URL базы | `postgresql+asyncpg://...@postgres:5432/amnezia` |

### Auth & Security
| Переменная | Описание | По умолчанию |
|------------|----------|--------------|
| `AUTH_IP_ALLOWLIST_CSV` | IP через запятую | _(пусто = все)_ |
| `REDIS_URL` | URL Redis для rate limiting | `redis://redis:6379/0` |
| `RATE_LIMIT_ISSUE_TIMES` | Кол-во запросов issue за окно | `10` |
| `RATE_LIMIT_ISSUE_WINDOW` | Окно (секунды) | `60` |
| `RATE_LIMIT_BATCH_TIMES` | Кол-во запросов batch за окно | `3` |
| `RATE_LIMIT_BATCH_WINDOW` | Окно (секунды) | `60` |
| `RATE_LIMIT_DEFAULT_TIMES` | Кол-во общих запросов за окно | `60` |
| `RATE_LIMIT_DEFAULT_WINDOW` | Окно (секунды) | `60` |

### Сеть & AWG
| Переменная | Описание | По умолчанию |
|------------|----------|--------------|
| `AWG_ENDPOINT` | Внешний адрес:порт AWG | `vpn.example.com:443` |
| `AWG_SUBNET` | Подсеть для клиентов | `10.8.1.0/24` |
| `AWG_CONTAINER_NAME` | Имя Docker-контейнера AWG | `amnezia-awg2` |
| `AWG_CONFIG_PATH` | Путь к серверному конфигу | `/opt/amnezia/awg/awg0.conf` |
| `AWG_CLIENTS_DIR` | Каталог клиентских .conf | `/opt/amnezia/awg/clients` |
| `AWG_INTERFACE` | Имя WG-интерфейса | `awg0` |
| `AWG_DNS` | DNS для клиентов | `8.8.8.8` |
| `AWG_SERVER_LISTEN_PORT` | Listen port | `443` |

### AWG-обфускация

> **Примечание**: в multi-server режиме параметры AWG хранятся per-server в таблице `servers`. Переменные `.env` используются как дефолты при создании сервера через `seed_legacy_server.py` и для backward compatibility.
| Переменная | Описание | По умолчанию |
|------------|----------|--------------|
| `AWG_JC` | Junk packet count | `5` |
| `AWG_JMIN` | Junk packet min size | `10` |
| `AWG_JMAX` | Junk packet max size | `50` |
| `AWG_S1` | Init message padding | `108` |
| `AWG_S2` | Response message padding | `133` |
| `AWG_S3` | Cookie message padding (AWG 2.0) | `59` |
| `AWG_S4` | Transport message padding (AWG 2.0) | `12` |
| `AWG_H1`–`AWG_H4` | Header obfuscation ranges (формат `"lo-hi"`) | _(см. .env.example)_ |

### API Server & Middleware
| Переменная | Описание | По умолчанию |
|------------|----------|--------------|
| `API_HOST` | Bind address | `127.0.0.1` |
| `API_PORT` | Port | `8000` |
| `API_CORS_ORIGINS_CSV` | CORS origins (CSV) | _(пусто)_ |
| `API_TRUSTED_HOSTS_CSV` | Trusted hosts (CSV) | `*` |

### Database
| Переменная | Описание | По умолчанию |
|------------|----------|--------------|
| `DB_POOL_SIZE` | Размер connection pool | `5` |
| `DB_MAX_OVERFLOW` | Доп. соединения под нагрузкой | `10` |

### Operations
| Переменная | Описание | По умолчанию |
|------------|----------|--------------|
| `EXPIRY_CHECK_INTERVAL` | Интервал проверки expiry (сек, 0 = офф) | `300` |
| `LOG_LEVEL` | Уровень логов (`DEBUG` включает Swagger) | `INFO` |
| `ENABLE_METRICS` | Включить Prometheus `/metrics` | `true` |
| `MAX_CLIENTS_PER_USER` | Макс. клиентов на user_id (0 = без лимита) | `5` |
| `FORWARDED_ALLOW_IPS` | IP прокси для X-Forwarded-For | `172.17.0.1` |
| `DOCKER_GID` | GID docker сокета | `999` |

Полный список переменных: `app/config.py` → class `Settings`.

## API Endpoints (v1)

### Клиенты

| Method | Path | Описание |
|--------|------|----------|
| `GET` | `/api/v1/health` | Health-check (контейнер + peers + free IPs) |
| `POST` | `/api/v1/clients/issue` | Выдать одного клиента |
| `POST` | `/api/v1/clients/batch-issue` | Массовая выдача (до 100) |
| `GET` | `/api/v1/clients` | Список клиентов (фильтр + пагинация) |
| `GET` | `/api/v1/clients/{id}` | Детали клиента (без секретов) |
| `POST` | `/api/v1/clients/{id}/revoke` | Ревокация |
| `GET` | `/api/v1/audit` | Аудит лог (пагинация) |
| `GET` | `/metrics` | Prometheus метрики (Bearer auth) |

### Сервера (multi-server)

| Method | Path | Описание |
|--------|------|----------|
| `POST` | `/api/v1/servers` | Регистрация нового AWG сервера |
| `GET` | `/api/v1/servers` | Список серверов (пагинация + фильтр `is_active`) |
| `GET` | `/api/v1/servers/{id}` | Детали сервера (без `ssh_key_path`) |
| `PATCH` | `/api/v1/servers/{id}` | Частичное обновление |
| `DELETE` | `/api/v1/servers/{id}` | Soft-delete (decommission) |
| `POST` | `/api/v1/servers/{id}/sync` | Sync: pubkey + peers count |
| `POST` | `/api/v1/servers/{id}/health` | Health-check: SSH, Docker, AWG, IP pool |

## Точки правды (source of truth)
- Серверный конфиг: `/opt/amnezia/awg/awg0.conf`
- БД метаданных: PostgreSQL (без секретов, но с реестром клиентов + аудит)
- Клиентские .conf: `/opt/amnezia/awg/clients/` (удаляются при revoke/expire)
- Схема БД: Alembic миграции (`alembic/versions/`) — 6 версий (initial → indexes → renames → partial unique → servers table → seed & backfill)
- Реальные peer-сессии: `awg show` внутри контейнера

```bash
ssh xui-serv 'sudo docker exec amnezia-awg2 awg show'
```

## Базовые команды управления
```bash
# AWG контейнер
ssh xui-serv 'sudo docker restart amnezia-awg2'
ssh xui-serv 'sudo docker logs --tail=100 amnezia-awg2'

# API контейнер
ssh xui-serv 'cd /path/to/amnezia-fast-api && docker compose restart amnezia-api'
ssh xui-serv 'cd /path/to/amnezia-fast-api && docker compose logs --tail=100 amnezia-api'
```
