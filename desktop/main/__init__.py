#!/usr/bin/env python3
"""MiniLyric Desktop — Transparent always-on-top GTK 3 synced lyrics overlay."""

from __future__ import annotations

import ctypes
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

if os.environ.get("DISPLAY") and "--wayland" not in sys.argv:
    os.environ["GDK_BACKEND"] = "x11"

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

try:
    from gi.repository import GLibUnix  # type: ignore
except ImportError:
    GLibUnix = None

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell  # type: ignore
except (ImportError, ValueError):
    GtkLayerShell = None

from auto_sync import (  # noqa: E402
    estimate_mv_offset,
    extract_cover_accent,
    fetch_genius_lyrics,
    generate_lrc_from_url,
    get_generated_lrc,
    get_saved_offset,
    render_story_card,
    save_generated_lrc,
    save_track_offset,
    should_auto_sync,
    smart_clean_title_groq,
)
from lrc_parser import (  # noqa: E402
    find_active_line_index,
    is_instrumental_title,
    parse_lrc,
    romanize_hangul,
    sanitize_track_info,
)
from lyrics_service import LyricsService  # noqa: E402
from mpris_watcher import MprisWatcher  # noqa: E402

APP_TITLE = "MiniLyric Desktop"
POLL_INTERVAL_MS = 100
MANUAL_SCROLL_PAUSE_SEC = 4.0
LEAVE_DEBOUNCE_MS = 140

ACCENTS: Dict[str, str] = {
    "lime": "#C8FF2E",
    "pink": "#FF7AC6",
    "blue": "#7AD7FF",
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "x": None,
    "y": None,
    "width": 440,
    "height": 340,
    "opacity": 0.94,
    "font_size": 15,
    "accent": "auto",
    "mini_mode": False,
    "always_on_top": True,
    "click_through": False,
    "auto_lock_on_unfocus": False,
    "offset": 0.0,
}


class _CairoRectangleInt(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
    ]


_CTYPES_LIBS: Optional[tuple[Any, Any, Any]] = None


def _get_ctypes_libs() -> Optional[tuple[Any, Any, Any]]:
    global _CTYPES_LIBS
    if _CTYPES_LIBS is not None:
        return _CTYPES_LIBS
    try:
        libcairo = ctypes.CDLL("libcairo.so.2")
        libgdk = ctypes.CDLL("libgdk-3.so.0")
        libgobject = ctypes.CDLL("libgobject-2.0.so.0")

        libcairo.cairo_region_create.argtypes = []
        libcairo.cairo_region_create.restype = ctypes.c_void_p
        libcairo.cairo_region_create_rectangle.argtypes = [ctypes.POINTER(_CairoRectangleInt)]
        libcairo.cairo_region_create_rectangle.restype = ctypes.c_void_p
        libcairo.cairo_region_destroy.argtypes = [ctypes.c_void_p]
        libcairo.cairo_region_destroy.restype = None

        libgdk.gdk_window_get_type.argtypes = []
        libgdk.gdk_window_get_type.restype = ctypes.c_size_t
        libgdk.gdk_window_input_shape_combine_region.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
        ]
        libgdk.gdk_window_input_shape_combine_region.restype = None

        libgobject.g_type_check_instance_is_a.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        libgobject.g_type_check_instance_is_a.restype = ctypes.c_int

        _CTYPES_LIBS = (libcairo, libgdk, libgobject)
        return _CTYPES_LIBS
    except OSError:
        return None


def _set_gdk_click_through(
    gdk_win: Optional[Gdk.Window], enabled: bool, width: int = 440, height: int = 340
) -> bool:
    """Enable or disable input click-through on a Gdk.Window via ctypes."""
    if gdk_win is None:
        return False
    if hasattr(gdk_win, "set_pass_through"):
        try:
            gdk_win.set_pass_through(bool(enabled))
        except Exception:
            pass
    libs = _get_ctypes_libs()
    if libs is None:
        return False
    libcairo, libgdk, libgobject = libs

    ptr = ctypes.c_void_p.from_address(id(gdk_win) + 2 * ctypes.sizeof(ctypes.c_void_p)).value
    if not ptr:
        return False
    if not libgobject.g_type_check_instance_is_a(ptr, libgdk.gdk_window_get_type()):
        return False

    if enabled:
        region = libcairo.cairo_region_create()
    else:
        rect = _CairoRectangleInt(0, 0, max(1, int(width)), max(1, int(height)))
        region = libcairo.cairo_region_create_rectangle(ctypes.byref(rect))
    if not region:
        return False
    try:
        libgdk.gdk_window_input_shape_combine_region(ptr, region, 0, 0)
    finally:
        libcairo.cairo_region_destroy(region)
    return True


def _config_path() -> Path:
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_cfg) if xdg_cfg else Path.home() / ".config"
    return base / "minilyric-desktop" / "config.json"


def load_config() -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    path = _config_path()
    try:
        if path.exists():
            with path.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    for k in DEFAULT_CONFIG:
                        if k in loaded:
                            cfg[k] = loaded[k]
    except (OSError, ValueError):
        pass
    cfg["width"] = max(280, int(cfg.get("width") or 440))
    cfg["height"] = max(80, int(cfg.get("height") or 340))
    cfg["opacity"] = min(0.98, max(0.20, float(cfg.get("opacity") or 0.84)))
    cfg["font_size"] = min(32, max(10, int(cfg.get("font_size") or 15)))
    cfg["mini_mode"] = bool(cfg.get("mini_mode", False))
    cfg["always_on_top"] = bool(cfg.get("always_on_top", True))
    cfg["click_through"] = bool(cfg.get("click_through", False))
    cfg["auto_lock_on_unfocus"] = bool(cfg.get("auto_lock_on_unfocus", False))
    cfg["offset"] = float(cfg.get("offset") or 0.0)
    return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    path = _config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        tmp.replace(path)
    except OSError:
        pass


class MiniLyricWindow(Gtk.Window):
    """Main frameless transparent overlay window."""

    def __init__(self) -> None:
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.config = load_config()
        self.watcher = MprisWatcher()
        self.lyrics_service = LyricsService()

        # State
        self._use_layer_shell = bool(GtkLayerShell is not None and GtkLayerShell.is_supported())
        self._layer_x = max(0, int(self.config["x"])) if self.config["x"] is not None else 40
        self._layer_y = max(0, int(self.config["y"])) if self.config["y"] is not None else 40
        self.click_through = bool(self.config["click_through"])
        self._hovered = False
        self._dragging = False
        self._modal_open = False
        self._drag_mode: Optional[str] = None
        self._drag_press_x = 0.0
        self._drag_press_y = 0.0
        self._resize_orig_w = self.config["width"]
        self._resize_orig_h = self.config["height"]
        self._collapsed = False
        self._saved_height = self.config["height"]
        self._leave_timer_id: Optional[int] = None
        self._save_timer_id: Optional[int] = None
        self._active_panel = "lyrics"
        self._manual_scroll_until = 0.0
        self._programmatic_scroll = False

        self._current_track_key: Optional[str] = None
        self._current_track_url: str = ""
        self._current_art_url: str = ""
        self._cover_accent: Optional[str] = None
        self._current_raw_title: str = ""
        self._current_track_info: Dict[str, Any] = {"title": "", "artist": "", "combined_query": ""}
        self._current_duration = 0.0
        self._current_can_seek = False
        self._fetch_seq = 0
        self._search_seq = 0

        self._parsed_lines: List[Dict[str, Any]] = []
        self._plain_lines: List[str] = []
        self._is_synced = False
        self._lrc_offset_ms = 0
        self._active_index = -1
        self._line_widgets: List[tuple[Gtk.EventBox, Gtk.Label]] = []
        self._search_results: List[Dict[str, Any]] = []

        self._css_provider = Gtk.CssProvider()
        self._setup_window()
        self._build_ui()
        self._apply_css()
        self._setup_tray()
        self._update_chrome_visibility()

        if GLibUnix is not None and hasattr(GLibUnix, "signal_add"):
            GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, self._on_sigusr1)
        else:
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, self._on_sigusr1)
        GLib.timeout_add(POLL_INTERVAL_MS, self._on_poll_tick)

    def _setup_window(self) -> None:
        self.set_title(APP_TITLE)
        self.set_icon_name("audio-x-generic")
        self.set_decorated(False)
        self.set_skip_taskbar_hint(False)
        self.set_skip_pager_hint(False)
        self.get_style_context().add_class("ml-window")
        self.set_default_size(
            self.config["width"], 110 if self.config["mini_mode"] else self.config["height"]
        )
        self.set_size_request(280, 56)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.set_visual(visual)

        if self._use_layer_shell:
            GtkLayerShell.init_for_window(self)
            GtkLayerShell.set_namespace(self, "minilyric-desktop")
            GtkLayerShell.set_layer(
                self,
                GtkLayerShell.Layer.OVERLAY if self.config["always_on_top"] else GtkLayerShell.Layer.BOTTOM,
            )
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, self._layer_x)
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, self._layer_y)
            GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        else:
            self.set_keep_above(self.config["always_on_top"])
            if self.config["x"] is not None and self.config["y"] is not None:
                self.move(int(self.config["x"]), int(self.config["y"]))

        self.add_events(
            Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
            | Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
        )
        self.connect("enter-notify-event", self._on_enter_notify)
        self.connect("leave-notify-event", self._on_leave_notify)
        self.connect("configure-event", self._on_configure)
        self.connect("map-event", self._on_map_event)
        self.connect("notify::is-active", self._on_active_changed)
        self.connect("destroy", self._on_destroy)

        Gtk.StyleContext.add_provider_for_screen(
            screen,
            self._css_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _active_accent_hex(self) -> str:
        choice = str(self.config.get("accent", "auto"))
        if choice == "auto":
            return self._cover_accent or "#C8FF2E"
        return ACCENTS.get(choice, "#C8FF2E")

    def _apply_css(self) -> None:
        font_sz = int(self.config["font_size"])
        active_sz = max(font_sz + 3, int(round(font_sz * 1.25)))
        opacity_val = float(self.config["opacity"])
        accent = self._active_accent_hex()
        cover_dot = self._cover_accent or "#C8FF2E"
        css = f"""
        window.ml-window {{
            background-color: transparent;
            background-image: none;
        }}
        window, .transparent-bg, scrolledwindow, viewport, list, row {{
            background-color: transparent;
            background-image: none;
            border: none;
        }}
        .ml-container {{
            background-color: transparent;
            background-image: none;
            border-radius: 20px;
            border: 1px solid transparent;
            font-family: "Plus Jakarta Sans", sans-serif;
        }}
        .ml-container.active {{
            background-color: rgba(20, 20, 24, {opacity_val});
            border: 1px solid rgba(255, 255, 255, 0.09);
        }}
        .header-bar {{
            padding: 10px 14px 6px 14px;
        }}
        .footer-bar {{
            padding: 6px 14px 10px 14px;
        }}
        .accent-badge {{
            background-color: {accent};
            color: #141418;
            border-radius: 10px;
            font-size: 16px;
            font-weight: 800;
            min-width: 34px;
            min-height: 34px;
            padding: 2px 8px;
        }}
        .track-label {{
            color: #ffffff;
            font-size: 13px;
            font-weight: 700;
        }}
        .artist-label {{
            color: rgba(180, 182, 198, 0.85);
            font-size: 11px;
            font-weight: 500;
        }}
        .status-label {{
            color: rgba(180, 182, 198, 0.82);
            font-size: 11px;
        }}
        .time-label {{
            color: rgba(180, 182, 198, 0.82);
            font-size: 10px;
            font-weight: 600;
        }}
        .icon-btn {{
            background-color: rgba(255, 255, 255, 0.08);
            background-image: none;
            color: rgba(255, 255, 255, 0.88);
            border: none;
            border-radius: 999px;
            padding: 2px 6px;
            min-height: 26px;
            min-width: 26px;
            font-size: 11px;
        }}
        .icon-btn:hover {{
            background-color: rgba(255, 255, 255, 0.18);
            color: #ffffff;
        }}
        .play-btn {{
            background-color: #ffffff;
            background-image: none;
            color: #141418;
            border: none;
            border-radius: 999px;
            min-height: 28px;
            min-width: 28px;
            padding: 0;
            font-size: 11px;
            font-weight: 800;
        }}
        .play-btn:hover {{
            background-color: {accent};
        }}
        .sync-pill {{
            background-color: rgba(255, 255, 255, 0.07);
            border-radius: 999px;
            padding: 1px 6px;
        }}
        .offset-btn {{
            background-color: transparent;
            background-image: none;
            color: rgba(255, 255, 255, 0.88);
            border: none;
            border-radius: 999px;
            padding: 1px 6px;
            min-height: 20px;
            font-size: 11px;
            font-weight: 600;
        }}
        .offset-btn:hover {{
            background-color: rgba(255, 255, 255, 0.14);
        }}
        progressbar trough {{
            background-color: rgba(255, 255, 255, 0.14);
            border-radius: 999px;
            min-height: 4px;
            border: none;
        }}
        progressbar progress {{
            background-color: {accent};
            border-radius: 999px;
            min-height: 4px;
            border: none;
        }}
        .dot-auto, .dot-lime, .dot-pink, .dot-blue {{
            background-image: none;
            border: none;
            border-radius: 999px;
            min-width: 14px;
            min-height: 14px;
            padding: 0;
        }}
        .dot-auto {{ background-color: {cover_dot}; border: 1px solid rgba(255,255,255,0.45); }}
        .dot-lime {{ background-color: #C8FF2E; }}
        .dot-pink {{ background-color: #FF7AC6; }}
        .dot-blue {{ background-color: #7AD7FF; }}
        .lyric-line {{
            color: rgba(240, 244, 255, 0.30);
            font-size: {font_sz}px;
            font-weight: 500;
            padding: 4px 14px;
            text-shadow: 0 2px 6px rgba(0, 0, 0, 0.96);
        }}
        .lyric-line-active {{
            color: {accent};
            font-size: {active_sz}px;
            font-weight: 800;
            padding: 5px 14px;
            text-shadow: 0 2px 10px rgba(0, 0, 0, 0.98), 0 0 3px rgba(0, 0, 0, 0.98);
        }}
        .lyric-line-next {{
            color: rgba(245, 245, 250, 0.85);
            font-size: {font_sz}px;
            font-weight: 600;
            padding: 4px 14px;
            text-shadow: 0 2px 7px rgba(0, 0, 0, 0.98);
        }}
        .lyric-row:hover {{
            background-color: rgba(255, 255, 255, 0.06);
            border-radius: 6px;
        }}
        .panel-box {{
            padding: 10px 12px;
        }}
        .panel-title {{
            color: #ffffff;
            font-size: 13px;
            font-weight: 700;
        }}
        .panel-label {{
            color: rgba(235, 240, 255, 0.88);
            font-size: 12px;
        }}
        entry, textview, textview text {{
            background-color: rgba(255, 255, 255, 0.10);
            color: #ffffff;
            border: 1px solid rgba(255, 255, 255, 0.18);
            border-radius: 6px;
            padding: 4px 8px;
        }}
        .resize-grip {{
            color: rgba(255, 255, 255, 0.55);
            font-size: 12px;
            padding: 0 2px;
        }}
        """
        self._css_provider.load_from_data(css.encode("utf-8"))

    def _build_ui(self) -> None:
        self.root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.root_box.get_style_context().add_class("ml-container")
        self.add(self.root_box)

        # Header
        self.header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.header_box.get_style_context().add_class("header-bar")

        drag_box = Gtk.EventBox()
        drag_box.set_visible_window(False)
        drag_box.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
        )
        drag_box.connect("button-press-event", self._on_start_move_drag)
        drag_box.connect("motion-notify-event", self._on_drag_motion)
        drag_box.connect("button-release-event", self._on_drag_release)

        drag_inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.badge_stack = Gtk.Stack()
        self.badge_stack.set_valign(Gtk.Align.CENTER)
        badge_lbl = Gtk.Label(label="♫")
        badge_lbl.get_style_context().add_class("accent-badge")
        self.cover_image = Gtk.Image()
        self.badge_stack.add_named(badge_lbl, "icon")
        self.badge_stack.add_named(self.cover_image, "art")
        self.badge_stack.set_visible_child_name("icon")

        title_stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title_stack.set_valign(Gtk.Align.CENTER)
        self.track_label = Gtk.Label(label="Waiting for media player...")
        self.track_label.set_xalign(0.0)
        self.track_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.track_label.get_style_context().add_class("track-label")
        self.artist_label = Gtk.Label(label="")
        self.artist_label.set_xalign(0.0)
        self.artist_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.artist_label.get_style_context().add_class("artist-label")
        title_stack.pack_start(self.track_label, False, False, 0)
        title_stack.pack_start(self.artist_label, False, False, 0)

        drag_inner.pack_start(self.badge_stack, False, False, 0)
        drag_inner.pack_start(title_stack, True, True, 0)
        drag_box.add(drag_inner)
        self.header_box.pack_start(drag_box, True, True, 0)

        self.btn_search = self._make_icon_btn("🔍", "Search Manual", lambda _: self._toggle_panel("search"))
        self.btn_lrc = self._make_icon_btn("📄", "Load / Paste .lrc", lambda _: self._toggle_panel("lrc_input"))
        self.btn_share = self._make_icon_btn("📤", "Share ke Story (Save PNG + Copy)", self._on_share_story)
        self.btn_mini = self._make_icon_btn("▫", "Mode Mini Pill", self._on_toggle_mini)
        self.btn_lock = self._make_icon_btn(
            "🔒",
            "Click-Through Lock (unlock via tray or ./desktop/run.sh --unlock)",
            lambda _: self._set_click_through(not self.click_through),
        )
        self.btn_settings = self._make_icon_btn("⚙", "Settings", lambda _: self._toggle_panel("settings"))
        self.btn_collapse = self._make_icon_btn("—", "Minimize / Collapse", self._on_toggle_collapse)
        self.btn_quit = self._make_icon_btn("✕", "Quit", lambda _: self._quit_app())

        for btn in (self.btn_search, self.btn_lrc, self.btn_share, self.btn_mini, self.btn_lock, self.btn_settings, self.btn_collapse, self.btn_quit):
            self.header_box.pack_start(btn, False, False, 0)

        self.root_box.pack_start(self.header_box, False, False, 0)

        # Body Stack
        self.stack = Gtk.Stack()
        self.stack.set_vhomogeneous(False)
        self.stack.set_hhomogeneous(False)
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)
        self.root_box.pack_start(self.stack, True, True, 0)

        # Page 1: Lyrics
        self.lyrics_scroll = Gtk.ScrolledWindow()
        self.lyrics_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.lyrics_scroll.add_events(Gdk.EventMask.SCROLL_MASK)
        self.lyrics_scroll.connect("scroll-event", self._on_user_scroll)

        self.lyrics_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.lyrics_box.set_valign(Gtk.Align.START)
        self.lyrics_box.set_margin_top(4)
        self.lyrics_box.set_margin_bottom(4)
        self.lyrics_scroll.add(self.lyrics_box)
        self.stack.add_named(self.lyrics_scroll, "lyrics")

        # Page 2: Search Manual
        self.stack.add_named(self._build_search_panel(), "search")

        # Page 3: Load/Paste LRC
        self.stack.add_named(self._build_lrc_panel(), "lrc_input")

        # Page 4: Settings
        self.stack.add_named(self._build_settings_panel(), "settings")

        self.stack.set_visible_child_name("lyrics")

        # Footer (2-row Gen Z player bar + sync/theme row)
        self.footer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.footer_box.get_style_context().add_class("footer-bar")

        prog_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.play_btn = Gtk.Button(label="⏸")
        self.play_btn.get_style_context().add_class("play-btn")
        self.play_btn.set_tooltip_text("Play / Pause")
        self.play_btn.connect("clicked", self._on_play_pause_clicked)

        self.time_cur_lbl = Gtk.Label(label="0:00")
        self.time_cur_lbl.get_style_context().add_class("time-label")
        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_valign(Gtk.Align.CENTER)
        self.time_tot_lbl = Gtk.Label(label="0:00")
        self.time_tot_lbl.get_style_context().add_class("time-label")

        prog_row.pack_start(self.play_btn, False, False, 0)
        prog_row.pack_start(self.time_cur_lbl, False, False, 0)
        prog_row.pack_start(self.progress_bar, True, True, 0)
        prog_row.pack_start(self.time_tot_lbl, False, False, 0)
        self.footer_box.pack_start(prog_row, False, False, 0)

        ctrl_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        sync_pill = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        sync_pill.get_style_context().add_class("sync-pill")
        sync_pill.pack_start(self._make_offset_btn("−", -0.5), False, False, 0)
        self.offset_reset_btn = Gtk.Button(label=f"Sync {self._format_offset_label()}")
        self.offset_reset_btn.get_style_context().add_class("offset-btn")
        self.offset_reset_btn.set_tooltip_text("Reset offset to 0s")
        self.offset_reset_btn.connect("clicked", lambda _: self._set_offset(0.0))
        sync_pill.pack_start(self.offset_reset_btn, False, False, 0)
        sync_pill.pack_start(self._make_offset_btn("+", 0.5), False, False, 0)
        ctrl_row.pack_start(sync_pill, False, False, 0)

        self.status_label = Gtk.Label(label="• Idle")
        self.status_label.set_xalign(0.0)
        self.status_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.status_label.get_style_context().add_class("status-label")
        ctrl_row.pack_start(self.status_label, True, True, 4)

        for accent_name, tip in (("auto", "Theme: warna dari cover"), ("lime", "Theme: lime"), ("pink", "Theme: pink"), ("blue", "Theme: blue")):
            dot_btn = Gtk.Button()
            dot_btn.get_style_context().add_class(f"dot-{accent_name}")
            dot_btn.set_tooltip_text(tip)
            dot_btn.set_valign(Gtk.Align.CENTER)
            dot_btn.connect("clicked", lambda _b, a=accent_name: self._set_accent(a))
            ctrl_row.pack_start(dot_btn, False, False, 0)

        resize_box = Gtk.EventBox()
        resize_box.set_visible_window(False)
        resize_box.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
        )
        resize_box.connect("button-press-event", self._on_start_resize_drag)
        resize_box.connect("motion-notify-event", self._on_drag_motion)
        resize_box.connect("button-release-event", self._on_drag_release)
        resize_lbl = Gtk.Label(label="◢")
        resize_lbl.get_style_context().add_class("resize-grip")
        resize_box.add(resize_lbl)
        ctrl_row.pack_start(resize_box, False, False, 0)
        self.footer_box.pack_start(ctrl_row, False, False, 0)

        self.root_box.pack_start(self.footer_box, False, False, 0)

        self._render_message_lines(["Play a track in any MPRIS2 player..."])

    def _make_icon_btn(self, label: str, tooltip: str, callback) -> Gtk.Button:
        btn = Gtk.Button(label=label)
        btn.set_tooltip_text(tooltip)
        btn.get_style_context().add_class("icon-btn")
        btn.connect("clicked", callback)
        return btn

    def _make_offset_btn(self, label: str, delta: float) -> Gtk.Button:
        btn = Gtk.Button(label=label)
        btn.get_style_context().add_class("offset-btn")
        btn.connect("clicked", lambda _: self._set_offset(self.config["offset"] + delta))
        return btn

    def _build_search_panel(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.get_style_context().add_class("panel-box")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title = Gtk.Label(label="Search LRCLIB")
        title.get_style_context().add_class("panel-title")
        title.set_xalign(0.0)
        back_btn = self._make_icon_btn("Back", "Back to lyrics", lambda _: self._show_panel("lyrics"))
        top.pack_start(title, True, True, 0)
        top.pack_start(back_btn, False, False, 0)
        box.pack_start(top, False, False, 0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.search_entry = Gtk.Entry()
        self.search_entry.set_placeholder_text("Artist - Title")
        self.search_entry.connect("activate", lambda _: self._on_search_submit())
        go_btn = self._make_icon_btn("Search", "Search LRCLIB", lambda _: self._on_search_submit())
        row.pack_start(self.search_entry, True, True, 0)
        row.pack_start(go_btn, False, False, 0)
        box.pack_start(row, False, False, 0)

        self.search_status = Gtk.Label(label="")
        self.search_status.set_xalign(0.0)
        self.search_status.get_style_context().add_class("status-label")
        box.pack_start(self.search_status, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.search_listbox = Gtk.ListBox()
        self.search_listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.search_listbox.connect("row-activated", self._on_search_row_activated)
        scroll.add(self.search_listbox)
        box.pack_start(scroll, True, True, 0)
        return box

    def _build_lrc_panel(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.get_style_context().add_class("panel-box")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title = Gtk.Label(label="Load / Paste .lrc")
        title.get_style_context().add_class("panel-title")
        title.set_xalign(0.0)
        file_btn = self._make_icon_btn("Open File", "Choose .lrc or .txt file", self._on_open_lrc_file)
        back_btn = self._make_icon_btn("Back", "Back to lyrics", lambda _: self._show_panel("lyrics"))
        top.pack_start(title, True, True, 0)
        top.pack_start(file_btn, False, False, 0)
        top.pack_start(back_btn, False, False, 0)
        box.pack_start(top, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.lrc_textview = Gtk.TextView()
        self.lrc_textview.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        scroll.add(self.lrc_textview)
        box.pack_start(scroll, True, True, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        apply_btn = self._make_icon_btn("Apply & Save", "Apply lyrics and save override", self._on_apply_pasted_lrc)
        clear_btn = self._make_icon_btn("Clear Override", "Remove saved override", self._on_clear_override)
        actions.pack_start(apply_btn, True, True, 0)
        actions.pack_start(clear_btn, False, False, 0)
        box.pack_start(actions, False, False, 0)
        return box

    def _build_settings_panel(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.get_style_context().add_class("panel-box")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title = Gtk.Label(label="Settings")
        title.get_style_context().add_class("panel-title")
        title.set_xalign(0.0)
        back_btn = self._make_icon_btn("Back", "Back to lyrics", lambda _: self._show_panel("lyrics"))
        top.pack_start(title, True, True, 0)
        top.pack_start(back_btn, False, False, 0)
        box.pack_start(top, False, False, 0)

        # Opacity slider
        op_lbl = Gtk.Label(label="Background Opacity (Active Mode)")
        op_lbl.set_xalign(0.0)
        op_lbl.get_style_context().add_class("panel-label")
        box.pack_start(op_lbl, False, False, 0)

        op_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.25, 0.98, 0.03)
        op_scale.set_value(self.config["opacity"])
        op_scale.set_draw_value(True)
        op_scale.connect("value-changed", self._on_opacity_changed)
        box.pack_start(op_scale, False, False, 0)

        # Font size slider
        fs_lbl = Gtk.Label(label="Lyric Font Size")
        fs_lbl.set_xalign(0.0)
        fs_lbl.get_style_context().add_class("panel-label")
        box.pack_start(fs_lbl, False, False, 0)

        fs_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 11, 28, 1)
        fs_scale.set_digits(0)
        fs_scale.set_value(self.config["font_size"])
        fs_scale.set_draw_value(True)
        fs_scale.connect("value-changed", self._on_font_size_changed)
        box.pack_start(fs_scale, False, False, 0)

        # Always on top
        aot_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        aot_lbl = Gtk.Label(label="Always on Top")
        aot_lbl.set_xalign(0.0)
        aot_lbl.get_style_context().add_class("panel-label")
        aot_switch = Gtk.Switch()
        aot_switch.set_active(self.config["always_on_top"])
        aot_switch.connect("notify::active", self._on_aot_toggled)
        aot_row.pack_start(aot_lbl, True, True, 0)
        aot_row.pack_start(aot_switch, False, False, 0)
        box.pack_start(aot_row, False, False, 0)

        # Click-through lock
        ct_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ct_lbl = Gtk.Label(label="Click-Through Lock")
        ct_lbl.set_xalign(0.0)
        ct_lbl.get_style_context().add_class("panel-label")
        self._ct_switch = Gtk.Switch()
        self._updating_ct_switch = False
        self._ct_switch.set_active(self.click_through)
        self._ct_switch.connect("notify::active", self._on_ct_switch_toggled)
        ct_row.pack_start(ct_lbl, True, True, 0)
        ct_row.pack_start(self._ct_switch, False, False, 0)
        box.pack_start(ct_row, False, False, 0)

        # Auto-lock when inactive
        al_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        al_lbl = Gtk.Label(label="Auto-Lock When Inactive")
        al_lbl.set_xalign(0.0)
        al_lbl.get_style_context().add_class("panel-label")
        al_switch = Gtk.Switch()
        al_switch.set_active(self.config["auto_lock_on_unfocus"])
        al_switch.connect("notify::active", self._on_auto_lock_toggled)
        al_row.pack_start(al_lbl, True, True, 0)
        al_row.pack_start(al_switch, False, False, 0)
        box.pack_start(al_row, False, False, 0)

        # Manual Window Size (Width x Height)
        sz_lbl = Gtk.Label(label="Window Size (Width × Height)")
        sz_lbl.set_xalign(0.0)
        sz_lbl.get_style_context().add_class("panel-label")
        box.pack_start(sz_lbl, False, False, 0)

        sz_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._width_spin = Gtk.SpinButton.new_with_range(280, 3840, 10)
        self._width_spin.set_digits(0)
        self._width_spin.set_value(self.config["width"])
        self._height_spin = Gtk.SpinButton.new_with_range(80, 2160, 10)
        self._height_spin.set_digits(0)
        self._height_spin.set_value(self.config["height"])
        apply_sz_btn = self._make_icon_btn("Apply", "Apply window size", self._on_apply_size_clicked)
        sz_row.pack_start(self._width_spin, True, True, 0)
        sz_row.pack_start(Gtk.Label(label="×"), False, False, 0)
        sz_row.pack_start(self._height_spin, True, True, 0)
        sz_row.pack_start(apply_sz_btn, False, False, 0)
        box.pack_start(sz_row, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(box)
        return scroll

    def _setup_tray(self) -> None:
        self._tray_icon = None
        if self._use_layer_shell or "--tray" not in sys.argv:
            return
        try:
            if hasattr(Gtk, "StatusIcon"):
                icon = Gtk.StatusIcon()
                icon.set_from_icon_name("audio-x-generic")
                icon.set_tooltip_text(APP_TITLE)
                icon.connect("activate", self._on_tray_activate)
                icon.connect("popup-menu", self._on_tray_popup)
                self._tray_icon = icon
        except Exception:
            self._tray_icon = None

    def _on_tray_activate(self, _icon) -> None:
        if self.is_visible():
            self.hide()
        else:
            self.show_all()
            self._update_chrome_visibility()

    def _on_tray_popup(self, icon, button, activate_time) -> None:
        menu = Gtk.Menu()
        toggle_item = Gtk.MenuItem(label="Show / Hide")
        toggle_item.connect("activate", lambda _: self._on_tray_activate(icon))
        ct_label = "Unlock Click-Through" if self.click_through else "Lock Click-Through"
        ct_item = Gtk.MenuItem(label=ct_label)
        ct_item.connect("activate", lambda _: self._set_click_through(not self.click_through))
        quit_item = Gtk.MenuItem(label="Quit")
        quit_item.connect("activate", lambda _: self._quit_app())
        menu.append(toggle_item)
        menu.append(ct_item)
        menu.append(quit_item)
        menu.show_all()
        menu.popup(None, None, None, None, button, activate_time)

    def _is_active_ui(self) -> bool:
        if self.click_through:
            return False
        has_lyrics = bool(self._parsed_lines or self._plain_lines)
        return (
            not has_lyrics
            or self._hovered
            or self._dragging
            or self._active_panel != "lyrics"
            or self._collapsed
        )

    def _update_chrome_visibility(self) -> None:
        active = self._is_active_ui()
        root_ctx = self.root_box.get_style_context()
        if active:
            root_ctx.add_class("active")
            self.header_box.show()
            if self._collapsed:
                self.stack.hide()
                self.footer_box.hide()
            else:
                self.stack.show()
                self.footer_box.set_visible(not self.config["mini_mode"])
        else:
            root_ctx.remove_class("active")
            self.header_box.hide()
            self.footer_box.hide()
            self.stack.show()

    def _on_enter_notify(self, _widget, _event) -> bool:
        if self._leave_timer_id is not None:
            GLib.source_remove(self._leave_timer_id)
            self._leave_timer_id = None
        if not self._hovered:
            self._hovered = True
            self._update_chrome_visibility()
        return False

    def _on_leave_notify(self, _widget, event) -> bool:
        if event.detail == Gdk.NotifyType.INFERIOR:
            return False
        if self._leave_timer_id is not None:
            GLib.source_remove(self._leave_timer_id)
        self._leave_timer_id = GLib.timeout_add(LEAVE_DEBOUNCE_MS, self._check_pointer_left)
        return False

    def _check_pointer_left(self) -> bool:
        self._leave_timer_id = None
        if self._dragging:
            return False
        gdk_win = self.get_window()
        if gdk_win is not None:
            display = gdk_win.get_display()
            seat = display.get_default_seat() if display else None
            pointer = seat.get_pointer() if seat else None
            if pointer is not None:
                try:
                    win_at_ptr, px, py, _mask = gdk_win.get_device_position(pointer)
                    alloc = self.get_allocation()
                    if win_at_ptr is not None and 0 <= px <= alloc.width and 0 <= py <= alloc.height:
                        return False
                except Exception:
                    pass
        if self._hovered:
            self._hovered = False
            self._update_chrome_visibility()
        return False

    def _apply_click_through_region(self) -> None:
        w, h = self.get_size()
        _set_gdk_click_through(self.get_window(), self.click_through, w, h)
        self.queue_draw()
        if self._use_layer_shell and hasattr(GtkLayerShell, "try_force_commit"):
            try:
                GtkLayerShell.try_force_commit(self)
            except Exception:
                pass

    def _on_map_event(self, _widget, _event) -> bool:
        self._apply_click_through_region()
        return False

    def _on_sigusr1(self) -> bool:
        new_state = not self.click_through
        self._set_click_through(new_state)
        print(f"[MiniLyric] Click-through: {'LOCKED' if new_state else 'UNLOCKED'}", flush=True)
        return True

    def _on_ct_switch_toggled(self, switch: Gtk.Switch, _param) -> None:
        if self._updating_ct_switch:
            return
        self._set_click_through(switch.get_active())

    def _on_auto_lock_toggled(self, switch: Gtk.Switch, _param) -> None:
        self.config["auto_lock_on_unfocus"] = bool(switch.get_active())
        self._schedule_save_config()

    def _on_apply_size_clicked(self, _btn) -> None:
        new_w = max(280, int(self._width_spin.get_value()))
        new_h = max(80, int(self._height_spin.get_value()))
        self._collapsed = False
        self._saved_height = new_h
        self.config["width"] = new_w
        self.config["height"] = new_h
        self.resize(new_w, new_h)
        self._schedule_save_config()

    def _on_active_changed(self, _widget, _param) -> None:
        if not self.config.get("auto_lock_on_unfocus", False):
            return
        if self.is_active():
            if self.click_through:
                self._set_click_through(False)
        else:
            if not self._modal_open and not self._dragging and not self.click_through:
                self._set_click_through(True)

    def _set_click_through(self, enabled: bool) -> None:
        self.click_through = bool(enabled)
        self.config["click_through"] = self.click_through
        self._schedule_save_config()

        if hasattr(self, "_ct_switch"):
            self._updating_ct_switch = True
            self._ct_switch.set_active(self.click_through)
            self._updating_ct_switch = False

        if self.click_through:
            self._hovered = False
            self._dragging = False
            self._drag_mode = None
            if self._collapsed:
                self._collapsed = False
                w, _ = self.get_size()
                self.resize(w, self._saved_height)
            if self._active_panel != "lyrics":
                self._active_panel = "lyrics"
                self.stack.set_visible_child_name("lyrics")
            if self._use_layer_shell:
                GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)

        else:
            self._hovered = True

        self._update_chrome_visibility()
        self._apply_click_through_region()

    def _on_start_move_drag(self, _widget, event) -> bool:
        if event.button == 1:
            self._dragging = True
            if self._use_layer_shell:
                self._drag_mode = "move"
                self._drag_press_x = float(event.x)
                self._drag_press_y = float(event.y)
            else:
                self.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
                GLib.timeout_add(250, self._end_drag_flag)
            return True
        return False

    def _on_start_resize_drag(self, _widget, event) -> bool:
        if event.button == 1:
            self._dragging = True
            if self._use_layer_shell:
                self._drag_mode = "resize"
                self._drag_press_x = float(event.x)
                self._drag_press_y = float(event.y)
                w, h = self.get_size()
                self._resize_orig_w = w
                self._resize_orig_h = h
            else:
                self.begin_resize_drag(
                    Gdk.WindowEdge.SOUTH_EAST,
                    event.button,
                    int(event.x_root),
                    int(event.y_root),
                    event.time,
                )
                GLib.timeout_add(250, self._end_drag_flag)
            return True
        return False

    def _on_drag_motion(self, _widget, event) -> bool:
        if not self._use_layer_shell or not self._dragging:
            return False
        if self._drag_mode == "move":
            dx = int(round(float(event.x) - self._drag_press_x))
            dy = int(round(float(event.y) - self._drag_press_y))
            if dx != 0 or dy != 0:
                self._layer_x = max(0, self._layer_x + dx)
                self._layer_y = max(0, self._layer_y + dy)
                GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, self._layer_x)
                GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, self._layer_y)
                self.config["x"] = self._layer_x
                self.config["y"] = self._layer_y
                self._schedule_save_config()
            return True
        if self._drag_mode == "resize":
            dx = int(round(float(event.x) - self._drag_press_x))
            dy = int(round(float(event.y) - self._drag_press_y))
            new_w = max(280, self._resize_orig_w + dx)
            new_h = max(140, self._resize_orig_h + dy)
            self.resize(new_w, new_h)
            if not self._collapsed:
                self.config["width"] = new_w
                if not self.config.get("mini_mode", False):
                    self.config["height"] = new_h
                self._schedule_save_config()
            return True
        return False

    def _on_drag_release(self, _widget, event) -> bool:
        if self._use_layer_shell and self._dragging and event.button == 1:
            self._dragging = False
            self._drag_mode = None
            self._update_chrome_visibility()
            self._schedule_save_config()
            return True
        return False

    def _end_drag_flag(self) -> bool:
        self._dragging = False
        self._update_chrome_visibility()
        return False

    def _on_configure(self, _widget, event) -> bool:
        if not self._collapsed:
            if not self._use_layer_shell:
                self.config["x"] = int(event.x)
                self.config["y"] = int(event.y)
            self.config["width"] = int(event.width)
            if not self.config.get("mini_mode", False):
                self.config["height"] = int(event.height)
            self._schedule_save_config()
        return False

    def _schedule_save_config(self) -> None:
        if self._save_timer_id is not None:
            GLib.source_remove(self._save_timer_id)
        self._save_timer_id = GLib.timeout_add(500, self._flush_save_config)

    def _flush_save_config(self) -> bool:
        self._save_timer_id = None
        save_config(self.config)
        return False

    def _toggle_panel(self, name: str) -> None:
        if self._collapsed:
            self._on_toggle_collapse(None)
        if self._active_panel == name:
            self._show_panel("lyrics")
        else:
            self._show_panel(name)

    def _show_panel(self, name: str) -> None:
        self._active_panel = name
        if self._use_layer_shell:
            mode = (
                GtkLayerShell.KeyboardMode.ON_DEMAND
                if name in ("search", "lrc_input") and not self.click_through
                else GtkLayerShell.KeyboardMode.NONE
            )
            GtkLayerShell.set_keyboard_mode(self, mode)
        if name == "search" and not self.search_entry.get_text().strip():
            q = self._current_track_info.get("combined_query", "")
            if q:
                self.search_entry.set_text(q)
        self.stack.set_visible_child_name(name)
        self._update_chrome_visibility()

    def _on_toggle_collapse(self, _btn) -> None:
        self._collapsed = not self._collapsed
        if self._collapsed:
            _, h = self.get_size()
            self._saved_height = max(140, h)
            w, _ = self.get_size()
            self.resize(w, 44)
        else:
            w, _ = self.get_size()
            self.resize(w, 110 if self.config["mini_mode"] else self._saved_height)
        self._update_chrome_visibility()

    def _format_offset_label(self) -> str:
        val = self.config["offset"]
        return f"{val:+.1f}s" if abs(val) >= 0.05 else "0s"

    def _set_offset(self, new_val: float, persist_track: bool = True) -> None:
        self.config["offset"] = round(new_val, 2)
        self.offset_reset_btn.set_label(f"Sync {self._format_offset_label()}")
        if persist_track and self._current_track_key:
            save_track_offset(self._current_track_key, self.config["offset"])
        self._schedule_save_config()

    def _set_accent(self, accent_name: str) -> None:
        if accent_name == "auto" or accent_name in ACCENTS:
            self.config["accent"] = accent_name
            self._apply_css()
            self._schedule_save_config()

    def _update_cover_and_accent(self, art_url: str) -> None:
        self._current_art_url = art_url
        self._cover_accent = extract_cover_accent(art_url) if art_url else None
        loaded = False
        if art_url:
            try:
                import urllib.parse
                from PIL import Image, ImageDraw
                from gi.repository import GdkPixbuf, GLib as _GLib
                p = Path(urllib.parse.unquote(art_url[7:])) if art_url.startswith("file://") else Path(art_url)
                if p.exists():
                    with Image.open(p) as im:
                        rgb = im.convert("RGBA")
                        cw, ch = rgb.size
                        side = min(cw, ch)
                        crop = rgb.crop(((cw - side) // 2, (ch - side) // 2, (cw + side) // 2, (ch + side) // 2))
                        thumb = crop.resize((36, 36), Image.Resampling.LANCZOS)
                        mask = Image.new("L", (36, 36), 0)
                        ImageDraw.Draw(mask).rounded_rectangle([(0, 0), (36, 36)], radius=9, fill=255)
                        thumb.putalpha(mask)
                        data = thumb.tobytes()
                        pb = GdkPixbuf.Pixbuf.new_from_bytes(
                            _GLib.Bytes.new(data), GdkPixbuf.Colorspace.RGB, True, 8, 36, 36, 36 * 4
                        )
                        self.cover_image.set_from_pixbuf(pb)
                        loaded = True
            except Exception:
                loaded = False
        self.badge_stack.set_visible_child_name("art" if loaded else "icon")
        self._apply_css()

    def _on_play_pause_clicked(self, _btn) -> None:
        if self.play_btn.get_label() == "⏸":
            self.watcher.pause()
        else:
            self.watcher.play()

    @staticmethod
    def _fmt_time(sec: float) -> str:
        s = max(0, int(round(sec)))
        return f"{s // 60}:{s % 60:02d}"

    def _on_opacity_changed(self, scale: Gtk.Scale) -> None:
        self.config["opacity"] = round(scale.get_value(), 2)
        self._apply_css()
        self._schedule_save_config()

    def _on_font_size_changed(self, scale: Gtk.Scale) -> None:
        self.config["font_size"] = int(round(scale.get_value()))
        self._apply_css()
        self._schedule_save_config()

    def _on_aot_toggled(self, switch: Gtk.Switch, _param) -> None:
        active = switch.get_active()
        self.config["always_on_top"] = active
        if self._use_layer_shell:
            GtkLayerShell.set_layer(
                self,
                GtkLayerShell.Layer.OVERLAY if active else GtkLayerShell.Layer.BOTTOM,
            )
        else:
            self.set_keep_above(active)
        self._schedule_save_config()

    def _on_user_scroll(self, _widget, _event) -> bool:
        self._manual_scroll_until = time.monotonic() + MANUAL_SCROLL_PAUSE_SEC
        return False

    def _clear_lyrics_box(self) -> None:
        for child in self.lyrics_box.get_children():
            self.lyrics_box.remove(child)
        self._line_widgets.clear()
        self._active_index = -1

    def _render_message_lines(self, messages: List[str]) -> None:
        self._clear_lyrics_box()
        self._parsed_lines = []
        self._plain_lines = []
        self._is_synced = False
        for msg in messages:
            eb = Gtk.EventBox()
            eb.set_visible_window(False)
            lbl = Gtk.Label(label=msg)
            lbl.set_line_wrap(True)
            lbl.set_justify(Gtk.Justification.CENTER)
            lbl.set_xalign(0.5)
            lbl.get_style_context().add_class("lyric-line")
            eb.add(lbl)
            self.lyrics_box.pack_start(eb, False, False, 0)
        self.lyrics_box.show_all()

    def _render_lyrics_data(self, data: Optional[Dict[str, Any]], source_label: str) -> None:
        self._clear_lyrics_box()
        self._parsed_lines = []
        self._plain_lines = []
        self._is_synced = False
        self._lrc_offset_ms = 0

        if not data:
            self.status_label.set_text(source_label)
            self._render_message_lines(["No lyrics found"])
            return

        synced_text = (data.get("syncedLyrics") or "").strip()
        plain_text = (data.get("plainLyrics") or "").strip()

        if synced_text:
            parsed = parse_lrc(synced_text)
            if parsed["is_synced"]:
                self._parsed_lines = parsed["lines"]
                self._is_synced = True
                self._lrc_offset_ms = parsed["offset_ms"]
                for idx, item in enumerate(self._parsed_lines):
                    display_text = romanize_hangul(item["text"]) or "♪"
                    eb = Gtk.EventBox()
                    eb.set_visible_window(False)
                    eb.get_style_context().add_class("lyric-row")
                    eb.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
                    eb.connect("button-press-event", self._on_line_clicked, item["time"])

                    lbl = Gtk.Label(label=display_text)
                    lbl.set_line_wrap(True)
                    lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
                    lbl.set_max_width_chars(38)
                    lbl.set_justify(Gtk.Justification.CENTER)
                    lbl.set_xalign(0.5)
                    lbl.get_style_context().add_class("lyric-line")
                    eb.add(lbl)
                    self.lyrics_box.pack_start(eb, False, False, 0)
                    self._line_widgets.append((eb, lbl))

                self.lyrics_box.show_all()
                self._apply_two_line_visibility(0)
                self.status_label.set_text(f"{source_label} (Synced)")
                return

        if plain_text:
            self._plain_lines = [romanize_hangul(ln.strip()) for ln in plain_text.splitlines() if ln.strip()]
            for line_text in self._plain_lines:
                eb = Gtk.EventBox()
                eb.set_visible_window(False)
                lbl = Gtk.Label(label=line_text)
                lbl.set_line_wrap(True)
                lbl.set_justify(Gtk.Justification.CENTER)
                lbl.set_xalign(0.5)
                lbl.get_style_context().add_class("lyric-line")
                eb.add(lbl)
                self.lyrics_box.pack_start(eb, False, False, 0)
            self.lyrics_box.show_all()
            self.status_label.set_text(f"{source_label} (Plain)")
            return

        self.status_label.set_text("Empty lyrics")
        self._render_message_lines(["No lyrics available"])

    def _on_line_clicked(self, _widget, event, target_sec: float) -> bool:
        if event.button == 1 and self._current_can_seek:
            self.watcher.seek_to(target_sec)
            return True
        return False

    def _apply_two_line_visibility(self, start_idx: int) -> None:
        mini = bool(self.config.get("mini_mode", False))
        for i, (eb, _lbl) in enumerate(self._line_widgets):
            if i == start_idx or (not mini and i == start_idx + 1):
                eb.show()
            else:
                eb.hide()

    def _on_toggle_mini(self, _btn) -> None:
        mini = not bool(self.config.get("mini_mode", False))
        self.config["mini_mode"] = mini
        self._apply_two_line_visibility(max(0, self._active_index))
        w, _ = self.get_size()
        self._collapsed = False
        self.resize(w, 110 if mini else max(140, self.config["height"]))
        self._update_chrome_visibility()
        self._schedule_save_config()

    def _on_share_story(self, _btn) -> None:
        lyric = ""
        if 0 <= self._active_index < len(self._line_widgets):
            lyric = self._line_widgets[self._active_index][1].get_text()
        elif self._line_widgets:
            lyric = self._line_widgets[0][1].get_text()
        title = self.track_label.get_text()
        artist = self.artist_label.get_text()
        accent_hex = self._active_accent_hex()
        out_path = render_story_card(lyric, title, artist, accent_hex, art_url=self._current_art_url)
        if out_path:
            try:
                from gi.repository import GdkPixbuf
                pb = GdkPixbuf.Pixbuf.new_from_file(str(out_path))
                Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_image(pb)
            except Exception:
                pass
            self.status_label.set_text(f"• Story saved: {out_path.name}")
        else:
            self.status_label.set_text("• Share failed")

    def _update_active_line(self, position_sec: float) -> None:
        if not self._is_synced or not self._parsed_lines:
            return
        effective_sec = position_sec + self.config["offset"] + (self._lrc_offset_ms / 1000.0)
        idx = find_active_line_index(self._parsed_lines, effective_sec)
        if idx == self._active_index:
            return

        for old_i in (self._active_index, self._active_index + 1):
            if 0 <= old_i < len(self._line_widgets):
                ctx_old = self._line_widgets[old_i][1].get_style_context()
                ctx_old.remove_class("lyric-line-active")
                ctx_old.remove_class("lyric-line-next")
                ctx_old.add_class("lyric-line")

        self._active_index = idx
        self._apply_two_line_visibility(max(0, idx))
        if 0 <= idx < len(self._line_widgets):
            eb, lbl = self._line_widgets[idx]
            ctx_new = lbl.get_style_context()
            ctx_new.remove_class("lyric-line")
            ctx_new.add_class("lyric-line-active")

            if idx + 1 < len(self._line_widgets):
                _, next_lbl = self._line_widgets[idx + 1]
                ctx_next = next_lbl.get_style_context()
                ctx_next.remove_class("lyric-line")
                ctx_next.add_class("lyric-line-next")

            if time.monotonic() >= self._manual_scroll_until:
                GLib.idle_add(self._scroll_to_widget, eb)

    def _scroll_to_widget(self, widget: Gtk.Widget) -> bool:
        alloc = widget.get_allocation()
        vadj = self.lyrics_scroll.get_vadjustment()
        page_size = vadj.get_page_size()
        upper = vadj.get_upper()
        if page_size <= 0 or upper <= page_size:
            return False
        target = max(0.0, float(alloc.y) - 4.0)
        target = max(0.0, min(target, upper - page_size))
        self._programmatic_scroll = True
        vadj.set_value(target)
        self._programmatic_scroll = False
        return False

    def _on_poll_tick(self) -> bool:
        snap = self.watcher.poll()
        if not snap:
            if self._current_track_key is not None:
                self._fetch_seq += 1
                self._current_track_key = None
                self._current_can_seek = False
                self.track_label.set_text("No active media player")
                self.status_label.set_text("No player")
                self._render_message_lines(["Play a track in any MPRIS2 player..."])
            return True

        self._current_can_seek = snap["can_seek"]
        raw_title = snap["title"]
        raw_artist = snap["artist"]
        duration = snap["duration"]
        track_key = f"{snap['bus_name']}::{raw_title}::{raw_artist}::{int(round(duration))}"

        if track_key != self._current_track_key:
            self._current_track_key = track_key
            self._current_track_url = snap.get("url") or ""
            self._current_raw_title = raw_title
            self._current_duration = duration
            self._update_cover_and_accent(snap.get("art_url") or "")
            saved_off = get_saved_offset(track_key)
            self._set_offset(saved_off if saved_off is not None else 0.0, persist_track=False)
            info = sanitize_track_info(raw_title, raw_artist)
            self._current_track_info = info

            display_title = info["title"] or raw_title or "Unknown Track"
            display_artist = info["artist"] or raw_artist
            self.track_label.set_text(display_title)
            self.artist_label.set_text(display_artist or "YouTube / Media")
            self.search_entry.set_text(info["combined_query"])

            if is_instrumental_title(raw_title):
                self._fetch_seq += 1
                self.status_label.set_text("• Instrumental")
                self._render_message_lines(["Instrumental / Karaoke"])
            elif raw_title:
                self._start_lyrics_fetch(info, duration)
            else:
                self.status_label.set_text("No track metadata")
                self._render_message_lines(["Waiting for track metadata..."])

        self.play_btn.set_label("⏸" if snap["status"] == "Playing" else "▶")
        pos = float(snap["position"])
        self.time_cur_lbl.set_text(self._fmt_time(pos))
        self.time_tot_lbl.set_text(self._fmt_time(duration))
        self.progress_bar.set_fraction(min(1.0, max(0.0, pos / duration)) if duration > 0 else 0.0)
        self._update_active_line(pos)
        return True

    def _start_lyrics_fetch(self, info: Dict[str, Any], duration: float, force: bool = False) -> None:
        self._fetch_seq += 1
        seq = self._fetch_seq
        self.status_label.set_text("Searching...")
        self._render_message_lines(["Loading lyrics..."])

        def worker() -> None:
            res = self.lyrics_service.fetch_lyrics(info, duration, force_refresh=force)
            GLib.idle_add(self._on_lyrics_fetched, seq, res)

        threading.Thread(target=worker, daemon=True).start()

    def _on_lyrics_fetched(self, seq: int, res: Dict[str, Any]) -> bool:
        if seq != self._fetch_seq:
            return False
        if res.get("found") and res.get("data"):
            src_map = {"override": "Override", "cache": "Cache", "lrclib": "LRCLIB"}
            src = src_map.get(res.get("source", ""), "LRCLIB")
            track_key = self._current_track_key or ""
            url = self._current_track_url
            plain_only = (res["data"].get("plainLyrics") or "").strip() if not (res["data"].get("syncedLyrics") or "").strip() else ""
            if plain_only:
                cached_gen = get_generated_lrc(track_key)
                if cached_gen:
                    self._render_lyrics_data({"syncedLyrics": cached_gen, "plainLyrics": ""}, f"{src}+Sync")
                    return False

            self._render_lyrics_data(res["data"], src)
            if plain_only and url.startswith(("http://", "https://")):
                self.status_label.set_text(f"{src} (Syncing...)")

                def sync_plain_worker() -> None:
                    lrc = generate_lrc_from_url(url, plain_lyrics=plain_only)
                    GLib.idle_add(self._on_plain_synced, seq, track_key, src, lrc)

                threading.Thread(target=sync_plain_worker, daemon=True).start()
            elif (
                self._is_synced
                and self._parsed_lines
                and get_saved_offset(self._current_track_key or "") is None
                and should_auto_sync(
                    self._current_track_url,
                    self._current_duration,
                    float(res["data"].get("duration") or 0),
                    True,
                    self._current_raw_title,
                )
            ):
                track_key = self._current_track_key or ""
                url = self._current_track_url
                first_t = float(self._parsed_lines[0]["time"])
                self.status_label.set_text(f"{src} (Syncing...)")

                def sync_worker() -> None:
                    est = estimate_mv_offset(url, first_t)
                    GLib.idle_add(self._on_auto_sync_done, seq, track_key, src, est)

                threading.Thread(target=sync_worker, daemon=True).start()
        elif not res.get("ok"):
            self.status_label.set_text("Network error")
            self._render_message_lines(["Failed to reach LRCLIB"])
        else:
            track_key = self._current_track_key or ""
            url = self._current_track_url
            query = self._current_track_info.get("combined_query") or self._current_track_info.get("title") or ""
            cached_gen = get_generated_lrc(track_key)
            if cached_gen:
                self._render_lyrics_data({"syncedLyrics": cached_gen, "plainLyrics": ""}, "Generated")
            elif url.startswith(("http://", "https://")) or query:
                self.status_label.set_text("Searching Genius / Generating...")
                self._render_message_lines(["Not found on LRCLIB", "Checking Genius & syncing lyrics..."])

                raw_title = self._current_raw_title
                raw_artist = self._current_track_info.get("artist", "")
                duration = self._current_duration

                def gen_worker() -> None:
                    cleaned = smart_clean_title_groq(raw_title, raw_artist)
                    if cleaned:
                        smart_info = sanitize_track_info(cleaned["title"], cleaned["artist"])
                        smart_res = self.lyrics_service.fetch_lyrics(smart_info, duration)
                        if smart_res.get("found") and smart_res.get("data"):
                            GLib.idle_add(self._on_lyrics_fetched, seq, smart_res)
                            return
                    genius_plain = fetch_genius_lyrics(query) if query else None
                    lrc = generate_lrc_from_url(url, plain_lyrics=genius_plain) if url.startswith(("http://", "https://")) else None
                    GLib.idle_add(self._on_lrc_generated, seq, track_key, lrc, genius_plain)

                threading.Thread(target=gen_worker, daemon=True).start()
            else:
                self._render_lyrics_data(None, "Not found")
        return False

    def _on_lrc_generated(self, seq: int, track_key: str, lrc: Optional[str], plain: Optional[str] = None) -> bool:
        if seq != self._fetch_seq or track_key != self._current_track_key:
            return False
        if lrc:
            save_generated_lrc(track_key, lrc)
            src = "Genius+Sync" if plain else "Generated"
            self._render_lyrics_data({"syncedLyrics": lrc, "plainLyrics": ""}, src)
        elif plain:
            self._render_lyrics_data({"syncedLyrics": "", "plainLyrics": plain}, "Genius")
        else:
            self._render_lyrics_data(None, "Not found")
        return False

    def _on_auto_sync_done(self, seq: int, track_key: str, src: str, est: Optional[float]) -> bool:
        if seq != self._fetch_seq or track_key != self._current_track_key:
            return False
        if est is not None:
            self._set_offset(est, persist_track=True)
            self.status_label.set_text(f"{src} (Auto {est:+.1f}s)")
        else:
            self.status_label.set_text(f"{src} (Synced)")
        return False

    def _on_plain_synced(self, seq: int, track_key: str, src: str, lrc: Optional[str]) -> bool:
        if seq != self._fetch_seq or track_key != self._current_track_key:
            return False
        if lrc:
            save_generated_lrc(track_key, lrc)
            self._render_lyrics_data({"syncedLyrics": lrc, "plainLyrics": ""}, f"{src}+Sync")
        else:
            self.status_label.set_text(f"{src} (Plain)")
        return False

    def _on_search_submit(self) -> None:
        q = self.search_entry.get_text().strip()
        if not q:
            return
        self._search_seq += 1
        seq = self._search_seq
        self.search_status.set_text("Searching LRCLIB...")
        for child in self.search_listbox.get_children():
            self.search_listbox.remove(child)
        self._search_results.clear()

        def worker() -> None:
            try:
                results = self.lyrics_service.search_manual(q)
                GLib.idle_add(self._on_search_results, seq, results, None)
            except Exception as exc:
                GLib.idle_add(self._on_search_results, seq, [], str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_search_results(self, seq: int, results: List[Dict[str, Any]], err: Optional[str]) -> bool:
        if seq != self._search_seq:
            return False
        if err:
            self.search_status.set_text(f"Error: {err}")
            return False
        self._search_results = results
        if not results:
            self.search_status.set_text("No results found.")
            return False

        self.search_status.set_text(f"{len(results)} result(s) — click to apply")
        for idx, item in enumerate(results[:25]):
            row = Gtk.ListBoxRow()
            row.item_index = idx
            dur = int(round(item.get("duration") or 0))
            mins, secs = divmod(dur, 60)
            tag = "Synced" if item.get("hasSynced") else "Plain"
            text = f"{item.get('trackName', '')} — {item.get('artistName', '')} [{mins}:{secs:02d}] ({tag})"
            lbl = Gtk.Label(label=text)
            lbl.set_xalign(0.0)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            lbl.set_margin_top(4)
            lbl.set_margin_bottom(4)
            lbl.set_margin_start(6)
            lbl.set_margin_end(6)
            lbl.get_style_context().add_class("panel-label")
            row.add(lbl)
            self.search_listbox.add(row)
        self.search_listbox.show_all()
        return False

    def _on_search_row_activated(self, _listbox, row: Gtk.ListBoxRow) -> None:
        idx = getattr(row, "item_index", -1)
        if 0 <= idx < len(self._search_results):
            chosen = self._search_results[idx]
            title = self._current_track_info.get("title", "")
            artist = self._current_track_info.get("artist", "")
            if title or artist:
                self.lyrics_service.save_override(title, artist, chosen)
            self._render_lyrics_data(chosen, "Override")
            self._show_panel("lyrics")

    def _on_open_lrc_file(self, _btn) -> None:
        dialog = Gtk.FileChooserDialog(
            title="Select LRC or Text File",
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons(
            Gtk.STOCK_CANCEL,
            Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OPEN,
            Gtk.ResponseType.OK,
        )
        filt = Gtk.FileFilter()
        filt.set_name("Lyrics (*.lrc, *.txt)")
        filt.add_pattern("*.lrc")
        filt.add_pattern("*.txt")
        dialog.add_filter(filt)

        self._modal_open = True
        try:
            if dialog.run() == Gtk.ResponseType.OK:
                filename = dialog.get_filename()
                if filename:
                    try:
                        content = Path(filename).read_text(encoding="utf-8", errors="replace")
                        self.lrc_textview.get_buffer().set_text(content)
                    except OSError:
                        pass
        finally:
            self._modal_open = False
            dialog.destroy()

    def _on_apply_pasted_lrc(self, _btn) -> None:
        buf = self.lrc_textview.get_buffer()
        start, end = buf.get_bounds()
        raw = buf.get_text(start, end, False).strip()
        if not raw:
            return

        parsed = parse_lrc(raw)
        data = {
            "trackName": self._current_track_info.get("title", ""),
            "artistName": self._current_track_info.get("artist", ""),
            "syncedLyrics": raw if parsed["is_synced"] else "",
            "plainLyrics": "" if parsed["is_synced"] else raw,
            "hasSynced": parsed["is_synced"],
        }
        title = self._current_track_info.get("title", "")
        artist = self._current_track_info.get("artist", "")
        if title or artist:
            self.lyrics_service.save_override(title, artist, data)
        self._render_lyrics_data(data, "Override")
        self._show_panel("lyrics")

    def _on_clear_override(self, _btn) -> None:
        title = self._current_track_info.get("title", "")
        artist = self._current_track_info.get("artist", "")
        if title or artist:
            self.lyrics_service.clear_override(title, artist)
            self._show_panel("lyrics")
            self._start_lyrics_fetch(self._current_track_info, self._current_duration, force=True)

    def _quit_app(self) -> None:
        save_config(self.config)
        Gtk.main_quit()

    def _on_destroy(self, _widget) -> None:
        save_config(self.config)
        Gtk.main_quit()


def main() -> int:
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    win = MiniLyricWindow()
    print(
        f"[MiniLyric] Running (layer_shell={win._use_layer_shell}, "
        f"size={win.config['width']}x{win.config['height']}, "
        f"pos={win._layer_x},{win._layer_y}, click_through={win.click_through})",
        flush=True,
    )
    win.show_all()
    win._update_chrome_visibility()
    win.present()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
