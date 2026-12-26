"""LRC parser, binary search helper, and track metadata sanitizer."""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional

TIMESTAMP_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
META_RE = re.compile(r"^\[(ar|ti|al|au|by|offset|length):\s*(.*?)\s*\]$", re.IGNORECASE)

EMOJI_RE = re.compile(
    "["
    "\U0001F1E6-\U0001F1FF"  # Regional indicator flags
    "\U0001F300-\U0001FAFF"  # Misc symbols, pictographs, emoticons, supplemental
    "\U0001F000-\U0001F02F"  # Mahjong
    "\U0001F0A0-\U0001F0FF"  # Playing cards
    "\U0001F200-\U0001F2FF"  # Enclosed ideographic
    "\u2600-\u27BF"          # Misc symbols & dingbats
    "\u2300-\u23FF"          # Misc technical
    "\u2B00-\u2BFF"          # Misc symbols & arrows
    "\uFE0E\uFE0F"           # Variation selectors
    "\u200D"                 # Zero-width joiner
    "\u20E3"                 # Combining enclosing keycap
    "]+"
)

NOISE_BRACKETS_RE = re.compile(
    r"\s*[\(\[](?:"
    r"official\s*(?:music\s*|musik\s*)?(?:video|audio|lyric\s*video|video\s*lirik|visualizer|hd|4k)"
    r"|mv|m/v|musik\s*video|video\s*lirik|lyrics?|lyric\s*video"
    r"|lirik(?:\s*(?:lagu|video|terjemahan|indo(?:nesia)?|&|\+))*"
    r"|terjemahan(?:\s*(?:indo(?:nesia)?|lirik))?"
    r"|(?:eng|indo(?:nesia)?)\s*sub|sub\s*(?:eng|indo(?:nesia)?)|indo(?:nesia)?"
    r"|audio|4k|hd|uhd|hq|visualizer|explicit|clean"
    r"|live(?:\s+at\s+[^\)\]]+)?"
    r"|remaster(?:ed)?(?:\s*\d{4})?"
    r"|color\s*coded(?:\s*lyrics)?"
    r"|(?:[^\)\]]*\b)?cover(?:\s+(?:by|version)\s*[^\)\]]*)?"
    r"|karaoke(?:\s*version)?"
    r"|sped\s*up|slowed(?:\s*(?:\+|&|and)?\s*reverb)?|reverb"
    r"|ost(?:\s+[^\)\]]+)?"
    r"|(?:kor|korean|jpn|japanese|eng|english|chn|chinese)\s*ver(?:sion)?\.?"
    r")[\)\]]",
    re.IGNORECASE,
)

CHANNEL_NOISE_RE = re.compile(r"\s*-\s*topic$|\s*vevo$", re.IGNORECASE)
YOUTUBE_SUFFIX_RE = re.compile(r"\s*[-–—]\s*youtube(?:\s+music)?$", re.IGNORECASE)
PIPE_NOISE_RE = re.compile(
    r"(?:\s*\|\s*[^|]*\b(?:"
    r"official|music\s*video|musik\s*video|mv|m/v|lyric(?:s)?(?:\s*video)?|"
    r"lirik(?:\s*lagu)?|video\s*lirik|terjemahan|sub(?:title)?|visualizer|"
    r"audio|live|acoustic|cover(?:\s+by)?|karaoke|remaster(?:ed)?|"
    r"sped\s*up|slowed|reverb|ost|4k|hd|uhd|hq|youtube"
    r")\b[^|]*)+$",
    re.IGNORECASE,
)
FEAT_PAREN_RE = re.compile(r"\s*[\(\[](?:feat\.?|ft\.?|featuring)\s+[^\)\]]+[\)\]]", re.IGNORECASE)
FEAT_TRAILING_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+.+$", re.IGNORECASE)
BILINGUAL_PAREN_RE = re.compile(r"(?<=[A-Za-z0-9])\s*\([^)]*[^\x00-\x7F][^)]*\)")
TRAILING_BARE_MV_RE = re.compile(r"\s+(?:m/?v|official\s+mv|official\s+video)$", re.IGNORECASE)
TRAILING_NON_ASCII_RE = re.compile(r"(?<=[A-Za-z0-9])\s+[^\x00-\x7F]+$")
SEP_RE = re.compile(r"^(.+?)(?:\s+[-–—]\s+|_)(.+)$")
QUOTED_TITLE_RE = re.compile(r"^(.+?)\s+['\"‘’“”「『]([^'\"’”」』]+)['\"‘’“”」』]$")
INSTRUMENTAL_RE = re.compile(r"\b(?:instrumental|karaoke|off\s+vocal|no\s+vocals?|minus\s+one)\b", re.IGNORECASE)


def is_instrumental_title(raw_title: str) -> bool:
    """Return True if the track title indicates an instrumental or karaoke version."""
    return isinstance(raw_title, str) and bool(INSTRUMENTAL_RE.search(raw_title))


def parse_lrc(lrc_text: str) -> Dict[str, Any]:
    """Parse LRC text into sorted lyric lines, sync flag, and offset metadata."""
    offset_ms = 0
    metadata: Dict[str, Any] = {"offsetMs": 0}
    lines: List[Dict[str, Any]] = []

    if not isinstance(lrc_text, str) or not lrc_text.strip():
        return {"lines": lines, "is_synced": False, "offset_ms": 0, "metadata": metadata}

    for raw_line in lrc_text.splitlines():
        trimmed = raw_line.strip()
        if not trimmed:
            continue

        timestamps: List[float] = []
        for match in TIMESTAMP_RE.finditer(trimmed):
            minutes = int(match.group(1))
            seconds = int(match.group(2))
            fraction = 0.0
            if match.group(3) is not None:
                frac_str = match.group(3)
                fraction = int(frac_str) / (10 ** len(frac_str))
            timestamps.append(minutes * 60 + seconds + fraction)

        if timestamps:
            text = TIMESTAMP_RE.sub("", trimmed).strip()
            for t in timestamps:
                lines.append({"time": t, "text": text})
            continue

        meta_match = META_RE.match(trimmed)
        if meta_match:
            key = meta_match.group(1).lower()
            value = meta_match.group(2)
            if key == "offset":
                try:
                    offset_ms = int(value)
                    metadata["offsetMs"] = offset_ms
                except ValueError:
                    pass
            else:
                metadata[key] = value

    lines.sort(key=lambda item: item["time"])

    return {
        "lines": lines,
        "is_synced": len(lines) > 0,
        "offset_ms": offset_ms,
        "metadata": metadata,
    }


def find_active_line_index(lines: List[Dict[str, Any]], effective_time_sec: float) -> int:
    """Binary search for the last lyric line with time <= effective_time_sec."""
    if not lines or not isinstance(effective_time_sec, (int, float)) or not math.isfinite(effective_time_sec):
        return -1

    if effective_time_sec < lines[0]["time"]:
        return -1

    low = 0
    high = len(lines) - 1
    result = -1

    while low <= high:
        mid = (low + high) // 2
        if lines[mid]["time"] <= effective_time_sec:
            result = mid
            low = mid + 1
        else:
            high = mid - 1

    return result


def strip_emojis(text: str) -> str:
    """Remove emojis, flag sequences, and variation selectors."""
    if not isinstance(text, str):
        return ""
    cleaned = EMOJI_RE.sub("", text)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def strip_noise_tags(text: str) -> str:
    """Remove emojis, YouTube/pipe noise suffixes, and music noise bracketed tags."""
    if not isinstance(text, str):
        return ""
    cleaned = strip_emojis(text)
    cleaned = PIPE_NOISE_RE.sub("", cleaned)
    cleaned = NOISE_BRACKETS_RE.sub("", cleaned)
    cleaned = YOUTUBE_SUFFIX_RE.sub("", cleaned)
    cleaned = NOISE_BRACKETS_RE.sub("", cleaned)
    cleaned = BILINGUAL_PAREN_RE.sub("", cleaned)
    cleaned = TRAILING_BARE_MV_RE.sub("", cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def clean_channel_name(artist: str) -> str:
    """Clean channel suffixes like '- Topic', 'VEVO', and trailing 'Official'."""
    if not isinstance(artist, str):
        return ""
    cleaned = strip_emojis(artist)
    cleaned = CHANNEL_NOISE_RE.sub("", cleaned)
    cleaned = BILINGUAL_PAREN_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+official$", "", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def strip_featuring(text: str) -> str:
    """Remove featuring/ft. annotations from title or artist."""
    if not isinstance(text, str):
        return ""
    cleaned = FEAT_PAREN_RE.sub("", text)
    cleaned = FEAT_TRAILING_RE.sub("", cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def sanitize_track_info(raw_title: str, raw_artist: str) -> Dict[str, Any]:
    """Clean raw track title/artist and generate primary, fallback, and swapped queries."""
    title = strip_noise_tags(raw_title or "")
    artist = clean_channel_name(raw_artist or "")
    swapped: Optional[Dict[str, str]] = None

    sep_match = SEP_RE.match(title)
    if sep_match:
        left = sep_match.group(1).strip()
        right = sep_match.group(2).strip()
        if not artist or left.lower() == artist.lower() or artist.lower() not in title.lower():
            artist = clean_channel_name(left)
            title = strip_noise_tags(right)
            swapped_title = strip_noise_tags(left)
            swapped_artist = clean_channel_name(right)
            if swapped_title and swapped_artist:
                swapped = {"title": swapped_title, "artist": swapped_artist}
    else:
        quoted_match = QUOTED_TITLE_RE.match(title)
        if quoted_match:
            left = TRAILING_NON_ASCII_RE.sub("", quoted_match.group(1).strip()).strip()
            right = quoted_match.group(2).strip()
            if left and right:
                artist = clean_channel_name(left)
                title = strip_noise_tags(right)

    fallback_title = strip_featuring(title)
    fallback_artist = strip_featuring(artist)
    combined_query = " ".join(part for part in (artist, title) if part).strip()

    return {
        "title": title,
        "artist": artist,
        "fallback_title": fallback_title,
        "fallback_artist": fallback_artist,
        "swapped": swapped,
        "combined_query": combined_query,
    }


_HANGUL_INITIALS = (
    "g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s",
    "ss", "", "j", "jj", "ch", "k", "t", "p", "h",
)
_HANGUL_MEDIALS = (
    "a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa",
    "wae", "oe", "yo", "u", "wo", "we", "wi", "yu", "eu", "ui", "i",
)
_HANGUL_FINALS = (
    "", "k", "k", "ks", "n", "nj", "nh", "t", "l", "lk",
    "lm", "lb", "ls", "lt", "lp", "lh", "m", "p", "ps", "t",
    "ss", "ng", "t", "ch", "k", "t", "p", "h",
)


def romanize_hangul(text: str) -> str:
    """Transliterate Hangul syllable blocks to Revised Romanization Latin text."""
    if not isinstance(text, str) or not text:
        return ""
    out: List[str] = []
    for ch in text:
        code = ord(ch)
        if 0xAC00 <= code <= 0xD7A3:
            offset = code - 0xAC00
            initial = offset // 588
            medial = (offset % 588) // 28
            final = offset % 28
            out.append(_HANGUL_INITIALS[initial] + _HANGUL_MEDIALS[medial] + _HANGUL_FINALS[final])
        else:
            out.append(ch)
    return "".join(out)
