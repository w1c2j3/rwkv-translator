@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0service_win.ps1" stop
timeout /t 2 >nul
