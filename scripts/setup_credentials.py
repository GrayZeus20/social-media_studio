"""
Jarvis Social Media Automation — Meta (FB, IG, Threads) Credential Setup Wizard
Panduan interaktif untuk mengkonfigurasi:
  1. Telegram Bot (notifikasi & konfirmasi caption sebelum upload)
  2. Facebook Page + Instagram Reels (1 Meta Access Token -> auto-detect Page & IG)
  3. Threads API (Threads Access Token -> auto-detect User ID & username)
  4. Cloudinary (hosting URL HTTPS sementara yang wajib untuk IG Reels & Threads)
  5. Folder Inbox Video

Jalankan: python scripts/setup_credentials.py
"""

import getpass
import json
import os
import sys
import urllib.parse
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

CONFIG_DIR = os.path.join(os.path.dirname(__file__), "..", "config")
ENV_FILE = os.path.join(os.path.dirname(__file__), "..", ".env")
ACCOUNTS_FILE = os.path.join(CONFIG_DIR, "accounts.json")

CYAN = "\033[96m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
BOLD = "\033[1m"
RESET = "\033[0m"


def header():
    print(f"\n{BOLD}{CYAN}╔════════════════════════════════════════════════════════╗")
    print("║  🤖 SOCIAL MEDIA SETUP — FB, INSTAGRAM & THREADS      ║")
    print(f"╚════════════════════════════════════════════════════════╝{RESET}\n")


def step(n, title):
    print(f"\n{BOLD}{YELLOW}── Step {n}: {title} ─────────────────────────────────{RESET}")


def success(msg):
    print(f"{GREEN}✅ {msg}{RESET}")


def warn(msg):
    print(f"{YELLOW}⚠️  {msg}{RESET}")


def info(msg):
    print(f"{CYAN}ℹ️  {msg}{RESET}")


def prompt_secret(prompt_text):
    """Prompts for sensitive input using getpass with input fallback."""
    try:
        val = getpass.getpass(prompt_text).strip()
        if val:
            return val
    except Exception:
        pass
    return input(prompt_text).strip()


def _http_get_json(url, timeout=8):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def setup_telegram():
    step(1, "Telegram Bot (Brief & Konfirmasi Caption)")
    print("""
Cara mendapatkan Telegram Bot Token & Chat ID:
  1. Cari @BotFather di Telegram -> kirim /newbot -> salin TOKEN
  2. Kirim /start ke bot Anda
  3. Buka: https://api.telegram.org/bot<TOKEN>/getUpdates -> ambil chat.id
""")
    token = prompt_secret("Masukkan Telegram Bot TOKEN (kosongi jika skip): ")
    if not token:
        warn("Telegram dilewati.")
        return None, None

    chat_id = input("Masukkan Telegram Chat ID: ").strip()
    try:
        data = _http_get_json(f"https://api.telegram.org/bot{token}/getMe")
        if data.get("ok"):
            success(f"Bot Telegram terverifikasi: @{data['result'].get('username')}")
        else:
            warn("Token Telegram tidak valid.")
    except Exception as e:
        warn(f"Tidak bisa verifikasi Telegram: {e}")

    return token, chat_id


def setup_meta_fb_ig():
    step(2, "Facebook Page & Instagram Reels (Meta Graph API)")
    print("""
Cara mendapatkan Meta User Access Token (1 token untuk FB Page + IG Reels):
  1. Buka https://developers.facebook.com/tools/explorer/
  2. Pilih App Anda (tipe Business) -> Generate Access Token
  3. Centang izin: pages_show_list, pages_read_engagement, pages_manage_posts,
     instagram_basic, instagram_content_publish
  4. (Disarankan) Tukar ke Long-Lived Token (60 hari) di Access Token Debugger.
""")
    meta_token = prompt_secret("Masukkan Meta Access Token (kosongi jika skip): ")
    if not meta_token:
        warn("Facebook & Instagram dilewati.")
        return {}

    result = {"META_ACCESS_TOKEN": meta_token}

    # Auto-detect Facebook Page + connected Instagram Business Account
    try:
        fields = urllib.parse.quote("id,name,access_token,instagram_business_account{id,username}")
        url = f"https://graph.facebook.com/v21.0/me/accounts?fields={fields}&access_token={urllib.parse.quote(meta_token)}"
        data = _http_get_json(url)
        pages = data.get("data", [])
        if pages:
            print("\nDitemukan Facebook Page yang terhubung:")
            for idx, p in enumerate(pages, 1):
                ig_info = p.get("instagram_business_account") or {}
                ig_label = f" | IG: @{ig_info.get('username')}" if ig_info.get("username") else " | IG: belum terhubung ke Page"
                print(f"  [{idx}] {p.get('name')} (Page ID: {p.get('id')}){ig_label}")

            choice = input(f"\nPilih nomor Page [1]: ").strip()
            pick_idx = int(choice) - 1 if choice.isdigit() and 1 <= int(choice) <= len(pages) else 0
            selected = pages[pick_idx]

            result["FB_PAGE_ID"] = selected.get("id", "")
            result["FB_PAGE_NAME"] = selected.get("name", "")
            result["FB_PAGE_ACCESS_TOKEN"] = selected.get("access_token", meta_token)
            success(f"Facebook Page terhubung: {result['FB_PAGE_NAME']} ({result['FB_PAGE_ID']})")

            ig_acc = selected.get("instagram_business_account")
            if ig_acc and ig_acc.get("id"):
                result["IG_USER_ID"] = ig_acc["id"]
                result["IG_USERNAME"] = f"@{ig_acc.get('username', 'connected')}"
                success(f"Instagram Reels terhubung: {result['IG_USERNAME']} ({result['IG_USER_ID']})")
            else:
                warn("Instagram Business/Creator belum tertaut ke Facebook Page ini.")
                manual_ig = input("Masukkan IG_USER_ID manual (atau Enter untuk skip): ").strip()
                if manual_ig:
                    result["IG_USER_ID"] = manual_ig
                    result["IG_USERNAME"] = manual_ig
        else:
            warn("Tidak ada Facebook Page ditemukan di token ini. Anda bisa input manual.")
    except Exception as e:
        warn(f"Auto-detect Meta gagal ({e}). Lanjut ke input manual.")

    if not result.get("FB_PAGE_ID"):
        fb_id = input("Masukkan FB_PAGE_ID manual (kosongi jika skip): ").strip()
        if fb_id:
            result["FB_PAGE_ID"] = fb_id
            result["FB_PAGE_ACCESS_TOKEN"] = meta_token
            result["FB_PAGE_NAME"] = f"Page {fb_id}"

    if not result.get("IG_USER_ID"):
        ig_id = input("Masukkan IG_USER_ID manual (kosongi jika skip): ").strip()
        if ig_id:
            result["IG_USER_ID"] = ig_id
            result["IG_USERNAME"] = f"IG {ig_id}"

    return result


def setup_threads():
    step(3, "Threads API (Meta)")
    print("""
Cara mendapatkan Threads Access Token:
  1. Di Meta for Developers -> App yang sama -> Add Use Case: "Access the Threads API"
  2. Aktifkan izin: threads_basic, threads_content_publish
  3. Generate Threads User Access Token dari Threads API Explorer / OAuth.
""")
    threads_token = prompt_secret("Masukkan Threads Access Token (kosongi jika skip): ")
    if not threads_token:
        warn("Threads dilewati.")
        return {}

    result = {"THREADS_ACCESS_TOKEN": threads_token}
    try:
        url = f"https://graph.threads.net/v1.0/me?fields=id,username&access_token={urllib.parse.quote(threads_token)}"
        data = _http_get_json(url)
        if data.get("id"):
            result["THREADS_USER_ID"] = data["id"]
            result["THREADS_USERNAME"] = f"@{data.get('username', data['id'])}"
            success(f"Threads terverifikasi: {result['THREADS_USERNAME']} ({result['THREADS_USER_ID']})")
    except Exception as e:
        warn(f"Auto-detect Threads gagal ({e}).")
        manual_id = input("Masukkan THREADS_USER_ID manual (kosongi jika skip): ").strip()
        if manual_id:
            result["THREADS_USER_ID"] = manual_id
            result["THREADS_USERNAME"] = f"Threads {manual_id}"

    return result


def setup_cloudinary():
    step(4, "Cloudinary (Hosting URL HTTPS Sementara untuk IG & Threads)")
    print("""
Instagram Reels & Threads API WAJIB menerima URL video HTTPS publik (tidak bisa upload file lokal langsung).
Cloudinary Free Tier sangat stabil untuk ini:
  1. Daftar gratis di https://cloudinary.com
  2. Salin Cloud Name dari Dashboard
  3. Masuk Settings -> Upload -> Upload Presets -> Add Upload Preset (Signing Mode: Unsigned)
""")
    cloud_name = input("Cloudinary Cloud Name (kosongi jika skip): ").strip()
    if not cloud_name:
        warn("Cloudinary dilewati. Pastikan Anda mengisi CLOUDINARY_* sebelum menjalankan workflow Meta.")
        return None, None

    preset = input("Cloudinary Unsigned Upload Preset: ").strip()
    success(f"Cloudinary dikonfigurasi: {cloud_name}")
    return cloud_name, preset


def setup_watch_dir():
    step(5, "Folder Pantau (Inbox Video)")
    default_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "inbox"))
    watch_dir = input(f"Folder inbox video [{default_dir}]: ").strip() or default_dir
    os.makedirs(watch_dir, exist_ok=True)
    success(f"Folder inbox: {os.path.abspath(watch_dir)}")
    return watch_dir


def ensure_gitignore():
    gitignore_path = os.path.join(os.path.dirname(__file__), "..", ".gitignore")
    patterns = [".env", ".env.*", "*.key", "node_modules/", ".n8n_data/"]
    existing = set()
    if os.path.exists(gitignore_path):
        try:
            with open(gitignore_path, "r", encoding="utf-8") as f:
                existing = {line.strip() for line in f if line.strip() and not line.startswith("#")}
        except Exception:
            pass
    to_add = [p for p in patterns if p not in existing]
    if to_add:
        with open(gitignore_path, "a", encoding="utf-8") as f:
            f.write("\n# Sensitive and generated files\n")
            for p in to_add:
                f.write(f"{p}\n")
        success(".gitignore diverifikasi & diamankan.")


def write_env(updates: dict):
    """Safely merges new environment variables into .env without wiping existing ones."""
    ensure_gitignore()
    existing_vars = {}
    if os.path.exists(ENV_FILE):
        try:
            with open(ENV_FILE, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        existing_vars[k.strip()] = v.strip()
        except Exception:
            pass

    for k, v in updates.items():
        if v:
            existing_vars[k] = str(v)
    existing_vars.setdefault("N8N_PORT", "5678")

    lines = [
        "# Jarvis Social Media Automation — Environment Variables (FB, IG, Threads)",
        "# Diperbarui oleh setup_credentials.py",
        ""
    ]
    for k, v in existing_vars.items():
        lines.append(f"{k}={v}")

    with open(ENV_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    success(f".env disimpan aman ke: {os.path.abspath(ENV_FILE)}")


def update_accounts(meta_res: dict, threads_res: dict, telegram_ok: bool, cloudinary_ok: bool):
    """Updates config/accounts.json with verified connection status (no secrets stored)."""
    try:
        with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        accs = data.get("accounts", {})
        if "facebook" in accs and meta_res.get("FB_PAGE_ID"):
            accs["facebook"]["connected"] = True
            accs["facebook"]["page_name"] = meta_res.get("FB_PAGE_NAME", accs["facebook"]["page_name"])
        if "instagram" in accs and meta_res.get("IG_USER_ID"):
            accs["instagram"]["connected"] = True
            accs["instagram"]["username"] = meta_res.get("IG_USERNAME", accs["instagram"]["username"])
        if "threads" in accs and threads_res.get("THREADS_USER_ID"):
            accs["threads"]["connected"] = True
            accs["threads"]["username"] = threads_res.get("THREADS_USERNAME", accs["threads"]["username"])

        settings = data.get("settings", {})
        if telegram_ok:
            settings["telegram_configured"] = True
            settings["review_channel"] = "telegram"
        if cloudinary_ok:
            settings["cloudinary_configured"] = True

        with open(ACCOUNTS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

        success("config/accounts.json diperbarui.")
    except Exception as e:
        warn(f"Tidak bisa update accounts.json: {e}")


def main():
    header()
    os.makedirs(CONFIG_DIR, exist_ok=True)

    tg_token, tg_chat = setup_telegram()
    meta_res = setup_meta_fb_ig()
    threads_res = setup_threads()
    cloud_name, cloud_preset = setup_cloudinary()
    watch_dir = setup_watch_dir()

    env_updates = {
        "TELEGRAM_BOT_TOKEN": tg_token,
        "TELEGRAM_CHAT_ID": tg_chat,
        "META_ACCESS_TOKEN": meta_res.get("META_ACCESS_TOKEN"),
        "FB_PAGE_ID": meta_res.get("FB_PAGE_ID"),
        "FB_PAGE_ACCESS_TOKEN": meta_res.get("FB_PAGE_ACCESS_TOKEN"),
        "IG_USER_ID": meta_res.get("IG_USER_ID"),
        "THREADS_ACCESS_TOKEN": threads_res.get("THREADS_ACCESS_TOKEN"),
        "THREADS_USER_ID": threads_res.get("THREADS_USER_ID"),
        "CLOUDINARY_CLOUD_NAME": cloud_name,
        "CLOUDINARY_UPLOAD_PRESET": cloud_preset,
        "N8N_WATCH_DIR": watch_dir.replace("\\", "/"),
    }

    step(6, "Menyimpan Konfigurasi")
    write_env(env_updates)
    update_accounts(
        meta_res,
        threads_res,
        telegram_ok=bool(tg_token and tg_chat),
        cloudinary_ok=bool(cloud_name and cloud_preset),
    )

    print(f"""
{BOLD}{GREEN}🎉 Setup FB, IG & Threads selesai!{RESET}
Langkah berikutnya:
  1. Cek status akun: python scripts/account_manager.py
  2. Jalankan n8n:    start_n8n.bat
  3. Import workflow: workflows/meta_fb_ig_threads_pipeline.json
  4. Drop 1 video .mp4 ke folder inbox/ -> cek brief di Telegram!
""")


if __name__ == "__main__":
    main()
