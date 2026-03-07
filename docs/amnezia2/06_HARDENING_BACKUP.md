# 06 Hardening and Backup

## Hardening хоста
- SSH только по ключам, парольный вход выключен.
- Fail2ban для SSH.
- UFW default deny incoming, allow only нужные порты.
- Регулярные security updates хоста.
- Ограничить доступ к служебным скриптам (`root:root`, `700/600`).

## Hardening API контейнера
Реализовано в `docker-compose.yml` и `Dockerfile`:

| Мера | Реализация |
|------|------------|
| **Non-root** | UID 1001 `appuser` в Dockerfile |
| **Read-only FS** | `read_only: true` + `tmpfs: /tmp` |
| **No privileges** | `security_opt: no-new-privileges:true` |
| **Docker socket** | Монтируется `:ro` (только чтение) |
| **Bearer-token** | ≥32 символов, SecretStr, hmac.compare_digest |
| **IP allowlist** | `AUTH_IP_ALLOWLIST_CSV` — ограничить до IP бота |
| **Rate limiting** | fastapi-limiter + Redis (Lua) — 10/min issue, 3/min batch, 60/min default |
| **Security headers** | X-Content-Type-Options, X-Frame-Options, HSTS, Cache-Control: no-store |
| **No Swagger in prod** | `/docs`, `/redoc`, `/openapi.json` скрыты при `LOG_LEVEL != DEBUG` |
| **Error sanitization** | 5xx: generic message, validation: safe field info only |
| **Path traversal** | Strict regex на имена + `Path.resolve()` + prefix check |

## Секреты

### Zero Knowledge модель
- **Приватные ключи, PSK, config_text не хранятся в БД.**
- Возвращаются один раз при POST /issue и удаляются из памяти.
- PSK сохраняется только в `awg0.conf` (серверный конфиг).
- `.conf` файл удаляется при revoke и expire.

### Обращение с секретами
- Не хранить токен API в чатах/почте.
- Конфиги выдавать через бота (end-to-end) или одноразовые каналы.
- При утечке клиентского конфига: немедленный revoke через API.
- При компрометации API токена: сменить `API_BEARER_TOKEN` и перезапустить.

## Бэкап
Обязательно сохранять:
- `/opt/amnezia/awg/awg0.conf` — серверный конфиг + все peers
- `/opt/amnezia/awg/clients/` — клиентские .conf (если ещё не revoked)
- PostgreSQL дамп — БД метаданных (без секретов, но с реестром клиентов)
- `/opt/amnezia/awg/*.key` — серверные ключи

```bash
# AWG конфиг + ключи
ssh xui-serv '
  sudo tar czf /root/amnezia-awg2-backup-$(date +%F-%H%M%S).tgz \
    /opt/amnezia/awg/awg0.conf \
    /opt/amnezia/awg/clients \
    /opt/amnezia/awg/wireguard_psk.key \
    /opt/amnezia/awg/wireguard_server_public_key.key
'

# PostgreSQL дамп
ssh xui-serv 'cd /path/to/amnezia-fast-api && \
  docker compose exec -T postgres pg_dump -U $PG_USER $PG_DB \
  > /root/amnezia_pg_backup_$(date +%F).sql'
```

## Восстановление
1. Поднять чистый сервер и установить Docker + Docker Compose.
2. Восстановить backup в `/opt/amnezia/awg`.
3. Запустить `start.sh` для AWG контейнера.
4. Задеплоить API (`docker compose up -d --build`) — поднимет и PostgreSQL.
5. Применить миграции (выполняется автоматически при старте: `alembic upgrade head`).
6. Восстановить дамп PostgreSQL:
   ```bash
   cat /root/amnezia_pg_backup_YYYY-MM-DD.sql | \
     docker compose exec -T postgres psql -U $PG_USER $PG_DB
   ```
7. Проверить `awg show` + API health + handshake тестовым клиентом.
