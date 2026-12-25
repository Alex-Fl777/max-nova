@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0\.."
title MaxNova — Откат из резервной копии (.bak)

echo.
echo ========================================================================
echo   MaxNova — Восстановление предыдущих файлов из .bak на Станции Макс
echo ========================================================================
echo.
set /p "TRANSPORT=Транспорт [ssh/adb] (Enter = ssh): "
if "%TRANSPORT%"=="" set "TRANSPORT=ssh"
set /p "STATION_IP=IP-адрес Станции Макс (или серийник ADB): "
if "%STATION_IP%"=="" (
    echo [!] IP не указан.
    pause
    exit /b 1
)

where bash >nul 2>&1
if %ERRORLEVEL%==0 (
    bash scripts/rollback_maxnova.sh --ip "%STATION_IP%" --transport "%TRANSPORT%"
) else (
    wsl bash scripts/rollback_maxnova.sh --ip "%STATION_IP%" --transport "%TRANSPORT%"
)
pause
