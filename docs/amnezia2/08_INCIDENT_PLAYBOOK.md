# 08 Incident Playbook

## Инцидент A: нет подключений ни у кого

1. Проверить API health:
   ```bash
   curl -s http://localhost:8000/api/v1/health -H "Authorization: Bearer $TOKEN" | jq .
   ```
2. Проверить `docker ps` и логи обоих контейнеров:
   ```bash
   ssh xui-serv 'sudo docker ps --filter name=amnezia'
   ssh xui-serv 'sudo docker logs --since=15m amnezia-awg | tail -n 100'
   ssh xui-serv 'cd /path/to && docker compose logs --since=15m amnezia-api | tail -n 100'
   ```
3. Проверить UDP порт `45173`:
   ```bash
   ssh xui-serv 'sudo ss -lunp | rg 45173'
   ssh xui-serv 'sudo ufw status | rg 45173'
   ```
4. Проверить DNS A-запись `wgde0.schenkencards.de`.
5. Если не восстановилось за 10 минут: переключить клиентов на резервный порт/узел.

## Инцидент B: часть клиентов в РФ не подключается

1. Сегментировать по оператору/региону.
2. Тестовым клиентом проверить альтернативный порт.
3. При улучшении: запуск массовой миграции endpoint:
   - Изменить `AWG_ENDPOINT` в `.env`
   - `docker compose restart amnezia-api`
   - Перевыдать конфиги через batch-issue

## Инцидент C: утечка клиентского конфига

1. Немедленно revoke через API:
   ```bash
   curl -X POST http://localhost:8000/api/v1/clients/{id}/revoke \
     -H "Authorization: Bearer $TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"reason": "leaked config"}'
   ```
2. Выпустить новый конфиг (re-issue с тем же именем).
3. Зафиксировать инцидент → проверить аудит лог.

## Инцидент D: API не отвечает

1. Проверить контейнер:
   ```bash
   ssh xui-serv 'docker ps --filter name=amnezia-api'
   ssh xui-serv 'cd /path/to && docker compose logs --tail=50 amnezia-api'
   ```
2. Перезапустить:
   ```bash
   ssh xui-serv 'cd /path/to && docker compose restart amnezia-api'
   ```
3. Если не помогло — проверить `.env` (корректность токена, DATABASE_URL).
4. AWG data-plane работает независимо от API — **клиенты с уже выданными конфигами не затронуты**.

## Инцидент E: компрометация API-токена

1. Немедленно сменить `API_BEARER_TOKEN` в `.env`.
2. `docker compose restart amnezia-api`.
3. Проверить аудит лог на подозрительные операции:
   ```bash
   curl -s "http://localhost:8000/api/v1/audit?page=1&page_size=200" \
     -H "Authorization: Bearer $NEW_TOKEN" | jq '.items[] | select(.action == "issue") | {client_name, created_at, ip_address}'
   ```
4. При подозрении — revoke всех подозрительных клиентов.

## Быстрые команды
```bash
# Диагностика
ssh xui-serv 'sudo docker exec amnezia-awg wg show'
ssh xui-serv 'sudo docker logs --since=15m amnezia-awg | tail -n 200'
ssh xui-serv 'sudo ss -lunp | rg 45173'
ssh xui-serv 'sudo ufw status numbered'

# API
curl -s http://localhost:8000/api/v1/health -H "Authorization: Bearer $TOKEN" | jq .
curl -s "http://localhost:8000/api/v1/clients?status=active" -H "Authorization: Bearer $TOKEN" | jq 'length'
curl -s "http://localhost:8000/api/v1/audit?page=1&page_size=10" -H "Authorization: Bearer $TOKEN" | jq .
```

## Критерий стабилизации
- API health = `"ok"`, `"container_running": true`.
- Handshake вернулся у >90% активных пользователей.
- Нет новых массовых жалоб 30+ минут.
