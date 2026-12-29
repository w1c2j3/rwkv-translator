# One-click Pure Native Windows setup for RWKV-7 1.5B (W8A16) Browser Translator
param(
  [string]$HfRepo = $(if ($env:HF_REPO) { $env:HF_REPO } else { "RWKV-OpenWorks/RWKV7-1.5B-Translator" }),
  [string]$HfToken = $env:HF_TOKEN,
  [string]$HfEndpoint = $(if ($env:HF_ENDPOINT) { $env:HF_ENDPOINT } else { "https://huggingface.co" })
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
New-Item -ItemType Directory -Force -Path "$Root\bin", "$Root\models", "$Root\logs", "$Root\data" | Out-Null

Write-Host "=== [1/2] Downloading Prebuilt Windows CUDA Engine (rwkv_lighting_cuda v1.8.25) ==="
$ExeFound = Get-ChildItem -Path "$Root\bin" -Recurse -Filter "rwkv_lighting_cuda.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $ExeFound) {
  $ZipUrl = "https://github.com/w1c2j3/rwkv_lightning_cuda/releases/download/v1.8.25/rwkv-lightning-v1.8.25-windows-x64-cuda12.9.zip"
  $ZipFile = "$env:TEMP\rwkv-lightning-win-cuda12.9.zip"
  Invoke-WebRequest -Uri $ZipUrl -OutFile $ZipFile
  Expand-Archive -Path $ZipFile -DestinationPath "$Root\bin" -Force
  Remove-Item -Force $ZipFile -ErrorAction SilentlyContinue
}

Write-Host "=== [2/2] Downloading RWKV-7 1.5B Translator W8A16 Weight (1.60 GiB) from $HfRepo ==="
$WeightPath = "$Root\models\rwkv7-g1n-1.5b-translator.w8a16.rwkvq"
if (-not (Test-Path $WeightPath)) {
  $Headers = @{}
  if ($HfToken) { $Headers["Authorization"] = "Bearer $HfToken" }
  $ModelUrl = "$($HfEndpoint.TrimEnd('/'))/$HfRepo/resolve/main/rwkv7-g1n-1.5b-translator.w8a16.rwkvq"
  Write-Host "Fetching $ModelUrl (Tip: set `$env:HF_ENDPOINT='https://hf-mirror.com' in Mainland China) ..."
  try {
    Invoke-WebRequest -Uri $ModelUrl -Headers $Headers -OutFile $WeightPath
  } catch {
    Write-Host "Primary endpoint failed; retrying via https://hf-mirror.com ..."
    $MirrorUrl = "https://hf-mirror.com/$HfRepo/resolve/main/rwkv7-g1n-1.5b-translator.w8a16.rwkvq"
    Invoke-WebRequest -Uri $MirrorUrl -Headers $Headers -OutFile $WeightPath
  }
}

Copy-Item -Force "$Root\scripts\win\service_win.ps1" "$Root\service_win.ps1"
Copy-Item -Force "$Root\scripts\win\start_windows_native.cmd" "$Root\启动RWKV本地翻译后端.cmd"
Copy-Item -Force "$Root\scripts\win\stop_windows_native.cmd" "$Root\关闭RWKV本地翻译后端.cmd"
Write-Host "Setup complete! Run: powershell -ExecutionPolicy Bypass -File .\service_win.ps1 start"
