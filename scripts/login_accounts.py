"""
Manual Login Session Manager for Facebook, Instagram, and Threads.
Opens a persistent Chromium browser profile so you can log in once manually
(including 2FA/OTP). Sessions are saved locally in browser_profile/ and
automatically detected for n8n auto-upload.

Run: python scripts/login_accounts.py
     python scripts/login_accounts.py --check   (verify sessions headlessly)
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PROFILE_DIR = os.path.join(BASE_DIR, "browser_profile")
ACCOUNTS_FILE = os.path.join(BASE_DIR, "config", "accounts.json")

PLATFORMS = {
    "facebook": {
        "url": "https://www.facebook.com/",
        "cookie_domain": "facebook.com",
        "auth_cookies": ["c_user", "xs"],
        "label": "Facebook",
    },
    "instagram": {
        "url": "https://www.instagram.com/",
        "cookie_domain": "instagram.com",
        "auth_cookies": ["sessionid", "ds_user_id"],
        "label": "Instagram",
    },
    "threads": {
        "url": "https://www.threads.com/",
        "cookie_domain": "threads",
        "auth_cookies": ["sessionid", "ds_user_id", "ig_did"],
        "label": "Threads",
    },
    "youtube": {
        "url": "https://studio.youtube.com/",
        "cookie_domain": "youtube.com",
        "auth_cookies": ["SAPISID", "__Secure-3PAPISID", "SID", "LOGIN_INFO"],
        "label": "YouTube Shorts",
    },
    "tiktok": {
        "url": "https://www.tiktok.com/tiktokstudio/upload",
        "cookie_domain": "tiktok.com",
        "auth_cookies": ["sessionid", "sid_tt", "sessionid_ss"],
        "label": "TikTok",
    },
    "linkedin": {
        "url": "https://www.linkedin.com/feed/",
        "cookie_domain": "linkedin.com",
        "auth_cookies": ["li_at"],
        "label": "LinkedIn",
    },
    "fb_story": {
        "url": "https://www.facebook.com/stories/create",
        "cookie_domain": "facebook.com",
        "auth_cookies": ["c_user", "xs"],
        "label": "Status Facebook",
    },
    "ig_story": {
        "url": "https://www.instagram.com/",
        "cookie_domain": "instagram.com",
        "auth_cookies": ["sessionid", "ds_user_id"],
        "label": "Status Instagram",
    },
    "wa_status": {
        "url": "https://web.whatsapp.com/",
        "cookie_domain": "whatsapp.com",
        "auth_cookies": [],
        "label": "Status WhatsApp",
    },
}


def _is_wa_web_logged_in(profile_dir: str) -> bool:
    """Checks if WhatsApp Web has an active IndexedDB session in `profile_dir`."""
    if not profile_dir:
        return False
    idb_dir = os.path.join(profile_dir, "Default", "IndexedDB", "https_web.whatsapp.com_0.indexeddb.leveldb")
    if not os.path.isdir(idb_dir):
        return False
    try:
        total_bytes = sum(
            os.path.getsize(os.path.join(idb_dir, f))
            for f in os.listdir(idb_dir)
            if os.path.isfile(os.path.join(idb_dir, f))
        )
        return total_bytes > 200_000
    except Exception:
        return False


def detect_sessions_from_cookies(cookies: list, profile_dir: str = "") -> dict:
    """Checks Playwright cookies (and WhatsApp Web IndexedDB) to determine which platforms are logged in."""
    status = {}
    for key, cfg in PLATFORMS.items():
        domain_key = cfg["cookie_domain"]
        matched = {
            c["name"]
            for c in cookies
            if domain_key in c.get("domain", "").lower() and c.get("value")
        }
        if key in ("facebook", "fb_story"):
            is_logged_in = "c_user" in matched and "xs" in matched
        elif key in ("instagram", "ig_story"):
            is_logged_in = "sessionid" in matched or "ds_user_id" in matched
        elif key == "threads":
            is_logged_in = "sessionid" in matched or "ds_user_id" in matched
        elif key == "youtube":
            is_logged_in = bool(matched & {"SAPISID", "__Secure-3PAPISID", "SID", "LOGIN_INFO"})
        elif key == "tiktok":
            is_logged_in = bool(matched & {"sessionid", "sid_tt", "sessionid_ss"})
        elif key == "linkedin":
            is_logged_in = "li_at" in matched
        elif key == "wa_status":
            is_logged_in = _is_wa_web_logged_in(profile_dir)
        else:
            is_logged_in = False
        status[key] = is_logged_in
    return status


def update_accounts_json(session_status: dict):
    """Updates config/accounts.json with detected browser login status."""
    if not os.path.exists(ACCOUNTS_FILE):
        return
    try:
        with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        accs = data.get("accounts", {})
        placeholders = {"", "Belum Login", "Belum Terhubung", "Sesi Browser Aktif"}
        for key, is_conn in session_status.items():
            if key in accs:
                accs[key]["connected"] = is_conn
                accs[key]["auth_type"] = "Browser Session (Manual Login)"
                id_field = "page_name" if key == "facebook" else ("channel_name" if key == "youtube" else "username")
                current_val = str(accs[key].get(id_field) or "").strip()
                if current_val in placeholders:
                    accs[key][id_field] = "Sesi Browser Aktif" if is_conn else "Belum Login"

        settings = data.get("settings", {})
        settings["upload_mode"] = "browser_session"
        data["settings"] = settings

        with open(ACCOUNTS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"[Warn] Gagal memperbarui accounts.json: {e}")


def _find_native_chrome() -> str | None:
    """Finds a genuine installed Chrome/Edge executable to avoid Playwright CDP/iframe blocks (e.g. Arkose Labs)."""
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return shutil.which("chrome") or shutil.which("google-chrome") or shutil.which("msedge")


def _launch_browser_context(playwright, profile_dir: str = PROFILE_DIR, headless: bool = True):
    """Launches persistent context using real Chrome (preferred for Meta sites) with Chromium fallback."""
    launch_kwargs = {
        "user_data_dir": profile_dir,
        "headless": headless,
        "ignore_default_args": ["--enable-automation"],
        "args": [
            "--start-maximized",
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
        ],
        "no_viewport": not headless,
    }
    try:
        context = playwright.chromium.launch_persistent_context(channel="chrome", **launch_kwargs)
    except Exception:
        context = playwright.chromium.launch_persistent_context(**launch_kwargs)

    context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
    return context


def run_manual_login(
    check_only: bool = False,
    profile_dir: str = PROFILE_DIR,
    open_platforms: list | None = None,
    open_whatsapp: bool = False,
    update_legacy: bool = True,
):
    os.makedirs(profile_dir, exist_ok=True)
    target_keys = (
        ["facebook", "instagram", "threads", "youtube", "tiktok", "linkedin"]
        if open_platforms is None
        else [k for k in open_platforms if k in PLATFORMS]
    )
    urls = [PLATFORMS[k]["url"] for k in target_keys]
    if open_whatsapp:
        urls.append("https://web.whatsapp.com/")
    if not urls:
        urls = [PLATFORMS["facebook"]["url"]]

    if not check_only:
        native_browser = _find_native_chrome()
        print("\n" + "=" * 68)
        print("🔐 LOGIN MANUAL AKUN (CHROME MURNI)")
        print("=" * 68)
        print(f"Profil  : {profile_dir}")
        tab_names = list(target_keys) + (["WhatsApp Web"] if open_whatsapp else [])
        print(f"Tab     : {', '.join(tab_names)}")
        print("1. Silakan login ke akun Anda di jendela Chrome yang terbuka (termasuk 2FA/QR).")
        if native_browser:
            print("2. Setelah selesai login, TUTUP jendela Chrome tersebut terlebih dahulu.")
            print("3. Lalu tekan [ENTER] di terminal ini untuk menyimpan & memverifikasi sesi.")
            print("=" * 68 + "\n")

            proc = subprocess.Popen(
                [
                    native_browser,
                    f"--user-data-dir={profile_dir}",
                    "--new-window",
                    "--disable-background-mode",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--start-maximized",
                    *urls,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            try:
                input("Setelah selesai login, tutup jendela Chrome (atau langsung tekan [ENTER] di sini)... ")
            except EOFError:
                pass

            # Gracefully close lingering background Chrome process for THIS isolated profile only
            if proc.poll() is None:
                print("Menutup proses background Chrome profil ini agar sesi tersimpan rapi...")
                try:
                    proc.terminate()
                    proc.wait(timeout=4)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=3)
                    except Exception:
                        pass
            time.sleep(1.5)
        else:
            print("2. Setelah selesai login, tekan [ENTER] di terminal ini untuk menyimpan sesi.")
            print("=" * 68 + "\n")
            with sync_playwright() as p:
                context = _launch_browser_context(p, profile_dir=profile_dir, headless=False)
                pages = context.pages
                for idx, u in enumerate(urls):
                    pg = pages[0] if idx == 0 and pages else context.new_page()
                    pg.goto(u, wait_until="domcontentloaded")
                try:
                    input("Tekan [ENTER] di sini setelah Anda selesai login di browser... ")
                except EOFError:
                    pass
                cookies = context.cookies()
                session_status = detect_sessions_from_cookies(cookies, profile_dir=profile_dir)
                context.close()
            if update_legacy and os.path.abspath(profile_dir) == os.path.abspath(PROFILE_DIR) and target_keys:
                update_accounts_json(session_status)
            _print_summary(session_status, profile_dir, target_keys or list(PLATFORMS.keys()))
            return

    # If WhatsApp-only login, no social media cookie table is needed
    if open_whatsapp and not target_keys:
        print("\n" + "=" * 68)
        print("✅ SESI PROFIL WHATSAPP WEB TERSIMPAN")
        print("=" * 68)
        print(f"Profil: {profile_dir}")
        print("Kembali ke Dashboard -> Manajemen Akun -> klik 'Kirim Tes WA'.\n")
        return

    # Verify cookies headlessly from the saved profile
    try:
        with sync_playwright() as p:
            context = _launch_browser_context(p, profile_dir=profile_dir, headless=True)
            cookies = context.cookies()
            session_status = detect_sessions_from_cookies(cookies, profile_dir=profile_dir)
            context.close()
    except Exception as e:
        print(f"\n[Warn] Gagal verifikasi cookie otomatis ({e}). Pastikan semua jendela Chrome profil ini sudah ditutup, lalu klik 'Cek Semua Sesi' di Dashboard.\n")
        return

    if update_legacy and os.path.abspath(profile_dir) == os.path.abspath(PROFILE_DIR):
        update_accounts_json(session_status)
    _print_summary(session_status, profile_dir, target_keys or list(PLATFORMS.keys()))


def _print_summary(session_status: dict, profile_dir: str = PROFILE_DIR, only_keys: list | None = None):
    keys_to_show = only_keys or list(PLATFORMS.keys())
    print("\n" + "=" * 68)
    print("📊 HASIL DETEKSI SESI LOGIN BROWSER")
    print("=" * 68)
    for key in keys_to_show:
        cfg = PLATFORMS.get(key)
        if not cfg:
            continue
        badge = "✅ TERHUBUNG" if session_status.get(key) else "⚪ BELUM LOGIN"
        print(f"  {badge:<16} | {cfg['label']}")
    print("=" * 68)
    print(f"Profil sesi tersimpan di: {profile_dir}")
    print("Kembali ke Dashboard dan klik 'Cek Semua Sesi' untuk sinkronisasi.\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Manual Login Session Manager for Social Media Platforms")
    parser.add_argument("--check", action="store_true", help="Verify saved sessions headlessly")
    parser.add_argument("--check-json", action="store_true", help="Verify saved sessions headlessly and print ===SESS_JSON==={...}")
    parser.add_argument("--profile-dir", default=PROFILE_DIR, help="Path to persistent Chrome profile directory")
    parser.add_argument("--platforms", default="facebook,instagram,threads,youtube,tiktok,linkedin", help="Comma-separated platforms to open")
    parser.add_argument("--whatsapp", action="store_true", help="Also open WhatsApp Web tab for notifications")
    parser.add_argument("--no-legacy-update", action="store_true", help="Do not overwrite legacy config/accounts.json")
    parser.add_argument("--pause", action="store_true", help="Wait for ENTER before closing console window")
    args = parser.parse_args()

    if args.check_json:
        pdir = os.path.abspath(args.profile_dir)
        os.makedirs(pdir, exist_ok=True)
        with sync_playwright() as p:
            ctx = _launch_browser_context(p, profile_dir=pdir, headless=True)
            st = detect_sessions_from_cookies(ctx.cookies(), profile_dir=pdir)
            ctx.close()
        print("===SESS_JSON===" + json.dumps(st))
        sys.exit(0)

    plat_list = [x.strip().lower() for x in args.platforms.split(",") if x.strip()]
    run_manual_login(
        check_only=args.check,
        profile_dir=os.path.abspath(args.profile_dir),
        open_platforms=plat_list,
        open_whatsapp=args.whatsapp,
        update_legacy=not args.no_legacy_update,
    )
    if args.pause:
        try:
            input("Tekan [ENTER] untuk menutup jendela ini... ")
        except EOFError:
            pass
