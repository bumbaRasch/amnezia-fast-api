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

## TEST-5: Нет тестов на Alembic миграции ✅ DONE

**Было:** При переходе на PostgreSQL + Alembic нет тестов проверяющих корректность миграций.

**Стало — 3 теста против реального PostgreSQL 16 (Docker):**
- `test_upgrade_downgrade_cycle` — полный цикл downgrade→upgrade→downgrade→upgrade без ошибок
- `test_schema_matches_orm_after_upgrade` — `compare_metadata()` против psycopg2-соединения: diff пустой
- `test_current_head_matches_alembic_history` — `alembic current` содержит `head`

**Технические детали:**
- Контейнер управляется напрямую (`docker run/rm`) — `module`-scoped для скорости
- Alembic команды выполняются через `subprocess` + `DATABASE_URL` env var — изолирует от pytest-asyncio event loop
- Тесты пропускаются если Docker недоступен (`pytest.mark.skipif`)
- Маркер `pytest.mark.docker` в `pyproject.toml` для избирательного запуска

**Bonus-фиксы, выявленные при написании тестов:**
- Добавлена миграция `a1b2c3d4e5f6_week3_column_renames.py` (CQ-3 + CQ-5 rename — была в ORM но не в Alembic)
- `app/models.py`: добавлен `Index("uq_clients_name_active", "name", unique=True, postgresql_where=..., sqlite_where=...)` — partial unique index теперь явно в ORM metadata (тест `test_schema_matches_orm_after_upgrade` стал зелёным)
- `app/routers/clients.py`: добавлен `except IntegrityError` вокруг `db.flush()` в `_issue_one()` → 409 вместо 500 при race condition; тест `test_concurrent_issue_same_name` упрощён до строгого `[201, 409]`

**Итог: 82/82 тестов зелёных** (79 SQLite + 3 Docker/PG)

---

## Post-review: Multi-Server Testing (Day 5)

После завершения code review (Week 4) был выполнен 5-дневный multi-server рефакторинг.
На Day 5 добавлено **102 новых теста**, доведя итого до **184 тестов** (181 SQLite + 3 Docker/PG), покрытие ~80%.

### Новые тестовые файлы
- `test_transports.py` — unit-тесты DockerLocalTransport, SSHDockerTransport, factory caching
- `test_server_selection.py` — тесты стратегий выбора сервера (explicit, sticky, least-loaded)
- `test_api_servers.py` — полное покрытие Servers CRUD API (create, list, get, update, delete, sync, health)

### Обновлённые тестовые файлы
- `test_api_clients.py` — issue/batch с `server_id`, server selection при выдаче
- `test_expiry.py` — expiry для клиентов на конкретных серверах
- `test_unit_wg.py` — `build_client_config` с custom `ServerParams`
- `conftest.py` — `mock_wg` расширен транспортными моками, фикстура `default_server`
