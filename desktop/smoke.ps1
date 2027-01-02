# Silent install, health check, UI verify, upgrade persistence, uninstall-keep-data.
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

function Read-PyProjectVersion {
    $text = Get-Content -Raw (Join-Path $RepoRoot "pyproject.toml")
    if ($text -match '(?m)^version\s*=\s*"([^"]+)"') {
        return $Matches[1]
    }
    throw "Could not read version from pyproject.toml"
}

function Assert-True($Condition, $Message) {
    if (-not $Condition) { throw $Message }
    Write-Host "[PASS] $Message"
}

function Assert-ExitZero($Message) {
    if ($LASTEXITCODE -ne 0) { throw "$Message (exit $LASTEXITCODE)" }
    Write-Host "[PASS] $Message"
}

$Version = Read-PyProjectVersion
$Setup = Join-Path $PSScriptRoot "dist\QuantDesk-Setup-$Version.exe"
$InstallDir = Join-Path $env:LOCALAPPDATA "Programs\QuantDesk"
$UserData = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "QuantDesk"

function Assert-Junction($InstallPath, $UserPath, $Label) {
    Assert-True (Test-Path $InstallPath) "$Label install path exists"
    $item = Get-Item -LiteralPath $InstallPath -Force
    $isReparse = [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)
    Assert-True $isReparse "$Label is a junction or symlink"
    $target = $item.Target
    if ($target -is [array]) { $target = $target[0] }
    $cleanTarget = ($target -replace '^\\\?\?\\','')
    $resolvedTarget = [IO.Path]::GetFullPath($cleanTarget)
    $resolvedUser = [IO.Path]::GetFullPath($UserPath)
    Assert-True ($resolvedTarget -eq $resolvedUser) "$Label points at $resolvedUser"
}
$Py = Join-Path $InstallDir "python\python.exe"
$Launcher = Join-Path $InstallDir "desktop\launcher.py"

Assert-True (Test-Path $Setup) "Installer exists: $Setup"
Write-Host ("Installer size bytes: " + (Get-Item $Setup).Length)

Write-Host "=== silent install ==="
$InstallLog = Join-Path $env:TEMP "quantdesk-install.log"
$p = Start-Process -FilePath $Setup -ArgumentList "/VERYSILENT","/CURRENTUSER","/NORESTART","/LOG=$InstallLog" -Wait -PassThru
Assert-True ($p.ExitCode -eq 0) "Silent install exit code 0"
Assert-True (Test-Path $Py) "Embedded Python installed"
Assert-True (Test-Path (Join-Path $InstallDir "app_main.py")) "app_main.py installed"

Write-Host "=== prepare user data ==="
& $Py $Launcher --prepare-only
Assert-True ($LASTEXITCODE -eq 0) "prepare-only succeeded"
Assert-True (Test-Path $UserData) "User data folder exists at $UserData"
Assert-True (Test-Path (Join-Path $UserData "strategies")) "Seeded strategies folder"
$seeded = @(Get-ChildItem (Join-Path $UserData "strategies") -Filter *.json -ErrorAction SilentlyContinue)
Assert-True ($seeded.Count -gt 0) "Default strategies were seeded"

Write-Host "=== junctions and writes through the install path ==="
Assert-Junction (Join-Path $InstallDir "strategies") (Join-Path $UserData "strategies") "strategies"
Assert-Junction (Join-Path $InstallDir "plots") (Join-Path $UserData "plots") "plots"
$InstallStrategy = Join-Path $InstallDir "strategies\ci.json"
$InstallPlot = Join-Path $InstallDir "plots\ci-plot.txt"
Set-Content -Path $InstallStrategy -Value '{"ci":true}' -Encoding utf8
Set-Content -Path $InstallPlot -Value "ci-plot-marker" -Encoding utf8
Assert-True (Test-Path (Join-Path $UserData "strategies\ci.json")) "strategies\\ci.json landed in user data"
Assert-True (Test-Path (Join-Path $UserData "plots\ci-plot.txt")) "plots\\ci-plot.txt landed in user data"

Write-Host "=== seed synthetic dataset for verify_app.py ==="
$env:PYTHONPATH = $InstallDir
$env:QUANTDESK_APP_ROOT = $InstallDir
$env:MODULAR_DB_FILE = Join-Path $UserData "quantdesk_data.db"
$env:QUANTDESK_DATA_DIR = Join-Path $UserData "data"
$env:QUANTDESK_DATALAKE_DIR = Join-Path $UserData "datalake"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
& $Py (Join-Path $RepoRoot "desktop\seed_smoke_data.py")
Assert-ExitZero "Synthetic smoke dataset inserted"

Write-Host "=== concurrent interactive-style launches ==="
$launchers = @()
1..3 | ForEach-Object {
    $launchers += Start-Process -FilePath $Py -ArgumentList @($Launcher, "--stub-browser") -PassThru -WindowStyle Hidden
}
$launchers | Wait-Process
foreach ($proc in $launchers) {
    $proc.Refresh()
    Assert-True ($proc.ExitCode -eq 0) "Concurrent stub launch exit code 0"
}
$statePath = Join-Path $env:LOCALAPPDATA "QuantDesk\runtime\state.json"
Assert-True (Test-Path $statePath) "Server state file exists"
$state = Get-Content -Raw $statePath | ConvertFrom-Json
$serverPid = [int]$state.pid
Assert-True ($serverPid -gt 0) "Server PID recorded"
$alive = Get-Process -Id $serverPid -ErrorAction SilentlyContinue
Assert-True ($null -ne $alive) "Single server PID $serverPid is alive after concurrent launches"
Start-Sleep -Seconds 2
$aliveAgain = Get-Process -Id $serverPid -ErrorAction SilentlyContinue
Assert-True ($null -ne $aliveAgain) "Server PID $serverPid stayed alive after launchers exited"

Write-Host "=== headless launcher health ==="
& $Py $Launcher --headless --no-browser
Assert-True ($LASTEXITCODE -eq 0) "Headless launcher exit code 0"
$health = $null
for ($i = 0; $i -lt 40; $i++) {
    try {
        $health = Invoke-WebRequest -Uri "http://127.0.0.1:8501/_stcore/health" -UseBasicParsing -TimeoutSec 3
        if ($health.StatusCode -eq 200) { break }
    } catch {
        Start-Sleep -Seconds 2
    }
}
Assert-True ($health -and $health.StatusCode -eq 200) "Health endpoint HTTP 200"
$homePage = Invoke-WebRequest -Uri "http://127.0.0.1:8501/" -UseBasicParsing -TimeoutSec 15
Assert-True ($homePage.StatusCode -eq 200) "App root HTTP 200"

Write-Host "=== relative app_main.py decoy is never stopped or reused ==="
$DecoyScript = Join-Path $env:TEMP "quantdesk-decoy.py"
Set-Content -Path $DecoyScript -Value "import time`ntime.sleep(180)`n" -Encoding utf8
$Decoy = Start-Process -FilePath $Py -ArgumentList @($DecoyScript, "app_main.py") -WorkingDirectory $InstallDir -PassThru -WindowStyle Hidden
Start-Sleep -Seconds 1
Assert-True ($null -ne (Get-Process -Id $Decoy.Id -ErrorAction SilentlyContinue)) "Decoy process started"
$SavedState = Get-Content -Raw $statePath
$DecoyState = @{ pid = $Decoy.Id; port = 8501; userdata = $UserData } | ConvertTo-Json
Set-Content -Path $statePath -Value $DecoyState -Encoding utf8
& $Py $Launcher --stop
Start-Sleep -Seconds 2
Assert-True ($null -ne (Get-Process -Id $Decoy.Id -ErrorAction SilentlyContinue)) "Stop did not kill relative app_main.py decoy"
Set-Content -Path $statePath -Value $SavedState -Encoding utf8
& $Py $Launcher --headless --no-browser
Assert-ExitZero "Launch after decoy check exit code 0"
$state = Get-Content -Raw $statePath | ConvertFrom-Json
Assert-True ([int]$state.pid -ne $Decoy.Id) "Launch did not reuse the decoy PID"
Stop-Process -Id $Decoy.Id -Force -ErrorAction SilentlyContinue

Write-Host "=== stop server before verify_app.py ==="
& $Py $Launcher --stop
Start-Sleep -Seconds 2

Write-Host "=== verify_app.py with embedded Python ==="
$InstalledTests = Join-Path $InstallDir "tests"
New-Item -ItemType Directory -Force -Path $InstalledTests | Out-Null
Copy-Item (Join-Path $RepoRoot "tests\verify_app.py") (Join-Path $InstalledTests "verify_app.py") -Force
$env:PYTHONPATH = $InstallDir
$env:MODULAR_DB_FILE = Join-Path $UserData "quantdesk_data.db"
$env:QUANTDESK_DATA_DIR = Join-Path $UserData "data"
$env:QUANTDESK_DATALAKE_DIR = Join-Path $UserData "datalake"
$env:STREAMLIT_BROWSER_GATHER_USAGE_STATS = "false"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
Push-Location $InstallDir
try {
    & $Py (Join-Path $InstalledTests "verify_app.py")
    Assert-ExitZero "verify_app.py passed all pages"
} finally {
    Pop-Location
}

Write-Host "=== fallback port survives a deleted state file ==="
& $Py $Launcher --stop
Start-Sleep -Seconds 2
$Dummy = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 8501)
$Dummy.Start()
try {
    & $Py $Launcher --headless --no-browser
    Assert-ExitZero "Launch with 8501 occupied exit code 0"
    $state = Get-Content -Raw $statePath | ConvertFrom-Json
    $fallbackPort = [int]$state.port
    Assert-True ($fallbackPort -ne 8501) "Fallback port is not 8501"
    $healthFallback = Invoke-WebRequest -Uri "http://127.0.0.1:$fallbackPort/_stcore/health" -UseBasicParsing -TimeoutSec 10
    Assert-True ($healthFallback.StatusCode -eq 200) "Health on fallback port HTTP 200"
    Remove-Item -Force $statePath
    & $Py $Launcher --headless --no-browser
    Assert-ExitZero "Launch after deleting state.json exit code 0"
    $servers = @(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine -like "*desktop\server.py*" })
    Assert-True ($servers.Count -eq 1) "Exactly one QuantDesk server after deleted state relaunch"
    & $Py $Launcher --stop
    Start-Sleep -Seconds 2
    $serversAfter = @(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine -like "*desktop\server.py*" })
    Assert-True ($serversAfter.Count -eq 0) "Stop left no QuantDesk server running"
} finally {
    $Dummy.Stop()
}

Write-Host "=== already-running reopen does not start a second server ==="
& $Py $Launcher --headless --no-browser
Assert-ExitZero "Headless relaunch exit code 0"
& $Py $Launcher --headless --no-browser
Assert-ExitZero "Second headless launch exit code 0"
$health2 = Invoke-WebRequest -Uri "http://127.0.0.1:8501/_stcore/health" -UseBasicParsing -TimeoutSec 5
Assert-True ($health2.StatusCode -eq 200) "Health still 200 after second launch"

Write-Host "=== write marker and dummy .env ==="
$Marker = Join-Path $UserData "ci-upgrade-marker.txt"
Set-Content -Path $Marker -Value "quantdesk-ci-marker" -Encoding utf8
$EnvFile = Join-Path $UserData ".env"
Set-Content -Path $EnvFile -Value "UPSTOX_API_KEY=`"ci-saved-key`"`nUPSTOX_API_SECRET=`"ci-saved-secret`"`nUPSTOX_REDIRECT_URI=`"http://localhost:8501`"`n" -Encoding utf8
Assert-True (Test-Path $Marker) "Marker written to user data"
Assert-True ((Get-Content -Raw $EnvFile) -match "ci-saved-key") "Dummy .env written"

Write-Host "=== upgrade while the server is running ==="
& $Py $Launcher --headless --no-browser
Assert-ExitZero "Headless launch before live upgrade exit code 0"
$healthLive = Invoke-WebRequest -Uri "http://127.0.0.1:8501/_stcore/health" -UseBasicParsing -TimeoutSec 10
Assert-True ($healthLive.StatusCode -eq 200) "Server is running before live upgrade"
$p = Start-Process -FilePath $Setup -ArgumentList "/VERYSILENT","/CURRENTUSER","/NORESTART","/LOG=$InstallLog" -Wait -PassThru
Assert-True ($p.ExitCode -eq 0) "Upgrade install exit code 0"
& $Py $Launcher --prepare-only
Assert-True (Test-Path $Marker) "Marker survived upgrade"
Assert-True ((Get-Content -Raw $Marker) -match "quantdesk-ci-marker") "Marker contents survived upgrade"
Assert-True ((Get-Content -Raw $EnvFile) -match "ci-saved-key") "Saved .env survived upgrade"
Assert-True ((Get-Content -Raw $EnvFile) -match "ci-saved-secret") "Saved .env secret survived upgrade"
Assert-True (Test-Path (Join-Path $UserData "strategies\ci.json")) "strategies\\ci.json survived upgrade"
Assert-True (Test-Path (Join-Path $UserData "plots\ci-plot.txt")) "plots\\ci-plot.txt survived upgrade"

Write-Host "=== uninstall while the server is running ==="
& $Py $Launcher --headless --no-browser
Assert-ExitZero "Headless launch before live uninstall exit code 0"
$healthUninstall = Invoke-WebRequest -Uri "http://127.0.0.1:8501/_stcore/health" -UseBasicParsing -TimeoutSec 10
Assert-True ($healthUninstall.StatusCode -eq 200) "Server is running before live uninstall"
$Uninstaller = Get-ChildItem $InstallDir -Filter "unins*.exe" | Select-Object -First 1
Assert-True ($null -ne $Uninstaller) "Uninstaller present"
$p = Start-Process -FilePath $Uninstaller.FullName -ArgumentList "/VERYSILENT","/NORESTART" -Wait -PassThru
Assert-True ($p.ExitCode -eq 0) "Silent uninstall exit code 0"
Start-Sleep -Seconds 2
Assert-True (-not (Test-Path (Join-Path $InstallDir "app_main.py"))) "App files removed after uninstall"
Assert-True (Test-Path $Marker) "User data marker remains after uninstall"
Assert-True ((Get-Content -Raw $EnvFile) -match "ci-saved-key") "Saved .env remains after uninstall"
Assert-True (Test-Path (Join-Path $UserData "strategies\ci.json")) "strategies\\ci.json remains after uninstall"
Assert-True (Test-Path (Join-Path $UserData "plots\ci-plot.txt")) "plots\\ci-plot.txt remains after uninstall"

Write-Host "ALL WINDOWS DESKTOP SMOKE STEPS PASSED"
