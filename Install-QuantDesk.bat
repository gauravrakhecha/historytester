@echo off
setlocal EnableExtensions
cd /d "%~dp0"
echo ===================================================
echo   QuantDesk setup
echo ===================================================
echo.
echo Follow the numbered steps in this window.
echo Keep this window open until it says Done.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\Install-QuantDesk.ps1"
if errorlevel 1 (
    echo.
    echo Setup did not finish. Read the message above.
    echo A log file is saved in:
    echo   %USERPROFILE%\QuantDesk\logs
    pause
    exit /b 1
)
exit /b 0
