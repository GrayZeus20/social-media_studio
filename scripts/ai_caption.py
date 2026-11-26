"""
Gemini Vision AI Caption Generator for Social Media Studio.
Generates restrained, natural, tone-accurate Indonesian captions for:
  Facebook, Instagram Reels, Threads, YouTube Shorts, TikTok, LinkedIn,
  FB Story, IG Story, and WhatsApp Status.

Enforces strict anti-over / anti-cliche guardrails per tone profile so captions
read like a real human creator — never hypey, never spammy, never over-the-top.
"""

import base64
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import List, Optional

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm"}
PLATFORMS = [
    "facebook", "instagram", "threads", "youtube", "tiktok", "linkedin",
    "fb_story", "ig_story", "wa_status",
]

# Strict tone profiles: controls voice, length, emoji limit, and hashtag restraint
TONE_PROFILES = {
    "santai": {
        "style": "Santai, natural, membumi, seperti orang biasa berbagi update ke teman atau audiens — bukan bahasa iklan.",
        "emoji_rule": "Maksimal 0–1 emoji ringan per caption (lebih baik tanpa emoji jika tidak perlu).",
        "length_rule": "Ringkas 1–2 kalimat per platform (maks 2 paragraf sangat pendek untuk Facebook/LinkedIn).",
        "hashtag_rule": "Maksimal 2–3 hashtag relevan untuk FB/IG/TikTok/YouTube, 0 hashtag untuk Threads, Story, dan WA Status.",
    },
    "profesional": {
        "style": "Profesional, tenang, objektif, lugas, dan kredibel. Fokus pada substansi atau hasil nyata tanpa basa-basi motivator.",
        "emoji_rule": "0 emoji (WAJIB tanpa emoji sama sekali di semua platform).",
        "length_rule": "Padat 1–2 paragraf pendek (2–3 kalimat total), langsung ke inti.",
        "hashtag_rule": "Maksimal 2–3 hashtag profesional/industri di akhir (0 hashtag untuk Threads, Story, dan WA Status).",
    },
    "edukatif": {
        "style": "Informatif, jelas, terstruktur, langsung memberi 1–2 inti pembelajaran tanpa menggurui.",
        "emoji_rule": "Maksimal 0–1 emoji netral.",
        "length_rule": "2–3 kalimat ringkas atau 2–3 poin singkat yang mudah dibaca sekilas.",
        "hashtag_rule": "Maksimal 2–3 hashtag topik yang spesifik (0 hashtag untuk Threads, Story, dan WA Status).",
    },
    "singkat": {
        "style": "Minimalis, bersih, sangat singkat, dan apa adanya. Tanpa basa-basi dan tanpa CTA memaksa.",
        "emoji_rule": "0 emoji (tanpa emoji).",
        "length_rule": "WAJIB 1 kalimat pendek saja per platform (maks 12–18 kata).",
        "hashtag_rule": "0–2 hashtag saja (0 hashtag untuk Threads, Story, dan WA Status).",
    },
    "hook": {
        "style": "Pembuka tajam yang memancing rasa ingin tahu secara elegan dan relevan — BUKAN clickbait norak.",
        "emoji_rule": "Maksimal 1 emoji.",
        "length_rule": "1 kalimat pembuka kuat + 1 kalimat isi/pertanyaan ringan.",
        "hashtag_rule": "Maksimal 2–3 hashtag relevan (0 hashtag untuk Threads, Story, dan WA Status).",
    },
}


def _extract_video_keyframe(video_path: Path) -> Optional[bytes]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not video_path.exists():
        return None
    tmp_jpg = Path(tempfile.gettempdir()) / f"sm_studio_frame_{os.getpid()}.jpg"
    for seek in ("00:00:02", "00:00:00.5"):
        try:
            subprocess.run(
                [ffmpeg, "-y", "-ss", seek, "-i", str(video_path), "-frames:v", "1", "-vf", "scale='min(960,iw)':-2", "-q:v", "4", str(tmp_jpg)],
                capture_output=True,
                timeout=12,
            )
            if tmp_jpg.exists() and tmp_jpg.stat().st_size > 1000:
                data = tmp_jpg.read_bytes()
                try:
                    tmp_jpg.unlink()
                except Exception:
                    pass
                return data
        except Exception:
            continue
    return None


def _collect_visual_parts(media_files: List[str]) -> List[dict]:
    parts: List[dict] = []
    for raw in media_files[:3]:
        p = Path(raw)
        if not p.exists() or not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext in IMAGE_EXTS:
            if p.stat().st_size <= 3_500_000:
                mime, _ = mimetypes.guess_type(str(p))
                parts.append({
                    "inlineData": {
                        "mimeType": mime or "image/jpeg",
                        "data": base64.b64encode(p.read_bytes()).decode("ascii"),
                    }
                })
        elif ext in VIDEO_EXTS:
            frame = _extract_video_keyframe(p)
            if frame:
                parts.append({
                    "inlineData": {
                        "mimeType": "image/jpeg",
                        "data": base64.b64encode(frame).decode("ascii"),
                    }
                })
            break
    return parts


def generate_ai_captions(
    topic: str,
    tone: str = "santai",
    extra_hashtags: str = "",
    media_files: Optional[List[str]] = None,
    api_key: str = "",
    model: str = "gemini-2.5-flash",
    custom_prompt: str = "",
) -> dict:
    key = (api_key or "").strip() or os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise ValueError("GEMINI_API_KEY belum tersedia.")

    tone_key = (tone or "santai").strip().lower()
    profile = TONE_PROFILES.get(tone_key, TONE_PROFILES["santai"])

    visual_parts = _collect_visual_parts(media_files or [])
    has_vision = len(visual_parts) > 0
    raw_tags = [t.strip() for t in re.split(r"[\s,]+", (extra_hashtags or "").strip()) if t.strip()]
    normalized_tags = [t if t.startswith("#") else f"#{t}" for t in raw_tags]
    has_hashtags = len(normalized_tags) > 0

    if has_hashtags:
        hashtag_instruction = (
            f"Hashtag yang DIIZINKAN (hanya pakai ini bila cocok untuk FB/IG/YouTube/TikTok/LinkedIn, 0 hashtag untuk Threads/Story/WA): "
            f"{' '.join(normalized_tags)}. DILARANG mengarang hashtag lain di luar daftar tersebut."
        )
        yt_rule = "- youtube: Baris 1 judul jelas & natural <= 75 karakter, baris kosong, lalu 1 kalimat deskripsi + hashtag yang diizinkan."
        tt_rule = "- tiktok: ringkas 1–2 kalimat sesuai template gaya + hashtag yang diizinkan."
    else:
        hashtag_instruction = (
            "ATURAN HASHTAG WAJIB: Pengguna TIDAK memasukkan hashtag. "
            "DILARANG KERAS menulis hashtag apa pun (0 hashtag, jangan ada simbol '#' sama sekali di SEMUA 9 platform termasuk Instagram, Facebook, TikTok, YouTube, dan LinkedIn)."
        )
        yt_rule = "- youtube: Baris 1 judul jelas & natural <= 75 karakter, baris kosong, lalu 1 kalimat deskripsi (TANPA hashtag)."
        tt_rule = "- tiktok: ringkas 1–2 kalimat sesuai template gaya (TANPA hashtag)."

    custom_brief = (custom_prompt or "").strip()
    custom_block = (
        f"Arahan / Prompt khusus dari pengguna (PRIORITAS UTAMA — ikuti konteks, sudut pandang, dan pesan yang diminta pengguna ini):\n\"{custom_brief}\"\n"
        if custom_brief
        else ""
    )

    prompt = (
        "Kamu adalah penulis caption media sosial berbahasa Indonesia yang natural, tenang, dan tidak berlebihan.\n"
        f"Topik/judul konten: \"{topic}\".\n"
        f"{custom_block}"
        f"Template gaya dipilih: {tone_key.upper()}\n"
        f"- Karakter gaya: {profile['style']}\n"
        f"- Aturan panjang: {profile['length_rule']}\n"
        f"- Aturan emoji: {profile['emoji_rule']}\n"
        f"- {hashtag_instruction}\n"
        + ("Baca detail visual dari gambar/frame video yang dilampirkan agar caption akurat dengan isi nyata (jangan mengarang fitur atau angka yang tidak ada).\n" if has_vision else "")
        + "\nATURAN ANTI-OVER (WAJIB DIPATUHI):\n"
        "1. DILARANG lebay, hiperbola, atau memakai frasa klise seperti: 'Gak nyangka banget', 'Stop scroll', 'Wajib tahu', 'Game changer', 'Mind-blowing', 'Di era digital saat ini', 'Save dulu biar gak lupa', 'Yuk komen di bawah!!'.\n"
        "2. DILARANG memakai tanda seru berulang (!! atau !!!), huruf KAPITAL SEMUA, atau deretan emoji (seperti 🔥🚀✨👇).\n"
        "3. DILARANG memakai spam baris titik-titik ('.\\n.\\n.') sebelum hashtag.\n"
        "4. Tulis seperti manusia sungguhan yang rapi dan sopan, bukan seperti bot iklan.\n\n"
        "Sesuaikan ringan untuk karakter masing-masing platform dalam JSON persis 9 key berikut (tetap patuh penuh pada template gaya & aturan hashtag di atas):\n"
        "- facebook: sesuai template gaya, natural untuk feed Facebook.\n"
        "- instagram: sesuai template gaya, rapi untuk feed/Reels Instagram.\n"
        "- threads: singkat & percakapan natural, WAJIB <= 300 karakter, TANPA hashtag.\n"
        f"{yt_rule}\n"
        f"{tt_rule}\n"
        "- linkedin: rapi, substansial, sesuai template gaya (tanpa gaya motivator berlebihan).\n"
        "- fb_story: sangat ringkas untuk teks Story Facebook (WAJIB <= 80 karakter, tanpa hashtag).\n"
        "- ig_story: sangat ringkas untuk Instagram Story (WAJIB <= 80 karakter, tanpa hashtag).\n"
        "- wa_status: personal dan wajar seperti update Status WhatsApp biasa (1 kalimat, <= 140 karakter, tanpa hashtag).\n"
        "Jawab HANYA JSON valid dengan key: facebook, instagram, threads, youtube, tiktok, linkedin, fb_story, ig_story, wa_status."
    )

    parts = visual_parts + [{"text": prompt}]
    req_body = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.45,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {p: {"type": "STRING"} for p in PLATFORMS},
                "required": PLATFORMS,
            },
        },
    }

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    req = urllib.request.Request(
        url,
        data=json.dumps(req_body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=35) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Gemini API HTTP {e.code}: {err_body}")

    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini tidak mengembalikan kandidat jawaban.")
    raw_text = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "").strip()
    parsed = json.loads(raw_text)
    result = {}
    for p in PLATFORMS:
        txt = str(parsed.get(p, "")).strip()
        if not has_hashtags:
            # Hard guarantee: strip any stray #hashtags if user did not provide hashtags
            txt = re.sub(r"(?:^|\s)#[A-Za-z0-9_]+", "", txt)
            txt = re.sub(r"[ \t]+\n", "\n", txt)
            txt = re.sub(r"\n{3,}", "\n\n", txt).strip()
        result[p] = txt
    result["source"] = "gemini-vision" if has_vision else "gemini-text"
    result["model"] = model
    result["tone"] = tone_key
    return result
