# Тестирование

## TEST-1: Нет теста на DB health / connection failure

**Текущее:** `/health` проверяет Docker container и AWG peers, но **не пингует
PostgreSQL**. Если БД умерла — health вернёт `"ok"`, а следующий запрос упадёт
с 500.

**Рекомендация:**  
Добавить `SELECT 1` в health endpoint и тест на это:

```python
@router.get("/health")
async def health(..., db: AsyncSession = Depends(get_db)):
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    ...
    return HealthResponse(status="ok" if container and db_ok else "degraded", db_connected=db_ok, ...)
```

---

## TEST-2: Нет тестов на concurrent access / race conditions

40 тестов запускаются последовательно. Нет тестов проверяющих:
- Два одновременных `issue` с одинаковым именем;
- Два одновременных `issue` (race на IP allocation);
- `issue` + `revoke` одновременно.

**Рекомендация:**  
Добавить `pytest-asyncio` тесты с `asyncio.gather()`:

```python
@pytest.mark.asyncio
async def test_concurrent_issue_same_name(client, mock_wg):
    results = await asyncio.gather(
        client.post("/api/v1/clients/issue", headers=HEADERS, json={"name": "race"}),
        client.post("/api/v1/clients/issue", headers=HEADERS, json={"name": "race"}),
    )
    statuses = sorted(r.status_code for r in results)
    assert statuses == [201, 409]  # один создался, другой — конфликт
```

---

## TEST-3: Тесты не покрывают пограничные значения pagination

Текущие тесты:
- `page=1, page_size=2` — работает;
- `page=3, page_size=2` — последняя страница.

Отсутствует проверка:
- `page=0` → должен по валидации вернуть 422 (есть `ge=1`);
- `page_size=0` → 422;
- `page_size=201` → 422 (есть `le=200`);
- Очень большой `page` (больше данных) → пустой список;
- Negative values.

---

## TEST-4: `conftest.py` — `from conftest import HEADERS`

**Файл:** `tests/test_api_basic.py:7`, `tests/test_api_clients.py:12`

```python
from conftest import HEADERS
```

Работает, потому что pytest добавляет `tests/` в `sys.path`, но это:
- Хрупкий import (сломается при запуске из другой директории);
- Не стандартный pytest-паттерн.

**Рекомендация:**  
Сделать `HEADERS` фикстурой:

```python
# conftest.py
@pytest.fixture
def auth_headers():
    return {"Authorization": f"Bearer {settings.api_bearer_token.get_secret_value()}"}
```

Или использовать `tests/` как package (добавить `__init__.py`) и
импортировать как `from tests.conftest import HEADERS`.

---

## TEST-5: Нет тестов на Alembic миграции

После перехода на PostgreSQL + Alembic, нет тестов проверяющих:
- `upgrade()` + `downgrade()` работают без ошибок;
- Схема после `upgrade()` совпадает с ORM-моделями (autogenerate diff = empty);
- Повторный `alembic upgrade head` — идемпотентный.

**Рекомендация:**  
Классический паттерн:

```python
@pytest.mark.asyncio
async def test_alembic_up_down(tmp_database_url):
    """Verify migrations apply and revert cleanly."""
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", tmp_database_url)

    # upgrade
    command.upgrade(alembic_cfg, "head")
    # downgrade
    command.downgrade(alembic_cfg, "base")
    # upgrade again
    command.upgrade(alembic_cfg, "head")
```

Для этого нужен test-PG (можно `testcontainers-python` или `pytest-postgresql`).
