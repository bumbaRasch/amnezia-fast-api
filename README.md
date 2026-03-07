# AmneziaWG Provisioning API

REST API на FastAPI для массовой выдачи клиентских конфигураций AmneziaWG 2.0.

## Возможности

- **Выдача клиентов** (`POST /api/v1/clients/issue`) — генерация ключей X25519, выделение IP, добавление peer на сервер
- **Массовая выдача** (`POST /api/v1/clients/batch-issue`) — до 100 клиентов за один запрос
- **Ревокация** (`POST /api/v1/clients/{id}/revoke`) — удаление peer, пометка как revoked
- **Списки** (`GET /api/v1/clients`) — все клиенты с фильтрацией по статусу + пагинация
- **Здоровье** (`GET /api/v1/health`) — проверка контейнера, количество активных peers, свободных IP
- **Аудит** (`GET /api/v1/audit`) — журнал всех операций с пагинацией
- **QR-коды** — SVG QR при каждой выдаче
- **vpn:// deep-links** — формат для AmneziaVPN клиентского приложения
- **Идемпотентность** — повторный запрос с тем же `request_id` возвращает уведомление (секреты выдаются только один раз)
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
| `AWG_JC`–`AWG_H4` | Обфускация AWG 2.0 (см. .env.example) | _(уникальны на каждый сервер)_ |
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

## Архитектура

```
┌─────────────┐     ┌──────────────────────────┐     ┌─────────────────┐
│ Telegram Bot │────▶│  FastAPI (:API_PORT)       │────▶│  amnezia-awg2   │
│ (внешний)    │     │  /api/v1/                  │     │  (Docker)       │
└─────────────┘     │  Bearer + IP ACL + Rate    │     │  UDP :443       │
                    │  Limiting + Sec Headers    │     └─────────────────┘
                    │  PostgreSQL + Redis (RL)   │
                    └──────────────────────────┘
                           │
                           ▼
                    /opt/amnezia/awg/
                    ├── awg0.conf
                    └── clients/*.conf
```

### Ключевые решения

1. **Pure Python X25519** — генерация ключей через `cryptography` без зависимости от `wg` бинарника
2. **Docker exec (exec form)** — управление peers через `docker exec` без shell-интерпретации
3. **PostgreSQL** — async БД для реестра клиентов и аудита (pg_advisory_xact_lock для IP)
4. **Redis** — distributed rate limiting через fastapi-limiter + Lua scripts
5. **Двойная персистенция** — peer добавляется И в runtime (`wg set`), И в конфиг-файл
6. **vpn:// deep-links** — формат AmneziaVPN клиента (zlib + base64url)
7. **Timing-safe auth** — hmac.compare_digest предотвращает timing attacks

## Тесты

```bash
pip install pytest pytest-asyncio httpx aiosqlite
pytest tests/ -v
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
