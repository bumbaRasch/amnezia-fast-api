# Безопасность

## ✅ SEC-1: `X-XSS-Protection: 1; mode=block` — deprecated и опасен — **RESOLVED**

**Файл:** `app/main.py`

**Было:** `X-XSS-Protection: 1; mode=block` — создаёт XSS-уязвимость через information leak.

**Решение:**
```python
response.headers["X-XSS-Protection"] = "0"
```

---

## ✅ SEC-2: Нет `Content-Security-Policy` — **RESOLVED**

**Файл:** `app/main.py`

**Решение:**
```python
response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
```

---

## ✅ SEC-3: `uuid.uuid4()` вызывается даже при наличии X-Request-ID — **RESOLVED**

**Файл:** `app/main.py`

**Было:** `request.headers.get("X-Request-ID", str(uuid.uuid4()))` — UUID генерируется всегда.

**Решение:**
```python
request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
```

---

## ✅ SEC-4: `X-Forwarded-For` доверяется без проверки — **RESOLVED**

**Файлы:** `app/auth.py`, `Dockerfile`

**Было:**
- `_get_client_ip()` ручно парсил `X-Forwarded-For` — атакующий мог подделать IP.
- Dockerfile: `--forwarded-allow-ips='*'` — доверял любому источнику заголовка.

**Решение:**
- `_get_client_ip()` теперь возвращает `request.client.host` — uvicorn обновляет его
  из proxy-заголовков при `--proxy-headers` + `--forwarded-allow-ips`.
- Dockerfile: `--forwarded-allow-ips=172.17.0.1` (конфигурируется через `FORWARDED_ALLOW_IPS` env var).

---

## ✅ SEC-5: PSK-файл в `/tmp` контейнера при ошибке не удаляется — **RESOLVED**

**Файл:** `app/wg.py`

**Решение:**
```python
# SEC-5: Write PSK via stdin pipe — no shell invocation needed
proc = await asyncio.create_subprocess_exec(
    "docker", "exec", "-i", settings.awg_container_name,
    "tee", psk_file,
    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
    stderr=asyncio.subprocess.PIPE,
)
_, stderr = await proc.communicate(input=preshared_key.encode())
try:
    await _docker_exec_safe(["awg", "set", iface, "peer", public_key,
        "preshared-key", psk_file, "allowed-ips", f"{vpn_ip}/32"])
finally:
    await _docker_exec_safe(["rm", "-f", psk_file])  # всегда
```
