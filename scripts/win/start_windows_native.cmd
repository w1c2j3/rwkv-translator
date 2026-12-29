@echo off
setlocal
chcp 65001 >nul
title RWKV-7 1.5B (W8A16) Native Windows Translation Stack (:18080)

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
if not exist "%ROOT%\server\gateway.py" (
  for %%I in ("%ROOT%\..\..") do set "ROOT=%%~fI"
)

set "CUDA_EXE=%ROOT%\bin\bundle\rwkv_lighting_cuda.exe"
if not exist "%CUDA_EXE%" set "CUDA_EXE=%ROOT%\bin\rwkv_lighting_cuda.exe"
set "MODEL=%ROOT%\models\rwkv7-g1n-1.5b-translator.w8a16.rwkvq"
set "VOCAB=%ROOT%\assets\rwkv_vocab_v20230424.txt"

set "PY_EXE="
where python >nul 2>&1 && set "PY_EXE=python"
if "%PY_EXE%"=="" if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if "%PY_EXE%"=="" if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if "%PY_EXE%"=="" set "PY_EXE=python"

if not exist "%CUDA_EXE%" (
  echo [ERROR] Missing %CUDA_EXE%
  echo Run: powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
  pause
  exit /b 1
)
if not exist "%MODEL%" (
  echo [ERROR] Missing %MODEL%
  echo Run: powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
  pause
  exit /b 1
)

if not exist "%ROOT%\data" mkdir "%ROOT%\data"
if not exist "%ROOT%\logs" mkdir "%ROOT%\logs"

echo [1/2] Starting Native Windows RWKV-7 W8A16 CUDA Engine on 127.0.0.1:18060 ...
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:18060/v1/models' -TimeoutSec 1; exit 0 } catch { exit 1 }"
if errorlevel 1 (
  start "RWKV-7 CUDA Engine (:18060)" /MIN "%CUDA_EXE%" --model-path "%MODEL%" --vocab-path "%VOCAB%" --wkv32 --host 127.0.0.1 --port 18060 --state-db-path "%ROOT%\data\rwkv_sessions.db"
  powershell -NoProfile -Command "for ($i=1; $i -le 45; $i++) { try { $null = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:18060/v1/models' -TimeoutSec 1; Write-Host ('  -> CUDA Engine READY in ' + $i + 's'); exit 0 } catch { Start-Sleep -Seconds 1 } }; Write-Host '  -> [WARN] Still warming up...'; exit 0"
) else (
  echo   -^> CUDA Engine already listening on 127.0.0.1:18060
)

echo [2/2] Starting RWKV-7 Universal Translation Gateway v1.0 on http://127.0.0.1:18080 ...
echo       Endpoints: /v1/translate/batch (Extension) ^| /v2/translate (DeepL/Zotero) ^| /v1/chat/completions (OpenAI)
"%PY_EXE%" "%ROOT%\server\gateway.py" --host 127.0.0.1 --port 18080 --backend "http://127.0.0.1:18060" --feedback "%ROOT%\data\feedback.jsonl" --cache-db "%ROOT%\data\translation_cache.db"
pause
