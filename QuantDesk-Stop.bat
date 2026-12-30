@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ===================================================
echo   QuantDesk - Stop containers ^(keeps user data^)
echo ===================================================
echo.

docker compose stop
if errorlevel 1 (
    echo [ERROR] Could not stop QuantDesk. Is Docker Desktop running?
    pause
    exit /b 1
)

echo [SUCCESS] QuantDesk stopped. The userdata volume was not removed.
pause
exit /b 0
