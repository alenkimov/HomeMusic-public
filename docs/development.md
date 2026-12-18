# Локальная разработка и тестирование

[← Назад в README](../README.md) · [Установка](deployment.md) · [Доступ снаружи](remote-access.md) · [ИИ и GPU](ai-and-gpu.md) · [Интеграции и бэкапы](integrations.md) · [Клиенты](clients.md)

---

## Схема dev-окружения

PostgreSQL, Navidrome и `youtube-pot` поднимаются в изолированном Docker-проекте `homemusic-dev` (`docker-compose.dev.yml`) со своими томами — боевую установку `homemusic` он не затрагивает. Хаб (FastAPI) и фронтенд (React + Vite) запускаются на хосте с горячей перезагрузкой.

Устройство кодовой базы подробно описано в [ARCHITECTURE.md](../ARCHITECTURE.md), спецификация API — в [hub/API.md](../hub/API.md), архитектурные решения — в [docs/adr/](adr/).

### Требования на хосте

- Docker (`docker compose` v2)
- [uv](https://docs.astral.sh/uv/) (Python 3.12+ ставится автоматически)
- Node.js 22+
- `ffmpeg`, `fpcalc` (`libchromaprint-tools`), `deno` (JS-рантайм для `yt-dlp`)

---

## Команды `scripts/dev.sh`

```bash
scripts/dev.sh up       # поднять dev-контейнеры; в первый раз создаст .env.dev, config.dev.yaml и data/music/
scripts/dev.sh hub      # Хаб на http://localhost:8080 (uvicorn --reload, HUB_ROLE=all)
scripts/dev.sh web      # PWA на http://localhost:5173 (/api проксируется на :8080)
scripts/dev.sh test     # тесты Хаба (аргументы передаются в pytest, например: scripts/dev.sh test -k tags)
scripts/dev.sh api      # перегенерировать web/src/api/openapi.json и TypeScript-типы schema.gen.ts
scripts/dev.sh scan     # запустить сканирование data/music/library в dev-Navidrome
scripts/dev.sh down     # остановить dev-контейнеры (down -v — также удалить dev-тома)
```

- Первый вход в dev-окружении: **`admin` / `admin`** (`ND_DEVAUTOCREATEADMINPASSWORD` в `docker-compose.dev.yml`).
- Тестовую музыку можно положить в `data/music/library` или загрузить через веб-интерфейс.
- Настройки Хаба для разработки — в `.env.dev` (любое поле `Settings` из `hub/app/config.py`), конфиг источников — `config.dev.yaml` (оба файла в `.gitignore`).
- `embedder` в dev-стеке по умолчанию не поднимается: миксы и волна строятся без аудио-эмбеддингов.

---

## Фронтенд без бэкенда, тесты и линтеры

### Только фронтенд (с мок-API)

```bash
cd web
npm ci
npm run dev:mock        # Vite сам отвечает встроенным фейковым API (web/mock/plugin.ts)
```

### Тесты Хаба

Тесты создают и удаляют временные базы на том же dev-PostgreSQL (`TEST_DATABASE_URL` в `.env.dev`). На Windows (Git Bash / MSYS) `scripts/dev.sh test` автоматически запускает `pytest` внутри Linux-контейнера `homemusic-hub:local` в 8 воркеров.

### Тесты `embedder`

Быстрые тесты (с фейковой моделью, без GPU):

```bash
cd embedder && uv run pytest -q -n auto
```

Внутри Docker-образа:

```powershell
docker run --rm -v "${PWD}\embedder:/src" -w /src homemusic-embedder:local \
  bash -c "uv sync -q --frozen --extra gpu && uv run --no-sync pytest -q -p no:cacheprovider -n 6"
```

С реальной моделью на GPU (медленно): добавьте `--gpus all -v homemusic_embedder-models:/models -e EMBEDDER_REAL_MODEL_TESTS=1` и флаг `-m gpu` к `pytest`.

### Архитектурный и кодовый контроль

```bash
scripts/verify.sh       # быстрая проверка перед коммитом
python scripts/strict.py # проверка отсутствия циклических/локальных импортов и инвариантов
```

---

## Соглашения по релизам

- Версия хранится в корневом файле `VERSION` в формате CalVer (`ГГГГ.ММ.N`, например `2026.12.44`), заметки релиза — в `CHANGELOG.md`.
- Оба файла читаются Хабом (`hub/app/version.py`) и отображаются пользователям в разделе **Меню → Что нового** и администратору в **О сервере**.
