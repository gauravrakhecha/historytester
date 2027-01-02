# Build QuantDesk-Setup-<version>.exe with embedded CPython and pinned wheels.
# Run from the repository root on Windows x64:
#   powershell -ExecutionPolicy Bypass -File desktop\build.ps1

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

function Read-RuntimeMeta {
    $meta = @{}
    Get-Content (Join-Path $PSScriptRoot "python-runtime.txt") | ForEach-Object {
        if ($_ -match '^\s*#' -or $_ -notmatch '=') { return }
        $k, $v = $_.Split('=', 2)
        $meta[$k.Trim()] = $v.Trim()
    }
    return $meta
}

function Find-ISCC {
    $candidates = @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    )
    foreach ($path in $candidates) {
        if ($path -and (Test-Path $path) -and (Test-Path (Join-Path (Split-Path $path) "Default.isl"))) {
            return $path
        }
    }
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd -and (Test-Path (Join-Path (Split-Path $cmd.Source) "Default.isl"))) {
        return $cmd.Source
    }
    throw "Inno Setup 6 compiler (ISCC.exe) was not found."
}

$Version = Read-PyProjectVersion
$Runtime = Read-RuntimeMeta
$CacheDir = Join-Path $PSScriptRoot "cache"
$Staging = Join-Path $PSScriptRoot "staging"
$Dist = Join-Path $PSScriptRoot "dist"
$Archive = Join-Path $CacheDir $Runtime.filename

New-Item -ItemType Directory -Force -Path $CacheDir, $Dist | Out-Null
if (Test-Path $Staging) {
    Remove-Item -Recurse -Force $Staging
}
New-Item -ItemType Directory -Force -Path $Staging | Out-Null

if (-not (Test-Path $Archive)) {
    Write-Host "Downloading $($Runtime.filename)"
    Invoke-WebRequest -Uri $Runtime.url -OutFile $Archive
}
$hash = (Get-FileHash -Algorithm SHA256 $Archive).Hash.ToLowerInvariant()
if ($hash -ne $Runtime.sha256.ToLowerInvariant()) {
    throw "Python runtime SHA256 mismatch: $hash"
}

Write-Host "Extracting embedded Python"
$ExtractTmp = Join-Path $CacheDir "python-extract"
if (Test-Path $ExtractTmp) {
    Remove-Item -Recurse -Force $ExtractTmp
}
New-Item -ItemType Directory -Force -Path $ExtractTmp | Out-Null
tar -xf $Archive -C $ExtractTmp
$ExtractedPython = Join-Path $ExtractTmp "python"
if (-not (Test-Path (Join-Path $ExtractedPython "python.exe"))) {
    throw "Embedded Python extract did not contain python.exe"
}
Copy-Item -Recurse $ExtractedPython (Join-Path $Staging "python")

$Py = Join-Path $Staging "python\python.exe"
& $Py -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }

$Lock = Join-Path $PSScriptRoot "requirements-win.lock"
Write-Host "Installing pinned Windows dependencies"
& $Py -m pip install --no-deps -r $Lock
if ($LASTEXITCODE -ne 0) { throw "Dependency install failed" }

Write-Host "Verifying imports"
& $Py -c "import streamlit, pandas, numpy, xgboost, sklearn, duckdb, pandas_ta, pypfopt, hmmlearn, pyarrow, plotly, psutil; import vectorbt; print('vectorbt', vectorbt.__version__)"
if ($LASTEXITCODE -ne 0) { throw "Import smoke check failed" }

Write-Host "Copying application files"
Copy-Item (Join-Path $RepoRoot "app_main.py") $Staging
Copy-Item (Join-Path $RepoRoot "pyproject.toml") $Staging
Copy-Item (Join-Path $RepoRoot "README.md") $Staging
Copy-Item (Join-Path $RepoRoot "LICENSE") $Staging
Copy-Item -Recurse (Join-Path $RepoRoot "quantdesk") (Join-Path $Staging "quantdesk")
New-Item -ItemType Directory -Force -Path (Join-Path $Staging "assets") | Out-Null
Copy-Item (Join-Path $RepoRoot "assets\quantdesk.ico") (Join-Path $Staging "assets\quantdesk.ico")
New-Item -ItemType Directory -Force -Path (Join-Path $Staging "desktop") | Out-Null
Copy-Item (Join-Path $PSScriptRoot "launcher.py") (Join-Path $Staging "desktop\launcher.py")
Copy-Item (Join-Path $PSScriptRoot "server.py") (Join-Path $Staging "desktop\server.py")
Copy-Item (Join-Path $PSScriptRoot "server_lock.py") (Join-Path $Staging "desktop\server_lock.py")
Copy-Item (Join-Path $PSScriptRoot "userdata.py") (Join-Path $Staging "desktop\userdata.py")
Copy-Item (Join-Path $PSScriptRoot "seed_defaults.py") (Join-Path $Staging "desktop\seed_defaults.py")

Get-ChildItem -Path $Staging -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

$Chart = Join-Path $Staging "quantdesk\viz\assets\openalgo-charts\dist\openalgo-charts.standalone.js"
if (-not (Test-Path $Chart)) {
    throw "Vendored OpenAlgo charts bundle is missing from staging"
}

$Iscc = Find-ISCC
Write-Host "Compiling installer with $Iscc"
& $Iscc "/DMyAppVersion=$Version" (Join-Path $PSScriptRoot "QuantDesk.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compile failed" }

$Versioned = Join-Path $Dist "QuantDesk-Setup-$Version.exe"
$Friendly = Join-Path $Dist "QuantDesk-Setup.exe"
if (-not (Test-Path $Versioned)) {
    throw "Expected installer was not produced: $Versioned"
}
Copy-Item $Versioned $Friendly -Force
Write-Host "Built $Versioned"
Write-Host ("Size bytes: " + (Get-Item $Versioned).Length)
