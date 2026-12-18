# Клиенты: PWA, Android APK, Windows Tray Monitor и Subsonic

[← Назад в README](../README.md) · [Установка](deployment.md) · [Доступ снаружи](remote-access.md) · [ИИ и GPU](ai-and-gpu.md) · [Интеграции и бэкапы](integrations.md) · [Разработка](development.md)

---

## 1. Веб-приложение и PWA (десктоп, iOS, Android)

HomeMusic работает прямо в браузере и устанавливается как полноценное приложение:
- **Android (Chrome):** откройте адрес Хаба → меню → **«Установить приложение»**. Появится иконка на рабочем столе и пункт HomeMusic в системном меню «Поделиться» (аудиофайл → загрузка в библиотеку, ссылка/текст → поиск).
- **iOS / iPadOS (Safari):** кнопка **«Поделиться» → «На экран «Домой»»**. Офлайн-треки хранятся в OPFS (`Origin Private File System`) через Web Worker, с настраиваемым лимитом ГБ.
- **Десктоп (Chrome / Edge):** установка как отдельное окно с бесшовным чисто-чёрным Spotify-интерфейсом, горячими клавишами, 10-полосным эквалайзером и Chromecast.

---

## 2. Нативное Android-приложение (`HomeMusic.apk`)

В папке `android/` лежит лёгкое **нативное Kotlin-приложение** (`ru.homemusic.app`), которое оборачивает веб-интерфейс Хаба нативным системным слоем воспроизведения — **без Capacitor и без тяжёлого фреймворка**:

- **`MediaSessionCompat` + `ForegroundService` + `WakeLock`:** надёжная работа в фоне, управление с экрана блокировки и Bluetooth-гарнитуры, **кнопка «Лайк / ❤️» прямо в шторке уведомлений**, автопауза при отключении наушников (`ACTION_AUDIO_BECOMING_NOISY`).
- **Выживает при смахивании (`PlaybackHost.kt`):** музыка продолжает играть, даже если смахнуть приложение из списка недавних задач.
- **Android App Links (`/.well-known/assetlinks.json`):** ссылки на треки, альбомы и плейлисты вашего сервера открываются сразу в приложении.
- **Системный Share Target:** поделитесь ссылкой из Spotify, Яндекс Музыки или YouTube → HomeMusic сразу откроет и найдёт трек.
- **Автообновление APK прямо в приложении:** при выходе новой версии появляется экран со списком изменений (`AndroidUpdateSheet`) и установкой подписанного APK в один тап.

### Сборка и публикация APK (Android Studio и JDK НЕ нужны)

Сборка полностью контейнеризована в Docker (`android/Dockerfile.build` + `scripts/build-android.ps1`):

```powershell
.\scripts\build-android.ps1 -ServerUrl "https://music.example.com"
```

Скрипт сам:
1. Соберёт Docker-образ `homemusic-android-builder:local` (кэшируется после первого раза).
2. При первом запуске сгенерирует постоянный ключ подписи в `data/android/release.jks` (в git не попадает) и извлечёт SHA-256 отпечаток сертификата для Android App Links.
3. Скомпилирует подписанный `data/android/HomeMusic.apk` с версией из `VERSION`.
4. Скопирует `HomeMusic.apk`, `meta.json` и `sha256.txt` внутрь запущенного контейнера `homemusic_hub:/data/android/`.

После этого APK сразу доступен пользователям по адресу `https://music.example.com/api/android/apk` и в разделе **Меню → Приложение Android**.

---

## 3. Монитор в трее Windows и Discord RPC (`monitor/`)

Лёгкое нативное Windows-приложение на **Tauri v2** (Rust + WebView2, один `.exe` ~8 МБ) для контроля сервера в WSL2 Docker Engine без Docker Desktop и без открытых консолей.

- **Статус в трее:** иконка винила меняет цвет (зелёный / жёлтый / красный / серый) и показывает сводку при наведении.
- **Zero-wake WSL2:** проверяет `wsl --list --running`, не будя спящий WSL2; в фоне опрашивает раз в 12 с, при открытом окне — live раз в 2 с через один фоновый helper.
- **Телеметрия:** статус, CPU% и RAM каждого сервиса, память WSL2 (`vmmem` + кнопка `drop_caches`), загрузка/VRAM/температура NVIDIA GPU, свободное место `MUSIC_ROOT`, скорость сети стека, статус Хаба/Navidrome, очередь загрузок и политика фона (`/api/system/tray-summary`).
- **Встроенный Discord Rich Presence (`monitor/src-tauri/src/discord_rpc.rs`):** нативный zero-dependency Rust-клиент локального именованного канала Discord (`\\?\pipe\discord-ipc-0..9`). Включается тумблером в настройках монитора и отображает в вашем профиле Discord статус **«Слушает: Трек · Артист · Альбом»** с живым прогрессом времени.
- **Управление и алерты:** старт/стоп всего стека (с предупреждением об активных загрузках), рестарт отдельного контейнера, логи в Windows Terminal, запуск `scripts/update-server.ps1`, автозапуск с Windows и Windows Toast-уведомления при сбоях или нехватке места на диске.

### Сборка из исходников (нужны Rust `cargo` и Node.js)

```powershell
cd monitor
npm install
npx tauri build --no-bundle
```

Готовый файл: `monitor\src-tauri\target\release\homemusic-monitor.exe`.

---

## 4. Публичный виджет «Сейчас играет» (JSON + SVG)

В **Меню → Настройки** пользователь может включить опциональный публичный токен статуса:
- JSON-эндпоинт (CORS `*`): `GET /api/status/<token>`
- Готовый SVG-баннер с встроенной обложкой для GitHub README, сайта или OBS: `GET /api/status/<token>/banner.svg` (поддерживает светлую/тёмную тему и компактный режим; на паузе показывает последний прослушанный трек).

---

## 5. Сторонние OpenSubsonic / Subsonic-плееры

HomeMusic совместим с любыми Subsonic-клиентами — например, [Tempus](https://github.com/eddyizm/tempus/releases) (Android), [Feishin](https://github.com/jeffvli/feishin) (десктоп), Symfonium, Amperfy:
- В режиме `direct` указывайте адрес **самого Хаба** (`https://music.example.com`) — Хаб обрабатывает `/rest/*`, защищает вход от перебора паролей и расширяет поиск, позволяя стримить и автоматически докачивать треки из внешних каталогов, которых ещё нет на диске.
- В локальной сети или в режиме `tunnel` можно подключаться как к Хабу (`:8080` / `:8445`), так и напрямую к Navidrome (`:4533` / `:8444`).
- Все лайки (`♥`) и плейлисты двусторонне синхронизируются с Navidrome с приоритетом Хаба, но без потери изменений из сторонних приложений.
