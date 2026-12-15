@echo off
chcp 65001 >nul
rem Toggle the HomeMusic stack (Navidrome, Hub, tunnel): starts it when it is off or partly down, stops it when it runs.
rem Prefers native Docker Engine inside WSL2 Ubuntu (no Docker Desktop needed); falls back to Docker Desktop if installed.
setlocal
title HomeMusic
cd /d "%~dp0"

set "USE_WSL=0"
wsl -d Ubuntu -- docker info >nul 2>&1
if not errorlevel 1 (
  set "USE_WSL=1"
  goto check_state
)
docker info >nul 2>&1
if not errorlevel 1 goto check_state
goto start_docker

:check_state
set RUNNING=0
set SERVICES=0
if "%USE_WSL%"=="1" (
  for /f "delims=" %%p in ('wsl -d Ubuntu -- wslpath -a "%CD%"') do set "WSL_DIR=%%p"
  for /f %%n in ('wsl -d Ubuntu -- bash -lc "cd '%WSL_DIR%' && docker compose ps -q --status running 2>/dev/null | wc -l"') do set RUNNING=%%n
  for /f %%n in ('wsl -d Ubuntu -- bash -lc "cd '%WSL_DIR%' && docker compose config --services 2>/dev/null | wc -l"') do set SERVICES=%%n
) else (
  for /f %%n in ('docker compose ps -q --status running 2^>nul ^| find /c /v ""') do set RUNNING=%%n
  for /f %%n in ('docker compose config --services 2^>nul ^| find /c /v ""') do set SERVICES=%%n
)
if %SERVICES% equ 0 (
  echo Не удалось прочитать docker-compose.yml и .env в "%CD%".
  goto fail
)
if %RUNNING% geq %SERVICES% goto stop
goto start


:start_docker
rem Try waking WSL2 Ubuntu Docker Engine first
wsl -d Ubuntu -- true >nul 2>&1
if not errorlevel 1 (
  start "" /b wsl.exe -d Ubuntu --exec sleep infinity
  timeout /t 3 /nobreak >nul
  wsl -d Ubuntu -- docker info >nul 2>&1
  if not errorlevel 1 (
    set "USE_WSL=1"
    goto check_state
  )
)
echo Docker Engine (WSL2) не ответил — запускаю Docker Desktop...
start "" "%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
set WAITED=0
:wait_docker
timeout /t 5 /nobreak >nul
docker info >nul 2>&1
if not errorlevel 1 goto check_state
set /a WAITED+=5
if %WAITED% geq 240 (
  echo Docker не поднялся за 4 минуты.
  goto fail
)
goto wait_docker


:start
echo Запускаю HomeMusic: Navidrome, Хаб, туннель...
if "%USE_WSL%"=="1" (
  wsl -d Ubuntu -- bash -lc "cd '%WSL_DIR%' && docker compose up -d"
) else (
  docker compose up -d
)
if errorlevel 1 goto fail
echo Жду, пока Хаб ответит...
set WAITED=0
:wait_hub
curl -fs -o nul http://localhost:8080/healthz 2>nul
if not errorlevel 1 goto started
set /a WAITED+=3
if %WAITED% geq 120 (
  echo Хаб не ответил за 2 минуты.
  goto fail
)
timeout /t 3 /nobreak >nul
goto wait_hub

:started
echo.
echo HomeMusic включён.
echo   Хаб:       http://localhost:8080
echo   Navidrome: http://localhost:4533
goto done


:stop
echo HomeMusic работает.
set ACTIVE=0
if "%USE_WSL%"=="1" (
  for /f %%n in ('wsl -d Ubuntu -- docker exec homemusic_hub python -c "from app.db import get_database_url;from sqlalchemy import create_engine;c=create_engine(get_database_url()).connect();print(c.exec_driver_sql('SELECT count(*) FROM download_items WHERE status IN '+repr(('queued','searching','downloading','tagging','importing'))).scalar_one())" 2^>nul') do set ACTIVE=%%n
) else (
  for /f %%n in ('docker exec homemusic_hub python -c "from app.db import get_database_url;from sqlalchemy import create_engine;c=create_engine(get_database_url()).connect();print(c.exec_driver_sql('SELECT count(*) FROM download_items WHERE status IN '+repr(('queued','searching','downloading','tagging','importing'))).scalar_one())" 2^>nul') do set ACTIVE=%%n
)
if not "%ACTIVE%"=="0" echo Загрузок в очереди: %ACTIVE%. Они продолжатся после включения.
choice /c YN /m "Выключить HomeMusic (у пользователей пропадёт музыка)?"
if errorlevel 2 (
  echo Отменено.
  goto done
)
echo Выключаю...
if "%USE_WSL%"=="1" (
  wsl -d Ubuntu -- bash -lc "cd '%WSL_DIR%' && docker compose stop"
) else (
  docker compose stop
)
if errorlevel 1 goto fail
echo.
echo HomeMusic выключен.
echo После перезагрузки ПК HomeMusic останется выключенным, пока его не включить этим файлом.
goto done


:fail
echo.
echo Что-то пошло не так — подробности выше.
pause
exit /b 1

:done
echo.
timeout /t 15
exit /b 0
