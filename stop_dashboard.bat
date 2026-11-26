@echo off
:: Hentikan hanya proses Python Social Media Studio Dashboard (run_silent.py / uvicorn)
powershell -NoProfile -WindowStyle Hidden -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*run_silent.py*' -or $_.CommandLine -like '*dashboard.app:app*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
exit /b 0
