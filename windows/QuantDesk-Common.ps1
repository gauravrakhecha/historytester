# Shared helpers for the beginner QuantDesk Windows launchers.
# All user-facing text is plain English. Logs go to %USERPROFILE%\QuantDesk\logs.

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Get-QuantDeskHome {
    return (Join-Path $env:USERPROFILE "QuantDesk")
}

function Get-QuantDeskDataDir {
    return (Join-Path (Get-QuantDeskHome) "data")
}

function Get-QuantDeskLogDir {
    return (Join-Path (Get-QuantDeskHome) "logs")
}

function Get-QuantDeskLogFile {
    $dir = Get-QuantDeskLogDir
    if (-not (Test-Path $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    $stamp = Get-Date -Format "yyyyMMdd"
    return (Join-Path $dir "quantdesk-$stamp.log")
}

function Write-QuantDeskLog {
    param([string]$Message)
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    try {
        Add-Content -Path (Get-QuantDeskLogFile) -Value $line -Encoding UTF8
    } catch {
        # Logging must never hide the original problem.
    }
}

function Show-QuantDeskMessage {
    param(
        [string]$Text,
        [string]$Title = "QuantDesk"
    )
    try {
        Add-Type -AssemblyName System.Windows.Forms | Out-Null
        [System.Windows.Forms.MessageBox]::Show($Text, $Title) | Out-Null
    } catch {
        Write-Host $Text
    }
}

function Stop-QuantDeskWithHelp {
    param(
        [string]$Problem,
        [string]$WhatToDo
    )
    Write-QuantDeskLog "ERROR: $Problem"
    Write-QuantDeskLog "WHAT TO DO: $WhatToDo"
    $log = Get-QuantDeskLogFile
    $text = @"
$Problem

What to do:
$WhatToDo

A log file was saved here:
$log
"@
    Write-Host ""
    Write-Host $text
    Show-QuantDeskMessage -Text $text
    exit 1
}

function Get-QuantDeskComposeEnvPath {
    return (Join-Path (Get-QuantDeskHome) "compose.env")
}

function Read-QuantDeskComposeEnv {
    $path = Get-QuantDeskComposeEnvPath
    $map = @{
        QUANTDESK_PORT = "8501"
        QUANTDESK_HOST_DATA = ((Get-QuantDeskDataDir) -replace "\\", "/")
        QUANTDESK_IMAGE = "ghcr.io/gauravrakhecha/quantdesk:latest"
    }
    if (Test-Path $path) {
        Get-Content $path | ForEach-Object {
            if ($_ -match "^\s*#" -or $_ -notmatch "=") { return }
            $k, $v = $_.Split("=", 2)
            $map[$k.Trim()] = $v.Trim()
        }
    }
    return $map
}

function Write-QuantDeskComposeEnv {
    param([hashtable]$Map)
    $homeDir = Get-QuantDeskHome
    if (-not (Test-Path $homeDir)) {
        New-Item -ItemType Directory -Path $homeDir -Force | Out-Null
    }
    $lines = @(
        "# QuantDesk settings for this computer. Safe to keep. Do not put passwords here.",
        "QUANTDESK_PORT=$($Map.QUANTDESK_PORT)",
        "QUANTDESK_HOST_DATA=$($Map.QUANTDESK_HOST_DATA)",
        "QUANTDESK_IMAGE=$($Map.QUANTDESK_IMAGE)"
    )
    Set-Content -Path (Get-QuantDeskComposeEnvPath) -Value $lines -Encoding ASCII
}

function Test-QuantDeskPortFree {
    param([int]$Port)
    try {
        $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
        $listener.Start()
        $listener.Stop()
        return $true
    } catch {
        return $false
    }
}

function Test-QuantDeskOwnPort {
    param([int]$Port)
    try {
        $req = [System.Net.WebRequest]::Create("http://127.0.0.1:$Port/_stcore/health")
        $req.Timeout = 2000
        $resp = $req.GetResponse()
        $ok = ([int]$resp.StatusCode -eq 200)
        $resp.Close()
        return $ok
    } catch {
        return $false
    }
}

function Select-QuantDeskPort {
    $cfg = Read-QuantDeskComposeEnv
    $preferred = 8501
    [void][int]::TryParse($cfg.QUANTDESK_PORT, [ref]$preferred)
    if ((Test-QuantDeskOwnPort -Port $preferred) -or (Test-QuantDeskPortFree -Port $preferred)) {
        return $preferred
    }
    foreach ($port in 8502..8599) {
        if ((Test-QuantDeskOwnPort -Port $port) -or (Test-QuantDeskPortFree -Port $port)) {
            Write-QuantDeskLog "Port $preferred is busy. Using $port instead."
            return $port
        }
    }
    Stop-QuantDeskWithHelp -Problem "QuantDesk could not find a free door (port) between 8501 and 8599." -WhatToDo "Close other programs that might be using those ports, restart the computer, then open QuantDesk again."
}

function Get-QuantDeskUrl {
    $cfg = Read-QuantDeskComposeEnv
    return "http://localhost:$($cfg.QUANTDESK_PORT)"
}

function Test-DockerReady {
    try {
        & docker info 1>$null 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Start-DockerDesktopApp {
    $candidates = @(
        (Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"),
        (Join-Path $env:LocalAppData "Docker\Docker Desktop.exe")
    )
    foreach ($exe in $candidates) {
        if (Test-Path $exe) {
            Write-QuantDeskLog "Starting Docker Desktop from $exe"
            Start-Process -FilePath $exe | Out-Null
            return $true
        }
    }
    return $false
}

function Wait-DockerReady {
    param([int]$Minutes = 8)
    $deadline = (Get-Date).AddMinutes($Minutes)
    $n = 0
    while ((Get-Date) -lt $deadline) {
        if (Test-DockerReady) { return $true }
        $n++
        if ($n -eq 1 -or ($n % 6) -eq 0) {
            Write-Host "Still waiting for Docker to finish starting. This can take a few minutes the first time..."
        }
        Start-Sleep -Seconds 5
    }
    return $false
}

function Assert-DockerReady {
    if (Test-DockerReady) { return }
    Write-Host "Docker is installed but not running yet. Starting it now..."
    Write-QuantDeskLog "Docker engine is not ready; trying to start Docker Desktop."
    if (-not (Start-DockerDesktopApp)) {
        Stop-QuantDeskWithHelp -Problem "Docker Desktop is installed but QuantDesk could not find the Docker Desktop program." -WhatToDo "Open the Start menu, search for Docker Desktop, open it, wait until it says it is running, then open QuantDesk again."
    }
    if (-not (Wait-DockerReady -Minutes 8)) {
        Stop-QuantDeskWithHelp -Problem "Docker did not finish starting." -WhatToDo "Open Docker Desktop yourself, wait until it is idle, then open QuantDesk again. If Docker asks you to restart Windows or update WSL, do that first."
    }
}

function Invoke-QuantDeskCompose {
    param([string[]]$ComposeArgs)
    $homeDir = Get-QuantDeskHome
    $cfg = Read-QuantDeskComposeEnv
    $env:QUANTDESK_PORT = [string]$cfg.QUANTDESK_PORT
    $env:QUANTDESK_HOST_DATA = [string]$cfg.QUANTDESK_HOST_DATA
    $env:QUANTDESK_IMAGE = [string]$cfg.QUANTDESK_IMAGE
    Write-QuantDeskLog ("docker compose " + ($ComposeArgs -join " "))
    Push-Location $homeDir
    try {
        & docker compose --env-file (Get-QuantDeskComposeEnvPath) @ComposeArgs
        if ($LASTEXITCODE -ne 0) {
            throw "docker compose failed with exit code $LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
}

function Wait-QuantDeskHealthy {
    param([int]$Seconds = 180)
    $cfg = Read-QuantDeskComposeEnv
    $port = [int]$cfg.QUANTDESK_PORT
    $deadline = (Get-Date).AddSeconds($Seconds)
    $n = 0
    while ((Get-Date) -lt $deadline) {
        if (Test-QuantDeskOwnPort -Port $port) { return $true }
        $n++
        if ($n -eq 1 -or ($n % 5) -eq 0) {
            Write-Host "QuantDesk is starting. Please wait..."
        }
        Start-Sleep -Seconds 2
    }
    return $false
}

function Open-QuantDeskBrowser {
    $url = Get-QuantDeskUrl
    Write-Host "Opening $url in your browser..."
    Start-Process $url | Out-Null
}
