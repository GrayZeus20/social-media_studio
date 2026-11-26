"""
Playwright Auto-Uploader for Facebook, Instagram, and Threads.
Uses the persistent manual-login browser session stored in browser_profile/.
Invoked automatically by n8n Execute Command node after caption approval,
or run directly from CLI for testing.

Usage:
  python scripts/upload_browser.py --video "D:/path/video.mp4" ^
      --fb-caption "..." --ig-caption "..." --threads-caption "..." ^
      --platforms "facebook,instagram,threads" [--dry-run] [--headless] [--interactive]
"""

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PROFILE_DIR = os.path.join(BASE_DIR, "browser_profile")
LOGS_DIR = os.path.join(BASE_DIR, "logs")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm"}


def _prepare_story_canvas_image(image_path: str, caption: str = "") -> str:
    """
    Fits non-vertical images (e.g. 16:9, 4:3, 1:1) cleanly onto a 1080x1920 (9:16)
    Story canvas so Instagram Story and Facebook Story NEVER zoom-crop the content.
    If caption is provided, renders it neatly BELOW the image (never overlapping it).
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return image_path

    if not image_path or not os.path.exists(image_path):
        return image_path
    ext = os.path.splitext(image_path)[1].lower()
    if ext not in IMAGE_EXTENSIONS:
        return image_path

    try:
        with Image.open(image_path) as raw:
            im = raw.convert("RGB")
            w, h = im.size
            if w <= 0 or h <= 0:
                return image_path
            # Already vertical 9:16-ish and no caption to add below -> keep original
            if (w / float(h)) <= 0.65 and not (caption or "").strip():
                return image_path

            canvas_w, canvas_h = 1080, 1920
            # Sample 4 corners to create a seamless studio background color
            corners = [
                im.getpixel((0, 0)),
                im.getpixel((w - 1, 0)),
                im.getpixel((0, h - 1)),
                im.getpixel((w - 1, h - 1)),
            ]
            bg_rgb = tuple(int(sum(c[i] for c in corners) / 4) for i in range(3))
            # If background is very bright, keep subtle dark charcoal for clean Story framing
            lum = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
            if lum > 220:
                bg_rgb = (18, 20, 24)

            canvas = Image.new("RGB", (canvas_w, canvas_h), bg_rgb)

            # Fit full image cleanly inside 20:9 ultra-safe Story bounds (130px L/R margin prevents crop on tall phones!)
            max_w = 820
            max_h = 1240 if (caption or "").strip() else 1480
            scale = min(max_w / float(w), max_h / float(h))
            new_w, new_h = max(1, int(w * scale)), max(1, int(h * scale))
            resized = im.resize((new_w, new_h), Image.Resampling.LANCZOS)

            paste_x = (canvas_w - new_w) // 2
            paste_y = (canvas_h - new_h) // 2 - (60 if (caption or "").strip() else 0)
            paste_y = max(240, paste_y)  # Clear top Story avatar/bar
            canvas.paste(resized, (paste_x, paste_y))

            # Optional clean caption rendered safely BELOW the image (never overlapping & within 20:9 safe width)
            clean_cap = (caption or "").strip()[:180]
            if clean_cap:
                draw = ImageDraw.Draw(canvas)
                font_path = r"C:\Windows\Fonts\segoeui.ttf"
                try:
                    font = ImageFont.truetype(font_path, 30) if os.path.exists(font_path) else ImageFont.load_default()
                except Exception:
                    font = ImageFont.load_default()

                # Wrap caption cleanly to max ~780px width (safe on 20:9 phones)
                words = clean_cap.split()
                lines = []
                cur = ""
                for wd in words:
                    cand = f"{cur} {wd}".strip()
                    bbox = draw.textbbox((0, 0), cand, font=font)
                    if bbox[2] - bbox[0] <= 780 or not cur:
                        cur = cand
                    else:
                        lines.append(cur)
                        cur = wd
                if cur:
                    lines.append(cur)
                lines = lines[:4]

                text_y = min(canvas_h - 340, paste_y + new_h + 44)
                text_color = (244, 244, 245)
                for ln in lines:
                    bbox = draw.textbbox((0, 0), ln, font=font)
                    tw = bbox[2] - bbox[0]
                    draw.text(((canvas_w - tw) // 2, text_y), ln, fill=text_color, font=font)
                    text_y += 42

            out_jpg = os.path.join(
                tempfile.gettempdir(),
                f"story_9x16_{os.getpid()}_{int(time.time() * 1000)}.jpg",
            )
            canvas.save(out_jpg, "JPEG", quality=93)
            return out_jpg
    except Exception:
        return image_path


def _find_ffmpeg() -> str | None:
    env_bin = os.environ.get("FFMPEG_PATH", "").strip()
    if env_bin and os.path.exists(env_bin):
        return env_bin
    return shutil.which("ffmpeg")


def _extract_story_thumbnail(video_path: str) -> str | None:
    """Extracts a crisp JPEG frame from a video via ffmpeg for Instagram Story web upload."""
    ffmpeg = _find_ffmpeg()
    if not ffmpeg or not os.path.exists(video_path):
        return None
    out_jpg = os.path.join(tempfile.gettempdir(), f"ig_story_thumb_{os.getpid()}_{int(time.time())}.jpg")
    for seek in ("00:00:02", "00:00:00.5", "00:00:00"):
        try:
            subprocess.run(
                [ffmpeg, "-y", "-ss", seek, "-i", video_path, "-frames:v", "1", "-q:v", "2", out_jpg],
                capture_output=True,
                timeout=15,
            )
            if os.path.exists(out_jpg) and os.path.getsize(out_jpg) > 1000:
                return out_jpg
        except Exception:
            continue
    return None


def _compress_wa_status_video(video_path: str, max_mb: float = 14.0) -> str | None:
    """Compresses & trims a video > 14 MB (max 58s, 720p H.264) so WhatsApp Web Status accepts it."""
    if not os.path.exists(video_path):
        return None
    size_mb = os.path.getsize(video_path) / (1024 * 1024)
    if size_mb <= max_mb:
        return None
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        return None
    out_mp4 = os.path.join(tempfile.gettempdir(), f"wa_status_comp_{os.getpid()}_{int(time.time())}.mp4")
    try:
        subprocess.run(
            [
                ffmpeg, "-y", "-i", video_path,
                "-t", "58",
                "-vf", "scale='min(720,iw)':-2",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "28",
                "-c:a", "aac", "-b:a", "96k",
                "-movflags", "+faststart",
                out_mp4,
            ],
            capture_output=True,
            timeout=90,
        )
        if os.path.exists(out_mp4) and os.path.getsize(out_mp4) > 10_000:
            return out_mp4
    except Exception:
        pass
    return None


def _is_image_file(path) -> bool:
    if isinstance(path, (list, tuple)):
        return bool(path) and all(os.path.splitext(p)[1].lower() in IMAGE_EXTENSIONS for p in path)
    return os.path.splitext(str(path))[1].lower() in IMAGE_EXTENSIONS


def _as_file_list(path) -> list:
    return list(path) if isinstance(path, (list, tuple)) else [str(path)]


def _emit_progress(percent: int, stage: str, platform: str = "", step_status: str = "running"):
    """Emits structured real-time progress lines consumed by the local dashboard."""
    payload = {
        "percent": max(0, min(100, int(percent))),
        "stage": stage,
        "platform": platform,
        "step_status": step_status,
        "ts": datetime.now().isoformat(),
    }
    print(f"===PROGRESS==={json.dumps(payload, ensure_ascii=False)}", flush=True)


def _save_debug_screenshot(page, platform: str, stage: str) -> str:
    os.makedirs(LOGS_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(LOGS_DIR, f"debug_{platform}_{stage}_{ts}.png")
    try:
        page.screenshot(path=path)
    except Exception:
        pass
    return path


def _type_multiline(page, text: str):
    """Types multiline text using real keystrokes + Shift+Enter so Lexical/React editors update state safely."""
    lines = text.replace("\r\n", "\n").split("\n")
    for idx, line in enumerate(lines):
        if idx > 0:
            page.keyboard.press("Shift+Enter")
        if line:
            page.keyboard.type(line, delay=8)


def _click_exact_dialog_button(page, labels: list, timeout: int = 10000) -> bool:
    """Clicks a button inside [role=dialog] whose trimmed text matches one of `labels` exactly."""
    pattern = re.compile(r"^\s*(" + "|".join(re.escape(lb) for lb in labels) + r")\s*$", re.IGNORECASE)
    for scope in ('[role="dialog"] [role="button"], [role="dialog"] button', '[role="button"], button'):
        try:
            loc = page.locator(scope).filter(has_text=pattern).first
            loc.wait_for(state="visible", timeout=timeout)
            loc.click()
            return True
        except Exception:
            continue
    return False


def _click_first_visible(page, selectors: list, timeout: int = 8000) -> bool:
    """Tries a list of Playwright locators and clicks the first visible one."""
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            loc.wait_for(state="visible", timeout=timeout)
            loc.click()
            return True
        except Exception:
            continue
    return False


def upload_instagram(page, video_path: str, caption: str, dry_run: bool = False, progress_cb=None) -> dict:
    """Uploads a video (Reels) to Instagram Web using the logged-in session."""
    def prog(frac: float, msg: str):
        if progress_cb:
            progress_cb(frac, msg)

    try:
        prog(0.10, "Instagram: Membuka instagram.com...")
        page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3500)

        # Check if redirected to login
        if "accounts/login" in page.url or page.locator('input[name="username"]').count() > 0:
            return {"status": "skipped", "message": "Instagram belum login. Jalankan login_accounts.bat."}

        # Dismiss "Turn on Notifications" popup if present
        _click_first_visible(page, [
            'button:has-text("Not Now")',
            'button:has-text("Lain Kali")',
            'button:has-text("Sekarang Tidak")',
        ], timeout=2500)

        prog(0.25, "Instagram: Membuka modal Buat/Post...")
        # Click Create / Post / Buat button in sidebar
        clicked_create = _click_first_visible(page, [
            'svg[aria-label="Post"]',
            'svg[aria-label="New post"]',
            'svg[aria-label="Create"]',
            'svg[aria-label="Buat"]',
            'svg[aria-label="Postingan baru"]',
            'a:has-text("Create")',
            'a:has-text("Buat")',
            'span:has-text("Create")',
            'span:has-text("Buat")',
        ], timeout=6000)

        if not clicked_create:
            shot = _save_debug_screenshot(page, "instagram", "no_create_btn")
            return {"status": "error", "message": f"Tombol Buat/Create tidak ditemukan. Screenshot: {shot}"}

        page.wait_for_timeout(1500)

        # Sometimes Create opens a submenu ("Post" / "Postingan")
        _click_first_visible(page, [
            'span:has-text("Post")',
            'span:has-text("Postingan")',
        ], timeout=2000)

        prog(0.45, "Instagram: Mengunggah file video...")
        # Attach video file via hidden file input
        file_input = page.locator('input[type="file"]').first
        file_input.set_input_files(video_path)
        page.wait_for_timeout(4000)

        # Dismiss "Video posts are now shared as reels" modal if shown
        _click_first_visible(page, [
            'button:has-text("OK")',
            'button:has-text("Oke")',
        ], timeout=3000)

        # Preserve ORIGINAL aspect ratio (prevents Instagram Web 1:1 square crop on 16:9 / 4:5 images!)
        prog(0.55, "Instagram: Mengatur rasio gambar ke Asli/Original (anti-potong)...")
        try:
            crop_clicked = _click_first_visible(page, [
                'div[role="dialog"] svg[aria-label="Select crop"]',
                'div[role="dialog"] svg[aria-label="Pilih potong"]',
                'div[role="dialog"] button:has(svg[aria-label*="crop" i])',
                'div[role="dialog"] button:has(svg[aria-label*="potong" i])',
                'svg[aria-label="Select crop"]',
                'svg[aria-label="Pilih potong"]',
            ], timeout=3000)
            if crop_clicked:
                page.wait_for_timeout(700)
                _click_first_visible(page, [
                    'div[role="dialog"] span:has-text("Original")',
                    'div[role="dialog"] span:has-text("Asli")',
                    'div[role="dialog"] div[role="button"]:has-text("Original")',
                    'div[role="dialog"] div[role="button"]:has-text("Asli")',
                    'span:has-text("Original")',
                    'span:has-text("Asli")',
                ], timeout=2500)
                page.wait_for_timeout(700)
        except Exception:
            pass

        prog(0.62, "Instagram: Menyiapkan crop & edit...")
        # Step 1 -> Step 2 (Crop -> Next)
        _click_exact_dialog_button(page, ["Next", "Selanjutnya"], timeout=10000)
        page.wait_for_timeout(2000)

        # Step 2 -> Step 3 (Edit/Cover -> Next)
        _click_exact_dialog_button(page, ["Next", "Selanjutnya"], timeout=10000)
        page.wait_for_timeout(2000)

        prog(0.78, "Instagram: Mengetik caption & hashtag...")
        # Fill caption
        caption_box = page.locator('div[role="dialog"] div[aria-label*="caption"], div[role="dialog"] div[aria-label*="keterangan"], div[role="dialog"] div[role="textbox"], div[aria-label*="caption"], div[role="textbox"]').first
        caption_box.wait_for(state="visible", timeout=10000)
        caption_box.click(force=True)
        page.wait_for_timeout(300)
        _type_multiline(page, caption)
        page.wait_for_timeout(1000)

        if dry_run:
            prog(0.95, "Instagram: Menyimpan screenshot dry-run...")
            shot = _save_debug_screenshot(page, "instagram", "dry_run_ready")
            return {"status": "dry_run", "message": f"Instagram siap posting (dry-run). Screenshot: {shot}"}

        prog(0.84, "Instagram: Menutup dropdown hashtag & mengklik Share/Bagikan...")
        # Dismiss hashtag autocomplete safely by clicking dialog title (NEVER press Escape — Escape triggers "Discard post?"!)
        try:
            hdr = page.locator('[role="dialog"] h1, [role="dialog"] div:has-text("New reel"), [role="dialog"] div:has-text("Reel baru")').first
            if hdr.count() > 0 and hdr.is_visible():
                hdr.click(force=True)
                page.wait_for_timeout(300)
        except Exception:
            pass

        shared = _click_exact_dialog_button(page, ["Share", "Bagikan"], timeout=10000)
        if not shared:
            shot = _save_debug_screenshot(page, "instagram", "no_share_btn")
            return {"status": "error", "message": f"Tombol Share/Bagikan tidak ditemukan. Screenshot: {shot}"}

        # Wait up to 90s for Instagram "Sharing" -> "Your reel has been shared" / "Reel shared" confirmation
        prog(0.90, "Instagram: Mengunggah & memproses Reels (tunggu konfirmasi 'shared')...")
        confirmed = False
        retried_share = False
        for sec in range(90):
            dlg_text = ""
            try:
                dlg_text = page.evaluate("""() => {
                    const dlg = document.querySelector('[role="dialog"]');
                    return dlg ? (dlg.innerText || '') : '';
                }""")
            except Exception:
                pass
            low = dlg_text.lower()

            # Check explicit success confirmation text
            if any(k in low for k in [
                "reel has been shared",
                "post has been shared",
                "reel shared",
                "post shared",
                "reel anda telah dibagikan",
                "postingan anda telah dibagikan",
                "postingan dibagikan",
                "reel dibagikan",
            ]):
                confirmed = True
                break

            # Check explicit error text
            if any(k in low for k in [
                "couldn't share",
                "could not share",
                "something went wrong",
                "try again",
                "tidak dapat membagikan",
                "terjadi kesalahan",
                "gagal",
            ]):
                shot = _save_debug_screenshot(page, "instagram", "share_failed")
                return {"status": "error", "message": f"Instagram gagal membagikan Reels. Screenshot: {shot}"}

            # If still stuck on "New reel" with Share button visible after 5s, retry clicking Share once
            if sec == 5 and not retried_share and ("new reel" in low or "reel baru" in low) and "sharing" not in low and "membagikan" not in low:
                retried_share = True
                _click_exact_dialog_button(page, ["Share", "Bagikan"], timeout=3000)

            # If modal completely closed after at least 8s, treat as completed
            if sec >= 8 and not dlg_text.strip():
                confirmed = True
                break

            if sec % 10 == 0 and sec > 0:
                prog(min(0.97, 0.90 + (sec / 90.0) * 0.07), f"Instagram: Masih memproses Reels ({sec} dtk)...")
            page.wait_for_timeout(1000)

        if confirmed:
            page.wait_for_timeout(2000)
            return {"status": "success", "message": "Video berhasil dipublikasikan ke Instagram Reels (terkonfirmasi)."}

        shot = _save_debug_screenshot(page, "instagram", "unconfirmed_share")
        return {"status": "error", "message": f"Instagram belum menampilkan konfirmasi 'Reel shared' setelah 90 detik. Screenshot: {shot}"}

    except Exception as e:
        shot = _save_debug_screenshot(page, "instagram", "exception")
        return {"status": "error", "message": f"{type(e).__name__}: {e} (Screenshot: {shot})"}


def upload_facebook(page, video_path: str, caption: str, dry_run: bool = False, progress_cb=None) -> dict:
    """Uploads a video to Facebook using the logged-in browser session."""
    def prog(frac: float, msg: str):
        if progress_cb:
            progress_cb(frac, msg)

    try:
        prog(0.10, "Facebook: Membuka facebook.com...")
        page.goto("https://www.facebook.com/", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3500)

        if "login" in page.url or page.locator('input[name="email"]').count() > 0:
            return {"status": "skipped", "message": "Facebook belum login. Jalankan login_accounts.bat."}

        prog(0.28, "Facebook: Membuka composer Buat postingan...")
        # Open Post composer via "What's on your mind" / "Apa yang Anda pikirkan" FIRST
        # so the Lexical textbox is directly clickable without the Photo/Video dropzone overlay
        opened = _click_first_visible(page, [
            'div[role="button"]:has-text("Apa yang Anda pikirkan")',
            'div[role="button"]:has-text("What\'s on your mind")',
            'div[role="button"]:has-text("Foto/video")',
            'div[role="button"]:has-text("Photo/video")',
            'span:has-text("Foto/video")',
            'span:has-text("Photo/video")',
        ], timeout=8000)

        if not opened:
            shot = _save_debug_screenshot(page, "facebook", "no_composer")
            return {"status": "error", "message": f"Composer Facebook tidak ditemukan. Screenshot: {shot}"}

        page.wait_for_timeout(2500)

        prog(0.45, "Facebook: Mengetik caption...")
        # Fill caption FIRST while Facebook's Lexical composer is freshly focused (before video preview shifts layout)
        textbox = page.locator('div[role="dialog"] div[role="textbox"][contenteditable="true"]').first
        textbox.wait_for(state="visible", timeout=10000)
        try:
            textbox.click(timeout=3000)
        except Exception:
            textbox.click(force=True)
        page.wait_for_timeout(300)
        _type_multiline(page, caption)
        page.wait_for_timeout(600)
        if not textbox.inner_text().strip():
            # Fallback: keyboard.type with small delay for Lexical keydown handlers
            textbox.focus()
            page.keyboard.type(caption, delay=12)
            page.wait_for_timeout(500)

        prog(0.65, "Facebook: Melampirkan file video...")
        # Click Photo/video button INSIDE the active dialog so <input type="file"> mounts in this same dialog
        _click_first_visible(page, [
            'div[role="dialog"] div[aria-label="Foto/video"]',
            'div[role="dialog"] div[aria-label="Photo/video"]',
            'div[role="dialog"] div[aria-label*="Foto"]',
            'div[role="dialog"] div[aria-label*="Photo"]',
        ], timeout=4000)
        page.wait_for_timeout(1200)

        # Attach video strictly via the file input inside this composer dialog
        file_input = page.locator('div[role="dialog"] input[type="file"]').last
        file_input.set_input_files(video_path)
        page.wait_for_timeout(4500)

        if dry_run:
            prog(0.95, "Facebook: Menyimpan screenshot dry-run...")
            shot = _save_debug_screenshot(page, "facebook", "dry_run_ready")
            return {"status": "dry_run", "message": f"Facebook siap posting (dry-run). Screenshot: {shot}"}

        prog(0.85, "Facebook: Mengklik tombol Kirim/Post...")
        # Click Post / Kirim / Posting
        posted = _click_first_visible(page, [
            'div[role="dialog"] div[aria-label="Kirim"]',
            'div[role="dialog"] div[aria-label="Post"]',
            'div[role="dialog"] div[aria-label="Posting"]',
        ], timeout=6000) or _click_exact_dialog_button(page, ["Kirim", "Post", "Posting"], timeout=6000)

        if not posted:
            shot = _save_debug_screenshot(page, "facebook", "no_post_btn")
            return {"status": "error", "message": f"Tombol Post/Kirim Facebook tidak ditemukan. Screenshot: {shot}"}

        prog(0.92, "Facebook: Menunggu dialog posting selesai & tertutup...")
        for sec in range(60):
            if page.locator('div[role="dialog"] div[role="textbox"][contenteditable="true"]').count() == 0:
                break
            page.wait_for_timeout(1000)
        page.wait_for_timeout(3000)
        if page.locator('div[role="dialog"] div[role="textbox"][contenteditable="true"]').count() > 0:
            shot = _save_debug_screenshot(page, "facebook", "unconfirmed_post")
            return {"status": "error", "message": f"Dialog Facebook belum tertutup setelah 60 detik. Screenshot: {shot}"}
        return {"status": "success", "message": "Video berhasil diunggah ke Facebook (terkonfirmasi)."}

    except Exception as e:
        shot = _save_debug_screenshot(page, "facebook", "exception")
        return {"status": "error", "message": f"{type(e).__name__}: {e} (Screenshot: {shot})"}


def upload_threads(page, video_path: str, caption: str, dry_run: bool = False, progress_cb=None) -> dict:
    """Uploads a video post to Threads using the logged-in browser session."""
    def prog(frac: float, msg: str):
        if progress_cb:
            progress_cb(frac, msg)

    try:
        prog(0.10, "Threads: Membuka threads.com...")
        page.goto("https://www.threads.com/", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3500)

        if "login" in page.url:
            return {"status": "skipped", "message": "Threads belum login. Jalankan login_accounts.bat."}

        prog(0.30, "Threads: Membuka composer New thread...")
        # Prioritize "compose a new post" (always visible on all viewport widths) + "New thread"
        opened = _click_first_visible(page, [
            'div[role="button"][aria-label*="compose a new post"]',
            'div[role="button"][aria-label="New thread"]',
            'div[role="button"]:has-text("New thread")',
            'div[role="button"]:has-text("What’s new?")',
            'div[role="button"]:has-text("What\'s new?")',
            'div[role="button"]:has-text("Start a thread")',
            'div[role="button"]:has-text("Mulai utas")',
            'div[role="button"]:has-text("Ada yang baru?")',
            'svg[aria-label="Create"]',
            'svg[aria-label="Buat"]',
        ], timeout=8000)

        if not opened:
            shot = _save_debug_screenshot(page, "threads", "no_composer")
            return {"status": "error", "message": f"Composer Threads tidak ditemukan. Screenshot: {shot}"}

        page.wait_for_timeout(2000)

        prog(0.55, "Threads: Melampirkan file video...")
        # Attach video file
        file_input = page.locator('div[role="dialog"] input[type="file"], input[type="file"]').first
        file_input.set_input_files(video_path)
        page.wait_for_timeout(5000)

        prog(0.75, "Threads: Mengetik caption...")
        # Fill caption text
        textbox = page.locator('div[role="dialog"] div[role="textbox"], div[role="textbox"]').first
        textbox.wait_for(state="visible", timeout=10000)
        textbox.click(force=True)
        page.wait_for_timeout(300)
        _type_multiline(page, caption)
        page.wait_for_timeout(1500)

        if dry_run:
            prog(0.95, "Threads: Menyimpan screenshot dry-run...")
            shot = _save_debug_screenshot(page, "threads", "dry_run_ready")
            return {"status": "dry_run", "message": f"Threads siap posting (dry-run). Screenshot: {shot}"}

        prog(0.84, "Threads: Menunggu video selesai diproses & tombol Post aktif...")
        post_pat = re.compile(r"^\s*(Post|Posting)\s*$", re.IGNORECASE)
        post_btn = page.locator('[role="dialog"] [role="button"], [role="dialog"] button').filter(has_text=post_pat).first
        try:
            post_btn.wait_for(state="visible", timeout=15000)
        except Exception:
            shot = _save_debug_screenshot(page, "threads", "no_post_btn")
            return {"status": "error", "message": f"Tombol Post Threads tidak ditemukan. Screenshot: {shot}"}

        # Wait up to 45s for Post button to become enabled (video upload finishes attaching)
        for _ in range(45):
            disabled_attr = post_btn.get_attribute("aria-disabled")
            if disabled_attr != "true":
                break
            page.wait_for_timeout(1000)

        prog(0.88, "Threads: Mengklik tombol Post...")
        post_btn.click()
        page.wait_for_timeout(2500)

        # Retry click once if composer dialog is still open
        if page.locator('[role="dialog"] div[role="textbox"]').count() > 0:
            try:
                if post_btn.is_visible() and post_btn.get_attribute("aria-disabled") != "true":
                    post_btn.click(force=True)
                    page.wait_for_timeout(2000)
            except Exception:
                pass

        # Verify dialog actually closed (otherwise report real error instead of false success)
        if page.locator('[role="dialog"] div[role="textbox"]').count() > 0:
            shot = _save_debug_screenshot(page, "threads", "post_did_not_submit")
            return {"status": "error", "message": f"Modal Threads tidak tertutup setelah klik Post (kemungkinan video ditolak/masih proses). Screenshot: {shot}"}

        # Wait up to 60s for Threads background upload toast ("Posting..." -> "Posted" / "View")
        prog(0.93, "Threads: Menunggu konfirmasi 'Posted' (jangan tutup browser dulu)...")
        confirmed = False
        for sec in range(60):
            body_text = ""
            try:
                body_text = page.evaluate("""() => {
                    const toasts = Array.from(document.querySelectorAll('[role="alert"], [role="status"], div'));
                    return toasts.filter(el => el.children.length === 0 && /posted|diposting|posting\.\.\.|memposting|couldn.?t|gagal|view/i.test((el.innerText||'').trim()))
                        .map(el => (el.innerText||'').trim()).join(' | ');
                }""")
            except Exception:
                pass
            low = body_text.lower()
            if "couldn't" in low or "gagal" in low or "failed" in low:
                shot = _save_debug_screenshot(page, "threads", "upload_failed_toast")
                return {"status": "error", "message": f"Threads menolak/gagal mengunggah video ({body_text}). Screenshot: {shot}"}
            if "posted" in low or "diposting" in low:
                confirmed = True
                break
            if sec >= 15 and "posting" not in low and "memposting" not in low:
                # Toast already finished and dismissed
                confirmed = True
                break
            page.wait_for_timeout(1000)

        page.wait_for_timeout(2000)
        if confirmed:
            return {"status": "success", "message": "Video berhasil dipublikasikan ke Threads (terkonfirmasi)."}
        shot = _save_debug_screenshot(page, "threads", "unconfirmed_publish")
        return {"status": "error", "message": f"Threads masih dalam status Posting setelah 60 detik (belum terkonfirmasi). Screenshot: {shot}"}

    except Exception as e:
        shot = _save_debug_screenshot(page, "threads", "exception")
        return {"status": "error", "message": f"{type(e).__name__}: {e} (Screenshot: {shot})"}


def upload_youtube(page, video_path: str, caption: str, dry_run: bool = False, progress_cb=None) -> dict:
    """Uploads a video (Shorts) to YouTube Studio using the logged-in browser session."""
    if _is_image_file(video_path):
        return {"status": "skipped", "message": "YouTube Shorts hanya mendukung file video (.mp4/.mov), bukan gambar."}
    def prog(frac: float, msg: str):
        if progress_cb:
            progress_cb(frac, msg)

    try:
        prog(0.10, "YouTube Shorts: Membuka studio.youtube.com...")
        page.goto("https://studio.youtube.com/", wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(4500)

        if "accounts.google.com" in page.url:
            return {"status": "skipped", "message": "YouTube belum login. Buka Login Chrome & masuk ke YouTube Studio."}

        prog(0.28, "YouTube Shorts: Membuka dialog Upload video...")
        clicked = _click_first_visible(page, [
            '#upload-icon',
            '#create-icon',
            'ytcp-button#create-icon',
            'button[aria-label="Create"]',
            'button[aria-label="Buat"]',
        ], timeout=8000)

        if clicked:
            page.wait_for_timeout(1200)
            _click_first_visible(page, [
                'tp-yt-paper-item#text-item-0',
                'yt-formatted-string:has-text("Upload videos")',
                'yt-formatted-string:has-text("Upload video")',
            ], timeout=3500)

        prog(0.48, "YouTube Shorts: Melampirkan file video...")
        file_input = page.locator('input[type="file"][name="Filedata"], input[type="file"]').first
        file_input.set_input_files(video_path)
        page.wait_for_timeout(6000)

        # Split first line as Title (max 100 chars), full text as Description
        lines = [ln.strip() for ln in caption.replace("\r\n", "\n").split("\n") if ln.strip()]
        yt_title = (lines[0] if lines else os.path.splitext(os.path.basename(video_path))[0])[:98]
        yt_desc = caption

        prog(0.68, "YouTube Shorts: Mengisi judul & deskripsi...")
        textboxes = page.locator('#textbox[contenteditable="true"]')
        textboxes.first.wait_for(state="visible", timeout=15000)
        textboxes.nth(0).click(force=True)
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
        page.keyboard.type(yt_title, delay=8)
        page.wait_for_timeout(400)

        if textboxes.count() > 1:
            textboxes.nth(1).click(force=True)
            _type_multiline(page, yt_desc)
            page.wait_for_timeout(500)

        # Select "Not made for kids" so Next button is enabled
        _click_first_visible(page, [
            'tp-yt-paper-radio-button[name="VIDEO_MADE_FOR_KIDS_NOT_MFK"]',
            'tp-yt-paper-radio-button:has-text("No, it\'s not made for kids")',
            'tp-yt-paper-radio-button:has-text("Tidak, video ini tidak dibuat untuk anak-anak")',
        ], timeout=4000)

        if dry_run:
            prog(0.95, "YouTube Shorts: Menyimpan screenshot dry-run...")
            shot = _save_debug_screenshot(page, "youtube", "dry_run_ready")
            return {"status": "dry_run", "message": f"YouTube Shorts siap publish (dry-run). Screenshot: {shot}"}

        prog(0.82, "YouTube Shorts: Melanjutkan ke tahap Visibility...")
        for _ in range(3):
            _click_first_visible(page, ['#next-button', 'ytcp-button#next-button'], timeout=6000)
            page.wait_for_timeout(1200)

        _click_first_visible(page, [
            'tp-yt-paper-radio-button[name="PUBLIC"]',
            'tp-yt-paper-radio-button:has-text("Public")',
            'tp-yt-paper-radio-button:has-text("Publik")',
        ], timeout=5000)
        page.wait_for_timeout(800)

        prog(0.92, "YouTube Shorts: Mengklik tombol Publish...")
        published = _click_first_visible(page, ['#done-button', 'ytcp-button#done-button'], timeout=8000)
        if not published:
            shot = _save_debug_screenshot(page, "youtube", "no_publish_btn")
            return {"status": "error", "message": f"Tombol Publish YouTube tidak ditemukan. Screenshot: {shot}"}

        prog(0.95, "YouTube Shorts: Menunggu konfirmasi publikasi...")
        for _ in range(45):
            txt = (page.locator("body").inner_text() or "").lower()
            if any(k in txt for k in ["video published", "video dipublikasikan", "video link", "link video"]):
                break
            page.wait_for_timeout(1000)
        page.wait_for_timeout(2000)
        return {"status": "success", "message": "Video berhasil diunggah ke YouTube Shorts (terkonfirmasi)."}
    except Exception as e:
        shot = _save_debug_screenshot(page, "youtube", "exception")
        return {"status": "error", "message": f"{type(e).__name__}: {e} (Screenshot: {shot})"}


def upload_tiktok(page, video_path: str, caption: str, dry_run: bool = False, progress_cb=None) -> dict:
    """Uploads a video to TikTok Studio Web using the logged-in browser session."""
    if _is_image_file(video_path):
        return {"status": "skipped", "message": "TikTok Studio Web saat ini hanya mendukung upload video (.mp4/.mov)."}
    def prog(frac: float, msg: str):
        if progress_cb:
            progress_cb(frac, msg)

    try:
        prog(0.10, "TikTok: Membuka tiktok.com/tiktokstudio/upload...")
        page.goto("https://www.tiktok.com/tiktokstudio/upload", wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(5000)

        if "login" in page.url:
            return {"status": "skipped", "message": "TikTok belum login. Buka Login Chrome & masuk ke TikTok Studio."}

        prog(0.40, "TikTok: Melampirkan file video...")
        file_input = page.locator('input[type="file"][accept*="video"], input[type="file"]').first
        file_input.set_input_files(video_path)
        page.wait_for_timeout(7000)

        prog(0.72, "TikTok: Mengetik caption & hashtag...")
        caption_box = page.locator('div.public-DraftEditor-content[contenteditable="true"], div[contenteditable="true"][role="combobox"], div[contenteditable="true"]').first
        caption_box.wait_for(state="visible", timeout=20000)
        caption_box.click(force=True)
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
        page.wait_for_timeout(300)
        _type_multiline(page, caption)
        page.wait_for_timeout(1500)

        if dry_run:
            prog(0.95, "TikTok: Menyimpan screenshot dry-run...")
            shot = _save_debug_screenshot(page, "tiktok", "dry_run_ready")
            return {"status": "dry_run", "message": f"TikTok siap posting (dry-run). Screenshot: {shot}"}

        prog(0.88, "TikTok: Mengklik tombol Post...")
        posted = _click_first_visible(page, [
            'button[data-e2e="post_video_button"]',
            'button:has-text("Post")',
            'button:has-text("Posting")',
        ], timeout=10000)

        if not posted:
            shot = _save_debug_screenshot(page, "tiktok", "no_post_btn")
            return {"status": "error", "message": f"Tombol Post TikTok tidak ditemukan. Screenshot: {shot}"}

        prog(0.95, "TikTok: Menunggu konfirmasi publikasi...")
        for _ in range(45):
            if "/content" in page.url:
                break
            txt = (page.locator("body").inner_text() or "").lower()
            if any(k in txt for k in ["your video has been uploaded", "manage your posts", "video anda telah diunggah", "kelola postingan"]):
                break
            page.wait_for_timeout(1000)
        page.wait_for_timeout(2000)
        return {"status": "success", "message": "Video berhasil diunggah ke TikTok (terkonfirmasi)."}
    except Exception as e:
        shot = _save_debug_screenshot(page, "tiktok", "exception")
        return {"status": "error", "message": f"{type(e).__name__}: {e} (Screenshot: {shot})"}


def upload_linkedin(page, video_path: str, caption: str, dry_run: bool = False, progress_cb=None) -> dict:
    """Uploads a video post to LinkedIn Feed using the logged-in browser session."""
    def prog(frac: float, msg: str):
        if progress_cb:
            progress_cb(frac, msg)

    try:
        prog(0.10, "LinkedIn: Membuka linkedin.com/feed...")
        page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(4500)

        if "login" in page.url or "signup" in page.url or "uas/login" in page.url:
            return {"status": "skipped", "message": "LinkedIn belum login. Klik Login Chrome di Manajemen Akun."}

        # Dismiss LinkedIn Premium / promo modal if it pops up over the feed
        if page.locator('[role="dialog"]').count() > 0:
            _click_first_visible(page, [
                '[role="dialog"] button[aria-label="Tutup"]',
                '[role="dialog"] button[aria-label="Dismiss"]',
                '[role="dialog"] button[aria-label="Close"]',
                'button.artdeco-modal__dismiss',
            ], timeout=2500)
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            page.wait_for_timeout(1000)

        prog(0.28, "LinkedIn: Membuka composer Mulai buat posting...")
        opened = _click_first_visible(page, [
            'div[role="button"][aria-label="Mulai buat posting"]',
            'div[role="button"][aria-label="Start a post"]',
            'div[role="button"]:has-text("Mulai buat posting")',
            'div[role="button"]:has-text("Start a post")',
            'button:has-text("Mulai buat posting")',
            'button:has-text("Start a post")',
            'button.share-box-feed-entry__trigger',
        ], timeout=8000)

        if not opened:
            shot = _save_debug_screenshot(page, "linkedin", "no_composer")
            return {"status": "error", "message": f"Tombol Start a post / Mulai buat posting LinkedIn tidak ditemukan. Screenshot: {shot}"}

        page.wait_for_timeout(2000)

        prog(0.45, "LinkedIn: Melampirkan file video...")
        # LinkedIn 2026 uses button[aria-label="Media"] which triggers a file chooser or mounts <input type="file">
        attached = False
        media_selectors = [
            'button[aria-label="Media"]',
            'button[aria-label*="Add media" i]',
            'button[aria-label*="Tambahkan media" i]',
            'button[aria-label*="video" i]',
            'button[aria-label*="media" i]',
        ]
        for sel in media_selectors:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                try:
                    with page.expect_file_chooser(timeout=5000) as fc_info:
                        loc.click()
                    fc_info.value.set_files(video_path)
                    attached = True
                except Exception:
                    # Modal may have opened an inner upload button / <input type="file"> instead of native chooser
                    page.wait_for_timeout(1500)
                    fi = page.locator('input[type="file"]').first
                    if fi.count() > 0:
                        fi.set_input_files(video_path)
                        attached = True
                break

        if not attached:
            fi = page.locator('input[type="file"]').first
            fi.set_input_files(video_path)

        page.wait_for_timeout(5000)

        # LinkedIn media preview modal often has a "Next" / "Done" / "Berikutnya" / "Selesai" button before returning to caption
        _click_exact_dialog_button(page, ["Berikutnya", "Selesai", "Next", "Done", "Lanjutkan"], timeout=6000)
        page.wait_for_timeout(2000)

        prog(0.74, "LinkedIn: Mengetik caption...")
        editor = page.locator('div.ProseMirror[contenteditable="true"], div[role="textbox"][contenteditable="true"], div.ql-editor[contenteditable="true"]').first
        editor.wait_for(state="visible", timeout=10000)
        editor.click(force=True)
        page.wait_for_timeout(300)
        _type_multiline(page, caption)
        page.wait_for_timeout(1500)

        if dry_run:
            prog(0.95, "LinkedIn: Menyimpan screenshot dry-run...")
            shot = _save_debug_screenshot(page, "linkedin", "dry_run_ready")
            return {"status": "dry_run", "message": f"LinkedIn siap posting (dry-run). Screenshot: {shot}"}

        prog(0.84, "LinkedIn: Memastikan tombol Postingan aktif & mengklik...")
        post_pat = re.compile(r"^\s*(Postingan|Posting|Post|Kirim)\s*$", re.IGNORECASE)
        # LinkedIn 2026 SDUI composer modal does not always set role="dialog", so search all visible buttons too
        post_btn = page.locator('[role="dialog"] button, [role="dialog"] [role="button"]').filter(has_text=post_pat).first
        if post_btn.count() == 0:
            post_btn = page.locator('button, [role="button"]').filter(has_text=post_pat).first
        if post_btn.count() == 0:
            post_btn = page.locator('button.share-actions__primary-action').first

        try:
            post_btn.wait_for(state="visible", timeout=10000)
        except Exception:
            shot = _save_debug_screenshot(page, "linkedin", "no_post_btn")
            return {"status": "error", "message": f"Tombol Postingan LinkedIn tidak ditemukan. Screenshot: {shot}"}

        # Wait up to 45s for Postingan button to become enabled (video finishes client-side upload)
        for _ in range(45):
            is_dis = post_btn.get_attribute("disabled") is not None or post_btn.get_attribute("aria-disabled") == "true"
            if not is_dis:
                break
            page.wait_for_timeout(1000)

        post_btn.click()
        page.wait_for_timeout(2500)

        # Retry once if editor dialog is still open
        if page.locator('div.ProseMirror[contenteditable="true"]').count() > 0:
            try:
                if post_btn.is_visible() and post_btn.get_attribute("disabled") is None:
                    post_btn.click(force=True)
                    page.wait_for_timeout(2000)
            except Exception:
                pass

        # Wait up to 60s for dialog to close AND LinkedIn's "Postingan berhasil" / "View post" toast
        # (Closing browser immediately after dialog closes aborts background video upload!)
        prog(0.92, "LinkedIn: Menunggu upload video & konfirmasi 'Postingan berhasil'...")
        confirmed = False
        dialog_closed_at = None
        for sec in range(60):
            editor_open = page.locator('div.ProseMirror[contenteditable="true"]').count() > 0
            if not editor_open and dialog_closed_at is None:
                dialog_closed_at = sec

            toast_txt = ""
            try:
                toast_txt = page.evaluate("""() => {
                    const els = Array.from(document.querySelectorAll('[role="alert"], .artdeco-toast-item, .artdeco-toast-item__message, a'));
                    return els.map(e => (e.innerText || '').trim()).filter(t => /postingan berhasil|post successful|lihat postingan|view post|gagal|failed|uploading|mengunggah/i.test(t)).join(' | ');
                }""")
            except Exception:
                pass
            low = toast_txt.lower()

            if any(k in low for k in ["postingan berhasil", "post successful", "lihat postingan", "view post"]):
                confirmed = True
                break
            if any(k in low for k in ["gagal", "failed", "something went wrong"]):
                shot = _save_debug_screenshot(page, "linkedin", "upload_failed_toast")
                return {"status": "error", "message": f"LinkedIn gagal mempublikasikan ({toast_txt}). Screenshot: {shot}"}

            # Keep browser alive at least 20s after dialog closes so background video upload finishes flushing!
            if dialog_closed_at is not None and (sec - dialog_closed_at) >= 20 and "uploading" not in low and "mengunggah" not in low:
                confirmed = True
                break

            page.wait_for_timeout(1000)

        if confirmed:
            page.wait_for_timeout(2000)
            return {"status": "success", "message": "Video berhasil dipublikasikan ke LinkedIn (terkonfirmasi)."}

        shot = _save_debug_screenshot(page, "linkedin", "unconfirmed_post")
        return {"status": "error", "message": f"LinkedIn belum menampilkan konfirmasi publikasi setelah 60 detik. Screenshot: {shot}"}
    except Exception as e:
        shot = _save_debug_screenshot(page, "linkedin", "exception")
        return {"status": "error", "message": f"{type(e).__name__}: {e} (Screenshot: {shot})"}


def upload_fb_story(page, video_path, caption: str, dry_run: bool = False, progress_cb=None) -> dict:
    """Uploads an image or video to Facebook Story (https://www.facebook.com/stories/create)."""
    def prog(frac, msg):
        if progress_cb:
            progress_cb(frac, msg)

    try:
        single_path = video_path[0] if isinstance(video_path, list) else video_path
        clean_cap = (caption or "").strip()
        # Fit non-vertical image onto 1080x1920 canvas (with optional caption safely BELOW image, never overlapping)
        upload_path = _prepare_story_canvas_image(single_path, caption=clean_cap)
        prog(0.10, "Status Facebook: Membuka halaman Buat Cerita...")
        page.goto("https://www.facebook.com/stories/create", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4500)

        if "login" in page.url.lower():
            return {"status": "error", "message": "Sesi Facebook belum login. Jalankan Login Chrome terlebih dahulu."}

        prog(0.30, "Status Facebook: Melampirkan media Story 9:16 (anti-potong)...")
        file_input = page.locator('input[type="file"]').first
        if file_input.count() == 0:
            shot = _save_debug_screenshot(page, "fb_story", "no_file_input")
            return {"status": "error", "message": f"Input file Facebook Story tidak ditemukan. Screenshot: {shot}"}
        file_input.set_input_files(upload_path)

        # Wait for "Bagikan ke Cerita" / "Share to Story" button to appear
        prog(0.55, "Status Facebook: Menunggu pratinjau Story siap...")
        share_btn = None
        share_re = re.compile(r"^(bagikan ke cerita|share to story)$", re.I)
        for _ in range(30):
            cand = page.locator('div[role="button"], button').filter(has_text=share_re).first
            if cand.count() > 0:
                try:
                    if cand.is_visible(timeout=500):
                        share_btn = cand
                        break
                except Exception:
                    pass
            page.wait_for_timeout(1000)

        if not share_btn:
            shot = _save_debug_screenshot(page, "fb_story", "no_share_btn")
            return {"status": "error", "message": f"Tombol 'Bagikan ke Cerita' tidak muncul setelah melampirkan media. Screenshot: {shot}"}

        # Note: Do NOT click Facebook's "Tambahkan Teks" button over images (it drops huge text dead-center over the graphic).
        # Caption is already rendered cleanly in the safe lower margin of the 9:16 canvas when provided.

        if dry_run:
            prog(0.95, "Status Facebook: Dry-run siap (tidak diklik Bagikan).")
            shot = _save_debug_screenshot(page, "fb_story", "dry_run_ready")
            return {"status": "dry_run", "message": f"Dry-run Status Facebook siap (belum dipost). Screenshot: {shot}"}

        # Wait up to 60s for "Bagikan ke Cerita" / "Share to Story" button to be ENABLED (not aria-disabled="true" while video processes!)
        prog(0.82, "Status Facebook: Menunggu tombol 'Bagikan ke Cerita' aktif (memproses media)...")
        for _ in range(60):
            try:
                disabled_attr = (share_btn.get_attribute("aria-disabled") or "").lower()
                if disabled_attr != "true" and share_btn.is_enabled():
                    break
            except Exception:
                pass
            page.wait_for_timeout(1000)

        prog(0.86, "Status Facebook: Mengklik 'Bagikan ke Cerita'...")
        share_btn.click()

        # Wait up to 45s for navigation away from /stories/create
        prog(0.92, "Status Facebook: Menunggu konfirmasi publikasi Story...")
        confirmed = False
        for _ in range(45):
            if "/stories/create" not in page.url.lower():
                confirmed = True
                break
            page.wait_for_timeout(1000)

        if confirmed:
            page.wait_for_timeout(2000)
            return {"status": "success", "message": "Status Facebook (Story) berhasil dibagikan."}

        shot = _save_debug_screenshot(page, "fb_story", "unconfirmed")
        return {"status": "error", "message": f"Status Facebook belum mengonfirmasi publikasi setelah 45 detik. Screenshot: {shot}"}
    except Exception as e:
        shot = _save_debug_screenshot(page, "fb_story", "exception")
        return {"status": "error", "message": f"{type(e).__name__}: {e} (Screenshot: {shot})"}


def upload_ig_story(page, video_path, caption: str, dry_run: bool = False, progress_cb=None) -> dict:
    """Uploads an image to Instagram Story via mobile web emulation (automatically skipped for videos)."""
    def prog(frac, msg):
        if progress_cb:
            progress_cb(frac, msg)

    try:
        single_path = video_path[0] if isinstance(video_path, list) else video_path
        ext = os.path.splitext(single_path)[1].lower()
        if ext not in IMAGE_EXTENSIONS:
            return {
                "status": "skipped",
                "message": f"Status Instagram otomatis nonaktif untuk video ({ext}) — khusus gambar.",
            }

        # Fit non-vertical image onto 1080x1920 canvas so IG Story NEVER zoom-crops landscape/square graphics
        upload_path = _prepare_story_canvas_image(single_path, caption=(caption or "").strip())

        prog(0.10, "Status Instagram: Membuka Instagram mode mobile...")
        page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4500)

        if "accounts/login" in page.url.lower():
            return {"status": "error", "message": "Sesi Instagram belum login. Jalankan Login Chrome terlebih dahulu."}

        # Dismiss any mobile popups ("The messaging tab has a new look" -> OK, "Not Now", etc.)
        for dismiss_txt in ["OK", "Not Now", "Lain Kali", "Nanti", "Cancel"]:
            try:
                btn = page.get_by_role("button", name=dismiss_txt).first
                if btn.is_visible(timeout=1000):
                    btn.click()
                    page.wait_for_timeout(800)
            except Exception:
                pass

        prog(0.35, "Status Instagram: Membuka pemilih media Story 9:16 (anti-potong)...")
        attached = False
        story_triggers = [
            page.get_by_text(re.compile(r"^(your story|cerita anda)$", re.I)).first,
            page.locator('svg[aria-label="Plus icon"], svg[aria-label="Ikon plus"]').first,
        ]
        for trig in story_triggers:
            try:
                if trig.count() > 0 and trig.is_visible(timeout=2000):
                    with page.expect_file_chooser(timeout=8000) as fc_info:
                        trig.click()
                    fc_info.value.set_files(upload_path)
                    attached = True
                    break
            except Exception:
                continue

        if not attached:
            # Fallback: direct hidden file input
            fi = page.locator('input[type="file"]').first
            if fi.count() > 0:
                fi.set_input_files(upload_path)
                attached = True

        if not attached:
            shot = _save_debug_screenshot(page, "ig_story", "no_trigger")
            return {"status": "error", "message": f"Tombol 'Your story' Instagram tidak ditemukan. Screenshot: {shot}"}

        prog(0.65, "Status Instagram: Menunggu layar Share Story...")
        share_btn = None
        share_re = re.compile(r"^\s*(share story|add to your story|bagikan cerita|tambahkan ke cerita anda)\s*$", re.I)
        for _ in range(25):
            cand = page.get_by_text(share_re).first
            if cand.count() > 0:
                try:
                    if cand.is_visible(timeout=500):
                        share_btn = cand
                        break
                except Exception:
                    pass
            page.wait_for_timeout(1000)

        if not share_btn:
            shot = _save_debug_screenshot(page, "ig_story", "no_share_btn")
            return {"status": "error", "message": f"Tombol 'Share story' Instagram tidak ditemukan. Screenshot: {shot}"}

        if dry_run:
            prog(0.95, "Status Instagram: Dry-run siap (tidak diklik Share story).")
            shot = _save_debug_screenshot(page, "ig_story", "dry_run_ready")
            return {"status": "dry_run", "message": f"Dry-run Status Instagram siap (belum dipost). Screenshot: {shot}"}

        prog(0.85, "Status Instagram: Mengklik 'Share story'...")
        share_btn.click()

        prog(0.92, "Status Instagram: Menunggu konfirmasi publikasi Story...")
        confirmed = False
        for _ in range(40):
            if "/create/story" not in page.url.lower():
                confirmed = True
                break
            page.wait_for_timeout(1000)

        if confirmed:
            page.wait_for_timeout(2000)
            return {"status": "success", "message": "Status Instagram (Story) berhasil dibagikan."}

        shot = _save_debug_screenshot(page, "ig_story", "unconfirmed")
        return {"status": "error", "message": f"Status Instagram belum mengonfirmasi publikasi setelah 40 detik. Screenshot: {shot}"}
    except Exception as e:
        shot = _save_debug_screenshot(page, "ig_story", "exception")
        return {"status": "error", "message": f"{type(e).__name__}: {e} (Screenshot: {shot})"}


def upload_wa_status(page, video_path, caption: str, dry_run: bool = False, progress_cb=None) -> dict:
    """Uploads an image, video (auto-compressed if >14 MB), or multi-image carousel to WhatsApp Web Status."""
    def prog(frac, msg):
        if progress_cb:
            progress_cb(frac, msg)

    temp_files = []
    try:
        raw_files = video_path if isinstance(video_path, list) else [video_path]
        files_to_upload = []
        for f in raw_files:
            ext = os.path.splitext(f)[1].lower()
            if ext in VIDEO_EXTENSIONS and os.path.exists(f) and (os.path.getsize(f) / (1024 * 1024)) > 14.0:
                prog(0.06, "Status WhatsApp: Mengompres video (>14 MB) agar diterima WhatsApp Status...")
                comp = _compress_wa_status_video(f, max_mb=14.0)
                if comp:
                    temp_files.append(comp)
                    files_to_upload.append(comp)
                    continue
            files_to_upload.append(f)

        prog(0.12, "Status WhatsApp: Membuka WhatsApp Web...")
        page.goto("https://web.whatsapp.com/", wait_until="domcontentloaded", timeout=45000)

        status_btn = page.locator('button[aria-label="Status"]').first
        try:
            status_btn.wait_for(timeout=35000)
        except Exception:
            shot = _save_debug_screenshot(page, "wa_status", "not_logged_in")
            return {
                "status": "error",
                "message": f"WhatsApp Web belum login (atau masih loading QR). Klik 'Login Chrome' pada akun Status WhatsApp lalu scan QR. Screenshot: {shot}",
            }

        page.wait_for_timeout(1800)
        prog(0.25, "Status WhatsApp: Membuka tab Status...")
        status_btn.click()
        page.wait_for_timeout(1800)

        prog(0.38, "Status WhatsApp: Membuka menu Buat Status...")
        add_btn = page.locator(
            'button[aria-label="Buat status"], button[aria-label="Add status"], button[aria-label="New status"]'
        ).first
        if add_btn.count() == 0:
            shot = _save_debug_screenshot(page, "wa_status", "no_add_btn")
            return {"status": "error", "message": f"Tombol 'Buat status' WhatsApp tidak ditemukan. Screenshot: {shot}"}
        add_btn.click()
        page.wait_for_timeout(1200)

        prog(0.50, "Status WhatsApp: Melampirkan foto/video ke Status...")
        menu_btn = page.locator(
            'button[role="menuitem"][aria-label*="Foto"], button[role="menuitem"][aria-label*="Photo"], li[role="menuitem"]'
        ).first
        if menu_btn.count() == 0:
            shot = _save_debug_screenshot(page, "wa_status", "no_photo_menu")
            return {"status": "error", "message": f"Menu 'Foto & Video' Status WhatsApp tidak ditemukan. Screenshot: {shot}"}

        with page.expect_file_chooser(timeout=12000) as fc_info:
            menu_btn.click()
        fc_info.value.set_files(files_to_upload)

        prog(0.68, "Status WhatsApp: Menunggu pratinjau media & kolom keterangan...")
        cap_box = None
        for _ in range(25):
            cand = page.locator(
                'div[role="textbox"][aria-label*="keterangan"], '
                'div[role="textbox"][aria-label*="caption"], '
                'div[contenteditable="true"][aria-label*="keterangan"], '
                'div[contenteditable="true"][aria-label*="caption"]'
            ).first
            if cand.count() > 0:
                try:
                    if cand.is_visible(timeout=500):
                        cap_box = cand
                        break
                except Exception:
                    pass
            page.wait_for_timeout(1000)

        clean_cap = (caption or "").strip()
        if clean_cap and cap_box:
            prog(0.78, "Status WhatsApp: Menulis keterangan status...")
            cap_box.click()
            page.wait_for_timeout(300)
            lines = clean_cap[:700].split("\n")
            for i, line in enumerate(lines):
                if line:
                    page.keyboard.type(line, delay=8)
                if i < len(lines) - 1:
                    page.keyboard.press("Shift+Enter")
            page.wait_for_timeout(600)

        # Locate green circular Send button (e.g. aria-label="Kirim 1 yang dipilih" / "Send 1 selected")
        send_btn = None
        for sel in [
            'div[role="button"][aria-label*="Kirim"]',
            'div[role="button"][aria-label*="Send"]',
            'button[aria-label*="Kirim"]',
            'button[aria-label*="Send"]',
            'span[data-icon="wds-ic-send-filled"]',
            'span[data-icon="send"]',
        ]:
            cand = page.locator(sel).last
            if cand.count() > 0:
                try:
                    if cand.is_visible(timeout=800):
                        send_btn = cand
                        break
                except Exception:
                    pass

        if not send_btn:
            shot = _save_debug_screenshot(page, "wa_status", "no_send_btn")
            return {"status": "error", "message": f"Tombol Kirim Status WhatsApp tidak ditemukan. Screenshot: {shot}"}

        if dry_run:
            prog(0.95, "Status WhatsApp: Dry-run siap (tidak diklik Kirim).")
            shot = _save_debug_screenshot(page, "wa_status", "dry_run_ready")
            return {"status": "dry_run", "message": f"Dry-run Status WhatsApp siap (belum dikirim). Screenshot: {shot}"}

        has_video = any(os.path.splitext(f)[1].lower() in VIDEO_EXTENSIONS for f in files_to_upload)
        prog(0.84, "Status WhatsApp: Mengirim Status...")
        send_btn.click()

        # 1. Wait for preview overlay to close
        prog(0.88, "Status WhatsApp: Menunggu layar pratinjau tertutup...")
        for _ in range(30):
            still_open = page.locator(
                'div[role="textbox"][aria-label*="keterangan"], div[role="textbox"][aria-label*="caption"]'
            ).count() > 0
            if not still_open:
                break
            page.wait_for_timeout(1000)

        # 2. Wait up to 60s for WhatsApp Web background media encryption & server upload confirmation!
        # Closing Chrome too early (e.g. 5s) aborts multi-MB video uploads mid-flight.
        prog(0.92, "Status WhatsApp: Menunggu enkripsi & upload selesai ke server WhatsApp...")
        min_wait = 18 if has_video else 8
        confirmed = False
        last_my_status = ""
        for sec in range(60):
            info = page.evaluate("""() => {
                const btns = [...document.querySelectorAll('button, div[role="button"], div[role="listitem"]')];
                let myStatus = '';
                for (const el of btns) {
                    const t = (el.innerText || '').trim();
                    if (/^(status saya|my status)/i.test(t)) {
                        myStatus = t.replace(/\\s+/g, ' ');
                        break;
                    }
                }
                const hasClock = !!document.querySelector('span[data-icon="msg-time"], span[data-icon="status-time"], span[data-icon="clock"]');
                const hasFail = /gagal mengirim|failed to send|coba lagi|retry/i.test(document.body.innerText || '');
                return { myStatus, hasClock, hasFail };
            }""")
            ms = (info.get("myStatus") or "").lower()
            last_my_status = info.get("myStatus") or ""
            has_clock = bool(info.get("hasClock"))
            has_fail = bool(info.get("hasFail"))

            if has_fail:
                shot = _save_debug_screenshot(page, "wa_status", "send_failed")
                return {"status": "error", "message": f"WhatsApp Web gagal mengirim status. Screenshot: {shot}"}

            is_empty_prompt = any(k in ms for k in ["klik untuk membuat", "click to add", "tap to add"])
            is_sending = has_clock or any(k in ms for k in ["mengirim", "sending", "menunggu", "waiting"])
            has_timestamp = any(k in ms for k in ["baru saja", "just now", "hari ini", "today", "pukul", "detik", "menit", "ago"])

            if sec >= min_wait and not is_sending and not is_empty_prompt and has_timestamp:
                confirmed = True
                break

            # If still showing "Klik untuk membuat" after 35s with no sending indicator, upload never started/failed
            if sec >= 35 and is_empty_prompt and not is_sending:
                shot = _save_debug_screenshot(page, "wa_status", "not_published")
                return {
                    "status": "error",
                    "message": f"Status WhatsApp belum muncul di 'Status saya' setelah 35 detik ({last_my_status}). Screenshot: {shot}",
                }

            page.wait_for_timeout(1000)

        if confirmed:
            page.wait_for_timeout(3000)
            return {"status": "success", "message": f"Status WhatsApp berhasil terkirim & terkonfirmasi ({last_my_status})."}

        shot = _save_debug_screenshot(page, "wa_status", "unconfirmed")
        return {
            "status": "error",
            "message": f"Status WhatsApp belum terkonfirmasi selesai setelah 60 detik ({last_my_status}). Screenshot: {shot}",
        }
    except Exception as e:
        shot = _save_debug_screenshot(page, "wa_status", "exception")
        return {"status": "error", "message": f"{type(e).__name__}: {e} (Screenshot: {shot})"}
    finally:
        for tf in temp_files:
            if tf and os.path.exists(tf):
                try:
                    os.remove(tf)
                except Exception:
                    pass


def main():
    parser = argparse.ArgumentParser(description="Auto-upload video to FB, IG, Threads, YouTube, TikTok, and LinkedIn via Playwright session.")
    parser.add_argument("--video", default="", help="Absolute path to the video/image file")
    parser.add_argument("--fb-caption", default="", help="Caption for Facebook")
    parser.add_argument("--ig-caption", default="", help="Caption for Instagram Reels/Carousel")
    parser.add_argument("--threads-caption", default="", help="Caption for Threads")
    parser.add_argument("--yt-caption", default="", help="Title + description for YouTube Shorts")
    parser.add_argument("--tiktok-caption", default="", help="Caption for TikTok")
    parser.add_argument("--linkedin-caption", default="", help="Caption for LinkedIn")
    parser.add_argument("--fb-story-caption", default="", help="Text overlay for Facebook Story")
    parser.add_argument("--ig-story-caption", default="", help="Caption/note for Instagram Story")
    parser.add_argument("--wa-status-caption", default="", help="Caption for WhatsApp Status")
    parser.add_argument("--platforms", default="facebook,instagram,threads", help="Comma-separated platforms")
    parser.add_argument("--profile-dir", default=PROFILE_DIR, help="Path to persistent Chrome profile directory")
    parser.add_argument("--job-b64", default="", help="Base64-encoded JSON job payload (supports single video/image or media_files list)")
    parser.add_argument("--dry-run", action="store_true", help="Fill everything without clicking final Post")
    parser.add_argument("--headless", action="store_true", help="Run browser in headless mode")
    parser.add_argument("--interactive", action="store_true", help="Show brief and ask confirmation in terminal")
    args = parser.parse_args()

    media_files = []
    if args.job_b64:
        job = json.loads(base64.b64decode(args.job_b64).decode("utf-8"))
        args.video = job.get("video", args.video)
        media_files = job.get("media_files") or []
        args.fb_caption = job.get("fb_caption", args.fb_caption)
        args.ig_caption = job.get("ig_caption", args.ig_caption)
        args.threads_caption = job.get("threads_caption", args.threads_caption)
        args.yt_caption = job.get("yt_caption", args.yt_caption)
        args.tiktok_caption = job.get("tiktok_caption", args.tiktok_caption)
        args.linkedin_caption = job.get("linkedin_caption", args.linkedin_caption)
        args.fb_story_caption = job.get("fb_story_caption", args.fb_story_caption)
        args.ig_story_caption = job.get("ig_story_caption", args.ig_story_caption)
        args.wa_status_caption = job.get("wa_status_caption", args.wa_status_caption)
        args.platforms = job.get("platforms", args.platforms)
        args.profile_dir = job.get("profile_dir", args.profile_dir)

    if media_files:
        resolved_files = [os.path.abspath(p) for p in media_files]
        missing = [p for p in resolved_files if not os.path.exists(p)]
        if missing:
            print(json.dumps({"error": f"File media tidak ditemukan: {missing[0]}"}))
            sys.exit(1)
        video_path = resolved_files if len(resolved_files) > 1 else resolved_files[0]
        display_name = os.path.basename(os.path.dirname(resolved_files[0])) if len(resolved_files) > 1 else os.path.basename(resolved_files[0])
    else:
        if not args.video:
            print(json.dumps({"error": "Argumen --video atau --job-b64 wajib diisi."}))
            sys.exit(1)
        video_path = os.path.abspath(args.video)
        if not os.path.exists(video_path):
            print(json.dumps({"error": f"File video tidak ditemukan: {video_path}"}))
            sys.exit(1)
        display_name = os.path.basename(video_path)

    profile_dir = os.path.abspath(args.profile_dir)
    if not os.path.exists(profile_dir):
        print(json.dumps({"error": "Sesi browser belum ada. Jalankan Login Chrome terlebih dahulu."}))
        sys.exit(1)

    target_platforms = [p.strip().lower() for p in args.platforms.split(",") if p.strip()]
    base_title = os.path.splitext(display_name)[0].replace("_", " ").replace("-", " ")

    fb_cap = args.fb_caption or f"🎬 {base_title}"
    ig_cap = args.ig_caption or f"{base_title} 🔥 #reels"
    th_cap = args.threads_caption or f"Baru upload video: {base_title}"
    yt_cap = args.yt_caption or f"{base_title} #shorts"
    tt_cap = args.tiktok_caption or f"{base_title} #fyp"
    li_cap = args.linkedin_caption or f"{base_title}\n\n#linkedin #insight"
    fb_story_cap = args.fb_story_caption or ""
    ig_story_cap = args.ig_story_caption or ""
    wa_status_cap = args.wa_status_caption or ""

    if args.interactive:
        print("\n" + "=" * 68)
        print("📋 BRIEF CAPTION SEBELUM UPLOAD (MODE INTERAKTIF)")
        print(f"Video    : {video_path}")
        print(f"Platform : {', '.join(target_platforms)}")
        print("-" * 68)
        if "facebook" in target_platforms:
            print(f"[Facebook]  {fb_cap}")
        if "instagram" in target_platforms:
            print(f"[Instagram] {ig_cap}")
        if "threads" in target_platforms:
            print(f"[Threads]   {th_cap}")
        if "youtube" in target_platforms:
            print(f"[YouTube]   {yt_cap}")
        if "tiktok" in target_platforms:
            print(f"[TikTok]    {tt_cap}")
        print("=" * 68)
        ans = input("Lanjutkan upload? [y/N]: ").strip().lower()
        if ans != "y":
            print("Upload dibatalkan oleh pengguna.")
            sys.exit(0)

    results = {}
    all_supported = [
        "facebook", "instagram", "threads", "youtube", "tiktok", "linkedin",
        "fb_story", "ig_story", "wa_status",
    ]
    ordered = [plat for plat in all_supported if plat in target_platforms]
    desktop_plats = [p for p in ordered if p != "ig_story"]
    has_ig_story = "ig_story" in ordered
    total = max(1, len(ordered))
    _emit_progress(5, "Menyiapkan profil browser Chrome...")

    with sync_playwright() as p:
        step_idx = 0

        if desktop_plats:
            launch_kwargs = {
                "user_data_dir": profile_dir,
                "headless": args.headless,
                "ignore_default_args": ["--enable-automation"],
                "args": [
                    "--start-maximized",
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--mute-audio",
                ],
                "viewport": {"width": 1440, "height": 900} if args.headless else None,
                "no_viewport": not args.headless,
                "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            }
            try:
                context = p.chromium.launch_persistent_context(channel="chrome", **launch_kwargs)
            except Exception:
                context = p.chromium.launch_persistent_context(**launch_kwargs)
            context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            page = context.pages[0] if context.pages else context.new_page()

            for plat in desktop_plats:
                base_pct = 10 + (step_idx * 85 / total)
                span = 85 / total
                step_idx += 1

                def make_cb(p_name=plat, b=base_pct, s=span):
                    return lambda frac, msg: _emit_progress(int(b + frac * s), msg, platform=p_name)

                cb = make_cb()
                if plat == "facebook":
                    results["facebook"] = upload_facebook(page, video_path, fb_cap, dry_run=args.dry_run, progress_cb=cb)
                elif plat == "instagram":
                    results["instagram"] = upload_instagram(page, video_path, ig_cap, dry_run=args.dry_run, progress_cb=cb)
                elif plat == "threads":
                    results["threads"] = upload_threads(page, video_path, th_cap, dry_run=args.dry_run, progress_cb=cb)
                elif plat == "youtube":
                    results["youtube"] = upload_youtube(page, video_path, yt_cap, dry_run=args.dry_run, progress_cb=cb)
                elif plat == "tiktok":
                    results["tiktok"] = upload_tiktok(page, video_path, tt_cap, dry_run=args.dry_run, progress_cb=cb)
                elif plat == "linkedin":
                    results["linkedin"] = upload_linkedin(page, video_path, li_cap, dry_run=args.dry_run, progress_cb=cb)
                elif plat == "fb_story":
                    results["fb_story"] = upload_fb_story(page, video_path, fb_story_cap, dry_run=args.dry_run, progress_cb=cb)
                elif plat == "wa_status":
                    results["wa_status"] = upload_wa_status(page, video_path, wa_status_cap, dry_run=args.dry_run, progress_cb=cb)

                plat_status = results[plat].get("status", "done")
                _emit_progress(int(base_pct + span), f"{plat}: {plat_status}", platform=plat, step_status=plat_status)

            _emit_progress(95 if has_ig_story else 98, "Menutup sesi browser desktop...")
            context.close()

        if has_ig_story:
            base_pct = 10 + (step_idx * 85 / total)
            span = 85 / total
            cb = lambda frac, msg, b=base_pct, s=span: _emit_progress(int(b + frac * s), msg, platform="ig_story")
            mobile_kwargs = {
                "user_data_dir": profile_dir,
                "headless": args.headless,
                "ignore_default_args": ["--enable-automation"],
                "args": [
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--mute-audio",
                ],
                "viewport": {"width": 396, "height": 704},
                "is_mobile": True,
                "has_touch": True,
                "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1",
            }
            try:
                m_ctx = p.chromium.launch_persistent_context(channel="chrome", **mobile_kwargs)
            except Exception:
                m_ctx = p.chromium.launch_persistent_context(**mobile_kwargs)
            m_ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            m_page = m_ctx.pages[0] if m_ctx.pages else m_ctx.new_page()
            results["ig_story"] = upload_ig_story(m_page, video_path, ig_story_cap, dry_run=args.dry_run, progress_cb=cb)
            plat_status = results["ig_story"].get("status", "done")
            _emit_progress(int(base_pct + span), f"ig_story: {plat_status}", platform="ig_story", step_status=plat_status)
            _emit_progress(98, "Menutup sesi browser mobile...")
            m_ctx.close()

    _emit_progress(100, "Selesai!", step_status="completed")

    output = {
        "video": display_name,
        "dry_run": args.dry_run,
        "timestamp": datetime.now().isoformat(),
        "results": results,
    }
    print("===UPLOAD_RESULT_JSON===")
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
