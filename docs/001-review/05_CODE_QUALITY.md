# Качество кода

## ✅ CQ-1: `get_db()` — неправильная type annotation

**Статус:** DONE (уже было исправлено ранее)

Тип уже `AsyncGenerator[AsyncSession, None]` с `from collections.abc import AsyncGenerator`.

---

## ✅ CQ-2: Имя `auth` конфликтует с модулем

**Статус:** DONE (Week 3)

**Было:** `from app.auth import auth` — путаница с модулем.

**Стало:** `from app.auth import require_auth`. Все `Depends(auth)` → `Depends(require_auth)`.

---

## ✅ CQ-3: `allowed_ips` — перегрузка имени

**Статус:** DONE (Week 3)

**Было:** `settings.allowed_ips`, `Client.allowed_ips` — две разных концепции.

**Стало:**
- `settings.auth_ip_allowlist` (Авторизация)
- `Client.wg_allowed_ips` (WireGuard маршрутизация)

Alembic миграция: `allowed_ips` → `wg_allowed_ips` в БД.

---

## ✅ CQ-4: Нет `__repr__` на ORM-моделях

**Статус:** DONE (Week 3 + post-review fix)

**Стало:** `Client.__repr__` и `AuditLog.__repr__` добавлены.

**Post-review fix:** Удалён дубликат `__repr__` на AuditLog (копипаст-баг).

---

## ✅ CQ-5: `expire_clients_once` использует `revoked_at` для expired клиентов

**Статус:** DONE (Week 3)

**Было:** `client.revoked_at = now` — семантически неверно.

**Стало:** `revoked_at` → `deactivated_at` (покрывает и revoke, и expire).
Alembic миграция: `revoked_at` → `deactivated_at` в БД.

---

## ✅ CQ-6: Dockerfile Python 3.12 vs dev Python 3.14

**Статус:** DONE (Week 3)

**Было:** `FROM python:3.12-slim` в Dockerfile, dev = 3.14.

**Стало:** `FROM python:3.14-slim`. Типизация обновлена:
`Optional[X]` → `X | None`, `typing.List` → `list` (post-review).

---

## ✅ CQ-7: Логирование — plain text, не JSON

**Статус:** DONE (Week 3 + post-review upgrade)

**Было:** `logging.basicConfig(format="%(asctime)s ...")` — plain text.

**Стало:** `structlog` с `ProcessorFormatter` + `JSONRenderer`.
Все логи (structlog + foreign: uvicorn, sqlalchemy, asyncpg) идут через JSON.
Добавлен `CallsiteParameterAdder` (filename, func_name, lineno).
Модуль: `app/logging_config.py`.

---

## ✅ CQ-8: `_AuditLogAdapter` — необычный паттерн

**Статус:** DONE (Week 3)

**Было:** `_AuditLogAdapter = AuditLogItem.model_validate` — неочевидный алиас.

**Стало:** Инлайн `AuditLogItem.model_validate(r, from_attributes=True)` в `audit.py`.
`AuditLogItem` получил `ConfigDict(from_attributes=True)` (post-review).
