# Качество кода

## CQ-1: `get_db()` — неправильная type annotation

**Файл:** `app/database.py:48`

```python
async def get_db() -> AsyncSession:  # type: ignore[misc]
```

Это async generator, а не coroutine. Правильный тип:

```python
from collections.abc import AsyncGenerator

async def get_db() -> AsyncGenerator[AsyncSession, None]:
```

`# type: ignore` скрывает реальную ошибку.

---

## CQ-2: Имя `auth` конфликтует с модулем

**Файл:** `app/auth.py:59-65`

Функция зависимости называется `auth`, модуль тоже `app.auth`.
В `clients.py`:
```python
from app.auth import auth
```

Это вызывает путаницу. Лучше: `require_auth`, `authenticated`, или `verify_access`.

---

## CQ-3: `allowed_ips` — перегрузка имени

`settings.allowed_ips` — IP-allowlist для авторизации (auth.py)  
`Client.allowed_ips` — WireGuard AllowedIPs для маршрутизации (models.py)  
`settings.awg_subnet` — подсеть для аллокации

Три разных концепции с похожими именами. Рекомендация:
- `settings.auth_ip_allowlist` (вместо `settings.allowed_ips`)
- `Client.wg_allowed_ips` (вместо `Client.allowed_ips`)

---

## CQ-4: Нет `__repr__` на ORM-моделях

**Файл:** `app/models.py`

При дебаге в логах `Client` и `AuditLog` отображаются как
`<Client object at 0x7f...>`. Добавить:

```python
class Client(Base):
    ...
    def __repr__(self) -> str:
        return f"<Client id={self.id} name={self.name!r} status={self.status.value}>"

class AuditLog(Base):
    ...
    def __repr__(self) -> str:
        return f"<AuditLog id={self.id} action={self.action!r} client={self.client_name!r}>"
```

---

## CQ-5: `expire_clients_once` использует `revoked_at` для expired клиентов

**Файл:** `app/main.py:68-69`

```python
client.status = ClientStatus.expired
client.revoked_at = now
```

Семантически `revoked_at` ≠ `expired_at`. Клиент может быть revoked вручную
(с причиной) или expired автоматически. Текущий код не различает эти случаи.

**Рекомендация:**  
Переименовать `revoked_at` → `deactivated_at`, или добавить отдельное поле
`expired_at`.

---

## CQ-6: Dockerfile Python 3.12 vs dev Python 3.14

**Файл:** `Dockerfile:1`

```dockerfile
FROM python:3.12-slim AS base
```

Система разработки: Python 3.14.3. Продакшн-образ: 3.12.
Позитивный момент — тесты гоняются на 3.14, но в проде код может столкнуться
с отсутствием 3.13/3.14 фич или наоборот.

**Рекомендация:**  
Выбрать одну версию. Для прода стабильнее использовать `python:3.12-slim`
и тестировать тоже на 3.12 (через CI matrix).

---

## CQ-7: Логирование — plain text, не JSON

**Файл:** `app/main.py:32-35`

```python
logging.basicConfig(
    level=...,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
```

Для observability (Loki, CloudWatch, ELK) нужен structured JSON logging.

**Рекомендация:**  
`python-json-logger` или `structlog`:

```python
from pythonjsonlogger import jsonlogger

handler = logging.StreamHandler()
handler.setFormatter(jsonlogger.JsonFormatter(
    "%(asctime)s %(levelname)s %(name)s %(message)s"
))
logging.root.handlers = [handler]
```

---

## CQ-8: `_AuditLogAdapter` — необычный паттерн

**Файл:** `app/routers/audit.py:15`

```python
_AuditLogAdapter = AuditLogItem.model_validate
```

Это создаёт alias на bound method Pydantic модели. Работает, но:
- Не очевидно при чтении;
- Потеряется при monkey-patching / mocking;
- IDE не покажет type hints.

**Рекомендация:**  
Использовать `model_validate` напрямую для ясности:

```python
items = [AuditLogItem.model_validate(r, from_attributes=True) for r in rows]
```
