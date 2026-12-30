# Download the newest QuantDesk image and restart. User data is kept.
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $here "QuantDesk-Common.ps1")

try {
    Write-QuantDeskLog "Update requested"
    Assert-DockerReady
    Write-Host "Downloading the newest QuantDesk. Your saved work stays on this computer."
    Invoke-QuantDeskPull
    Invoke-QuantDeskCompose -ComposeArgs @("up", "-d") | Out-Null
    if (-not (Wait-QuantDeskHealthy -Seconds 180)) {
        Stop-QuantDeskWithHelp -Problem "The update downloaded but QuantDesk did not become ready." -WhatToDo "Double-click the QuantDesk icon. If the page still does not open, restart the computer and try Update QuantDesk again."
    }
    Write-Host "QuantDesk was updated. Your data, strategies, and settings were kept."
    Write-Host "Open $(Get-QuantDeskUrl)"
    Open-QuantDeskBrowser
    Wait-QuantDeskKey
    exit 0
} catch {
    Stop-QuantDeskWithHelp -Problem "QuantDesk could not update. $($_.Exception.Message)" -WhatToDo "Check that the internet is working and Docker Desktop is running, then try Update QuantDesk again."
}
