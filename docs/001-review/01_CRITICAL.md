# CRITICAL — блокирует продакшн

## CRIT-1: `get_db()` без rollback / finally

**Файл:** `app/database.py:48-50`

```python
# Текущий код
async def get_db() -> AsyncSession:  # type: ignore[misc]
    async with async_session() as session:
        yield session
```

**Проблема:**  
Если в ходе обработки запроса возникает исключение (например, `IntegrityError`
при дублировании ключа), сессия закрывается context manager'ом, но **без
явного rollback**. В SQLAlchemy 2.0 `AsyncSession.__aexit__` делает `close()`
(а не `rollback()`), что приводит к:

- предупреждениям `"Transaction was rolled back due to a disconnect or
  Session.close() being called before the last transaction"` в логах;
- потенциальной утечке незакрытых транзакций в пуле asyncpg, если close()
  вызывается во время активной транзакции.

**Рекомендация (FastAPI + SQLAlchemy best practice из Context7):**

```python
async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with async_session() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
```

**Impact:** Утечка транзакций → исчерпание пула → 500 под нагрузкой.

---

## CRIT-2: `_allocation_lock` — in-process asyncio.Lock

**Файл:** `app/wg.py:26`

```python
_allocation_lock = asyncio.Lock()
```

**Проблема:**  
`asyncio.Lock()` защищает от конкурентного доступа **только внутри одного
процесса**. Если запустить uvicorn с `--workers 2+` (или Gunicorn с несколькими
воркерами), каждый процесс получит свой экземпляр лока.

Результат: два запроса в разных воркерах одновременно вызовут `allocate_ip()`,
прочитают одинаковый конфиг, выделят **одинаковый IP**, и один из `awg set peer`
перезатрёт другой.

**Рекомендация:**  
Перейти на PostgreSQL advisory lock или `SELECT ... FOR UPDATE`:

```python
# Вариант 1: advisory lock
await db.execute(text("SELECT pg_advisory_xact_lock(1)"))

# Вариант 2: выделять IP из таблицы ip_pool с FOR UPDATE
result = await db.execute(
    select(IpPool)
    .where(IpPool.allocated == False)
    .order_by(IpPool.ip)
    .limit(1)
    .with_for_update()
)
```

Также IP-аллокацию стоит перенести из чтения конфиг-файла в БД-таблицу — это
устранит зависимость от файловой системы и сделает аллокацию атомарной.

**Impact:** Дубликаты IP → сломанный VPN для двух клиентов.

---

## CRIT-3: Sync I/O в async функциях блокирует event loop

**Файлы:**
- `app/wg.py` → `read_server_config()` строка ~75: `local_path.read_text()`
- `app/wg.py` → `save_client_config_file()` строка ~286: `path.write_text()`
- `app/wg.py` → `delete_client_config_file()` строка ~303: `path.unlink()`
- `app/wg.py` → `add_peer_to_server()` строка ~229: `open(local_conf, "a")`
- `app/wg.py` → `get_server_public_key()` строка ~99: `key_file.read_text()`

**Проблема:**  
Все эти функции объявлены как `async def` но выполняют **синхронные** файловые
операции (`Path.read_text()`, `Path.write_text()`, `open()`, `Path.unlink()`).

В asyncio один такой вызов блокирует **весь event loop** на время disk I/O.
На NFS / Docker overlay / медленном диске это могут быть десятки миллисекунд,
в течение которых API не обрабатывает другие запросы.

**Рекомендация:**

```python
import asyncio
from functools import partial

async def read_server_config() -> str:
    local_path = Path(settings.awg_config_path)
    if local_path.exists():
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, partial(local_path.read_text, encoding="utf-8")
        )
    ...
```

Или использовать `aiofiles` (но `run_in_executor` достаточно и не добавляет
зависимость).

**Impact:** Деградация latency под конкурентной нагрузкой, особенно при
batch-issue (до 100 файловых записей подряд).
