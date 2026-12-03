param(
    [string]$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path,
    [string]$DataDir = (Join-Path (Split-Path $Root -Parent) ".local-e2e"),
    [string]$HttpPort = "5002"
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
$env:CHRONO_DB = Join-Path $DataDir "chrono.db"
$env:CHRONO_SYNC_ROLE = "local"
$env:CHRONO_REMOTE_URL = "https://test.hrono.cedor.ru"
$env:CHRONO_HTTP_PORT = $HttpPort
$env:CHRONO_HTTPS = "0"
$env:CHRONO_MANAGE_USER = "cedor"
$env:CHRONO_MANAGE_PASS = "cedor"

$python = "C:\hrono\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "Python venv not found: $python" }

Start-Process -FilePath $python -ArgumentList "app.py" -WorkingDirectory $Root -WindowStyle Hidden
Start-Sleep -Seconds 4
Write-Host "Local: http://127.0.0.1:$HttpPort  data=$DataDir"

$sdk = Join-Path (Split-Path $Root -Parent) ".android-sdk"
$emu = Join-Path $sdk "emulator\emulator.exe"
$adb = Join-Path $sdk "platform-tools\adb.exe"
if (-not (Test-Path $emu)) { throw "Android emulator not found: $emu" }

$env:ANDROID_SDK_ROOT = $sdk
$env:ANDROID_HOME = $sdk
$env:ANDROID_USER_HOME = Join-Path (Split-Path $Root -Parent) ".android-home"
$env:ANDROID_AVD_HOME = Join-Path $env:ANDROID_USER_HOME "avd"
$env:ANDROID_EMULATOR_HOME = $env:ANDROID_USER_HOME

Start-Process -FilePath $emu -ArgumentList @(
    "-avd", "chrono_aosp3", "-port", "5558", "-no-window", "-no-audio",
    "-no-boot-anim", "-gpu", "host", "-accel", "on"
) -WindowStyle Hidden
Start-Process -FilePath $emu -ArgumentList @(
    "-avd", "chrono_aosp4", "-port", "5560", "-no-window", "-no-audio",
    "-no-boot-anim", "-gpu", "host", "-accel", "on"
) -WindowStyle Hidden

Start-Sleep -Seconds 35
& $adb -s emulator-5558 reverse tcp:5002 tcp:5002
& $adb -s emulator-5560 reverse tcp:5002 tcp:5002
& $adb devices
