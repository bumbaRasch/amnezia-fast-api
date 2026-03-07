# 01 Architecture

## Компоненты системы

```
┌─────────────┐     ┌──────────────────────────────┐     ┌──────────────────┐
│ Telegram Bot │────▶│  amnezia-api (FastAPI :8000)  │────▶│  amnezia-awg2    │
│ (внешний)    │     │  Bearer + IP ACL + Rate Limit │     │  (Docker)        │
└─────────────┘     │  Security Headers + Audit    │     │  UDP :443        │
                    │  PostgreSQL (async asyncpg)  │     └──────────────────┘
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
| Observability | Prometheus `/metrics` с Bearer-auth: 3 HTTP-метрики (`awg_api_` namespace) + 12 кастомных метрик (4 counters + 8 gauges, вкл. DB pool + staleness) |

## Принципы надёжности (практика 2026)
- Минимум зависимостей (17 Python packages).
- Быстро ротировать endpoint/порт при деградации DPI.
- Иметь 2-3 резервных порта/хоста в warm-standby.
- Полный аудит лог (issue/revoke/expire) с IP записывающего.
- Revoke best-effort: если Docker недоступен, БД всё равно обновляется.
