(function () {
  'use strict';

  if (globalThis.__miniLyricInitialized) return;
  globalThis.__miniLyricInitialized = true;

  const isBrowserApi = typeof globalThis.browser !== 'undefined';
  const ext = isBrowserApi ? globalThis.browser : globalThis.chrome;
  const parser = globalThis.MiniLyricParser;
  const isYtMusic = location.hostname === 'music.youtube.com';

  const UI_PREFS_KEY = 'ml_ui_prefs';
  const DEFAULT_PREFS = {
    visible: true,
    minimized: false,
    left: null,
    top: 84,
    width: 340,
    height: 420,
    opacity: 0.88,
    fontSize: 15
  };

  const state = {
    prefs: { ...DEFAULT_PREFS },
    videoId: null,
    trackKey: null,
    rawTitle: '',
    rawArtist: '',
    cleanTitle: '',
    cleanArtist: '',
    fallbackTitle: '',
    fallbackArtist: '',
    lines: [],
    plainLyrics: '',
    hasSynced: false,
    lrcOffsetMs: 0,
    offsetSec: 0,
    activeIndex: -1,
    status: 'idle', // idle | loading | ready | not_found | error
    statusText: 'Waiting for media...',
    source: '',
    activePanel: null, // null | 'search' | 'load' | 'settings'
    manualScrollUntil: 0,
    isProgrammaticScroll: false,
    attachedVideo: null
  };

  let hostEl = null;
  let shadow = null;
  let els = {};
  let syncRafId = null;
  let programmaticScrollTimer = null;

  function sendBgMessage(type, payload = {}) {
    if (isBrowserApi) {
      return ext.runtime.sendMessage({ type, payload });
    }
    return new Promise((resolve, reject) => {
      try {
        ext.runtime.sendMessage({ type, payload }, (response) => {
          const lastErr = ext.runtime.lastError;
          if (lastErr) {
            reject(new Error(lastErr.message));
            return;
          }
          resolve(response);
        });
      } catch (err) {
        reject(err);
      }
    });
  }

  function getVideoElement() {
    return document.querySelector('video.html5-main-video') || document.querySelector('video');
  }

  function getVideoId() {
    const params = new URLSearchParams(location.search);
    const v = params.get('v');
    if (v) return v;
    const shortsMatch = location.pathname.match(/^\/shorts\/([^/?]+)/);
    return shortsMatch ? shortsMatch[1] : null;
  }

  function extractRawMetadata() {
    let rawTitle = '';
    let rawArtist = '';

    if (isYtMusic) {
      const titleEl = document.querySelector('ytmusic-player-bar .title.ytmusic-player-bar');
      const bylineArtistEl = document.querySelector('ytmusic-player-bar .byline.ytmusic-player-bar a');
      const bylineEl = document.querySelector('ytmusic-player-bar .byline.ytmusic-player-bar');
      rawTitle = titleEl ? titleEl.textContent.trim() : '';
      if (bylineArtistEl) {
        rawArtist = bylineArtistEl.textContent.trim();
      } else if (bylineEl) {
        rawArtist = bylineEl.textContent.split('•')[0].trim();
      }
    } else {
      const titleEl =
        document.querySelector('h1.ytd-watch-metadata yt-formatted-string') ||
        document.querySelector('#title h1 yt-formatted-string') ||
        document.querySelector('ytd-reel-video-renderer[is-active] h2');
      const artistEl =
        document.querySelector('#owner #channel-name a') ||
        document.querySelector('ytd-watch-metadata ytd-channel-name a');
      rawTitle = titleEl ? titleEl.textContent.trim() : '';
      rawArtist = artistEl ? artistEl.textContent.trim() : '';
    }

    const mediaMeta = navigator.mediaSession && navigator.mediaSession.metadata;
    if (!rawTitle && mediaMeta && mediaMeta.title) {
      rawTitle = mediaMeta.title;
    }
    if (!rawArtist && mediaMeta && mediaMeta.artist) {
      rawArtist = mediaMeta.artist;
    }
    if (!rawTitle && document.title) {
      rawTitle = document.title.replace(/\s*-\s*YouTube(?:\s+Music)?$/i, '').trim();
    }

    return { rawTitle, rawArtist };
  }

  function extractYtMusicDomLyrics() {
    if (!isYtMusic) return '';
    const selectors = [
      'ytmusic-tab-renderer[page-type="MUSIC_PAGE_TYPE_TRACK_LYRICS"] ytmusic-description-shelf-renderer yt-formatted-string.description',
      'ytmusic-description-shelf-renderer yt-formatted-string.description'
    ];
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (el && el.textContent && el.textContent.trim().length > 20) {
        return el.textContent.trim();
      }
    }
    return '';
  }

  async function loadPrefs() {
    const res = await ext.storage.local.get(UI_PREFS_KEY);
    if (res && res[UI_PREFS_KEY]) {
      state.prefs = { ...DEFAULT_PREFS, ...res[UI_PREFS_KEY] };
    }
  }

  function savePrefs() {
    ext.storage.local.set({ [UI_PREFS_KEY]: state.prefs }).catch(() => {});
  }

  function clampPrefsToViewport() {
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const width = Math.min(Math.max(260, state.prefs.width), Math.max(260, vw - 16));
    const height = Math.min(Math.max(180, state.prefs.height), Math.max(180, vh - 16));

    let left = state.prefs.left;
    if (left === null || !Number.isFinite(left)) {
      left = vw - width - 20;
    }
    left = Math.min(Math.max(8, left), Math.max(8, vw - width - 8));
    const top = Math.min(Math.max(8, state.prefs.top), Math.max(8, vh - 60));

    state.prefs.width = width;
    state.prefs.height = height;
    state.prefs.left = left;
    state.prefs.top = top;
  }

  function applyPrefsToDom() {
    if (!els.overlay) return;
    clampPrefsToViewport();
    const p = state.prefs;
    els.overlay.style.left = `${p.left}px`;
    els.overlay.style.top = `${p.top}px`;
    els.overlay.style.width = `${p.width}px`;
    els.overlay.style.height = `${p.height}px`;
    els.overlay.style.setProperty('--ml-opacity', String(p.opacity));
    els.overlay.style.setProperty('--ml-font-size', `${p.fontSize}px`);
    els.overlay.classList.toggle('hidden', !p.visible);
    els.overlay.classList.toggle('minimized', p.minimized);

    if (els.opacitySlider) els.opacitySlider.value = String(p.opacity);
    if (els.opacityVal) els.opacityVal.textContent = `${Math.round(p.opacity * 100)}%`;
    if (els.fontSlider) els.fontSlider.value = String(p.fontSize);
    if (els.fontVal) els.fontVal.textContent = `${p.fontSize}px`;
    if (els.minBtn) els.minBtn.textContent = p.minimized ? '▢' : '—';
  }

  async function createOverlay() {
    if (hostEl) return;

    hostEl = document.createElement('div');
    hostEl.id = 'minilyric-root';
    shadow = hostEl.attachShadow({ mode: 'open' });

    try {
      const cssUrl = ext.runtime.getURL('overlay.css');
      const resp = await fetch(cssUrl);
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
      }
      const styleEl = document.createElement('style');
      styleEl.textContent = await resp.text();
      shadow.appendChild(styleEl);
    } catch (_err) {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = ext.runtime.getURL('overlay.css');
      shadow.appendChild(link);
    }

    const wrapper = document.createElement('div');
    wrapper.innerHTML = `
      <div class="ml-overlay" part="overlay">
        <div class="ml-header" part="header">
          <div class="ml-track-meta">
            <div class="ml-track-title">MiniLyric</div>
            <div class="ml-track-artist">Waiting for playback...</div>
          </div>
          <div class="ml-header-actions">
            <button class="ml-icon-btn" data-action="search" title="Search Lyrics">🔍</button>
            <button class="ml-icon-btn" data-action="load" title="Load / Paste .lrc">📄</button>
            <button class="ml-icon-btn" data-action="settings" title="Settings">⚙</button>
            <button class="ml-icon-btn" data-action="minimize" title="Minimize">—</button>
            <button class="ml-icon-btn" data-action="close" title="Hide Overlay">✕</button>
          </div>
        </div>

        <div class="ml-panel" data-panel="search">
          <div class="ml-row">
            <input class="ml-input" data-ref="searchInput" type="text" placeholder="Artist - Track name..." />
            <button class="ml-btn ml-btn-primary" data-action="runSearch">Search</button>
          </div>
          <div class="ml-search-results" data-ref="searchResults"></div>
        </div>

        <div class="ml-panel" data-panel="load">
          <div class="ml-row">
            <input class="ml-input" data-ref="fileInput" type="file" accept=".lrc,.txt" />
          </div>
          <textarea class="ml-textarea" data-ref="lrcTextarea" placeholder="Paste .lrc or plain lyrics here..."></textarea>
          <div class="ml-row">
            <button class="ml-btn ml-btn-primary" data-action="applyLrc">Apply</button>
            <button class="ml-btn" data-action="clearOverride">Reset Track</button>
          </div>
        </div>

        <div class="ml-panel" data-panel="settings">
          <div class="ml-setting-row">
            <span>Opacity</span>
            <input type="range" min="0.35" max="1" step="0.02" data-ref="opacitySlider" />
            <span data-ref="opacityVal">88%</span>
          </div>
          <div class="ml-setting-row">
            <span>Font Size</span>
            <input type="range" min="12" max="26" step="1" data-ref="fontSlider" />
            <span data-ref="fontVal">15px</span>
          </div>
          <div class="ml-row">
            <button class="ml-btn" data-action="resetPos">Reset Position &amp; Size</button>
          </div>
        </div>

        <div class="ml-body" data-ref="body">
          <div class="ml-status-box">Waiting for media...</div>
        </div>

        <div class="ml-footer">
          <div class="ml-offset-controls">
            <button class="ml-offset-btn" data-offset="-0.5">-0.5</button>
            <button class="ml-offset-btn" data-offset="-0.1">-0.1</button>
            <span class="ml-offset-val" data-ref="offsetVal">0.0s</span>
            <button class="ml-offset-btn" data-offset="0.1">+0.1</button>
            <button class="ml-offset-btn" data-offset="0.5">+0.5</button>
            <button class="ml-offset-btn" data-action="resetOffset" title="Reset offset">0s</button>
          </div>
          <span class="ml-source-label" data-ref="sourceLabel">Idle</span>
        </div>

        <div class="ml-resize-handle" data-ref="resizeHandle" title="Resize"></div>
      </div>
    `;

    shadow.appendChild(wrapper.firstElementChild);
    (document.body || document.documentElement).appendChild(hostEl);

    const q = (sel) => shadow.querySelector(sel);
    els = {
      overlay: q('.ml-overlay'),
      header: q('.ml-header'),
      title: q('.ml-track-title'),
      artist: q('.ml-track-artist'),
      body: q('[data-ref="body"]'),
      searchInput: q('[data-ref="searchInput"]'),
      searchResults: q('[data-ref="searchResults"]'),
      fileInput: q('[data-ref="fileInput"]'),
      lrcTextarea: q('[data-ref="lrcTextarea"]'),
      opacitySlider: q('[data-ref="opacitySlider"]'),
      opacityVal: q('[data-ref="opacityVal"]'),
      fontSlider: q('[data-ref="fontSlider"]'),
      fontVal: q('[data-ref="fontVal"]'),
      offsetVal: q('[data-ref="offsetVal"]'),
      sourceLabel: q('[data-ref="sourceLabel"]'),
      resizeHandle: q('[data-ref="resizeHandle"]'),
      minBtn: q('[data-action="minimize"]')
    };

    bindUiEvents();
    applyPrefsToDom();
  }

  function togglePanel(panelName) {
    state.activePanel = state.activePanel === panelName ? null : panelName;
    if (els.overlay) {
      els.overlay.classList.toggle('ml-panel-open', Boolean(state.activePanel));
    }
    shadow.querySelectorAll('.ml-panel').forEach((panel) => {
      panel.classList.toggle('open', panel.dataset.panel === state.activePanel);
    });
    shadow.querySelectorAll('.ml-header-actions .ml-icon-btn').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.action === state.activePanel);
    });
    if (state.activePanel === 'search' && els.searchInput && !els.searchInput.value) {
      els.searchInput.value = state.combinedQuery || [state.cleanArtist, state.cleanTitle].filter(Boolean).join(' ');
    }
  }

  function updateOffsetDisplay() {
    if (!els.offsetVal) return;
    const sign = state.offsetSec > 0 ? '+' : '';
    els.offsetVal.textContent = `${sign}${state.offsetSec.toFixed(1)}s`;
  }

  function persistCurrentOffset() {
    if (!state.videoId) return;
    sendBgMessage('GET_TRACK_OVERRIDE', { videoId: state.videoId })
      .then((res) => {
        const existing = (res && res.override) || {};
        return sendBgMessage('SAVE_TRACK_OVERRIDE', {
          videoId: state.videoId,
          override: {
            ...existing,
            offsetSec: state.offsetSec
          }
        });
      })
      .catch(() => {});
  }

  function bindUiEvents() {
    // Header action buttons
    shadow.addEventListener('click', (e) => {
      const actionBtn = e.target.closest('[data-action]');
      if (actionBtn) {
        const action = actionBtn.dataset.action;
        if (action === 'search' || action === 'load' || action === 'settings') {
          togglePanel(action);
        } else if (action === 'minimize') {
          state.prefs.minimized = !state.prefs.minimized;
          applyPrefsToDom();
          savePrefs();
        } else if (action === 'close') {
          state.prefs.visible = false;
          applyPrefsToDom();
          savePrefs();
        } else if (action === 'runSearch') {
          runManualSearch();
        } else if (action === 'applyLrc') {
          applyManualLrcText(els.lrcTextarea.value, 'Custom LRC');
        } else if (action === 'clearOverride') {
          clearCurrentOverride();
        } else if (action === 'resetPos') {
          resetPositionAndSize();
        } else if (action === 'resetOffset') {
          state.offsetSec = 0;
          updateOffsetDisplay();
          persistCurrentOffset();
          syncLyricsTick(true);
        }
        return;
      }

      const offsetBtn = e.target.closest('[data-offset]');
      if (offsetBtn) {
        const delta = parseFloat(offsetBtn.dataset.offset);
        if (Number.isFinite(delta)) {
          state.offsetSec = Math.round((state.offsetSec + delta) * 10) / 10;
          updateOffsetDisplay();
          persistCurrentOffset();
          syncLyricsTick(true);
        }
        return;
      }

      const lineEl = e.target.closest('.ml-line[data-time]');
      if (lineEl) {
        const targetTime = parseFloat(lineEl.dataset.time);
        const video = getVideoElement();
        if (video && Number.isFinite(targetTime)) {
          video.currentTime = Math.max(0, targetTime - state.offsetSec - state.lrcOffsetMs / 1000);
        }
      }
    });

    // Search on Enter
    els.searchInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        runManualSearch();
      }
    });

    // File upload (.lrc / .txt)
    els.fileInput.addEventListener('change', (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        const text = typeof reader.result === 'string' ? reader.result : '';
        els.lrcTextarea.value = text;
        applyManualLrcText(text, `File: ${file.name}`);
      };
      reader.readAsText(file);
    });

    // Sliders
    els.opacitySlider.addEventListener('input', (e) => {
      state.prefs.opacity = parseFloat(e.target.value);
      applyPrefsToDom();
    });
    els.opacitySlider.addEventListener('change', savePrefs);

    els.fontSlider.addEventListener('input', (e) => {
      state.prefs.fontSize = parseInt(e.target.value, 10);
      applyPrefsToDom();
    });
    els.fontSlider.addEventListener('change', savePrefs);

    // Pause auto-scroll on manual user scroll
    const pauseAutoScroll = () => {
      if (!state.isProgrammaticScroll) {
        state.manualScrollUntil = Date.now() + 4500;
      }
    };
    els.body.addEventListener('wheel', pauseAutoScroll, { passive: true });
    els.body.addEventListener('touchstart', pauseAutoScroll, { passive: true });

    // Dragging
    els.header.addEventListener('mousedown', (e) => {
      if (e.target.closest('button')) return;
      e.preventDefault();
      const startX = e.clientX;
      const startY = e.clientY;
      const origLeft = state.prefs.left;
      const origTop = state.prefs.top;
      if (els.overlay) els.overlay.classList.add('ml-dragging');

      const onMove = (ev) => {
        state.prefs.left = origLeft + (ev.clientX - startX);
        state.prefs.top = origTop + (ev.clientY - startY);
        applyPrefsToDom();
      };
      const onUp = () => {
        if (els.overlay) els.overlay.classList.remove('ml-dragging');
        window.removeEventListener('mousemove', onMove);
        window.removeEventListener('mouseup', onUp);
        window.removeEventListener('blur', onUp);
        savePrefs();
      };
      window.addEventListener('mousemove', onMove);
      window.addEventListener('mouseup', onUp);
      window.addEventListener('blur', onUp);
    });

    // Resizing
    els.resizeHandle.addEventListener('mousedown', (e) => {
      e.preventDefault();
      const startX = e.clientX;
      const startY = e.clientY;
      const origW = state.prefs.width;
      const origH = state.prefs.height;
      if (els.overlay) els.overlay.classList.add('ml-dragging');

      const onMove = (ev) => {
        state.prefs.width = origW + (ev.clientX - startX);
        state.prefs.height = origH + (ev.clientY - startY);
        applyPrefsToDom();
      };
      const onUp = () => {
        if (els.overlay) els.overlay.classList.remove('ml-dragging');
        window.removeEventListener('mousemove', onMove);
        window.removeEventListener('mouseup', onUp);
        window.removeEventListener('blur', onUp);
        savePrefs();
      };
      window.addEventListener('mousemove', onMove);
      window.addEventListener('mouseup', onUp);
      window.addEventListener('blur', onUp);
    });

    window.addEventListener('resize', () => applyPrefsToDom());
  }

  function resetPositionAndSize() {
    state.prefs.width = DEFAULT_PREFS.width;
    state.prefs.height = DEFAULT_PREFS.height;
    state.prefs.top = DEFAULT_PREFS.top;
    state.prefs.left = null;
    state.prefs.minimized = false;
    state.prefs.visible = true;
    applyPrefsToDom();
    savePrefs();
  }

  async function runManualSearch() {
    const query = els.searchInput.value.trim();
    if (!query) return;

    els.searchResults.innerHTML = '<div style="font-size:11px;color:#94a3b8;">Searching LRCLIB...</div>';
    try {
      const resp = await sendBgMessage('SEARCH_LYRICS', { query });
      const results = (resp && resp.results) || [];
      if (results.length === 0) {
        els.searchResults.innerHTML = '<div style="font-size:11px;color:#94a3b8;">No results found.</div>';
        return;
      }

      els.searchResults.innerHTML = '';
      for (const item of results) {
        const btn = document.createElement('button');
        btn.className = 'ml-search-item';
        const totalSec = Math.max(0, Math.round(item.duration || 0));
        const durMin = Math.floor(totalSec / 60);
        const durSec = String(totalSec % 60).padStart(2, '0');
        btn.innerHTML = `
          <div class="ml-search-item-info">
            <div class="ml-search-item-title"></div>
            <div class="ml-search-item-sub"></div>
          </div>
          <span class="ml-badge ${item.hasSynced ? '' : 'plain'}">${item.hasSynced ? 'SYNC' : 'PLAIN'}</span>
        `;
        btn.querySelector('.ml-search-item-title').textContent = item.trackName || 'Unknown';
        btn.querySelector('.ml-search-item-sub').textContent = `${item.artistName || 'Unknown'} • ${durMin}:${durSec}`;

        btn.addEventListener('click', async () => {
          applyLyricsPayload({
            syncedLyrics: item.syncedLyrics,
            plainLyrics: item.plainLyrics,
            source: 'LRCLIB (Manual)'
          });
          if (state.videoId) {
            await sendBgMessage('SAVE_TRACK_OVERRIDE', {
              videoId: state.videoId,
              override: {
                lrcText: item.syncedLyrics || '',
                plainLyrics: item.plainLyrics || '',
                trackName: item.trackName,
                artistName: item.artistName,
                offsetSec: state.offsetSec,
                source: 'LRCLIB (Manual)'
              }
            }).catch(() => {});
          }
          togglePanel(null);
        });
        els.searchResults.appendChild(btn);
      }
    } catch (err) {
      els.searchResults.innerHTML = '';
      const errDiv = document.createElement('div');
      errDiv.style.fontSize = '11px';
      errDiv.style.color = '#fca5a5';
      errDiv.textContent = `Error: ${err && err.message ? err.message : String(err)}`;
      els.searchResults.appendChild(errDiv);
    }
  }

  async function applyManualLrcText(rawText, sourceLabel) {
    const trimmed = (rawText || '').trim();
    if (!trimmed) return;

    const parsed = parser.parseLrc(trimmed);
    const payload = parsed.hasSynced
      ? { syncedLyrics: trimmed, plainLyrics: '', source: sourceLabel }
      : { syncedLyrics: '', plainLyrics: trimmed, source: `${sourceLabel} (Plain)` };

    applyLyricsPayload(payload);

    if (state.videoId) {
      await sendBgMessage('SAVE_TRACK_OVERRIDE', {
        videoId: state.videoId,
        override: {
          lrcText: payload.syncedLyrics,
          plainLyrics: payload.plainLyrics,
          offsetSec: state.offsetSec,
          source: payload.source
        }
      }).catch(() => {});
    }
    togglePanel(null);
  }

  async function clearCurrentOverride() {
    if (!state.videoId) return;
    await sendBgMessage('CLEAR_TRACK_OVERRIDE', { videoId: state.videoId }).catch(() => {});
    state.offsetSec = 0;
    updateOffsetDisplay();
    togglePanel(null);
    loadLyricsForCurrentTrack(true);
  }

  function applyLyricsPayload({ syncedLyrics, plainLyrics, source }) {
    state.lines = [];
    state.plainLyrics = '';
    state.hasSynced = false;
    state.lrcOffsetMs = 0;
    state.activeIndex = -1;

    if (syncedLyrics && syncedLyrics.trim()) {
      const parsed = parser.parseLrc(syncedLyrics);
      if (parsed.hasSynced) {
        state.lines = parsed.lines;
        state.hasSynced = true;
        state.lrcOffsetMs = parsed.metadata.offsetMs || 0;
        state.status = 'ready';
        state.statusText = 'Synced';
        state.source = source || 'LRCLIB';
        renderLyricsBody();
        syncLyricsTick(true);
        return;
      }
    }

    if (plainLyrics && plainLyrics.trim()) {
      state.plainLyrics = plainLyrics.trim();
      state.hasSynced = false;
      state.status = 'ready';
      state.statusText = 'Plain';
      state.source = source || 'LRCLIB (Plain)';
      renderLyricsBody();
      return;
    }

    state.status = 'not_found';
    state.statusText = 'Lyrics not found';
    state.source = 'Not found';
    renderLyricsBody();
  }

  function renderLyricsBody() {
    if (!els.body) return;
    els.sourceLabel.textContent = state.source || state.statusText;

    if (state.status === 'loading') {
      els.body.innerHTML = `<div class="ml-status-box">Searching lyrics...</div>`;
      return;
    }

    if (state.status === 'not_found' || state.status === 'error') {
      els.body.innerHTML = '';
      const box = document.createElement('div');
      box.className = 'ml-status-box';
      const msgDiv = document.createElement('div');
      msgDiv.textContent = state.statusText;
      const searchBtn = document.createElement('button');
      searchBtn.className = 'ml-btn ml-btn-primary';
      searchBtn.dataset.action = 'search';
      searchBtn.textContent = 'Search Manually';
      box.appendChild(msgDiv);
      box.appendChild(searchBtn);
      els.body.appendChild(box);
      return;
    }

    if (state.hasSynced && state.lines.length > 0) {
      els.body.innerHTML = '';
      state.lines.forEach((line, idx) => {
        const div = document.createElement('div');
        div.className = 'ml-line';
        div.dataset.index = String(idx);
        div.dataset.time = String(line.time);
        if (line.text) {
          div.textContent = line.text;
        } else {
          div.classList.add('instrumental');
          div.textContent = '♪';
        }
        els.body.appendChild(div);
      });
      return;
    }

    if (state.plainLyrics) {
      const div = document.createElement('div');
      div.className = 'ml-plain';
      div.textContent = state.plainLyrics;
      els.body.innerHTML = '';
      els.body.appendChild(div);
      return;
    }

    els.body.innerHTML = `<div class="ml-status-box">Waiting for media...</div>`;
  }

  function syncLyricsTick(forceScroll = false) {
    if (!state.hasSynced || state.lines.length === 0 || !els.body) return;
    const video = getVideoElement();
    if (!video || !Number.isFinite(video.currentTime)) return;

    const effectiveTime = video.currentTime + state.offsetSec + state.lrcOffsetMs / 1000;
    const nextIdx = parser.findActiveLineIndex(state.lines, effectiveTime);

    if (nextIdx === state.activeIndex && !forceScroll) return;
    state.activeIndex = nextIdx;

    const children = els.body.children;
    for (let i = 0; i < children.length; i++) {
      const el = children[i];
      el.classList.toggle('active', i === nextIdx);
      el.classList.toggle('past', nextIdx >= 0 && i < nextIdx);
    }

    if (nextIdx >= 0 && children[nextIdx] && (forceScroll || Date.now() >= state.manualScrollUntil)) {
      const activeEl = children[nextIdx];
      const targetTop = Math.max(
        0,
        activeEl.offsetTop - els.body.clientHeight / 2 + activeEl.clientHeight / 2
      );
      state.isProgrammaticScroll = true;
      els.body.scrollTo({ top: targetTop, behavior: forceScroll ? 'auto' : 'smooth' });
      clearTimeout(programmaticScrollTimer);
      programmaticScrollTimer = setTimeout(() => {
        state.isProgrammaticScroll = false;
      }, 300);
    }
  }

  function attachVideoListeners() {
    const video = getVideoElement();
    if (!video || video === state.attachedVideo) return;
    state.attachedVideo = video;
    video.addEventListener('timeupdate', () => syncLyricsTick(false));
    video.addEventListener('seeked', () => syncLyricsTick(true));
  }

  async function loadLyricsForCurrentTrack(forceRefresh = false) {
    const requestTrackKey = state.trackKey;
    const videoId = getVideoId();
    const { rawTitle, rawArtist } = extractRawMetadata();
    const video = getVideoElement();
    const duration = video && Number.isFinite(video.duration) ? video.duration : 0;

    if (!videoId && !rawTitle) return;

    const cleaned = parser.sanitizeTrackInfo(rawTitle, rawArtist);
    state.videoId = videoId;
    state.rawTitle = rawTitle;
    state.rawArtist = rawArtist;
    state.cleanTitle = cleaned.title;
    state.cleanArtist = cleaned.artist;
    state.fallbackTitle = cleaned.fallbackTitle;
    state.fallbackArtist = cleaned.fallbackArtist;
    state.combinedQuery = cleaned.combinedQuery;

    if (els.title) els.title.textContent = cleaned.title || rawTitle || 'MiniLyric';
    if (els.artist) els.artist.textContent = cleaned.artist || rawArtist || (isYtMusic ? 'YouTube Music' : 'YouTube');
    if (els.searchInput) {
      els.searchInput.value = cleaned.combinedQuery || [cleaned.artist, cleaned.title].filter(Boolean).join(' ');
    }

    // Check per-videoId override first
    if (videoId) {
      try {
        const ovRes = await sendBgMessage('GET_TRACK_OVERRIDE', { videoId });
        const ov = ovRes && ovRes.override;
        if (ov) {
          state.offsetSec = Number.isFinite(ov.offsetSec) ? ov.offsetSec : 0;
          updateOffsetDisplay();
          if (ov.lrcText || ov.plainLyrics) {
            applyLyricsPayload({
              syncedLyrics: ov.lrcText || '',
              plainLyrics: ov.plainLyrics || '',
              source: ov.source || 'Saved Override'
            });
            return;
          }
        } else {
          state.offsetSec = 0;
          updateOffsetDisplay();
        }
      } catch (_err) {
        state.offsetSec = 0;
        updateOffsetDisplay();
      }
    }

    if (!cleaned.title) return;

    state.status = 'loading';
    state.statusText = 'Searching...';
    state.source = 'Searching...';
    renderLyricsBody();

    try {
      const resp = await sendBgMessage('FETCH_LYRICS', {
        videoId,
        title: cleaned.title,
        artist: cleaned.artist,
        fallbackTitle: cleaned.fallbackTitle,
        fallbackArtist: cleaned.fallbackArtist,
        swapped: cleaned.swapped,
        combinedQuery: cleaned.combinedQuery,
        duration,
        forceRefresh
      });

      // Ignore stale response if track changed while fetching
      if (state.trackKey !== requestTrackKey || getVideoId() !== videoId) return;

      if (resp && resp.ok && resp.found && resp.data) {
        const label = resp.data.hasSynced ? 'LRCLIB (Synced)' : 'LRCLIB (Plain)';
        applyLyricsPayload({
          syncedLyrics: resp.data.syncedLyrics,
          plainLyrics: resp.data.plainLyrics,
          source: resp.cached ? `${label} • Cached` : label
        });
        return;
      }

      // Fallback: built-in YouTube Music DOM lyrics
      const domLyrics = extractYtMusicDomLyrics();
      if (domLyrics) {
        applyLyricsPayload({
          syncedLyrics: '',
          plainLyrics: domLyrics,
          source: 'YouTube Music'
        });
        return;
      }

      state.lines = [];
      state.plainLyrics = '';
      state.hasSynced = false;
      state.status = 'not_found';
      state.statusText = 'Lyrics not found for this track.';
      state.source = 'Not found';
      renderLyricsBody();
    } catch (err) {
      if (state.trackKey !== requestTrackKey) return;
      state.status = 'error';
      state.statusText = `Lookup failed: ${err && err.message ? err.message : String(err)}`;
      state.source = 'Error';
      renderLyricsBody();
    }
  }

  function checkTrackChange() {
    attachVideoListeners();
    const videoId = getVideoId();
    const { rawTitle, rawArtist } = extractRawMetadata();
    const nextKey = `${videoId || ''}::${rawTitle}::${rawArtist}`;

    if (nextKey !== state.trackKey && (videoId || rawTitle)) {
      state.trackKey = nextKey;
      loadLyricsForCurrentTrack(false);
    }
  }

  function startSyncLoop() {
    if (syncRafId) return;
    const tick = () => {
      const video = getVideoElement();
      if (video && !video.paused && state.hasSynced) {
        syncLyricsTick(false);
      }
      syncRafId = requestAnimationFrame(tick);
    };
    syncRafId = requestAnimationFrame(tick);
  }

  // Popup message listener
  ext.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message || typeof message.type !== 'string') return;

    if (message.type === 'GET_STATUS') {
      sendResponse({
        ok: true,
        isYouTube: true,
        platform: isYtMusic ? 'YouTube Music' : 'YouTube',
        videoId: state.videoId,
        title: state.cleanTitle || state.rawTitle || '',
        artist: state.cleanArtist || state.rawArtist || '',
        statusText: state.statusText,
        source: state.source,
        visible: state.prefs.visible,
        minimized: state.prefs.minimized
      });
      return;
    }

    if (message.type === 'TOGGLE_OVERLAY') {
      state.prefs.visible = !state.prefs.visible;
      applyPrefsToDom();
      savePrefs();
      sendResponse({ ok: true, visible: state.prefs.visible });
      return;
    }

    if (message.type === 'RESET_POSITION') {
      resetPositionAndSize();
      sendResponse({ ok: true });
    }
  });

  async function init() {
    await loadPrefs();
    await createOverlay();
    checkTrackChange();
    startSyncLoop();

    window.addEventListener('yt-navigate-finish', () => setTimeout(checkTrackChange, 350));
    window.addEventListener('yt-page-data-updated', () => setTimeout(checkTrackChange, 350));
    window.addEventListener('popstate', () => setTimeout(checkTrackChange, 350));
    setInterval(checkTrackChange, 1200);
  }

  init().catch((err) => console.error('[MiniLyric] Init failed:', err));
})();
