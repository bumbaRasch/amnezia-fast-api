# Развёртывание AmneziaWG 2.0 + Provisioning API с нуля

> Полное руководство: чистый сервер → работающий VPN с API-провижинингом.
> Оптимизировано для **обхода DPI/ТСПУ в России (2025–2026)**.

---

## Содержание

1. [Требования](#1-требования)
2. [Подготовка сервера](#2-подготовка-сервера)
3. [Установка AmneziaWG 2.0](#3-установка-amneziawg-20)
4. [Конфигурация AWG сервера](#4-конфигурация-awg-сервера)
5. [Параметры обфускации для России](#5-параметры-обфускации-для-россии)
6. [Развёртывание Provisioning API](#6-развёртывание-provisioning-api)
7. [Настройка .env](#7-настройка-env)
8. [Запуск и проверка](#8-запуск-и-проверка)
9. [Reverse Proxy (Nginx + HTTPS)](#9-reverse-proxy-nginx--https)
10. [Первый клиент](#10-первый-клиент)
11. [Мониторинг и обслуживание](#11-мониторинг-и-обслуживание)
12. [Обход DPI: стратегия для России](#12-обход-dpi-стратегия-для-россии)
13. [Troubleshooting](#13-troubleshooting)

---

## 1. Требования

### Сервер

| Параметр | Минимум | Рекомендуется |
|----------|---------|---------------|
| ОС | Ubuntu 22.04 / Debian 12 | Ubuntu 24.04 LTS |
| RAM | 512 MB | 1 GB+ |
| CPU | 1 vCPU | 2 vCPU |
| Диск | 10 GB | 20 GB SSD |
| Сеть | IPv4, открытый UDP-порт | IPv4 + IPv6 |

### Хостинг

**ВАЖНО для России**: выбирайте провайдера **вне юрисдикции РФ**, который не сотрудничает с РКН.

| Провайдер | Статус | Примечание |
|-----------|--------|------------|
| Hetzner (DE/FI) | Рекомендуется | Надёжный, не блокирует VPN |
| OVH (FR) | Рекомендуется | Большой пул IP-адресов |
| Vultr (NL/DE) | Хорошо | Быстрое развёртывание |
| DigitalOcean (NL) | Хорошо | — |
| **Aéza** | **ИЗБЕГАТЬ** | Получали требования РКН, могут удалить VPN |
| **Cloudflare** | **ИЗБЕГАТЬ** | IP-адреса CF периодически блокируют в РФ с марта 2025 |

---

## 2. Подготовка сервера

### 2.1 Базовая настройка

```bash
# Обновить систему
apt update && apt upgrade -y

# Установить базовые утилиты
apt install -y curl wget gnupg2 ca-certificates lsb-release \
    software-properties-common ufw git

# Настроить часовой пояс
timedatectl set-timezone UTC

# Создать пользователя (не работаем под root)
adduser deployer
usermod -aG sudo deployer
su - deployer
```

### 2.2 Файрвол

```bash
# SSH
sudo ufw allow 22/tcp

# AWG VPN порт (443/UDP — маскировка под QUIC)
sudo ufw allow 443/udp

# API (только через reverse proxy на 443/tcp, не открываем 8000 наружу)
# sudo ufw allow 8000/tcp  ← НЕ делаем в production!

sudo ufw enable
sudo ufw status
```

> **Почему порт 443/UDP**: QUIC (HTTP/3) работает на 443/UDP. Если AWG настроен
> на этом порту с CPS-мимикрией под QUIC, DPI видит обычный QUIC-трафик.
> Заблокировать 443/UDP = сломать Google, YouTube, Cloudflare.

### 2.3 Установка Docker

```bash
# Установить Docker Engine
curl -fsSL https://get.docker.com | sudo sh

# Добавить пользователя в группу docker
sudo usermod -aG docker $USER

# Установить Docker Compose plugin
sudo apt install -y docker-compose-plugin

# Проверить
docker --version
docker compose version
```

### 2.4 Sysctl для VPN

```bash
# Включить IP forwarding
sudo tee /etc/sysctl.d/99-vpn.conf << 'EOF'
net.ipv4.ip_forward = 1
net.ipv6.conf.all.forwarding = 1
# Оптимизация для VPN
net.core.rmem_max = 16777216
net.core.wmem_max = 16777216
EOF

sudo sysctl -p /etc/sysctl.d/99-vpn.conf
```

---

## 3. Установка AmneziaWG 2.0

### Вариант A: Через приложение AmneziaVPN (рекомендуется)

Самый простой способ — использовать клиентское приложение AmneziaVPN для
первоначальной установки контейнера на сервер:

1. **Установите AmneziaVPN** на свой компьютер ([amnezia.org](https://amnezia.org))
2. **Подключитесь к серверу** через приложение: Settings → Servers → Add Server →
   введите IP, root-пароль или SSH-ключ
3. **Выберите протокол AmneziaWG** (именно AWG, не WireGuard)
4. Приложение:
   - Собирает Docker-образ `amnezia-awg2:latest` из `amneziavpn/amneziawg-go`
   - Генерирует серверные ключи и параметры обфускации (H1–H4 ranges, S1–S4,
     Jc/Jmin/Jmax, I1 CPS)
   - Создаёт и запускает Docker-контейнер `amnezia-awg2`
   - Создаёт первый клиентский конфиг

> **ВАЖНО**: Приложение создаёт контейнер на **случайном UDP-порту** (например,
> 36108) и **без bind mount** для `/opt/amnezia/awg`. Оба этих момента нужно
> исправить для работы с Provisioning API — см. шаг 3.1.

### 3.1 Рекомфигурация: порт 443 + bind mount

После установки через приложение нужно:

1. **Сменить порт на 443/UDP** (маскировка под QUIC)
2. **Добавить bind mount** `/opt/amnezia/awg` для доступа API через `docker exec`

```bash
# 1. Скопировать конфиг из контейнера на хост
sudo mkdir -p /opt/amnezia/awg/clients
docker cp amnezia-awg2:/opt/amnezia/awg/awg0.conf /opt/amnezia/awg/awg0.conf

# Скопировать ключи (если есть)
docker cp amnezia-awg2:/opt/amnezia/awg/server_private.key /opt/amnezia/awg/ 2>/dev/null || true
docker cp amnezia-awg2:/opt/amnezia/awg/wireguard_server_public_key.key /opt/amnezia/awg/ 2>/dev/null || true

# 2. Сменить ListenPort в конфиге
sed -i 's/^ListenPort = .*/ListenPort = 443/' /opt/amnezia/awg/awg0.conf

# 3. Удалить старый контейнер
docker stop amnezia-awg2 && docker rm amnezia-awg2

# 4. Создать новый с правильными параметрами
docker run -d \
  --name amnezia-awg2 \
  --cap-add NET_ADMIN \
  --cap-add SYS_MODULE \
  --sysctl net.ipv4.ip_forward=1 \
  -p 443:443/udp \
  -v /opt/amnezia/awg:/opt/amnezia/awg \
  -v /lib/modules:/lib/modules:ro \
  --restart unless-stopped \
  amnezia-awg2:latest

# 5. Поднять интерфейс AWG
docker exec amnezia-awg2 awg-quick up /opt/amnezia/awg/awg0.conf

# 6. Проверить
docker exec amnezia-awg2 awg show awg0
docker exec amnezia-awg2 ip address show awg0
```

> **Образ**: используйте `amnezia-awg2:latest` (собранный приложением, ~40 МБ,
> содержит `dumb-init` + `start.sh`), а **не** базовый
> `amneziavpn/amneziawg-go:latest` (~31 МБ) — он не имеет правильного entrypoint.
>
> **Bind mount**: `-v /opt/amnezia/awg:/opt/amnezia/awg` обязателен — без него API
> не сможет читать/писать конфиги через `docker exec`.
>
> **Если позже измените настройки через приложение**: оно пересоздаст контейнер
> **без bind mount**. Придётся повторить шаги 1–6.

### Вариант B: Ручная установка Docker-контейнера

Если не хотите использовать приложение AmneziaVPN:

```bash
# Скачать образ
docker pull amneziavpn/amneziawg-go:latest

# Создать директорию для конфигов
sudo mkdir -p /opt/amnezia/awg/clients

# Запустить контейнер
docker run -d \
  --name amnezia-awg2 \
  --cap-add NET_ADMIN \
  --cap-add SYS_MODULE \
  --sysctl net.ipv4.ip_forward=1 \
  -p 443:443/udp \
  -v /opt/amnezia/awg:/opt/amnezia/awg \
  -v /lib/modules:/lib/modules:ro \
  --restart unless-stopped \
  amneziavpn/amneziawg-go:latest

# Проверить
docker ps | grep amnezia-awg2
```

При ручной установке вам нужно самостоятельно сгенерировать ключи и конфигурацию
(см. шаг 4).

### Вариант C: Kernel module (максимальная производительность)

```bash
# Ubuntu 22.04+
sudo apt install -y software-properties-common python3-launchpadlib \
    gnupg2 linux-headers-$(uname -r)
sudo add-apt-repository ppa:amnezia/ppa
sudo apt install -y amneziawg amneziawg-tools

# Проверить
modprobe amneziawg
awg --version
```

> Для API-провижининга рекомендуется **вариант A или B** (Docker), т.к. API 
> взаимодействует с AWG через `docker exec`.

---

## 4. Конфигурация AWG сервера

> **Если установили через AmneziaVPN (вариант A)**: приложение уже сгенерировало
> ключи и конфигурацию — переходите к шагу 4.3.

### 4.1 Генерация серверных ключей

```bash
# Сгенерировать серверный приватный ключ
docker exec amnezia-awg2 sh -c 'awg genkey > /opt/amnezia/awg/server_private.key'

# Получить публичный ключ
docker exec amnezia-awg2 sh -c \
  'cat /opt/amnezia/awg/server_private.key | awg pubkey > /opt/amnezia/awg/wireguard_server_public_key.key'

# Прочитать публичный ключ (понадобится позже)
cat /opt/amnezia/awg/wireguard_server_public_key.key
```

### 4.2 Создание конфигурации сервера

Используйте `scripts/generate-awg-params.py` для генерации уникальных параметров:

```bash
# На локальной машине (где клонирован репозиторий):
python3 scripts/generate-awg-params.py --format=conf --cps
```

Затем подставьте параметры в конфиг:

```bash
SERVER_PRIVKEY=$(cat /opt/amnezia/awg/server_private.key)

cat > /opt/amnezia/awg/awg0.conf << EOF
[Interface]
PrivateKey = ${SERVER_PRIVKEY}
Address = 10.8.1.0/24
ListenPort = 443

# NAT для клиентского трафика
PostUp = iptables -A FORWARD -i awg0 -j ACCEPT; iptables -t nat -A POSTROUTING -o eth0 -j MASQUERADE
PostDown = iptables -D FORWARD -i awg0 -j ACCEPT; iptables -t nat -D POSTROUTING -o eth0 -j MASQUERADE

# === AWG 2.0 Обфускация (УНИКАЛЬНЫЕ значения!) ===
# Генерируйте через: python3 scripts/generate-awg-params.py --format=conf --cps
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
# I1–I5: CPS мимикрия — клиентская сторона, на сервере НЕ включать
# I1 = <b 0x084481800001000300000000...>
# I2 =
# I3 =
# I4 =
# I5 =
EOF
```

> **ВАЖНО**: 
> - Замените `eth0` на реальное имя сетевого интерфейса (`ip route | grep default`)
> - H1–H4 должны быть **диапазонами** (AWG 2.0) для максимальной защиты от DPI
> - S3, S4 — новые параметры AWG 2.0 (cookie и transport padding)
> - I1–I5 — CPS (Custom Protocol Signature) — **только на клиенте**, на сервере
>   оставляйте закомментированными или пустыми
> - `Address = 10.8.1.0/24` — серверу назначается `.0`, первый peer получает `.1`

### 4.3 Запуск интерфейса AWG

```bash
# Через Docker-контейнер
docker exec amnezia-awg2 awg-quick up /opt/amnezia/awg/awg0.conf

# Проверить что интерфейс поднялся
docker exec amnezia-awg2 awg show awg0
docker exec amnezia-awg2 ip address show awg0
```

---

## 5. Параметры обфускации для России

### 5.1 Что блокирует ТСПУ

| Что определяет | Как блокирует |
|---------------|---------------|
| Фиксированные заголовки WireGuard (`0x01000000`) | Сигнатурный анализ пакетов |
| Фиксированные размеры (Init=148B, Response=92B) | Анализ длины пакетов |
| Стандартный порт 51820/UDP | Мониторинг известных портов |
| Высокая энтропия (uniform byte distribution) | Энтропийный анализ (блокирует Shadowsocks) |
| TLS fingerprint | Сравнение с браузерными отпечатками |
| Паттерны keepalive | Поведенческий анализ |

### 5.2 Рекомендуемые параметры AWG 2.0

#### H1–H4: Динамические заголовки (критично)

Заменяют фиксированные 32-битные идентификаторы WireGuard на случайные из диапазона.

```ini
# ГЕНЕРИРУЙТЕ УНИКАЛЬНЫЕ для каждого сервера!
# Формат: "lo-hi" (AWG 2.0) — случайное значение из диапазона на каждый пакет
# Диапазоны НЕ ДОЛЖНЫ пересекаться!
H1 = 1269054716-1906550250    # Handshake Initiation
H2 = 1936460770-2146743909    # Handshake Response
H3 = 2147175849-2147188334    # Cookie Reply
H4 = 2147196766-2147410679    # Transport Data
```

> **AWG 2.0 vs 1.x**: В AWG 1.x каждый H — фиксированное число (одно значение).
> В AWG 2.0 H может быть диапазоном `"lo-hi"`, из которого AWG выбирает случайное
> значение для каждого пакета. Диапазоны значительно надёжнее — DPI не может
> составить фиксированную сигнатуру.

Для генерации:
```bash
python3 scripts/generate-awg-params.py --format=conf
# или вручную:
python3 -c "
import secrets
for i in range(1, 5):
    lo = secrets.randbelow(4_000_000_000) + 5
    hi = min(lo + secrets.randbelow(500_000_000) + 100_000_000, 4_294_967_295)
    print(f'H{i} = {lo}-{hi}')
"
```

#### S1–S4: Рандомизация размеров пакетов

```ini
S1 = 108  # Padding Init message (0–1132)
S2 = 133  # Padding Response message (0–1188)
S3 = 59   # Padding Cookie message (AWG 2.0)
S4 = 12   # Padding Transport message (AWG 2.0, каждый пакет данных!)
```

**Правила:**
- S1: диапазон 0–1132
- S2: диапазон 0–1188
- **Ограничение: `S1 + 56 ≠ S2`** — иначе Init и Response могут совпасть по размеру
- S3, S4: новые в AWG 2.0 (cookie и transport padding)
- S4 влияет на **каждый** пакет данных — большие значения увеличивают overhead

#### Jc, Jmin, Jmax: Шумовые пакеты

```ini
Jc = 5      # Кол-во шумовых пакетов (1–128)
Jmin = 10   # Минимальный размер (0–1279 байт)
Jmax = 50   # Максимальный размер (1–1280 байт, должен быть > Jmin)
```

**Правила:**
- Jc: 1–128 (больше = больше шума, больше overhead)
- Jmax **ДОЛЖЕН быть > Jmin**
- Jmax не должен превышать MTU (обычно 1280)
- Фрагментированный UDP — красный флаг для DPI
- Типичные значения для умеренного overhead: Jc=5, Jmin=10, Jmax=50

#### CPS: Мимикрия под QUIC (AWG 2.0)

Пакеты I1–I5 отправляются перед каждым хэндшейком и выглядят как реальный QUIC:

```ini
# Пример: мимикрия под DNS-ответ kinopoisk.ru/yandex.net (QUIC Initial)
I1 = <b 0x084481800001000300000000077469636b65747306776964676574096b696e6f706f69736b0272750000010001c00c0005000100000039001806776964676574077469636b6574730679616e646578c025c0390005000100000039002b1765787465726e616c2d7469636b6574732d776964676574066166697368610679616e646578036e657400c05d000100010000001c000457fafe25>
I2 =
I3 =
I4 =
I5 =
```

> **ВАЖНО**: I1–I5 — это **клиентские** параметры. На сервере AWG 2.0 они 
> передаются клиентам автоматически, но в конфиге `awg0.conf` на сервере
> их следует **оставлять закомментированными** или пустыми.
>
> Если I1 пуст — вся CPS-цепочка (I1–I5) пропускается. CPS активируется
> только если задан непустой I1.
>
> Используйте `--cps` флаг при генерации:
> ```bash
> python3 scripts/generate-awg-params.py --format=conf --cps
> ```

### 5.3 Порт и DNS

| Параметр | Рекомендация | Почему |
|----------|-------------|--------|
| **Порт** | `443/UDP` | Стандартный порт QUIC. Блокировка сломает Google/YouTube |
| **DNS** | `8.8.8.8` (внутри туннеля) | DNS внутри VPN невидим для провайдера |
| **MTU** | `1280` | Минимизирует фрагментацию |
| **AllowedIPs** | `0.0.0.0/0, ::/0` | Весь трафик через VPN |

> **НЕ используйте** Cloudflare DNS (`1.1.1.1`) — IP CF периодически блокируют в РФ с марта 2025.

---

## 6. Развёртывание Provisioning API

### 6.1 Клонирование

```bash
cd /opt
sudo git clone <your-repo-url> amnezia-api
sudo chown -R $USER:$USER /opt/amnezia-api
cd /opt/amnezia-api
```

### 6.2 Структура

```
/opt/amnezia-api/
├── app/              # FastAPI приложение
│   ├── routers/      # clients, servers, health, audit
│   ├── services/     # expiry background task
│   └── transports/   # DockerLocalTransport, SSHDockerTransport
├── alembic/          # Миграции БД (6 ревизий)
├── tests/            # Тесты (184 шт.: 181 non-Docker + 3 Docker/PG)
├── scripts/          # Утилиты (preflight-check.sh, generate-awg-params.py, seed_legacy_server.py)
├── docker-compose.yml
├── Dockerfile
├── .env.example
└── .env              # ← создадите на шаге 7
```

---

## 7. Настройка .env

```bash
cp .env.example .env
```

### 7.1 Обязательные переменные

```bash
# 1. Токен API (≥32 символа)
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
# → Вставить в API_BEARER_TOKEN

# 2. Пароль PostgreSQL
openssl rand -hex 24
# → Вставить в PG_PASSWORD и в DATABASE_URL

# 3. Внешний адрес сервера
# AWG_ENDPOINT=<ваш-IP-или-домен>:443

# 4. GID Docker-сокета
stat -c '%g' /var/run/docker.sock
# → Вставить в DOCKER_GID
```

### 7.2 Полный пример .env

```dotenv
# === Auth ===
API_BEARER_TOKEN=<ваш-сгенерированный-токен-48-символов>
AUTH_IP_ALLOWLIST_CSV=                # пусто = разрешить всем (или IP бота)

# === API Server ===
API_HOST=127.0.0.1
API_PORT=8000

# === Redis ===
REDIS_URL=redis://redis:6379/0

# === Rate Limiting ===
RATE_LIMIT_ISSUE_TIMES=10
RATE_LIMIT_ISSUE_WINDOW=60
RATE_LIMIT_BATCH_TIMES=3
RATE_LIMIT_BATCH_WINDOW=60

# === AWG Server ===
AWG_CONTAINER_NAME=amnezia-awg2
AWG_ENDPOINT=<ваш-IP>:443
AWG_DNS=8.8.8.8
AWG_SUBNET=10.8.1.0/24
AWG_SERVER_LISTEN_PORT=443

# === AWG Обфускация (СОВПАДАЕТ с awg0.conf!) ===
AWG_JC=5
AWG_JMIN=10
AWG_JMAX=50
AWG_S1=108
AWG_S2=133
AWG_S3=59
AWG_S4=12
AWG_H1=1269054716-1906550250
AWG_H2=1936460770-2146743909
AWG_H3=2147175849-2147188334
AWG_H4=2147196766-2147410679

# === Database ===
PG_USER=amnezia_api
PG_PASSWORD=<ваш-пароль-openssl-rand-hex-24>
PG_DB=amnezia
PG_HOST=postgres
PG_PORT=5432
DATABASE_URL=postgresql+asyncpg://amnezia_api:<тот-же-пароль>@postgres:5432/amnezia

# === Docker ===
DOCKER_GID=<результат stat -c '%g' /var/run/docker.sock>

# === Logging ===
LOG_LEVEL=INFO
```

### 7.3 Критическое правило

> **Параметры AWG_JC, AWG_JMIN, AWG_JMAX, AWG_S1–AWG_S4, AWG_H1–AWG_H4 в `.env`
> ДОЛЖНЫ ТОЧНО СОВПАДАТЬ с параметрами в `/opt/amnezia/awg/awg0.conf`.**
>
> Если они различаются, клиентские конфиги не смогут подключиться к серверу.
> H1–H4 должны быть указаны как диапазоны (формат `"lo-hi"`) — так же, как
> в конфиге сервера.

---

## 8. Запуск и проверка

### 8.1 Запуск

```bash
cd /opt/amnezia-api

# Собрать и запустить
docker compose up -d --build

# Проверить статус контейнеров
docker compose ps

# Ожидаемый результат:
# amnezia-api     running (healthy)
# amnezia-pg      running (healthy)
# amnezia-redis   running (healthy)
```

### 8.2 Проверка логов

```bash
# API логи
docker compose logs -f amnezia-api

# Ожидаемые сообщения:
# "database ready (migrations managed by Alembic)"
# "rate limiter ready"
# "api started"
```

### 8.3 Health Check

```bash
curl -s -H "Authorization: Bearer <ваш-токен>" \
  http://localhost:8000/api/v1/health | python3 -m json.tool
```

Ожидаемый ответ:
```json
{
    "status": "ok",
    "container_running": true,
    "active_peers": 0,
    "free_ips": 252,
    "db_ok": true,
    "version": "1.0.0"
}
```

### 8.4 Swagger UI

Откройте `http://<ваш-IP>:8000/docs` (только если порт открыт, или через SSH-туннель):
```bash
ssh -L 8000:localhost:8000 deployer@<ваш-сервер>
# Затем откройте http://localhost:8000/docs в браузере
```

---

## 9. Reverse Proxy (Nginx + HTTPS)

### 9.1 Установка

```bash
sudo apt install -y nginx certbot python3-certbot-nginx
```

### 9.2 SSL-сертификат

```bash
sudo certbot certonly --nginx -d api.yourdomain.com
```

### 9.3 Конфигурация Nginx

```nginx
# /etc/nginx/sites-available/amnezia-api
server {
    listen 443 ssl http2;
    server_name api.yourdomain.com;

    ssl_certificate /etc/letsencrypt/live/api.yourdomain.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/api.yourdomain.com/privkey.pem;
    ssl_protocols TLSv1.3;
    ssl_ciphers EECDH+AESGCM:EDH+AESGCM;

    # Security headers
    add_header X-Content-Type-Options nosniff always;
    add_header X-Frame-Options DENY always;
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # Таймауты для batch-issue (может быть долгим)
        proxy_read_timeout 120s;
    }

    # Запретить доступ к метрикам снаружи
    location /metrics {
        deny all;
        return 404;
    }
}

# Редирект HTTP → HTTPS
server {
    listen 80;
    server_name api.yourdomain.com;
    return 301 https://$host$request_uri;
}
```

```bash
sudo ln -s /etc/nginx/sites-available/amnezia-api /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

### 9.4 Обновить FORWARDED_ALLOW_IPS

В `.env`:
```dotenv
FORWARDED_ALLOW_IPS=127.0.0.1
```

Перезапустить API:
```bash
docker compose restart amnezia-api
```

---

## 10. Первый клиент

### 10.1 Выдача конфигурации

```bash
curl -X POST https://api.yourdomain.com/api/v1/clients/issue \
  -H "Authorization: Bearer <ваш-токен>" \
  -H "Content-Type: application/json" \
  -d '{"name": "test-client-01", "user_id": "admin"}' | python3 -m json.tool
```

Ответ содержит:
- `config_text` — полный `.conf` файл для клиента
- `qr_svg` — SVG QR-код
- `vpn_link` — `vpn://` deep-link для AmneziaVPN приложения

### 10.2 Установка на клиенте

1. **Android**: [AmneziaWG (Google Play)](https://play.google.com/store/apps/details?id=org.amnezia.awg) или [AmneziaVPN](https://amnezia.org)
2. **iOS**: [AmneziaWG (App Store)](https://apps.apple.com/app/amneziawg/id6478942365) или AmneziaVPN
3. **Windows**: [AmneziaWG Windows](https://github.com/amnezia-vpn/amneziawg-windows-client/releases)
4. **Linux**: `awg-quick up client.conf`

### 10.3 Проверка подключения

```bash
# На сервере — проверить что peer подключился
docker exec amnezia-awg2 awg show awg0

# Через API
curl -s -H "Authorization: Bearer <ваш-токен>" \
  https://api.yourdomain.com/api/v1/health
# active_peers должен показывать 1
```

---

## 11. Мониторинг и обслуживание

### 11.1 Prometheus метрики

API экспортирует метрики на `/metrics`:

#### Бизнес-метрики (клиенты)

| Метрика | Тип | Описание |
|---------|-----|----------|
| `vpn_clients_issued_total` | Counter | Всего выданных клиентов |
| `vpn_clients_revoked_total` | Counter | Всего отозванных |
| `vpn_clients_expired_total` | Counter | Автоматически истёкших |
| `vpn_gauge_refresh_errors_total` | Counter | Ошибок обновления gauge-метрик |
| `vpn_clients_active` | Gauge | Текущие активные клиенты |
| `vpn_clients{status="..."}` | Gauge | Клиенты по статусу (active/revoked/expired) |
| `vpn_ip_pool_available` | Gauge | Свободные IP-адреса |
| `vpn_ip_pool_total` | Gauge | Всего usable IP в подсети |
| `vpn_gauge_refresh_last_success_timestamp_seconds` | Gauge | Время последнего обновления gauge |

#### Per-server метрики (multi-server)

| Метрика | Тип | Labels | Описание |
|---------|-----|--------|----------|
| `vpn_server_active_peers` | Gauge | `server_id`, `server_name` | Активные peers на сервере |
| `vpn_server_free_ips` | Gauge | `server_id`, `server_name` | Свободные IP-адреса |
| `vpn_server_health_status` | Gauge | `server_id`, `server_name` | 1.0=ok, 0.5=degraded, 0.0=unreachable |
| `vpn_server_capacity` | Gauge | `server_id`, `server_name` | Макс. ёмкость сервера |
| `vpn_servers_created_total` | Counter | — | Всего зарегистрированных серверов |
| `vpn_servers_decommissioned_total` | Counter | — | Всего деком. серверов |

#### Инфраструктурные метрики

| Метрика | Тип | Описание |
|---------|-----|----------|
| `vpn_db_pool_checked_out` | Gauge | Используемых DB-соединений |
| `vpn_db_pool_overflow` | Gauge | Соединений сверх pool_size |
| `vpn_db_pool_checkedin` | Gauge | Свободных в пуле БД |
| `awg_api_http_request_duration_seconds` | Histogram | Время обработки HTTP-запроса |
| `awg_api_http_requests_inprogress` | Gauge | Текущие in-flight запросы |

### 11.2 Бэкап PostgreSQL

```bash
# Бэкап (добавить в cron)
docker exec amnezia-pg pg_dump -U amnezia_api amnezia > /backup/amnezia_$(date +%Y%m%d).sql

# Восстановление
cat /backup/amnezia_20260307.sql | docker exec -i amnezia-pg psql -U amnezia_api amnezia
```

### 11.3 Обновление

```bash
cd /opt/amnezia-api
git pull
docker compose up -d --build
# Alembic миграции применяются автоматически при старте контейнера
```

### 11.4 Ротация логов

Docker-контейнеры по умолчанию хранят логи без лимита. Добавьте в `/etc/docker/daemon.json`:

```json
{
  "log-driver": "json-file",
  "log-opts": {"max-size": "50m", "max-file": "3"}
}
```

```bash
sudo systemctl restart docker
```

---

## 12. Обход DPI: стратегия для России

### 12.1 Что блокирует ТСПУ в 2025–2026

| Протокол | Статус | Детали |
|----------|--------|--------|
| WireGuard | **Заблокирован** | С августа 2024, фиксированные заголовки |
| OpenVPN | **Заблокирован** | Opcode `0x38`, паттерны TLS |
| IPsec/IKEv2 | **Заблокирован** | С 2022–2023 |
| Shadowsocks | **На мобильном заблокирован** | Энтропийный анализ, с октября 2024 |
| AmneziaWG 1.x | **Детектируется** | Фиксированные H-значения → сигнатурный анализ |
| **AmneziaWG 2.0** | **Работает** | Динамические H-диапазоны + CPS мимикрия |
| VLESS/XRay Reality | Частично тестируется | Блокировки начались с ноября 2025 |

### 12.2 Ключевые принципы

1. **Уникальные параметры на каждый сервер** — не дублируйте H1–H4 между серверами
2. **443/UDP порт** — маскировка под QUIC, блокировка сломает пол-интернета
3. **CPS-мимикрия** — I1 с QUIC-заголовком делает хэндшейк неотличимым от QUIC
4. **DNS внутри туннеля** — `AllowedIPs = 0.0.0.0/0`, DNS = `8.8.8.8`
5. **Нет Cloudflare DNS** — `1.1.1.1` периодически блокируется
6. **Резервные сервера** — минимум 2 в разных странах/провайдерах
7. **Мониторинг** — [dpidetector.org](https://dpidetector.org/) для отслеживания блокировок по регионам

### 12.3 Чего НЕЛЬЗЯ делать

- Использовать порт 51820 (стандартный WG порт)
- Оставлять H1–H4 = 0 (AWG становится обычным WireGuard)
- Ставить Jmax ≥ MTU (фрагментация = красный флаг)
- Дублировать параметры обфускации между клиентами
- Публиковать свои H1–H4 значения (компрометирует уникальность)
- Открывать панель управления (Swagger UI) на публичный IP

### 12.4 Ресурсы мониторинга

- **[dpidetector.org](https://dpidetector.org/)** — краудсорсинг: какие протоколы блокируются в каких регионах РФ
- **[t.me/amnezia_vpn](https://t.me/amnezia_vpn)** — Telegram-канал Amnezia, оперативные отчёты о блокировках
- **[ntc.party](https://ntc.party/c/community/amnezia/17)** — форум NTC, техническое обсуждение обхода DPI
- **Health endpoint API** — мониторьте `active_peers`; резкое падение = DPI обнаружила сигнатуру

---

## 12.5 Multi-server: управление несколькими серверами

API поддерживает работу с несколькими AWG серверами. Каждый сервер хранит свои параметры обфускации, SSH-доступ и сетевые настройки в таблице `servers`.

### Архитектура

```
API (FastAPI)
├── DockerLocalTransport → co-located AWG контейнер (ssh_host=localhost)
└── SSHDockerTransport   → удалённые AWG серверы (asyncssh → docker exec)
```

### Регистрация сервера

```bash
curl -X POST http://localhost:8000/api/v1/servers \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "nl-amsterdam-01",
    "ssh_host": "203.0.113.20",
    "ssh_port": 22,
    "ssh_user": "root",
    "ssh_key_path": "/root/.ssh/id_ed25519",
    "awg_container_name": "amnezia-awg2",
    "awg_endpoint": "203.0.113.20:443",
    "subnet": "10.8.2.0/24",
    "awg_jc": 4, "awg_jmin": 50, "awg_jmax": 1000,
    "awg_s1": 80, "awg_s2": 30, "awg_s3": 0, "awg_s4": 0,
    "awg_h1": "1234567890", "awg_h2": "987654321",
    "awg_h3": "111222333", "awg_h4": "444555666",
    "capacity": 253
  }'
```

### Выбор сервера при выдаче клиента

1. **Явный** — `"server_id": 1` в теле запроса
2. **Sticky** — если у `user_id` уже есть клиенты на сервере, новые идут туда же
3. **Least-loaded** — автоматически на сервер с наименьшей загрузкой (active_clients/capacity)

### Миграция с одного сервера

При обновлении с single-server на multi-server Alembic миграция автоматически создаёт запись сервера из переменных `.env` и привязывает существующих клиентов. Также можно использовать скрипт:

```bash
python scripts/seed_legacy_server.py --name my-vpn-de    # из .env
python scripts/seed_legacy_server.py --dry-run            # только показать SQL
```

### API эндпоинты серверов

| Method | Path | Описание |
|--------|------|----------|
| `POST` | `/api/v1/servers` | Регистрация нового AWG сервера |
| `GET` | `/api/v1/servers` | Список серверов (пагинация + фильтр `is_active`) |
| `GET` | `/api/v1/servers/{id}` | Детали сервера (без `ssh_key_path`) |
| `PATCH` | `/api/v1/servers/{id}` | Частичное обновление |
| `DELETE` | `/api/v1/servers/{id}` | Soft-delete (только без активных клиентов) |
| `POST` | `/api/v1/servers/{id}/sync` | Получить pubkey + подсчитать peers |
| `POST` | `/api/v1/servers/{id}/health` | Health-check: SSH, Docker, AWG, IP пул |

---

## 13. Troubleshooting

### API не стартует

```bash
docker compose logs amnezia-api 2>&1 | head -50
```

| Ошибка | Решение |
|--------|---------|
| `API_BEARER_TOKEN must be set` | Сгенерируйте токен и вставьте в `.env` |
| `connection refused` (asyncpg) | PostgreSQL ещё не готов или `DATABASE_URL` неверный |
| `Cannot connect to Docker` | `DOCKER_GID` не совпадает с `stat -c '%g' /var/run/docker.sock` |
| `redis.exceptions.ConnectionError` | Redis не запущен или `REDIS_URL` неверный |

### Клиент не подключается

| Симптом | Решение |
|---------|---------|
| Timeout | Проверьте `ufw allow 443/udp`, параметры H1–H4 совпадают |
| Handshake fails | Параметры обфускации в `.env` ≠ `awg0.conf` |
| DNS не работает | `AWG_DNS=8.8.8.8`, `AllowedIPs = 0.0.0.0/0` |
| Медленно | Уменьшите S4 (affects every data packet) |

### Контейнер и bind mount

| Симптом | Решение |
|---------|---------|
| `cannot access /opt/amnezia/awg/awg0.conf` | Нет bind mount — пересоздайте контейнер с `-v /opt/amnezia/awg:/opt/amnezia/awg` |
| `awg-quick save` ошибка `does not exist` | `awg-quick save` ищет конфиг в `/etc/amnezia/amneziawg/`, которого нет. Используйте ручное добавление peer в конфиг-файл |
| После смены настроек в приложении пропал bind mount | Приложение AmneziaVPN пересоздаёт контейнер без bind mount. Повторите шаг 3.1 |
| Контейнер в restart loop | Убедитесь что используете `amnezia-awg2:latest` (собранный приложением), а не базовый `amneziavpn/amneziawg-go:latest` |

### Проверка AWG-контейнера

```bash
# Статус интерфейса
docker exec amnezia-awg2 awg show awg0

# Проверка конфига
docker exec amnezia-awg2 cat /opt/amnezia/awg/awg0.conf

# Логи контейнера
docker logs amnezia-awg2 --tail 50

# Тест connectivity
docker exec amnezia-awg2 ping -c 3 8.8.8.8
```

---

## Чек-лист перед запуском

- [ ] Сервер вне юрисдикции РФ
- [ ] Docker + Docker Compose установлены
- [ ] IP forwarding включен (`sysctl net.ipv4.ip_forward`)
- [ ] AWG 2.0 контейнер запущен (`docker ps | grep amnezia-awg2`)
- [ ] Контейнер имеет bind mount `/opt/amnezia/awg` (`docker inspect amnezia-awg2 | grep Binds`)
- [ ] AWG слушает на порту 443/UDP (`ss -ulnp | grep 443`)
- [ ] AWG интерфейс поднят (`docker exec amnezia-awg2 awg show awg0`)
- [ ] H1–H4 в формате диапазонов (AWG 2.0)
- [ ] S3, S4 заданы (AWG 2.0)
- [ ] Серверный публичный ключ сохранён
- [ ] `.env` создан из `.env.example` с уникальными значениями
- [ ] `API_BEARER_TOKEN` сгенерирован (≥32 символа)
- [ ] `PG_PASSWORD` сгенерирован и вставлен в `DATABASE_URL`
- [ ] `AWG_ENDPOINT` = ваш внешний IP:443
- [ ] Параметры обфускации в `.env` совпадают с `awg0.conf` (включая S3, S4, H-диапазоны)
- [ ] `DOCKER_GID` совпадает с `stat -c '%g' /var/run/docker.sock`
- [ ] `docker compose up -d --build` → все 3 контейнера healthy
- [ ] Health endpoint возвращает `"status": "ok"`
- [ ] Тестовый клиент подключается и получает интернет
- [ ] Nginx + HTTPS настроен (production)
- [ ] UFW: открыты только 22/tcp, 443/udp, (443/tcp для HTTPS API)
- [ ] Бэкап PostgreSQL настроен (cron)
