$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
Write-Host "Python:"
py -3.12 --version
Write-Host "Memasang dependensi..."
py -3.12 -m pip install -r requirements.txt
New-Item -ItemType Directory -Force data\gpx, cache, runs, logs, var\run, web\data | Out-Null
Write-Host ""
Write-Host "Selesai. Langkah berikutnya:"
Write-Host "  scripts\refresh_full.ps1      # ambil data lengkap pertama kali"
Write-Host "  scripts\start_public.ps1      # server + cloudflared + QR"
