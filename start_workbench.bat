@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [ERROR] .venv not found. Run these commands in this folder first:
  echo     python -m venv .venv
  echo     .venv\Scripts\python.exe -m pip install -r requirements.txt
  pause
  exit /b 1
)

rem Force UTF-8 output so symbols like check marks / emoji do not crash GBK console
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

echo Starting A-Share Quant Workbench: http://127.0.0.1:8765
echo Press Ctrl+C or close this window to stop.
"%PY%" app.py
if errorlevel 1 (
  echo.
  echo [ERROR] Server exited abnormally. See log above ^(if port 8765 is in use, close the other window^).
  pause
)
endlocal