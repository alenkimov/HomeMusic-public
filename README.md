<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-logo-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/hero-logo-light.svg" />
  <img alt="HomeMusic" src="docs/assets/hero-logo-light.svg" height="58" />
</picture>

<p>
  <strong>Личный музыкальный стриминг на своём сервере: 15+ каталогов, пословное караоке 60 fps,
  локальный GPU-ИИ, нативные приложения для Android, iPhone и Windows с полным офлайном и совместные комнаты — поверх Navidrome.</strong>
</p>

<p>
  <a href="https://github.com/alenkimov/HomeMusic-public/releases/latest"><img src="https://img.shields.io/github/v/release/alenkimov/HomeMusic-public?style=flat-square&color=039541&label=release" alt="GitHub Release" /></a>
  <a href="#скачать-приложения"><img src="https://img.shields.io/badge/apps-Android%20%C2%B7%20iPhone%20%C2%B7%20Windows-1ED760?style=flat-square&logoColor=white" alt="Android · iPhone · Windows" /></a>
  <a href="docker-compose.yml"><img src="https://img.shields.io/badge/deploy-Docker%20Compose-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker Compose" /></a>
  <a href="docs/ai-and-gpu.md"><img src="https://img.shields.io/badge/NVIDIA%20GPU-optional-76B900?style=flat-square&logo=nvidia&logoColor=white" alt="GPU Optional" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--or--later-blue?style=flat-square" alt="GPL-3.0-or-later" /></a>
</p>

<p>
  <a href="#скачать-приложения"><strong>Скачать приложения</strong></a> ·
  <a href="#быстрый-старт-за-1-копипаст">Быстрый старт</a> ·
  <a href="#в-работе">Галерея</a> ·
  <a href="#возможности">Возможности</a> ·
  <a href="#локальный-ии-на-gpu">ИИ на GPU</a> ·
  <a href="#архитектура">Архитектура</a> ·
  <a href="#документация">Документация</a>
</p>

<table>
  <tr>
    <td colspan="2">
      <img src="docs/assets/hero-desktop.webp" alt="HomeMusic — главная страница, «Моя волна», новинки и плеер" width="100%" />
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/assets/desktop-karaoke.webp" alt="Полноэкранный плеер с пословным караоке 60 fps и AI-переводом" width="100%" />
    </td>
    <td width="50%">
      <img src="docs/assets/desktop-taste-map.webp" alt="Интерактивная 2D-карта музыкальных вкусов сообщества" width="100%" />
    </td>
  </tr>
</table>

</div>

---

## Скачать приложения

Нативные приложения для **Android**, **iPhone** и **Windows** дают полноценное скачивание плейлистов и «Любимого» без лимитов браузера, кэш прослушанного (до 100 ГБ), «Офлайн-волну», системные кнопки наушников/клавиатуры и вход по биометрии (Face ID / Touch ID / Windows Hello). В обычном браузере работает лёгкий стриминг без засорения диска кэшем.

| Платформа | Загрузка из GitHub Releases | Что даёт нативное приложение |
|---|---|---|
| **Android** | [**Скачать `HomeMusic.apk`**](https://github.com/alenkimov/HomeMusic-public/releases/latest/download/HomeMusic.apk) | Системный плеер `MediaSession` с лайком на экране блокировки, выживание в фоне при смахивании, офлайн-плейлисты, системное меню «Поделиться» и обновление APK в 1 тап. |
| **iPhone / iPad** | [**Скачать `HomeMusic.ipa`**](https://github.com/alenkimov/HomeMusic-public/releases/latest/download/HomeMusic.ipa) | Двухдековый Swift-движок `AVPlayer` (кроссфейд и DJ-микс по BPM/тональности в обход ограничений Safari), Dynamic Island и гарнитура, вход с Face ID и полное офлайн-хранилище в памяти iPhone (`GBox` / `iosBoom` / `Feather` / `AltStore`). |
| **Windows 10 / 11** | [**Скачать `HomeMusic-Setup.exe`**](https://github.com/alenkimov/HomeMusic-public/releases/latest/download/HomeMusic-Setup.exe)<br/><sub>или [портативный `HomeMusic-Portable.exe`](https://github.com/alenkimov/HomeMusic-public/releases/latest/download/HomeMusic-Portable.exe)</sub> | Лёгкое приложение на **Rust + Tauri v2 + WebView2** (~5 МБ, без Electron): офлайн-плейлисты и кэш до 100 ГБ на диске ПК, сворачивание в системный трей с управлением треками, мультимедийные клавиши Windows, 10-полосный EQ, Windows Hello и статус в **Discord (`Rich Presence`)**. |

> **Подключение к своему серверу:** в любом приложении адрес вашего HomeMusic-сервера можно задать или сменить в **«Меню → Настройки → Это устройство → Адрес сервера»** (на Windows также из меню иконки в трее или по `Ctrl+Shift+S`). Все три сборки также раздаются напрямую самим Хабом (`/api/android/apk`, `/api/ios/HomeMusic.ipa`, `/api/windows/HomeMusic-Setup.exe`). Подробнее о сборке в 1 команду без Mac и Android Studio — в [docs/clients.md](docs/clients.md).

---

## Быстрый старт за 1 копипаст

Скопируйте промпт ниже в **Claude Code**, **Cursor**, **Codex** или **Antigravity** — агент сам проверит систему (Windows WSL2 / Docker Desktop, Linux, macOS, наличие или отсутствие NVIDIA GPU), задаст 3 вопроса, сгенерирует все ключи, поднимет контейнеры, создаст админа Navidrome и проверит `/healthz`.

````markdown
Разверни HomeMusic из текущего репозитория (если он ещё не клонирован — клонируй
`https://github.com/alenkimov/HomeMusic-public.git` и перейди в папку).

1. Проверь окружение (без лишних вопросов):
   - ОС (Windows: WSL2 Docker Engine или Docker Desktop; Linux; macOS),
     `docker compose` v2 и доступную Docker RAM (если < 3 ГБ — предупреди про
     `shared_buffers=1GB` у Postgres).
   - Наличие NVIDIA GPU + NVIDIA Container Toolkit:
     `docker run --rm --gpus all nvidia/cuda:12.8.1-base-ubuntu24.04 nvidia-smi`
     Если GPU недоступен — НЕ правь tracked `docker-compose.yml`; создай локальный
     `docker-compose.override.yml`:
     ```yaml
     services:
       embedder:
         profiles: ["gpu-only"]
     ```
     и укажи `EMBEDDER_URL=` (пусто) в `.env`, чтобы запуск не падал на `driver: nvidia`.

2. Задай мне одним коротким сообщением ровно 3 вопроса:
   - Путь к папке музыки (`MUSIC_ROOT`; если Docker запущен внутри WSL2 Ubuntu,
     переведи Windows-путь `D:\Music` в `/mnt/d/Music`).
   - Доступ: только локальная сеть / свой домен (`direct`) / через VPS (`tunnel`).
   - Нужны ли опциональные ключи сейчас (OpenRouter / Cloudflare AI, Telegram-бот,
     Google Drive бэкапы) — можно пропустить.

3. Подготовь файлы и секреты:
   - Создай подпапки `library`, `.trash`, `.backups` внутри `MUSIC_ROOT`.
   - Скопируй `config.example.yaml` → `config.yaml` (проверь, что это файл, не папка)
     и `.env.example` → `.env`.
   - Сгенерируй случайные `ND_PASSWORDENCRYPTIONKEY`, `NAVIDROME_ADMIN_PASSWORD`,
     `HUB_DB_PASSWORD` и 44-символьный Fernet-ключ `HUB_SECRET_KEY` без сторонних пакетов:
     `python3 -c "import os,base64; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"`
   - Для `direct`: `COMPOSE_PROFILES=direct`, `PUBLIC_DOMAIN`,
     `PUBLIC_HUB_URL=https://<домен>`, `PUBLIC_MUSIC_URL=` (пусто).
   - Для `tunnel`: ДО запуска сгенерируй `gateway/tunnel/tunnel_key` и `known_hosts`,
     задай `COMPOSE_PROFILES=tunnel`, `VPS_HOST`, `PUBLIC_MUSIC_URL`, `PUBLIC_HUB_URL`
     и выведи команду `scp`/`ssh` для `gateway/vps/setup-vps.sh`.
4. Запусти `docker compose up -d --build` и проверь стек:
   - Дождись `http://localhost:4533/ping` (200) и создай первого админа Navidrome
     через `POST http://localhost:4533/auth/createAdmin` с `username`/`password` из `.env`
     (403 = уже создан), затем проверь `POST /auth/login`.
   - Проверь: `GET http://localhost:8080/healthz` (`ok: true`, `navidrome: true`),
     `http://youtube-pot:4416/ping` (200) из `homemusic_hub`, и при наличии GPU —
     `http://localhost:8090/healthz` (200) из `homemusic_embedder`.
   - Выведи URL Хаба, логин/пароль админа и напомни сохранить копию `.env`.
````

<details>
<summary>Предпочитаете установить вручную? 5 шагов без ИИ-агента</summary>

```bash
# 1. Клонируйте репо и создайте папки для музыки
git clone https://github.com/alenkimov/HomeMusic-public.git HomeMusic && cd HomeMusic
mkdir -p /srv/music/library /srv/music/.trash /srv/music/.backups

# 2. Скопируйте конфиги и заполните обязательные переменные в .env
cp .env.example .env
cp config.example.yaml config.yaml
# Генерация валидного Fernet-ключа HUB_SECRET_KEY (без установки пакетов):
python3 -c "import os, base64; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"

# 3. Если на машине НЕТ NVIDIA GPU — скройте embedder локальным override и задайте EMBEDDER_URL= в .env:
printf 'services:\n  embedder:\n    profiles: ["gpu-only"]\n' > docker-compose.override.yml

# 4. Поднимите стек (или за ~20 секунд без сборки Хаба из исходников через готовый GHCR-образ)
docker compose up -d --build
# Готовый образ Хаба (обновление без компиляции):
# docker compose -f docker-compose.yml -f docker-compose.ghcr.yml up -d --pull always

# 5. Создайте первого админа Navidrome (логин/пароль как в .env) и проверьте Хаб:
curl -fsS -X POST http://localhost:4533/auth/createAdmin \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"<NAVIDROME_ADMIN_PASSWORD>"}'
curl -fsS http://localhost:8080/healthz
```

Подробная инструкция для Windows (WSL2 / Docker Desktop), Linux, macOS, доменов и VPS — в [docs/deployment.md](docs/deployment.md) и [docs/remote-access.md](docs/remote-access.md).

</details>

---

## В работе

### Звук, 10-полосный EQ, Device Connect и Group Jam

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/assets/desktop-eq.webp" alt="10-полосный графический эквалайзер с профилями под устройства" width="100%" />
      <br /><sub><strong>Звук без компромиссов:</strong> 10-полосный ISO-эквалайзер (32 Гц – 16 кГц, ±12 дБ, лимитер -1 дБ) с отдельными профилями под каждое аудиоустройство, нормализация <strong>EBU R128 (-14 LUFS)</strong> и умный кроссфейд с сохранением <strong>gapless</strong> внутри альбомов.</sub>
    </td>
    <td width="50%" valign="top">
      <img src="docs/assets/desktop-connect-jam.webp" alt="Device Connect, Chromecast и Group Jam" width="100%" />
      <br /><sub><strong>Мультирум и совместные комнаты:</strong> передача воспроизведения и пульт между телефоном и ПК (<strong>Device Connect</strong>), трансляция на <strong>Chromecast</strong> и синхронное прослушивание <strong>Group Jam («Слушать вместе»)</strong> с общей очередью.</sub>
    </td>
  </tr>
</table>

### Мульти-каталог, «Наведение порядка» и GPU-антицензура

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/assets/desktop-artist.webp" alt="Страница артиста из 5 каталогов с баннером и дискографией" width="100%" />
      <br /><sub><strong>Единые дискографии из 5 каталогов:</strong> Spotify, Яндекс Музыка, Apple Music, MusicBrainz и Hitmoz склеиваются в одну карточку артиста с широкими баннерами, сворачиванием тёзок, группировкой изданий (Deluxe / синглы / EP) и подпиской на новинки.</sub>
    </td>
    <td width="50%" valign="top">
      <img src="docs/assets/desktop-tidy-censor.webp" alt="Наведение порядка, анализ аудио на GPU и интерактивная волна цензуры" width="100%" />
      <br /><sub><strong>Автопилот библиотеки и антицензура:</strong> «Наведение порядка» чистит дубли, теги, версии и тексты по 8 областям доверия (с журналом отката и бюджетом ИИ <code>$2/мес</code>). Локальный GPU находит вырезанные тишиной и запиканные слова на интерактивной волне и подбирает чистый файл (включая базу <strong>FkCensorData</strong> на 3 300+ треков).</sub>
    </td>
  </tr>
</table>

### Люди, 3-уровневые роли и профили

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/assets/desktop-people.webp" alt="Раздел Люди: роли, онлайн-статус и совместимость вкусов" width="100%" />
      <br /><sub><strong>Роли и квоты для семьи и друзей:</strong> <code>admin</code>, <code>moderator</code> (8 гранулярных прав в стиле Telegram) и <code>user</code> (лимиты треков/ГБ, песочница пользовательских загрузок, стоп-кран диска на 45 ГБ). Регистрация по инвайтам <code>/invite/CODE</code> или почте, вход в 1 касание через <strong>Passkey</strong> и <strong>Telegram-бота</strong>, восстановление пароля через Telegram или почту в разделе «Безопасность».</sub>
    </td>
    <td width="50%" valign="top">
      <img src="docs/assets/desktop-profile.webp" alt="Профиль пользователя со статистикой и любимыми артистами" width="100%" />
      <br /><sub><strong>Профили и аналитика:</strong> личная статистика прослушиваний, публичные плейлисты, настройки приватности, круги Эйлера совместимости вкусов и 2D-карта сообщества на базе эмбеддингов MuQ-MuLan.</sub>
    </td>
  </tr>
</table>

### Телефон (нативные приложения Android APK и iPhone IPA)

<table>
  <tr>
    <td width="25%" align="center">
      <img src="docs/assets/mobile-home.webp" alt="Мобильная главная и Моя волна" width="100%" />
      <br /><sub>Главная и «Моя волна»</sub>
    </td>
    <td width="25%" align="center">
      <img src="docs/assets/mobile-player.webp" alt="Мобильный плеер с живым караоке и переводом поверх обложки" width="100%" />
      <br /><sub>Караоке + перевод на обложке</sub>
    </td>
    <td width="25%" align="center">
      <img src="docs/assets/mobile-offline.webp" alt="Офлайн-хранилище на устройстве и офлайн-волна" width="100%" />
      <br /><sub>Офлайн-плейлисты и «Офлайн-волна»</sub>
    </td>
    <td width="25%" align="center">
      <img src="docs/assets/mobile-library.webp" alt="Мобильная библиотека и плейлисты" width="100%" />
      <br /><sub>Библиотека и свайпы очереди</sub>
    </td>
  </tr>
</table>

### Приложения для Windows, iPhone и Android + монитор сервера в трее

<table>
  <tr>
    <td width="280" valign="top">
      <img src="docs/assets/monitor-tray.webp" alt="HomeMusic Monitor — нативная панель в трее Windows" width="280" />
    </td>
    <td valign="top">
      <p><strong>Нативный плеер для Windows (<code>windows/</code>):</strong> десктопное приложение (~5 МБ) на Rust + Tauri v2 + WebView2 с безлимитным офлайн-хранилищем на диске ПК, управлением из трея, мультимедийными клавишами Windows 11, 10-полосным эквалайзером и встроенным статусом в Discord (<code>Rich Presence</code>).</p>
      <p><strong>Нативные приложения для iPhone (<code>ios/</code>) и Android (<code>android/</code>):</strong> Swift-клиент с двухдековым <code>AVPlayer</code>, Face ID и файловым хранилищем APFS + Kotlin-клиент с <code>MediaSessionCompat</code> и автообновлением APK — оба собираются локально в Docker на Windows без Mac и без Android Studio (<a href="docs/clients.md">docs/clients.md</a>).</p>
      <p><strong>Монитор сервера <code>monitor/</code></strong> — отдельный <code>.exe</code> в трее Windows для администратора домашнего сервера в WSL2 (CPU/RAM контейнеров, <code>vmmem</code>, температура и VRAM NVIDIA GPU, место на диске и обновление сервера в 1 клик).</p>
    </td>
  </tr>
</table>

---

## Возможности

<table>
  <tr>
    <td width="50%" valign="top">

#### Плеер, караоке и тексты
- Пословное/послоговое караоке **60 fps** (дуэты, бэк-вокал, точки проигрышей, сдвиг `offset_ms`, ручной ввод LRC).
- **14 источников текстов** (Spicy Lyrics, lrc.red, LyricsPlus, Karalyr, FkCensorData, Яндекс, Spotify, LRCLIB, Kugou, NetEase, QQ, Musixmatch, Genius, lyrics.ovh).
- Живые и литературные **переводы песен** (`Amalgama-Lab`, `Genius`, пакетный конвейер `Helium` и облачный перевод по запросу через `Claude Haiku`).
- Свайпы на мобильном (вправо → в очередь, влево → следующим), синхронизируемый shuffle по спискам, умный поиск с опечатками, `ё→е`, транслитом и раскладкой.

</td>
    <td width="50%" valign="top">

#### Рекомендации, волна и теги
- **«Моя волна»** с настройкой настроения, контекста и знакомости на аудио-векторах MuQ-MuLan (Taste Model v2).
- **«Микс дня»**, **«Открытия недели»** (ListenBrainz + граф вкусов), автоплейлисты (`Топ месяца`, `Топ года`, `Давно не слушал`), рекомендации внизу плейлистов.
- Канонические авто-теги (`Язык`, `Жанр`, `Контекст`, `Настроение`) + личные теги с эмодзи.
- Бесплатный скробблинг в Last.fm (`ScrobblerBridge`) и ListenBrainz, импорт лайков и плейлистов из Spotify, Яндекс Музыки и ВК Музыки.

</td>
  </tr>
  <tr>
    <td width="50%" valign="top">

#### Офлайн в приложениях и сторонние клиенты
- Подписки на «Любимое», плейлисты и «Офлайн-волну» сохраняются прямо на диск в нативных приложениях **Android, iPhone и Windows** (на iPhone — напрямую в файловую систему APFS, на Windows и Android — без браузерных лимитов и вытеснения кэша).
- Умный кэш прослушанного (1–100 ГБ), офлайн-очередь лайков и тегов (`outbox`), поиск по скачанной медиатеке и мгновенный старт без сети.
- Встроенный **OpenSubsonic `/rest`** прокси: сторонние плееры (Tempus, Feishin, Symfonium) могут искать и стримить даже треки из внешних каталогов с автодокачкой.

</td>
    <td width="50%" valign="top">

#### Шаринг, сети и надёжность
- **Telegram-бот:** вход в аккаунт в 1 касание с защитой от фишинга, сброс пароля по коду в личку, отправка треков (автотранскод ≤ 50 МБ, текст, анонимный режим, кнопки `[ В очередь ] [ ❤️ ]`) и **плейлистов одним сообщением** (карточка с 2×2 коллажем или медиагруппа треков).
- Публичный виджет **«Сейчас играет»** (`/api/status/<token>/banner.svg`) для GitHub README / OBS.
- Доступ снаружи (`direct` Caddy с `X-Accel-Redirect` или `tunnel` на VPS), прокси по сервисам + **dual-mode `proxy-manager`** с L7-телеметрией и `proxy-bridge` для WSL2.
- Ночные бэкапы PostgreSQL/Navidrome локально и в **Google Drive** + восстановление одной командой (`restore-server.ps1`).

</td>
  </tr>
</table>

<details>
<summary>Полная матрица 15+ поддерживаемых сервисов и источников</summary>

| Сервис | Каталог и поиск | Аудиофайлы | Метаданные и тексты | Импорт / прочее | Ключ или подписка |
|---|---|---|---|---|---|
| **Spotify** | Поиск, артисты, дискографии, счётчики, публичные плейлисты | — | Жанры, обложки, даты, `color-lyrics`; ISRC с аккаунтом | Импорт лайков, плейлистов, истории | Бесплатно (гостевой доступ без входа; аккаунт для ISRC/импорта) |
| **Deezer** | Рекомендации для «Моей волны» | 30-с превью (для `embedder`) | — | — | Бесплатно, без ключа |
| **Яндекс Музыка** | Поиск, артисты, дискографии, оригинальная кириллица | **FLAC / MP3 320** | Жанры, обложки, `explicit`, синхр. LRC | Импорт лайков, плейлистов, альбомов | Каталог бесплатно; файлы — с подпиской Яндекс Плюс |
| **Apple Music / iTunes** | Поиск, артисты, дискографии, сверка изданий | — | ISRC, UPC, жанры, обложки, `explicit` | — | Бесплатно, без ключа (`amp-api`) |
| **MusicBrainz** | Записи, артисты, восстановление альбомов | — | MBID, ISRC, связи релизов | — | Бесплатно, без ключа |
| **FkCensorData** | Индекс нецензурных замен | **3 300+ чистых треков** | **1 400+ нецензурных LRC** | Автовыбор вместо запиканных копий | Бесплатно, без ключа |
| **YouTube / YT Music** | Поиск аудиокандидатов и перезаливов | M4A / Opus (`yt-dlp`) | Баннеры артистов, радио для миксов | Встроен `youtube-pot`, опц. cookies | Бесплатно |
| **SoundCloud** | Ремиксы, перезаливы, резервный fallback | Полные треки (`yt-dlp`) | Проверенные ссылки артистов | `download_fallback` при отказе YouTube | Бесплатно, без входа |
| **Hitmoz / hitmos.fm** | Поиск для русской музыки | MP3 | Автовыбор живого зеркала | — | Бесплатно, без входа |
| **Last.fm** | — | — | Жанры, похожие артисты, карта `/map` | Скробблинг (`ScrobblerBridge`) | Бесплатный API-ключ (в админке) |
| **ListenBrainz** | — | — | «Weekly Exploration» для «Открытий недели» | Скробблинг | Бесплатно, опц. токен пользователя |
| **ВК Музыка** | — | — | — | Импорт лайков и плейлистов | Бесплатно (вход на время импорта) |
| **14 источников лирики** | — | — | Пословные (TTML/KRC/ELRC), LRC и обычные тексты | Spicy Lyrics, lrc.red, LyricsPlus, Karalyr, LRCLIB, Kugou, NetEase, QQ, Musixmatch, Genius, lyrics.ovh + Яндекс, Spotify, FkCensorData | Большинство бесплатно без ключа |

</details>

---

## Локальный ИИ на GPU

Все 6 аудио-нейросетей работают локально в контейнере `embedder` — без облачных лимитов, тарифов и отправки вашей медиатеки наружу.

| Модель | Контейнер | Вес | Задача |
|---|---|---|---|
| **OpenMuQ/MuQ-MuLan-large** | `embedder` (`bf16` / `fp16`) | ~2,5 ГБ | 512-dim аудио↔текст эмбеддинги (~30 треков/с в `bf16`): «Моя волна», Taste Model v2, теги настроения/контекста, 2D-карта вкусов, поиск кросс-версий |
| **BS-RoFormer Revive V3e** | `embedder` (`fp16`) | ~610 МБ | Отделение вокала (~13 дБ SDR): детекция инструменталов, обрезанных файлов и аудиоцензуры |
| **Whisper large-v3-turbo** | `embedder` (`fp16` batch=16) | ~1,6 ГБ | Распознавание текста (~99 языков, ~1 с/трек), определение языка, проверка неверных текстов (`wrong_lyrics`) |
| **Silero VAD** | `embedder` | ~2 МБ | Отсечение инструментальных проигрышей до распознавания речи (с автоповтором без VAD на плотном вокале) |
| **Meta MMS-300M Forced Aligner** | `embedder` (`fp16` CTC) | ~1,2 ГБ | Пословное выравнивание (±20–50 мс, 1 130 языков): апгрейд в караоке 60 fps, калибровка сдвига, точные границы слов цензуры |
| **Beat This! (`final0`)** | `embedder` (GPU + DSP) | ~78 МБ | Нейросетевой расчёт точного BPM для DJ-кроссфейда (~77 мс/трек на GPU, без октавных ошибок) в паре с лог-частотной гармонической хромаграммой (`EDMA`) для музыкальной тональности |

> [!TIP]
> **Общая видеокарта и работа без GPU:** перед каждой задачей `embedder` проверяет реальную загрузку через `nvidia-smi` — если вы запустили игру или 3D-приложение (>4 ГБ VRAM сторонних программ или >25% нагрузки), модели мгновенно выгружаются из видеопамяти и фон встаёт на паузу (плюс можно включить ночное окно, например `01:00–08:00`). Видеокарта **не обязательна**: без `embedder` Хаб работает полностью, строя миксы и волну по каталогам, Last.fm и истории прослушиваний.

---

## Архитектура

```mermaid
flowchart LR
    C["Клиенты<br/>Android · iPhone · Windows<br/>Web · Tray Monitor · Subsonic"] --> GW["Шлюз (опц.)<br/>Caddy direct / VPS tunnel"]
    GW --> API["hub (API + PWA)<br/>FastAPI · SSE · /rest"]
    API <-->|"LISTEN / NOTIFY"| WRK["hub-worker<br/>загрузки · yt-dlp · tidy · миксы"]
    API & WRK --> PG[("PostgreSQL 17")]
    API & WRK --> ND["Navidrome<br/>сканирование · стрим"]
    WRK --> POT["youtube-pot<br/>PO-токены"]
    WRK -.->|"опц. GPU"| EMB["embedder<br/>6 аудио-моделей"]
    API & WRK -.->|"опц. API"| LLM["OpenRouter / Cloudflare AI<br/>перевод по запросу · tidy AI"]
```

Хаб разделён на два процесса (`hub` для мгновенного отклика приложений и `hub-worker` для тяжёлых загрузок, `ffmpeg`, `fpcalc` и фоновых циклов) — массовый импорт тысяч треков не тормозит плеер. Подробнее об инвариантах и потоках данных — в [ARCHITECTURE.md](ARCHITECTURE.md), спецификация API — в [hub/API.md](hub/API.md), ADR — в [docs/adr/](docs/adr/).

---

## Документация

| Руководство | Содержание |
|---|---|
| [Установка и эксплуатация](docs/deployment.md) | Ручной запуск на Windows (WSL2 / Docker Desktop), Linux, macOS, запуск без GPU, `HomeMusic.bat`, автообновление `update-server.ps1`, `diag.py` |
| [Доступ снаружи и прокси](docs/remote-access.md) | Режим `direct` (Caddy HTTPS + `X-Accel-Redirect`), обратный SSH-туннель на VPS (`setup-vps.sh` и откат), `proxy-manager` и `proxy-bridge` |
| [ИИ-модели и GPU](docs/ai-and-gpu.md) | Настройка `embedder` (6 локальных аудио-моделей, `bf16`), GPU Game Guard, политика фона, бенчмарк, OpenRouter и Cloudflare AI |
| [Интеграции, Telegram и бэкапы](docs/integrations.md) | Telegram-бот (вход в 1 касание, сброс пароля, треки, плейлисты, группы), SMTP, Last.fm/ListenBrainz, YouTube cookies, бэкапы в Google Drive и `restore-server.ps1` |
| [Клиенты и виджеты](docs/clients.md) | Приложения для Android (`.apk`), iPhone (`.ipa`) и Windows (`.exe`), сборка без Mac и Android Studio, Windows Tray Monitor + Discord RPC, SVG-баннер «Сейчас играет», Subsonic-клиенты |
| [Разработка и тесты](docs/development.md) | `scripts/dev.sh`, `docker-compose.dev.yml`, фронтенд с мок-API, pytest Хаба/embedder, `scripts/strict.py` и правила релизов |
| [История изменений](CHANGELOG.md) | Все релизы в формате CalVer (текущая версия в [VERSION](VERSION)) |

---

## Лицензия

HomeMusic распространяется под лицензией **GNU General Public License v3.0 or later** (`GPL-3.0-or-later`). Полный текст лицензии приведён в файле [LICENSE](LICENSE).
