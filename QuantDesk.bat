@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ===================================================
echo   QuantDesk - Docker desktop launcher
echo ===================================================
echo.

where docker >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Docker was not found on PATH.
    echo Install Docker Desktop from https://www.docker.com/products/docker-desktop/
    echo Then start Docker Desktop and run QuantDesk.bat again.
    pause
    exit /b 1
)

docker info >nul 2>&1
if errorlevel 1 (
    echo [INFO] Docker Desktop is not running. Trying to start it...
    if exist "%ProgramFiles%\Docker\Docker\Docker Desktop.exe" (
        start "" "%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
    ) else if exist "%LocalAppData%\Docker\Docker Desktop.exe" (
        start "" "%LocalAppData%\Docker\Docker Desktop.exe"
    ) else (
        echo [ERROR] Docker Desktop is installed but not running, and the
        echo         Desktop executable was not found in the usual folders.
        echo         Start Docker Desktop yourself, wait until it is idle, then retry.
        pause
        exit /b 1
    )
    echo [INFO] Waiting for Docker Engine...
    set /a _tries=0
    :wait_docker
    docker info >nul 2>&1
    if not errorlevel 1 goto docker_ready
    set /a _tries+=1
    if %_tries% GEQ 60 (
        echo [ERROR] Docker Engine did not become ready. Start Docker Desktop and retry.
        pause
        exit /b 1
    )
    timeout /t 2 /nobreak >nul
    goto wait_docker
)
:docker_ready

docker image inspect quantdesk:local >nul 2>&1
if errorlevel 1 (
    echo [INFO] First run: building the QuantDesk image...
    docker compose up -d --build
) else (
    echo [INFO] Starting QuantDesk...
    docker compose up -d
)
if errorlevel 1 (
    echo [ERROR] docker compose failed.
    pause
    exit /b 1
)

echo [INFO] Waiting for http://localhost:8501 to become healthy...
set /a _health=0
:wait_health
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 http://127.0.0.1:8501/_stcore/health; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }"
if not errorlevel 1 goto healthy
set /a _health+=1
if %_health% GEQ 60 (
    echo [ERROR] QuantDesk did not become healthy. Check: docker compose logs
    pause
    exit /b 1
)
timeout /t 2 /nobreak >nul
goto wait_health

:healthy
echo [SUCCESS] QuantDesk is ready at http://localhost:8501
start "" "http://localhost:8501"
exit /b 0
