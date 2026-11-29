# Обновление серверной части «Хронометраж» на Windows.
# Запуск: powershell -ExecutionPolicy Bypass -File update.ps1
param(
    [string]$InstallDir = $PSScriptRoot,
    [string]$ManifestUrl = "https://hrono.cedor.ru/releases/latest.json"
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Read-Version([string]$path) {
    if (-not (Test-Path $path)) { return $null }
    $m = Select-String -Path $path -Pattern "^\s*VERSION\s*=\s*'([^']+)'" | Select-Object -First 1
    if ($m) { return $m.Matches[0].Groups[1].Value }
    return $null
}

$current = Read-Version (Join-Path $InstallDir "chrono\version.py")
Write-Host "Установленная версия: $current"
Write-Host "Проверяю $ManifestUrl ..."
$manifest = Invoke-RestMethod -Uri $ManifestUrl -UseBasicParsing -TimeoutSec 20
$latest = [string]$manifest.version
if (-not $latest) { throw "В манифесте нет версии" }
Write-Host "Доступная версия: $latest"
if ($current -eq $latest) {
    Write-Host "Обновление не требуется."
    exit 0
}

$url = [string]$manifest.windows.url
if (-not $url) { throw "В манифесте нет ссылки на Windows-пакет" }
$expected = ([string]$manifest.windows.sha256).ToLowerInvariant()
$tmp = Join-Path $env:TEMP ("chrono-update-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$zip = Join-Path $tmp "chrono.zip"
try {
    Write-Host "Скачиваю $url ..."
    Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing -TimeoutSec 120
    $actual = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($expected -and $actual -ne $expected) {
        throw "SHA-256 не совпал: ожидалось $expected, получено $actual"
    }
    $src = Join-Path $tmp "src"
    Expand-Archive -LiteralPath $zip -DestinationPath $src -Force

    Write-Host "Обновляю файлы в $InstallDir ..."
    Get-ChildItem -LiteralPath $src -Force | ForEach-Object {
        if ($_.Name -eq "update.ps1") { return }  # не перезаписываем запущенный скрипт
        Copy-Item -LiteralPath $_.FullName -Destination $InstallDir -Recurse -Force
    }

    $python = Join-Path $InstallDir ".venv\Scripts\python.exe"
    $req = Join-Path $InstallDir "requirements.txt"
    if ((Test-Path $python) -and (Test-Path $req)) {
        Write-Host "Обновляю зависимости ..."
        & $python -m pip install -q -r $req
    }
    Write-Host "Готово. Версия $latest установлена. Перезапустите start.bat."
}
finally {
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
