# Beginner installer for QuantDesk on Windows.
# Safe to run more than once. Never deletes the data folder.

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $here
. (Join-Path $here "QuantDesk-Common.ps1")

function Write-Step {
    param([int]$Number, [string]$Text)
    Write-Host ""
    Write-Host "Step $Number. $Text"
    Write-QuantDeskLog "Step ${Number}: $Text"
}

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-WindowsCaption {
    try {
        return (Get-CimInstance Win32_OperatingSystem).Caption
    } catch {
        return [Environment]::OSVersion.VersionString
    }
}

function Test-HypervisorPresent {
    try {
        $cs = Get-CimInstance Win32_ComputerSystem
        if ($cs.HypervisorPresent) { return $true }
    } catch {}
    try {
        $wsl = & wsl --status 2>&1 | Out-String
        if ($LASTEXITCODE -eq 0 -and $wsl -match "Default Version:\s*2") { return $true }
        if ($wsl -match "WSL") { return $true }
    } catch {}
    return $false
}

function Test-VirtualizationFirmwareOff {
    try {
        $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
        if ($null -ne $cpu.VirtualizationFirmwareEnabled) {
            return -not [bool]$cpu.VirtualizationFirmwareEnabled
        }
    } catch {}
    try {
        $info = systeminfo
        $joined = ($info | Out-String)
        if ($joined -match "Virtualization Enabled In Firmware:\s+No") { return $true }
    } catch {}
    return $false
}

function Test-DockerInstalled {
    $cmd = Get-Command docker -ErrorAction SilentlyContinue
    if ($cmd) { return $true }
    $desktop = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
    return (Test-Path $desktop)
}

function Install-DockerDesktop {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Host "Installing Docker Desktop. Windows may ask for permission. Choose Yes."
        Write-QuantDeskLog "Running winget install Docker.DockerDesktop"
        & winget install -e --id Docker.DockerDesktop --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -eq 0 -or $LASTEXITCODE -eq 3010) {
            return $LASTEXITCODE
        }
        Write-QuantDeskLog "winget exited with $LASTEXITCODE"
    } else {
        Write-QuantDeskLog "winget was not found"
    }
    Write-Host "Opening the official Docker Desktop download page in your browser..."
    Start-Process "https://www.docker.com/products/docker-desktop/" | Out-Null
    return 1
}

function New-QuantDeskShortcut {
    param(
        [string]$Name,
        [string]$ScriptPath,
        [string]$IconPath
    )
    $desktop = Get-QuantDeskDesktopDir
    $lnkPath = Join-Path $desktop "$Name.lnk"
    $shell = New-Object -ComObject WScript.Shell
    $lnk = $shell.CreateShortcut($lnkPath)
    $lnk.TargetPath = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    if ($Name -eq "QuantDesk") {
        $lnk.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$ScriptPath`""
        $lnk.WindowStyle = 7
    } else {
        $lnk.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$ScriptPath`""
        $lnk.WindowStyle = 1
    }
    $lnk.WorkingDirectory = Get-QuantDeskHome
    if ($IconPath -and (Test-Path $IconPath)) {
        $lnk.IconLocation = $IconPath
    }
    $lnk.Save()
    Write-QuantDeskLog "Created shortcut $lnkPath"
}

try {
    $homeDir = Get-QuantDeskHome
    $dataDir = Get-QuantDeskDataDir
    $logDir = Get-QuantDeskLogDir
    New-Item -ItemType Directory -Path $homeDir, $dataDir, $logDir -Force | Out-Null

    Write-Host "==================================================="
    Write-Host "  QuantDesk setup"
    Write-Host "==================================================="
    Write-Host "This helper installs QuantDesk so you can open it like any other app."
    Write-Host "You do not need to type commands."
    Write-QuantDeskLog "Installer started from $repoRoot"

    Write-Step 1 "Checking this computer"
    $caption = Get-WindowsCaption
    Write-Host "Windows: $caption"
    if (-not [Environment]::Is64BitOperatingSystem) {
        Stop-QuantDeskWithHelp -Problem "QuantDesk needs 64-bit Windows." -WhatToDo "Use a 64-bit Windows 10 or Windows 11 computer."
    }
    $build = [Environment]::OSVersion.Version.Build
    if ($build -lt 19041) {
        Stop-QuantDeskWithHelp -Problem "This Windows version is too old for QuantDesk." -WhatToDo "Update to Windows 10 version 2004 or newer, or use Windows 11, then run Install QuantDesk again."
    }
    if (Test-HypervisorPresent) {
        Write-Host "Windows virtualization support is already running."
    } elseif (Test-VirtualizationFirmwareOff) {
        Write-Host "Warning: this computer reports that virtualization is turned off."
        Write-Host "Docker Desktop usually needs Intel VT-x or AMD-V. Setup will continue, and Docker will say if it cannot start."
        Write-QuantDeskLog "VirtualizationFirmwareEnabled is false and no hypervisor was detected; continuing with a warning."
    }
    Write-Host "This computer can run QuantDesk."

    Write-Step 2 "Checking Docker Desktop"
    $needRestart = $false
    if (-not (Test-DockerInstalled)) {
        Write-Host "Docker Desktop is not installed yet."
        Write-Host "Docker Desktop is a free helper that lets QuantDesk run in its own safe box."
        $choice = Read-Host "Install Docker Desktop automatically now? Type Y for yes or N for no"
        if ($choice -notmatch "^[Yy]") {
            Stop-QuantDeskWithHelp -Problem "Docker Desktop is required, and it was not installed." -WhatToDo "Run Install QuantDesk again and type Y, or install Docker Desktop from https://www.docker.com/products/docker-desktop/ and then run Install QuantDesk again."
        }
        $code = Install-DockerDesktop
        if ($code -eq 3010) { $needRestart = $true }
        if (-not (Test-DockerInstalled) -and $code -ne 0 -and $code -ne 3010) {
            Stop-QuantDeskWithHelp -Problem "Docker Desktop could not be installed automatically." -WhatToDo "Install it from the download page that just opened, restart the computer if asked, then double-click Install-QuantDesk.bat again."
        }
        if (-not (Test-DockerReady)) { $needRestart = $true }
    } else {
        Write-Host "Docker Desktop is already installed."
    }

    if ($needRestart -and -not (Test-DockerReady)) {
        Write-Host ""
        Write-Host "Windows needs a restart before QuantDesk can finish."
        Write-Host "1. Save any open work."
        Write-Host "2. Restart the computer."
        Write-Host "3. After Windows starts, double-click Install-QuantDesk.bat again."
        Write-QuantDeskLog "Restart required after Docker install"
        Show-QuantDeskMessage -Text "Please restart the computer, then double-click Install-QuantDesk.bat again."
        exit 0
    }

    Write-Step 3 "Starting Docker Desktop"
    Assert-DockerReady
    Write-Host "Docker Desktop is running."

    Write-Step 4 "Copying QuantDesk onto this computer"
    $files = @(
        "docker-compose.yml"
    )
    foreach ($name in $files) {
        Copy-Item -Path (Join-Path $repoRoot $name) -Destination (Join-Path $homeDir $name) -Force
    }
    $winSrc = Join-Path $repoRoot "windows"
    Copy-Item -Path (Join-Path $winSrc "*") -Destination $homeDir -Force
    $iconSrc = Join-Path $repoRoot "assets\quantdesk.ico"
    $iconDst = Join-Path $homeDir "quantdesk.ico"
    if (Test-Path $iconSrc) {
        Copy-Item $iconSrc $iconDst -Force
    }
    if (-not (Test-Path $dataDir)) {
        New-Item -ItemType Directory -Path $dataDir -Force | Out-Null
    }
    $port = Select-QuantDeskPort
    Write-QuantDeskComposeEnv -Map @{
        QUANTDESK_PORT = [string]$port
        QUANTDESK_HOST_DATA = ($dataDir -replace "\\", "/")
        QUANTDESK_IMAGE = "ghcr.io/gauravrakhecha/quantdesk:latest"
    }
    Write-Host "Your QuantDesk files are in $homeDir"
    Write-Host "Your saved work will be in $dataDir"
    Import-QuantDeskNamedVolume

    Write-Step 5 "Downloading QuantDesk"
    Write-Host "This can take several minutes the first time. Please leave this window open."
    Invoke-QuantDeskPull
    Write-Host "Download finished."

    Write-Step 6 "Creating desktop icons"
    New-QuantDeskShortcut -Name "QuantDesk" -ScriptPath (Join-Path $homeDir "Start-QuantDesk.ps1") -IconPath $iconDst
    New-QuantDeskShortcut -Name "Update QuantDesk" -ScriptPath (Join-Path $homeDir "Update-QuantDesk.ps1") -IconPath $iconDst
    New-QuantDeskShortcut -Name "Stop QuantDesk" -ScriptPath (Join-Path $homeDir "Stop-QuantDesk.ps1") -IconPath $iconDst
    New-QuantDeskShortcut -Name "Backup QuantDesk" -ScriptPath (Join-Path $homeDir "Backup-QuantDesk.ps1") -IconPath $iconDst
    New-QuantDeskShortcut -Name "Restore QuantDesk" -ScriptPath (Join-Path $homeDir "Restore-QuantDesk.ps1") -IconPath $iconDst
    Write-Host "Desktop icons are ready."

    Write-Step 7 "Opening QuantDesk"
    Invoke-QuantDeskCompose -ComposeArgs @("up", "-d")
    if (-not (Wait-QuantDeskHealthy -Seconds 180)) {
        Stop-QuantDeskWithHelp -Problem "QuantDesk was installed but the page did not open yet." -WhatToDo "Wait one minute, then double-click the QuantDesk icon on the desktop."
    }
    Open-QuantDeskBrowser
    Write-Host ""
    Write-Host "QuantDesk is ready."
    Write-Host "Done."
    Write-Host "Next time, double-click the QuantDesk icon on the desktop."
    Write-Host "To enter Upstox keys: open the left sidebar, paste the API Key and Secret, then click Save to .env."
    Write-QuantDeskLog "Installer finished successfully"
    Show-QuantDeskMessage -Text "QuantDesk is ready. Next time, double-click the QuantDesk icon on the desktop."
    exit 0
} catch {
    Stop-QuantDeskWithHelp -Problem "Setup could not finish. $($_.Exception.Message)" -WhatToDo "Read the message above, fix that item if you can, then double-click Install-QuantDesk.bat again. Setup is safe to repeat and will not delete your data."
}
