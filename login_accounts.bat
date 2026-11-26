@echo off
title Login Manual Akun Medsos (FB, IG, Threads)
cd /d "%~dp0"

set "PY=python"
if exist "%~dp0.venv\Scripts\python.exe" (
  set "PY=%~dp0.venv\Scripts\python.exe"
) else if exist "%~dp0venv\Scripts\python.exe" (
  set "PY=%~dp0venv\Scripts\python.exe"
) else if exist "%LOCALAPPDATA%\hermes\hermes-agent\venv\Scripts\python.exe" (
  set "PY=%LOCALAPPDATA%\hermes\hermes-agent\venv\Scripts\python.exe"
)

"%PY%" scripts\login_accounts.py
pause
