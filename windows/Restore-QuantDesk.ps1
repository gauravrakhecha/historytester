# Restore QuantDesk data from a backup zip. Asks before replacing current data.
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $here "QuantDesk-Common.ps1")

try {
    Write-QuantDeskLog "Restore requested"
    Add-Type -AssemblyName System.Windows.Forms | Out-Null
    $dialog = New-Object System.Windows.Forms.OpenFileDialog
    $dialog.Title = "Choose a QuantDesk backup zip"
    $dialog.Filter = "Zip files (*.zip)|*.zip"
    $dialog.InitialDirectory = [Environment]::GetFolderPath("MyDocuments")
    if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
        Write-Host "Restore cancelled."
        Wait-QuantDeskKey
        exit 0
    }
    $zip = $dialog.FileName
    $answer = [System.Windows.Forms.MessageBox]::Show(
        "This will replace the QuantDesk data on this computer with the backup.`n`nA safety copy of the current data will be kept.`n`nContinue?",
        "Restore QuantDesk",
        [System.Windows.Forms.MessageBoxButtons]::YesNo
    )
    if ($answer -ne [System.Windows.Forms.DialogResult]::Yes) {
        Write-Host "Restore cancelled."
        Wait-QuantDeskKey
        exit 0
    }

    if (Test-DockerReady) {
        try { Invoke-QuantDeskCompose -ComposeArgs @("stop") | Out-Null } catch { Write-QuantDeskLog "Stop before restore failed: $($_.Exception.Message)" }
    }

    $dataDir = Get-QuantDeskDataDir
    if (Test-Path $dataDir) {
        $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
        $safety = Join-Path (Get-QuantDeskHome) ("data-before-restore-" + $stamp)
        if (Test-Path $safety) {
            $safety = Join-Path (Get-QuantDeskHome) ("data-before-restore-" + $stamp + "-" + [guid]::NewGuid().ToString("N").Substring(0, 6))
        }
        Rename-Item -Path $dataDir -NewName (Split-Path $safety -Leaf)
        Write-QuantDeskLog "Moved current data to $safety"
        Write-Host "A safety copy of the previous data was kept at:"
        Write-Host $safety
    }
    New-Item -ItemType Directory -Path $dataDir -Force | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::ExtractToDirectory($zip, $dataDir)
    Write-Host "Restore finished. Double-click the QuantDesk icon to open the app."
    Wait-QuantDeskKey
    exit 0
} catch {
    Stop-QuantDeskWithHelp -Problem "QuantDesk could not restore the backup. $($_.Exception.Message)" -WhatToDo "Make sure you picked a QuantDesk backup zip from Documents, then try Restore QuantDesk again. The previous data folder was kept if the restore started."
}
