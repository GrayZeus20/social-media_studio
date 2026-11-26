@echo off
setlocal enabledelayedexpansion
title n8n Social Media Automation (FB + IG + Threads)

echo =======================================================
echo   STARTING N8N AUTOMATION (FACEBOOK, IG ^& THREADS)
echo =======================================================
echo.

if exist ".env" (
    echo [OK] Memuat variabel lingkungan dari .env...
    for /f "usebackq eol=# tokens=1,* delims==" %%a in (".env") do (
        if not "%%a"=="" set "%%a=%%b"
    )
) else (
    echo [INFO] File .env belum ditemukan. Jalankan: python scripts/setup_credentials.py
)

set N8N_BLOCK_ENV_ACCESS_IN_NODE=false

echo.
echo n8n Editor : http://localhost:5678
echo Workflow   : workflows\meta_fb_ig_threads_pipeline.json
echo.
echo Catatan Telegram Webhook:
echo Jika memakai tombol konfirmasi Telegram, jalankan tunnel di terminal lain:
echo   ngrok http 5678   (atau cloudflared tunnel --url http://localhost:5678)
echo.
where fnm >nul 2>&1
if %errorlevel%==0 (
    echo [OK] Menjalankan n8n menggunakan Node 22 LTS via fnm...
    fnm exec --using=22 -- npx.cmd n8n
) else (
    npx n8n
)
pause
