# Внешний API и ключи доступа (`hm_pat_...`)

HomeMusic предоставляет официальный read-only API `/api/ext/v1/*` для Telegram-ботов и внешних приложений. Доступ выдаётся по персональным ключам доступа (`Personal Access Tokens`, префикс `hm_pat_`), которые создаются и отзываются в браузере в разделе **«Настройки → Безопасность»**.

## Ключевые гарантии

- **Минимальные права (`ext:audio`):** ключ хранится в PostgreSQL только в виде SHA-256 хеша. Он работает на `/api/ext/v1/*` и безопасном чтении (`GET`/`HEAD`) `/api/search/*`, `/api/listen`, `/api/listen/stream`, но получает `403` на любые изменяющие запросы (`POST`/`PUT`/`PATCH`/`DELETE`) и на разделы `/api/auth/*`, `/api/admin/*`, `/api/telegram/*`, `/api/backup/*`.
- **Ноль побочных эффектов:** запросы с `Authorization: Bearer hm_pat_...` (а также явный параметр `?side_effects=0` на `/api/listen` и `/api/listen/stream`) не создают записи `PlayEvent`, не создают постоянные строки `Track` для внешних каталожных ссылок (`ym:...`, `sp:...`, `dz:...`, `hm:...`), не вызывают `activity.note()` (не тормозят `hub-worker`) и не обновляют `User.last_seen_at`.
- **Готовность к Telegram Bot API:** `/api/ext/v1/audio` всегда отдаёт `.mp3` или AAC `.m4a` размером до `50 MiB` (исходники `.opus`, `.ogg`, `.webm`, `.flac` и файлы свыше лимита автоматически перекодируются в AAC `.m4a`), а `/api/ext/v1/thumb` возвращает baseline RGB `JPEG` не больше `320×320 px` и `200 KB`.
- **Раздача без буферизации в Python:** за Caddy аудиофайл передаётся через `X-Accel-Redirect` (с заголовками `Content-Disposition`, `Content-Length`, `Accept-Ranges`, `X-HomeMusic-Transcoded`).

## Управление ключами доступа (только браузерная сессия)

Запросы к `/api/auth/tokens` с `Authorization: Bearer hm_pat_...` всегда отклоняются с `403`.

- `GET /api/auth/tokens` — список активных ключей (без секрета).
- `POST /api/auth/tokens` — выпуск нового ключа (`name`, опционально `expires_in_days` от `1` до `3650`, `scopes: ["ext:audio"]`). Поле `token` возвращается **один раз**. Максимум `25` активных ключей на аккаунт.
- `DELETE /api/auth/tokens/{token_id}` — мгновенный отзыв ключа и сброс кэша авторизации.

## Эндпоинты `/api/ext/v1`

Передавайте заголовок `Authorization: Bearer hm_pat_<...>`.

| Метод | Путь | Назначение |
| --- | --- | --- |
| `GET` | `/api/ext/v1/search?q=...&limit=10` | Поиск по библиотеке и подключённым каталогам (`limit` от `1` до `30`). |
| `GET` | `/api/ext/v1/resolve?ref=...` | Подготовка трека (`lib:42`, `42`, `nd:...`, `ym:...`, `sp:...`, `dz:...`, `hm:...`, `hitmoz:...`) и метаданные файла (`filename`, `media_type`, `size_bytes`, `transcoded`, `audio_url`, `thumb_url`). |
| `GET` / `HEAD` | `/api/ext/v1/audio?ref=...` | Скачивание готового `.mp3` / AAC `.m4a` (`<= 50 MiB`) с `Content-Disposition: attachment` и `X-HomeMusic-Transcoded: 0\|1`. |
| `GET` | `/api/ext/v1/thumb?ref=...` | Обложка в формате baseline RGB `JPEG` (`<= 320×320 px`, `<= 200 KB`), либо `404`, если обложки нет. |

## Примеры `curl`

```bash
export HM_URL="https://music.example.com"
export HM_TOKEN="hm_pat_your_token_here"

# 1. Поиск трека
curl -sS -H "Authorization: Bearer $HM_TOKEN" \
  "$HM_URL/api/ext/v1/search?q=%D0%9A%D0%B8%D0%BD%D0%BE&limit=3"

# 2. Метаданные и проверка размера/формата
curl -sS -H "Authorization: Bearer $HM_TOKEN" \
  "$HM_URL/api/ext/v1/resolve?ref=ym:123456"

# 3. Скачивание готового аудио и миниатюры
curl -fL -H "Authorization: Bearer $HM_TOKEN" \
  "$HM_URL/api/ext/v1/audio?ref=ym:123456" -o track.m4a
curl -fL -H "Authorization: Bearer $HM_TOKEN" \
  "$HM_URL/api/ext/v1/thumb?ref=ym:123456" -o thumb.jpg

# 4. Безопасное чтение существующего стрима без побочных эффектов
curl -sS -H "Authorization: Bearer $HM_TOKEN" \
  "$HM_URL/api/listen/stream?ref=ym:123456&side_effects=0" -o stream.mp3
```

## Пример на Python (`httpx` + `aiogram`)

```python
import httpx
from aiogram.types import BufferedInputFile

async def send_homemusic_track(bot, chat_id: int, base_url: str, token: str, query: str) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=120) as client:
        found = (await client.get("/api/ext/v1/search", params={"q": query, "limit": 1})).json()
        ref = found["items"][0]["ref"]
        meta = (await client.get("/api/ext/v1/resolve", params={"ref": ref})).json()
        audio_bytes = (await client.get(meta["audio_url"])).content
        thumb_resp = await client.get(meta["thumb_url"])
        thumb = (
            BufferedInputFile(thumb_resp.content, filename="thumb.jpg")
            if thumb_resp.status_code == 200
            else None
        )
    await bot.send_audio(
        chat_id=chat_id,
        audio=BufferedInputFile(audio_bytes, filename=meta["filename"]),
        thumbnail=thumb,
        title=meta["title"],
        performer=meta["artist"],
        duration=meta["duration_s"],
    )
```
