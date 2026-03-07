# 01 Architecture

## Компоненты системы

```
┌─────────────┐     ┌──────────────────────────────┐     ┌─────────────────────────┐
│ Telegram Bot │────▶│  amnezia-api (FastAPI :8000)  │     │  Transport Layer (v1.1)  │
│ (внешний)    │     │  Bearer + IP ACL + Rate Limit │────▶│  ┌─ DockerLocal (local)  │────▶ amnezia-awg2
└─────────────┘     │  Security Headers + Audit    │     │  └─ SSHDocker  (remote) │────▶ remote AWG
                    │  PostgreSQL (async asyncpg)  │     └─────────────────────────┘
                    │  Prometheus /metrics (auth)  │
  ┌───────────┐     │  Expiry checker (background) │
  │ Prometheus │────▶│  /metrics (Bearer auth)      │
  │ (scraper)  │     └──────────────────────────────┘
  └───────────┘            │
                           ▼
                    /opt/amnezia/awg/
                    ├── awg0.conf        (server config + peers)
                    ├── clients/*.conf   (operational backup, удаляются при revoke)
                    └── *.key            (server keys)
```

| Контейнер | Роль | Порт |
|-----------|------|------|
| `amnezia-awg2` | WireGuard data-plane (обфусцированный AWG 2.0) | UDP `443` |
| `amnezia-api` | Provisioning control-plane (FastAPI + PostgreSQL + Redis) | TCP `8000` |
| `amnezia-redis` | Rate limiting backend (Lua scripts, sorted sets) | TCP `6379` |
| Reverse proxy | HTTPS reverse proxy (Nginx/Caddy, опционально) | TCP `443` |

## Сетевая модель
- Клиент → UDP `443` → `amnezia-awg2` → маршрутизация/маскарадинг.
- Клиенту выдается уникальный ключ X25519 + уникальный `Address` из пула.
- Full-tunnel или split-tunnel задается в `AllowedIPs` клиента.
- AWG-обфускация: Jc/Jmin/Jmax/S1-S4/H1-H4 параметры в каждом клиентском конфиге.

## Zero Knowledge модель

API реализует принцип **«Issue-Once, Forget»** (OWASP CryptoStorage):

| Данные | Где хранятся | Lifetime |
|--------|-------------|----------|
| `private_key` (клиент) | Нигде — возвращается один раз в ответе `POST /issue` | Время жизни HTTP-ответа |
| `preshared_key` | Только в `awg0.conf` на сервере | До revoke peer |
| `config_text`, `vpn_link`, `qr_svg` | В памяти API на время запроса | Секунды |
| `public_key`, `vpn_ip`, `name`, `status` | PostgreSQL (БД API) | Постоянно |

→ **БД не содержит секретного материала.** GET-эндпоинты возвращают только метаданные.
→ При потере конфига клиентом: revoke + re-issue.

## Модель угроз
- Блокировка/деградация UDP по признакам трафика (DPI).
- Массовые перебои у части операторов в отдельных регионах.
- Компрометация ключей при незащищённой доставке.
- Brute-force на API endpoint.
- Timing side-channel при сравнении токенов.
- Path traversal при генерации клиентских .conf.
- Race condition при одновременной аллокации IP.

## Меры защиты (реализовано)

| Угроза | Мера |
|--------|------|
| Brute-force | Bearer-token (≥32 chars) + IP allowlist + rate limiting |
| Timing attack | `hmac.compare_digest` для сравнения токена |
| Path traversal | Strict regex на имена + `Path.resolve()` + проверка prefix |
| Race condition | `pg_advisory_xact_lock` на аллокацию IP + `SELECT … FOR UPDATE` на revoke |
| Information leakage | 5xx ошибки sanitized, validation errors cleaned, no stack traces |
| Shell injection | Docker exec form (без shell), `shlex.quote` для validated-only data |
| Container escape | Non-root user (UID 1001), read-only fs, `no-new-privileges`, tmpfs |
| Expired clients | Background expiry checker (каждые `EXPIRY_CHECK_INTERVAL` сек) |
| Leaked .conf | Файл удаляется при revoke/expire |
| Observability | Prometheus `/metrics` с Bearer-auth: 2 HTTP-метрики (`awg_api_` namespace) + 18 кастомных метрик (6 counters + 12 gauges, вкл. per-server, DB pool + staleness) |

## Transport Layer (v1.1)

Начиная с v1.1, взаимодействие с AWG-сервером абстрагировано через **Transport Layer** (Strategy pattern).

### Архитектура

```
wg.py (transport-agnostic)
  │
  ▼
ServerTransport (Protocol — structural subtyping)
  ├── DockerLocalTransport   — subprocess → co-located Docker container
  └── SSHDockerTransport     — asyncssh → remote Docker container
```

### Компоненты (`app/transports/`)

| Файл | Назначение |
|------|------------|
| `base.py` | `ServerTransport` Protocol (7 async-методов: `exec_safe`, `exec_shell`, `read_file`, `write_file`, `append_file`, `file_exists`, `is_alive`) + `ServerParams` frozen dataclass (25 полей, classmethods `from_settings()` и `from_orm()`) |
| `docker.py` | `DockerLocalTransport` — обёртка над subprocess для co-located Docker-контейнера. Host-first file I/O (ARCH-5 pattern) |
| `ssh.py` | `SSHDockerTransport` — SSH-туннелированный Docker-транспорт для удалённых серверов (asyncssh, lazy connect, auto-reconnect, `asyncio.Lock`, `shlex.quote`) |
| `factory.py` | `get_transport(server=None)` с кешированием по server id + `close_all_transports()` для graceful shutdown |
| `__init__.py` | Реэкспорт всех символов |

### Ключевые решения
- **Backward compatible**: все публичные функции в `wg.py` получили kw-only аргументы `transport: ServerTransport | None = None` и `params: ServerParams | None = None` с дефолтами `None`. Существующие вызовы в роутерах **не изменились**.
- **`ServerParams`** — frozen dataclass с 25 полями (SSH-подключение, сетевые настройки, AWG-обфускация). Конструируется из `Settings` (single-server) или из ORM `Server` модели (multi-server).
- **Кеширование транспортов** в `factory.py` предотвращает переоткрытие SSH-соединений.
- **`close_all_transports()`** вызывается в lifespan shutdown (`app/main.py`).

## Принципы надёжности (практика 2026)
- Минимум зависимостей (18 Python packages).
- Быстро ротировать endpoint/порт при деградации DPI.
- Иметь 2-3 резервных порта/хоста в warm-standby.
- Полный аудит лог (issue/revoke/expire) с IP записывающего.
- Revoke best-effort: если Docker недоступен, БД всё равно обновляется.
