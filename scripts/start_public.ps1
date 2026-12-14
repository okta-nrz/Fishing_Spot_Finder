$ErrorActionPreference = "Stop"
$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$logDir = Join-Path $Root "logs"
$runDir = Join-Path $Root "var\run"
New-Item -ItemType Directory -Force $logDir, $runDir | Out-Null

& "$PSScriptRoot\stop.ps1" -Quiet

$pythonExe = & py -3.12 -c "import sys; print(sys.executable)" 2>$null
$pyPrefix = @()
if (-not $pythonExe -or -not (Test-Path $pythonExe)) { $pythonExe = "py"; $pyPrefix = @("-3.12") }
$serverArgs = $pyPrefix + @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000")
$server = Start-Process -FilePath $pythonExe -ArgumentList $serverArgs `
  -RedirectStandardOutput "$logDir\server.out.log" -RedirectStandardError "$logDir\server.err.log" `
  -PassThru -WindowStyle Hidden
Write-Host ("Server lokal: http://127.0.0.1:8000 (PID {0})" -f $server.Id)

$schedulerArgs = $pyPrefix + @("-m", "src.scheduler")
$scheduler = Start-Process -FilePath $pythonExe -ArgumentList $schedulerArgs `
  -RedirectStandardOutput "$logDir\scheduler.out.log" -RedirectStandardError "$logDir\scheduler.err.log" `
  -PassThru -WindowStyle Hidden
Write-Host ("Scheduler refresh (PID {0})" -f $scheduler.Id)

$entries = @(
  @{ name = "uvicorn"; pid = $server.Id },
  @{ name = "scheduler"; pid = $scheduler.Id }
)

$tailscale = "C:\Program Files\Tailscale\tailscale.exe"
$url = $null
if (-not (Test-Path $tailscale)) {
  Write-Host "Tailscale belum terpasang. Jalankan: winget install --id Tailscale.Tailscale" -ForegroundColor Yellow
  Write-Host "Aplikasi tetap bisa dibuka lokal: http://127.0.0.1:8000"
} else {
  $statusText = ""
  $online = $false
  for ($i = 0; $i -lt 30; $i++) {
    $statusText = (& $tailscale status 2>&1 | Out-String)
    if ($statusText -match "Logged out") { break }
    if ($statusText -match "(?m)^\d{1,3}(\.\d{1,3}){3}\s+") { $online = $true; break }
    Start-Sleep -Seconds 2
  }
  if ($statusText -match "Logged out") {
    Write-Host "Tailscale belum login. Jalankan: `"$tailscale`" up --hostname=fishing-spot" -ForegroundColor Yellow
  } elseif (-not $online) {
    Write-Host "Tailscale belum terhubung. Cek internet / service Tailscale." -ForegroundColor Yellow
  } else {
    for ($i = 0; $i -lt 6 -and -not $url; $i++) {
      & $tailscale funnel --bg 8000 2>&1 | Out-Null
      $funnelText = (& $tailscale funnel status 2>&1 | Out-String)
      if ($funnelText -match 'https://[a-z0-9.-]+\.ts\.net(?::\d+)?') { $url = $Matches[0]; break }
      Start-Sleep -Seconds 3
    }
  }
  if ($url) {
    Set-Content -Path (Join-Path $Root "current_url.txt") -Value $url
    Write-Host ""
    Write-Host "URL publik permanen: $url" -ForegroundColor Green
    Write-Host "URL ini tidak berubah selama device Tailscale tetap 'fishing-spot'."
    $env:PYTHONIOENCODING = "utf-8"
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    py -3.12 -c "import qrcode,sys; qr=qrcode.QRCode(border=1); qr.add_data(sys.argv[1]); qr.print_ascii()" $url
  } else {
    Write-Host "Funnel belum siap. Cek: `"$tailscale`" funnel status" -ForegroundColor Yellow
    Write-Host "Aplikasi tetap bisa dibuka lokal: http://127.0.0.1:8000"
  }
}
$entries | ConvertTo-Json | Set-Content -Path (Join-Path $runDir "pids.json")
Write-Host "Hentikan dengan: scripts\stop.ps1"
