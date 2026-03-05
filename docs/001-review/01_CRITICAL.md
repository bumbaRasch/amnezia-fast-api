# CRITICAL — блокирует продакшн

> ✅ Все 3 пункта закрыты 2026-03-05 — 40/40 тестов проходят

---

## ✅ CRIT-1: `get_db()` без rollback / finally — **RESOLVED**

**Файл:** `app/database.py`

**Было:**
```python
async def get_db() -> AsyncSession:  # type: ignore[misc]
    async with async_session() as session:
        yield session
```

**Проблема:**
Если в ходе обработки запроса возникает исключение (например, `IntegrityError`
при дублировании ключа), сессия закрывается context manager'ом, но **без
явного rollback**. В SQLAlchemy 2.0 `AsyncSession.__aexit__` делает `close()`
(а не `rollback()`), что приводит к утечке незакрытых транзакций в пуле asyncpg.

**Решение:**
```python
from collections.abc import AsyncGenerator

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with async_session() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
```

Также обновлён `tests/conftest.py::override_get_db` для паритета.

**Бонус (DB-6):** Добавлены `connect_args={"timeout": 10}` и `pool_timeout=5`
для asyncpg — больше нет бесконечного ожидания при зависшем PostgreSQL.

---

## ✅ CRIT-2: `_allocation_lock` — in-process asyncio.Lock — **RESOLVED**

**Файл:** `app/routers/clients.py`

**Было:**
```python
# app/wg.py
_allocation_lock = asyncio.Lock()

# app/routers/clients.py
async with _allocation_lock:
    result = await _issue_one(...)
```

**Проблема:**
`asyncio.Lock()` защищает от конкурентного доступа **только внутри одного
процесса**. При `--workers 2+` каждый воркер имеет свой экземпляр лока.
Два воркера одновременно выделяют один и тот же IP → сломанный VPN для двух клиентов.

**Решение:**
```python
_ALLOC_LOCK_ID = 0xA110C10

async def _acquire_allocation_lock(db: AsyncSession) -> None:
    dialect = db.bind.dialect.name if db.bind else "unknown"
    if dialect == "postgresql":
        from sqlalchemy import text
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": _ALLOC_LOCK_ID},
        )
    # Для SQLite (тесты) — no-op, single-writer и так.

# В endpoint-ах:
await _acquire_allocation_lock(db)
result = await _issue_one(req, db, client_ip)
await db.commit()
```

Лок снимается автоматически при COMMIT/ROLLBACK.
Многопроцессный deployment с `uvicorn --workers N` теперь безопасен.

---

## ✅ CRIT-3: Sync I/O в async функциях блокирует event loop — **RESOLVED**

**Файл:** `app/wg.py`

**Проблема:**
Функции объявлены как `async def`, но выполняют **синхронные** файловые операции
(`Path.read_text()`, `Path.write_text()`, `open()`, `Path.unlink()`).
Один такой вызов блокирует весь event loop на время disk I/O (5–100ms на NFS/overlay).

**Решение:** Все файловые операции переведены на `loop.run_in_executor(None, ...)`:

| Функция | Операции |
|---|---|
| `read_server_config()` | `Path.exists()`, `Path.read_text()` |
| `get_server_public_key()` | `Path.exists()`, `Path.read_text()` |
| `add_peer_to_server()` | `open(..., "a")` → вынесено в `_append_text()` helper |
| `remove_peer_from_server()` | `Path.exists()`, `read_text()`, `write_text()` |
| `save_client_config_file()` | `Path.mkdir()`, `Path.write_text()` |
| `delete_client_config_file()` | `Path.exists()`, `Path.unlink()` |

```python
loop = asyncio.get_running_loop()
return await loop.run_in_executor(
    None, partial(local_path.read_text, encoding="utf-8")
)
```

**Бонус (SEC-5):** В `add_peer_to_server()` вызов `rm -f` для PSK-файла обёрнут
в `try/finally` — PSK удаляется даже при ошибке `awg set`.
