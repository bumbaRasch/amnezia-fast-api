# База данных и миграции

## ✅ DB-1: Нет индекса на `clients.status` — **RESOLVED**

**Файл:** `app/models.py` → `__table_args__`

**Было:** Колонка `status` без индекса → full table scan.

**Решение:**
- Добавлен `index=True` на поле `status` (per-column).
- Добавлен composite `Index("ix_clients_status_expires_at", "status", "expires_at")` для expiry checker.
- Alembic-миграция `4e86f2d32cfd` создаёт оба индекса.

---

## ✅ DB-2: Нет индекса на `clients.expires_at` — **RESOLVED**

**Файл:** `app/models.py` → `__table_args__`

**Было:** Background task `expire_clients_once()` делал full table scan каждые 5 минут.

**Решение:** Покрыто composite index `ix_clients_status_expires_at` (см. DB-1).

---

## ✅ DB-3: `client.name` не unique на уровне БД — **RESOLVED**

**Файл:** Alembic-миграция `4e86f2d32cfd`

**Было:** Уникальность имени среди active проверялась только в коде (`_issue_one`).
При race condition возможны дубли.

**Решение:**
- Partial unique index `uq_clients_name_active` создаётся в Alembic-миграции
  как raw SQL: `CREATE UNIQUE INDEX uq_clients_name_active ON clients (name) WHERE status = 'active'`.
- Индекс PostgreSQL-only (не помещён в `__table_args__`, чтобы не ломать SQLite-тесты).
- Application-level проверка в `_issue_one()` остаётся для всех диалектов.

---

## ✅ DB-4: `Enum` тип в PostgreSQL — сложность добавления значений — **RESOLVED**

**Файл:** `app/models.py`

**Было:** Нативный PG `ENUM clientstatus` — необратимая операция при добавлении значений.

**Решение:**
- `status` теперь `String(16)` + `CheckConstraint("status IN ('active','revoked','expired')")`.
- Python `ClientStatus(str, Enum)` используется как constants, значения хранятся как plain text.
- Alembic-миграция `4e86f2d32cfd` конвертирует данные и удаляет старый PG ENUM тип.

---

## ✅ DB-5: `audit_log.client_name` — строка, не FK — **RESOLVED**

**Файл:** `app/models.py`, `app/routers/clients.py`, `app/main.py`

**Было:** `client_name` хранился как plain string без ссылочной целостности.

**Решение:**
- Добавлен `client_id: Mapped[int | None]` → FK `clients.id` с `ondelete="SET NULL"`.
- `client_name` сохранён как денормализованный snapshot.
- Все вызовы `AuditLog(...)` в `_issue_one`, `revoke_client`, `expire_clients_once` обновлены — передают `client_id=client.id`.
- Добавлены `relationship()` на обеих моделях.

---

## ✅ DB-6: Нет `connect_timeout` для asyncpg — **RESOLVED**

**Файл:** `app/database.py`

**Решение:**
```python
_engine_kwargs["connect_args"] = {"timeout": 10}  # asyncpg connect timeout
_engine_kwargs["pool_timeout"] = 5  # max seconds to wait for a pool slot
```

Применяется только для PostgreSQL-ветки (не для SQLite в тестах).
