# Безопасность

## SEC-1: `X-XSS-Protection: 1; mode=block` — deprecated и опасен

**Файл:** `app/main.py:189`

```python
response.headers["X-XSS-Protection"] = "1; mode=block"
```

Заголовок [удалён из OWASP рекомендаций](https://cheatsheetseries.owasp.org/cheatsheets/HTTP_Headers_Cheat_Sheet.html).
В Chromium он deprecated с 2019, в некоторых edge-cases `mode=block`
**создаёт** XSS-уязвимость через information leak.

**Рекомендация:**  
Заменить на `X-XSS-Protection: 0` и добавить `Content-Security-Policy`.

---

## SEC-2: Нет `Content-Security-Policy`

**Файл:** `app/main.py:183-195`

Для API-only сервиса (без HTML) рекомендуется:

```python
response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
```

Это предотвращает:
- Рендер ответов API как HTML (если Content-Type ошибочно text/html);
- Embedding в iframe (дублирует X-Frame-Options, но CSP приоритетнее).

---

## SEC-3: `uuid.uuid4()` вызывается даже при наличии X-Request-ID

**Файл:** `app/main.py:184`

```python
request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
```

Python вычисляет `str(uuid.uuid4())` **до** вызова `.get()`, т.к. это аргумент
функции, а не ленивый параметр. UUID4 делает системный вызов к `/dev/urandom`.

**Рекомендация:**

```python
request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
```

---

## SEC-4: `X-Forwarded-For` доверяется без проверки

**Файл:** `app/auth.py:42-47`

```python
forwarded = request.headers.get("X-Forwarded-For")
if forwarded:
    return forwarded.split(",")[0].strip()
```

Любой клиент может отправить `X-Forwarded-For: 127.0.0.1`, подделав свой IP.
Если `ALLOWED_IPS_CSV=127.0.0.1`, то это **обход IP-фильтра**.

Uvicorn `--proxy-headers` обновляет `request.client` на основе X-Forwarded-For
только при `--forwarded-allow-ips`. В Dockerfile:
```
--forwarded-allow-ips='*'
```
Это значит uvicorn доверяет **любому** источнику заголовка.

**Рекомендация:**
1. Убрать `--forwarded-allow-ips='*'`, указать конкретные IP прокси;
2. В `_get_client_ip()` — убрать ручной парсинг `X-Forwarded-For`,
   полностью довериться `request.client.host` (который uvicorn обновляет
   из заголовков при правильной настройке `--forwarded-allow-ips`).

---

## SEC-5: PSK-файл в `/tmp` контейнера при ошибке не удаляется

**Файл:** `app/wg.py:216-221`

```python
psk_file = f"/tmp/_psk_{safe_ip_tag}"
await _docker_exec_shell(f"printf '%s' {safe_psk} > {shlex.quote(psk_file)}")
await _docker_exec_safe(["awg", "set", iface, "peer", public_key, "preshared-key", psk_file, ...])
await _docker_exec_safe(["rm", "-f", psk_file])
```

Если `awg set` бросает исключение, `rm -f` не выполняется, и PSK остаётся
в `/tmp` до перезапуска контейнера.

**Рекомендация:**

```python
try:
    await _docker_exec_shell(f"printf '%s' {safe_psk} > {shlex.quote(psk_file)}")
    await _docker_exec_safe([
        "awg", "set", iface, "peer", public_key,
        "preshared-key", psk_file, "allowed-ips", f"{vpn_ip}/32",
    ])
finally:
    await _docker_exec_safe(["rm", "-f", psk_file])
```
