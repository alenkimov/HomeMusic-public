# Установка и эксплуатация HomeMusic

[← Назад в README](../README.md) · [Доступ снаружи](remote-access.md) · [ИИ и GPU](ai-and-gpu.md) · [Интеграции и бэкапы](integrations.md) · [Клиенты](clients.md) · [Разработка](development.md)

---

## Требования

- **Docker** с `docker compose` v2 (на Windows — **WSL2 + нативный Docker Engine** внутри Ubuntu либо Docker Desktop; на Linux и macOS — Docker Engine / Docker Desktop).
- **RAM:** рекомендуется от 4 ГБ для Docker (PostgreSQL в `docker-compose.yml` запускается с `shared_buffers=1GB` и `effective_cache_size=4GB`). Для `embedder` заложен лимит `mem_limit: 12g`.
- **Видеокарта NVIDIA:** опциональна. Без GPU Хаб работает полностью (миксы и «Моя волна» строятся по каталогам, Last.fm и истории прослушиваний). С NVIDIA GPU (8+ ГБ VRAM) дополнительно работают 5 локальных аудио-нейросетей `embedder` и опциональная локальная LLM `ollama`.
- **Диск:** папка музыки `MUSIC_ROOT` с подпапками `library`, `.trash`, `.backups`. В Хабе встроен глобальный стоп-кран диска: при менее чем **45 ГБ** свободного места новые загрузки приостанавливаются.

> [!NOTE]
> Рабочие файлы загрузок и кэш прослушивания (`STAGING_ROOT`) хранятся внутри Linux-тома Docker `hub-data` (`/data/staging`), а не в `MUSIC_ROOT/staging`. Это сделано специально для скорости на Windows/WSL2 (избегается медленный 9P bind mount).

---

## Пошаговая установка вручную

### 1. Клонируйте репозиторий и создайте папки

```bash
git clone https://github.com/alenkimov/HomeMusic-public.git HomeMusic
cd HomeMusic
```

Создайте папку для музыки и три подпапки (пример для Linux/macOS и WSL2):

```bash
mkdir -p /srv/music/library /srv/music/.trash /srv/music/.backups
```

На Windows (PowerShell):

```powershell
mkdir D:\Music\library, D:\Music\.trash, D:\Music\.backups
```

> [!IMPORTANT]
> **Windows + WSL2 Docker Engine:** если Docker запущен внутри дистрибутива Ubuntu в WSL2 (без Docker Desktop), указывайте `MUSIC_ROOT` в `.env` в формате WSL-пути, например `/mnt/d/Music`, а не `D:\Music`.

### 2. Подготовьте `.env` и `config.yaml`

```bash
cp .env.example .env
cp config.example.yaml config.yaml
```

Проверьте, что `config.yaml` — именно файл, а не пустая директория (если запустить Compose без `config.yaml`, Docker создаст вместо него папку).

Заполните обязательные переменные в `.env`:

| Переменная | Назначение | Как сгенерировать |
|---|---|---|
| `MUSIC_ROOT` | Путь к папке с `library/`, `.trash/`, `.backups/` | Например `/srv/music`, `/mnt/d/Music` или `D:\Music` |
| `ND_PASSWORDENCRYPTIONKEY` | Ключ шифрования паролей в Navidrome (**не менять после первого старта!**) | `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `NAVIDROME_ADMIN_USER` | Логин первого админа Navidrome (по умолчанию `admin`) | `admin` |
| `NAVIDROME_ADMIN_PASSWORD` | Пароль админа Navidrome | `python3 -c "import secrets; print(secrets.token_urlsafe(20))"` |
| `HUB_DB_PASSWORD` | Пароль PostgreSQL Хаба | `python3 -c "import secrets; print(secrets.token_urlsafe(24))"` |
| `HUB_SECRET_KEY` | 44-символьный ключ Fernet (шифрует пароли пользователей и токены интеграций в БД) | `python3 -c "import os, base64; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"` |

> [!CAUTION]
> **Сохраните резервную копию `.env` в надёжном месте** (менеджер паролей, флешка). `.env` никогда не отправляется в Google Drive-бэкапы: без `HUB_SECRET_KEY` при восстановлении базы пользователям придётся заново задавать пароли, а интеграции нужно будет переподключить.

### 3. Если на машине НЕТ NVIDIA GPU

В базовом `docker-compose.yml` сервис `embedder` не привязан к профилю и резервирует `driver: nvidia`. На машинах без NVIDIA GPU (macOS, Linux/Windows без NVIDIA Container Toolkit) **не редактируйте отслеживаемый `docker-compose.yml`** — создайте рядом локальный файл `docker-compose.override.yml`:

```yaml
services:
  embedder:
    profiles: ["gpu-only"]
```

И добавьте в `.env` пустую строку:

```dotenv
EMBEDDER_URL=
```

После этого обычные команды `docker compose up -d --build`, `HomeMusic.bat` и `scripts/update-server.ps1` будут корректно поднимать стек без `embedder`, а Хаб не будет тратить время на его опрос.

### 4. Поднимите стек

```bash
docker compose up -d --build
```

Опционально после пересборки удалите безымянные старые слои (`<none>`), чтобы не копить гигабайты в Docker (особенно актуально с `embedder`, образ которого весит ~7–10 ГБ):

```bash
docker image prune -f
```

### 5. Создайте первого администратора Navidrome

При первом запуске база Navidrome пуста. Создайте админа с теми же `NAVIDROME_ADMIN_USER` и `NAVIDROME_ADMIN_PASSWORD`, что указаны в `.env`:

- **Через браузер:** откройте `http://localhost:4533` и заполните форму первого входа.
- **Или одной командой из терминала:**

```bash
curl -fsS -X POST http://localhost:4533/auth/createAdmin \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"<NAVIDROME_ADMIN_PASSWORD>"}'
```

### 6. Проверьте работоспособность

```bash
curl -fsS http://localhost:8080/healthz
# Ожидается: {"ok":true,"navidrome":true,...}

docker exec homemusic_hub python -c \
  "import urllib.request; print(urllib.request.urlopen('http://youtube-pot:4416/ping', timeout=5).status)"
# Ожидается: 200
```

Если включён GPU `embedder`:

```bash
docker exec homemusic_embedder python -c \
  "import urllib.request; print(urllib.request.urlopen('http://localhost:8090/healthz', timeout=5).read().decode())"
```

Откройте Хаб в браузере по адресу `http://localhost:8080` и войдите под учёткой администратора Navidrome.

---

## Управление и автообновление

### Быстрый тумблер на Windows (`HomeMusic.bat`)

Ярлык `HomeMusic.bat` в корне репозитория включает и выключает весь стек одним кликом:
- Сначала ищет нативный Docker Engine внутри WSL2 (`wsl -d Ubuntu -- docker info`); если его нет — запускает Docker Desktop.
- При выключении проверяет активную очередь загрузок в БД, предупреждает и просит подтверждение перед `docker compose stop`. Выключенный так стек не поднимется сам после перезагрузки ПК.

Для удобного мониторинга в трее Windows (с CPU/RAM/GPU и Discord RPC) используйте [HomeMusic Monitor](clients.md#3-монитор-в-трее-windows-и-discord-rpc-monitor).

### Автоматическое обновление (`scripts/update-server.ps1`)

Скрипт поддерживает как нативный WSL2 Ubuntu Docker Engine, так и Docker Desktop:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\update-server.ps1 -Install    # задача в Планировщике каждые 15 мин
powershell -ExecutionPolicy Bypass -File .\scripts\update-server.ps1 -Install -Minutes 30
powershell -ExecutionPolicy Bypass -File .\scripts\update-server.ps1             # обновить сейчас
powershell -ExecutionPolicy Bypass -File .\scripts\update-server.ps1 -Force      # принудительно пересобрать Хаб
powershell -ExecutionPolicy Bypass -File .\scripts\update-server.ps1 -Uninstall  # удалить задачу
```

Как работает скрипт:
1. Делает `git fetch` (только fast-forward; при изменённых отслеживаемых файлах останавливается).
2. Если идут загрузки — откладывает обновление (но не дольше часа).
3. Пересобирает **только затронутые** сервисы (`hub`, `embedder`, `tunnel`), записывает `HM_COMMIT` для раздела «О сервере», выполняет `docker compose up -d`, ждёт `/healthz` и чистит `<none>`-образы (`docker image prune -f`).
4. Ведёт журнал `update.log` в корне проекта (авторотация на 1 МБ).

### Обновление вручную (Linux / macOS / Windows)

```bash
git pull --ff-only
docker compose up -d --build
docker compose pull navidrome   # после смены версии в docker-compose.yml
docker image prune -f
```

> [!TIP]
> `yt-dlp` периодически требует обновления после изменений YouTube: версия закреплена в `hub/pyproject.toml` (поднимите версию, выполните `uv lock` в `hub/` и пересоберите `hub`). При обновлении `bgutil-ytdlp-pot-provider` держите версию тега `youtube-pot` в `docker-compose.yml` синхронной с плагином.

---

## Диагностика и полезные команды

```bash
docker compose ps
docker logs --tail 50 homemusic_hub          # JSON-логи API Хаба
docker logs --tail 50 homemusic_hub_worker   # логи фонового воркера
docker logs --tail 20 homemusic_tunnel       # подключения SSH-туннеля (профиль tunnel)
curl -fsS http://localhost:8080/healthz
```

### Удалённая диагностика (`scripts/diag.py`)

Если в `.env` на сервере задан длинный случайный `DIAG_TOKEN` (и те же `DIAG_URL` / `DIAG_TOKEN` в локальном `.env.dev`), оператор может проверять сервер без SSH:

```bash
python scripts/diag.py status
python scripts/diag.py logs --role worker --level ERROR --since 2h
python scripts/diag.py timings
python scripts/diag.py sql "SELECT count(*) FROM tracks"
```

### Важные детали хранения

- **Стабильные ID треков:** Хаб записывает в аудиофайлы теги `HOMEMUSIC_TRACK_ID` и `HOMEMUSIC_ALBUM_ID`, по которым Navidrome строит PID (`navidrome/navidrome.toml`). Переименования и переносы не ломают плейлисты и лайки. Не меняйте правила `PID.*` без бэкапа базы Navidrome.
- **Корзина:** удалённые файлы хранятся в `MUSIC_ROOT/.trash/<дата>/` 30 дней (`library.trash_days` в `config.yaml`).
- **Источники и правила:** порядок провайдеров, домены `hitmoz`, `download_fallback`, `uploaded_before`, `reuploads` и `taste_model` настраиваются в `config.yaml` (см. комментарии в `config.example.yaml`).
