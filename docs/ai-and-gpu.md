# Локальный ИИ на GPU и внешние LLM

[← Назад в README](../README.md) · [Установка](deployment.md) · [Доступ снаружи](remote-access.md) · [Интеграции и бэкапы](integrations.md) · [Клиенты](clients.md) · [Разработка](development.md)

---

HomeMusic сочетает **5 локальных аудио-нейросетей на GPU** (контейнер `embedder`, без облачных ключей и тарифов), **опциональную локальную LLM** (профиль `ollama`) и **опциональный внешний OpenAI-совместимый API** (OpenRouter / Cloudflare AI).

---

## Все модели в проекте

| Модель | Сервис | Вес (кэш) | Для чего используется |
|---|---|---|---|
| **OpenMuQ/MuQ-MuLan-large** | `embedder` (GPU) | ~2,5 ГБ (`/models/hf`) | 512-мерные аудио↔текст эмбеддинги: «Моя волна» и миксы по вкусу (Taste Model v2), zero-shot теги настроения и контекста, 2D-карта вкусов, поиск похожих треков и кросс-версий по звучанию |
| **BS-RoFormer Revive V3e** (`roformer-model-bs-roformer-vocals-revive-v3e-by-unwa`) | `embedder` (GPU, `fp16` + FlashAttention) | ~640 МБ (`/models/roformer`, SHA-256) | Отделение вокальной дорожки (~13 дБ SDR): детекция инструменталов (`vocal_ratio < 0.04`), обрезанных треков, чистый вход для ASR и точечный поиск вырезанной/запиканной цензуры |
| **Whisper large-v3-turbo** (`faster-whisper` / `CTranslate2`) | `embedder` (GPU, `fp16` batch=16) | ~1,6 ГБ (`/models/hf`) | Мультиязычное распознавание текста (~99 языков), определение языка, генерация текста для песен без лирики, проверка неверного текста (`wrong_lyrics`) |
| **Silero VAD** | `embedder` (внутри `faster-whisper`) | ~2 МБ | Отсечение инструментальных проигрышей и тишины до ASR (ускоряет работу и убирает галлюцинации) |
| **Meta MMS-300M Forced Aligner** | `embedder` (GPU, `fp16` `Wav2Vec2ForCTC`) | ~1,2 ГБ (`/models/hf`) | Фонетическое пословное выравнивание текста по вокалу (1 130 языков, ±20–50 мс): апгрейд обычных текстов в пословное караоке 60 fps, автокалибровка `offset_ms`, пересинхронизация сбитых LRC и точные границы слов для детекции аудиоцензуры |
| **Gemma 4 12B** (`gemma4:12b`, опционально) | `ollama` (GPU, профиль `ollama`) | ~7,5 ГБ (том `ollama-models`) | Литературный и фоновый перевод текстов песен всей библиотеки (`LYRICS_LLM_*`) с защитой GPU от игр и `embedder` |
| **Внешняя LLM** (по умолчанию `anthropic/claude-haiku-5.5` через OpenRouter) | `hub` (опционально) | — | Сложные решения «Наведения порядка» (кириллица, спорные ремиксы, очистка рекламы/цензуры в текстах — в пределах `TIDY_AI_USD_MONTH`), подбор миксов и перевод текстов, если не задан `LYRICS_LLM_*` |

Кроме нейросетей, `embedder` извлекает **BPM и музыкальную тональность** (алгоритм Krumhansl–Schmuckler на чистом NumPy DSP).

---

## Сервис `embedder`

Порт `8090` наружу не открыт — Хаб обращается к `http://embedder:8090` внутри сети Compose (`EMBEDDER_URL` и опционально `EMBEDDER_TOKEN`).

### Проверка NVIDIA GPU в Docker

```bash
docker run --rm --gpus all nvidia/cuda:12.8.1-base-ubuntu24.04 nvidia-smi
```

- Веса всех 5 моделей (~6 ГБ суммарно) скачиваются один раз при первом задании в постоянный том `homemusic_embedder-models`.
- `MuQ-MuLan` и вокальный стек (`BS-RoFormer` + `Whisper` + `MMS-300M`) работают **взаимоисключающе** в памяти, чтобы уверенно укладываться в `mem_limit: 12g` и видеокарты от 8–12 ГБ VRAM.
- После сборки/пересборки `embedder` обязательно выполните `docker image prune -f` (старый CUDA-образ занимает ~7–10 ГБ).

### Защита общей видеокарты (GPU Game Guard) и политика фона

Если HomeMusic стоит на домашнем ПК, на котором вы играете или работаете с 3D:
- Перед каждой задачей `embedder` опрашивает реальную загрузку видеокарты через `nvidia-smi`.
- Если сторонние приложения заняли больше `EMBEDDER_MAX_OTHER_GPU_MB` (**4 000 МБ** VRAM), загрузка GPU выше `EMBEDDER_MAX_GPU_UTIL` (**25%**) или свободно меньше `EMBEDDER_MIN_FREE_GPU_MB` (**5 000 МБ**), `embedder` мгновенно выгружает модели из VRAM и ставит фон на паузу. После закрытия игры анализ возобновляется автоматически.
- Через 5 минут простоя (`EMBEDDER_IDLE_UNLOAD_S=300`) модели также выгружаются из видеопамяти.
- В интерфейсе (**Настройки → Фоновая политика**) можно выбрать режим **`gentle_24_7`** (щадящий фон круглосуточно) или **`scheduled`** (например, только ночью `01:00–08:00`). Ручные действия пользователя (поиск, прослушивание, ручной анализ трека) политика никогда не блокирует.

### Поведение без GPU (`EMBEDDER_DEVICE`)

При значении по умолчанию `EMBEDDER_DEVICE=auto` сервис **не переключается на CPU автоматически** (на CPU модели занимают ~6 ГБ RAM и работают в ~50 раз медленнее).
- Если видеокарты NVIDIA нет — отключите `embedder` через `docker-compose.override.yml` и пустой `EMBEDDER_URL=` (см. [Установка без GPU](deployment.md#3-если-на-машине-нет-nvidia-gpu)). Хаб продолжит полноценно работать без аудио-эмбеддингов.
- Если всё же нужно принудительно считать на CPU — задайте `EMBEDDER_DEVICE=cpu` и при необходимости ограничьте потоки `EMBEDDER_CPU_THREADS=4`.

### Состояние, бенчмарк и тесты `embedder`

```bash
# Статус, очередь, скорость (songs_per_s) и VRAM
docker exec homemusic_embedder python -c \
  "import urllib.request as u; print(u.urlopen('http://localhost:8090/healthz').read().decode())"

# Замер скорости на вашей библиотеке
docker compose run --rm embedder python -m app.bench --songs 64

# Быстрые тесты (фейковая модель)
cd embedder && uv run pytest -q -n auto
```

---

## Настройка LLM (OpenRouter, Cloudflare AI, локальная Ollama)

### Вариант 1: OpenRouter (по умолчанию)

```dotenv
LLM_API_KEY=sk-or-v1-...
# Опционально (значения по умолчанию):
# LLM_BASE_URL=https://openrouter.ai/api/v1
# LLM_MODEL=anthropic/claude-haiku-5.5
# TIDY_AI_USD_MONTH=2
```

Лимит `TIDY_AI_USD_MONTH` (по умолчанию `$2` в месяц, `0` — только бесплатные правила) жёстко ограничивает расходы «Наведения порядка»; один и тот же вопрос не оплачивается повторно благодаря кэшу решений.

### Вариант 2: Cloudflare Unified Billing

```dotenv
LLM_BASE_URL=https://api.cloudflare.com/client/v4/accounts/<account_id>/ai/v1
LLM_API_KEY=<API token with Workers AI: Read>
LLM_MODEL=anthropic/claude-haiku-5.5
```

### Вариант 3: Локальная Ollama в Docker для перевода текстов (`gemma4:12b`)

Подходит для видеокарт с 10–16+ ГБ VRAM. В `.env`:

```dotenv
COMPOSE_PROFILES=ollama   # или direct,ollama / tunnel,ollama
LYRICS_LLM_BASE_URL=http://ollama:11434/v1
LYRICS_LLM_MODEL=gemma4:12b
LYRICS_LLM_TIMEOUT_S=300
LYRICS_TRANSLATE_TARGET=ru
```

Запустите контейнер и скачайте модель один раз:

```bash
docker compose up -d ollama
docker exec homemusic_ollama ollama pull gemma4:12b
```

Если нужно использовать локальную Ollama на хосте и для остальных задач Хаба (`LLM_*`), укажите `LLM_BASE_URL=http://host.docker.internal:11434/v1`, `LLM_API_KEY=ollama`, `LLM_MODEL=qwen3-vl:8b`.
