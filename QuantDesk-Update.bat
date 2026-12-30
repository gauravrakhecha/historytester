@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ===================================================
echo   QuantDesk - Rebuild image and keep user data
echo ===================================================
echo.

docker info >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Docker Desktop is not running. Start it, then run QuantDesk.bat.
    pause
    exit /b 1
)

echo [INFO] Rebuilding the image. The quantdesk-userdata volume is not deleted.
docker compose up -d --build
if errorlevel 1 (
    echo [ERROR] Rebuild failed.
    pause
    exit /b 1
)

echo [SUCCESS] QuantDesk was updated. Data, strategies, and settings were kept.
echo Open http://localhost:8501
pause
exit /b 0
