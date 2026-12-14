$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
py -3.12 -m pip install playwright
py -3.12 -m playwright install chromium
Write-Host "Playwright siap. QC browser dijalankan oleh src/qc/browser.py"
