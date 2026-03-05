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
`prometheus-fastapi-instrumentator`. Эндпоинт **защищён Bearer-токеном** — тот же
`API_BEARER_TOKEN`, что и для остальных эндпоинтов.

**Включение / выключение:** переменная `ENABLE_METRICS=true|false` (по умолчанию `true`).

### Доступные метрики (из коробки)
| Метрика | Тип | Описание |
|---------|-----|----------|
| `http_requests_total` | counter | Общее число запросов (method, handler, status) |
| `http_request_duration_seconds` | histogram | Время обработки запроса |
| `http_requests_in_progress` | gauge | Текущие in-flight запросы |

Эндпоинты `/metrics`, `/docs`, `/redoc`, `/openapi.json` **исключены** из инструментирования
(не создают рекурсивных метрик).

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
curl -s http://localhost:8000/metrics \
  -H "Authorization: Bearer $TOKEN" | head -20
```

## Минимальный оперативный мониторинг
```bash
# API health
curl -sf http://localhost:8000/api/v1/health -H "Authorization: Bearer $TOKEN" | jq .status

# Прямая проверка
ssh xui-serv 'sudo docker exec amnezia-awg wg show'
ssh xui-serv 'sudo ss -lunp | rg 45173'
ssh xui-serv 'sudo ufw status | rg 45173'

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
