param(
    [string]$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
)
$ErrorActionPreference = "Stop"
& powershell -ExecutionPolicy Bypass -File (Join-Path $Root "tools\build_apk.ps1")
$apk = Join-Path $Root "android\build\chrono.apk"
$sdk = Join-Path (Split-Path $Root -Parent) ".android-sdk"
$adb = Join-Path $sdk "platform-tools\adb.exe"
foreach ($dev in @("emulator-5558", "emulator-5560")) {
    & $adb -s $dev install -r $apk
    & $adb -s $dev reverse tcp:5002 tcp:5002
}
Write-Host "APK installed on 5558/5560 and reverse port configured"
