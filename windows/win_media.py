"""Windows GSMTC (GlobalSystemMediaTransportControls) media watcher."""

from __future__ import annotations

import asyncio
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional

_ART_CACHE_PATH = Path(tempfile.gettempdir()) / "minilyric_win_cover.png"


class WinMediaWatcher:
    """Polls active Windows media playback via WinRT GSMTC."""

    def __init__(self) -> None:
        self._last_track_key: Optional[str] = None
        self._anchor_pos: float = 0.0
        self._anchor_mono: float = time.monotonic()
        self._last_raw_pos: float = 0.0
        self._last_status: str = "Stopped"
        self._art_sig: Optional[str] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def _run_coro(self, coro):
        if self._loop is None or self._loop.is_closed():
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
        return self._loop.run_until_complete(coro)

    async def _poll_async(self) -> Optional[Dict[str, Any]]:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as SessionManager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )
        from winrt.windows.storage.streams import DataReader

        mgr = await SessionManager.request_async()
        session = mgr.get_current_session()
        if session is None:
            return None

        info = await session.try_get_media_properties_async()
        pb = session.get_playback_info()
        tl = session.get_timeline_properties()

        raw_title = str(getattr(info, "title", "") or "").strip()
        raw_artist = str(getattr(info, "artist", "") or "").strip()
        status_enum = pb.playback_status if pb else None
        status = "Playing" if status_enum == PlaybackStatus.PLAYING else "Paused"

        end_td = tl.end_time if tl else None
        pos_td = tl.position if tl else None
        duration = end_td.total_seconds() if end_td else 0.0
        raw_pos = pos_td.total_seconds() if pos_td else 0.0

        art_url = ""
        thumb = getattr(info, "thumbnail", None)
        sig = f"{raw_title}::{raw_artist}"
        if thumb is not None and sig != self._art_sig:
            try:
                stream = await thumb.open_read_async()
                size = int(stream.size)
                if 0 < size < 10_000_000:
                    reader = DataReader(stream)
                    await reader.load_async(size)
                    buf = bytearray(size)
                    reader.read_bytes(buf)
                    _ART_CACHE_PATH.write_bytes(bytes(buf))
                    self._art_sig = sig
            except Exception:
                pass
        if _ART_CACHE_PATH.exists() and sig == self._art_sig:
            art_url = str(_ART_CACHE_PATH)

        return {
            "bus_name": "windows-gsmtc",
            "title": raw_title,
            "artist": raw_artist,
            "duration": max(0.0, float(duration)),
            "raw_position": max(0.0, float(raw_pos)),
            "status": status,
            "rate": 1.0,
            "can_seek": True,
            "art_url": art_url,
        }

    def poll(self) -> Optional[Dict[str, Any]]:
        try:
            snap = self._run_coro(self._poll_async())
        except Exception:
            return None
        if not snap:
            self._last_track_key = None
            return None

        now = time.monotonic()
        track_key = f"{snap['title']}::{snap['artist']}"
        raw_pos = snap["raw_position"]
        status = snap["status"]

        if track_key != self._last_track_key:
            self._last_track_key = track_key
            self._anchor_pos = raw_pos
            self._anchor_mono = now
            self._last_raw_pos = raw_pos
            self._last_status = status
        else:
            if status == "Playing":
                if self._last_status != "Playing":
                    self._anchor_pos = raw_pos
                    self._anchor_mono = now
                else:
                    estimated = self._anchor_pos + (now - self._anchor_mono)
                    if raw_pos != self._last_raw_pos or (raw_pos > 0 and abs(raw_pos - estimated) > 0.15):
                        self._anchor_pos = raw_pos
                        self._anchor_mono = now
            else:
                self._anchor_pos = raw_pos
                self._anchor_mono = now
            self._last_raw_pos = raw_pos
            self._last_status = status

        pos = self._anchor_pos + (now - self._anchor_mono) if status == "Playing" else self._anchor_pos
        if snap["duration"] > 0:
            pos = min(max(0.0, pos), snap["duration"])
        snap["position"] = max(0.0, pos)
        return snap

    async def _control_async(self, action: str) -> bool:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as SessionManager,
        )

        mgr = await SessionManager.request_async()
        session = mgr.get_current_session()
        if session is None:
            return False
        if action == "pause":
            return bool(await session.try_pause_async())
        if action == "play":
            return bool(await session.try_play_async())
        return False

    def pause(self) -> bool:
        try:
            return self._run_coro(self._control_async("pause"))
        except Exception:
            return False

    def play(self) -> bool:
        try:
            return self._run_coro(self._control_async("play"))
        except Exception:
            return False
