"""
WhatsApp Notification Sender for Social Media Automation.
Supports:
  1. Fonnte API (instant HTTP POST if fonnte_token is provided)
  2. CallMeBot Free WhatsApp API (instant HTTP GET if callmebot_apikey is provided)
  3. WhatsApp Web via persistent Chrome browser_profile (100% free, no API key needed)
"""

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def normalize_phone(phone: str) -> str:
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    if digits.startswith("0"):
        digits = "62" + digits[1:]
    return digits


def send_via_fonnte(phone: str, text: str, token: str) -> dict:
    data = urllib.parse.urlencode({"target": phone, "message": text}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.fonnte.com/send",
        data=data,
        headers={"Authorization": token, "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        return {"ok": resp.status == 200, "method": "fonnte", "message": f"Terkirim via Fonnte ({resp.status})", "raw": body[:200]}


def send_via_callmebot(phone: str, text: str, apikey: str) -> dict:
    qs = urllib.parse.urlencode({"phone": phone, "text": text, "apikey": apikey})
    url = f"https://api.callmebot.com/whatsapp.php?{qs}"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        return {"ok": resp.status == 200, "method": "callmebot", "message": f"Terkirim via CallMeBot ({resp.status})", "raw": body[:200]}


def send_via_textmebot(phone: str, text: str, apikey: str) -> dict:
    recipient = phone if phone.startswith("+") else f"+{phone}"
    qs = urllib.parse.urlencode({"recipient": recipient, "apikey": apikey, "text": text})
    url = f"https://api.textmebot.com/send.php?{qs}"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        low = body.lower()
        bad_markers = ("error", "failed", "dont have any whatsapp", "don't have any whatsapp", "invalid", "not associated")
        ok = resp.status == 200 and not any(m in low for m in bad_markers)
        return {
            "ok": ok,
            "method": "textmebot",
            "message": f"Terkirim via TextMeBot ({resp.status})" if ok else f"TextMeBot gagal: {body[:160]}",
            "raw": body[:200],
        }


def send_via_whatsapp_web(phone: str, text: str, profile_dir: str, headless: bool = True) -> dict:
    from playwright.sync_api import sync_playwright

    encoded = urllib.parse.quote(text, safe="")
    url = f"https://web.whatsapp.com/send?phone={phone}&text={encoded}"
    os.makedirs(profile_dir, exist_ok=True)

    with sync_playwright() as p:
        launch_kwargs = {
            "user_data_dir": profile_dir,
            "headless": headless,
            "ignore_default_args": ["--enable-automation"],
            "args": ["--disable-blink-features=AutomationControlled", "--no-first-run", "--mute-audio"],
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        }
        try:
            ctx = p.chromium.launch_persistent_context(channel="chrome", **launch_kwargs)
        except Exception:
            ctx = p.chromium.launch_persistent_context(**launch_kwargs)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=35000)

        # Smart wait up to 25s for either chat composer or QR code screen
        qr_detected = False
        send_selectors = [
            'button[aria-label="Send"]',
            'button[aria-label="Kirim"]',
            'span[data-icon="send"]',
            'span[data-icon="wds-ic-send-filled"]',
        ]
        sent = False
        for _ in range(25):
            if page.locator('canvas[aria-label*="Scan"], div[data-ref]').count() > 0:
                qr_detected = True
                break
            for sel in send_selectors:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    loc.click()
                    sent = True
                    break
            if sent:
                break
            page.wait_for_timeout(1000)

        if qr_detected:
            ctx.close()
            return {
                "ok": False,
                "method": "whatsapp_web",
                "message": "WhatsApp Web di profil otomasi belum login (terpisah dari Chrome pribadi Anda). Klik 'Login WhatsApp Web (QR)' lalu scan QR sekali, atau pakai Fonnte/CallMeBot API.",
            }

        if not sent:
            try:
                box = page.locator('div[contenteditable="true"][data-tab="10"], footer div[contenteditable="true"]').first
                box.wait_for(state="visible", timeout=5000)
                box.click()
                page.keyboard.press("Enter")
                sent = True
            except Exception:
                pass

        if sent:
            # Clear "typing..." / "mengetik..." presence cleanly before closing browser!
            page.wait_for_timeout(1200)
            try:
                page.evaluate("() => { if (document.activeElement) document.activeElement.blur(); }")
                page.keyboard.press("Escape")
                page.wait_for_timeout(400)
                page.keyboard.press("Escape")
            except Exception:
                pass
            # Navigate away from chat so WhatsApp Web sends composing:paused + closes active chat cleanly
            try:
                page.goto("https://web.whatsapp.com/", wait_until="domcontentloaded", timeout=10000)
            except Exception:
                pass
            page.wait_for_timeout(2000)
        else:
            page.wait_for_timeout(1000)
        ctx.close()

    if sent:
        return {"ok": True, "method": "whatsapp_web", "message": f"Notifikasi WA terkirim ke +{phone} via WhatsApp Web."}
    return {"ok": False, "method": "whatsapp_web", "message": "Tombol kirim WhatsApp Web tidak ditemukan (pastikan sesi WA Web aktif & nomor valid)."}


def send_whatsapp(phone: str, text: str, mode: str = "fonnte", profile_dir: str = "", fonnte_token: str = "", callmebot_apikey: str = "") -> dict:
    norm = normalize_phone(phone)
    wa_me = f"https://wa.me/{norm}?text={urllib.parse.quote(text, safe='')}"
    if not norm:
        return {"ok": False, "method": mode, "message": "Nomor WhatsApp belum diisi.", "wa_me_url": ""}

    try:
        if mode == "fonnte":
            if not fonnte_token.strip():
                return {"ok": False, "method": "fonnte", "message": "Token Fonnte belum diisi. Isi token di Manajemen Akun lalu klik Simpan Pengaturan.", "wa_me_url": wa_me}
            res = send_via_fonnte(norm, text, fonnte_token.strip())
        elif mode == "callmebot":
            if not callmebot_apikey.strip():
                return {"ok": False, "method": "callmebot", "message": "API Key CallMeBot belum diisi. Isi API Key di Manajemen Akun lalu klik Simpan Pengaturan.", "wa_me_url": wa_me}
            res = send_via_callmebot(norm, text, callmebot_apikey.strip())
        elif mode == "textmebot":
            if not callmebot_apikey.strip():
                return {"ok": False, "method": "textmebot", "message": "API Key TextMeBot belum diisi. Isi API Key di Manajemen Akun lalu klik Simpan Pengaturan.", "wa_me_url": wa_me}
            res = send_via_textmebot(norm, text, callmebot_apikey.strip())
        else:
            res = send_via_whatsapp_web(norm, text, profile_dir or os.path.abspath("browser_profiles/whatsapp_web"), headless=True)
        res["wa_me_url"] = wa_me
        return res
    except Exception as e:
        return {"ok": False, "method": mode, "message": f"Gagal kirim WA ({mode}): {e}", "wa_me_url": wa_me}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Send WhatsApp notification")
    parser.add_argument("--phone", required=True)
    parser.add_argument("--text", required=True)
    parser.add_argument("--mode", default="whatsapp_web")
    parser.add_argument("--profile-dir", default="browser_profile")
    parser.add_argument("--fonnte-token", default="")
    parser.add_argument("--callmebot-apikey", default="")
    args = parser.parse_args()
    out = send_whatsapp(
        phone=args.phone,
        text=args.text,
        mode=args.mode,
        profile_dir=args.profile_dir,
        fonnte_token=args.fonnte_token,
        callmebot_apikey=args.callmebot_apikey,
    )
    print(json.dumps(out, ensure_ascii=False))
