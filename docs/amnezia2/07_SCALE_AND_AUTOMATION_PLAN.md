# 07 Scale and Automation — Current Status

## Что реализовано (v2.0.0)

Provisioning API полностью готов и покрыт тестами (184/184, покрытие ~80%):

| Возможность | Статус |
|-------------|--------|
| REST API (FastAPI 0.129.0, Python 3.14) | ✅ Реализовано |
| `POST /issue` — одиночная выдача | ✅ |
| `POST /batch-issue` — до 100 за раз | ✅ |
| `POST /{id}/revoke` — ревокация + cleanup | ✅ |
| `GET /clients` — список с фильтром + пагинация | ✅ |
| `GET /clients/{id}` — детали без секретов | ✅ |
| `GET /health` — health-check (API + DB + container) | ✅ |
| `GET /audit` — аудит лог с пагинацией | ✅ |
| QR-код (SVG) + vpn:// deep-link | ✅ |
| Идемпотентность по `request_id` | ✅ |
| Zero Knowledge (секреты не в БД) | ✅ |
| Auto-expire (фоновая задача) | ✅ |
| Удаление .conf при revoke/expire | ✅ |
| Bearer-token + IP allowlist | ✅ |
| Rate limiting (fastapi-limiter + Redis) | ✅ |
| Security headers + HSTS | ✅ |
| Timing-safe auth (hmac.compare_digest) | ✅ |
| Non-root контейнер + read-only FS | ✅ |
| Pure Python X25519 (без wg бинарника) | ✅ |
| **PostgreSQL** (async via asyncpg, connection pool) | ✅ |
| **Alembic миграции** (6 версий, autogenerate) | ✅ |
| **`pg_advisory_xact_lock`** для аллокации IP (per-server) | ✅ |
| **`SELECT … FOR UPDATE`** для revoke | ✅ |
| **CI/CD pipeline** (GitHub Actions: test + migrations + lint + docker) | ✅ |
| **Prometheus `/metrics`** (auth-protected, 18 кастомных метрик: 6 counters + 12 gauges, `awg_api_` HTTP namespace) | ✅ |
| **Per-server Prometheus gauges** (active_peers, free_ips, health_status, capacity) | ✅ |
| **184 теста** (181 SQLite unit/integration + 3 Docker/PG migration) | ✅ |
| **Multi-server модель** (`Server` ORM, 30+ колонок, transport layer) | ✅ |
| **Servers CRUD API** (POST/GET/PATCH/DELETE + sync + health-check) | ✅ |
| **Transport Layer** (DockerLocalTransport + SSHDockerTransport, кэширование) | ✅ |
| **Server selection** (explicit → sticky → least-loaded) | ✅ |
| **Advisory locks per-server** (`pg_advisory_xact_lock(server_id)`) | ✅ |

## Текущий поток выдачи
1. Бот валидирует пользователя/лимиты.
2. Бот вызывает `POST /api/v1/clients/issue` (опционально с `server_id`).
3. API выбирает сервер (explicit → sticky → least-loaded).
4. API генерирует peer + конфиг + QR + vpn:// link.
5. Peer добавляется на выбранный сервер через Transport Layer.
6. Бот отправляет пользователю.
7. Запись в БД + аудит лог.

## Next Steps (план развития)

### Ближайшие
- [ ] Telegram-бот: интеграция с API (issue/revoke по команде)
- [ ] Alerting rules: развернуть Prometheus + Alertmanager с правилами из `05_MONITORING_ANTI_BLOCK.md`

### Средняя перспектива
- [ ] mTLS между ботом и API
- [x] Per-user client limits (`max_clients_per_user`)
- [ ] Per-user rate limits / quotas
- [ ] Webhook при issue/revoke (для внешних систем)
- [ ] Client migration between servers (move active client to another server)

### Масштабирование
- [x] >100 пользователей: разнос API и AWG на разные серверы _(transport layer + multi-server — реализовано)_
- [x] Per-server метрики и health-check _(реализовано: sync + health-check endpoints)_
- [ ] Георезервность: автоматический failover при DPI-блокировке
- [ ] Billing/тарифы: отдельный слой поверх API
- [ ] Health-check ноды по регионам для мониторинга доступности

## Multi-Server Refactoring — ✅ ЗАВЕРШЕНО

5-дневный план рефакторинга для поддержки нескольких AWG-серверов:

- [x] **Day 1**: Server model + Alembic миграции (`servers` таблица, `server_id` FK, seed + backfill)
- [x] **Day 2**: Transport layer abstraction (`app/transports/`: `ServerTransport` Protocol, `DockerLocalTransport`, `SSHDockerTransport`, factory + caching)
- [x] **Day 3**: Server selection + IP allocation (выбор сервера при issue, аллокация IP per-server)
- [x] **Day 4**: Servers CRUD API (7 эндпоинтов, схемы, per-server метрики, health-check)
- [x] **Day 5**: Testing + production migration (184 теста, ~80% покрытие, seed_legacy_server.py)
