# Stop QuantDesk. User data is kept.
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $here "QuantDesk-Common.ps1")

try {
    Write-QuantDeskLog "Stop requested"
    if (-not (Test-DockerReady)) {
        Write-Host "QuantDesk is already stopped."
        Wait-QuantDeskKey
        exit 0
    }
    Invoke-QuantDeskCompose -ComposeArgs @("stop") | Out-Null
    Write-Host "QuantDesk stopped. Your saved work is still on this computer."
    Wait-QuantDeskKey
    exit 0
} catch {
    Stop-QuantDeskWithHelp -Problem "QuantDesk could not stop. $($_.Exception.Message)" -WhatToDo "Open Docker Desktop, wait until it is running, then try Stop QuantDesk again."
}
