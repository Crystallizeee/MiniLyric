"""MPRIS2 D-Bus media player watcher with smooth playback position interpolation."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import dbus

MPRIS_PREFIX = "org.mpris.MediaPlayer2."
MPRIS_PATH = "/org/mpris/MediaPlayer2"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
PROPS_IFACE = "org.freedesktop.DBus.Properties"


class MprisWatcher:
    """Monitors active MPRIS2 media players on the D-Bus session bus."""

    def __init__(self) -> None:
        self._bus: Optional[dbus.SessionBus] = None
        self._active_bus_name: Optional[str] = None
        self._last_track_key: Optional[str] = None
        self._last_raw_pos: float = 0.0
        self._anchor_pos: float = 0.0
        self._anchor_mono: float = time.monotonic()
        self._last_status: str = "Stopped"
        self._last_rate: float = 1.0

    def _get_bus(self) -> Optional[dbus.SessionBus]:
        if self._bus is None:
            try:
                self._bus = dbus.SessionBus()
            except dbus.DBusException:
                return None
        return self._bus

    def list_players(self) -> List[str]:
        """Return all available org.mpris.MediaPlayer2.* bus names."""
        bus = self._get_bus()
        if bus is None:
            return []
        try:
            names = bus.list_names()
            return [str(n) for n in names if str(n).startswith(MPRIS_PREFIX)]
        except dbus.DBusException:
            return []

    def _read_player_props(self, bus_name: str) -> Optional[Dict[str, Any]]:
        bus = self._get_bus()
        if bus is None:
            return None
        try:
            proxy = bus.get_object(bus_name, MPRIS_PATH)
            props = dbus.Interface(proxy, PROPS_IFACE)
            all_props = props.GetAll(PLAYER_IFACE)
        except dbus.DBusException:
            return None

        metadata = all_props.get("Metadata", {}) or {}
        raw_title = str(metadata.get("xesam:title", "") or "").strip()

        raw_artist_val = metadata.get("xesam:artist", [])
        if isinstance(raw_artist_val, (list, tuple)):
            raw_artist = ", ".join(str(a).strip() for a in raw_artist_val if str(a).strip())
        else:
            raw_artist = str(raw_artist_val or "").strip()

        length_us = metadata.get("mpris:length", 0)
        duration_sec = float(length_us) / 1_000_000.0 if isinstance(length_us, (int, float)) and length_us > 0 else 0.0

        pos_us = all_props.get("Position", 0)
        position_sec = float(pos_us) / 1_000_000.0 if isinstance(pos_us, (int, float)) and pos_us > 0 else 0.0

        status = str(all_props.get("PlaybackStatus", "Stopped") or "Stopped")
        rate_val = all_props.get("Rate", 1.0)
        rate = float(rate_val) if isinstance(rate_val, (int, float)) and rate_val > 0 else 1.0
        can_seek = bool(all_props.get("CanSeek", False))
        track_id = str(metadata.get("mpris:trackid", "") or "")
        url = str(metadata.get("xesam:url", "") or "")
        art_url = str(metadata.get("mpris:artUrl", "") or "")

        return {
            "bus_name": bus_name,
            "title": raw_title,
            "artist": raw_artist,
            "duration": duration_sec,
            "raw_position": position_sec,
            "status": status,
            "rate": rate,
            "can_seek": can_seek,
            "track_id": track_id,
            "url": url,
            "art_url": art_url,
        }

    def _select_player(self, snapshots: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not snapshots:
            self._active_bus_name = None
            return None

        playing = [s for s in snapshots if s["status"] == "Playing"]
        if playing:
            def _score(s: Dict[str, Any]) -> tuple:
                return (
                    1 if s["duration"] > 0 else 0,
                    1 if s["raw_position"] > 0 else 0,
                    1 if "plasma-browser-integration" in s["bus_name"] else 0,
                    1 if s["artist"] else 0,
                    1 if s["bus_name"] == self._active_bus_name else 0,
                )

            best = max(playing, key=_score)
            self._active_bus_name = best["bus_name"]
            return best

        if self._active_bus_name:
            for s in snapshots:
                if s["bus_name"] == self._active_bus_name:
                    return s

        self._active_bus_name = snapshots[0]["bus_name"]
        return snapshots[0]

    def poll(self) -> Optional[Dict[str, Any]]:
        """Poll active MPRIS player and return state with smoothly interpolated position."""
        players = self.list_players()
        snapshots = []
        for bus_name in players:
            snap = self._read_player_props(bus_name)
            if snap:
                snapshots.append(snap)

        selected = self._select_player(snapshots)
        if not selected:
            self._last_track_key = None
            self._last_status = "Stopped"
            return None

        now = time.monotonic()
        track_key = f"{selected['bus_name']}::{selected['track_id']}::{selected['title']}::{selected['artist']}"
        raw_pos = selected["raw_position"]
        status = selected["status"]
        rate = selected["rate"]

        if track_key != self._last_track_key:
            self._last_track_key = track_key
            self._anchor_pos = raw_pos
            self._anchor_mono = now
            self._last_raw_pos = raw_pos
            self._last_status = status
            self._last_rate = rate
        else:
            if status == "Playing":
                if self._last_status != "Playing":
                    self._anchor_pos = raw_pos
                    self._anchor_mono = now
                else:
                    estimated = self._anchor_pos + (now - self._anchor_mono) * self._last_rate
                    # Resync when D-Bus position actually changes or drifts > 0.15s
                    if raw_pos != self._last_raw_pos or (raw_pos > 0 and abs(raw_pos - estimated) > 0.15):
                        self._anchor_pos = raw_pos
                        self._anchor_mono = now
            else:
                self._anchor_pos = raw_pos
                self._anchor_mono = now

            self._last_raw_pos = raw_pos
            self._last_status = status
            self._last_rate = rate

        if status == "Playing":
            interp_pos = self._anchor_pos + (now - self._anchor_mono) * rate
        else:
            interp_pos = self._anchor_pos

        if selected["duration"] > 0:
            interp_pos = min(max(0.0, interp_pos), selected["duration"])
        else:
            interp_pos = max(0.0, interp_pos)

        selected["position"] = interp_pos
        return selected

    def seek_to(self, seconds: float) -> bool:
        """Seek the active player to the given position in seconds."""
        if not self._active_bus_name:
            return False
        snap = self._read_player_props(self._active_bus_name)
        if not snap or not snap["can_seek"] or not snap["track_id"]:
            return False

        bus = self._get_bus()
        if bus is None:
            return False

        target_us = max(0, int(round(seconds * 1_000_000)))
        try:
            proxy = bus.get_object(self._active_bus_name, MPRIS_PATH)
            player = dbus.Interface(proxy, PLAYER_IFACE)
            player.SetPosition(dbus.ObjectPath(snap["track_id"]), dbus.Int64(target_us))
            self._anchor_pos = max(0.0, seconds)
            self._anchor_mono = time.monotonic()
            self._last_raw_pos = self._anchor_pos
            return True
        except dbus.DBusException:
            return False

    def _call_player_method(self, method_name: str) -> bool:
        if not self._active_bus_name:
            return False
        bus = self._get_bus()
        if bus is None:
            return False
        try:
            proxy = bus.get_object(self._active_bus_name, MPRIS_PATH)
            player = dbus.Interface(proxy, PLAYER_IFACE)
            getattr(player, method_name)()
            return True
        except dbus.DBusException:
            return False

    def pause(self) -> bool:
        """Pause the active MPRIS2 player."""
        return self._call_player_method("Pause")

    def play(self) -> bool:
        """Resume playback on the active MPRIS2 player."""
        return self._call_player_method("Play")
