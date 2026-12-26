# Клиенты: Android, iPhone, Windows Desktop, Web, Tray Monitor и Subsonic

[← Назад в README](../README.md) · [Установка](deployment.md) · [Доступ снаружи](remote-access.md) · [ИИ и GPU](ai-and-gpu.md) · [Интеграции и бэкапы](integrations.md) · [Разработка](development.md)

---

## Быстрая загрузка готовых приложений

Все три официальных приложения публикуются в [**GitHub Releases**](https://github.com/alenkimov/HomeMusic-public/releases/latest) и также могут раздаваться напрямую вашим сервером HomeMusic:

- **Android:** [`HomeMusic.apk`](https://github.com/alenkimov/HomeMusic-public/releases/latest/download/HomeMusic.apk) (или `https://<ваш-домен>/api/android/apk`)
- **iPhone / iPad:** [`HomeMusic.ipa`](https://github.com/alenkimov/HomeMusic-public/releases/latest/download/HomeMusic.ipa) (или `https://<ваш-домен>/api/ios/HomeMusic.ipa`)
- **Windows 10 / 11 (установщик):** [`HomeMusic-Setup.exe`](https://github.com/alenkimov/HomeMusic-public/releases/latest/download/HomeMusic-Setup.exe) (или `https://<ваш-домен>/api/windows/HomeMusic-Setup.exe`)
- **Windows 10 / 11 (портативный):** [`HomeMusic-Portable.exe`](https://github.com/alenkimov/HomeMusic-public/releases/latest/download/HomeMusic-Portable.exe) (или `https://<ваш-домен>/api/windows/HomeMusic-Portable.exe`)

> **Разделение браузера и приложений:** как в Spotify, веб-версия в браузере работает как лёгкий потоковый плеер без хранения гигабайтов аудиокэша в профиле браузера, а скачивание плейлистов, «Любимого», кэш прослушанного (до 100 ГБ) и «Офлайн-волна» доступны во всех трёх нативных приложениях (**Android, iPhone и Windows**).

---

## 1. Нативное приложение для Windows (`windows/`, `HomeMusic-Setup.exe`)

В папке `windows/` находится лёгкий десктопный плеер на **Rust + Tauri v2 + WebView2** (`ru.homemusic.desktop`, ~5 МБ — без 180-мегабайтного Electron):

- **Полный офлайн и кэш до 100 ГБ на диске ПК:** выделенный профиль WebView2 запускается с `--unlimited-storage` и отключённым фоновым троттлингом таймеров, поэтому скачивание тысячных плейлистов, «Любимого», «Офлайн-волны» и плавные переходы работают на полной скорости даже в свёрнутом состоянии.
- **Системный трей и работа в фоне:** закрытие окна на `×` аккуратно прячет плеер в системный трей Windows без прерывания музыки (переключается галочкой «Сворачивать в трей при закрытии»); правый клик по иконке в трее позволяет ставить на паузу, листать треки и добавлять текущий трек в «Любимое».
- **Мультимедийные клавиши и звук:** интеграция с системной панелью мультимедиа Windows 10/11 (SMTC с обложкой альбома и аппаратными кнопками клавиатуры/гарнитуры), 10-полосный эквалайзер, выравнивание громкости `-14 LUFS`, DJ-микс плейлистов и вход без пароля через **Windows Hello (`Passkey`)**.
- **Встроенный Discord Rich Presence:** нативный zero-dependency Rust IPC-клиент (`\\?\pipe\discord-ipc-0..9`) транслирует текущий трек, исполнителя, альбом и таймкод в профиль Discord (управляется прямо из меню трея).
- **Кнопки управления в превью панели задач Windows (`ITaskbarList3`) и автообновление:** при наведении на иконку в панели задач доступны 4 кнопки плеера (`⊕ / ✓`, `|◀`, `▶ / ||`, `▶|`), а новые версии клиента скачиваются в фоне с проверкой `SHA-256`, показывают список изменений («Что нового») и обновляют приложение без прерывания играющего трека.
- **Любой сервер HomeMusic:** адрес сервера переключается в **Меню → Настройки → Это устройство → Адрес сервера**, из меню иконки в трее или сочетанием `Ctrl+Shift+S`.

### Сборка Windows-приложения из исходников

```powershell
.\scripts\build-windows.ps1 -ServerUrl "https://music.example.com"
```

Скрипт собирает `data/windows/HomeMusic-Setup.exe` (установщик NSIS на русском и английском с ярлыками в меню «Пуск») и `data/windows/HomeMusic-Portable.exe` (один исполняемый файл без установки), после чего Хаб автоматически отдаёт их через `/api/windows/HomeMusic-Setup.exe` и в разделе **Меню → Настройки → Это устройство**.

---

## 2. Нативное приложение для iPhone и iPad (`ios/`, `HomeMusic.ipa`)

В папке `ios/` находится нативное **Swift-приложение** (`ru.homemusic.app`):

- **Двухдековый нативный движок `AVPlayer` (`NativeAudioEngine.swift`):** обходит аппаратный запрет Safari на управление громкостью, открывая на iPhone настоящий кроссфейд, режим DJ-микса плейлистов по BPM и кругу Камелота, выравнивание громкости `-14 LUFS` и бесшовное переключение треков при заблокированном экране.
- **Экран блокировки, Dynamic Island и наушники:** системный `MPNowPlayingInfoCenter` и `MPRemoteCommandCenter` с перемоткой ползунком и двойным/тройным нажатием на AirPods / Bluetooth-гарнитуре.
- **Полное офлайн-хранилище в файловой системе APFS (`NativeOfflineStore.swift`):** аудиофайлы и обложки качаются напрямую через `URLSession` на диск iPhone (`Application Support/HomeMusicOffline/`, `hmfile://`) без 15%-ного браузерного потолка WebKit.
- **Вход с Face ID / Связкой ключей iCloud (`ASWebAuthenticationSession`):** вход по Passkey и автосохранение сессии в системном `Keychain` iOS.
- **Установка на iPhone:** подпишите и установите `HomeMusic.ipa` через **GBox**, **iosBoom**, **Feather**, **SideStore** или **AltStore** со своим сертификатом; адрес сервера при необходимости меняется в **Меню → Настройки → Это устройство → Адрес сервера**.

### Сборка `HomeMusic.ipa` на Windows в Docker (Mac НЕ нужен)

Сборка полностью автоматизирована через Swift Cross-Compilation + `xtool` внутри Docker (`ios/Dockerfile.build` + `scripts/build-ios.ps1`):

```powershell
# Первый запуск один раз извлекает и кэширует iOS SDK из архива Xcode*.xip в Docker-том;
# все последующие сборки занимают ~12 секунд:
.\scripts\build-ios.ps1 -ServerUrl "https://music.example.com"
```

Готовый файл `data/ios/HomeMusic.ipa` сразу становится доступен по адресу `https://music.example.com/api/ios/HomeMusic.ipa`.

---

## 3. Нативное приложение для Android (`android/`, `HomeMusic.apk`)

В папке `android/` лежит лёгкое **нативное Kotlin-приложение** (`ru.homemusic.app`) — без Capacitor и тяжёлых фреймворков:

- **`MediaSessionCompat` + `ForegroundService` + `WakeLock`:** надёжная работа в фоне, управление с экрана блокировки и Bluetooth-гарнитуры, **кнопка «Лайк / ❤️» прямо в шторке уведомлений**, автопауза при отключении наушников (`ACTION_AUDIO_BECOMING_NOISY`).
- **Выживает при смахивании (`PlaybackHost.kt`):** музыка продолжает играть, даже если смахнуть приложение из списка недавних задач.
- **Android App Links (`/.well-known/assetlinks.json`) и Share Target:** ссылки на треки, альбомы и плейлисты открываются сразу в приложении, а отправка ссылки из Spotify, Яндекс Музыки или YouTube через системное меню «Поделиться» мгновенно находит трек в HomeMusic.
- **Автообновление APK прямо в приложении:** при выходе новой версии открывается экран со списком изменений (`AndroidUpdateSheet`) и установкой подписанного APK в один тап.

### Сборка `HomeMusic.apk` в Docker (Android Studio и JDK НЕ нужны)

```powershell
.\scripts\build-android.ps1 -ServerUrl "https://music.example.com"
```

Скрипт генерирует постоянный ключ подписи `data/android/release.jks` (не попадает в git), извлекает SHA-256 отпечаток для App Links, компилирует `data/android/HomeMusic.apk` и публикует его на `/api/android/apk`.

---

## 4. Веб-плеер в браузере

HomeMusic открывается в любом современном браузере по адресу вашего Хаба: полноэкранный интерфейс на ПК и мобильных, горячие клавиши, пословное караоке 60 fps, 10-полосный эквалайзер, Chromecast, совместные комнаты Group Jam и передача воспроизведения между устройствами (`Device Connect`).

---

## 5. Монитор сервера в трее Windows (`monitor/`)

Отдельное административное приложение на **Tauri v2** (`monitor/`, ~8 МБ) для владельца домашнего сервера на Windows с WSL2 Docker Engine:

- **Zero-wake WSL2 и статус в трее:** проверяет `wsl --list --running`, не будя спящую виртуалку; цвет винила показывает здоровье стека.
- **Телеметрия и управление:** CPU/RAM контейнеров, память `vmmem` + сброс `drop_caches`, загрузка/VRAM/температура NVIDIA GPU, свободное место `MUSIC_ROOT`, логи и обновление сервера в 1 клик.

```powershell
cd monitor
npm install
npx tauri build --no-bundle
```

---

## 6. Публичный виджет «Сейчас играет» и OpenSubsonic-клиенты

- **Виджет «Сейчас играет» (Меню → Настройки):** JSON (`GET /api/status/<token>`) и живой SVG-баннер с обложкой для GitHub README / OBS (`GET /api/status/<token>/banner.svg`).
- **OpenSubsonic `/rest`:** совместимость со сторонними плеерами ([Tempus](https://github.com/eddyizm/tempus/releases), [Feishin](https://github.com/jeffvli/feishin), Symfonium, Amperfy) с двусторонней синхронизацией лайков и плейлистов и автодокачкой треков из внешних каталогов.
