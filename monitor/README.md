# HomeMusic Monitor

Лёгкий Windows-монитор для HomeMusic в трее (Tauri v2: Rust + WebView2).

<p align="center">
  <img src="preview.png" alt="HomeMusic Monitor" width="380" />
</p>

## Возможности
- Иконка в трее с цветом статуса (зелёный / жёлтый / красный / серый) и всплывающая панель в стиле HomeMusic.
- **Zero-wake WSL2**: не будит выключенный WSL2; в фоне опрашивает статус раз в 12 с, при открытом окне — live раз в 2 с через один persistent helper.
- Метрики: статус и CPU/RAM/сеть контейнеров стека `homemusic`, WSL2 RAM (`vmmem` + `drop_caches`), NVIDIA GPU/VRAM, свободное место на диске `MUSIC_ROOT`, статус Хаба/Navidrome, очередь загрузок и фоновая политика (`/api/system/tray-summary`).
- Управление: включить/выключить стек, рестарт/стоп/старт отдельного сервиса, живые логи в Windows Terminal, запуск `scripts/update-server.ps1`, автозапуск с Windows.
- Критические Windows Toast-уведомления (падение/unhealthy сервиса, мало места на диске).

## Сборка
```powershell
cd monitor
npm install
npx tauri build --no-bundle
```
Готовый бинарник: `monitor/src-tauri/target/release/homemusic-monitor.exe` (можно запускать оттуда или перенести в корень `HomeMusic`).
