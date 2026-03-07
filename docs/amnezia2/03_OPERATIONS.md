# 03 Operations Runbook

## Ежедневный чек (2-3 минуты)

### 1. Health-check API
```bash
curl -s http://localhost:8000/api/v1/health \
  -H "Authorization: Bearer $TOKEN" | jq .
```
Ожидаем: `"status": "ok"`, `"container_running": true`.

### 2. Контейнеры живы
```bash
ssh xui-serv 'sudo docker ps --filter name=amnezia-awg2 --filter name=amnezia-api'
```

### 3. Handshake
```bash
ssh xui-serv 'sudo docker exec amnezia-awg2 awg show | sed -n "1,120p"'
```

### 4. Логи без всплесков ошибок
```bash
ssh xui-serv 'sudo docker logs --since=30m amnezia-awg2 | tail -n 120'
ssh xui-serv 'cd /path/to/amnezia-fast-api && docker compose logs --since=30m amnezia-api | tail -n 120'
```

## Еженедельный чек
- Проверка свободного пула адресов (`free_ips` в health-check).
- Проверка Prometheus бизнес-метрик (IP pool capacity, клиенты по статусам):
  ```bash
  curl -s http://localhost:8000/metrics \
    -H "Authorization: Bearer $TOKEN" | grep "^vpn_"
  ```
- Проверка аудит лога на подозрительные операции:
  ```bash
  curl -s "http://localhost:8000/api/v1/audit?page=1&page_size=100" \
    -H "Authorization: Bearer $TOKEN" | jq '.items[] | {action, client_name, created_at}'
  ```
- Проверка expired клиентов (фоновая задача должна отработать автоматически).
- Проверка обновлений образа AmneziaWG в тестовом окне.

## Операции через API

### Выдача клиента
```bash
curl -X POST http://localhost:8000/api/v1/clients/issue \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "user-alice", "user_id": "tg_123456"}'
```

### Выдача с сроком действия
```bash
curl -X POST http://localhost:8000/api/v1/clients/issue \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "trial-user", "expires_at": "2026-04-01T00:00:00Z"}'
```

### Ревокация
```bash
curl -X POST http://localhost:8000/api/v1/clients/5/revoke \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"reason": "ключ скомпрометирован"}'
```
При ревокации автоматически:
- Удаляется peer из сервера (best-effort)
- Удаляется .conf файл с приватным ключом
- Запись в аудит лог

### Массовая выдача
```bash
curl -X POST http://localhost:8000/api/v1/clients/batch-issue \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"clients": [{"name": "u-01"}, {"name": "u-02"}, {"name": "u-03"}]}'
```

### Список активных клиентов
```bash
curl -s "http://localhost:8000/api/v1/clients?status=active" \
  -H "Authorization: Bearer $TOKEN" | jq '.items[].name'
```

## Обновление AWG контейнера
```bash
ssh xui-serv '
  set -e
  sudo docker pull amneziavpn/amneziawg-go:latest
  sudo docker stop amnezia-awg2
  sudo docker rm amnezia-awg2
  sudo /opt/amnezia/awg/start.sh
'
```

## Обновление API
```bash
cd /path/to/amnezia-fast-api
git pull
docker compose up -d --build
# Dockerfile CMD выполняет `alembic upgrade head` перед стартом uvicorn
# При необходимости можно применить миграции вручную:
# docker compose exec amnezia-api alembic upgrade head
```

## Контроль конфигурации
- Перед правками: backup `awg0.conf` и PostgreSQL (см. ниже).
- После правок: перезапуск и проверка health + handshake.

```bash
# Backup AWG конфига
ssh xui-serv 'sudo cp /opt/amnezia/awg/awg0.conf /opt/amnezia/awg/awg0.conf.bak.$(date +%F-%H%M%S)'

# Backup PostgreSQL
ssh xui-serv 'cd /path/to/amnezia-fast-api && docker compose exec -T postgres pg_dump -U $PG_USER $PG_DB > /root/amnezia_pg_backup_$(date +%F).sql'
```

## Управление БД (Alembic)
```bash
# Посмотреть текущую версию схемы
docker compose exec amnezia-api alembic current

# Посмотреть историю миграций
docker compose exec amnezia-api alembic history

# Применить миграции до последней версии
docker compose exec amnezia-api alembic upgrade head

# Откатить последнюю миграцию
docker compose exec amnezia-api alembic downgrade -1
```
