# Архитектура и дизайн

## ARCH-1: Idempotency через `HTTPException(status_code=200)`

**Файл:** `app/routers/clients.py:83-89`

```python
raise HTTPException(
    status_code=status.HTTP_200_OK,
    detail="Already issued. Config was returned once ...",
)
```

**Проблема:**  
Использование `HTTPException` для возврата 200-ответа — анти-паттерн:

1. Формат ответа отличается от `ClientIssueResponse`: клиент получает
   `{"detail": "..."}` вместо ожидаемой схемы;
2. Exception handler перехватит это и может обработать неожиданно;
3. OpenAPI spec показывает 200 как один из error-response, а не как альтернативный success.

**Рекомендация:**  
Отдельный `return JSONResponse(status_code=200, content={...})` с чётким
контрактом, или возвращать `ClientReadResponse` (без секретов) с кодом 200
и заголовком `X-Idempotent: true`.

---

## ARCH-2: `list_clients` без total count

**Файл:** `app/routers/clients.py:253-265`

Endpoint `GET /clients` возвращает `list[ClientReadResponse]`, но **не возвращает
`total`** (как делает `GET /audit`). Клиент API не может узнать:
- сколько всего записей;
- есть ли следующая страница;
- сколько страниц доступно.

**Рекомендация:**  
Создать `PaginatedClientsResponse` аналогично `PaginatedAuditResponse`:

```python
class PaginatedClientsResponse(BaseModel):
    items: list[ClientReadResponse]
    total: int
    page: int
    page_size: int
```

---

## ARCH-3: IP-аллокация через чтение конфиг-файла

**Файл:** `app/wg.py:84-95`

Каждый вызов `allocate_ip()`:
1. Читает **весь** awg0.conf (может быть на сотни пиров);
2. Парсит все `AllowedIPs`/`Address` регексами;
3. Перебирает хосты в подсети.

**Проблемы:**
- **O(n)** по количеству пиров на каждый issue;
- Один источник правды — файл, а не БД;
- Race condition при нескольких воркерах (см. CRIT-2).

**Рекомендация:**  
Аллоцировать IP из БД-таблицы `ip_pool` или считать used IPs из таблицы `clients`
(WHERE status = 'active'). Это устраняет зависимость от файла и даёт атомарность
через SQL:

```sql
SELECT vpn_ip FROM clients WHERE status = 'active' FOR UPDATE;
```

---

## ARCH-4: `add_peer_to_server()` — non-atomic multi-step

**Файл:** `app/wg.py:175-233`

Операция состоит из 5 шагов:
1. Записать PSK во временный файл
2. `awg set peer ...`
3. Удалить временный файл
4. Дописать `[Peer]` блок в конфиг внутри контейнера
5. Дописать `[Peer]` блок в локальный конфиг

Если шаг 2 падает — временный файл с PSK остаётся в `/tmp` контейнера.
Если шаг 4 падает — пир в runtime, но не в конфиге (потеряется при рестарте).
Если шаг 5 падает — рассинхрон хостового и контейнерного конфига.

**Рекомендация:**
- Обернуть в try/finally с cleanup временного файла;
- Логировать рассинхрон как WARNING с actionable message;
- Рассмотреть идемпотентный подход: `awg syncconf` вместо `set + append`.

---

## ARCH-5: Двойной источник правды для конфига

**Файлы:** `app/wg.py` — `read_server_config()`, `add_peer_to_server()`, `remove_peer_from_server()`

AWG конфиг живёт:
- `/opt/amnezia/awg/awg0.conf` (хост, mount в API контейнер)
- `/etc/amnezia/amneziawg/awg0.conf` (внутри AWG контейнера)

`add_peer_to_server()` пишет в **оба**, `read_server_config()` читает из
первого, fallback на второй. При несовпадении файлов (один обновился, другой
нет) — скрытый рассинхрон.

**Рекомендация:**  
Определить один canonical source. Если хост-файл доступен — работать только
с ним. Если нет — только через Docker exec. Убрать двойную запись.

---

## ARCH-6: `expire_clients_once()` живёт в `main.py`

**Файл:** `app/main.py:44-78`

Бизнес-логика (expire) находится в файле конфигурации приложения (main.py).
Это затрудняет тестирование и нарушает single responsibility.

**Рекомендация:**  
Вынести в `app/services/expiry.py` или `app/tasks/expiry.py`.
В `main.py` оставить только `asyncio.create_task(expiry_loop())`.
