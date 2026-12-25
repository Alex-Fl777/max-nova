@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0\.."
title MaxNova — Установка на Яндекс Станцию Макс

echo.
echo ========================================================================
echo   MaxNova — Установщик для рутованной Яндекс Станции Макс
echo   Не перезаписывает системные разделы! Всегда делает .bak резерв.
echo ========================================================================
echo.
echo   Выберите способ подключения к колонке:
echo     [1] По Wi-Fi через root SSH (порт 2222)  — рекомендуется
echo     [2] По Wi-Fi через root ADB (порт 5555)
echo     [3] По USB через root ADB
echo     [4] Выход
echo.
set "CHOICE="
set /p "CHOICE=Введите номер [1-4] (Enter = 1): "
if "%CHOICE%"=="" set "CHOICE=1"
if "%CHOICE%"=="4" exit /b 0

set "TRANSPORT=ssh"
set "PORT=2222"
if "%CHOICE%"=="2" (
    set "TRANSPORT=adb"
    set "PORT=5555"
)
if "%CHOICE%"=="3" (
    set "TRANSPORT=adb"
    set "PORT="
)

set "STATION_IP="
if "%CHOICE%"=="3" (
    echo [*] Поиск подключенного ADB-устройства...
    for /f "skip=1 tokens=1,2" %%a in ('adb devices') do (
        if "%%b"=="device" if "!STATION_IP!"=="" set "STATION_IP=%%a"
    )
    if "!STATION_IP!"=="" (
        echo [!] ADB-устройство не найдено. Проверьте кабель и драйверы.
        pause
        exit /b 1
    )
    echo [+] Найдено устройство: !STATION_IP!
) else (
    set /p "STATION_IP=Введите IP-адрес Станции Макс (например 192.168.1.50): "
    if "!STATION_IP!"=="" (
        echo [!] IP не указан.
        pause
        exit /b 1
    )
)

set "FROM_DIR="
if exist "dist\pulsar-max-stripped" set "FROM_DIR=--from-dir dist"

where bash >nul 2>&1
if %ERRORLEVEL%==0 (
    bash scripts/install_maxnova.sh --ip "%STATION_IP%" --transport "%TRANSPORT%" %FROM_DIR%
    goto END
)

where wsl >nul 2>&1
if %ERRORLEVEL%==0 (
    wsl bash scripts/install_maxnova.sh --ip "%STATION_IP%" --transport "%TRANSPORT%" %FROM_DIR%
    goto END
)

echo.
echo [!] Не найден bash (Git Bash или WSL). Установите Git for Windows и повторите.
echo     https://git-scm.com/download/win
pause
exit /b 1

:END
echo.
if errorlevel 1 (
    echo [ОШИБКА] Установка завершилась с ошибкой. Проверьте вывод выше.
) else (
    echo [ГОТОВО] Установка завершена успешно!
)
pause
