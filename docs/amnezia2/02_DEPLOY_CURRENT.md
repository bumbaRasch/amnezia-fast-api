# 02 Current Deployment (As-Is)

## Проверка текущего состояния
```bash
ssh xui-serv 'docker ps --format "{{.Names}}\t{{.Image}}\t{{.Ports}}"'
ssh xui-serv 'systemctl is-active wg-quick@wg0; systemctl is-enabled wg-quick@wg0'
ssh xui-serv 'sudo ls -la /opt/amnezia/awg'
```

Ожидаемо:
- Есть `amnezia-awg`, `amnezia-api`, `caddy`
- `wg-quick@wg0` = `inactive`, `disabled`
- В `/opt/amnezia/awg` присутствуют `awg0.conf`, `clients/`, ключи

## Деплой Provisioning API

### 1. Подготовка .env
```bash
cd /path/to/amnezia-fast-api
cp .env.example .env

# Сгенерировать токен:
python -c "import secrets; print(secrets.token_urlsafe(48))"
# Вставить в API_BEARER_TOKEN

# Указать GID docker сокета:
stat -c '%g' /var/run/docker.sock  # → DOCKER_GID

# Ограничить IP доступа (IP бота):
# ALLOWED_IPS_CSV=5.255.111.122
```

### 2. Запуск через Docker Compose
```bash
docker compose up -d --build
```

### 3. Проверка
```bash
curl -s http://localhost:8000/api/v1/health \
  -H "Authorization: Bearer YOUR_TOKEN" | jq .

# Ожидаем:
# {"status": "ok", "container_running": true, "active_peers": N, "free_ips": M, "version": "1.0.0"}
```

## docker-compose.yml (структура)
```yaml
services:
  amnezia-api:
    build: .
    container_name: amnezia-api
    ports:
      - "${API_HOST:-127.0.0.1}:${API_PORT:-8000}:${API_PORT:-8000}"
    env_file: .env
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
      - /opt/amnezia/awg:/opt/amnezia/awg
      - ./data:/app/data
    security_opt: ["no-new-privileges:true"]
    read_only: true
    tmpfs: ["/tmp"]
    group_add: ["${DOCKER_GID:-999}"]
```

## Ключевые переменные .env

| Переменная | Описание | По умолчанию |
|------------|----------|--------------|
| `API_BEARER_TOKEN` | **Обязательно.** Токен ≥32 символов | — |
| `ALLOWED_IPS_CSV` | IP через запятую | _(пусто = все)_ |
| `RATE_LIMIT_ISSUE` | Лимит issue | `10/minute` |
| `RATE_LIMIT_BATCH` | Лимит batch | `3/minute` |
| `EXPIRY_CHECK_INTERVAL` | Интервал проверки expiry (сек, 0 = офф) | `300` |
| `AWG_ENDPOINT` | Внешний адрес:порт AWG | `wgde0.schenkencards.de:45173` |
| `AWG_SUBNET` | Подсеть для клиентов | `10.8.1.0/24` |
| `DATABASE_URL` | URL базы | `sqlite+aiosqlite:///./data/amnezia_api.db` |
| `LOG_LEVEL` | Уровень логов (`DEBUG` включает Swagger) | `INFO` |

Полный список см. `.env.example`.

## API Endpoints (v1)

| Method | Path | Описание |
|--------|------|----------|
| `GET` | `/api/v1/health` | Health-check (контейнер + peers + free IPs) |
| `POST` | `/api/v1/clients/issue` | Выдать одного клиента |
| `POST` | `/api/v1/clients/batch-issue` | Массовая выдача (до 100) |
| `GET` | `/api/v1/clients` | Список клиентов (фильтр + пагинация) |
| `GET` | `/api/v1/clients/{id}` | Детали клиента (без секретов) |
| `POST` | `/api/v1/clients/{id}/revoke` | Ревокация |
| `GET` | `/api/v1/audit` | Аудит лог (пагинация) |

## Точки правды (source of truth)
- Серверный конфиг: `/opt/amnezia/awg/awg0.conf`
- БД метаданных: `data/amnezia_api.db` (без секретов)
- Клиентские .conf: `/opt/amnezia/awg/clients/` (удаляются при revoke/expire)
- Реальные peer-сессии: `wg show` внутри контейнера

```bash
ssh xui-serv 'sudo docker exec amnezia-awg wg show'
```

## Базовые команды управления
```bash
# AWG контейнер
ssh xui-serv 'sudo docker restart amnezia-awg'
ssh xui-serv 'sudo docker logs --tail=100 amnezia-awg'

# API контейнер
ssh xui-serv 'cd /path/to/amnezia-fast-api && docker compose restart amnezia-api'
ssh xui-serv 'cd /path/to/amnezia-fast-api && docker compose logs --tail=100 amnezia-api'
```
