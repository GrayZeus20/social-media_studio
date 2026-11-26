"""
Local Social Media Automation Dashboard Backend (FastAPI) v3.0.
Features:
  - True Multi-Account Registry (unlimited accounts per platform, e.g. 2+ YouTube channels, bulk upload)
  - Per-Account Isolated Chrome Profiles (auto-migrates existing connected FB/IG/Threads sessions)
  - Per-Account Dynamic Captions (only connected & checked accounts)
  - Video Inbox + HTTP Range Video Preview Streaming
  - Reusable Caption Templates with Filter
  - Real-Time Bulk Upload Progress Streaming + History Archive + Auto-Archive to published/
  - Instant WhatsApp Notifications (Fonnte API / CallMeBot API / WhatsApp Web)

Run: uvicorn dashboard.app:app --host 127.0.0.1 --port 8080
"""

import base64
import hashlib
import json
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import urllib.parse
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
INBOX_DIR = BASE_DIR / "inbox"
PUBLISHED_DIR = BASE_DIR / "published"
LOGS_DIR = BASE_DIR / "logs"
DASHBOARD_DIR = BASE_DIR / "dashboard"
PROFILES_ROOT = BASE_DIR / "browser_profiles"

LEGACY_ACCOUNTS_FILE = CONFIG_DIR / "accounts.json"
REGISTRY_FILE = CONFIG_DIR / "accounts_registry.json"
CAPTIONS_FILE = CONFIG_DIR / "captions.json"
TEMPLATES_FILE = CONFIG_DIR / "caption_templates.json"
NOTIFICATIONS_FILE = CONFIG_DIR / "notifications.json"
SCHEDULES_FILE = CONFIG_DIR / "schedules.json"
AI_SETTINGS_FILE = CONFIG_DIR / "ai_settings.json"
SYNC_SETTINGS_FILE = CONFIG_DIR / "sync_settings.json"
SECURITY_FILE = CONFIG_DIR / "security.json"
HISTORY_FILE = LOGS_DIR / "upload_history.json"

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | IMAGE_EXTENSIONS
PLATFORM_META = {
    "facebook": {"label": "Facebook", "max_chars": 63206},
    "instagram": {"label": "Instagram Reels", "max_chars": 2200},
    "threads": {"label": "Threads", "max_chars": 500},
    "youtube": {"label": "YouTube Shorts", "max_chars": 5000},
    "tiktok": {"label": "TikTok", "max_chars": 2200},
    "linkedin": {"label": "LinkedIn", "max_chars": 3000},
    "fb_story": {"label": "Status Facebook", "max_chars": 220},
    "ig_story": {"label": "Status Instagram", "max_chars": 220},
    "wa_status": {"label": "Status WhatsApp", "max_chars": 700},
}
PYTHON_EXE = sys.executable

for _d in (INBOX_DIR, PUBLISHED_DIR, LOGS_DIR, CONFIG_DIR, PROFILES_ROOT):
    _d.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Social Media Automation Dashboard", version="3.0.0")
app.mount("/logs", StaticFiles(directory=str(LOGS_DIR)), name="logs")

ACTIVE_JOBS: Dict[str, dict] = {}
ACTIVE_LOGIN_PROCS: Dict[str, str] = {}
JOBS_LOCK = threading.Lock()
FILE_LOCK = threading.Lock()

PLATFORM_LOGIN_URLS = {
    "facebook": "https://www.facebook.com/",
    "instagram": "https://www.instagram.com/",
    "threads": "https://www.threads.com/",
    "youtube": "https://studio.youtube.com/",
    "tiktok": "https://www.tiktok.com/tiktokstudio/upload",
    "linkedin": "https://www.linkedin.com/feed/",
    "fb_story": "https://www.facebook.com/stories/create",
    "ig_story": "https://www.instagram.com/",
    "wa_status": "https://web.whatsapp.com/",
    "whatsapp": "https://web.whatsapp.com/",
}


def _find_native_chrome() -> Optional[str]:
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
    return shutil.which("chrome") or shutil.which("msedge")


def _kill_profile_chrome(profile_dir: str):
    """Gracefully closes ONLY Chrome processes belonging to `profile_dir` (never touches personal Chrome)."""
    if os.name != "nt":
        return
    import time
    norm = os.path.abspath(profile_dir).replace("'", "''")
    ps = (
        f"$procs = Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*{norm}*' }}; "
        f"foreach ($p in $procs) {{ try {{ $gp = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue; "
        f"if ($gp -and $gp.MainWindowHandle -ne 0) {{ $gp.CloseMainWindow() | Out-Null }} }} catch {{}} }}; "
        f"Start-Sleep -Milliseconds 900; "
        f"$rem = Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*{norm}*' }}; "
        f"foreach ($p in $rem) {{ Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }}"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            timeout=10,
        )
    except Exception:
        pass
    time.sleep(0.8)


def _launch_login_chrome(key: str, profile_dir: str, url: str):
    """Launches a dedicated, VISIBLE foreground Chrome window via ShellExecuteW (works even from background daemons)."""
    chrome_exe = _find_native_chrome()
    if not chrome_exe:
        raise HTTPException(status_code=500, detail="Google Chrome / Edge tidak ditemukan di komputer ini.")
    os.makedirs(profile_dir, exist_ok=True)
    _kill_profile_chrome(profile_dir)

    if os.name == "nt":
        import ctypes
        try:
            ctypes.windll.ole32.CoInitialize(None)
        except Exception:
            pass
        args = (
            f'--user-data-dir="{os.path.abspath(profile_dir)}" '
            f'--new-window --disable-background-mode --no-first-run --no-default-browser-check --start-maximized {url}'
        )
        rc = ctypes.windll.shell32.ShellExecuteW(None, "open", chrome_exe, args, None, 3)  # SW_SHOWMAXIMIZED
        if rc <= 32:
            raise HTTPException(status_code=500, detail=f"ShellExecuteW gagal membuka Chrome (code {rc}).")
        ACTIVE_LOGIN_PROCS[key] = profile_dir
        return rc

    proc = subprocess.Popen(
        [chrome_exe, f"--user-data-dir={profile_dir}", "--new-window", "--no-first-run", url],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    ACTIVE_LOGIN_PROCS[key] = profile_dir
    return proc


def _close_login_chrome(key: str, fallback_profile_dir: str = ""):
    pdir = ACTIVE_LOGIN_PROCS.pop(key, None) or fallback_profile_dir
    if pdir and isinstance(pdir, str):
        _kill_profile_chrome(pdir)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _has_running_job() -> bool:
    with JOBS_LOCK:
        return any(j.get("status") == "running" for j in ACTIVE_JOBS.values())


def _utf8_env() -> dict:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _safe_filename(name: str) -> str:
    base = os.path.basename(name).strip()
    if not base or base in {".", ".."}:
        raise HTTPException(status_code=400, detail="Nama file tidak valid.")
    return base


def _cleanup_old_debug_screenshots(max_keep: int = 40, max_age_days: int = 7) -> dict:
    """Deletes old debug_*.png screenshots from logs/ to keep local disk clean."""
    pngs = sorted(
        [p for p in LOGS_DIR.glob("debug_*.png") if p.is_file()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    now_ts = datetime.now().timestamp()
    cutoff_ts = now_ts - (max_age_days * 86400)
    deleted = 0
    for idx, p in enumerate(pngs):
        if idx >= max_keep or p.stat().st_mtime < cutoff_ts:
            try:
                p.unlink()
                deleted += 1
            except Exception:
                pass
    return {"deleted_count": deleted, "remaining_count": max(0, len(pngs) - deleted)}


def _resolve_media_files(target: Path) -> List[str]:
    """Resolves a single media file or a carousel folder into an ordered list of file paths."""
    if target.is_dir():
        slides = sorted(
            [p for p in target.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS],
            key=lambda p: p.name,
        )
        return [str(p) for p in slides]
    return [str(target)]


def _load_registry() -> List[dict]:
    """Loads multi-account registry; auto-migrates from legacy config/accounts.json on first run."""
    data = _read_json(REGISTRY_FILE, None)
    if isinstance(data, list) and data:
        changed = False
        # Isolate unconnected yt/tiktok/linkedin defaults from shared browser_profile so Chrome windows never collide
        shared_dir = str(BASE_DIR / "browser_profile")
        for a in data:
            if a.get("platform") in {"youtube", "tiktok", "linkedin"} and not a.get("connected") and a.get("profile_dir") == shared_dir:
                iso_dir = PROFILES_ROOT / a["id"]
                iso_dir.mkdir(parents=True, exist_ok=True)
                a["profile_dir"] = str(iso_dir)
                changed = True

        if changed:
            _write_json(REGISTRY_FILE, data)
        return data

    legacy = _read_json(LEGACY_ACCOUNTS_FILE, {"accounts": {}})
    legacy_accs = legacy.get("accounts", {})
    default_dir = str(BASE_DIR / "browser_profile")
    migrated = []
    for plat, meta in PLATFORM_META.items():
        old = legacy_accs.get(plat, {})
        id_val = old.get("page_name") or old.get("username") or old.get("channel_name") or ""
        if id_val in {"", "Belum Login", "Belum Terhubung", "Sesi Browser Aktif"}:
            label = f"{meta['label']} Utama"
        else:
            label = id_val
        migrated.append({
            "id": f"{plat}-default",
            "platform": plat,
            "label": label,
            "profile_dir": default_dir,
            "connected": bool(old.get("connected", False)),
            "is_default": True,
            "created_at": datetime.now().isoformat(),
        })
    _write_json(REGISTRY_FILE, migrated)
    return migrated


def _save_registry(items: List[dict]):
    with FILE_LOCK:
        _write_json(REGISTRY_FILE, items)


def _load_notifications() -> dict:
    default_cfg = {
        "wa_enabled": False,
        "wa_number": "",
        "wa_mode": "fonnte",  # fonnte | callmebot | whatsapp_web
        "fonnte_token": "",
        "callmebot_apikey": "",
        "notify_on_dry_run": False,
        "auto_archive_published": True,
    }
    data = _read_json(NOTIFICATIONS_FILE, None)
    if data is None:
        _write_json(NOTIFICATIONS_FILE, default_cfg)
        return default_cfg
    return {**default_cfg, **data}


def _generate_caption_for_platform(platform: str, topic: str, tone: str = "santai", extra_hashtags: str = "") -> str:
    extra = " ".join(
        t if t.startswith("#") else f"#{t}"
        for t in re.split(r"[\s,]+", (extra_hashtags or "").strip())
        if t
    )
    tag_block = f"\n\n{extra}" if extra else ""
    inline_tag = f" {extra}" if extra else ""
    t = (tone or "santai").lower()

    if t == "singkat":
        if platform in ("threads", "fb_story", "ig_story", "wa_status"):
            return f"{topic}."
        return f"{topic}.{tag_block}".strip()

    if platform == "facebook":
        if t == "profesional":
            return f"{topic}.\n\nRingkasan singkat dari progres yang sedang dikerjakan. Masukan dan diskusi sangat terbuka.{tag_block}"
        if t == "hook":
            return f"Hal yang sering terlewat saat membahas {topic}.\n\nBagaimana pengalaman kalian sejauh ini?{tag_block}"
        if t == "edukatif":
            return f"Catatan singkat: {topic}.\n\nSemoga poin intinya membantu untuk referensi harian.{tag_block}"
        return f"Update singkat soal {topic}. Menurut kalian gimana?{tag_block}"

    if platform == "instagram":
        if t == "profesional":
            return f"{topic}.\n\nRingkasan singkat untuk referensi kerja harian.{tag_block}"
        if t == "hook":
            return f"Satu detail kecil di {topic} yang pengaruhnya cukup besar.\n\nKalian tim yang mana?{tag_block}"
        if t == "edukatif":
            return f"Ringkasan singkat: {topic}.\n\nSemoga bisa langsung dipraktikkan.{tag_block}"
        return f"{topic}.\n\nBerbagi sedikit update hari ini.{tag_block}"

    if platform == "threads":
        if t == "profesional":
            return f"Catatan singkat soal {topic}. Bagaimana pendekatan kalian biasanya?"
        if t == "hook":
            return f"Menariknya soal {topic}, sering kali bagian sederhananya justru paling ngaruh. Setuju?"
        if t == "edukatif":
            return f"Berbagi ringkasan singkat soal {topic}. Bagian mana yang paling relevan buat kalian?"
        return f"Baru selesai kerjain {topic}. Menurut kalian gimana?"

    if platform == "youtube":
        if t == "profesional":
            return f"{topic}\n\nRingkasan singkat dan terstruktur mengenai {topic}.{tag_block}"
        if t == "hook":
            return f"Detail penting di balik {topic}\n\nPembahasan singkat mengenai {topic}.{tag_block}"
        if t == "edukatif":
            return f"Ringkasan cepat: {topic}\n\nPoin praktis tentang {topic}.{tag_block}"
        return f"{topic}\n\nUpdate singkat tentang {topic}.{tag_block}"

    if platform == "linkedin":
        if t == "profesional":
            return f"{topic}.\n\nSedikit dokumentasi dan ringkasan dari implementasi terbaru agar proses kerja lebih rapi dan terukur.{tag_block}"
        if t == "hook":
            return f"Satu hal yang sering terlewat saat membangun {topic}.\n\nBagaimana pendekatan tim Anda untuk kasus serupa?{tag_block}"
        if t == "edukatif":
            return f"Ringkasan praktis: {topic}.\n\nSemoga catatan singkat ini bermanfaat sebagai referensi workflow harian.{tag_block}"
        return f"Berbagi progres singkat mengenai {topic}.\n\nTerbuka untuk masukan dari rekan-rekan di sini.{tag_block}"

    if platform in ("fb_story", "ig_story"):
        if t == "edukatif":
            return f"Catatan singkat: {topic}"
        return f"{topic}"

    if platform == "wa_status":
        if t == "profesional":
            return f"Update singkat: {topic}."
        if t == "edukatif":
            return f"Berbagi sedikit catatan soal {topic}."
        return f"Update terbaru: {topic}"

    # tiktok
    if t == "profesional":
        return f"{topic}. Ringkasan singkat prosesnya.{inline_tag}".strip()
    if t == "hook":
        return f"Detail kecil di {topic} yang sering terlewat.{inline_tag}".strip()
    if t == "edukatif":
        return f"Ringkasan cepat soal {topic}.{inline_tag}".strip()
    return f"Update singkat soal {topic}.{inline_tag}".strip()


def _default_video_record(filename: str) -> dict:
    """New media starts with EMPTY captions by default; excludes ig_story automatically for videos."""
    p = Path(filename)
    stem = p.stem
    is_video = p.suffix.lower() in VIDEO_EXTENSIONS
    title = re.sub(r"[_-]+", " ", stem).strip() or "Konten Baru"
    accounts = _load_registry()
    connected_accounts = [
        a for a in accounts
        if a.get("connected") and not (is_video and a.get("platform") == "ig_story")
    ]
    selected_ids = [a["id"] for a in connected_accounts]
    return {
        "topic": title,
        "selected_account_ids": selected_ids,
        "account_captions": {},
        "status": "draft",
        "updated_at": datetime.now().isoformat(),
    }


def _load_templates() -> List[dict]:
    """Loads per-account caption templates (backward-compatible with legacy multi-platform templates)."""
    data = _read_json(TEMPLATES_FILE, None)
    if isinstance(data, list):
        return data
    accounts = _load_registry()
    connected = [a for a in accounts if a.get("connected")]
    default_acc = connected[0] if connected else (accounts[0] if accounts else {"id": "facebook-default", "label": "Facebook Utama", "platform": "facebook"})
    default_templates = [
        {
            "id": "tpl-edukasi",
            "name": "Edukasi",
            "account_id": default_acc["id"],
            "account_label": default_acc["label"],
            "platform": default_acc["platform"],
            "content": "{topic}\n\nSimak poin pentingnya di konten ini. Bagikan ke teman yang membutuhkan!\n\n#edukasi #tips #{tag}",
            "created_at": datetime.now().isoformat(),
        },
    ]
    _write_json(TEMPLATES_FILE, default_templates)
    return default_templates


def _check_profile_cookies(profile_dir: str) -> Dict[str, bool]:
    """Checks which platforms are logged in inside a specific Chrome profile directory."""
    if not os.path.exists(profile_dir):
        return {k: False for k in PLATFORM_META}
    script = BASE_DIR / "scripts" / "login_accounts.py"
    proc = subprocess.run(
        [PYTHON_EXE, str(script), "--check-json", "--profile-dir", profile_dir],
        cwd=str(BASE_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_utf8_env(),
        timeout=35,
    )
    out = proc.stdout or ""
    if "===SESS_JSON===" in out:
        return json.loads(out.split("===SESS_JSON===")[-1].strip())
    raise RuntimeError(proc.stderr or out or "Gagal membaca cookie profil.")


def _send_wa_notification(text: str, profile_dir: str = "") -> dict:
    cfg = _load_notifications()
    if not cfg.get("wa_enabled"):
        return {"ok": False, "skipped": True, "message": "Notifikasi WA nonaktif."}
    script = BASE_DIR / "scripts" / "notify_wa.py"
    cmd = [
        PYTHON_EXE,
        str(script),
        "--phone", str(cfg.get("wa_number", "")),
        "--text", text,
        "--mode", str(cfg.get("wa_mode", "fonnte")),
        "--profile-dir", profile_dir or str(PROFILES_ROOT / "whatsapp_web"),
        "--fonnte-token", str(cfg.get("fonnte_token", "")),
        "--callmebot-apikey", str(cfg.get("callmebot_apikey", "")),
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_utf8_env(),
            timeout=60,
        )
        out = (proc.stdout or "").strip()
        if out:
            return json.loads(out.splitlines()[-1])
        return {"ok": False, "message": proc.stderr or "Tidak ada respon dari notify_wa.py"}
    except Exception as e:
        return {"ok": False, "message": f"Gagal kirim WA: {e}"}


# ── Pydantic Models ───────────────────────────────────────────────────────────

class AccountCreate(BaseModel):
    platform: str
    label: str


class AccountPatch(BaseModel):
    label: Optional[str] = None


class CaptionSaveRequest(BaseModel):
    topic: str = ""
    selected_account_ids: List[str] = []
    account_captions: Dict[str, str] = {}
    status: str = "ready"


class CaptionGenerateRequest(BaseModel):
    topic: str = ""
    tone: str = "santai"
    extra_hashtags: Optional[str] = ""
    custom_prompt: Optional[str] = ""
    filename: Optional[str] = ""
    use_ai: bool = True


class AISettingsUpdate(BaseModel):
    enabled: bool = True
    model: str = "gemini-2.5-flash"
    api_key: str = ""


class SyncSettingsUpdate(BaseModel):
    enabled: bool = False
    watch_folder: str = ""
    action_mode: str = "copy"  # copy | move
    auto_queue_schedule_id: str = ""


class TemplateCreate(BaseModel):
    name: str
    account_id: str = ""
    content: str = ""
    facebook: str = ""
    instagram: str = ""
    threads: str = ""
    youtube: str = ""
    tiktok: str = ""
    linkedin: str = ""
    fb_story: str = ""
    ig_story: str = ""
    wa_status: str = ""


class BulkPublishRequest(BaseModel):
    filename: str
    topic: Optional[str] = None
    selected_account_ids: List[str] = []
    account_captions: Dict[str, str] = {}
    dry_run: bool = True
    headless: bool = True


class NotificationUpdate(BaseModel):
    wa_enabled: bool = False
    wa_number: str = ""
    wa_mode: str = "fonnte"
    fonnte_token: str = ""
    callmebot_apikey: str = ""
    notify_on_dry_run: bool = False
    auto_archive_published: bool = True


class ScheduleCreateRequest(BaseModel):
    schedule_type: str = "single"  # single | queue
    filename: str = ""
    queue_name: str = ""
    queue_files: List[str] = []
    recurrence: str = "once"  # once | daily | weekly
    scheduled_at: str = ""  # ISO local datetime for 'once', optional for daily/weekly
    time_of_day: str = "09:00"  # HH:MM for daily/weekly
    days_of_week: List[int] = []  # 0=Mon .. 6=Sun for weekly
    topic: Optional[str] = None
    selected_account_ids: List[str] = []
    caption_mode: str = "ai"  # ai | template | manual
    template_id: str = ""
    ai_tone: str = "santai"
    account_captions: Dict[str, str] = {}
    dry_run: bool = False
    enabled: bool = True


class ScheduleBulkCreateRequest(BaseModel):
    items: List[ScheduleCreateRequest]


class ScheduleUpdateRequest(BaseModel):
    queue_name: Optional[str] = None
    queue_files: Optional[List[str]] = None
    recurrence: Optional[str] = None
    scheduled_at: Optional[str] = None
    time_of_day: Optional[str] = None
    days_of_week: Optional[List[int]] = None
    topic: Optional[str] = None
    selected_account_ids: Optional[List[str]] = None
    caption_mode: Optional[str] = None
    template_id: Optional[str] = None
    ai_tone: Optional[str] = None
    account_captions: Optional[Dict[str, str]] = None
    dry_run: Optional[bool] = None
    enabled: Optional[bool] = None


# ── Routes: Frontend ──────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
def serve_dashboard():
    index_path = DASHBOARD_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="dashboard/index.html tidak ditemukan.")
    return HTMLResponse(
        index_path.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


# ── Routes: Multi-Account Management ──────────────────────────────────────────

@app.get("/api/accounts")
def list_accounts():
    return {"accounts": _load_registry(), "platforms": PLATFORM_META}


@app.post("/api/accounts")
def create_account(payload: AccountCreate):
    plat = payload.platform.strip().lower()
    if plat not in PLATFORM_META:
        raise HTTPException(status_code=400, detail=f"Platform tidak dikenal: {plat}")
    label = payload.label.strip() or f"{PLATFORM_META[plat]['label']} Baru"
    acc_id = f"{plat}-{uuid.uuid4().hex[:6]}"
    pdir = PROFILES_ROOT / acc_id
    pdir.mkdir(parents=True, exist_ok=True)
    new_acc = {
        "id": acc_id,
        "platform": plat,
        "label": label,
        "profile_dir": str(pdir),
        "connected": False,
        "is_default": False,
        "created_at": datetime.now().isoformat(),
    }
    items = _load_registry()
    items.append(new_acc)
    _save_registry(items)
    return {"ok": True, "account": new_acc, "accounts": items}


@app.put("/api/accounts/{account_id}")
def update_account(account_id: str, payload: AccountPatch):
    items = _load_registry()
    found = None
    for a in items:
        if a["id"] == account_id:
            if payload.label is not None and payload.label.strip():
                a["label"] = payload.label.strip()
            found = a
            break
    if not found:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    _save_registry(items)
    return {"ok": True, "account": found, "accounts": items}


@app.delete("/api/accounts/{account_id}")
def delete_account(account_id: str):
    items = _load_registry()
    target = next((a for a in items if a["id"] == account_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    items = [a for a in items if a["id"] != account_id]
    _save_registry(items)
    return {"ok": True, "deleted": account_id, "accounts": items}


@app.post("/api/accounts/{account_id}/login")
def login_single_account(account_id: str):
    """Opens a dedicated foreground Chrome window directly (zero terminal popup)."""
    items = _load_registry()
    acc = next((a for a in items if a["id"] == account_id), None)
    if not acc:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    url = PLATFORM_LOGIN_URLS.get(acc["platform"], "https://www.google.com/")
    try:
        _launch_login_chrome(account_id, acc["profile_dir"], url)
        return {
            "ok": True,
            "account_id": account_id,
            "label": acc["label"],
            "message": f"Jendela Chrome baru untuk '{acc['label']}' sudah dibuka. Setelah login selesai, klik 'Selesai Login & Simpan'.",
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal membuka Chrome login: {e}")


@app.post("/api/accounts/{account_id}/login/finish")
def finish_single_account_login(account_id: str):
    """Closes the dedicated login Chrome window, verifies cookies, and updates connected status."""
    items = _load_registry()
    acc = next((a for a in items if a["id"] == account_id), None)
    if not acc:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    _close_login_chrome(account_id, acc["profile_dir"])
    try:
        res = _check_profile_cookies(acc["profile_dir"])
        acc["connected"] = bool(res.get(acc["platform"], False))
        _save_registry(items)
        return {
            "ok": True,
            "connected": acc["connected"],
            "accounts": items,
            "message": (
                f"Berhasil! Akun '{acc['label']}' sekarang terhubung (✓)."
                if acc["connected"]
                else f"Sesi login '{acc['label']}' belum terdeteksi. Pastikan sudah masuk ke beranda sebelum klik Selesai."
            ),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal verifikasi sesi (pastikan jendela Chrome login sudah tertutup): {e}")


@app.post("/api/accounts/check-sessions")
def check_all_sessions():
    """Checks cookie login status across all unique profile directories in the registry."""
    if _has_running_job():
        raise HTTPException(status_code=409, detail="Tunggu proses upload selesai sebelum memeriksa sesi.")
    items = _load_registry()
    unique_dirs = list({a["profile_dir"] for a in items})
    dir_results: Dict[str, Dict[str, bool]] = {}
    errors = []
    for pdir in unique_dirs:
        try:
            dir_results[pdir] = _check_profile_cookies(pdir)
        except Exception as e:
            errors.append(f"{Path(pdir).name}: {e}")
            dir_results[pdir] = {}

    for a in items:
        res = dir_results.get(a["profile_dir"], {})
        if a["platform"] in res:
            a["connected"] = bool(res[a["platform"]])

    _save_registry(items)
    return {"ok": len(errors) == 0, "accounts": items, "errors": errors}


# ── Routes: Notifications & Settings ──────────────────────────────────────────

@app.get("/api/notifications")
def get_notifications():
    return _load_notifications()


@app.put("/api/notifications")
def update_notifications(payload: NotificationUpdate):
    cfg = payload.model_dump()
    with FILE_LOCK:
        _write_json(NOTIFICATIONS_FILE, cfg)
    return {"ok": True, "config": cfg}


@app.post("/api/notifications/test")
def test_notification():
    cfg = _load_notifications()
    if cfg.get("wa_mode") == "whatsapp_web" and _has_running_job():
        raise HTTPException(status_code=409, detail="Tunggu proses upload selesai sebelum tes WA Web.")
    msg = f"[Social Media Studio] Tes notifikasi WhatsApp berhasil! ({datetime.now().strftime('%d %b %H:%M')})"
    return _send_wa_notification(msg)


@app.post("/api/notifications/login-wa")
def open_wa_login():
    pdir = str(PROFILES_ROOT / "whatsapp_web")
    try:
        _launch_login_chrome("whatsapp_web", pdir, PLATFORM_LOGIN_URLS["whatsapp"])
        return {"ok": True, "message": "Jendela Chrome baru untuk WhatsApp Web dibuka. Scan QR sekali, lalu klik 'Selesai Login WA'."}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal membuka WhatsApp Web: {e}")


@app.post("/api/notifications/login-wa/finish")
def finish_wa_login():
    _close_login_chrome("whatsapp_web", str(PROFILES_ROOT / "whatsapp_web"))
    return {"ok": True, "message": "Sesi WhatsApp Web disimpan. Silakan klik 'Kirim Tes WA' untuk menguji."}


# ── Routes: Videos, Streaming & Published Archive ─────────────────────────────

@app.get("/api/videos")
def list_videos():
    captions_db = _read_json(CAPTIONS_FILE, {})
    items = []
    for entry in sorted(INBOX_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if entry.is_dir():
            slides = sorted(
                [p for p in entry.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS],
                key=lambda p: p.name,
            )
            if not slides:
                continue
            total_bytes = sum(s.stat().st_size for s in slides)
            media_type = "carousel"
            stream_urls = [
                f"/api/videos/{urllib.parse.quote(entry.name)}/slide/{urllib.parse.quote(s.name)}"
                for s in slides
            ]
            stream_url = stream_urls[0]
            slide_count = len(slides)
        else:
            ext = entry.suffix.lower()
            if not entry.is_file() or ext not in MEDIA_EXTENSIONS:
                continue
            total_bytes = entry.stat().st_size
            media_type = "image" if ext in IMAGE_EXTENSIONS else "video"
            stream_url = f"/api/videos/{urllib.parse.quote(entry.name)}/stream"
            stream_urls = [stream_url]
            slide_count = 1

        saved = captions_db.get(entry.name)
        if saved and "account_captions" in saved:
            cap = saved
        else:
            cap = _default_video_record(entry.name)
            if saved:
                cap["topic"] = saved.get("topic") or cap["topic"]
                cap["status"] = saved.get("status", "draft")
                for a in _load_registry():
                    if a.get("connected") and saved.get(a["platform"]):
                        cap["account_captions"][a["id"]] = saved[a["platform"]]
        items.append({
            "filename": entry.name,
            "media_type": media_type,
            "slide_count": slide_count,
            "path": str(entry),
            "stream_url": stream_url,
            "stream_urls": stream_urls,
            "size_bytes": total_bytes,
            "size_mb": round(total_bytes / (1024 * 1024), 2),
            "modified_at": datetime.fromtimestamp(entry.stat().st_mtime).isoformat(),
            "caption": cap,
        })
    return {"videos": items, "inbox_dir": str(INBOX_DIR)}


@app.get("/api/videos/{filename}/stream")
def stream_video(filename: str):
    safe = _safe_filename(filename)
    target = INBOX_DIR / safe
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Media tidak ditemukan.")
    mime, _ = mimetypes.guess_type(str(target))
    return FileResponse(path=str(target), media_type=mime or "application/octet-stream")


@app.get("/api/videos/{carousel_name}/slide/{slide_name}")
def stream_carousel_slide(carousel_name: str, slide_name: str):
    c_safe = _safe_filename(carousel_name)
    s_safe = _safe_filename(slide_name)
    target = INBOX_DIR / c_safe / s_safe
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Slide carousel tidak ditemukan.")
    mime, _ = mimetypes.guess_type(str(target))
    return FileResponse(path=str(target), media_type=mime or "image/png")


@app.post("/api/videos/upload-carousel")
async def upload_carousel_files(files: List[UploadFile] = File(...)):
    if len(files) < 2:
        raise HTTPException(status_code=400, detail="Carousel memerlukan minimal 2 file gambar.")
    if len(files) > 10:
        raise HTTPException(status_code=400, detail="Maksimal 10 gambar per carousel.")
    for f in files:
        ext = Path(_safe_filename(f.filename or "")).suffix.lower()
        if ext not in IMAGE_EXTENSIONS:
            raise HTTPException(status_code=400, detail=f"Carousel hanya mendukung gambar (.jpg/.png/.webp), bukan {ext}.")

    first_stem = re.sub(r"[^a-zA-Z0-9_-]+", "-", Path(_safe_filename(files[0].filename or "slide")).stem).strip("-")[:24] or "slide"
    folder_name = f"carousel_{first_stem}_{datetime.now().strftime('%H%M%S')}"
    folder_path = INBOX_DIR / folder_name
    folder_path.mkdir(parents=True, exist_ok=True)

    for idx, f in enumerate(files, start=1):
        safe_name = _safe_filename(f.filename or f"slide_{idx}.png")
        dest = folder_path / f"{idx:02d}_{safe_name}"
        with open(dest, "wb") as out:
            shutil.copyfileobj(f.file, out)

    with FILE_LOCK:
        captions_db = _read_json(CAPTIONS_FILE, {})
        captions_db[folder_name] = _default_video_record(folder_name)
        _write_json(CAPTIONS_FILE, captions_db)

    return {"ok": True, "filename": folder_name, "media_type": "carousel", "slide_count": len(files), "caption": captions_db[folder_name]}


@app.get("/api/published")
def list_published():
    items = []
    for entry in sorted(PUBLISHED_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if entry.is_dir():
            slides = [p for p in entry.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS]
            if not slides:
                continue
            total_bytes = sum(s.stat().st_size for s in slides)
            mtype = "carousel"
        else:
            ext = entry.suffix.lower()
            if not entry.is_file() or ext not in MEDIA_EXTENSIONS:
                continue
            total_bytes = entry.stat().st_size
            mtype = "image" if ext in IMAGE_EXTENSIONS else "video"
        items.append({
            "filename": entry.name,
            "media_type": mtype,
            "size_mb": round(total_bytes / (1024 * 1024), 2),
            "archived_at": datetime.fromtimestamp(entry.stat().st_mtime).isoformat(),
        })
    return {"published": items, "published_dir": str(PUBLISHED_DIR)}


@app.post("/api/published/{filename}/restore")
def restore_published(filename: str):
    safe = _safe_filename(filename)
    src = PUBLISHED_DIR / safe
    if not src.exists():
        raise HTTPException(status_code=404, detail="File arsip tidak ditemukan.")
    shutil.move(str(src), str(INBOX_DIR / safe))
    return {"ok": True, "restored": safe}


@app.post("/api/videos/upload-file")
async def upload_video_file(file: UploadFile = File(...)):
    filename = _safe_filename(file.filename or "")
    ext = Path(filename).suffix.lower()
    if ext not in MEDIA_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Format tidak didukung ({ext}). Gunakan Video (.mp4/.mov/.mkv/.webm) atau Gambar (.jpg/.jpeg/.png/.webp).",
        )
    dest = INBOX_DIR / filename
    with open(dest, "wb") as out:
        shutil.copyfileobj(file.file, out)

    with FILE_LOCK:
        captions_db = _read_json(CAPTIONS_FILE, {})
        if filename not in captions_db or "account_captions" not in captions_db[filename]:
            captions_db[filename] = _default_video_record(filename)
            _write_json(CAPTIONS_FILE, captions_db)

    return {"ok": True, "filename": filename, "caption": captions_db[filename]}


@app.post("/api/videos/upload-bulk")
async def upload_bulk_files(files: List[UploadFile] = File(...)):
    """Uploads multiple videos and/or images individually into inbox/ (each file gets empty default captions)."""
    if not files:
        raise HTTPException(status_code=400, detail="Tidak ada file yang dipilih.")
    uploaded = []
    skipped = []
    with FILE_LOCK:
        captions_db = _read_json(CAPTIONS_FILE, {})
        for f in files:
            filename = _safe_filename(f.filename or "")
            ext = Path(filename).suffix.lower()
            if ext not in MEDIA_EXTENSIONS:
                skipped.append(filename)
                continue
            dest = INBOX_DIR / filename
            with open(dest, "wb") as out:
                shutil.copyfileobj(f.file, out)
            if filename not in captions_db or "account_captions" not in captions_db[filename]:
                captions_db[filename] = _default_video_record(filename)
            uploaded.append(filename)
        _write_json(CAPTIONS_FILE, captions_db)
    if not uploaded:
        raise HTTPException(status_code=400, detail="Tidak ada file video/gambar yang valid.")
    return {"ok": True, "filenames": uploaded, "skipped": skipped}


@app.delete("/api/videos/{filename}")
def delete_video(filename: str):
    safe = _safe_filename(filename)
    target = INBOX_DIR / safe
    if target.exists():
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.is_file():
            target.unlink()
    with FILE_LOCK:
        captions_db = _read_json(CAPTIONS_FILE, {})
        if safe in captions_db:
            del captions_db[safe]
            _write_json(CAPTIONS_FILE, captions_db)
    return {"ok": True, "deleted": safe}


@app.put("/api/captions/{filename}")
def save_caption(filename: str, payload: CaptionSaveRequest):
    safe = _safe_filename(filename)
    with FILE_LOCK:
        captions_db = _read_json(CAPTIONS_FILE, {})
        record = {
            "topic": payload.topic or "",
            "selected_account_ids": payload.selected_account_ids,
            "account_captions": payload.account_captions,
            "status": payload.status,
            "updated_at": datetime.now().isoformat(),
        }
        captions_db[safe] = record
        _write_json(CAPTIONS_FILE, captions_db)
    return {"ok": True, "filename": safe, "caption": record}


def _load_ai_settings() -> dict:
    default_cfg = {
        "enabled": True,
        "model": "gemini-2.5-flash",
        "api_key": "",
    }
    data = _read_json(AI_SETTINGS_FILE, None)
    cfg = {**default_cfg, **(data or {})}
    return cfg


@app.get("/api/ai/settings")
def get_ai_settings():
    cfg = _load_ai_settings()
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "model": cfg.get("model", "gemini-2.5-flash"),
        "has_custom_key": bool((cfg.get("api_key") or "").strip()),
        "has_env_key": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "api_key_masked": ("••••" + cfg["api_key"][-4:]) if len((cfg.get("api_key") or "").strip()) >= 8 else "",
    }


@app.put("/api/ai/settings")
def update_ai_settings(payload: AISettingsUpdate):
    current = _load_ai_settings()
    updated = {
        "enabled": payload.enabled,
        "model": payload.model.strip() or "gemini-2.5-flash",
        "api_key": payload.api_key.strip() if payload.api_key.strip() else current.get("api_key", ""),
    }
    with FILE_LOCK:
        _write_json(AI_SETTINGS_FILE, updated)
    return {"ok": True, "settings": get_ai_settings()}


@app.post("/api/captions/generate")
def generate_captions(req: CaptionGenerateRequest):
    custom_prompt = (req.custom_prompt or "").strip()
    topic = req.topic.strip() or custom_prompt[:100]
    if not topic:
        raise HTTPException(status_code=400, detail="Isi Topik atau Prompt AI terlebih dahulu.")

    ai_cfg = _load_ai_settings()
    if req.use_ai and not ai_cfg.get("enabled", True):
        raise HTTPException(
            status_code=400,
            detail="AI Caption sedang nonaktif. Aktifkan toggle AI Caption terlebih dahulu untuk generate caption otomatis.",
        )

    effective_key = (ai_cfg.get("api_key") or "").strip() or os.environ.get("GEMINI_API_KEY", "").strip()
    warning = ""

    if req.use_ai and ai_cfg.get("enabled", True) and effective_key:
        media_files: List[str] = []
        if req.filename:
            try:
                safe = _safe_filename(req.filename)
                target = INBOX_DIR / safe
                if target.exists():
                    media_files = _resolve_media_files(target)
            except Exception:
                media_files = []
        try:
            sys.path.insert(0, str(BASE_DIR / "scripts"))
            from ai_caption import generate_ai_captions
            return generate_ai_captions(
                topic=topic,
                tone=req.tone,
                extra_hashtags=req.extra_hashtags or "",
                media_files=media_files,
                api_key=effective_key,
                model=ai_cfg.get("model", "gemini-2.5-flash"),
                custom_prompt=custom_prompt,
            )
        except Exception as e:
            warning = f"Gemini fallback ke template ({e})"

    fallback = {
        plat: _generate_caption_for_platform(plat, topic, req.tone, req.extra_hashtags or "")
        for plat in PLATFORM_META
    }
    fallback["source"] = "template"
    if warning:
        fallback["warning"] = warning
    return fallback


# ── Routes: Templates ─────────────────────────────────────────────────────────

@app.get("/api/templates")
def get_templates(account_id: Optional[str] = None):
    templates = _load_templates()
    if account_id:
        reg_map = {a["id"]: a for a in _load_registry()}
        acc = reg_map.get(account_id)
        plat = acc["platform"] if acc else ""
        filtered = [
            t for t in templates
            if t.get("account_id") == account_id or (not t.get("account_id") and plat and t.get(plat))
        ]
        return {"templates": filtered, "all_count": len(templates)}
    return {"templates": templates, "all_count": len(templates)}


@app.post("/api/templates")
def create_template(payload: TemplateCreate):
    templates = _load_templates()
    reg_map = {a["id"]: a for a in _load_registry()}
    acc = reg_map.get(payload.account_id) if payload.account_id else None
    new_tpl = {
        "id": f"tpl-{uuid.uuid4().hex[:8]}",
        "name": payload.name.strip() or "Template Baru",
        "account_id": acc["id"] if acc else payload.account_id,
        "account_label": acc["label"] if acc else "",
        "platform": acc["platform"] if acc else "",
        "content": payload.content,
        "created_at": datetime.now().isoformat(),
    }
    if acc and payload.content:
        new_tpl[acc["platform"]] = payload.content
    else:
        for pk in PLATFORM_META:
            val = getattr(payload, pk, "")
            if val:
                new_tpl[pk] = val
    templates.append(new_tpl)
    _write_json(TEMPLATES_FILE, templates)
    return {"ok": True, "template": new_tpl, "templates": templates}


@app.delete("/api/templates/{tpl_id}")
def delete_template(tpl_id: str):
    templates = [t for t in _load_templates() if t.get("id") != tpl_id]
    _write_json(TEMPLATES_FILE, templates)
    return {"ok": True, "templates": templates}


# ── Routes: Bulk Multi-Account Publish, Live Status & History ─────────────────

def _archive_video_file(video_path: Path) -> Optional[str]:
    if not video_path.exists():
        return None
    dest = PUBLISHED_DIR / video_path.name
    if dest.exists():
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = PUBLISHED_DIR / f"{video_path.stem}_{ts}{video_path.suffix}"
    shutil.move(str(video_path), str(dest))
    return dest.name


def _run_bulk_publish_worker(job_id: str, video_path: Path, target_accounts: List[dict], req: BulkPublishRequest):
    results: Dict[str, dict] = {}
    total = max(1, len(target_accounts))
    progress_marker = "===PROGRESS==="
    had_fatal = False
    stderr_all: List[str] = []

    # Run ig_story before fb_story so anti-double Meta cross-post guard can skip duplicate FB Story
    target_accounts = sorted(
        target_accounts,
        key=lambda a: (0 if a["platform"] == "ig_story" else (2 if a["platform"] == "fb_story" else 1)),
    )
    sec_cfg = _load_security_settings()
    dedupe_meta_story = bool(sec_cfg.get("dedupe_meta_story", True))
    ig_story_succeeded = False

    for idx, acc in enumerate(target_accounts):
        acc_id = acc["id"]
        plat = acc["platform"]
        label = acc["label"]
        caption_text = req.account_captions.get(acc_id, "")
        base_pct = int(5 + (idx * 90 / total))
        span = 90 / total

        # Anti-double guard: if ig_story already published an image live, Meta mirrors it to FB Story automatically
        if plat == "fb_story" and ig_story_succeeded and dedupe_meta_story and not req.dry_run:
            skip_res = {
                "status": "skipped",
                "message": "Dilewati otomatis — IG Story sudah tersinkron ke FB Story via Meta (anti-double).",
                "label": label,
                "platform": plat,
            }
            results[acc_id] = skip_res
            with JOBS_LOCK:
                job = ACTIVE_JOBS[job_id]
                job["results"][acc_id] = skip_res
                job["steps_log"].append({
                    "ts": datetime.now().isoformat(),
                    "percent": min(96, int(base_pct + span)),
                    "account": label,
                    "stage": skip_res["message"],
                    "status": "skipped",
                })
            continue

        with JOBS_LOCK:
            job = ACTIVE_JOBS[job_id]
            job["progress"] = base_pct
            job["current_account_id"] = acc_id
            job["current_stage"] = f"[{idx + 1}/{total}] {label}: Menyiapkan browser..."
            job["steps_log"].append({
                "ts": datetime.now().isoformat(),
                "percent": base_pct,
                "account": label,
                "stage": f"Memulai upload ke {label} ({plat.upper()})...",
                "status": "running",
            })

        media_files = _resolve_media_files(video_path)
        payload = {
            "video": media_files[0] if media_files else str(video_path),
            "media_files": media_files,
            "fb_caption": caption_text if plat == "facebook" else "",
            "ig_caption": caption_text if plat == "instagram" else "",
            "threads_caption": caption_text if plat == "threads" else "",
            "yt_caption": caption_text if plat == "youtube" else "",
            "tiktok_caption": caption_text if plat == "tiktok" else "",
            "linkedin_caption": caption_text if plat == "linkedin" else "",
            "fb_story_caption": caption_text if plat == "fb_story" else "",
            "ig_story_caption": caption_text if plat == "ig_story" else "",
            "wa_status_caption": caption_text if plat == "wa_status" else "",
            "platforms": plat,
            "profile_dir": acc["profile_dir"],
        }
        job_b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
        cmd = [PYTHON_EXE, "-u", str(BASE_DIR / "scripts" / "upload_browser.py"), "--job-b64", job_b64]
        if req.dry_run:
            cmd.append("--dry-run")
        if req.headless:
            cmd.append("--headless")

        collected_lines: List[str] = []
        stderr_lines: List[str] = []
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(BASE_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_utf8_env(),
                bufsize=1,
            )

            def _drain(pipe=proc.stderr, buf=stderr_lines):
                if pipe:
                    for ln in pipe:
                        buf.append(ln)

            t_err = threading.Thread(target=_drain, daemon=True)
            t_err.start()

            if proc.stdout:
                for raw_line in proc.stdout:
                    stripped = raw_line.strip()
                    if stripped.startswith(progress_marker):
                        try:
                            evt = json.loads(stripped[len(progress_marker):].strip())
                            sub_pct = int(evt.get("percent", 0))
                            mapped_pct = min(96, int(base_pct + (sub_pct / 100.0) * span))
                            stage_msg = f"[{label}] {evt.get('stage', '')}"
                            with JOBS_LOCK:
                                job = ACTIVE_JOBS[job_id]
                                job["progress"] = mapped_pct
                                job["current_stage"] = stage_msg
                                job["steps_log"].append({
                                    "ts": evt.get("ts") or datetime.now().isoformat(),
                                    "percent": mapped_pct,
                                    "account": label,
                                    "stage": stage_msg,
                                    "status": evt.get("step_status", "running"),
                                })
                        except Exception:
                            pass
                    else:
                        collected_lines.append(raw_line)

            proc.wait(timeout=240)
            t_err.join(timeout=2)
            stdout = "".join(collected_lines)
            stderr_chunk = "".join(stderr_lines)
            if stderr_chunk:
                stderr_all.append(f"[{label}] {stderr_chunk[-400:]}")

            marker = "===UPLOAD_RESULT_JSON==="
            if marker in stdout:
                parsed = json.loads(stdout.split(marker)[-1].strip())
                plat_res = (parsed.get("results") or {}).get(plat, {"status": "error", "message": "Hasil kosong."})
            else:
                plat_res = {"status": "error", "message": stderr_chunk or stdout or "Uploader gagal tanpa output."}

            msg = str(plat_res.get("message", ""))
            m = re.search(r"([a-zA-Z0-9_\-\.]+\.png)", msg)
            if m:
                plat_res["screenshot_url"] = f"/logs/{m.group(1)}"
            plat_res["label"] = label
            plat_res["platform"] = plat
            results[acc_id] = plat_res
            if plat == "ig_story" and plat_res.get("status") == "success":
                ig_story_succeeded = True
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            results[acc_id] = {"status": "error", "label": label, "platform": plat, "message": "Timeout (>4 menit)."}
            had_fatal = True
        except Exception as e:
            results[acc_id] = {"status": "error", "label": label, "platform": plat, "message": str(e)}
            had_fatal = True

    statuses = [str(v.get("status", "")) for v in results.values()]
    ok_count = sum(1 for s in statuses if s in {"success", "dry_run"})
    err_count = sum(1 for s in statuses if s == "error")
    if not had_fatal and err_count == 0 and ok_count > 0:
        final_status = "completed"
    elif ok_count > 0 and err_count > 0:
        final_status = "partial"
    else:
        final_status = "failed"

    notif_cfg = _load_notifications()
    archived_name = None
    # Never auto-archive if another pending or recurring schedule still references this file!
    sched_id = None
    with JOBS_LOCK:
        sched_id = ACTIVE_JOBS.get(job_id, {}).get("schedule_id")
    has_other_sched = _has_active_schedules_for(req.filename, exclude_id=sched_id)
    if final_status == "completed" and not req.dry_run and notif_cfg.get("auto_archive_published", True) and not has_other_sched:
        try:
            archived_name = _archive_video_file(video_path)
        except Exception:
            archived_name = None

    wa_report = None
    should_notify = notif_cfg.get("wa_enabled") and (not req.dry_run or notif_cfg.get("notify_on_dry_run"))
    if should_notify:
        with JOBS_LOCK:
            ACTIVE_JOBS[job_id]["current_stage"] = "Mengirim notifikasi WhatsApp..."
            ACTIVE_JOBS[job_id]["progress"] = 98
        mode_lbl = "Dry-Run" if req.dry_run else "Live Publish"
        res_lines = [f"- {v.get('label', k)} ({v.get('platform', '').upper()}): {v.get('status')}" for k, v in results.items()]
        summary_txt = (
            f"*Social Media Studio — {mode_lbl}*\n"
            f"Video: {req.filename}\n"
            f"Status: {final_status.upper()} ({ok_count}/{len(results)} berhasil)\n"
            + "\n".join(res_lines)
            + (f"\nArsip: published/{archived_name}" if archived_name else "")
        )
        wa_report = _send_wa_notification(summary_txt)

    finished_at = datetime.now().isoformat()
    with JOBS_LOCK:
        job = ACTIVE_JOBS[job_id]
        job["status"] = final_status
        job["progress"] = 100
        job["archived_name"] = archived_name
        job["wa_notification"] = wa_report
        job["current_stage"] = (
            ("Semua akun selesai & video diarsipkan ke published/!" if archived_name else "Semua akun selesai!")
            if final_status == "completed"
            else ("Sebagian akun berhasil, cek detail." if final_status == "partial" else "Proses gagal — cek detail & screenshot.")
        )
        job["finished_at"] = finished_at
        job["result"] = {"video": req.filename, "results": results}
        job["stderr"] = "\n".join(stderr_all)[-1000:]

        with FILE_LOCK:
            history = _read_json(HISTORY_FILE, [])
            history.insert(0, job)
            _write_json(HISTORY_FILE, history[:50])

    if final_status in {"completed", "partial"} and not req.dry_run:
        with FILE_LOCK:
            captions_db = _read_json(CAPTIONS_FILE, {})
            if req.filename in captions_db:
                captions_db[req.filename]["status"] = "uploaded" if final_status == "completed" else "partial"
                captions_db[req.filename]["updated_at"] = finished_at
                _write_json(CAPTIONS_FILE, captions_db)

    # Sync parent schedule status if this job was triggered by Scheduler (#1)
    if sched_id:
        items = _load_schedules()
        for sch in items:
            if sch.get("id") == sched_id:
                sch["last_run_at"] = finished_at
                sch["last_status"] = final_status
                rec = sch.get("recurrence", "once")
                if sch.get("schedule_type") == "queue":
                    q_files = list(sch.get("queue_files") or [])
                    done_files = list(sch.get("completed_files") or [])
                    if final_status in {"completed", "partial"} and not req.dry_run:
                        if req.filename in q_files:
                            q_files.remove(req.filename)
                        if req.filename not in done_files:
                            done_files.append(req.filename)
                    sch["queue_files"] = q_files
                    sch["completed_files"] = done_files
                    if q_files and sch.get("enabled", True):
                        sch["filename"] = q_files[0]
                        sch["scheduled_at"] = _compute_next_run(
                            rec if rec in {"daily", "weekly"} else "daily",
                            sch.get("time_of_day", "09:00"),
                            sch.get("days_of_week") or [],
                            after_dt=datetime.now(),
                        ).isoformat()
                        sch["status"] = "pending"
                    else:
                        sch["filename"] = q_files[0] if q_files else ""
                        sch["status"] = "completed" if not q_files else final_status
                elif rec in {"daily", "weekly"} and sch.get("enabled", True):
                    sch["scheduled_at"] = _compute_next_run(
                        rec,
                        sch.get("time_of_day", "09:00"),
                        sch.get("days_of_week") or [],
                        after_dt=datetime.now(),
                    ).isoformat()
                    sch["status"] = "pending"
                else:
                    sch["status"] = final_status
                break
        _save_schedules(items)

    # Auto-cleanup old debug screenshots (#5)
    try:
        _cleanup_old_debug_screenshots(max_keep=40, max_age_days=7)
    except Exception:
        pass


def _start_bulk_job(video_path: Path, filename: str, target_accounts: List[dict], req: BulkPublishRequest, schedule_id: Optional[str] = None) -> dict:
    for acc in target_accounts:
        if acc["id"] in ACTIVE_LOGIN_PROCS:
            _close_login_chrome(acc["id"], acc["profile_dir"])

    job_id = f"job_{datetime.now().strftime('%H%M%S')}_{uuid.uuid4().hex[:6]}"
    job_record = {
        "id": job_id,
        "filename": filename,
        "schedule_id": schedule_id,
        "accounts": [{"id": a["id"], "label": a["label"], "platform": a["platform"]} for a in target_accounts],
        "account_captions": req.account_captions,
        "dry_run": req.dry_run,
        "status": "running",
        "progress": 2,
        "current_stage": f"Memulai bulk upload ke {len(target_accounts)} akun...",
        "current_account_id": "",
        "steps_log": [
            {
                "ts": datetime.now().isoformat(),
                "percent": 2,
                "account": "",
                "stage": f"Memulai bulk upload ke {len(target_accounts)} akun...",
                "status": "running",
            }
        ],
        "started_at": datetime.now().isoformat(),
        "finished_at": None,
        "result": None,
        "archived_name": None,
        "wa_notification": None,
    }
    with JOBS_LOCK:
        ACTIVE_JOBS[job_id] = job_record

    thread = threading.Thread(target=_run_bulk_publish_worker, args=(job_id, video_path, target_accounts, req), daemon=True)
    thread.start()
    return job_record


@app.post("/api/publish")
def publish_video(req: BulkPublishRequest):
    if _has_running_job():
        raise HTTPException(
            status_code=409,
            detail="Masih ada proses upload/dry-run yang berjalan. Tunggu selesai terlebih dahulu.",
        )
    safe = _safe_filename(req.filename)
    video_path = INBOX_DIR / safe
    if not video_path.exists():
        raise HTTPException(status_code=404, detail=f"File media tidak ditemukan di inbox: {safe}")

    registry = _load_registry()
    reg_map = {a["id"]: a for a in registry}
    target_accounts = [reg_map[aid] for aid in req.selected_account_ids if aid in reg_map and reg_map[aid].get("connected")]
    if not target_accounts:
        raise HTTPException(status_code=400, detail="Pilih minimal 1 akun yang sudah terhubung (✓).")

    with FILE_LOCK:
        captions_db = _read_json(CAPTIONS_FILE, {})
        existing_topic = captions_db.get(safe, {}).get("topic", Path(safe).stem)
        captions_db[safe] = {
            "topic": req.topic if req.topic is not None else existing_topic,
            "selected_account_ids": [a["id"] for a in target_accounts],
            "account_captions": req.account_captions,
            "status": "ready" if req.dry_run else "publishing",
            "updated_at": datetime.now().isoformat(),
        }
        _write_json(CAPTIONS_FILE, captions_db)

    job_record = _start_bulk_job(video_path, safe, target_accounts, req)
    return {"ok": True, "job": job_record}


@app.post("/api/jobs/{job_id}/retry-failed")
def retry_failed_accounts(job_id: str):
    """Retries ONLY the accounts that errored in a previous job (#4)."""
    if _has_running_job():
        raise HTTPException(status_code=409, detail="Masih ada proses upload lain yang berjalan.")

    history = _read_json(HISTORY_FILE, [])
    target_job = None
    with JOBS_LOCK:
        if job_id in ACTIVE_JOBS:
            target_job = ACTIVE_JOBS[job_id]
    if not target_job:
        target_job = next((h for h in history if h.get("id") == job_id), None)
    if not target_job:
        raise HTTPException(status_code=404, detail="Job tidak ditemukan di history.")

    results = (target_job.get("result") or {}).get("results") or {}
    failed_ids = [aid for aid, info in results.items() if info.get("status") == "error"]
    if not failed_ids:
        raise HTTPException(status_code=400, detail="Tidak ada akun gagal pada job ini.")

    safe = _safe_filename(target_job.get("filename", ""))
    media_path = INBOX_DIR / safe
    if not media_path.exists():
        alt = PUBLISHED_DIR / safe
        if alt.exists():
            media_path = alt
        else:
            raise HTTPException(status_code=404, detail=f"File media '{safe}' sudah tidak ada di inbox/ maupun published/.")

    registry = _load_registry()
    reg_map = {a["id"]: a for a in registry}
    target_accounts = [reg_map[aid] for aid in failed_ids if aid in reg_map and reg_map[aid].get("connected")]
    if not target_accounts:
        raise HTTPException(status_code=400, detail="Akun yang gagal sudah tidak terhubung/dihapus.")

    captions_db = _read_json(CAPTIONS_FILE, {})
    saved_caps = target_job.get("account_captions") or (captions_db.get(safe) or {}).get("account_captions") or {}
    req = BulkPublishRequest(
        filename=safe,
        selected_account_ids=[a["id"] for a in target_accounts],
        account_captions=saved_caps,
        dry_run=bool(target_job.get("dry_run", False)),
        headless=True,
    )
    job_record = _start_bulk_job(media_path, safe, target_accounts, req)
    return {"ok": True, "job": job_record, "retried_count": len(target_accounts)}


@app.post("/api/logs/cleanup")
def cleanup_logs_manual():
    res = _cleanup_old_debug_screenshots(max_keep=20, max_age_days=3)
    return {"ok": True, **res}


# ── Routes: Scheduler / Content Calendar (#1) ─────────────────────────────────

def _load_schedules() -> List[dict]:
    data = _read_json(SCHEDULES_FILE, [])
    return data if isinstance(data, list) else []


def _save_schedules(items: List[dict]):
    with FILE_LOCK:
        _write_json(SCHEDULES_FILE, items)


def _has_active_schedules_for(filename: str, exclude_id: Optional[str] = None) -> bool:
    """Returns True if any pending or enabled recurring schedule still needs `filename` in inbox/."""
    for s in _load_schedules():
        is_queue = s.get("schedule_type") == "queue"
        refs_file = (
            (filename in (s.get("queue_files") or []))
            if is_queue
            else (s.get("filename") == filename)
        )
        if not refs_file:
            continue
        if s.get("id") == exclude_id:
            # A Content Queue pops the file after publishing, so auto-archive IS allowed!
            if is_queue:
                continue
            # Single recurring schedule still needs the same file for its next run!
            if s.get("recurrence") in {"daily", "weekly"} and s.get("enabled", True):
                return True
            continue
        if s.get("enabled", True) and (
            s.get("status") == "pending" or s.get("recurrence") in {"daily", "weekly"}
        ):
            return True
    return False


def _compute_next_run(recurrence: str, time_of_day: str, days_of_week: List[int], after_dt: Optional[datetime] = None) -> datetime:
    """Computes the next scheduled datetime strictly after `after_dt` for daily/weekly schedules."""
    now = after_dt or datetime.now()
    try:
        hh, mm = [int(x) for x in (time_of_day or "09:00").strip().split(":")[:2]]
        hh = max(0, min(23, hh))
        mm = max(0, min(59, mm))
    except Exception:
        hh, mm = 9, 0

    if recurrence == "daily":
        cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= now:
            cand += timedelta(days=1)
        return cand

    if recurrence == "weekly":
        valid_days = sorted({int(d) % 7 for d in (days_of_week or [])})
        if not valid_days:
            valid_days = [now.weekday()]
        for offset in range(0, 8):
            cand = (now + timedelta(days=offset)).replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand.weekday() in valid_days and cand > now:
                return cand
        return (now + timedelta(days=7)).replace(hour=hh, minute=mm, second=0, microsecond=0)

    return now


def _build_schedule_record(req: ScheduleCreateRequest) -> dict:
    stype = (req.schedule_type or "single").strip().lower()
    if stype not in {"single", "queue"}:
        stype = "single"

    queue_files: List[str] = []
    if stype == "queue":
        seen = set()
        for fn in (req.queue_files or []):
            safe_fn = _safe_filename(fn)
            if safe_fn in seen:
                continue
            if not (INBOX_DIR / safe_fn).exists():
                raise HTTPException(status_code=404, detail=f"File antrean '{safe_fn}' tidak ditemukan di inbox.")
            seen.add(safe_fn)
            queue_files.append(safe_fn)
        if not queue_files:
            raise HTTPException(status_code=400, detail="Antrean Slot wajib berisi minimal 1 file media.")
        safe = queue_files[0]
    else:
        safe = _safe_filename(req.filename)
        media_path = INBOX_DIR / safe
        if not media_path.exists():
            raise HTTPException(status_code=404, detail=f"File media '{safe}' tidak ditemukan di inbox.")

    rec = (req.recurrence or ("daily" if stype == "queue" else "once")).strip().lower()
    if stype == "queue" and rec == "once":
        rec = "daily"
    if rec not in {"once", "daily", "weekly"}:
        raise HTTPException(status_code=400, detail="Frekuensi jadwal harus 'once', 'daily', atau 'weekly'.")

    if rec == "once":
        try:
            dt = datetime.fromisoformat(req.scheduled_at.strip())
        except Exception:
            raise HTTPException(status_code=400, detail="Format tanggal/jam jadwal tidak valid.")
        time_of_day = dt.strftime("%H:%M")
        days_of_week = []
    else:
        time_of_day = (req.time_of_day or "09:00").strip()
        days_of_week = sorted({int(d) % 7 for d in (req.days_of_week or [])}) if rec == "weekly" else []
        if rec == "weekly" and not days_of_week:
            raise HTTPException(status_code=400, detail="Pilih minimal 1 hari untuk jadwal mingguan.")
        dt = _compute_next_run(rec, time_of_day, days_of_week, after_dt=datetime.now())

    registry = _load_registry()
    reg_map = {a["id"]: a for a in registry}
    target_accounts = [reg_map[aid] for aid in req.selected_account_ids if aid in reg_map and reg_map[aid].get("connected")]
    if not target_accounts:
        raise HTTPException(status_code=400, detail="Pilih minimal 1 akun yang terhubung (✓) untuk dijadwalkan.")

    cap_mode = (req.caption_mode or "ai").strip().lower()
    if cap_mode not in {"ai", "template", "manual"}:
        cap_mode = "manual"

    topic = (req.topic or "").strip() or re.sub(r"[_-]+", " ", Path(safe).stem).strip() or "Konten Baru"
    q_name = (req.queue_name or "").strip() or (f"Antrean Slot ({time_of_day})" if stype == "queue" else "")

    return {
        "id": f"sch_{uuid.uuid4().hex[:8]}",
        "schedule_type": stype,
        "queue_name": q_name,
        "queue_files": queue_files,
        "completed_files": [],
        "filename": safe,
        "topic": topic,
        "recurrence": rec,
        "scheduled_at": dt.isoformat(),
        "time_of_day": time_of_day,
        "days_of_week": days_of_week,
        "accounts": [{"id": a["id"], "label": a["label"], "platform": a["platform"]} for a in target_accounts],
        "selected_account_ids": [a["id"] for a in target_accounts],
        "caption_mode": cap_mode,
        "template_id": (req.template_id or "").strip(),
        "ai_tone": (req.ai_tone or "santai").strip(),
        "account_captions": req.account_captions or {},
        "dry_run": bool(req.dry_run),
        "enabled": bool(req.enabled),
        "status": "pending",
        "job_id": None,
        "last_run_at": None,
        "last_status": None,
        "created_at": datetime.now().isoformat(),
    }


def _resolve_schedule_captions(sch: dict, media_path: Path, targets: List[dict]) -> Dict[str, str]:
    """Resolves per-account captions right before a scheduled job runs (AI / Template / Manual)."""
    mode = (sch.get("caption_mode") or "manual").lower()
    topic = (sch.get("topic") or "").strip() or re.sub(r"[_-]+", " ", media_path.stem).strip() or "Konten Baru"
    tag = re.sub(r"[^a-zA-Z0-9]", "", topic).lower()[:18] or "konten"

    if mode == "ai":
        ai_cfg = _load_ai_settings()
        effective_key = (ai_cfg.get("api_key") or "").strip() or os.environ.get("GEMINI_API_KEY", "").strip()
        if effective_key:
            try:
                sys.path.insert(0, str(BASE_DIR / "scripts"))
                from ai_caption import generate_ai_captions
                gen = generate_ai_captions(
                    topic=topic,
                    tone=sch.get("ai_tone") or "santai",
                    media_files=_resolve_media_files(media_path),
                    api_key=effective_key,
                    model=ai_cfg.get("model", "gemini-2.5-flash"),
                )
                return {a["id"]: str(gen.get(a["platform"], "")).strip() for a in targets}
            except Exception:
                pass
        return {a["id"]: _generate_caption_for_platform(a["platform"], topic, sch.get("ai_tone") or "santai") for a in targets}

    if mode == "template":
        templates = _load_templates()
        tpl_id = sch.get("template_id") or ""
        explicit_tpl = next((t for t in templates if t.get("id") == tpl_id), None) if tpl_id else None
        out: Dict[str, str] = {}
        for a in targets:
            # Prefer explicit template if it matches account/platform, else find account's own template
            tpl = None
            if explicit_tpl and (
                explicit_tpl.get("account_id") == a["id"]
                or explicit_tpl.get("platform") == a["platform"]
                or explicit_tpl.get(a["platform"])
            ):
                tpl = explicit_tpl
            if not tpl:
                tpl = next((t for t in templates if t.get("account_id") == a["id"]), None)
            if not tpl:
                tpl = next((t for t in templates if t.get(a["platform"])), None)
            raw = ""
            if tpl:
                raw = tpl.get("content") if tpl.get("account_id") == a["id"] else (tpl.get(a["platform"]) or tpl.get("content") or "")
            out[a["id"]] = raw.replace("{topic}", topic).replace("{tag}", tag)
        return out

    # manual: use schedule's account_captions or fallback to captions.json
    saved = sch.get("account_captions") or {}
    if saved:
        return saved
    captions_db = _read_json(CAPTIONS_FILE, {})
    return (captions_db.get(sch.get("filename", "")) or {}).get("account_captions") or {}


@app.get("/api/schedules")
def list_schedules():
    items = _load_schedules()
    items.sort(key=lambda x: x.get("scheduled_at", ""))
    return {"schedules": items}


@app.post("/api/schedules")
def create_schedule(req: ScheduleCreateRequest):
    sched = _build_schedule_record(req)
    items = _load_schedules()
    items.append(sched)
    _save_schedules(items)
    return {"ok": True, "schedule": sched}


@app.post("/api/schedules/bulk")
def create_schedules_bulk(req: ScheduleBulkCreateRequest):
    if not req.items:
        raise HTTPException(status_code=400, detail="Daftar jadwal tidak boleh kosong.")
    created = [_build_schedule_record(item) for item in req.items]
    items = _load_schedules()
    items.extend(created)
    _save_schedules(items)
    return {"ok": True, "count": len(created), "schedules": created}


@app.put("/api/schedules/{schedule_id}")
def update_schedule(schedule_id: str, payload: ScheduleUpdateRequest):
    items = _load_schedules()
    target = next((s for s in items if s.get("id") == schedule_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")

    if payload.queue_name is not None:
        target["queue_name"] = payload.queue_name.strip()
    if payload.queue_files is not None and target.get("schedule_type") == "queue":
        valid_q = [_safe_filename(f) for f in payload.queue_files if (INBOX_DIR / _safe_filename(f)).exists()]
        target["queue_files"] = valid_q
        target["filename"] = valid_q[0] if valid_q else ""
    if payload.topic is not None:
        target["topic"] = payload.topic.strip() or target.get("topic", "")
    if payload.caption_mode is not None and payload.caption_mode in {"ai", "template", "manual"}:
        target["caption_mode"] = payload.caption_mode
    if payload.template_id is not None:
        target["template_id"] = payload.template_id.strip()
    if payload.ai_tone is not None:
        target["ai_tone"] = payload.ai_tone.strip()
    if payload.account_captions is not None:
        target["account_captions"] = payload.account_captions
    if payload.dry_run is not None:
        target["dry_run"] = bool(payload.dry_run)
    if payload.enabled is not None:
        target["enabled"] = bool(payload.enabled)

    if payload.selected_account_ids is not None:
        registry = _load_registry()
        reg_map = {a["id"]: a for a in registry}
        accs = [reg_map[aid] for aid in payload.selected_account_ids if aid in reg_map and reg_map[aid].get("connected")]
        if not accs:
            raise HTTPException(status_code=400, detail="Pilih minimal 1 akun yang terhubung (✓).")
        target["selected_account_ids"] = [a["id"] for a in accs]
        target["accounts"] = [{"id": a["id"], "label": a["label"], "platform": a["platform"]} for a in accs]

    rec = payload.recurrence if payload.recurrence in {"once", "daily", "weekly"} else target.get("recurrence", "once")
    target["recurrence"] = rec
    if payload.time_of_day is not None:
        target["time_of_day"] = payload.time_of_day.strip()
    if payload.days_of_week is not None:
        target["days_of_week"] = sorted({int(d) % 7 for d in payload.days_of_week})

    if rec == "once":
        if payload.scheduled_at:
            try:
                dt = datetime.fromisoformat(payload.scheduled_at.strip())
                target["scheduled_at"] = dt.isoformat()
                target["time_of_day"] = dt.strftime("%H:%M")
            except Exception:
                raise HTTPException(status_code=400, detail="Format tanggal/jam jadwal tidak valid.")
    else:
        if rec == "weekly" and not target.get("days_of_week"):
            raise HTTPException(status_code=400, detail="Pilih minimal 1 hari untuk jadwal mingguan.")
        target["scheduled_at"] = _compute_next_run(
            rec, target.get("time_of_day", "09:00"), target.get("days_of_week") or [], after_dt=datetime.now()
        ).isoformat()

    if target.get("enabled", True) and target.get("status") in {"failed", "completed", "partial"}:
        target["status"] = "pending"
        target.pop("error", None)

    _save_schedules(items)
    return {"ok": True, "schedule": target}


@app.delete("/api/schedules/{schedule_id}")
def delete_schedule(schedule_id: str):
    items = [s for s in _load_schedules() if s.get("id") != schedule_id]
    _save_schedules(items)
    return {"ok": True, "deleted": schedule_id}


def _scheduler_loop():
    import time
    while True:
        try:
            if not _has_running_job():
                items = _load_schedules()
                now = datetime.now()
                changed = False
                for sch in items:
                    if sch.get("status") != "pending" or not sch.get("enabled", True):
                        continue
                    try:
                        due_dt = datetime.fromisoformat(sch["scheduled_at"])
                    except Exception:
                        continue
                    if due_dt <= now:
                        if sch.get("schedule_type") == "queue":
                            q_existing = [f for f in (sch.get("queue_files") or []) if (INBOX_DIR / _safe_filename(f)).exists()]
                            sch["queue_files"] = q_existing
                            if not q_existing:
                                sch["status"] = "completed"
                                sch["filename"] = ""
                                changed = True
                                continue
                            safe = _safe_filename(q_existing[0])
                            sch["filename"] = safe
                            sch["topic"] = re.sub(r"[_-]+", " ", Path(safe).stem).strip() or "Konten Baru"
                            media_path = INBOX_DIR / safe
                        else:
                            safe = _safe_filename(sch["filename"])
                            media_path = INBOX_DIR / safe
                            if not media_path.exists():
                                sch["status"] = "failed"
                                sch["error"] = "File media tidak ditemukan di inbox."
                                changed = True
                                continue
                        registry = _load_registry()
                        reg_map = {a["id"]: a for a in registry}
                        targets = [reg_map[aid] for aid in sch.get("selected_account_ids", []) if aid in reg_map and reg_map[aid].get("connected")]
                        if not targets:
                            sch["status"] = "failed"
                            sch["error"] = "Tidak ada akun target yang terhubung."
                            changed = True
                            continue
                        resolved_caps = _resolve_schedule_captions(sch, media_path, targets)
                        req = BulkPublishRequest(
                            filename=safe,
                            topic=sch.get("topic"),
                            selected_account_ids=[a["id"] for a in targets],
                            account_captions=resolved_caps,
                            dry_run=bool(sch.get("dry_run", False)),
                            headless=True,
                        )
                        job = _start_bulk_job(media_path, safe, targets, req, schedule_id=sch["id"])
                        sch["status"] = "triggered"
                        sch["job_id"] = job["id"]
                        changed = True
                        break
                if changed:
                    _save_schedules(items)
        except Exception:
            pass
        time.sleep(15)


# ── Routes: Folder / Google Drive Auto-Sync (#2) ──────────────────────────────

def _load_sync_settings() -> dict:
    default_cfg = {
        "enabled": False,
        "watch_folder": "",
        "action_mode": "copy",
        "auto_queue_schedule_id": "",
        "synced_signatures": {},
        "total_synced": 0,
        "last_sync_at": None,
        "last_imported": [],
        "last_error": "",
    }
    data = _read_json(SYNC_SETTINGS_FILE, None)
    return {**default_cfg, **(data or {})}


def _save_sync_settings(cfg: dict):
    with FILE_LOCK:
        _write_json(SYNC_SETTINGS_FILE, cfg)


def _run_folder_sync_once(force: bool = False) -> dict:
    cfg = _load_sync_settings()
    if not force and not cfg.get("enabled"):
        return {"ok": True, "imported": [], "skipped": 0, "message": "Auto-Sync nonaktif."}

    raw_folder = (cfg.get("watch_folder") or "").strip()
    if not raw_folder:
        return {"ok": False, "imported": [], "message": "Path folder Google Drive / lokal belum diisi."}

    watch_dir = Path(raw_folder)
    if not watch_dir.exists() or not watch_dir.is_dir():
        cfg["last_error"] = f"Folder tidak ditemukan: {raw_folder}"
        _save_sync_settings(cfg)
        return {"ok": False, "imported": [], "message": cfg["last_error"]}

    if watch_dir.resolve() == INBOX_DIR.resolve():
        cfg["last_error"] = "Folder Watch tidak boleh sama dengan folder inbox/."
        _save_sync_settings(cfg)
        return {"ok": False, "imported": [], "message": cfg["last_error"]}

    sigs = dict(cfg.get("synced_signatures") or {})
    mode = cfg.get("action_mode", "copy")
    now_ts = datetime.now().timestamp()
    imported: List[str] = []
    skipped = 0

    for entry in sorted(watch_dir.iterdir(), key=lambda p: p.stat().st_mtime if p.is_file() else 0):
        if not entry.is_file():
            continue
        ext = entry.suffix.lower()
        if ext not in MEDIA_EXTENSIONS:
            continue
        try:
            st = entry.stat()
        except Exception:
            continue
        # Skip files modified less than 2 seconds ago (may still be syncing from Google Drive)
        if not force and (now_ts - st.st_mtime) < 2.0:
            skipped += 1
            continue
        if st.st_size <= 0:
            skipped += 1
            continue

        sig = f"{st.st_size}:{int(st.st_mtime)}"
        if sigs.get(entry.name) == sig:
            skipped += 1
            continue

        safe_name = _safe_filename(entry.name)
        dest = INBOX_DIR / safe_name
        if dest.exists():
            ts_tag = datetime.now().strftime("%H%M%S")
            dest = INBOX_DIR / f"{Path(safe_name).stem}_{ts_tag}{ext}"
            safe_name = dest.name

        try:
            if mode == "move":
                shutil.move(str(entry), str(dest))
            else:
                shutil.copy2(str(entry), str(dest))
            sigs[entry.name] = sig
            imported.append(safe_name)
        except Exception:
            skipped += 1
            continue

    if imported:
        with FILE_LOCK:
            captions_db = _read_json(CAPTIONS_FILE, {})
            for fn in imported:
                if fn not in captions_db or "account_captions" not in captions_db[fn]:
                    captions_db[fn] = _default_video_record(fn)
            _write_json(CAPTIONS_FILE, captions_db)

        q_id = (cfg.get("auto_queue_schedule_id") or "").strip()
        if q_id:
            schedules = _load_schedules()
            q_changed = False
            for sch in schedules:
                if sch.get("id") == q_id and sch.get("schedule_type") == "queue":
                    qf = list(sch.get("queue_files") or [])
                    for fn in imported:
                        if fn not in qf:
                            qf.append(fn)
                    sch["queue_files"] = qf
                    if qf and not sch.get("filename"):
                        sch["filename"] = qf[0]
                    if qf and sch.get("status") == "completed" and sch.get("enabled", True):
                        rec = sch.get("recurrence", "daily")
                        sch["scheduled_at"] = _compute_next_run(
                            rec if rec in {"daily", "weekly"} else "daily",
                            sch.get("time_of_day", "19:00"),
                            sch.get("days_of_week") or [],
                            after_dt=datetime.now(),
                        ).isoformat()
                        sch["status"] = "pending"
                    q_changed = True
                    break
            if q_changed:
                _save_schedules(schedules)

    # Keep signature cache bounded to last 500 entries
    if len(sigs) > 500:
        sigs = dict(list(sigs.items())[-500:])

    cfg["synced_signatures"] = sigs
    cfg["total_synced"] = int(cfg.get("total_synced", 0)) + len(imported)
    cfg["last_sync_at"] = datetime.now().isoformat()
    cfg["last_imported"] = imported[:10]
    cfg["last_error"] = ""
    _save_sync_settings(cfg)
    return {
        "ok": True,
        "imported": imported,
        "skipped": skipped,
        "total_synced": cfg["total_synced"],
        "last_sync_at": cfg["last_sync_at"],
        "message": f"{len(imported)} file baru masuk ke Inbox." if imported else "Tidak ada file baru di folder watch.",
    }


def _folder_sync_loop():
    import time
    while True:
        try:
            _run_folder_sync_once(force=False)
        except Exception:
            pass
        time.sleep(15)


@app.get("/api/sync/settings")
def get_sync_settings():
    cfg = _load_sync_settings()
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "watch_folder": cfg.get("watch_folder", ""),
        "action_mode": cfg.get("action_mode", "copy"),
        "auto_queue_schedule_id": cfg.get("auto_queue_schedule_id", ""),
        "total_synced": int(cfg.get("total_synced", 0)),
        "last_sync_at": cfg.get("last_sync_at"),
        "last_imported": cfg.get("last_imported") or [],
        "last_error": cfg.get("last_error", ""),
    }


@app.put("/api/sync/settings")
def update_sync_settings(payload: SyncSettingsUpdate):
    cfg = _load_sync_settings()
    cfg["enabled"] = bool(payload.enabled)
    cfg["watch_folder"] = payload.watch_folder.strip()
    cfg["action_mode"] = payload.action_mode if payload.action_mode in {"copy", "move"} else "copy"
    cfg["auto_queue_schedule_id"] = payload.auto_queue_schedule_id.strip()
    cfg["last_error"] = ""
    _save_sync_settings(cfg)
    return {"ok": True, "settings": get_sync_settings()}


@app.post("/api/sync/run-now")
def run_sync_now():
    return _run_folder_sync_once(force=True)


def _load_security_settings() -> dict:
    default = {
        "enabled": False,
        "pin_hash": "",
        "auto_session_check_hours": 6,
        "last_session_check": None,
        "last_session_summary": "",
        "dedupe_meta_story": True,
    }
    data = _read_json(SECURITY_FILE, default)
    if not isinstance(data, dict):
        return default
    return {**default, **data}


def _save_security_settings(cfg: dict):
    with FILE_LOCK:
        _write_json(SECURITY_FILE, cfg)


def _hash_pin(pin: str) -> str:
    return hashlib.sha256(f"sm_studio_v1:{pin.strip()}".encode("utf-8")).hexdigest()


def _detect_lan_urls(port: int = 8080) -> List[str]:
    urls: List[str] = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in urls:
                urls.append(f"http://{ip}:{port}")
    except Exception:
        pass
    return urls[:4]


@app.middleware("http")
async def _pin_auth_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and not path.startswith("/api/auth/"):
        cfg = _load_security_settings()
        if cfg.get("enabled") and cfg.get("pin_hash"):
            cookie_val = request.cookies.get("sm_studio_auth", "")
            if cookie_val != cfg["pin_hash"]:
                return JSONResponse(status_code=401, content={"detail": "PIN diperlukan untuk mengakses dashboard."})
    return await call_next(request)


class PinVerifyRequest(BaseModel):
    pin: str


class SecurityUpdateRequest(BaseModel):
    enabled: Optional[bool] = None
    pin: Optional[str] = None
    auto_session_check_hours: Optional[int] = None
    dedupe_meta_story: Optional[bool] = None


@app.get("/api/auth/status")
def get_auth_status(request: Request):
    cfg = _load_security_settings()
    enabled = bool(cfg.get("enabled") and cfg.get("pin_hash"))
    authed = (not enabled) or (request.cookies.get("sm_studio_auth", "") == cfg.get("pin_hash"))
    return {
        "enabled": enabled,
        "has_pin": bool(cfg.get("pin_hash")),
        "authenticated": authed,
        "auto_session_check_hours": int(cfg.get("auto_session_check_hours", 6)),
        "last_session_check": cfg.get("last_session_check"),
        "last_session_summary": cfg.get("last_session_summary", ""),
        "dedupe_meta_story": bool(cfg.get("dedupe_meta_story", True)),
        "lan_urls": _detect_lan_urls(8080),
    }


@app.post("/api/auth/verify")
def verify_pin(req: PinVerifyRequest):
    cfg = _load_security_settings()
    if not cfg.get("pin_hash"):
        return {"ok": True}
    if _hash_pin(req.pin) != cfg["pin_hash"]:
        raise HTTPException(status_code=401, detail="PIN salah.")
    resp = JSONResponse({"ok": True})
    resp.set_cookie(
        key="sm_studio_auth",
        value=cfg["pin_hash"],
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
    )
    return resp


@app.put("/api/auth/settings")
def update_security_settings(req: SecurityUpdateRequest, request: Request):
    cfg = _load_security_settings()
    # Require authentication if PIN lock is already active
    if cfg.get("enabled") and cfg.get("pin_hash"):
        if request.cookies.get("sm_studio_auth", "") != cfg["pin_hash"]:
            raise HTTPException(status_code=401, detail="Masukkan PIN terlebih dahulu.")

    if req.pin is not None and req.pin.strip():
        clean_pin = req.pin.strip()
        if not clean_pin.isdigit() or not (4 <= len(clean_pin) <= 8):
            raise HTTPException(status_code=400, detail="PIN harus berupa 4–8 digit angka.")
        cfg["pin_hash"] = _hash_pin(clean_pin)
    if req.enabled is not None:
        if req.enabled and not cfg.get("pin_hash"):
            raise HTTPException(status_code=400, detail="Isi PIN 4–8 digit terlebih dahulu sebelum mengaktifkan kunci.")
        cfg["enabled"] = bool(req.enabled)
    if req.auto_session_check_hours is not None:
        cfg["auto_session_check_hours"] = max(0, min(168, int(req.auto_session_check_hours)))
    if req.dedupe_meta_story is not None:
        cfg["dedupe_meta_story"] = bool(req.dedupe_meta_story)

    _save_security_settings(cfg)
    resp = JSONResponse({"ok": True, "settings": get_auth_status(request)})
    if cfg.get("enabled") and cfg.get("pin_hash"):
        resp.set_cookie(
            key="sm_studio_auth",
            value=cfg["pin_hash"],
            httponly=True,
            samesite="lax",
            max_age=60 * 60 * 24 * 30,
        )
    return resp


def _session_health_loop():
    """Periodically checks connected browser sessions when idle and alerts if any account drops."""
    import time
    time.sleep(25)  # Initial settle after startup
    while True:
        try:
            cfg = _load_security_settings()
            hours = int(cfg.get("auto_session_check_hours", 6))
            if hours > 0:
                last_raw = cfg.get("last_session_check")
                due = True
                if last_raw:
                    try:
                        elapsed = (datetime.now() - datetime.fromisoformat(last_raw)).total_seconds()
                        due = elapsed >= (hours * 3600)
                    except Exception:
                        due = True

                # Only run when no upload job or manual Chrome login is active
                with JOBS_LOCK:
                    busy = any(j.get("status") == "running" for j in ACTIVE_JOBS.values()) or bool(ACTIVE_LOGIN_PROCS)
                if due and not busy:
                    before = {a["id"]: (a.get("label", a["id"]), bool(a.get("connected"))) for a in _load_registry()}
                    check_all_sessions()
                    after_list = _load_registry()
                    dropped = [
                        before[a["id"]][0]
                        for a in after_list
                        if a["id"] in before and before[a["id"]][1] and not a.get("connected")
                    ]
                    conn_cnt = sum(1 for a in after_list if a.get("connected"))
                    cfg["last_session_check"] = datetime.now().isoformat()
                    cfg["last_session_summary"] = (
                        f"{conn_cnt}/{len(after_list)} aktif"
                        + (f" — Perlu login ulang: {', '.join(dropped)}" if dropped else " — Semua sesi sehat")
                    )
                    _save_security_settings(cfg)
        except Exception:
            pass
        time.sleep(300)


@app.on_event("startup")
def _on_startup():
    try:
        _cleanup_old_debug_screenshots(max_keep=40, max_age_days=7)
    except Exception:
        pass
    threading.Thread(target=_scheduler_loop, daemon=True).start()
    threading.Thread(target=_folder_sync_loop, daemon=True).start()
    threading.Thread(target=_session_health_loop, daemon=True).start()


@app.get("/api/jobs")
def list_jobs():
    history = _read_json(HISTORY_FILE, [])
    with JOBS_LOCK:
        running = [j for j in ACTIVE_JOBS.values() if j["status"] == "running"]
        recent_done = [j for j in ACTIVE_JOBS.values() if j["status"] != "running"]
    seen = {j["id"] for j in running}
    merged = running + [h for h in history if h.get("id") not in seen]
    active_job = running[0] if running else (recent_done[-1] if recent_done else (history[0] if history else None))
    return {"active_job": active_job, "jobs": merged[:50]}


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str):
    with FILE_LOCK:
        history = _read_json(HISTORY_FILE, [])
        history = [h for h in history if h.get("id") != job_id]
        _write_json(HISTORY_FILE, history)
    with JOBS_LOCK:
        if job_id in ACTIVE_JOBS and ACTIVE_JOBS[job_id].get("status") != "running":
            del ACTIVE_JOBS[job_id]
    return {"ok": True, "deleted": job_id}


@app.delete("/api/jobs")
def clear_job_history():
    with FILE_LOCK:
        _write_json(HISTORY_FILE, [])
    with JOBS_LOCK:
        for k in list(ACTIVE_JOBS.keys()):
            if ACTIVE_JOBS[k].get("status") != "running":
                del ACTIVE_JOBS[k]
    return {"ok": True}
