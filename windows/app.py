"""MiniLyric Windows Desktop — PySide6 Gen Z floating lyric overlay."""

from __future__ import annotations

import colorsys
import ctypes
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, QTimer, Signal, QObject
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

# Allow importing shared modules both from repo (../desktop) and PyInstaller bundle (_MEIPASS)
_HERE = Path(__file__).resolve().parent
_BUNDLE = Path(getattr(sys, "_MEIPASS", _HERE))
for _p in (_BUNDLE, _HERE.parent / "desktop", _HERE):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lrc_parser import (  # noqa: E402
    find_active_line_index,
    is_instrumental_title,
    parse_lrc,
    romanize_hangul,
    sanitize_track_info,
)
from lyrics_service import LyricsService  # noqa: E402
from win_media import WinMediaWatcher  # noqa: E402

CONFIG_PATH = Path.home() / ".config" / "minilyric-desktop" / "config.json"
GENIUS_KEY_PATH = Path.home() / ".config" / "minilyric-desktop" / "genius.key"
GROQ_KEY_PATH = Path.home() / ".config" / "minilyric-desktop" / "groq.key"
ACCENTS = {"lime": "#C8FF2E", "pink": "#FF7AC6", "blue": "#7AD7FF"}

try:
    import bundled_keys as _BUNDLED_KEYS  # generated optionally at build time
except ImportError:
    _BUNDLED_KEYS = None


def _get_api_key(env_name: str, file_path: Path, bundled_attr: str) -> str:
    val = (os.environ.get(env_name) or "").strip() if "os" in globals() else ""
    if val:
        return val
    try:
        if file_path.exists():
            val = file_path.read_text(encoding="utf-8").strip()
            if val:
                return val
    except Exception:
        pass
    if _BUNDLED_KEYS is not None:
        return str(getattr(_BUNDLED_KEYS, bundled_attr, "") or "").strip()
    return ""


def _fetch_genius_lyrics(query: str) -> Optional[str]:
    token = _get_api_key("GENIUS_ACCESS_TOKEN", GENIUS_KEY_PATH, "GENIUS_ACCESS_TOKEN")
    if not token or not query.strip():
        return None
    try:
        import html
        import re
        import requests

        r = requests.get(
            "https://api.genius.com/search",
            params={"q": query.strip()},
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
        if r.status_code != 200:
            return None
        hits = (r.json().get("response") or {}).get("hits") or []
        if not hits:
            return None
        song_url = (hits[0].get("result") or {}).get("url") or ""
        if not song_url:
            return None
        page = requests.get(
            song_url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            timeout=12,
        )
        if page.status_code != 200:
            return None
        blocks = re.findall(r'<div[^>]*data-lyrics-container="true"[^>]*>(.*?)</div>', page.text, re.S)
        lines: List[str] = []
        for blk in blocks:
            txt = re.sub(r"<br\s*/?>", "\n", blk, flags=re.I)
            txt = re.sub(r"<[^>]+>", "", txt)
            txt = html.unescape(txt)
            for ln in txt.splitlines():
                ln = ln.strip()
                if ln and not (ln.startswith("[") and ln.endswith("]")):
                    lines.append(ln)
        return "\n".join(lines) if lines else None
    except Exception:
        return None


def _smart_clean_title_groq(raw_title: str, raw_artist: str = "") -> Optional[Dict[str, str]]:
    api_key = _get_api_key("GROQ_API_KEY", GROQ_KEY_PATH, "GROQ_API_KEY")
    if not api_key or not raw_title.strip():
        return None
    try:
        import requests

        r = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": "llama-3.1-8b-instant",
                "temperature": 0,
                "max_tokens": 80,
                "response_format": {"type": "json_object"},
                "messages": [{
                    "role": "user",
                    "content": (
                        f"Extract clean song artist and title.\nRaw title: {raw_title}\n"
                        f"Raw artist: {raw_artist}\nReturn JSON: {{\"artist\": \"...\", \"title\": \"...\"}}"
                    ),
                }],
            },
            timeout=8,
        )
        if r.status_code != 200:
            return None
        parsed = json.loads(r.json()["choices"][0]["message"]["content"])
        title = str(parsed.get("title") or "").strip()
        artist = str(parsed.get("artist") or "").strip()
        return {"artist": artist, "title": title} if title else None
    except Exception:
        return None


def _extract_cover_accent(art_path: str) -> Optional[str]:
    if not art_path or not Path(art_path).exists():
        return None
    try:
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
            return f"#{best_rgb[0]:02X}{best_rgb[1]:02X}{best_rgb[2]:02X}" if best_score >= 0 else None
    except Exception:
        return None


def _rounded_pixmap(path: str, size: int = 36, radius: int = 9) -> Optional[QPixmap]:
    if not path or not Path(path).exists():
        return None
    pm = QPixmap(path)
    if pm.isNull():
        return None
    scaled = pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
    x = max(0, (scaled.width() - size) // 2)
    y = max(0, (scaled.height() - size) // 2)
    cropped = scaled.copy(x, y, size, size)
    out = QPixmap(size, size)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    clip = QPainterPath()
    clip.addRoundedRect(0, 0, size, size, radius, radius)
    painter.setClipPath(clip)
    painter.drawPixmap(0, 0, cropped)
    painter.end()
    return out


class _FetcherSignals(QObject):
    done = Signal(int, dict)
    polled = Signal(object)


class MiniLyricWindow(QWidget):
    """Frameless transparent always-on-top Gen Z lyric widget for Windows."""

    def __init__(self) -> None:
        super().__init__()
        self.watcher = WinMediaWatcher()
        self.lyrics_service = LyricsService()
        self.signals = _FetcherSignals()
        self.signals.done.connect(self._on_lyrics_fetched)
        self.signals.polled.connect(self._on_poll_snap)

        self.config = self._load_config()
        self._cover_accent: Optional[str] = None
        self._click_through = False
        self._drag_pos = None
        self._current_track_key: Optional[str] = None
        self._fetch_seq = 0
        self._parsed_lines: List[Dict[str, Any]] = []
        self._is_synced = False
        self._lrc_offset_ms = 0
        self._active_index = -1

        self.setWindowTitle("MiniLyric")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.resize(int(self.config.get("width", 460)), int(self.config.get("height", 210)))

        self._build_ui()
        self._apply_style()
        self._setup_tray()

        self._stopping = False
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()

    def _load_config(self) -> Dict[str, Any]:
        cfg: Dict[str, Any] = {"width": 460, "height": 210, "accent": "auto", "offset": 0.0, "font_size": 15}
        try:
            if CONFIG_PATH.exists():
                cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
        return cfg

    def _save_config(self) -> None:
        try:
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            CONFIG_PATH.write_text(json.dumps(self.config, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _accent_hex(self) -> str:
        choice = str(self.config.get("accent", "auto"))
        if choice == "auto":
            return self._cover_accent or "#C8FF2E"
        return ACCENTS.get(choice, "#C8FF2E")

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.card = QWidget(self)
        self.card.setObjectName("card")
        outer.addWidget(self.card)

        root = QVBoxLayout(self.card)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(6)

        # Header
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        self.art_label = QLabel("♫")
        self.art_label.setFixedSize(36, 36)
        self.art_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.art_label.setObjectName("badge")

        meta = QVBoxLayout()
        meta.setSpacing(1)
        self.title_lbl = QLabel("Waiting for media...")
        self.title_lbl.setObjectName("title")
        self.artist_lbl = QLabel("")
        self.artist_lbl.setObjectName("artist")
        meta.addWidget(self.title_lbl)
        meta.addWidget(self.artist_lbl)

        self.lock_btn = QPushButton("Lock")
        self.lock_btn.setObjectName("pillBtn")
        self.lock_btn.clicked.connect(lambda: self._set_click_through(True))
        self.close_btn = QPushButton("✕")
        self.close_btn.setObjectName("iconBtn")
        self.close_btn.clicked.connect(QApplication.quit)

        hdr.addWidget(self.art_label)
        hdr.addLayout(meta, 1)
        hdr.addWidget(self.lock_btn)
        hdr.addWidget(self.close_btn)
        root.addLayout(hdr)

        # 2-Line Lyrics
        self.active_lbl = QLabel("Play a song on Spotify, YouTube, or browser")
        self.active_lbl.setObjectName("activeLyric")
        self.active_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.active_lbl.setWordWrap(True)

        self.next_lbl = QLabel("")
        self.next_lbl.setObjectName("nextLyric")
        self.next_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.next_lbl.setWordWrap(True)

        root.addWidget(self.active_lbl, 1)
        root.addWidget(self.next_lbl)

        # Progress row
        prog = QHBoxLayout()
        prog.setSpacing(8)
        self.play_btn = QPushButton("⏸")
        self.play_btn.setObjectName("playBtn")
        self.play_btn.setFixedSize(28, 28)
        self.play_btn.clicked.connect(self._on_play_pause)
        self.cur_lbl = QLabel("0:00")
        self.cur_lbl.setObjectName("timeLbl")
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.progress.setRange(0, 1000)
        self.tot_lbl = QLabel("0:00")
        self.tot_lbl.setObjectName("timeLbl")
        prog.addWidget(self.play_btn)
        prog.addWidget(self.cur_lbl)
        prog.addWidget(self.progress, 1)
        prog.addWidget(self.tot_lbl)
        root.addLayout(prog)

        # Footer row
        ftr = QHBoxLayout()
        ftr.setSpacing(6)
        self.minus_btn = QPushButton("−")
        self.minus_btn.setObjectName("iconBtn")
        self.minus_btn.clicked.connect(lambda: self._shift_offset(-0.5))
        self.sync_btn = QPushButton("Sync 0s")
        self.sync_btn.setObjectName("pillBtn")
        self.sync_btn.clicked.connect(lambda: self._set_offset(0.0))
        self.plus_btn = QPushButton("+")
        self.plus_btn.setObjectName("iconBtn")
        self.plus_btn.clicked.connect(lambda: self._shift_offset(0.5))
        self.status_lbl = QLabel("• Idle")
        self.status_lbl.setObjectName("artist")

        ftr.addWidget(self.minus_btn)
        ftr.addWidget(self.sync_btn)
        ftr.addWidget(self.plus_btn)
        ftr.addWidget(self.status_lbl, 1)

        for name in ("auto", "lime", "pink", "blue"):
            dot = QPushButton()
            dot.setObjectName(f"dot_{name}")
            dot.setFixedSize(14, 14)
            dot.clicked.connect(lambda _c=False, a=name: self._set_accent(a))
            ftr.addWidget(dot)
        root.addLayout(ftr)

    def _apply_style(self) -> None:
        accent = self._accent_hex()
        cover_dot = self._cover_accent or "#C8FF2E"
        fs = int(self.config.get("font_size", 15))
        bg = "rgba(20, 20, 24, 0.0)" if self._click_through else "rgba(20, 20, 24, 0.93)"
        border = "none" if self._click_through else "1px solid rgba(255, 255, 255, 0.09)"
        self.setStyleSheet(f"""
            QWidget#card {{ background-color: {bg}; border: {border}; border-radius: 20px; }}
            QLabel {{ color: #ffffff; font-family: "Plus Jakarta Sans", "Segoe UI", sans-serif; }}
            QLabel#badge {{ background-color: {accent}; color: #141418; border-radius: 9px; font-weight: 800; font-size: 16px; }}
            QLabel#title {{ font-size: 13px; font-weight: 700; }}
            QLabel#artist, QLabel#timeLbl {{ color: rgba(185, 188, 204, 0.85); font-size: 11px; }}
            QLabel#activeLyric {{ color: {accent}; font-size: {fs + 3}px; font-weight: 800; }}
            QLabel#nextLyric {{ color: rgba(245, 245, 250, 0.85); font-size: {fs}px; font-weight: 600; }}
            QPushButton#iconBtn {{ background: rgba(255,255,255,0.08); color: #fff; border: none; border-radius: 13px; min-width: 26px; min-height: 26px; font-weight: 700; }}
            QPushButton#pillBtn {{ background: rgba(255,255,255,0.08); color: #fff; border: none; border-radius: 13px; padding: 4px 10px; font-weight: 600; font-size: 11px; }}
            QPushButton#playBtn {{ background: #ffffff; color: #141418; border: none; border-radius: 14px; font-weight: 800; }}
            QProgressBar {{ background: rgba(255,255,255,0.14); border: none; border-radius: 2px; }}
            QProgressBar::chunk {{ background: {accent}; border-radius: 2px; }}
            QPushButton#dot_auto {{ background: {cover_dot}; border: 1px solid rgba(255,255,255,0.5); border-radius: 7px; }}
            QPushButton#dot_lime {{ background: #C8FF2E; border: none; border-radius: 7px; }}
            QPushButton#dot_pink {{ background: #FF7AC6; border: none; border-radius: 7px; }}
            QPushButton#dot_blue {{ background: #7AD7FF; border: none; border-radius: 7px; }}
        """)
        for w in (self.title_lbl, self.artist_lbl, self.art_label, self.lock_btn, self.close_btn,
                  self.play_btn, self.cur_lbl, self.progress, self.tot_lbl,
                  self.minus_btn, self.sync_btn, self.plus_btn, self.status_lbl):
            w.setVisible(not self._click_through)

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(QIcon.fromTheme("audio-x-generic"), self)
        menu = QMenu()
        toggle_act = QAction("Lock / Unlock Widget", self)
        toggle_act.triggered.connect(lambda: self._set_click_through(not self._click_through))
        quit_act = QAction("Quit", self)
        quit_act.triggered.connect(QApplication.quit)
        menu.addAction(toggle_act)
        menu.addAction(quit_act)
        self.tray.setContextMenu(menu)
        self.tray.show()

    def _set_click_through(self, enabled: bool) -> None:
        self._click_through = enabled
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, enabled)
        self.show()
        if sys.platform == "win32":
            hwnd = int(self.winId())
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            SWP_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0020  # NOSIZE | NOMOVE | NOZORDER | FRAMECHANGED
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if enabled:
                style |= WS_EX_LAYERED | WS_EX_TRANSPARENT
            else:
                style &= ~WS_EX_TRANSPARENT
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
            ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_FLAGS)
        self._apply_style()

    def _set_accent(self, name: str) -> None:
        self.config["accent"] = name
        self._apply_style()
        self._save_config()

    def _shift_offset(self, delta: float) -> None:
        self._set_offset(float(self.config.get("offset", 0.0)) + delta)

    def _set_offset(self, val: float) -> None:
        self.config["offset"] = round(val, 2)
        self.sync_btn.setText(f"Sync {val:+.1f}s" if abs(val) >= 0.05 else "Sync 0s")
        self._save_config()

    def _on_play_pause(self) -> None:
        action = self.watcher.pause if self.play_btn.text() == "⏸" else self.watcher.play
        threading.Thread(target=action, daemon=True).start()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._click_through:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, _event) -> None:
        self._drag_pos = None

    @staticmethod
    def _fmt(sec: float) -> str:
        s = max(0, int(round(sec)))
        return f"{s // 60}:{s % 60:02d}"

    def _poll_loop(self) -> None:
        while not self._stopping:
            snap = self.watcher.poll()
            if snap is not None:
                self.signals.polled.emit(snap)
            time.sleep(0.2)

    def _on_poll_snap(self, snap: Optional[Dict[str, Any]]) -> None:
        if not snap:
            return
        raw_title = snap["title"]
        raw_artist = snap["artist"]
        duration = snap["duration"]
        track_key = f"{raw_title}::{raw_artist}::{int(round(duration))}"
        if track_key != self._current_track_key:
            self._current_track_key = track_key
            info = sanitize_track_info(raw_title, raw_artist)
            self.title_lbl.setText(info["title"] or raw_title or "Unknown")
            self.artist_lbl.setText(info["artist"] or raw_artist)

            art_url = snap.get("art_url") or ""
            self._cover_accent = _extract_cover_accent(art_url)
            pm = _rounded_pixmap(art_url)
            if pm:
                self.art_label.setPixmap(pm)
                self.art_label.setText("")
            else:
                self.art_label.setPixmap(QPixmap())
                self.art_label.setText("♫")
            self._apply_style()

            if is_instrumental_title(raw_title):
                self._parsed_lines = []
                self._is_synced = False
                self.status_lbl.setText("• Instrumental")
                self.active_lbl.setText("Instrumental / Karaoke")
                self.next_lbl.setText("")
            elif raw_title:
                self._fetch_seq += 1
                seq = self._fetch_seq
                self.status_lbl.setText("• Searching...")

                def worker() -> None:
                    res = self.lyrics_service.fetch_lyrics(info, duration)
                    if not res.get("found"):
                        cleaned = _smart_clean_title_groq(raw_title, raw_artist)
                        if cleaned:
                            smart_info = sanitize_track_info(cleaned["title"], cleaned["artist"])
                            smart_res = self.lyrics_service.fetch_lyrics(smart_info, duration)
                            if smart_res.get("found"):
                                res = smart_res
                    if not res.get("found"):
                        q = info.get("combined_query") or info.get("title") or raw_title
                        genius_plain = _fetch_genius_lyrics(q)
                        if genius_plain:
                            res = {"ok": True, "found": True, "source": "genius", "data": {"syncedLyrics": "", "plainLyrics": genius_plain}}
                    self.signals.done.emit(seq, res)

                threading.Thread(target=worker, daemon=True).start()

        self.play_btn.setText("⏸" if snap["status"] == "Playing" else "▶")
        pos = float(snap["position"])
        self.cur_lbl.setText(self._fmt(pos))
        self.tot_lbl.setText(self._fmt(duration))
        self.progress.setValue(int(min(1000, max(0, (pos / duration) * 1000))) if duration > 0 else 0)

        if self._is_synced and self._parsed_lines:
            eff = pos + float(self.config.get("offset", 0.0)) + (self._lrc_offset_ms / 1000.0)
            idx = find_active_line_index(self._parsed_lines, eff)
            if idx != self._active_index:
                self._active_index = idx
                cur_i = max(0, idx)
                self.active_lbl.setText(romanize_hangul(self._parsed_lines[cur_i]["text"]) or "♪")
                if cur_i + 1 < len(self._parsed_lines):
                    self.next_lbl.setText(romanize_hangul(self._parsed_lines[cur_i + 1]["text"]))
                else:
                    self.next_lbl.setText("")

    def _on_lyrics_fetched(self, seq: int, res: Dict[str, Any]) -> None:
        if seq != self._fetch_seq:
            return
        data = res.get("data") or {}
        synced = (data.get("syncedLyrics") or "").strip()
        plain = (data.get("plainLyrics") or "").strip()
        if synced:
            parsed = parse_lrc(synced)
            if parsed["is_synced"]:
                self._parsed_lines = parsed["lines"]
                self._is_synced = True
                self._lrc_offset_ms = parsed["offset_ms"]
                self._active_index = -1
                self.status_lbl.setText("• LRCLIB synced")
                self.active_lbl.setText(romanize_hangul(self._parsed_lines[0]["text"]) or "♪")
                self.next_lbl.setText(romanize_hangul(self._parsed_lines[1]["text"]) if len(self._parsed_lines) > 1 else "")
                return
        if plain:
            lines = [romanize_hangul(ln.strip()) for ln in plain.splitlines() if ln.strip()]
            self._parsed_lines = []
            self._is_synced = False
            src = "Genius" if res.get("source") == "genius" else "Plain"
            self.status_lbl.setText(f"• {src}")
            self.active_lbl.setText(lines[0] if lines else "No lyrics")
            self.next_lbl.setText(lines[1] if len(lines) > 1 else "")
            return
        self._parsed_lines = []
        self._is_synced = False
        self.status_lbl.setText("• Not found" if not res.get("found") else "• Plain")
        self.active_lbl.setText("No synced lyrics found")
        self.next_lbl.setText("")


def main() -> int:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    win = MiniLyricWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
