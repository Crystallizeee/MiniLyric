"""LRCLIB client with persistent LRU cache and per-track local overrides."""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

LRCLIB_BASE = "https://lrclib.net/api"
USER_AGENT = "MiniLyric-Desktop/1.0"
REQUEST_TIMEOUT_SEC = 12
MAX_CACHE_ENTRIES = 150
FOUND_TTL_SEC = 7 * 24 * 60 * 60      # 7 days
NOT_FOUND_TTL_SEC = 10 * 60           # 10 minutes


def _default_cache_dir() -> Path:
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg_cache) if xdg_cache else Path.home() / ".cache"
    return base / "minilyric-desktop"


def normalize_track_key(title: str, artist: str, duration: float = 0.0) -> str:
    """Build a normalized key for caching and overrides."""
    t = (title or "").strip().lower()
    a = (artist or "").strip().lower()
    d = round(duration / 5) * 5 if isinstance(duration, (int, float)) and math.isfinite(duration) and duration > 0 else 0
    return f"{a}::{t}::{d}"


def normalize_override_key(title: str, artist: str) -> str:
    """Build a duration-independent normalized key for manual overrides."""
    t = (title or "").strip().lower()
    a = (artist or "").strip().lower()
    return f"{a}::{t}"


def _format_candidate(item: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not item or not isinstance(item, dict):
        return None
    synced = item.get("syncedLyrics") or ""
    plain = item.get("plainLyrics") or ""
    duration_val = item.get("duration")
    return {
        "id": item.get("id"),
        "trackName": item.get("trackName") or "",
        "artistName": item.get("artistName") or "",
        "albumName": item.get("albumName") or "",
        "duration": float(duration_val) if isinstance(duration_val, (int, float)) else 0.0,
        "syncedLyrics": synced,
        "plainLyrics": plain,
        "hasSynced": bool(synced.strip()),
    }


def _title_matches(target_title: str, cand_title: str) -> bool:
    t_tokens = re.findall(r"\w+", (target_title or "").lower())
    c_tokens = re.findall(r"\w+", (cand_title or "").lower())
    if not t_tokens or not c_tokens:
        return True
    t_set = set(t_tokens)
    c_set = set(c_tokens)
    if t_set <= c_set or c_set <= t_set:
        return True
    return (len(t_set & c_set) / len(t_set)) >= 0.5


def pick_best_candidate(
    candidates: Any,
    target_duration: float = 0.0,
    target_title: str = "",
) -> Optional[Dict[str, Any]]:
    """Select the best non-instrumental lyric candidate matching target duration and title."""
    if not isinstance(candidates, list) or not candidates:
        return None

    has_duration = isinstance(target_duration, (int, float)) and math.isfinite(target_duration) and target_duration > 0
    has_target_title = isinstance(target_title, str) and bool(target_title.strip())
    scored = []

    for raw in candidates:
        if not isinstance(raw, dict) or raw.get("instrumental"):
            continue
        synced = (raw.get("syncedLyrics") or "").strip()
        plain = (raw.get("plainLyrics") or "").strip()
        if not synced and not plain:
            continue

        cand_dur = raw.get("duration")
        cand_dur = float(cand_dur) if isinstance(cand_dur, (int, float)) and cand_dur > 0 else 0.0
        diff = abs(cand_dur - target_duration) if (has_duration and cand_dur > 0) else 0.0
        is_fallback = has_duration and cand_dur > 0 and diff > 15

        if is_fallback and diff > 90:
            continue

        has_synced = bool(synced)
        if is_fallback:
            tier = 4 if has_synced else 5
        elif has_synced:
            tier = 0 if diff <= 5 else 1
        else:
            tier = 2 if diff <= 5 else 3

        mismatch_rank = 0 if (not has_target_title or _title_matches(target_title, raw.get("trackName") or "")) else 1
        scored.append((mismatch_rank, tier, diff, raw))

    if not scored:
        return None

    scored.sort(key=lambda x: (x[0], x[1], x[2]))
    return _format_candidate(scored[0][3])


class LyricsService:
    """Fetches, caches, and overrides lyrics from LRCLIB."""

    def __init__(self, cache_dir: Optional[Path] = None) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else _default_cache_dir()
        self.cache_file = self.cache_dir / "lyrics-cache.json"
        self.overrides_file = self.cache_dir / "overrides.json"
        self._lock = threading.Lock()
        self._session = requests.Session()
        self._session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        })

    def _read_json(self, path: Path) -> Dict[str, Any]:
        try:
            if path.exists():
                with path.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
        except (OSError, ValueError):
            pass
        return {}

    def _write_json(self, path: Path, data: Dict[str, Any]) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        tmp_path.replace(path)

    def _get_override(self, title: str, artist: str) -> Optional[Dict[str, Any]]:
        key = normalize_override_key(title, artist)
        with self._lock:
            overrides = self._read_json(self.overrides_file)
            entry = overrides.get(key)
            return dict(entry) if isinstance(entry, dict) else None

    def save_override(self, title: str, artist: str, data: Dict[str, Any]) -> None:
        """Persist a manual/local LRC override for a track."""
        key = normalize_override_key(title, artist)
        with self._lock:
            overrides = self._read_json(self.overrides_file)
            overrides[key] = data
            self._write_json(self.overrides_file, overrides)

    def clear_override(self, title: str, artist: str) -> bool:
        """Remove a manual/local override for a track."""
        key = normalize_override_key(title, artist)
        with self._lock:
            overrides = self._read_json(self.overrides_file)
            if key in overrides:
                del overrides[key]
                self._write_json(self.overrides_file, overrides)
                return True
        return False

    def _get_cached(self, cache_key: str) -> Optional[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            cache = self._read_json(self.cache_file)
            entry = cache.get(cache_key)
            if not isinstance(entry, dict):
                return None

            ttl = FOUND_TTL_SEC if entry.get("status") == "found" else NOT_FOUND_TTL_SEC
            if now - entry.get("cachedAt", 0) > ttl:
                del cache[cache_key]
                self._write_json(self.cache_file, cache)
                return None

            entry["lastAccessed"] = now
            cache[cache_key] = entry
            self._write_json(self.cache_file, cache)
            return dict(entry)

    def _set_cached(self, cache_key: str, status: str, data: Optional[Dict[str, Any]]) -> None:
        now = time.time()
        with self._lock:
            cache = self._read_json(self.cache_file)
            cache[cache_key] = {
                "status": status,
                "data": data,
                "cachedAt": now,
                "lastAccessed": now,
            }
            if len(cache) > MAX_CACHE_ENTRIES:
                sorted_keys = sorted(
                    cache.keys(),
                    key=lambda k: cache[k].get("lastAccessed", 0) if isinstance(cache[k], dict) else 0,
                )
                for old_key in sorted_keys[: len(cache) - MAX_CACHE_ENTRIES]:
                    del cache[old_key]
            self._write_json(self.cache_file, cache)

    def _fetch_json(self, endpoint: str, params: Dict[str, Any]) -> Any:
        url = f"{LRCLIB_BASE}/{endpoint}"
        resp = self._session.get(url, params=params, timeout=REQUEST_TIMEOUT_SEC)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.json()

    def _try_get_exact(self, track_name: str, artist_name: str, duration: float) -> Optional[Dict[str, Any]]:
        if not track_name or not artist_name:
            return None
        params: Dict[str, Any] = {
            "track_name": track_name,
            "artist_name": artist_name,
        }
        if isinstance(duration, (int, float)) and math.isfinite(duration) and duration > 0:
            params["duration"] = int(round(duration))
        try:
            exact = self._fetch_json("get", params)
            if isinstance(exact, dict) and (exact.get("syncedLyrics") or exact.get("plainLyrics")):
                return _format_candidate(exact)
        except (requests.RequestException, ValueError):
            pass
        return None

    def _lookup_lrclib(self, track_info: Dict[str, Any], duration: float) -> Optional[Dict[str, Any]]:
        title = track_info.get("title", "")
        artist = track_info.get("artist", "")
        fallback_title = track_info.get("fallback_title", "")
        fallback_artist = track_info.get("fallback_artist", "")
        swapped = track_info.get("swapped")
        combined_query = track_info.get("combined_query", "")

        exact = self._try_get_exact(title, artist, duration)
        if exact:
            return exact

        if isinstance(swapped, dict) and swapped.get("title") and swapped.get("artist"):
            swapped_exact = self._try_get_exact(swapped["title"], swapped["artist"], duration)
            if swapped_exact:
                return swapped_exact

        queries: List[str] = []
        seen = set()

        def add_query(q: str) -> None:
            norm = (q or "").strip()
            if not norm:
                return
            low = norm.lower()
            if low not in seen:
                seen.add(low)
                queries.append(norm)

        add_query(" ".join(p for p in (artist, title) if p))
        add_query(combined_query)
        add_query(" ".join(p for p in (fallback_artist, fallback_title) if p))
        add_query(fallback_title)

        for q in queries:
            results = self._fetch_json("search", {"q": q})
            best = pick_best_candidate(results, duration, target_title=title or fallback_title)
            if best:
                return best

        return None

    def fetch_lyrics(
        self,
        track_info: Dict[str, Any],
        duration: float = 0.0,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """Lookup lyrics via local override -> cache -> LRCLIB API."""
        title = track_info.get("title", "")
        artist = track_info.get("artist", "")

        override = self._get_override(title, artist)
        if override:
            return {"ok": True, "found": True, "source": "override", "data": override}

        cache_key = normalize_track_key(title, artist, duration)
        if not force_refresh:
            cached = self._get_cached(cache_key)
            if cached:
                found = cached.get("status") == "found"
                return {
                    "ok": True,
                    "found": found,
                    "source": "cache",
                    "data": cached.get("data"),
                }

        try:
            result = self._lookup_lrclib(track_info, duration)
            if result:
                self._set_cached(cache_key, "found", result)
                return {"ok": True, "found": True, "source": "lrclib", "data": result}
            self._set_cached(cache_key, "not_found", None)
            return {"ok": True, "found": False, "source": "lrclib", "data": None}
        except (requests.RequestException, ValueError) as exc:
            return {"ok": False, "found": False, "source": "error", "error": str(exc), "data": None}

    def search_manual(self, query: str) -> List[Dict[str, Any]]:
        """Search LRCLIB manually and return formatted non-instrumental candidates."""
        q = (query or "").strip()
        if not q:
            return []
        results = self._fetch_json("search", {"q": q})
        if not isinstance(results, list):
            return []

        formatted: List[Dict[str, Any]] = []
        for item in results:
            if not isinstance(item, dict) or item.get("instrumental"):
                continue
            if not (item.get("syncedLyrics") or "").strip() and not (item.get("plainLyrics") or "").strip():
                continue
            cand = _format_candidate(item)
            if cand:
                formatted.append(cand)
        return formatted
