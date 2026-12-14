param([switch]$Quiet)
$ErrorActionPreference = "SilentlyContinue"
$Root = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $Root "var\run\pids.json"

if (Test-Path $pidFile) {
  $pids = Get-Content $pidFile -Raw | ConvertFrom-Json
  foreach ($entry in $pids) {
    $proc = Get-Process -Id $entry.pid -ErrorAction SilentlyContinue
    if ($proc) {
      Stop-Process -Id $entry.pid -Force -ErrorAction SilentlyContinue
      if (-not $Quiet) { Write-Host ("Dihentikan: {0} (PID {1})" -f $entry.name, $entry.pid) }
    }
  }
  Remove-Item $pidFile -Force
} elseif (-not $Quiet) {
  Write-Host "Tidak ada proses yang tercatat."
}

# Matikan akses publik Funnel saat aplikasi berhenti (URL permanen tidak berubah).
$tailscale = "C:\Program Files\Tailscale\tailscale.exe"
if (Test-Path $tailscale) {
  $funnelText = & $tailscale funnel status 2>&1 | Out-String
  if ($funnelText -match "Funnel on") {
    & $tailscale funnel --https=443 off 2>&1 | Out-Null
    if (-not $Quiet) { Write-Host "Funnel publik dimatikan (URL tetap sama saat start lagi)." }
  }
}
