# Copy QuantDesk data to a dated zip in Documents.
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $here "QuantDesk-Common.ps1")

try {
    Write-QuantDeskLog "Backup requested"
    $dataDir = Get-QuantDeskDataDir
    if (-not (Test-Path $dataDir)) {
        Stop-QuantDeskWithHelp -Problem "QuantDesk has not saved any data yet." -WhatToDo "Open QuantDesk once, then run Backup QuantDesk again."
    }
    $docs = [Environment]::GetFolderPath("MyDocuments")
    $stamp = Get-Date -Format "yyyyMMdd-HHmm"
    $zip = Join-Path $docs "QuantDesk-backup-$stamp.zip"
    if (Test-Path $zip) { Remove-Item $zip -Force }
    Write-Host "Saving a backup to:"
    Write-Host $zip
    Compress-Archive -Path (Join-Path $dataDir "*") -DestinationPath $zip -Force
    Write-QuantDeskLog "Backup written to $zip"
    Write-Host "Backup finished. Keep that zip file somewhere safe."
    Show-QuantDeskMessage -Text "Backup finished.`n$zip"
    exit 0
} catch {
    Stop-QuantDeskWithHelp -Problem "QuantDesk could not make a backup. $($_.Exception.Message)" -WhatToDo "Close QuantDesk, make sure Documents is available, then try Backup QuantDesk again."
}
