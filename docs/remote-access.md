# Доступ снаружи, прокси и `proxy-manager`

[← Назад в README](../README.md) · [Установка](deployment.md) · [ИИ и GPU](ai-and-gpu.md) · [Интеграции и бэкапы](integrations.md) · [Клиенты](clients.md) · [Разработка](development.md)

---

## Варианты доступа к серверу

HomeMusic поддерживает три режима работы:

1. **Только домашняя сеть** (по умолчанию) — `COMPOSE_PROFILES` пуст, `PUBLIC_HUB_URL` и `PUBLIC_MUSIC_URL` пусты. Хаб доступен по `http://<LAN-IP>:8080`, Navidrome по `:4533`.
2. **Публичный статический IP и домен (`direct`)** — встроенный контейнер Caddy (`gateway/direct/Caddyfile`) сам получает Let's Encrypt HTTPS и отдаёт аудио с диска через `X-Accel-Redirect`.
3. **За NAT / без белого IP через VPS (`tunnel`)** — укреплённый обратный SSH-туннель с домашнего ПК на ваш VPS (`gateway/tunnel/` + `gateway/vps/setup-vps.sh`).

---

## Режим `direct`: свой домен и белый IP

1. Создайте A-запись домена (например, `music.example.com`) на ваш домашний IP и пробросьте на роутере порты `80/tcp`, `443/tcp` и `443/udp` на сервер с HomeMusic.
2. В `.env` задайте:
   ```dotenv
   COMPOSE_PROFILES=direct
   PUBLIC_DOMAIN=music.example.com
   PUBLIC_HUB_URL=https://music.example.com
   PUBLIC_MUSIC_URL=
   ```
   > [!IMPORTANT]
   > Если сервер стоит **напрямую на белом статическом IP без домашнего NAT-роутера** (например, выделенный сервер или хост с публичным интерфейсом), обязательно закройте сырые порты `:8080` и `:4533` от интернета в `.env`, чтобы весь внешний трафик шёл только через HTTPS-шлюз Caddy (`:443`):
   > ```dotenv
   > HUB_BIND_IP=127.0.0.1
   > NAVIDROME_BIND_IP=127.0.0.1
   > ```
   > *(Если одновременно нужен прямой доступ по локальной сети без DNS, укажите здесь внутренний LAN-адрес сервера вида `192.168.1.10`).*
   > [!NOTE]
   > `PUBLIC_MUSIC_URL` в режиме `direct` остаётся пустым: Navidrome наружу не публикуется, а сторонние Subsonic-клиенты (Tempus, Feishin) подключаются к тому же домену Хаба (`/rest`), где работает защита от перебора паролей и поиск по внешним каталогам.
3. Примените конфигурацию:
   ```bash
   docker compose up -d
   ```

Если перед Caddy уже стоит другой обратный прокси на хосте, порты и адрес привязки Caddy можно переопределить в `.env` через `CADDY_BIND_IP`, `CADDY_HTTP_PORT`, `CADDY_HTTPS_PORT`.

**Почему `direct` самый быстрый:** Caddy получает от Хаба заголовок `X-Accel-Redirect` и отдаёт аудиофайлы напрямую с `/srv/_files` (с поддержкой HTTP Range для мгновенной перемотки и заголовков CORS для Chromecast), не нагружая Python.

---

## Режим `tunnel`: обратный SSH-туннель через VPS

```text
Телефон / Браузер ──HTTPS──▶ VPS 203.0.113.10 (Caddy)
                               :8444 → 127.0.0.1:4533 ─┐
                               :8445 → 127.0.0.1:8080 ─┤ обратный SSH-туннель (homemusic-tunnel)
                                                       ▼
                        ПК: homemusic_tunnel ──▶ navidrome:4533, hub:8080
```

### 1. Подготовьте ключи ДО запуска контейнера

На домашнем сервере (один раз):

```bash
ssh-keygen -t ed25519 -N "" -C homemusic-tunnel -f gateway/tunnel/tunnel_key
ssh-keyscan -t ed25519 203.0.113.10 > gateway/tunnel/known_hosts
```

> [!IMPORTANT]
> Оба файла (`tunnel_key` и `known_hosts`) должны существовать **до** `docker compose up -d`, иначе Docker смонтирует на их месте пустые папки. Файлы добавлены в `.gitignore` и в git не попадают.

### 2. Настройте VPS (один раз, идемпотентно)

На VPS должны быть установлены `caddy` (с `/etc/caddy/Caddyfile`) и `nftables`. Скрипт `gateway/vps/setup-vps.sh` не трогает другие сервисы на VPS и сохраняет бэкап всех изменяемых файлов в `/root/homemusic-gateway-backup/`:

```bash
scp gateway/vps/setup-vps.sh root@203.0.113.10:/root/homemusic-setup-vps.sh
ssh root@203.0.113.10 "bash /root/homemusic-setup-vps.sh 203.0.113.10 '$(cat gateway/tunnel/tunnel_key.pub)'"
```

Что делает скрипт на VPS:
- Создаёт системного пользователя `homemusic-tunnel` без шелла (`PermitListen` только `127.0.0.1:4533` и `127.0.0.1:8080`, `ForceCommand /usr/sbin/nologin`).
- Ставит systemd-службу `homemusic-tunnel-watchdog`, которая завершает зависшие TCP-сессии туннеля через 45 с, чтобы порт мгновенно освобождался для переподключения.
- Поднимает отдельную таблицу `nftables` (`inet homemusic_guard`), закрывающую порты `4533`/`8080` со всех интерфейсов кроме `lo`.
- Добавляет управляемый блок в `/etc/caddy/Caddyfile` (HTTPS для IP на `:8444` и `:8445`).

### 3. Включите профиль в `.env`

```dotenv
COMPOSE_PROFILES=tunnel
VPS_HOST=203.0.113.10
PUBLIC_MUSIC_URL=https://203.0.113.10:8444
PUBLIC_HUB_URL=https://203.0.113.10:8445
```

Запустите туннель:

```bash
docker compose up -d --build tunnel
docker logs --tail 20 homemusic_tunnel
```

### Откат шлюза на VPS

```bash
ssh root@203.0.113.10
systemctl disable --now homemusic-tunnel-watchdog homemusic-guard-firewall
rm -f /etc/systemd/system/homemusic-tunnel-watchdog.service \
      /etc/systemd/system/homemusic-guard-firewall.service \
      /usr/local/sbin/homemusic-tunnel-watchdog
rm -rf /etc/homemusic
nft delete table inet homemusic_guard 2>/dev/null || true
systemctl daemon-reload
rm -f /etc/ssh/sshd_config.d/61-homemusic-tunnel.conf && sshd -t && systemctl reload ssh
pkill -u homemusic-tunnel || true; userdel -r homemusic-tunnel
# В /etc/caddy/Caddyfile удалите блок между "# >>> homemusic" и "# <<< homemusic", затем:
systemctl reload caddy
```

---

## Прокси, журнал запросов и `proxy-manager`

Все исходящие запросы Хаба проходят через единый слой маршрутизации `hub/app/outbound.py` и фиксируются в журнале `outbound_requests` (хранится 14 дней, значения query-параметров и токены автоматически вырезаются).

### Обычный режим (настройка через интерфейс)

Администратор открывает **Меню → Прокси и запросы** (`/admin/outbound`), добавляет HTTP/HTTPS/SOCKS5/SOCKS5h-прокси, проверяет их IP/страну и привязывает к конкретному внешнему сервису (Spotify, Apple Music, YouTube, AI и т.д.) или к отдельному подключённому аккаунту интеграции.

### Интеграция с внешним `proxy-manager` (Dual-Mode)

Если у вас развёрнут внешний пул прокси `proxy-manager`, Хаб умеет работать с ним в dual-mode (sticky-слоты, pre-flight failover, автоматический hot-swap при сбое идемпотентного запроса и фоновая L7-телеметрия 2xx–3xx / 402 / 403 / 429):

```dotenv
PROXY_MANAGER_ENABLED=true
PROXY_MANAGER_API_URL=http://host.docker.internal:18090
PROXY_MANAGER_PROXY_ADDR=host.docker.internal:11080
PROXY_MANAGER_PROJECT=homemusic
PROXY_MANAGER_API_KEY=<ключ>
# Опционально:
# PROXY_MANAGER_TAGS=residential
# PROXY_MANAGER_SERVICES=ai,apple,musicbrainz,hitmoz,soundcloud,spotify
```

Если `PROXY_MANAGER_SERVICES` оставить пустым, через `proxy-manager` пойдут сервисы, привязанные в БД на странице «Прокси и запросы». В админке также доступна ручная смена слота (swap).

### Профиль `proxy-bridge` для Windows + WSL2 Mirrored Networking

Если `proxy-manager` слушает только Windows `127.0.0.1:8090` / `127.0.0.1:1080`, контейнеры Docker в WSL2 не могут достучаться до loopback хоста напрямую без публикации портов в LAN. Добавьте профиль `proxy-bridge` в `.env`:

```dotenv
COMPOSE_PROFILES=direct,proxy-bridge
# По умолчанию пробрасывает docker0: 18090 -> 127.0.0.1:8090, 11080 -> 127.0.0.1:1080
# PROXY_BRIDGE_FORWARDS=18090=127.0.0.1:8090,11080=127.0.0.1:1080
```

Сервис `homemusic_proxy_bridge` (`hub/app/proxy_bridge.py`) слушает строго внутренний интерфейс `docker0` и не открывает порты в локальную сеть.
