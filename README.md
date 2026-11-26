# Social Media Studio — Local Multi-Platform Automation Dashboard

Dashboard web lokal berbasis **FastAPI + Playwright + FFmpeg + Gemini Vision** untuk mengelola dan mendistribusikan konten (video, gambar tunggal, maupun carousel) ke banyak akun media sosial dan Story/Status sekaligus — berjalan 100% di mesin lokal tanpa biaya langganan SaaS.

![Social Media Studio — Desktop & Mobile Showcase](showcase/image_1_device_3d/social_media_studio_device_3d_landscape.png)

## Preview Studio

![Social Media Studio — Dark Studio Preview](showcase/image_3_studio/social_media_studio_studio_landscape.jpg)

## Fitur Utama

- **Multi-Account & Profil Chrome Terisolasi**: Mendukung **Facebook**, **Instagram Reels/Post**, **Threads**, **LinkedIn**, **YouTube Shorts**, **TikTok**, **Status Facebook**, **Status Instagram**, dan **Status WhatsApp**. Setiap akun tambahan mendapat direktori profil Chrome terpisah.
- **Caption Studio & AI Gemini Vision (Opsional)**: Preview video/gambar/carousel langsung di browser, kotak caption dinamis khusus akun yang dicentang, default caption kosong, serta generator caption kontekstual berbasis visual media (Gemini Vision).
- **Bulk Scheduler, Content Queue & Kalender Bulanan**: Jadwalkan upload sekali, setiap hari, hari tertentu, atau **Antrean Slot** (1 file/hari otomatis), lengkap dengan tampilan Kalender Bulanan.
- **Auto-Sync Folder / Google Drive**: Pantau folder lokal (misal folder Google Drive Desktop) secara otomatis setiap 15 detik untuk memasukkan media baru ke `inbox/` dan antrean slot.
- **FFmpeg Auto-Processing**: Kompresi otomatis video `>14 MB` untuk Status WhatsApp (`720p H.264 yuv420p`, maks 58 detik) dan ekstraksi keyframe video untuk analisis Gemini Vision.
- **Monitoring, Auto-Archive & Notifikasi WhatsApp**: Progress bar real-time, screenshot verifikasi, 1-klik **Retry Akun Gagal**, auto-archive ke `published/`, dan laporan otomatis ke WhatsApp (Fonnte API / CallMeBot / WhatsApp Web).

## Prasyarat

- **Python 3.10+**
- **Google Chrome** terinstal di komputer
- **FFmpeg** tersedia di `PATH` (atau atur environment variable `FFMPEG_PATH`)
- *(Opsional)* `GEMINI_API_KEY` untuk fitur AI Caption (Gemini Vision)

## Instalasi

```bash
git clone https://github.com/GrayZeus20/social-media_studio.git
cd social-media_studio

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt
playwright install chromium
```

## Menjalankan Dashboard

- **Windows**: klik dua kali `start_dashboard.bat` (otomatis membuka `http://127.0.0.1:8080`).
- **Terminal (Windows / Linux / macOS)**:
  ```bash
  uvicorn dashboard.app:app --host 127.0.0.1 --port 8080
  ```

### Langkah Awal Setelah Dashboard Terbuka
1. Buka tab **Manajemen Akun** → klik **Login Chrome** pada akun yang ingin dihubungkan.
2. Login manual di jendela Chrome yang terbuka (mendukung 2FA / scan QR WhatsApp Web), lalu klik **Selesai Login & Simpan**.
3. Buka tab **Caption Studio**, unggah video/gambar/carousel, centang akun target, lalu klik **Tes Dry-Run** atau **Publish ke Akun Terpilih**.

## Privasi & Keamanan

Semua data sensitif lokal (`browser_profile/`, `browser_profiles/`, `config/accounts_registry.json`, `config/notifications.json`, `config/ai_settings.json`, `config/security.json`, `logs/`, `published/`) sudah dimasukkan ke `.gitignore` agar tidak pernah ikut ter-commit ke repositori.

## Disclaimer

Proyek ini dibuat untuk **kebutuhan pribadi dan edukasi** (*personal & educational use*). Penggunaan automasi browser tunduk pada syarat & ketentuan masing-masing platform media sosial. Gunakan secara wajar dan bertanggung jawab.

## Author & Collaboration

Dibangun oleh **Moh. Dandi January** ([@GrayZeus20](https://github.com/GrayZeus20)).  
Tertarik dengan custom setup, penambahan platform, atau kolaborasi pengembangan? Silakan buka **Issue** di repositori ini atau hubungi langsung melalui profil GitHub.

## License

Dirilis di bawah lisensi [MIT License](LICENSE).
