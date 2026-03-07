# 05 Monitoring and Anti-Block

## Что мониторить
- **API health-check** — контейнер, peers, free IPs:
  ```bash
  curl -s http://localhost:8000/api/v1/health \
    -H "Authorization: Bearer $TOKEN" | jq .
  ```
- Наличие handshake по peers.
- Объем RX/TX по каждому peer.
- Процент клиентов без handshake > 10 минут.
- Аудит лог — подозрительные всплески issue/revoke:
  ```bash
  curl -s "http://localhost:8000/api/v1/audit?page=1&page_size=50" \
    -H "Authorization: Bearer $TOKEN" | jq '.items | group_by(.action) | map({action: .[0].action, count: length})'
  ```
- Expired клиенты — проверка что фоновая задача работает:
  ```bash
  curl -s "http://localhost:8000/api/v1/clients?status=expired" \
    -H "Authorization: Bearer $TOKEN" | jq 'length'
  ```

## Prometheus метрики (`/metrics`)

API предоставляет эндпоинт `/metrics` (Prometheus exposition format) с помощью
`prometheus-fastapi-instrumentator` + кастомных бизнес-метрик (`app/metrics.py`).
Эндпоинт **защищён Bearer-токеном** — тот же `API_BEARER_TOKEN`, что и для остальных эндпоинтов.

**Включение / выключение:** переменная `ENABLE_METRICS=true|false` (по умолчанию `true`).

### Стандартные HTTP-метрики (из коробки)
| Метрика | Тип | Описание |
|---------|-----|----------|
| `awg_api_http_requests_total` | counter | Общее число запросов (method, handler, status) |
| `awg_api_http_request_duration_seconds` | histogram | Время обработки запроса |
| `awg_api_http_requests_inprogress` | gauge | Текущие in-flight запросы |

Эндпоинты `/metrics`, `/docs`, `/redoc`, `/openapi.json` **исключены** из инструментирования
(не создают рекурсивных метрик).

### Кастомные бизнес-метрики (`app/metrics.py`)

#### Counters (инкрементируются в момент события)
| Метрика | Описание | Где инкрементируется |
|---------|----------|---------------------|
| `vpn_clients_issued_total` | Всего выданных клиентов | `issue_client`, `batch_issue_clients` |
| `vpn_clients_revoked_total` | Всего ревокированных клиентов | `revoke_client` |
| `vpn_clients_expired_total` | Всего автоматически expired клиентов | `expire_clients_once` |

#### Gauges (обновляются фоновой задачей каждые 30 сек)
| Метрика | Labels | Описание |
|---------|--------|----------|
| `vpn_clients_active` | — | Текущее число active клиентов (legacy, backward compat) |
| `vpn_clients{status="active\|revoked\|expired"}` | `status` | Число клиентов по статусу (preferred для дашбордов) |
| `vpn_ip_pool_total` | — | Всего usable IP-адресов в подсети (без network, broadcast, gateway) |
| `vpn_ip_pool_available` | — | Свободных IP-адресов в подсети |

#### Operational health metrics
| Метрика | Тип | Описание |
|---------|-----|----------|
| `vpn_gauge_refresh_last_success_timestamp_seconds` | Gauge | Unix-время последнего успешного обновления gauges |
| `vpn_gauge_refresh_errors_total` | Counter | Кол-во ошибок обновления gauges |
| `vpn_db_pool_checked_out` | Gauge | Используемых DB-соединений |
| `vpn_db_pool_overflow` | Gauge | Соединений сверх pool_size |
| `vpn_db_pool_checkedin` | Gauge | Свободных соединений в пуле |

#### Per-server metrics (multi-server)
| Метрика | Тип | Labels | Описание |
|---------|-----|--------|----------|
| `vpn_server_active_peers` | Gauge | `server_id`, `server_name` | Активные peers на сервере |
| `vpn_server_free_ips` | Gauge | `server_id`, `server_name` | Свободные IP-адреса |
| `vpn_server_health_status` | Gauge | `server_id`, `server_name` | 1.0=ok, 0.5=degraded, 0.0=unreachable |
| `vpn_server_capacity` | Gauge | `server_id`, `server_name` | Макс. ёмкость сервера |
| `vpn_servers_created_total` | Counter | — | Всего зарегистрированных серверов |
| `vpn_servers_decommissioned_total` | Counter | — | Всего деком. серверов |

Фоновая задача `gauge_updater_loop(interval=30)` выполняет единственный `GROUP BY` запрос
к PostgreSQL и обновляет все gauge-значения. Запускается автоматически при `enable_metrics=True`
в lifespan `app/main.py`.

### Полезные PromQL-запросы

```promql
# Процент использования IP-пула
1 - (vpn_ip_pool_available / vpn_ip_pool_total)

# Скорость выдачи клиентов (в час)
rate(vpn_clients_issued_total[1h]) * 3600

# Соотношение revoke к issue
rate(vpn_clients_revoked_total[1h]) / rate(vpn_clients_issued_total[1h])

# Когда закончится пул (экстраполяция, в часах)
vpn_ip_pool_available / (rate(vpn_clients_issued_total[24h]) - rate(vpn_clients_revoked_total[24h]))
```

### Рекомендуемые alerting rules

```yaml
groups:
  - name: amnezia-vpn
    rules:
      - alert: VpnIpPoolLow
        expr: vpn_ip_pool_available < 10
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "VPN IP pool running low ({{ $value }} IPs left)"

      - alert: VpnIpPoolCritical
        expr: vpn_ip_pool_available < 3
        for: 1m
        labels:
          severity: critical
        annotations:
          summary: "VPN IP pool nearly exhausted ({{ $value }} IPs left)"

      - alert: VpnGaugeRefreshStale
        expr: time() - vpn_gauge_refresh_last_success_timestamp_seconds > 120
        for: 2m
        labels:
          severity: warning
        annotations:
          summary: "VPN gauge data is stale (last refresh {{ $value }}s ago)"

      - alert: VpnDbPoolHigh
        expr: vpn_db_pool_checked_out / (vpn_db_pool_checked_out + vpn_db_pool_checkedin) > 0.8
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "DB connection pool >80% in use"

      - alert: VpnHighExpireRate
        expr: rate(vpn_clients_expired_total[1h]) > 5
        for: 10m
        labels:
          severity: warning
        annotations:
          summary: "High client expiration rate ({{ $value }}/s)"
```

### Конфигурация Prometheus scraper
```yaml
# prometheus.yml
scrape_configs:
  - job_name: amnezia-api
    scheme: http
    metrics_path: /metrics
    static_configs:
      - targets: ["amnezia-api:8000"]
    authorization:
      type: Bearer
      credentials: "<API_BEARER_TOKEN>"
    scrape_interval: 15s
```

### Быстрая проверка
```bash
# Все метрики
curl -s http://localhost:8000/metrics \
  -H "Authorization: Bearer $TOKEN" | head -40

# Только бизнес-метрики
curl -s http://localhost:8000/metrics \
  -H "Authorization: Bearer $TOKEN" | grep "^vpn_"
```

## Минимальный оперативный мониторинг
```bash
# API health
curl -sf http://localhost:8000/api/v1/health -H "Authorization: Bearer $TOKEN" | jq .status

# Прямая проверка
ssh xui-serv 'sudo docker exec amnezia-awg2 awg show'
ssh xui-serv 'sudo ss -lunp | rg 443'
ssh xui-serv 'sudo ufw status | rg 443'

# Логи API (expiry checker, ошибки)
ssh xui-serv 'cd /path/to && docker compose logs --since=1h amnezia-api | grep -i "error\|expire"'
```

## Признаки проблем DPI/блокировок
- Резко нет handshake у множества клиентов сразу.
- Handshake есть, но трафик почти нулевой (сильный packet loss).
- Проблема только у отдельных мобильных операторов.
- В логах API нет ошибок (проблема на уровне сети, не сервера).

## Тактика живучести
1. Подготовить резервный UDP-порт(ы), например `43123`, `52777`.
2. Держать 1 резервный endpoint (другой IP/сервер) в warm-standby.
3. Иметь быстрый сценарий перевыдачи endpoint пользователям через batch-issue.
4. Для тестов иметь профили full/split tunnel.
5. При смене endpoint: изменить `AWG_ENDPOINT` в `.env` и перезапустить API.

## 7-минутная диагностика инцидента
1. **0-2 мин:** проверить API health → контейнер, порт, firewall.
2. **2-4 мин:** проверить handshake по 3-5 клиентам из разных сетей.
3. **4-6 мин:** переключить тестового клиента на резервный порт.
4. **6-7 мин:** принять решение по массовому переключению.
