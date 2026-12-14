$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
Write-Host "Server lokal di http://127.0.0.1:8000 (Ctrl+C untuk berhenti)"
py -3.12 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
