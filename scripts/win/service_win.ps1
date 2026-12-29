param(
  [ValidateSet("start", "stop", "restart", "status", "enable-autostart", "disable-autostart", "enable-remote", "disable-remote")]
  [string]$Action = "status",
  [string]$ApiKey = "",
  [int]$Port = 18080
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
if (-not (Test-Path "$Root\server\win_daemon.pyw")) {
  $Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
}

$DaemonScript = "$Root\server\win_daemon.pyw"
$PidFile = "$Root\logs\win_daemon.pid"
$StopFlag = "$Root\logs\win_daemon.stop"
$CfgFile = "$Root\data\gateway_config.json"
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

function Get-GatewayConfig {
  if (Test-Path $CfgFile) {
    try {
      return Get-Content $CfgFile -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {}
  }
  return [PSCustomObject]@{ host = "127.0.0.1"; port = 18080; api_key = "" }
}

function New-RandomApiKey {
  $chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
  $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  $bytes = New-Object byte[] 28
  $rng.GetBytes($bytes)
  $out = "rwkv-"
  foreach ($b in $bytes) { $out += $chars[$b % $chars.Length] }
  return $out
}

function Show-RemoteEndpoints {
  param($Cfg)
  Write-Host "==================================================================" -ForegroundColor Cyan
  Write-Host " RWKV-7 Remote / Mobile Gateway Endpoints (Port $($Cfg.port))" -ForegroundColor Cyan
  Write-Host "==================================================================" -ForegroundColor Cyan
  Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -ne "127.0.0.1" -and $_.IPAddress -notlike "169.254.*" } |
    ForEach-Object {
      Write-Host "  LAN / Tailscale URL : http://$($_.IPAddress):$($Cfg.port)" -ForegroundColor Green
    }
  if ($Cfg.api_key) {
    Write-Host "  API Key             : $($Cfg.api_key)" -ForegroundColor Yellow
  }
  Write-Host "==================================================================" -ForegroundColor Cyan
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
  $cfg = Get-GatewayConfig
  Remove-Item -Force $StopFlag -ErrorAction SilentlyContinue
  Start-Process -FilePath $pyw -ArgumentList "`"$DaemonScript`"" -WorkingDirectory $Root -WindowStyle Hidden
  Write-Host "Starting windowless RWKV-7 W8A16 daemon (0 taskbar windows) ..."
  for ($i = 1; $i -le 30; $i++) {
    Start-Sleep -Seconds 1
    try {
      $h = Invoke-RestMethod -Uri "http://127.0.0.1:$($cfg.port)/healthz" -TimeoutSec 2
      if ($h.status -eq "ok") {
        Write-Host "[OK] RWKV-7 W8A16 Service ONLINE v$($h.version) in ${i}s -> http://$($cfg.host):$($cfg.port)" -ForegroundColor Green
        if ($cfg.host -eq "0.0.0.0") { Show-RemoteEndpoints -Cfg $cfg }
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
  "enable-remote" {
    New-Item -ItemType Directory -Force -Path "$Root\data" | Out-Null
    $old = Get-GatewayConfig
    $finalKey = if ($ApiKey) { $ApiKey } elseif ($old.api_key) { $old.api_key } else { New-RandomApiKey }
    $newCfg = [ordered]@{ host = "0.0.0.0"; port = $Port; api_key = $finalKey }
    $newCfg | ConvertTo-Json | Set-Content -Path $CfgFile -Encoding UTF8
    try {
      New-NetFirewallRule -DisplayName "RWKV-7 Translator Gateway ($Port)" -Direction Inbound -LocalPort $Port -Protocol TCP -Action Allow -ErrorAction Stop | Out-Null
      Write-Host "[OK] Added Windows Firewall inbound rule for TCP port $Port." -ForegroundColor Green
    } catch {
      Write-Host "[Note] Run PowerShell as Administrator once if Windows Firewall blocks LAN connections on port $Port." -ForegroundColor Yellow
    }
    Start-Sleep -Seconds 2
    Show-RemoteEndpoints -Cfg $newCfg
    Write-Host "Tip: Also update your local Edge extension API Key (or keep local PC using the same API Key)." -ForegroundColor Gray
  }
  "disable-remote" {
    New-Item -ItemType Directory -Force -Path "$Root\data" | Out-Null
    $localCfg = [ordered]@{ host = "127.0.0.1"; port = 18080; api_key = "" }
    $localCfg | ConvertTo-Json | Set-Content -Path $CfgFile -Encoding UTF8
    Start-Sleep -Seconds 2
    Write-Host "[OK] Switched gateway back to localhost-only (127.0.0.1:18080, no API Key)." -ForegroundColor Green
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
    $cfg = Get-GatewayConfig
    Write-Host "Root Directory : $Root"
    Write-Host "Boot Auto-Start: $auto"
    Write-Host "Bind Endpoint  : $($cfg.host):$($cfg.port) (auth=$([bool]$cfg.api_key))"
    try {
      $h = Invoke-RestMethod -Uri "http://127.0.0.1:$($cfg.port)/healthz" -TimeoutSec 2
      Write-Host "Service Status : ONLINE v$($h.version) (mode=$($h.mode), sqlite_cache=$($h.cache.sqlite_entries) entries)" -ForegroundColor Green
      if ($cfg.host -eq "0.0.0.0") { Show-RemoteEndpoints -Cfg $cfg }
    } catch {
      Write-Host "Service Status : STOPPED (0 MiB GPU VRAM used)" -ForegroundColor Yellow
    }
  }
}
