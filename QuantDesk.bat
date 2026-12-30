@echo off
setlocal EnableExtensions
cd /d "%~dp0"

if exist "%USERPROFILE%\QuantDesk\Start-QuantDesk.ps1" (
    powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "%USERPROFILE%\QuantDesk\Start-QuantDesk.ps1"
    exit /b %ERRORLEVEL%
)

echo QuantDesk is not installed yet.
echo Double-click Install-QuantDesk.bat first.
pause
exit /b 1
