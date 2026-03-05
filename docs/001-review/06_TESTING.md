# Тестирование

## TEST-1: Нет теста на DB health / connection failure ✅ DONE

**Было:** `/health` не проверял PostgreSQL — при упавшей БД возвращал `"ok"`.

**Стало:**
- `health.py`: `SELECT 1` + `db_ok: bool` в `HealthResponse`
- `test_api_basic.py`: `test_health_db_failure_returns_degraded` — подменяет `get_db` через `dependency_overrides` на mock session с `execute.side_effect = RuntimeError`, проверяет `db_ok=False` + `status="degraded"`
- `test_health_endpoint` расширен: проверяет все 7 полей ответа включая `db_ok is True` и `version == "1.0.0"`

---

## TEST-2: Нет тестов на concurrent access / race conditions ✅ DONE

**Было:** 40 тестов — все последовательные, нет coverage конкурентных сценариев.

**Стало — 4 теста с `asyncio.gather()`:**
- `test_concurrent_issue_same_name` — два issue с одним именем (SQLite: [201,201], PG: [201,409])
- `test_concurrent_issue_different_names_get_unique_ips` — оба 201 + уникальные IP
- `test_concurrent_issue_and_revoke` — issue + revoke параллельно → [200, 201]
- `test_concurrent_double_revoke` — двойной revoke (SQLite: [200,200], PG: [200,409])

**Бонус-фикс:** тесты выявили отсутствие row-level lock на revoke. Добавлен
`select(Client).where(...).with_for_update()` в `revoke_client()` — на PG
второй concurrent revoke будет ждать lock и получит 409. На SQLite — no-op.

---

## TEST-3: Тесты не покрывают пограничные значения pagination ✅ DONE

**Было:** только `page=1,page_size=2` и `page=3,page_size=2`.

**Стало — 7 тестов:**
- `test_list_clients_pagination_invalid` — 5 parametrized кейсов (`page=0`, `page=-1`, `page_size=0`, `page_size=-5`, `page_size=201`) → все 422
- `test_list_clients_pagination_beyond_data` — `page=999` → пустой список, `total=1`
- `test_list_clients_pagination_max_page_size` — `page_size=200` (граница) → 200 OK

---

## TEST-4: `conftest.py` — `from conftest import HEADERS` ✅ DONE

**Было:** `from conftest import HEADERS` и `from conftest import async_session_test` — хрупкие
импорты, работающие только потому что pytest добавляет `tests/` в `sys.path`.

**Стало:**
- `conftest.py`: добавлены фикстуры `auth_headers` и `db_session_factory`, удалена константа `HEADERS`
- `test_api_basic.py`: 5 функций получили `auth_headers` параметр; `test_health_db_failure_returns_degraded` использует save/restore `dependency_overrides` вместо `from conftest import override_get_db`
- `test_api_clients.py`: 25 функций получили `auth_headers` параметр; `test_revoke_expired_client_409` использует `db_session_factory` фикстуру
- `test_expiry.py`: 4 функции получили `db_session_factory` параметр вместо импорта `async_session_test`
- **Ноль** `from conftest import` в тестах — всё через pytest fixture injection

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
