param()
$ErrorActionPreference = "SilentlyContinue"
Get-Process | Where-Object { $_.ProcessName -match '^emulator$|^qemu-system' } | Stop-Process -Force
Get-NetTCPConnection -LocalPort 5002 | Select-Object -ExpandProperty OwningProcess -Unique |
    ForEach-Object { Stop-Process -Id $_ -Force }
Write-Host "Emulators and local server stopped"
