"""
Connected Accounts & Review Manager for Social Media Multi-Upload.
Focus Phase 1: Facebook Page, Instagram Reels, and Threads.
Displays active social media accounts, credential health, and approval queue brief.
"""

import os
import sys
import json

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

CONFIG_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "config", "accounts.json")
)


def load_accounts():
    if not os.path.exists(CONFIG_PATH):
        print(f"[Error] Konfigurasi {CONFIG_PATH} tidak ditemukan.")
        return {}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        print(f"[Error] File accounts.json rusak atau format tidak valid: {e}")
        return {}
    except Exception as e:
        print(f"[Error] Gagal membaca accounts.json: {e}")
        return {}


def display_connected_accounts():
    data = load_accounts()
    accounts = data.get("accounts", {})
    settings = data.get("settings", {})

    print("\n" + "=" * 74)
    print("📱 SOCIAL MEDIA CONNECTED ACCOUNTS OVERVIEW (Prioritas: FB, IG, Threads)")
    print("=" * 74)

    connected_count = 0
    priority_connected = 0
    priority_total = 0

    for key, acc in accounts.items():
        name = acc.get("name", key)
        is_conn = acc.get("connected", False)
        is_priority = acc.get("priority", False)
        identity = (
            acc.get("page_name")
            or acc.get("username")
            or acc.get("channel_name")
            or acc.get("profile_name")
            or acc.get("handle")
            or "-"
        )
        auth_type = acc.get("auth_type", "API")

        if is_priority:
            priority_total += 1
            if is_conn:
                priority_connected += 1

        if is_conn:
            connected_count += 1
            status_tag = "✅ TERHUBUNG"
        else:
            status_tag = "⚪ BELUM LOGIN"

        tier = "★" if is_priority else " "
        print(f"{tier} {status_tag:<16} | {name:<16} | ID: {identity:<18} | ({auth_type})")

    print("-" * 74)
    print(f"Target Utama (FB/IG/Threads) : {priority_connected} dari {priority_total} Terhubung")
    print(f"Total Semua Platform         : {connected_count} dari {len(accounts)} Terhubung")
    mode = settings.get("upload_mode", "browser_session")
    print(f"Metode Upload Aktif          : {'Browser Session (Login Manual)' if mode == 'browser_session' else 'Meta Graph API'}")
    print(f"Telegram Approval Bot        : {'✅ SIAP' if settings.get('telegram_configured') else '⚪ BELUM DISET'}")
    review_ch = str(settings.get("review_channel") or "telegram").upper()
    print(f"Mode Review Caption          : {'Wajib Konfirmasi (' + review_ch + ')' if settings.get('human_review_required') else 'Auto-Post Langsung'}")
    print("=" * 74 + "\n")


def simulate_caption_brief(video_name: str, topic: str):
    """Simulates the AI caption briefing step for FB, IG Reels, and Threads."""
    print("\n" + "#" * 74)
    print("📋 DRAFT BRIEF CAPTION SEBELUM KONFIRMASI UPLOAD (FB + IG + THREADS)")
    print(f"File Video : {video_name}")
    print(f"Topik      : {topic}")
    print("#" * 74)

    drafts = {
        "Facebook Page": {
            "title": topic,
            "caption": f"🎬 {topic}\n\nSimak video lengkapnya di sini! Tulis pendapat kamu di kolom komentar ya 👇\n\n#video #konten #automation"
        },
        "Instagram Reels": {
            "caption": f"{topic} 🔥\n\nSave dulu biar gak lupa! Drop pertanyaan kamu di komentar 👇\n.\n.\n#reels #instagramreels #tipsandtricks"
        },
        "Threads": {
            "caption": f"Baru upload video tentang {topic}. Menurut kalian gimana? 👇"
        }
    }

    for platform, content in drafts.items():
        print(f"\n[{platform}]")
        for k, v in content.items():
            print(f"  {k.capitalize()}: {v}")

    print("\n" + "=" * 74)
    print("MENUNGGU KONFIRMASI ANDA DI TELEGRAM:")
    print(" [1] ✅ Setujui & Upload Semua (Facebook + Instagram Reels + Threads)")
    print(" [2] ✏️  Edit Caption Manual")
    print(" [3] ❌ Batalkan Upload")
    print("=" * 74)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--brief":
        simulate_caption_brief("contoh_video.mp4", "Automasi Upload FB, IG & Threads dengan n8n")
    else:
        display_connected_accounts()
