(function (root, factory) {
  const api = factory();
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  root.MiniLyricParser = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const TIMESTAMP_RE = /\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]/g;
  const META_RE = /^\[(ar|ti|al|au|by|offset|length):\s*(.*?)\s*\]$/i;

  /**
   * Parse LRC text into sorted lyric lines and metadata.
   * Supports [mm:ss.xx], [mm:ss.xxx], [mm:ss], multiple timestamps per line,
   * and metadata tags ([ar:], [ti:], [al:], [offset:ms]).
   * @param {string} lrcText
   * @returns {{ lines: Array<{time: number, text: string}>, metadata: {ar?: string, ti?: string, al?: string, offsetMs: number}, hasSynced: boolean }}
   */
  function parseLrc(lrcText) {
    const metadata = { offsetMs: 0 };
    const lines = [];

    if (typeof lrcText !== 'string' || !lrcText.trim()) {
      return { lines, metadata, hasSynced: false };
    }

    const rawLines = lrcText.split(/\r?\n/);

    for (const rawLine of rawLines) {
      const trimmed = rawLine.trim();
      if (!trimmed) continue;

      TIMESTAMP_RE.lastIndex = 0;
      const timestamps = [];
      let match;
      while ((match = TIMESTAMP_RE.exec(trimmed)) !== null) {
        const minutes = parseInt(match[1], 10);
        const seconds = parseInt(match[2], 10);
        let fraction = 0;
        if (match[3] !== undefined) {
          // Normalize 1-digit (.5 -> 0.5s), 2-digit (.50 -> 0.50s), 3-digit (.500 -> 0.500s)
          fraction = parseInt(match[3], 10) / Math.pow(10, match[3].length);
        }
        timestamps.push(minutes * 60 + seconds + fraction);
      }

      if (timestamps.length > 0) {
        const text = trimmed.replace(TIMESTAMP_RE, '').trim();
        for (const time of timestamps) {
          lines.push({ time, text });
        }
        continue;
      }

      const metaMatch = trimmed.match(META_RE);
      if (metaMatch) {
        const key = metaMatch[1].toLowerCase();
        const value = metaMatch[2];
        if (key === 'offset') {
          const parsedOffset = parseInt(value, 10);
          if (!Number.isNaN(parsedOffset)) {
            metadata.offsetMs = parsedOffset;
          }
        } else {
          metadata[key] = value;
        }
      }
    }

    lines.sort((a, b) => a.time - b.time);

    return {
      lines,
      metadata,
      hasSynced: lines.length > 0
    };
  }

  /**
   * Binary search for the index of the last lyric line with line.time <= effectiveTimeSeconds.
   * Returns -1 if lines is empty or effectiveTimeSeconds is before the first line.
   * @param {Array<{time: number, text: string}>} lines
   * @param {number} effectiveTimeSeconds
   * @returns {number}
   */
  function findActiveLineIndex(lines, effectiveTimeSeconds) {
    if (!Array.isArray(lines) || lines.length === 0 || !Number.isFinite(effectiveTimeSeconds)) {
      return -1;
    }

    if (effectiveTimeSeconds < lines[0].time) {
      return -1;
    }

    let low = 0;
    let high = lines.length - 1;
    let result = -1;

    while (low <= high) {
      const mid = (low + high) >>> 1;
      if (lines[mid].time <= effectiveTimeSeconds) {
        result = mid;
        low = mid + 1;
      } else {
        high = mid - 1;
      }
    }

    return result;
  }

  const EMOJI_RE = /[\u{1F1E6}-\u{1F1FF}\uFE0E\uFE0F\u200D\u20E3]|\p{Extended_Pictographic}/gu;
  const NOISE_BRACKETS_RE = /\s*[\(\[](?:official\s*(?:music\s*|musik\s*)?(?:video|audio|lyric\s*video|video\s*lirik|visualizer|hd|4k)|mv|m\/v|musik\s*video|video\s*lirik|lyrics?|lyric\s*video|lirik(?:\s*(?:lagu|video|terjemahan|indo(?:nesia)?|&|\+))*|terjemahan(?:\s*(?:indo(?:nesia)?|lirik))?|(?:eng|indo(?:nesia)?)\s*sub|sub\s*(?:eng|indo(?:nesia)?)|indo(?:nesia)?|audio|4k|hd|uhd|hq|visualizer|explicit|clean|live(?:\s+at\s+[^\)\]]+)?|remaster(?:ed)?(?:\s*\d{4})?|color\s*coded(?:\s*lyrics)?|(?:acoustic\s+)?cover(?:\s+(?:by|version)\s*[^\)\]]*)?|karaoke(?:\s*version)?|sped\s*up|slowed(?:\s*(?:\+|&|and)?\s*reverb)?|reverb|ost(?:\s+[^\)\]]+)?)[\)\]]/gi;
  const CHANNEL_NOISE_RE = /\s*-\s*topic$|\s*vevo$/i;
  const FEAT_PAREN_RE = /\s*[\(\[](?:feat\.?|ft\.?|featuring)\s+[^\)\]]+[\)\]]/gi;
  const FEAT_TRAILING_RE = /\s+(?:feat\.?|ft\.?|featuring)\s+.+$/i;

  function stripEmojis(str) {
    if (typeof str !== 'string') return '';
    return str
      .replace(EMOJI_RE, '')
      .replace(/\s{2,}/g, ' ')
      .trim();
  }

  function stripNoiseTags(str) {
    if (typeof str !== 'string') return '';
    return stripEmojis(str)
      .replace(NOISE_BRACKETS_RE, '')
      .replace(/\s{2,}/g, ' ')
      .trim();
  }

  function cleanChannelName(artist) {
    if (typeof artist !== 'string') return '';
    return stripEmojis(artist)
      .replace(CHANNEL_NOISE_RE, '')
      .replace(/\s+official$/i, '')
      .replace(/\s{2,}/g, ' ')
      .trim();
  }

  function stripFeaturing(str) {
    if (typeof str !== 'string') return '';
    return str
      .replace(FEAT_PAREN_RE, '')
      .replace(FEAT_TRAILING_RE, '')
      .replace(/\s{2,}/g, ' ')
      .trim();
  }

  /**
   * Clean YouTube/YouTube Music raw title and artist metadata for LRCLIB lookup.
   * Splits "Artist - Track" when appropriate and produces primary, fallback, and swapped queries.
   * @param {string} rawTitle
   * @param {string} rawArtist
   * @returns {{ title: string, artist: string, fallbackTitle: string, fallbackArtist: string, swapped: { title: string, artist: string } | null, combinedQuery: string }}
   */
  function sanitizeTrackInfo(rawTitle, rawArtist) {
    let title = stripNoiseTags(rawTitle || '');
    let artist = cleanChannelName(rawArtist || '');
    let swapped = null;

    // Check for "Artist - Track" (or "Track - Artist") separator in title
    const sepMatch = title.match(/^(.+?)\s+[-–—]\s+(.+)$/);
    if (sepMatch) {
      const left = sepMatch[1].trim();
      const right = sepMatch[2].trim();
      // Split if artist is missing, or if the left side differs from channel name
      // (typical on YouTube when channel is a label/uploader or matches artist).
      if (!artist || left.toLowerCase() === artist.toLowerCase() || !title.toLowerCase().includes(artist.toLowerCase())) {
        artist = cleanChannelName(left);
        title = stripNoiseTags(right);
        const swappedTitle = stripNoiseTags(left);
        const swappedArtist = cleanChannelName(right);
        if (swappedTitle && swappedArtist) {
          swapped = { title: swappedTitle, artist: swappedArtist };
        }
      }
    }

    const fallbackTitle = stripFeaturing(title);
    const fallbackArtist = stripFeaturing(artist);
    const combinedQuery = [artist, title].filter(Boolean).join(' ').trim();

    return {
      title,
      artist,
      fallbackTitle,
      fallbackArtist,
      swapped,
      combinedQuery
    };
  }

  return {
    parseLrc,
    findActiveLineIndex,
    sanitizeTrackInfo
  };
});
