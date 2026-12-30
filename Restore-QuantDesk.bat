@echo off
setlocal EnableExtensions
cd /d "%~dp0"

if exist "%USERPROFILE%\QuantDesk\Restore-QuantDesk.ps1" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%USERPROFILE%\QuantDesk\Restore-QuantDesk.ps1"
    if errorlevel 1 pause
    exit /b %ERRORLEVEL%
)

echo QuantDesk is not installed yet.
echo Double-click Install-QuantDesk.bat first.
pause
exit /b 1
