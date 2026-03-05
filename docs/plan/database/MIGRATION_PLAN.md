# PostgreSQL Migration Plan

## Статус: ✅ ВЫПОЛНЕНО  
## Дата плана: 2026-03-05  
## Дата завершения: 2026-03-06

---

## 1. Зачем

| Проблема SQLite | Решение PostgreSQL |
|---|---|
| Один файл — нет concurrent writes | MVCC, полноценная конкурентность |
| Нет сетевого доступа (multi-node невозможен) | TCP, можно подключаться с нескольких API-инстансов |
| Нет ENUM на уровне БД | Нативные PostgreSQL ENUM |
| `func.now()` → SQLite-specific `CURRENT_TIMESTAMP` | `now()` с полной timezone-aware логикой |
| Нет connection pooling | asyncpg pool (`pool_size`, `max_overflow`) |
| Нет миграционного тулинга | Alembic autogenerate |

---

## 2. Что добавляем

### 2.1 Новые зависимости

```
# requirements.txt — добавлено:
asyncpg==0.31.0          # async PostgreSQL driver
alembic==1.18.3          # schema migrations
```

`aiosqlite` остаётся — для тестов (in-memory SQLite).

### 2.2 PostgreSQL в Docker Compose

```yaml
# docker-compose.yml — новый сервис:
services:
  postgres:
    image: postgres:17-alpine
    container_name: amnezia-pg
    restart: unless-stopped
    environment:
      POSTGRES_USER: ${PG_USER}
      POSTGRES_PASSWORD: ${PG_PASSWORD}
      POSTGRES_DB: ${PG_DB}
    volumes:
      - pg_data:/var/lib/postgresql/data
    ports:
      - "127.0.0.1:5432:5432"
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ${PG_USER} -d ${PG_DB}"]
      interval: 5s
      timeout: 3s
      retries: 5
    security_opt:
      - no-new-privileges:true
    read_only: true
    tmpfs:
      - /run
      - /tmp

volumes:
  pg_data:
```

### 2.3 Переменные окружения (.env)

```bash
# === Database (PostgreSQL) ===
PG_USER=<openssl rand -hex
PG_PASSWORD=<openssl rand -hex 24>        # 48-char hex
PG_DB=amnezia_db_new_2121
PG_HOST=postgres                           # docker service name
PG_PORT=5432
DATABASE_URL=postgresql+asyncpg://${PG_USER}:${PG_PASSWORD}@${PG_HOST}:${PG_PORT}/${PG_DB}

# === Connection Pool ===
DB_POOL_SIZE=5           # QueuePool maintained connections
DB_MAX_OVERFLOW=10       # extra connections under load
```

Генерация паролей при первом деплое:
```bash
# Одна команда — генерит .env с безопасными секретами
PG_USER=$(openssl rand -hex )
PG_PASSWORD=$(openssl rand -hex 24)
API_TOKEN=$(openssl rand -base64 48)
echo "PG_PASSWORD=${PG_PASSWORD}" >> .env
echo "API_BEARER_TOKEN=${API_TOKEN}" >> .env
```

### 2.4 .env.example — обновление

```dotenv
# === Database ===
# SQLite (dev/testing):
# DATABASE_URL=sqlite+aiosqlite:///./data/amnezia_api.db
# PostgreSQL (production):
DATABASE_URL=postgresql+asyncpg://amnezia_api:CHANGE_ME@postgres:5432/amnezia

## PostgreSQL credentials (used by docker-compose)
PG_USER=<openssl rand -hex
PG_PASSWORD=CHANGE_ME_USE_openssl_rand_hex_24
PG_DB=amnezia
PG_HOST=postgres
PG_PORT=5432

# === Connection Pool ===
DB_POOL_SIZE=5
DB_MAX_OVERFLOW=10
```

---

## 3. Изменения в коде

### 3.1 `app/config.py` — новые поля

```python
# --- DB Pool ---
db_pool_size: int = 5
db_max_overflow: int = 10
```

### 3.2 `app/database.py` — адаптация engine

Текущий код уже условно обрабатывает SQLite vs другие драйверы:
```python
connect_args={"check_same_thread": False} if "sqlite" in _db_url else {},
```

Нужно добавить pool-параметры для PostgreSQL:
```python
_extra_kwargs = {}
if "sqlite" in _db_url:
    _extra_kwargs["connect_args"] = {"check_same_thread": False}
else:
    _extra_kwargs["pool_size"] = settings.db_pool_size
    _extra_kwargs["max_overflow"] = settings.db_max_overflow

engine = create_async_engine(
    _db_url,
    echo=settings.log_level == "DEBUG",
    **_extra_kwargs,
)
```

### 3.3 `app/models.py` — без изменений

Текущие модели уже PostgreSQL-совместимы:
- `Enum(ClientStatus)` — SQLAlchemy авто-создаст PostgreSQL ENUM
- `DateTime(timezone=True)` — корректно для `timestamptz`
- `String(N)` — `varchar(N)` в PostgreSQL
- `Text` — `text` в PostgreSQL
- `func.now()` — `now()` в PostgreSQL

**Изменений в моделях не требуется.**

---

## 4. Alembic

### 4.1 Нужен ли Alembic?

**Да.** Причины:
1. При SQLite мы пересоздавали таблицы через `Base.metadata.create_all` — это не production-safe
2. PostgreSQL миграции (ADD COLUMN, ALTER TYPE) нужно делать через DDL
3. Alembic autogenerate сравнивает ORM-модели с реальной схемой БД
4. Rollback (downgrade) при проблемных деплоях
5. Versioned schema — история всех изменений

### 4.2 Инициализация

```bash
cd /home/bumbarasch/my-tests/amnezia-fast-api
alembic init alembic
```

Создаёт:
```
alembic/
  env.py         # ← настроим async + autogenerate
  script.py.mako # шаблон миграций
  versions/      # миграционные скрипты
alembic.ini      # конфиг (sqlalchemy.url берём из .env)
```

### 4.3 `alembic.ini` — ключевые строки

```ini
[alembic]
script_location = alembic
# URL берём из env.py (программно из settings), не хардкодим
sqlalchemy.url =
```

### 4.4 `alembic/env.py` — async + autogenerate

```python
import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

# Import our models so autogenerate sees them
from app.database import Base
from app.config import settings
from app.models import Client, AuditLog  # noqa: F401 — register models

config = context.config
config.set_main_option("sqlalchemy.url", settings.database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline():
    url = config.get_main_option("sqlalchemy.url")
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection):
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations():
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online():
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
```

### 4.5 Первая миграция (initial schema)

```bash
# Генерируем начальную миграцию из текущих моделей
alembic revision --autogenerate -m "initial_schema"

# Применяем к PostgreSQL
alembic upgrade head
```

### 4.6 Удаляем `create_all` из app/main.py

В `lifespan()` заменяем:
```python
# БЫЛО:
async with engine.begin() as conn:
    await conn.run_sync(Base.metadata.create_all)

# СТАЛО:
# Миграции управляются через Alembic: `alembic upgrade head`
# create_all используется только в тестах (conftest.py)
```

---

## 5. Тесты

**Unit-тесты** продолжают использовать in-memory SQLite (54 теста):
```python
# conftest.py — без изменений:
TEST_DB_URL = "sqlite+aiosqlite://"
engine_test = create_async_engine(TEST_DB_URL, ...)
```

Причины:
- SQLite in-memory = мгновенный запуск, нет внешних зависимостей
- Все ORM-конструкции совместимы с обоими драйверами

**Migration-тесты** (3 теста) работают с реальным PostgreSQL 16 через Docker:
- `test_upgrade_downgrade_cycle` — полный цикл upgrade/downgrade/re-upgrade
- `test_schema_matches_orm_after_upgrade` — `compare_metadata()` vs ORM
- `test_current_head_matches_alembic_history` — `alembic current` содержит `head`

Запуск: `pytest tests/ -m docker` (требует Docker).  
CI: отдельный job `test-migrations` с PostgreSQL 16-alpine service.

---

## 6. Порядок выполнения

```
Шаг   Действие                               Файлы                      Статус
───────────────────────────────────────────────────────────────────────────
 1    requirements.txt: +asyncpg, +alembic    requirements.txt        ✅
 2    config.py: +db_pool_size/overflow        app/config.py           ✅
 3    database.py: pool kwargs для PG          app/database.py         ✅
 4    .env.example: PG vars                    .env.example            ✅
 5    docker-compose.yml: +postgres сервис     docker-compose.yml      ✅
 6    alembic init + async env.py              alembic/                ✅
 7    3 миграции --autogenerate             alembic/versions/       ✅
 8    main.py: убрать create_all               app/main.py             ✅
 9    Dockerfile: +alembic в image              Dockerfile              ✅
10    Прогон тестов (57/57)                  —                       ✅
```

---

## 7. Миграция данных (если есть SQLite с данными)

```bash
# Опционально: экспорт из SQLite → PostgreSQL
# Вариант 1: pgloader
pgloader ./data/amnezia_api.db postgresql://amnezia_api:xxx@localhost/amnezia

# Вариант 2: через API — re-issue всех активных клиентов (Zero Knowledge = секретов в БД нет)
```

---

## 8. Безопасность

| Что | Как |
|---|---|
| PG_PASSWORD | `openssl rand -hex 24` (48 символов hex) |
| API_BEARER_TOKEN | `openssl rand -base64 48` (64+ символов) |
| PostgreSQL слушает | Только `127.0.0.1:5432` (не `0.0.0.0`) |
| PG контейнер | `read_only: true`, `no-new-privileges` |
| DATABASE_URL в .env | Никогда не коммитим в git (.gitignore) |
| PG user | Отдельный `amnezia_api` (не `postgres` суперюзер) |
