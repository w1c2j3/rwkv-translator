param(
  [ValidateSet("start", "stop", "restart", "status", "enable-autostart", "disable-autostart")]
  [string]$Action = "status"
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
if (-not (Test-Path "$Root\server\win_daemon.pyw")) {
  $Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
}

$DaemonScript = "$Root\server\win_daemon.pyw"
$PidFile = "$Root\logs\win_daemon.pid"
$StopFlag = "$Root\logs\win_daemon.stop"
$StartupLnk = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\RWKV-Translator-Daemon.lnk"

function Find-Pythonw {
  $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  foreach ($ver in @("Python313", "Python312", "Python311", "Python310")) {
    $cand = "$env:LOCALAPPDATA\Programs\Python\$ver\pythonw.exe"
    if (Test-Path $cand) { return $cand }
  }
  throw "pythonw.exe not found. Ensure Python 3.10+ for Windows is installed."
}

function Stop-DaemonStack {
  New-Item -ItemType Directory -Force -Path "$Root\logs" | Out-Null
  Set-Content -Path $StopFlag -Value "stop" -Encoding UTF8
  Start-Sleep -Milliseconds 800
  if (Test-Path $PidFile) {
    $dpid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
    if ($dpid) { Stop-Process -Id ([int]$dpid) -Force -ErrorAction SilentlyContinue }
    Remove-Item -Force $PidFile -ErrorAction SilentlyContinue
  }
  Get-Process rwkv_lighting_cuda -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
  Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*$Root*gateway.py*" -or $_.CommandLine -like "*$Root*win_daemon.pyw*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  Remove-Item -Force $StopFlag -ErrorAction SilentlyContinue
}

function Start-DaemonStack {
  $pyw = Find-Pythonw
  Remove-Item -Force $StopFlag -ErrorAction SilentlyContinue
  Start-Process -FilePath $pyw -ArgumentList "`"$DaemonScript`"" -WorkingDirectory $Root -WindowStyle Hidden
  Write-Host "Starting windowless RWKV-7 W8A16 daemon (0 taskbar windows) ..."
  for ($i = 1; $i -le 30; $i++) {
    Start-Sleep -Seconds 1
    try {
      $h = Invoke-RestMethod -Uri "http://127.0.0.1:18080/healthz" -TimeoutSec 2
      if ($h.status -eq "ok") {
        Write-Host "[OK] RWKV-7 W8A16 Background Service ONLINE in ${i}s -> http://127.0.0.1:18080" -ForegroundColor Green
        return
      }
    } catch {}
  }
  Write-Host "[INFO] Daemon started in background; check logs at $Root\logs\" -ForegroundColor Yellow
}

switch ($Action) {
  "start" {
    Start-DaemonStack
  }
  "stop" {
    Stop-DaemonStack
    Write-Host "[OK] RWKV-7 background daemon stopped and GPU VRAM released." -ForegroundColor Green
  }
  "restart" {
    Stop-DaemonStack
    Start-DaemonStack
  }
  "enable-autostart" {
    $pyw = Find-Pythonw
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($StartupLnk)
    $sc.TargetPath = $pyw
    $sc.Arguments = "`"$DaemonScript`""
    $sc.WorkingDirectory = $Root
    $sc.Description = "RWKV-7 1.5B W8A16 Windowless Translation Daemon"
    $sc.Save()
    Write-Host "[OK] Enabled Windows Login Auto-Start: $StartupLnk" -ForegroundColor Green
  }
  "disable-autostart" {
    if (Test-Path $StartupLnk) { Remove-Item -Force $StartupLnk }
    Write-Host "[OK] Disabled Windows Login Auto-Start." -ForegroundColor Green
  }
  "status" {
    $auto = Test-Path $StartupLnk
    Write-Host "Root Directory : $Root"
    Write-Host "Boot Auto-Start: $auto"
    try {
      $h = Invoke-RestMethod -Uri "http://127.0.0.1:18080/healthz" -TimeoutSec 2
      Write-Host "Service Status : ONLINE (mode=$($h.mode), sqlite_cache=$($h.cache.sqlite_entries) entries, hits=$($h.cache.hits))" -ForegroundColor Green
    } catch {
      Write-Host "Service Status : STOPPED (0 MiB GPU VRAM used)" -ForegroundColor Yellow
    }
  }
}
