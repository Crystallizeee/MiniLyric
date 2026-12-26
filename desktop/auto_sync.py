"""Throttled CPU-only MV auto-sync and per-track offset store for MiniLyric."""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Optional

OFFSETS_PATH = Path.home() / ".cache" / "minilyric-desktop" / "offsets.json"
GENERATED_LRC_PATH = Path.home() / ".cache" / "minilyric-desktop" / "generated_lrc.json"
GROQ_KEY_PATH = Path.home() / ".config" / "minilyric-desktop" / "groq.key"
GENIUS_KEY_PATH = Path.home() / ".config" / "minilyric-desktop" / "genius.key"


def _find_whisper_python() -> Path:
    """Pick the interpreter that has faster-whisper (env override, personal venv, current)."""
    override = os.environ.get("MINILYRIC_WHISPER_PYTHON")
    if override:
        return Path(override).expanduser()
    venv = Path.home() / "kit" / ".venv" / "bin" / "python"
    return venv if venv.exists() else Path(sys.executable)


KIT_PYTHON = _find_whisper_python()
NON_VOCAL_RE = re.compile(r"^[\s\[\(\*♪♫]*(?:music|instrumental|applause|cheering|intro)?[\s\]\)\*♪♫]*$", re.IGNORECASE)

_SYNC_WORKER_CODE = r"""
import os, re, shutil, subprocess, sys, tempfile
from faster_whisper import WhisperModel

url = sys.argv[1]
first_lyric_sec = float(sys.argv[2])
window_sec = min(90, max(45, int(first_lyric_sec + 40)))

ytdlp = shutil.which("yt-dlp") or os.path.expanduser("~/.local/bin/yt-dlp")
ffmpeg = shutil.which("ffmpeg")
if not ytdlp or not ffmpeg:
    sys.exit(2)

stream_url = subprocess.check_output(
    [ytdlp, "--no-playlist", "-f", "bestaudio[abr<=96]/worstaudio", "-g", url],
    stderr=subprocess.DEVNULL,
    timeout=15,
).decode().strip().splitlines()[0]

with tempfile.NamedTemporaryFile(suffix=".wav", delete=True) as tmp:
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-t", str(window_sec), "-i", stream_url,
         "-ar", "16000", "-ac", "1", "-f", "wav", tmp.name],
        check=True,
        timeout=25,
    )
    model = WhisperModel("tiny", device="cpu", compute_type="int8", cpu_threads=1)
    segments, _ = model.transcribe(tmp.name, vad_filter=True, beam_size=1)
    non_vocal = re.compile(r"^[\s\[\(\*♪♫]*(?:music|instrumental|applause|cheering|intro)?[\s\]\)\*♪♫]*$", re.IGNORECASE)
    for seg in segments:
        txt = (seg.text or "").strip()
        if txt and not non_vocal.match(txt):
            offset = max(-45.0, min(45.0, round(first_lyric_sec - float(seg.start), 1)))
            print(f"{offset:.1f}")
            sys.exit(0)
sys.exit(1)
"""

_GENERATE_WORKER_CODE = r"""
import os, re, shutil, subprocess, sys, tempfile
from faster_whisper import WhisperModel

url = sys.argv[1]
ytdlp = shutil.which("yt-dlp") or os.path.expanduser("~/.local/bin/yt-dlp")
ffmpeg = shutil.which("ffmpeg")
if not ytdlp or not ffmpeg:
    sys.exit(2)

stream_url = subprocess.check_output(
    [ytdlp, "--no-playlist", "-f", "bestaudio[abr<=96]/worstaudio", "-g", url],
    stderr=subprocess.DEVNULL,
    timeout=20,
).decode().strip().splitlines()[0]

with tempfile.NamedTemporaryFile(suffix=".wav", delete=True) as tmp:
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-t", "600", "-i", stream_url,
         "-ar", "16000", "-ac", "1", "-f", "wav", tmp.name],
        check=True,
        timeout=60,
    )
    model = WhisperModel("tiny", device="cpu", compute_type="int8", cpu_threads=1)
    segments, _ = model.transcribe(tmp.name, vad_filter=True, beam_size=1)
    non_vocal = re.compile(r"^[\s\[\(\*♪♫]*(?:music|instrumental|applause|cheering|intro)?[\s\]\)\*♪♫]*$", re.IGNORECASE)
    lines = []
    for seg in segments:
        txt = (seg.text or "").strip()
        if txt and not non_vocal.match(txt):
            t = max(0.0, float(seg.start))
            m = int(t // 60)
            s = t - (m * 60)
            lines.append(f"[{m:02d}:{s:05.2f}]{txt}")
    if lines:
        print("\n".join(lines))
        sys.exit(0)
sys.exit(1)
"""


def _load_offsets() -> Dict[str, float]:
    try:
        if OFFSETS_PATH.exists():
            raw = json.loads(OFFSETS_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {str(k): float(v) for k, v in raw.items()}
    except Exception:
        pass
    return {}


def get_saved_offset(track_key: str) -> Optional[float]:
    """Return cached per-track offset in seconds, if present."""
    if not track_key:
        return None
    return _load_offsets().get(track_key)


def save_track_offset(track_key: str, offset_sec: float) -> None:
    """Persist per-track offset in seconds."""
    if not track_key:
        return
    data = _load_offsets()
    data[track_key] = round(float(offset_sec), 2)
    try:
        OFFSETS_PATH.parent.mkdir(parents=True, exist_ok=True)
        OFFSETS_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


MV_TITLE_RE = re.compile(
    r"\b(?:official\s*(?:music\s*)?video|music\s*video|m/?v|live|cover)\b",
    re.IGNORECASE,
)


def should_auto_sync(
    url: str,
    mv_duration: float,
    lrclib_duration: float,
    is_synced: bool,
    raw_title: str = "",
) -> bool:
    """Return True when a synced track is an MV/live/cover or has a duration mismatch."""
    if not is_synced or not url or not url.startswith(("http://", "https://")):
        return False
    if raw_title and MV_TITLE_RE.search(raw_title):
        return True
    if mv_duration <= 0 or lrclib_duration <= 0:
        return False
    return abs(mv_duration - lrclib_duration) > 3.0


def _run_throttled_worker(code: str, *args: str, timeout_sec: int = 50) -> Optional[str]:
    """Run a CPU-only, idle-priority Python worker so gaming (Dota) is unaffected."""
    if not KIT_PYTHON.exists():
        return None
    ytdlp = shutil.which("yt-dlp") or str(Path.home() / ".local" / "bin" / "yt-dlp")
    if not Path(ytdlp).exists() or not shutil.which("ffmpeg"):
        return None

    env = os.environ.copy()
    env["OMP_NUM_THREADS"] = "1"
    env["CT2_NUM_THREADS"] = "1"
    env["CUDA_VISIBLE_DEVICES"] = ""

    cmd = []
    if shutil.which("ionice"):
        cmd.extend(["ionice", "-c", "3"])
    if shutil.which("nice"):
        cmd.extend(["nice", "-n", "19"])
    cmd.extend([str(KIT_PYTHON), "-c", code, *args])

    try:
        out = subprocess.check_output(cmd, env=env, stderr=subprocess.DEVNULL, timeout=timeout_sec).decode().strip()
        return out or None
    except Exception:
        return None


def _get_groq_key() -> Optional[str]:
    key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if key:
        return key
    try:
        if GROQ_KEY_PATH.exists():
            key = GROQ_KEY_PATH.read_text(encoding="utf-8").strip()
            if key:
                return key
    except Exception:
        pass
    return None


def _transcribe_via_groq(url: str, max_sec: int = 600) -> Optional[List[Dict[str, object]]]:
    """Fetch compressed audio snippet/track and transcribe via Groq whisper-large-v3."""
    api_key = _get_groq_key()
    ytdlp = shutil.which("yt-dlp") or str(Path.home() / ".local" / "bin" / "yt-dlp")
    ffmpeg = shutil.which("ffmpeg")
    curl = shutil.which("curl")
    if not api_key or not Path(ytdlp).exists() or not ffmpeg or not curl:
        return None

    try:
        stream_url = subprocess.check_output(
            [ytdlp, "--no-playlist", "-f", "bestaudio[abr<=96]/worstaudio", "-g", url],
            stderr=subprocess.DEVNULL,
            timeout=20,
        ).decode().strip().splitlines()[0]

        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=True) as tmp:
            subprocess.run(
                [ffmpeg, "-y", "-loglevel", "error", "-t", str(max_sec), "-i", stream_url,
                 "-vn", "-ac", "1", "-b:a", "64k", "-f", "mp3", tmp.name],
                check=True,
                timeout=45,
            )
            raw = subprocess.check_output(
                [
                    curl, "-sS", "-X", "POST",
                    "https://api.groq.com/openai/v1/audio/transcriptions",
                    "-H", f"Authorization: Bearer {api_key}",
                    "-F", f"file=@{tmp.name}",
                    "-F", "model=whisper-large-v3",
                    "-F", "response_format=verbose_json",
                    "-F", "timestamp_granularities[]=segment",
                ],
                stderr=subprocess.DEVNULL,
                timeout=45,
            ).decode("utf-8", errors="replace")
        payload = json.loads(raw)
        segments = payload.get("segments")
        if isinstance(segments, list):
            return segments
    except Exception:
        pass
    return None


def estimate_mv_offset(url: str, first_lyric_sec: float) -> Optional[float]:
    """Estimate MV intro offset using Groq whisper-large-v3 first, falling back to local CPU Whisper."""
    window_sec = min(90, max(45, int(first_lyric_sec + 40)))
    segments = _transcribe_via_groq(url, max_sec=window_sec)
    if segments:
        for seg in segments:
            if float(seg.get("no_speech_prob", 0.0) or 0.0) > 0.65:
                continue
            txt = str(seg.get("text") or "").strip()
            if txt and not NON_VOCAL_RE.match(txt):
                return max(-45.0, min(45.0, round(first_lyric_sec - float(seg.get("start", 0.0)), 1)))

    out = _run_throttled_worker(_SYNC_WORKER_CODE, url, str(first_lyric_sec), timeout_sec=50)
    if out:
        try:
            return float(out.splitlines()[-1])
        except ValueError:
            pass
    return None


def _load_generated_lrc() -> Dict[str, str]:
    try:
        if GENERATED_LRC_PATH.exists():
            raw = json.loads(GENERATED_LRC_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {str(k): str(v) for k, v in raw.items()}
    except Exception:
        pass
    return {}


def get_generated_lrc(track_key: str) -> Optional[str]:
    """Return cached generated LRC text for a track, if present."""
    if not track_key:
        return None
    return _load_generated_lrc().get(track_key)


def save_generated_lrc(track_key: str, lrc_text: str) -> None:
    """Persist generated LRC text for a track."""
    if not track_key or not lrc_text:
        return
    data = _load_generated_lrc()
    data[track_key] = lrc_text
    try:
        GENERATED_LRC_PATH.parent.mkdir(parents=True, exist_ok=True)
        GENERATED_LRC_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def _get_genius_key() -> Optional[str]:
    key = (os.environ.get("GENIUS_ACCESS_TOKEN") or "").strip()
    if key:
        return key
    try:
        if GENIUS_KEY_PATH.exists():
            key = GENIUS_KEY_PATH.read_text(encoding="utf-8").strip()
            if key:
                return key
    except Exception:
        pass
    return None


def fetch_genius_lyrics(query: str) -> Optional[str]:
    """Fetch plain lyrics from Genius API + web page for a search query."""
    token = _get_genius_key()
    curl = shutil.which("curl")
    if not token or not curl or not query.strip():
        return None
    try:
        q = urllib.parse.quote(query.strip())
        raw = subprocess.check_output(
            [curl, "-sS", "-H", f"Authorization: Bearer {token}", f"https://api.genius.com/search?q={q}"],
            stderr=subprocess.DEVNULL,
            timeout=12,
        ).decode("utf-8", errors="replace")
        hits = json.loads(raw).get("response", {}).get("hits") or []
        if not hits:
            return None
        song_url = (hits[0].get("result") or {}).get("url") or ""
        if not song_url:
            return None
        page_html = subprocess.check_output(
            [curl, "-sSL", "-A", "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0", song_url],
            stderr=subprocess.DEVNULL,
            timeout=15,
        ).decode("utf-8", errors="replace")
        blocks = re.findall(r'<div[^>]*data-lyrics-container="true"[^>]*>(.*?)</div>', page_html, re.S)
        if not blocks:
            return None
        cleaned_lines: List[str] = []
        for blk in blocks:
            txt = re.sub(r"<br\s*/?>", "\n", blk, flags=re.I)
            txt = re.sub(r"<[^>]+>", "", txt)
            txt = html.unescape(txt)
            for ln in txt.splitlines():
                ln = ln.strip()
                if not ln or (ln.startswith("[") and ln.endswith("]")):
                    continue
                cleaned_lines.append(ln)
        return "\n".join(cleaned_lines) if cleaned_lines else None
    except Exception:
        return None


def _align_plain_to_segments(plain_text: str, segments: List[Dict[str, object]]) -> Optional[str]:
    """Align clean plain lyric lines to Groq transcript segment timestamps."""
    lines = [ln.strip() for ln in plain_text.splitlines() if ln.strip()]
    segs = [
        (float(s.get("start", 0.0)), re.sub(r"\W+", " ", str(s.get("text") or "").lower()).strip())
        for s in segments
        if float(s.get("no_speech_prob", 0.0) or 0.0) <= 0.65 and str(s.get("text") or "").strip()
    ]
    if not lines or not segs:
        return None

    lrc_lines: List[str] = []
    seg_idx = 0
    matched = 0
    for ln in lines:
        norm_ln = re.sub(r"\W+", " ", ln.lower()).strip()
        best_i = seg_idx
        best_score = 0.0
        for j in range(seg_idx, min(len(segs), seg_idx + 6)):
            score = SequenceMatcher(None, norm_ln, segs[j][1]).ratio()
            if score > best_score:
                best_score = score
                best_i = j
        if best_score >= 0.42:
            t = max(0.0, segs[best_i][0])
            seg_idx = min(len(segs) - 1, best_i + 1)
            matched += 1
        else:
            t = max(0.0, segs[min(seg_idx, len(segs) - 1)][0])
        m = int(t // 60)
        s = t - (m * 60)
        lrc_lines.append(f"[{m:02d}:{s:05.2f}]{ln}")

    if matched < max(2, len(lines) // 4):
        return None
    return "\n".join(lrc_lines)


def generate_lrc_from_url(url: str, plain_lyrics: Optional[str] = None) -> Optional[str]:
    """Generate synced LRC lyrics via Groq whisper-large-v3, aligning plain_lyrics if provided."""
    if not url or not url.startswith(("http://", "https://")):
        return None

    segments = _transcribe_via_groq(url, max_sec=600)
    if segments:
        if plain_lyrics:
            aligned = _align_plain_to_segments(plain_lyrics, segments)
            if aligned:
                return aligned
            return None
        lines: List[str] = []
        for seg in segments:
            if float(seg.get("no_speech_prob", 0.0) or 0.0) > 0.65:
                continue
            txt = str(seg.get("text") or "").strip()
            if txt and not NON_VOCAL_RE.match(txt):
                t = max(0.0, float(seg.get("start", 0.0)))
                m = int(t // 60)
                s = t - (m * 60)
                lines.append(f"[{m:02d}:{s:05.2f}]{txt}")
        if lines:
            return "\n".join(lines)

    if plain_lyrics:
        return None
    return _run_throttled_worker(_GENERATE_WORKER_CODE, url, timeout_sec=180)


def smart_clean_title_groq(raw_title: str, raw_artist: str = "") -> Optional[Dict[str, str]]:
    """Use Groq llama-3.1-8b-instant to extract clean artist and song title from noisy YouTube titles."""
    api_key = _get_groq_key()
    curl = shutil.which("curl")
    if not api_key or not curl or not raw_title.strip():
        return None
    prompt = (
        f"Extract the clean song artist and song title from this media metadata.\n"
        f"Raw title: {raw_title}\nRaw channel/artist: {raw_artist}\n"
        'Return strict JSON: {"artist": "...", "title": "..."}'
    )
    body = json.dumps({
        "model": "llama-3.1-8b-instant",
        "temperature": 0,
        "max_tokens": 80,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": prompt}],
    })
    try:
        raw = subprocess.check_output(
            [
                curl, "-sS", "-X", "POST",
                "https://api.groq.com/openai/v1/chat/completions",
                "-H", f"Authorization: Bearer {api_key}",
                "-H", "Content-Type: application/json",
                "-d", body,
            ],
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).decode("utf-8", errors="replace")
        content = json.loads(raw)["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        artist = str(parsed.get("artist") or "").strip()
        title = str(parsed.get("title") or "").strip()
        if title:
            return {"artist": artist, "title": title}
    except Exception:
        pass
    return None


def _resolve_art_path(art_url: str) -> Optional[Path]:
    if not art_url:
        return None
    if art_url.startswith("file://"):
        p = Path(urllib.parse.unquote(art_url[7:]))
        return p if p.exists() else None
    p = Path(art_url)
    return p if p.exists() else None


def extract_cover_accent(art_url: str) -> Optional[str]:
    """Extract a vibrant readable #RRGGBB accent color from cover art."""
    art_path = _resolve_art_path(art_url)
    if not art_path:
        return None
    try:
        import colorsys
        from PIL import Image

        with Image.open(art_path) as im:
            small = im.convert("RGB").resize((32, 32))
            best_score = -1.0
            best_rgb = (200, 255, 46)
            for r, g, b in small.getdata():
                h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                if v < 0.20 or s < 0.18:
                    continue
                score = s * (0.4 + 0.6 * v)
                if score > best_score:
                    best_score = score
                    r2, g2, b2 = colorsys.hsv_to_rgb(h, max(s, 0.55), max(v, 0.82))
                    best_rgb = (int(r2 * 255), int(g2 * 255), int(b2 * 255))
            if best_score < 0:
                return None
            return f"#{best_rgb[0]:02X}{best_rgb[1]:02X}{best_rgb[2]:02X}"
    except Exception:
        return None


def render_story_card(
    lyric: str,
    title: str,
    artist: str,
    accent_hex: str = "#FF7AC6",
    art_url: str = "",
) -> Optional[Path]:
    """Render a Gen Z Story card PNG with cover art and active lyric, saved to ~/Pictures."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None

    w, h = 1080, 1720
    bg_dark = (20, 20, 24)
    card_fg = tuple(int(accent_hex.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    luma = 0.299 * card_fg[0] + 0.587 * card_fg[1] + 0.114 * card_fg[2]
    text_fg = (18, 18, 22) if luma > 110 else (248, 248, 252)
    sub_fg = (45, 45, 52) if luma > 110 else (215, 215, 225)

    img = Image.new("RGB", (w, h), bg_dark)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([(48, 48), (w - 48, h - 48)], radius=64, fill=card_fg)

    font_path = Path.home() / ".local" / "share" / "fonts" / "PlusJakartaSans.ttf"

    def load_font(size: int):
        for candidate in (str(font_path), "DejaVuSans-Bold.ttf", "NotoSans-Bold.ttf"):
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
        return ImageFont.load_default(size=size)

    f_small, f_lyric, f_title, f_artist = (load_font(n) for n in (36, 68, 44, 34))

    draw.text((120, 120), "lagi muter ini terus", fill=text_fg, font=f_small)

    art_path = _resolve_art_path(art_url)
    lyric_top = 260
    if art_path:
        try:
            box_sz = 680
            ax = (w - box_sz) // 2
            ay = 210
            with Image.open(art_path) as cov:
                cov_rgb = cov.convert("RGB")
                cw, ch = cov_rgb.size
                side = min(cw, ch)
                cov_crop = cov_rgb.crop(((cw - side) // 2, (ch - side) // 2, (cw + side) // 2, (ch + side) // 2))
                cov_resized = cov_crop.resize((box_sz, box_sz), Image.Resampling.LANCZOS)
            mask = Image.new("L", (box_sz, box_sz), 0)
            ImageDraw.Draw(mask).rounded_rectangle([(0, 0), (box_sz, box_sz)], radius=48, fill=255)
            img.paste(cov_resized, (ax, ay), mask)
            lyric_top = ay + box_sz + 70
        except Exception:
            pass

    quote = f"“{lyric.strip()}”" if lyric.strip() else "“♪”"
    words = quote.split()
    wrapped: List[str] = []
    cur = ""
    for word in words:
        cand = f"{cur} {word}".strip()
        if draw.textlength(cand, font=f_lyric) <= w - 240:
            cur = cand
        else:
            if cur:
                wrapped.append(cur)
            cur = word
    if cur:
        wrapped.append(cur)

    y = lyric_top
    for line in wrapped[:5]:
        draw.text((120, y), line, fill=text_fg, font=f_lyric)
        y += 88

    draw.text((120, h - 230), title or "Unknown Track", fill=text_fg, font=f_title)
    if artist:
        draw.text((120, h - 170), artist, fill=sub_fg, font=f_artist)

    out_dir = Path.home() / "Pictures"
    out_dir.mkdir(parents=True, exist_ok=True)
    import time
    out_path = out_dir / f"MiniLyric_Story_{int(time.time())}.png"
    img.save(out_path, "PNG")
    return out_path
