@echo off
cd /d "%~dp0"

:: Hentikan hanya proses Python dashboard lama (uvicorn / run_silent.py)
powershell -NoProfile -WindowStyle Hidden -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*run_silent.py*' -or $_.CommandLine -like '*dashboard.app:app*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
timeout /t 1 /nobreak >nul

set "PYW=pythonw"
if exist "%~dp0.venv\Scripts\pythonw.exe" (
  set "PYW=%~dp0.venv\Scripts\pythonw.exe"
) else if exist "%~dp0venv\Scripts\pythonw.exe" (
  set "PYW=%~dp0venv\Scripts\pythonw.exe"
) else if exist "%LOCALAPPDATA%\hermes\hermes-agent\venv\Scripts\pythonw.exe" (
  set "PYW=%LOCALAPPDATA%\hermes\hermes-agent\venv\Scripts\pythonw.exe"
)

start "" "%PYW%" "%~dp0dashboard\run_silent.py"
timeout /t 2 /nobreak >nul
start "" "http://127.0.0.1:8080"
exit /b 0
