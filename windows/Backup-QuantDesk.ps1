# Copy QuantDesk data to a dated zip in Documents, including hidden files.
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $here "QuantDesk-Common.ps1")

try {
    Write-QuantDeskLog "Backup requested"
    $dataDir = Get-QuantDeskDataDir
    if (-not (Test-Path $dataDir)) {
        Stop-QuantDeskWithHelp -Problem "QuantDesk has not saved any data yet." -WhatToDo "Open QuantDesk once, then run Backup QuantDesk again."
    }
    if (Test-DockerReady) {
        Write-Host "Stopping QuantDesk so the backup is consistent..."
        try { Invoke-QuantDeskCompose -ComposeArgs @("stop") | Out-Null } catch {
            Write-Host "QuantDesk could not be stopped. The backup will still run, but close QuantDesk first if you can."
            Write-QuantDeskLog "Stop before backup failed: $($_.Exception.Message)"
        }
    }
    $docs = [Environment]::GetFolderPath("MyDocuments")
    $stamp = Get-Date -Format "yyyyMMdd-HHmm"
    $zip = Join-Path $docs "QuantDesk-backup-$stamp.zip"
    if (Test-Path $zip) { Remove-Item $zip -Force }
    Write-Host "Saving a backup to:"
    Write-Host $zip
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($dataDir, $zip, [System.IO.Compression.CompressionLevel]::Optimal, $false)
    Write-QuantDeskLog "Backup written to $zip"
    Write-Host "Backup finished. Keep that zip file somewhere safe."
    Wait-QuantDeskKey
    exit 0
} catch {
    Stop-QuantDeskWithHelp -Problem "QuantDesk could not make a backup. $($_.Exception.Message)" -WhatToDo "Close QuantDesk, make sure Documents is available, then try Backup QuantDesk again."
}
