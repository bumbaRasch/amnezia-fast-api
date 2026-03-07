# Amnezia 2 Playbook (Index)

Дата актуализации: 2026-03-05
Сервер: `xui-serv` (`87.106.173.202`)
Домен: `wgde0.schenkencards.de`
Режим: AmneziaWG 2.0 + Provisioning API + существующий Caddy

## Что сейчас развернуто

| Компонент | Детали |
|-----------|--------|
| **AWG контейнер** | `amnezia-awg2` (`amneziavpn/amneziawg-go:latest`), UDP `:443` |
| **Provisioning API** | `amnezia-api` (FastAPI 0.129.0, Python 3.14), TCP `:8000`, Docker Compose |
| **БД** | PostgreSQL 17 (async via asyncpg) — только метаданные, без секретов |
| **Конфиг сервера** | `/opt/amnezia/awg/awg0.conf` |
| **Клиентские .conf** | `/opt/amnezia/awg/clients/` (удаляются при revoke/expire) |
| **Caddy** | HTTPS reverse proxy (не участвует в UDP-пути AWG) |
| **Alembic** | Миграции БД (4 версии: initial → indexes/FK → column renames → vpn_ip partial unique) |
| **CI/CD** | GitHub Actions: test + test-migrations + lint + docker (GHCR push) |
| **Prometheus** | `/metrics` эндпоинт (Bearer auth), 12 кастомных метрик (4 counters + 8 gauges) + стандартные HTTP (`awg_api_` namespace) |
| **wg-quick@wg0** | Отключён |

## Карта документов
1. `01_ARCHITECTURE.md` — архитектура, компоненты, модель угроз, Zero Knowledge
2. `02_DEPLOY_CURRENT.md` — текущая инсталляция и деплой API
3. `03_OPERATIONS.md` — ежедневные операции (SRE runbook)
4. `04_CLIENT_PROVISIONING.md` — выдача/ротация через API, примеры curl
5. `05_MONITORING_ANTI_BLOCK.md` — мониторинг, health-check API, DPI-диагностика
6. `06_HARDENING_BACKUP.md` — hardening, бэкапы, восстановление
7. `07_SCALE_AND_AUTOMATION_PLAN.md` — текущий статус автоматизации и plan
8. `08_INCIDENT_PLAYBOOK.md` — инциденты и быстрые действия

## Ключевые возможности API (v1)
- Выдача клиентов (single + batch до 100) с генерацией X25519 ключей
- QR-код (SVG) + vpn:// deep-link + .conf в каждом ответе
- Ревокация с удалением peer + .conf файла
- Автоматический expiry checker (фоновая задача)
- Zero Knowledge: секреты никогда не хранятся в БД
- Идемпотентность по `request_id`
- Bearer-token + IP allowlist + rate limiting + security headers
- Prometheus `/metrics` (auth-protected, вкл./выкл. через `ENABLE_METRICS`)
- Полный аудит лог всех операций
- 82 теста (79 SQLite unit/integration + 3 Docker/PG migration), все зелёные
- CI/CD pipeline (GitHub Actions): lint, test, migration test, Docker build

## Цели этого playbook
- Стабильная работа в условиях РФ-сетей в 2026
- Минимум сюрпризов при блокировках/деградациях
- Автоматизированная выдача через API (готово к Telegram-боту)
- Понятные процедуры эксплуатации и восстановления
