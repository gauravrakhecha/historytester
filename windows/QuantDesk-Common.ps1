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
    $utf8 = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllLines((Get-QuantDeskComposeEnvPath), $lines, $utf8)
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
        $output = & docker compose --env-file (Get-QuantDeskComposeEnvPath) @ComposeArgs 2>&1
        $text = ($output | Out-String)
        if ($text.Trim()) { Write-QuantDeskLog $text.Trim() }
        if ($LASTEXITCODE -ne 0) {
            throw "docker compose failed with exit code $LASTEXITCODE. $text"
        }
        return $text
    } finally {
        Pop-Location
    }
}

function Invoke-QuantDeskPull {
    try {
        Invoke-QuantDeskCompose -ComposeArgs @("pull") | Out-Null
    } catch {
        Write-QuantDeskLog "Pull failed: $($_.Exception.Message)"
        Stop-QuantDeskWithHelp -Problem "QuantDesk could not download the app." -WhatToDo "Check that the internet is working, then try again. If this is the first install, the download may not be public yet. Ask the person who shared QuantDesk to make the download public, or try again later."
    }
}

function Wait-QuantDeskKey {
    Write-Host ""
    Write-Host "Press any key to close..."
    try {
        $null = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
    } catch {
        try { [void](Read-Host "Press Enter to close") } catch {}
    }
}

function Get-QuantDeskDesktopDir {
    return [Environment]::GetFolderPath("Desktop")
}

function Import-QuantDeskNamedVolume {
    $dataDir = Get-QuantDeskDataDir
    $marker = Join-Path (Get-QuantDeskHome) "migrated-from-volume.txt"
    if (Test-Path $marker) {
        Write-QuantDeskLog "Named-volume migration already done."
        return
    }
    $existing = @()
    if (Test-Path $dataDir) {
        $existing = @(Get-ChildItem -Force -Path $dataDir -ErrorAction SilentlyContinue)
    }
    if ($existing.Count -gt 0) {
        Write-QuantDeskLog "Visible data folder already has files; skipping volume copy."
        return
    }
    $volumes = @()
    try {
        $volumes = @(& docker volume ls --format "{{.Name}}" 2>$null)
    } catch {
        Write-QuantDeskLog "Could not list Docker volumes: $($_.Exception.Message)"
        return
    }
    $candidates = @($volumes | Where-Object {
        ($_ -eq "quantdesk-userdata" -or $_ -like "*quantdesk-userdata") -and
        ($_ -notlike "qd-env-check_*") -and
        ($_ -notlike "*_ci-*") -and
        ($_ -notlike "quantdesk-ci-*")
    })
    $match = $null
    if ($candidates -contains "quantdesk_quantdesk-userdata") {
        $match = "quantdesk_quantdesk-userdata"
    } elseif ($candidates.Count -eq 1) {
        $match = $candidates[0]
    } elseif ($candidates.Count -gt 1) {
        $dated = @()
        foreach ($name in $candidates) {
            $created = ""
            try { $created = (& docker volume inspect $name --format "{{.CreatedAt}}" 2>$null) } catch {}
            $dated += [pscustomobject]@{ Name = $name; Created = $created }
        }
        $ordered = @($dated | Sort-Object Created -Descending)
        if ($ordered.Count -ge 2 -and $ordered[0].Created -and $ordered[0].Created -ne $ordered[1].Created) {
            $match = $ordered[0].Name
            Write-Host "Several earlier QuantDesk storage folders were found. Using the newest one: $match"
        } else {
            Write-Host "Several earlier QuantDesk storage folders were found:"
            for ($i = 0; $i -lt $candidates.Count; $i++) {
                Write-Host ("  {0}. {1}" -f ($i + 1), $candidates[$i])
            }
            $choice = Read-Host "Type the number of the folder that has your old QuantDesk work"
            $idx = 0
            if (-not [int]::TryParse($choice, [ref]$idx) -or $idx -lt 1 -or $idx -gt $candidates.Count) {
                Stop-QuantDeskWithHelp -Problem "QuantDesk could not tell which old storage folder to copy." -WhatToDo "Run Install QuantDesk again and type the number of the folder that holds your old work."
            }
            $match = $candidates[$idx - 1]
        }
    }
    if (-not $match) {
        Write-QuantDeskLog "No earlier QuantDesk data volume was found."
        return
    }
    Write-Host "Found saved work from an earlier QuantDesk install. Copying it into your QuantDesk data folder..."
    Write-QuantDeskLog "Migrating volume $match to $dataDir"
    New-Item -ItemType Directory -Path $dataDir -Force | Out-Null
    $unixData = ($dataDir -replace "\\", "/")
    & docker run --rm -v "${match}:/from" -v "${unixData}:/to" alpine sh -c "cp -a /from/. /to/ && chown -R 10001:10001 /to"
    if ($LASTEXITCODE -ne 0) {
        Stop-QuantDeskWithHelp -Problem "QuantDesk found earlier saved work but could not copy it." -WhatToDo "Leave Docker Desktop running and run Install QuantDesk again. Your earlier data was not deleted."
    }
    Set-Content -Path $marker -Value "Copied from Docker volume $match. The original volume was kept." -Encoding UTF8
    Write-Host "Your earlier QuantDesk data is now in $dataDir"
    Write-Host "The old storage was kept and was not deleted."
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
