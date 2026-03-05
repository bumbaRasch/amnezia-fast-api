# Code Review — Сводка

> Дата: 2026-03-05  
> Ревизия: post-PG-migration (40/40 тестов)  
> Автор: senior Python review

## Общая оценка

Код написан грамотно: Zero Knowledge архитектура, strict regex валидация,
constant-time сравнение токенов, path traversal защита, async everywhere.
Однако при внимательном разборе выявлены слабые места, которые **станут
техническим долгом** если не закрыть сейчас.

## Статистика

| Серьёзность | Количество | Где описано |
|---|---|---|
| CRITICAL (блокирует прод) | 3 | [01_CRITICAL.md](01_CRITICAL.md) |
| Архитектура / дизайн | 6 | [02_ARCHITECTURE.md](02_ARCHITECTURE.md) |
| База данных / миграции | 6 | [03_DATABASE.md](03_DATABASE.md) |
| Безопасность | 5 | [04_SECURITY.md](04_SECURITY.md) |
| Качество кода | 8 | [05_CODE_QUALITY.md](05_CODE_QUALITY.md) |
| Тесты | 5 | [06_TESTING.md](06_TESTING.md) |
| **Итого** | **33** | |

## TOP-5 для немедленного исправления

1. **`get_db()` без rollback/finally** → утечка транзакций при ошибках
2. **`_allocation_lock` — in-process only** → дубликаты IP при >1 worker
3. **Sync I/O в async функциях** → блокировка event loop
4. **Нет DB health check** → `/health` не проверяет PostgreSQL
5. **`uuid.uuid4()` вызывается на каждый запрос даже при наличии X-Request-ID**

## Приоритизация

```
Неделя 1: 01_CRITICAL.md (все 3 пункта)
Неделя 2: 03_DATABASE.md (#DB-1..#DB-3) + 04_SECURITY.md (#SEC-1..#SEC-2)
Неделя 3: 02_ARCHITECTURE.md + 05_CODE_QUALITY.md
Неделя 4: 06_TESTING.md
```
