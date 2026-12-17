<#
  Pi Pilot - run it on this PC.
  Right-click run.ps1 > Run with PowerShell, or in PowerShell:  .\run.ps1

  First run makes a private Python environment (.venv, next to this script) and installs the three packages Pi Pilot
  needs. Your data (Pi Pilot's own SSH key, users, servers and their history) goes in %LOCALAPPDATA%\PiPilot.

  Options:
    -Port 8770     the port the page is served on
    -Lan           let phones and other PCs on your network open it too (default: this PC only)
    -NoBrowser     don't open the browser
    -DataDir PATH  keep Pi Pilot's data somewhere else (default %LOCALAPPDATA%\PiPilot)
#>
param(
    [int]$Port = 8770,
    [switch]$Lan,
    [switch]$NoBrowser,
    [string]$DataDir = (Join-Path $env:LOCALAPPDATA "PiPilot")
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$Host.UI.RawUI.WindowTitle = "Pi Pilot"

function Find-Python {
    # the py launcher first (python.org installs), then python on PATH; skip the Microsoft Store stub
    foreach ($c in @(@("py", "-3"), @("python"))) {
        $exe = Get-Command $c[0] -ErrorAction SilentlyContinue
        if (-not $exe) { continue }
        if ($exe.Source -like "*WindowsApps*") { continue }
        $extra = @($c | Select-Object -Skip 1)
        $v = & $exe.Source @extra -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $v -and [version]$v -ge [version]"3.11") { return , (@($exe.Source) + $extra) }
    }
    return $null
}

$venv = Join-Path $PSScriptRoot ".venv"
$py = Join-Path $venv "Scripts\python.exe"
$req = Join-Path $PSScriptRoot "requirements.txt"
$stamp = Join-Path $venv ".requirements"

if (-not (Test-Path $py)) {
    $base = Find-Python
    if (-not $base) {
        Write-Host "Pi Pilot needs Python 3.11 or newer." -ForegroundColor Yellow
        Write-Host "Install it from https://www.python.org/downloads/ or with:  winget install Python.Python.3.13"
        Write-Host "Then run this script again."
        Read-Host "Press Enter to close"
        exit 1
    }
    Write-Host "Creating Pi Pilot's Python environment..."
    $rest = @($base | Select-Object -Skip 1)
    & $base[0] @rest -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "Couldn't create the Python environment in $venv" }
}

# install, or update when requirements.txt changed since the last run
$want = (Get-FileHash $req -Algorithm SHA256).Hash
$have = if (Test-Path $stamp) { Get-Content $stamp -Raw } else { "" }
if ($have.Trim() -ne $want) {
    Write-Host "Installing what Pi Pilot needs (asyncssh, bcrypt, segno)..."
    & $py -m pip install --quiet --disable-pip-version-check --upgrade pip
    & $py -m pip install --quiet --disable-pip-version-check -r $req
    if ($LASTEXITCODE -ne 0) { throw "Installing the packages failed. Check your internet connection and run this script again." }
    Set-Content -Path $stamp -Value $want -NoNewline
}

$data = $DataDir
New-Item -ItemType Directory -Force -Path $data | Out-Null
$env:PIPILOT_DATA = $data
$env:PIPILOT_LISTEN = "$Port"
$env:PIPILOT_BIND = if ($Lan) { "0.0.0.0" } else { "127.0.0.1" }
$env:PYTHONUNBUFFERED = "1"

$url = "http://localhost:$Port"
Write-Host ""
Write-Host "Pi Pilot is starting on $url" -ForegroundColor Cyan
if ($Lan) { Write-Host "Other devices on your network can open it at http://<this-PC's-address>:$Port" }
Write-Host "First time? The setup code is in the log below. Keep this window open; close it (or press Ctrl+C) to stop Pi Pilot."
Write-Host ""

if (-not $NoBrowser) {
    # open the browser once the page answers
    Start-Job -ArgumentList "$url/login" -ScriptBlock {
        param($u)
        for ($i = 0; $i -lt 40; $i++) {
            try { Invoke-WebRequest $u -UseBasicParsing -TimeoutSec 2 | Out-Null; Start-Process ($u -replace "/login$", ""); return } catch { Start-Sleep -Milliseconds 500 }
        }
    } | Out-Null
}

& $py (Join-Path $PSScriptRoot "app\server.py")
