# База данных и миграции

## DB-1: Нет индекса на `clients.status`

**Файл:** `app/models.py:49` / `alembic/versions/0b540d1bae19_initial_schema.py`

Колонка `status` используется в:
- `list_clients` — `WHERE status = ?`
- `expire_clients_once` — `WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= now()`
- `_issue_one` — `WHERE name = ? AND status = 'active'`

Без индекса — full table scan при каждом запросе.

**Рекомендация:**  
Добавить `index=True` на `status` в модели и создать миграцию:

```python
# models.py
status: Mapped[ClientStatus] = mapped_column(
    Enum(ClientStatus), default=ClientStatus.active, nullable=False, index=True
)
```

Ещё лучше — composite index для expiry checker:

```python
from sqlalchemy import Index
Index('ix_clients_status_expires_at', Client.status, Client.expires_at)
```

---

## DB-2: Нет индекса на `clients.expires_at`

**Файл:** `app/models.py:57`

Background task `expire_clients_once()` использует:
```sql
WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= now()
```

Без индекса на `expires_at` (или composite с `status`) — полный перебор таблицы
каждые 5 минут.

---

## DB-3: `client.name` не unique на уровне БД

**Файл:** `app/models.py:35`, `app/routers/clients.py:91-97`

Уникальность имени проверяется **в коде** (только среди active):
```python
name_check = await db.execute(
    select(Client).where(Client.name == req.name, Client.status == ClientStatus.active)
)
```

Но на уровне БД `name` имеет только `index=True`, не `unique=True`.
Это design choice (разрешает reuse имени после revoke), но:

- При race condition (два запроса одновременно, >1 worker) можно
  создать двух active клиентов с одним именем;
- Нет partial unique index для PostgreSQL.

**Рекомендация:**  
Partial unique index:
```sql
CREATE UNIQUE INDEX uq_clients_name_active
ON clients (name) WHERE status = 'active';
```

В Alembic:
```python
op.create_index(
    'uq_clients_name_active', 'clients', ['name'],
    unique=True, postgresql_where=sa.text("status = 'active'")
)
```

---

## DB-4: `Enum` тип в PostgreSQL — сложность добавления значений

**Файл:** `app/models.py:14-18`

```python
class ClientStatus(str, enum.Enum):
    active = "active"
    revoked = "revoked"
    expired = "expired"
```

PostgreSQL создаёт нативный `ENUM` тип. Добавление нового значения
(например, `suspended`) потребует:

```sql
ALTER TYPE clientstatus ADD VALUE 'suspended';
```

Это **необратимая** операция (нельзя удалить значение из ENUM в PG).

**Рекомендация:**  
Для простоты использовать `String(16)` с `CheckConstraint`:

```python
status: Mapped[str] = mapped_column(
    String(16), default="active", nullable=False, index=True
)
__table_args__ = (
    CheckConstraint("status IN ('active','revoked','expired')", name="ck_clients_status"),
)
```

Либо оставить Enum, но документировать миграционный паттерн для добавления
значений.

---

## DB-5: `audit_log.client_name` — строка, не FK

**Файл:** `app/models.py:66`

`client_name` хранится как обычная строка, а не FK на `clients.id` или
`clients.name`. Это **осознанный выбор** (аудит должен пережить удаление
клиента), но:

- Нет гарантии ссылочной целостности;
- При переименовании клиента (не реализовано, но возможно) лог будет
  указывать на старое имя.

**Рекомендация:**  
Добавить `client_id: Mapped[int | None]` как FK на `clients.id`
с `SET NULL` on delete. Оставить `client_name` как денормализованный snapshot.

---

## DB-6: Нет `connect_timeout` для asyncpg

**Файл:** `app/database.py:34-36`

```python
_engine_kwargs["pool_pre_ping"] = True
```

`pool_pre_ping` проверяет, что соединение «живое», но нет ограничения на
время подключения. Если PostgreSQL зависнет (не отвечает на SYN), запрос
будет ждать **бесконечно** (default asyncpg timeout = None).

**Рекомендация:**

```python
_engine_kwargs["connect_args"] = {"timeout": 10}  # asyncpg connect timeout
_engine_kwargs["pool_timeout"] = 5  # wait for pool slot
```
