# 04 Client Provisioning

## Автоматизированная выдача через API

Вся выдача клиентов производится через Provisioning API. Ручная генерация ключей
и правка `awg0.conf` **не рекомендуется** — используйте API.

### Поток выдачи
1. Бот (или оператор) вызывает `POST /api/v1/clients/issue`.
2. **Выбор сервера**: явный `server_id` → sticky по `user_id` → least-loaded.
3. API генерирует X25519 keypair + PSK (в памяти, Pure Python).
4. Выделяется свободный IP из пула (с `pg_advisory_xact_lock(server_id)`, без гонок).
5. Peer добавляется на сервер (через transport layer: `wg set` + запись в `awg0.conf`).
6. `.conf` файл сохраняется в `clients/` (operational backup).
7. В ответе: `config_text`, `vpn_link`, `qr_svg`, метаданные.
8. **Секреты удаляются из памяти** — повторно получить нельзя.
9. В БД записывается только non-secret metadata + audit log.

### Zero Knowledge
- `private_key`, `preshared_key`, `config_text` **не хранятся в БД**.
- GET эндпоинты возвращают только метаданные (public_key, vpn_ip, status...).
- При потере конфига клиентом: revoke + re-issue.

## Выдача одного клиента
```bash
curl -X POST http://localhost:8000/api/v1/clients/issue \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "user-alice", "user_id": "tg_123456"}'
```

### Выдача на конкретный сервер
```bash
curl -X POST http://localhost:8000/api/v1/clients/issue \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "user-alice", "user_id": "tg_123456", "server_id": 2}'
```

> Без `server_id` API выберет сервер автоматически (sticky → least-loaded).

Ответ (201):
```json
{
  "id": 1,
  "name": "user-alice",
  "user_id": "tg_123456",
  "vpn_ip": "10.8.1.3",
  "public_key": "...",
  "status": "active",
  "config_text": "[Interface]\nPrivateKey = ...",
  "vpn_link": "vpn://...",
  "qr_svg": "<svg ...>",
  "created_at": "2026-03-05T12:00:00Z",
  "expires_at": null
}
```

## Выдача с ограниченным сроком
```bash
curl -X POST http://localhost:8000/api/v1/clients/issue \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "trial-user", "expires_at": "2026-04-01T00:00:00Z"}'
```
По истечении `expires_at` фоновая задача автоматически:
- Удалит peer с сервера
- Удалит .conf файл
- Установит `status=expired`
- Запишет в аудит лог

## Идемпотентность
```bash
curl -X POST http://localhost:8000/api/v1/clients/issue \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "user-bob", "request_id": "req-abc-123"}'
```
Повторный запрос с тем же `request_id` вернёт HTTP 200 с уведомлением:
> "Already issued. Config was returned once and is no longer available."

## Массовая выдача (до 100)
```bash
curl -X POST http://localhost:8000/api/v1/clients/batch-issue \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "clients": [
      {"name": "u-01", "user_id": "1"},
      {"name": "u-02", "user_id": "2"},
      {"name": "u-03"}
    ]
  }'
```
Частичные ошибки не блокируют успешные: ответ содержит `issued[]` и `errors[]`.

## Ревокация
```bash
curl -X POST http://localhost:8000/api/v1/clients/5/revoke \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"reason": "ключ скомпрометирован"}'
```
Автоматически:
- Удаляется peer из runtime + config (best-effort, не блокирует при ошибке Docker)
- Удаляется `.conf` файл с приватным ключом
- `status` → `revoked`, `deactivated_at` проставляется
- Запись в audit log

Повторная ревокация или ревокация expired клиента → 409.

## Ротация (revoke + re-issue)
```bash
# 1. Ревокация старого
curl -X POST http://localhost:8000/api/v1/clients/5/revoke \
  -H "Authorization: Bearer $TOKEN"

# 2. Выдача нового с тем же именем (разрешено после revoke)
curl -X POST http://localhost:8000/api/v1/clients/issue \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "user-alice"}'
```

## Шаблон клиентского конфига (генерируется автоматически)
```ini
[Interface]
PrivateKey = <CLIENT_PRIVATE_KEY>
Address = <CLIENT_IP>/32
DNS = 8.8.8.8
Jc = 5
Jmin = 10
Jmax = 50
S1 = 108
S2 = 133
S3 = 59
S4 = 12
H1 = 1269054716-1906550250
H2 = 1936460770-2146743909
H3 = 2147175849-2147188334
H4 = 2147196766-2147410679

[Peer]
PublicKey = <SERVER_PUBLIC_KEY>
PresharedKey = <PSK>
Endpoint = vpn.example.com:443
AllowedIPs = 0.0.0.0/0, ::/0
PersistentKeepalive = 25
```

## Интеграция с Telegram-ботом
1. Бот валидирует пользователя/лимиты.
2. `POST /api/v1/clients/issue` с `user_id` = Telegram ID.
3. Получает `config_text`, `vpn_link`, `qr_svg`.
4. Отправляет пользователю `.conf` файл + QR + deep-link.
5. Всё записано в аудит.
