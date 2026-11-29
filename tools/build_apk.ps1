# Сборка APK без Gradle: aapt2 + javac + d8 + zipalign + apksigner.
# Требуется распакованный JDK 17 и Android SDK (platform-34, build-tools 34.0.0).
# По умолчанию инструменты ищутся в ..\..\.android-build (рядом с папкой проекта).

param(
    [string]$BuildHome = "",
    [string]$Keystore = "",
    [string]$StorePass = "chrono123"
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$AndroidDir = Join-Path $ProjectRoot "android"
if (-not $BuildHome) {
    $BuildHome = Join-Path (Resolve-Path (Join-Path $ProjectRoot "..")) ".android-build"
}
$Jdk = Join-Path $BuildHome "jdk"
$Sdk = Join-Path $BuildHome "sdk"
$AndroidJar = Join-Path $Sdk "platforms\android-34\android.jar"
$BuildTools = Join-Path $Sdk "build-tools\34.0.0"
$Out = Join-Path $AndroidDir "build"
$Keystore = if ($Keystore) { $Keystore } else { Join-Path $BuildHome "chrono.keystore" }

foreach ($p in @(
    (Join-Path $Jdk "bin\javac.exe"),
    (Join-Path $Jdk "bin\keytool.exe"),
    (Join-Path $Jdk "bin\jar.exe"),
    $AndroidJar,
    (Join-Path $BuildTools "aapt2.exe"),
    (Join-Path $BuildTools "d8.bat"),
    (Join-Path $BuildTools "zipalign.exe"),
    (Join-Path $BuildTools "apksigner.bat")
)) {
    if (-not (Test-Path $p)) { throw "Не найдено: $p" }
}

$env:JAVA_HOME = $Jdk
$env:Path = "$Jdk\bin;$env:Path"

if (Test-Path $Out) { Remove-Item $Out -Recurse -Force }
New-Item -ItemType Directory -Force -Path (Join-Path $Out "classes") | Out-Null

function Run([string]$exe, [string[]]$arguments) {
    & $exe @arguments
    if ($LASTEXITCODE -ne 0) { throw "Ошибка ($LASTEXITCODE): $exe $($arguments -join ' ')" }
}

Push-Location $AndroidDir
try {
    Write-Host "== aapt2 compile =="
    Run (Join-Path $BuildTools "aapt2.exe") @("compile", "--dir", "res", "-o", (Join-Path $Out "res.zip"))

    Write-Host "== aapt2 link =="
    Run (Join-Path $BuildTools "aapt2.exe") @(
        "link", "-o", (Join-Path $Out "base.apk"),
        "-I", $AndroidJar,
        "--manifest", "AndroidManifest.xml",
        "-R", (Join-Path $Out "res.zip"),
        "--auto-add-overlay",
        "--min-sdk-version", "21",
        "--target-sdk-version", "34"
    )

    Write-Host "== javac =="
    $sources = Get-ChildItem -Path "java" -Recurse -Filter "*.java" | ForEach-Object { $_.FullName }
    Run (Join-Path $Jdk "bin\javac.exe") (@(
        "-encoding", "UTF-8", "-source", "8", "-target", "8", "-nowarn",
        "-bootclasspath", $AndroidJar, "-d", (Join-Path $Out "classes")
    ) + $sources)

    Write-Host "== d8 =="
    $classFiles = Get-ChildItem -Path (Join-Path $Out "classes") -Recurse -Filter "*.class" | ForEach-Object { $_.FullName }
    Run (Join-Path $BuildTools "d8.bat") (@(
        "--lib", $AndroidJar, "--min-api", "21", "--output", $Out
    ) + $classFiles)

    Write-Host "== package =="
    $unsigned = Join-Path $Out "unsigned.apk"
    Copy-Item (Join-Path $Out "base.apk") $unsigned -Force
    Run (Join-Path $Jdk "bin\jar.exe") @("uf", $unsigned, "-C", $Out, "classes.dex")
    Run (Join-Path $BuildTools "zipalign.exe") @("-f", "4", $unsigned, (Join-Path $Out "aligned.apk"))

    if (-not (Test-Path $Keystore)) {
        Write-Host "== keytool (новый keystore) =="
        Run (Join-Path $Jdk "bin\keytool.exe") @(
            "-genkeypair", "-keystore", $Keystore,
            "-storepass", $StorePass, "-keypass", $StorePass,
            "-alias", "chrono", "-dname", "CN=Chrono, O=Chrono, C=RU",
            "-keyalg", "RSA", "-keysize", "2048", "-validity", "10950"
        )
    }

    Write-Host "== apksigner =="
    $apk = Join-Path $Out "chrono.apk"
    Run (Join-Path $BuildTools "apksigner.bat") @(
        "sign", "--ks", $Keystore,
        "--ks-pass", "pass:$StorePass", "--key-pass", "pass:$StorePass",
        "--out", $apk, (Join-Path $Out "aligned.apk")
    )
    Run (Join-Path $BuildTools "apksigner.bat") @("verify", $apk)

    $info = Get-Item $apk
    Write-Host "== готово =="
    Write-Host ("APK: {0} ({1:N0} байт)" -f $info.FullName, $info.Length)
}
finally {
    Pop-Location
}
