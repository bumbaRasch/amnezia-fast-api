# 07 Scale and Automation — Current Status

## Что реализовано (v1.0.0)

Provisioning API полностью готов и покрыт тестами (97/97):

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
| **`pg_advisory_xact_lock`** для аллокации IP | ✅ |
| **`SELECT … FOR UPDATE`** для revoke | ✅ |
| **CI/CD pipeline** (GitHub Actions: test + migrations + lint + docker) | ✅ |
| **Prometheus `/metrics`** (auth-protected, 12 кастомных метрик: 4 counters + 8 gauges, `awg_api_` HTTP namespace) | ✅ |
| **Кастомные Prometheus gauges** (IP pool capacity, clients by status) | ✅ |
| **97 тестов** (94 SQLite unit/integration + 3 Docker/PG migration) | ✅ |

## Текущий поток выдачи
1. Бот валидирует пользователя/лимиты.
2. Бот вызывает `POST /api/v1/clients/issue`.
3. API генерирует peer + конфиг + QR + vpn:// link.
4. Бот отправляет пользователю.
5. Запись в БД + аудит лог.

## Next Steps (план развития)

### Ближайшие
- [ ] Telegram-бот: интеграция с API (issue/revoke по команде)
- [ ] Alerting rules: развернуть Prometheus + Alertmanager с правилами из `05_MONITORING_ANTI_BLOCK.md`

### Средняя перспектива
- [ ] mTLS между ботом и API
- [x] Per-user client limits (`max_clients_per_user`)
- [ ] Per-user rate limits / quotas
- [ ] Webhook при issue/revoke (для внешних систем)

### Масштабирование
- [~] >100 пользователей: разнос API и AWG на разные серверы _(transport layer готов, осталось Day 3–5)_
- [ ] Георезервность: несколько AWG-нод, load balancing
- [ ] Billing/тарифы: отдельный слой поверх API
- [ ] Health-check ноды по регионам для мониторинга доступности

## Multi-Server Refactoring (в процессе)

5-дневный план рефакторинга для поддержки нескольких AWG-серверов:

- [x] **Day 1**: Server model + Alembic миграции (`servers` таблица, `server_id` FK, seed + backfill)
- [x] **Day 2**: Transport layer abstraction (`app/transports/`: `ServerTransport` Protocol, `DockerLocalTransport`, `SSHDockerTransport`, factory + caching)
- [ ] **Day 3**: Server selection + IP allocation (выбор сервера при issue, аллокация IP по серверу)
- [ ] **Day 4**: Servers CRUD API (эндпоинты для управления серверами, схемы, метрики)
- [ ] **Day 5**: Testing + production migration (интеграционные тесты, миграция прода)
