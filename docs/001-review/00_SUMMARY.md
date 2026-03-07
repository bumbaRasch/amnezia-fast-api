# Code Review — Сводка

> Дата: 2026-03-05  
> Ревизия: Week 4 завершена — **33/33 задач ✅, 82/82 тестов зелёных** (79 non-Docker + 3 Docker/PG)  
> Post-review: multi-server refactoring (Day 1–5) завершён — **184 теста, ~80% покрытие**  
> Автор: senior Python review

## Прогресс исправлений

| Дата | Что закрыто |
|---|---|
| 2026-03-05 | CRIT-1, CRIT-2, CRIT-3, DB-6, SEC-5 (Неделя 1 завершена) |
| 2026-03-06 | DB-1, DB-2, DB-3, DB-4, DB-5, SEC-1, SEC-2, SEC-3, SEC-4 (Неделя 2 завершена) |
| 2026-03-05 | ARCH-1..6, CQ-1..8 (Неделя 3 завершена) |
| 2026-03-05 | Post-review: gateway IP bug, duplicate `__repr__`, dead code removal, structlog ProcessorFormatter+CallsiteParameterAdder, `Optional`→`X\|None`, `List`→`list`, `model_validate`, redundant loop |
| 2026-03-05 | TEST-1 (DB health failure test), TEST-2 (concurrent access — 4 теста + `SELECT … FOR UPDATE` в revoke), TEST-3 (pagination edge cases — 7 parametrized тестов), TEST-4 (conftest refactoring — `HEADERS`/`async_session_test` → pytest fixtures) |
| 2026-03-05 | TEST-5 (Alembic migration tests — upgrade/downgrade/re-upgrade + schema diff vs ORM; **bonus fixes**: migration 3 для column renames, partial unique index `uq_clients_name_active` в ORM, `IntegrityError` → 409 в `_issue_one`) |

## Общая оценка

Код написан грамотно: Zero Knowledge архитектура, strict regex валидация,
constant-time сравнение токенов, path traversal защита, async everywhere.
Однако при внимательном разборе выявлены слабые места, которые **станут
техническим долгом** если не закрыть сейчас.

## Статистика

| Серьёзность | Всего | Осталось | Где описано |
|---|---|---|---|
| CRITICAL (блокирует прод) | 3 | **0 ✅** | [01_CRITICAL.md](01_CRITICAL.md) |
| Архитектура / дизайн | 6 | **0 ✅** | [02_ARCHITECTURE.md](02_ARCHITECTURE.md) |
| База данных / миграции | 6 | **0 ✅** | [03_DATABASE.md](03_DATABASE.md) |
| Безопасность | 5 | **0 ✅** | [04_SECURITY.md](04_SECURITY.md) |
| Качество кода | 8 | **0 ✅** | [05_CODE_QUALITY.md](05_CODE_QUALITY.md) |
| Тесты | 5 | **0 ✅** | [06_TESTING.md](06_TESTING.md) |
| **Итого** | **33** | **0 ✅** | |

## TOP-5 для немедленного исправления

~~1. **`get_db()` без rollback/finally** → утечка транзакций при ошибках~~ ✅ **DONE**  
~~2. **`_allocation_lock` — in-process only** → дубликаты IP при >1 worker~~ ✅ **DONE (pg_advisory_xact_lock)**  
~~3. **Sync I/O в async функциях** → блокировка event loop~~ ✅ **DONE (run_in_executor)**  
4. **Нет DB health check** → `/health` не проверяет PostgreSQL ✅ **DONE (ARCH + health.py)**  
~~5. **`uuid.uuid4()` вызывается на каждый запрос даже при наличии X-Request-ID**~~ ✅ **DONE (SEC-3)**

## Приоритизация

```
✅ Неделя 1: 01_CRITICAL.md (все 3 пункта) + DB-6 + SEC-5
✅ Неделя 2: 03_DATABASE.md (#DB-1..#DB-5) + 04_SECURITY.md (#SEC-1..#SEC-4)
✅ Неделя 3: 02_ARCHITECTURE.md (#ARCH-1..#ARCH-6) + 05_CODE_QUALITY.md (#CQ-1..#CQ-8)
✅ Неделя 4: 06_TESTING.md — TEST-1 ✅, TEST-2 ✅, TEST-3 ✅, TEST-4 ✅, TEST-5 ✅
```
