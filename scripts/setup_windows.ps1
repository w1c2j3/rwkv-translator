# One-click Pure Native Windows setup for RWKV-7 1.5B (W8A16) Browser & Manga Translator (v1.1.0)
param(
  [string]$HfRepo = $(if ($env:HF_REPO) { $env:HF_REPO } else { "RWKV-OpenWorks/RWKV7-1.5B-Translator" }),
  [string]$HfToken = $env:HF_TOKEN,
  [string]$HfEndpoint = $(if ($env:HF_ENDPOINT) { $env:HF_ENDPOINT } else { "https://huggingface.co" }),
  [switch]$SkipMangaVision
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
New-Item -ItemType Directory -Force -Path "$Root\bin", "$Root\models", "$Root\models\manga_vision", "$Root\logs", "$Root\data" | Out-Null

function Download-HfFile {
  param([string]$RepoPath, [string]$OutFile, [hashtable]$Headers)
  if (Test-Path $OutFile) { return }
  $PrimaryUrl = "$($HfEndpoint.TrimEnd('/'))/$RepoPath"
  try {
    Invoke-WebRequest -Uri $PrimaryUrl -Headers $Headers -OutFile $OutFile
  } catch {
    Write-Host "  Primary endpoint failed; retrying via https://hf-mirror.com ..."
    $MirrorUrl = "https://hf-mirror.com/$RepoPath"
    Invoke-WebRequest -Uri $MirrorUrl -Headers $Headers -OutFile $OutFile
  }
}

Write-Host "=== [1/3] Downloading Prebuilt Windows CUDA Engine (rwkv_lighting_cuda v1.8.25) ==="
$ExeFound = Get-ChildItem -Path "$Root\bin" -Recurse -Filter "rwkv_lighting_cuda.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $ExeFound) {
  $ZipUrl = "https://github.com/w1c2j3/rwkv_lightning_cuda/releases/download/v1.8.25/rwkv-lightning-v1.8.25-windows-x64-cuda12.9.zip"
  $ZipFile = "$env:TEMP\rwkv-lightning-win-cuda12.9.zip"
  Invoke-WebRequest -Uri $ZipUrl -OutFile $ZipFile
  Expand-Archive -Path $ZipFile -DestinationPath "$Root\bin" -Force
  Remove-Item -Force $ZipFile -ErrorAction SilentlyContinue
}

Write-Host "=== [2/3] Downloading RWKV-7 1.5B Translator W8A16 Weight (1.60 GiB) from $HfRepo ==="
$Headers = @{}
if ($HfToken) { $Headers["Authorization"] = "Bearer $HfToken" }
$WeightPath = "$Root\models\rwkv7-g1n-1.5b-translator.w8a16.rwkvq"
if (-not (Test-Path $WeightPath)) {
  Write-Host "  Fetching W8A16 weight (Tip: set `$env:HF_ENDPOINT='https://hf-mirror.com' in Mainland China) ..."
  Download-HfFile -RepoPath "$HfRepo/resolve/main/rwkv7-g1n-1.5b-translator.w8a16.rwkvq" -OutFile $WeightPath -Headers $Headers
}

if (-not $SkipMangaVision) {
  Write-Host "=== [3/3] Setting up v1.1 Manga Bubble Detector & Japanese/English ONNX OCR (0 MiB Extra VRAM) ==="
  $PyCmd = Get-Command python -ErrorAction SilentlyContinue
  if ($PyCmd) {
    & $PyCmd.Source -m pip install --quiet --upgrade onnxruntime pillow numpy rapidocr_onnxruntime
  } else {
    Write-Warning "Python not found on PATH; install Python 3.10+ and run: pip install onnxruntime pillow numpy rapidocr_onnxruntime"
  }
  $VisionFiles = @(
    @{ Repo = "ogkalu/comic-text-and-bubble-detector/resolve/main/detector_int8.onnx"; Out = "$Root\models\manga_vision\detector_int8.onnx" },
    @{ Repo = "l0wgear/manga-ocr-2025-onnx/resolve/main/encoder_model.onnx"; Out = "$Root\models\manga_vision\encoder_model.onnx" },
    @{ Repo = "l0wgear/manga-ocr-2025-onnx/resolve/main/decoder_model.onnx"; Out = "$Root\models\manga_vision\decoder_model.onnx" },
    @{ Repo = "l0wgear/manga-ocr-2025-onnx/resolve/main/vocab.txt"; Out = "$Root\models\manga_vision\vocab.txt" }
  )
  foreach ($vf in $VisionFiles) {
    if (-not (Test-Path $vf.Out)) {
      Write-Host "  Fetching $(Split-Path -Leaf $vf.Out) ..."
      Download-HfFile -RepoPath $vf.Repo -OutFile $vf.Out -Headers $Headers
    }
  }
}

Copy-Item -Force "$Root\scripts\win\service_win.ps1" "$Root\service_win.ps1"
Copy-Item -Force "$Root\scripts\win\start_windows_native.cmd" "$Root\启动RWKV本地翻译后端.cmd"
Copy-Item -Force "$Root\scripts\win\stop_windows_native.cmd" "$Root\关闭RWKV本地翻译后端.cmd"
Write-Host "Setup complete! Run: powershell -ExecutionPolicy Bypass -File .\service_win.ps1 start"
