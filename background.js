(function () {
  'use strict';

  const ext = globalThis.browser ?? globalThis.chrome;

  const LRCLIB_BASE = 'https://lrclib.net/api';
  const CACHE_STORAGE_KEY = 'ml_lyrics_cache_v2';
  const OVERRIDE_PREFIX = 'ml_override_';
  const MAX_CACHE_ENTRIES = 150;
  const FOUND_TTL_MS = 7 * 24 * 60 * 60 * 1000; // 7 days
  const NOT_FOUND_TTL_MS = 10 * 60 * 1000; // 10 minutes

  const inFlightRequests = new Map();

  function buildCacheKey(title, artist, duration) {
    const t = (title || '').trim().toLowerCase();
    const a = (artist || '').trim().toLowerCase();
    const d = Number.isFinite(duration) && duration > 0 ? Math.round(duration / 5) * 5 : 0;
    return `${a}::${t}::${d}`;
  }

  async function loadCache() {
    const res = await ext.storage.local.get(CACHE_STORAGE_KEY);
    return res[CACHE_STORAGE_KEY] && typeof res[CACHE_STORAGE_KEY] === 'object'
      ? res[CACHE_STORAGE_KEY]
      : {};
  }

  async function saveCache(cache) {
    const keys = Object.keys(cache);
    if (keys.length > MAX_CACHE_ENTRIES) {
      keys.sort((a, b) => (cache[a].lastAccessed || 0) - (cache[b].lastAccessed || 0));
      const excess = keys.length - MAX_CACHE_ENTRIES;
      for (let i = 0; i < excess; i++) {
        delete cache[keys[i]];
      }
    }
    await ext.storage.local.set({ [CACHE_STORAGE_KEY]: cache });
  }

  async function getCachedResult(key) {
    const cache = await loadCache();
    const entry = cache[key];
    if (!entry) return null;

    const ttl = entry.status === 'found' ? FOUND_TTL_MS : NOT_FOUND_TTL_MS;
    if (Date.now() - entry.cachedAt > ttl) {
      delete cache[key];
      await saveCache(cache);
      return null;
    }

    entry.lastAccessed = Date.now();
    await saveCache(cache);
    return entry;
  }

  async function setCachedResult(key, status, data) {
    const cache = await loadCache();
    const now = Date.now();
    cache[key] = {
      status,
      data,
      cachedAt: now,
      lastAccessed: now
    };
    await saveCache(cache);
  }

  const FETCH_TIMEOUT_MS = 12000;

  async function fetchJson(url) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
    try {
      const response = await fetch(url, {
        headers: {
          'Accept': 'application/json'
        },
        signal: controller.signal
      });
      if (response.status === 404) {
        return null;
      }
      if (!response.ok) {
        throw new Error(`LRCLIB HTTP ${response.status}`);
      }
      return await response.json();
    } catch (err) {
      if (err && err.name === 'AbortError') {
        throw new Error('LRCLIB request timed out');
      }
      throw err;
    } finally {
      clearTimeout(timer);
    }
  }

  function formatCandidate(item) {
    if (!item) return null;
    return {
      id: item.id,
      trackName: item.trackName || '',
      artistName: item.artistName || '',
      albumName: item.albumName || '',
      duration: typeof item.duration === 'number' ? item.duration : 0,
      syncedLyrics: item.syncedLyrics || '',
      plainLyrics: item.plainLyrics || '',
      hasSynced: Boolean(item.syncedLyrics && item.syncedLyrics.trim())
    };
  }

  function pickBestCandidate(candidates, targetDuration) {
    if (!Array.isArray(candidates) || candidates.length === 0) return null;

    const hasDuration = Number.isFinite(targetDuration) && targetDuration > 0;
    const scored = [];

    for (const raw of candidates) {
      if (!raw || raw.instrumental) continue;
      const hasSynced = Boolean(raw.syncedLyrics && raw.syncedLyrics.trim());
      const hasPlain = Boolean(raw.plainLyrics && raw.plainLyrics.trim());
      if (!hasSynced && !hasPlain) continue;

      const candDuration = typeof raw.duration === 'number' && raw.duration > 0 ? raw.duration : 0;
      const diff = hasDuration && candDuration > 0 ? Math.abs(candDuration - targetDuration) : 0;

      if (hasDuration && candDuration > 0 && diff > 15) {
        continue;
      }

      // Lower score is better
      let tier = 0;
      if (hasSynced) {
        tier = diff <= 5 ? 0 : 1;
      } else {
        tier = diff <= 5 ? 2 : 3;
      }

      scored.push({ raw, tier, diff });
    }

    if (scored.length === 0) return null;

    scored.sort((a, b) => {
      if (a.tier !== b.tier) return a.tier - b.tier;
      return a.diff - b.diff;
    });

    return formatCandidate(scored[0].raw);
  }

  async function tryGetExact(trackName, artistName, duration) {
    if (!trackName || !artistName) return null;
    const params = new URLSearchParams({
      track_name: trackName,
      artist_name: artistName
    });
    if (Number.isFinite(duration) && duration > 0) {
      params.set('duration', String(Math.round(duration)));
    }
    try {
      const exact = await fetchJson(`${LRCLIB_BASE}/get?${params.toString()}`);
      if (exact && (exact.syncedLyrics || exact.plainLyrics)) {
        return formatCandidate(exact);
      }
    } catch (err) {
      console.warn('[MiniLyric] /api/get failed, falling back to /api/search:', err.message);
    }
    return null;
  }

  async function lookupLrclib(payload) {
    const {
      title,
      artist,
      fallbackTitle,
      fallbackArtist,
      swapped,
      combinedQuery,
      duration
    } = payload;

    // 1. Try exact /api/get with (artist, title), then swapped (Track - Artist) if available
    const primaryExact = await tryGetExact(title, artist, duration);
    if (primaryExact) return primaryExact;

    if (swapped && swapped.title && swapped.artist) {
      const swappedExact = await tryGetExact(swapped.title, swapped.artist, duration);
      if (swappedExact) return swappedExact;
    }

    // 2. Fallback to /api/search with cleaned queries
    const queries = [];
    const seen = new Set();
    const addQuery = (q) => {
      const normalized = (q || '').trim();
      if (!normalized) return;
      const key = normalized.toLowerCase();
      if (!seen.has(key)) {
        seen.add(key);
        queries.push(normalized);
      }
    };

    addQuery([artist, title].filter(Boolean).join(' '));
    addQuery(combinedQuery);
    addQuery([fallbackArtist, fallbackTitle].filter(Boolean).join(' '));
    addQuery(fallbackTitle);

    for (const q of queries) {
      const params = new URLSearchParams({ q });
      const results = await fetchJson(`${LRCLIB_BASE}/search?${params.toString()}`);
      const best = pickBestCandidate(results, duration);
      if (best) return best;
    }

    return null;
  }

  async function handleFetchLyrics(payload) {
    const cacheKey = buildCacheKey(payload.title, payload.artist, payload.duration);

    if (!payload.forceRefresh) {
      const cached = await getCachedResult(cacheKey);
      if (cached) {
        return {
          ok: true,
          found: cached.status === 'found',
          cached: true,
          data: cached.data || null
        };
      }
    }

    if (inFlightRequests.has(cacheKey)) {
      return inFlightRequests.get(cacheKey);
    }

    const promise = (async () => {
      try {
        const result = await lookupLrclib(payload);
        if (result) {
          await setCachedResult(cacheKey, 'found', result);
          return { ok: true, found: true, cached: false, data: result };
        }
        await setCachedResult(cacheKey, 'not_found', null);
        return { ok: true, found: false, cached: false, data: null };
      } finally {
        inFlightRequests.delete(cacheKey);
      }
    })();

    inFlightRequests.set(cacheKey, promise);
    return promise;
  }

  async function handleSearchLyrics(payload) {
    const q = (payload.query || [payload.artistName, payload.trackName].filter(Boolean).join(' ')).trim();
    if (!q) {
      return { ok: true, results: [] };
    }
    const params = new URLSearchParams({ q });
    const rawResults = await fetchJson(`${LRCLIB_BASE}/search?${params.toString()}`);
    const results = Array.isArray(rawResults)
      ? rawResults
          .filter((item) => item && !item.instrumental && (item.syncedLyrics || item.plainLyrics))
          .slice(0, 20)
          .map(formatCandidate)
      : [];
    return { ok: true, results };
  }

  async function handleSaveTrackOverride(payload) {
    if (!payload.videoId) {
      return { ok: false, error: 'Missing videoId' };
    }
    const key = `${OVERRIDE_PREFIX}${payload.videoId}`;
    await ext.storage.local.set({
      [key]: {
        ...payload.override,
        updatedAt: Date.now()
      }
    });
    return { ok: true };
  }

  async function handleGetTrackOverride(payload) {
    if (!payload.videoId) {
      return { ok: true, override: null };
    }
    const key = `${OVERRIDE_PREFIX}${payload.videoId}`;
    const res = await ext.storage.local.get(key);
    return { ok: true, override: res[key] || null };
  }

  async function handleClearTrackOverride(payload) {
    if (!payload.videoId) {
      return { ok: false, error: 'Missing videoId' };
    }
    const key = `${OVERRIDE_PREFIX}${payload.videoId}`;
    await ext.storage.local.remove(key);
    return { ok: true };
  }

  async function routeMessage(message) {
    if (!message || typeof message.type !== 'string') {
      return { ok: false, error: 'Invalid message' };
    }

    switch (message.type) {
      case 'FETCH_LYRICS':
        return handleFetchLyrics(message.payload || {});
      case 'SEARCH_LYRICS':
        return handleSearchLyrics(message.payload || {});
      case 'SAVE_TRACK_OVERRIDE':
        return handleSaveTrackOverride(message.payload || {});
      case 'GET_TRACK_OVERRIDE':
        return handleGetTrackOverride(message.payload || {});
      case 'CLEAR_TRACK_OVERRIDE':
        return handleClearTrackOverride(message.payload || {});
      default:
        return { ok: false, error: `Unknown message type: ${message.type}` };
    }
  }

  ext.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    routeMessage(message)
      .then((res) => sendResponse(res))
      .catch((err) => {
        console.error('[MiniLyric] Background error:', err);
        sendResponse({ ok: false, error: err && err.message ? err.message : String(err) });
      });
    return true;
  });
})();
