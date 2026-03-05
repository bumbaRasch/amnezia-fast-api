# 07 Scale and Automation — Current Status

## Что реализовано (v1.0.0)

Provisioning API полностью готов и покрыт тестами (57/57):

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
| Rate limiting (slowapi) | ✅ |
| Security headers + HSTS | ✅ |
| Timing-safe auth (hmac.compare_digest) | ✅ |
| Non-root контейнер + read-only FS | ✅ |
| Pure Python X25519 (без wg бинарника) | ✅ |
| **PostgreSQL** (async via asyncpg, connection pool) | ✅ |
| **Alembic миграции** (3 версии, autogenerate) | ✅ |
| **`pg_advisory_xact_lock`** для аллокации IP | ✅ |
| **`SELECT … FOR UPDATE`** для revoke | ✅ |
| **CI/CD pipeline** (GitHub Actions: test + migrations + lint + docker) | ✅ |
| **57 тестов** (54 SQLite unit/integration + 3 Docker/PG migration) | ✅ |
| **Prometheus `/metrics`** (auth-protected, `prometheus-fastapi-instrumentator`) | ✅ |

## Текущий поток выдачи
1. Бот валидирует пользователя/лимиты.
2. Бот вызывает `POST /api/v1/clients/issue`.
3. API генерирует peer + конфиг + QR + vpn:// link.
4. Бот отправляет пользователю.
5. Запись в БД + аудит лог.

## Next Steps (план развития)

### Ближайшие
- [ ] Telegram-бот: интеграция с API (issue/revoke по команде)
- [ ] Alerting: уведомление при `free_ips < 10` или `container_running = false`

### Средняя перспектива
- [ ] mTLS между ботом и API
- [ ] Per-user rate limits / quotas
- [ ] Webhook при issue/revoke (для внешних систем)

### Масштабирование
- [ ] >100 пользователей: разнос API и AWG на разные серверы
- [ ] Георезервность: несколько AWG-нод, load balancing
- [ ] Billing/тарифы: отдельный слой поверх API
- [ ] Health-check ноды по регионам для мониторинга доступности
