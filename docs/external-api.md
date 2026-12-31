# Внешний API и ключи доступа (`hm_pat_...`)

HomeMusic предоставляет официальный внешний API `/api/ext/v1/*` для Telegram-ботов и внешних приложений: read-only ручки чтения (`GET`/`HEAD`) и делегированную отправку треков через общего бота сервера (`POST /api/ext/v1/social/send-track`). Доступ выдаётся по персональным ключам доступа (`Personal Access Tokens`, префикс `hm_pat_`), которые создаются и отзываются в браузере в разделе **«Настройки → Безопасность»**.

## Ключевые гарантии и изоляция прав (`ApiTokenScope`)

- **Два независимых скоупа (`ext:audio` и `ext:social`):**
  - `ext:audio` *(по умолчанию)* — поиск по библиотеке и каталогам, расширенный `/api/ext/v1/resolve` (включая `version_label`, `display_title`, `open_url` и `service_links`), контекст песни `/api/ext/v1/track-context` (текст, русский перевод и факты/аннотации Genius), скачивание готового аудио `/api/ext/v1/audio`, обложки `/api/ext/v1/thumb`, делегированная отправка карточки трека через общего бота сервера `POST /api/ext/v1/social/send-track` и безопасное чтение (`GET`/`HEAD`) `/api/search/*`, `/api/song-facts`, `/api/listen`, `/api/listen/stream`. Доступ к данным пользователей, статистике, профилям и миксам закрыт (`403`).
  - `ext:social` *(опционально)* — доступ к социальным read-only ручкам `/api/ext/v1/social/*` для групповых чатов друзей (`squad-tastes`, `recommendations`, `match-track`, `recent-shares`). Выпустить ключ с `ext:social` может любой пользователь, но чтение вкусов и рекомендаций **других** участников сервера (а также `recent-shares` группового чата) разрешено только если владелец ключа — **администратор сервера** (`is_admin=True` / `role="admin"`), **и** у целевого участника включена настройка приватности `User.show_stats == True` (при `show_stats == False` возвращается `privacy_hidden: true` без артистов, жанров, истории и дизлайков).
- **Ноль побочных эффектов слушателя (`Zero side-effects` & `Track ≠ File`):** все запросы чтения (`GET`/`HEAD`) с `Authorization: Bearer hm_pat_...` (а также параметр `?side_effects=0` на `/api/listen` и `/api/listen/stream`) не создают записи `PlayEvent`, не создают постоянные строки `Track` или `TrackLink` для эфемерных каталожных ссылок (`ym:...`, `sp:...`, `dz:...`, `hm:...`), не вызывают `activity.note()` (не тормозят `hub-worker`) и не обновляют `User.last_seen_at`. Единственная изменяющая ручка `POST /api/ext/v1/social/send-track` выполняется в `hub-worker` только по явному запросу бота (при необходимости ставя внешний трек на фоновую докачку и по умолчанию не записывая отправку в `recent-shares`).
- **Готовность к Telegram Bot API:** `/api/ext/v1/audio` всегда отдаёт `.mp3` или AAC `.m4a` размером до `50 MiB` (исходники `.opus`, `.ogg`, `.webm`, `.flac` и файлы свыше лимита автоматически перекодируются в AAC `.m4a`), а `/api/ext/v1/thumb` возвращает baseline RGB `JPEG` не больше `320×320 px` и `200 KB`.
- **Раздача без буферизации в Python:** за Caddy аудиофайл передаётся через `X-Accel-Redirect` (с заголовками `Content-Disposition`, `Content-Length`, `Accept-Ranges`, `X-HomeMusic-Transcoded`).

## Управление ключами доступа (только браузерная сессия)

Запросы к `/api/auth/tokens` с `Authorization: Bearer hm_pat_...` всегда отклоняются с `403`.

- `GET /api/auth/tokens` — список активных ключей (без секрета).
- `POST /api/auth/tokens` — выпуск нового ключа (`name`, опционально `expires_in_days` от `1` до `3650`, `scopes: ["ext:audio"]` или `["ext:audio", "ext:social"]`). Поле `token` возвращается **один раз**. Максимум `25` активных ключей на аккаунт.
- `DELETE /api/auth/tokens/{token_id}` — мгновенный отзыв ключа и сброс кэша авторизации.

## Эндпоинты `/api/ext/v1`

Передавайте заголовок `Authorization: Bearer hm_pat_<...>`.

| Метод | Путь | Скоуп | Назначение |
| --- | --- | --- | --- |
| `GET` | `/api/ext/v1/search?q=...&limit=10` | `ext:audio` | Поиск по библиотеке и подключённым каталогам (`limit` от `1` до `30`). |
| `GET` | `/api/ext/v1/resolve?ref=...` | `ext:audio` | Подготовка трека, метаданные файла (`filename`, `media_type`, `size_bytes`, `transcoded`), карточка (`version_label`, `display_title`) и ссылки (`open_url`, `service_links`). |
| `GET` / `HEAD` | `/api/ext/v1/audio?ref=...` | `ext:audio` | Скачивание готового `.mp3` / AAC `.m4a` (`<= 50 MiB`) с `Content-Disposition: attachment` и `X-HomeMusic-Transcoded: 0\|1`. |
| `GET` | `/api/ext/v1/thumb?ref=...` | `ext:audio` | Обложка в формате baseline RGB `JPEG` (`<= 320×320 px`, `<= 200 KB`), либо `404`, если обложки нет. |
| `GET` | `/api/ext/v1/track-context?ref=...&artist=...&title=...` | `ext:audio` | Единый контекст песни для AI-бота: отрывок текста (`<= 1 500` симв.), сохранённый русский перевод (`<= 1 500` симв., без платных вызовов LLM на лету), история создания `about_ru` и топ-4 аннотации Genius (на русском с откатом к тексту оригинала, если облачный перевод не настроен), сэмплы/каверы и авторы/продюсеры. |
| `GET` | `/api/ext/v1/social/squad-tastes?telegram_ids=123,456` | `ext:social` | Компактные паспорта вкуса участников чата (артисты, жанры, треки на репите, дизлайки и `summary_ru`). |
| `GET` | `/api/ext/v1/social/recommendations?telegram_ids=123,456&kind=auto&limit=5` | `ext:social` | Рекомендации для участников чата (`auto`, `daily`, `weekly`, `overlap`) без задизлайканных треков и артистов. |
| `GET` | `/api/ext/v1/social/match-track?telegram_ids=123,456&ref=...&artist=...&title=...` | `ext:social` | Оценка совместимости трека или пары `artist` + `title` с каждым участником (`-1.0..1.0`, `verdict`, `reason_ru`). |
| `GET` | `/api/ext/v1/social/recent-shares?chat_id=-100...&since_minutes=60` | `ext:social` | Последние треки и плейлисты, отправленные из HomeMusic в указанный групповой чат (автоочистка старее 7 дней, анонимные отправки без ника отправителя). |
| `POST` | `/api/ext/v1/social/send-track` | `ext:social` или `ext:audio` | Делегированная отправка карточки трека (с кнопками `В очередь`, `❤️`, `Открыть в HomeMusic` и ссылками) в групповой чат `chat_id` через общего бота HomeMusic — с чистым откатом `HTTP 200` (`bot_not_configured` / `bot_not_in_chat`), если бота в чате нет. |

## Примеры ответов

### 1. Расширенный `GET /api/ext/v1/resolve?ref=lib:42`

```json
{
  "ref": "lib:42",
  "title": "Группа крови",
  "display_title": "Группа крови (Remastered)",
  "version_label": "Remastered",
  "artist": "Кино",
  "album_title": "Группа крови",
  "duration_s": 285,
  "filename": "Кино - Группа крови.mp3",
  "media_type": "audio/mpeg",
  "size_bytes": 11420160,
  "transcoded": false,
  "audio_url": "/api/ext/v1/audio?ref=lib%3A42",
  "thumb_url": "/api/ext/v1/thumb?ref=lib%3A42",
  "open_url": "https://music.example.com/open?sp=3abc123&a=%D0%9A%D0%B8%D0%BD%D0%BE&t=%D0%93%D1%80%D1%83%D0%BF%D0%BF%D0%B0+%D0%BA%D1%80%D0%BE%D0%B2%D0%B8&v=Remastered",
  "service_links": [
    {
      "service": "spotify",
      "title": "Spotify",
      "url": "https://open.spotify.com/track/3abc123"
    },
    {
      "service": "yandex",
      "title": "Яндекс Музыка",
      "url": "https://music.yandex.ru/track/551122"
    }
  ]
}
```

### 2. Паспорта вкуса `GET /api/ext/v1/social/squad-tastes?telegram_ids=1001,1002,1003`

```json
{
  "items": [
    {
      "telegram_id": "1001",
      "hm_username": "roman",
      "telegram_name": "Роман",
      "linked": true,
      "privacy_hidden": false,
      "top_artists": ["Кино", "Deftones", "Mitski"],
      "top_genres": ["Пост-панк", "Шугейз", "Электроника"],
      "recent_obsessions": [
        {
          "ref": "lib:42",
          "artist": "Кино",
          "title": "Спокойная ночь",
          "plays_7d": 5
        }
      ],
      "disliked_artists": ["Инстасамка"],
      "disliked_refs": ["ym:999111"],
      "summary_ru": "Любит пост-панк, шугейз и электронику; часто крутит Кино, Deftones, Mitski"
    },
    {
      "telegram_id": "1002",
      "hm_username": "kawa",
      "telegram_name": "Kawa",
      "linked": true,
      "privacy_hidden": true,
      "top_artists": [],
      "top_genres": [],
      "recent_obsessions": [],
      "disliked_artists": [],
      "disliked_refs": [],
      "summary_ru": "Статистика скрыта настройками приватности"
    },
    {
      "telegram_id": "1003",
      "hm_username": null,
      "telegram_name": null,
      "linked": false,
      "privacy_hidden": false,
      "top_artists": [],
      "top_genres": [],
      "recent_obsessions": [],
      "disliked_artists": [],
      "disliked_refs": [],
      "summary_ru": "Аккаунт HomeMusic не привязан"
    }
  ]
}
```

### 3. Рекомендации для чата `GET /api/ext/v1/social/recommendations?telegram_ids=1001,1004&kind=auto&limit=2`

```json
{
  "kind": "auto",
  "items": [
    {
      "ref": "sp:4xyz987",
      "artist": "Molchat Doma",
      "title": "Судно",
      "album_title": "Этажи",
      "duration_s": 141,
      "owned": false,
      "audio_url": "/api/ext/v1/audio?ref=sp%3A4xyz987",
      "resolve_url": "/api/ext/v1/resolve?ref=sp%3A4xyz987",
      "thumb_url": "/api/ext/v1/thumb?ref=sp%3A4xyz987",
      "for_telegram_ids": ["1001", "1004"],
      "for_names": ["Роман", "Алиса"],
      "score": 0.912,
      "generator_title": "Открытия недели",
      "is_new_discovery": true
    }
  ]
}
```

### 4. Совместимость трека `GET /api/ext/v1/social/match-track?telegram_ids=1001,1004&artist=Deftones&title=Change`

```json
{
  "ref": "lib:77",
  "artist": "Deftones",
  "title": "Change",
  "matches": [
    {
      "telegram_id": "1001",
      "hm_username": "roman",
      "linked": true,
      "privacy_hidden": false,
      "affinity": 1.0,
      "verdict": "already_favorite",
      "reason_ru": "Трек уже в «Любимом»"
    },
    {
      "telegram_id": "1004",
      "hm_username": "alice",
      "linked": true,
      "privacy_hidden": false,
      "affinity": 0.84,
      "verdict": "love",
      "reason_ru": "Любит Deftones"
    }
  ]
}
```

### 5. Недавние отправки в групповой чат `GET /api/ext/v1/social/recent-shares?chat_id=-1001234567890&since_minutes=60`

```json
{
  "chat_id": "-1001234567890",
  "since_minutes": 60,
  "items": [
    {
      "shared_at": "2026-12-31T10:15:00Z",
      "chat_id": "-1001234567890",
      "sender_telegram_id": "1001",
      "sender_username": "roman",
      "ref": "lib:42",
      "artist": "Кино",
      "title": "Группа крови",
      "open_url": "https://music.example.com/open?a=%D0%9A%D0%B8%D0%BD%D0%BE&t=%D0%93%D1%80%D1%83%D0%BF%D0%BF%D0%B0+%D0%BA%D1%80%D0%BE%D0%B2%D0%B8"
    }
  ]
}
```

### 6. Единый контекст песни `GET /api/ext/v1/track-context?ref=lib:42`

```json
{
  "found": true,
  "ref": "lib:42",
  "artist": "Кино",
  "title": "Группа крови",
  "lyrics_excerpt": "Тёплое место, но улицы ждут\nОтпечатков наших ног\nЗвёздная пыль — на сапогах…",
  "translation_ru_excerpt": null,
  "about_ru": "Заглавная песня шестого студийного альбома «Кино» (1988), ставшая антивоенным манифестом Виктора Цоя.",
  "annotations": [
    {
      "fragment": "Группа крови — на рукаве",
      "body": "Нашивка с группой крови и резус-фактором на военной форме.",
      "verified": true,
      "votes": 48
    }
  ],
  "relations": [
    {
      "kind": "cover_of",
      "artist": "Metallica",
      "title": "Gruppa Krovi (Live in Moscow)"
    }
  ],
  "release_date": "1988-01-05",
  "writers": ["Виктор Цой"],
  "producers": ["Алексей Вишня"]
}
```

### 7. Делегированная отправка трека ботом `POST /api/ext/v1/social/send-track`

Принимает реальный Telegram `chat_id` (например `-1001234567890`), `ref` или поисковый запрос `q`, флаги `anonymous` (по умолчанию `true`), `with_lyrics` (`false`), `sender_telegram_id`, `reply_to_message_id` и `record_share_log` (по умолчанию `false`, чтобы отправка от внешнего бота не попадала в `/api/ext/v1/social/recent-shares`).

Если общий бот состоит в чате и файл уже в медиатеке (`queued: false`) либо поставлен на фоновую докачку в `hub-worker` (`queued: true`):

```json
{
  "ok": true,
  "sent_via_bot": true,
  "queued": false,
  "reason": null,
  "ref": "lib:42",
  "artist": "Кино",
  "title": "Группа крови"
}
```

Если общий бот не настроен (`"bot_not_configured"`) или не состоит в этом чате — например, это личная переписка с внешним ботом или чужая группа (`"bot_not_in_chat"`), возвращается `HTTP 200` для чистого отката на прямую отправку файла из `/api/ext/v1/audio`:

```json
{
  "ok": false,
  "sent_via_bot": false,
  "queued": false,
  "reason": "bot_not_in_chat",
  "ref": null,
  "artist": null,
  "title": null
}
```

## Примеры `curl`

```bash
export HM_URL="https://music.example.com"
export HM_TOKEN="hm_pat_your_token_here"

# 1. Поиск трека (ext:audio)
curl -sS -H "Authorization: Bearer $HM_TOKEN" \
  "$HM_URL/api/ext/v1/search?q=%D0%9A%D0%B8%D0%BD%D0%BE&limit=3"

# 2. Метаданные, версия и ссылки на сервисы (ext:audio)
curl -sS -H "Authorization: Bearer $HM_TOKEN" \
  "$HM_URL/api/ext/v1/resolve?ref=ym:123456"

# 3. Скачивание готового аудио и миниатюры (ext:audio)
curl -fL -H "Authorization: Bearer $HM_TOKEN" \
  "$HM_URL/api/ext/v1/audio?ref=ym:123456" -o track.m4a
curl -fL -H "Authorization: Bearer $HM_TOKEN" \
  "$HM_URL/api/ext/v1/thumb?ref=ym:123456" -o thumb.jpg

# 4. Паспорта вкуса и совместимость в групповом чате (ext:social)
curl -sS -H "Authorization: Bearer $HM_TOKEN" \
  "$HM_URL/api/ext/v1/social/squad-tastes?telegram_ids=1001,1004"
curl -sS -H "Authorization: Bearer $HM_TOKEN" \
  "$HM_URL/api/ext/v1/social/match-track?telegram_ids=1001,1004&ref=ym:123456"

# 5. Делегированная отправка карточки трека через общего бота HomeMusic (ext:audio или ext:social)
curl -sS -X POST \
  -H "Authorization: Bearer $HM_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"chat_id": -1001234567890, "ref": "lib:42", "reply_to_message_id": 731}' \
  "$HM_URL/api/ext/v1/social/send-track"
```
