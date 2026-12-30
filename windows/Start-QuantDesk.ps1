# Start QuantDesk and open the browser. Safe to run more than once.
param(
    [switch]$NoBrowser
)

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $here "QuantDesk-Common.ps1")

try {
    Write-QuantDeskLog "Start requested"
    $homeDir = Get-QuantDeskHome
    if (-not (Test-Path (Join-Path $homeDir "docker-compose.yml"))) {
        Stop-QuantDeskWithHelp -Problem "QuantDesk is not installed on this computer yet." -WhatToDo "Double-click Install-QuantDesk.bat and follow the numbered steps."
    }

    Assert-DockerReady

    $port = Select-QuantDeskPort
    $cfg = Read-QuantDeskComposeEnv
    $cfg.QUANTDESK_PORT = [string]$port
    Write-QuantDeskComposeEnv -Map $cfg

    Write-Host "Starting QuantDesk..."
    try {
        Invoke-QuantDeskCompose -ComposeArgs @("up", "-d") | Out-Null
    } catch {
        Write-QuantDeskLog "Start failed: $($_.Exception.Message)"
        Invoke-QuantDeskPull
        Invoke-QuantDeskCompose -ComposeArgs @("up", "-d") | Out-Null
    }

    if (-not (Wait-QuantDeskHealthy -Seconds 180)) {
        Stop-QuantDeskWithHelp -Problem "QuantDesk started but the page did not become ready." -WhatToDo "Wait one minute, then double-click the QuantDesk icon again. If it still fails, open the log file and send it to the person who helps you with the computer."
    }

    Write-QuantDeskLog "Ready at $(Get-QuantDeskUrl)"
    Write-Host "QuantDesk is ready at $(Get-QuantDeskUrl)"
    if (-not $NoBrowser) {
        Open-QuantDeskBrowser
    }
    exit 0
} catch {
    Stop-QuantDeskWithHelp -Problem "QuantDesk could not start. $($_.Exception.Message)" -WhatToDo "Make sure Docker Desktop is running, then try again. If Windows shows a security warning, choose Allow or Yes."
}
