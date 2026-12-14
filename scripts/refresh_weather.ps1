$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
py -3.12 -m src.orchestrator --mode weather @args
exit $LASTEXITCODE
