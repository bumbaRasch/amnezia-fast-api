# Архитектура и дизайн

## ✅ ARCH-1: Idempotency через `HTTPException(status_code=200)`

**Статус:** DONE (Week 3)

**Было:** `raise HTTPException(status_code=200, ...)` — анти-паттерн,
exception handler мог перехватить, формат отличался от обычного ответа.

**Стало:** `return JSONResponse(status_code=200, content={...}, headers={"X-Idempotent": "true"})` в `issue_client()`. Хелпер `_issue_one()` возвращает `None` при идемпотентном дубле.

---

## ✅ ARCH-2: `list_clients` без total count

**Статус:** DONE (Week 3)

**Было:** `GET /clients` возвращал `list[ClientReadResponse]` без `total`.

**Стало:** `PaginatedClientsResponse(items, total, page, page_size)` в `schemas.py`.
`list_clients` делает `SELECT count(*)` + `SELECT ... OFFSET/LIMIT`.

---

## ✅ ARCH-3: IP-аллокация через чтение конфиг-файла

**Статус:** DONE (Week 3 + post-review fix)

**Было:** `allocate_ip()` читала весь awg0.conf и парсила регексами.

**Стало:** `_allocate_ip_from_db(db, extra_used)` в `clients.py` —
запрашивает `SELECT vpn_ip FROM clients WHERE status='active'`.
Старая `allocate_ip()` удалена из `wg.py` как мёртвый код.

**Post-review fix:** Добавлен explicit skip gateway IP (.1) —
ранее мог выделить IP сервера первому клиенту. Покрыто 2 unit-тестами.

---

## ✅ ARCH-4: `add_peer_to_server()` — non-atomic multi-step

**Статус:** DONE (Week 3)

**Было:** PSK temp-файл оставался при ошибке, рассинхрон не логировался.

**Стало:**
- `try/finally` — `rm -f` PSK-файла всегда, даже при ошибке `awg set`;
- Рассинхрон логируется как `WARNING` с `public_key[:8]` и `config_path`;
- Ошибка `raise` — не маскируется.

---

## ✅ ARCH-5: Двойной источник правды для конфига

**Статус:** DONE (Week 3)

**Было:** `add_peer_to_server()` писала в оба файла (хост + контейнер).

**Стало:** Single canonical source: если хост-файл существует — работаем
только с ним; иначе — только через Docker exec. Логика в
`add_peer_to_server()`, `remove_peer_from_server()`, `read_server_config()`.

---

## ✅ ARCH-6: `expire_clients_once()` живёт в `main.py`

**Статус:** DONE (Week 3)

**Было:** Бизнес-логика expire в `main.py`.

**Стало:** `app/services/expiry.py` — `expire_clients_once()` + `expiry_loop()`.
`main.py` только создаёт `asyncio.create_task(expiry_loop(interval))`.
