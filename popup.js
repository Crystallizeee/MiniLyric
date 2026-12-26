(function () {
  'use strict';

  const isBrowserApi = typeof globalThis.browser !== 'undefined';
  const ext = isBrowserApi ? globalThis.browser : globalThis.chrome;

  const platformBadge = document.getElementById('platformBadge');
  const trackTitle = document.getElementById('trackTitle');
  const trackArtist = document.getElementById('trackArtist');
  const lyricsSource = document.getElementById('lyricsSource');
  const toggleBtn = document.getElementById('toggleBtn');
  const resetBtn = document.getElementById('resetBtn');

  let activeTabId = null;

  function queryActiveTab() {
    if (isBrowserApi) {
      return ext.tabs.query({ active: true, currentWindow: true }).then((tabs) => (tabs && tabs[0] ? tabs[0] : null));
    }
    return new Promise((resolve) => {
      ext.tabs.query({ active: true, currentWindow: true }, (tabs) => {
        resolve(tabs && tabs[0] ? tabs[0] : null);
      });
    });
  }

  function sendTabMessage(tabId, message) {
    if (isBrowserApi) {
      return ext.tabs.sendMessage(tabId, message);
    }
    return new Promise((resolve, reject) => {
      ext.tabs.sendMessage(tabId, message, (response) => {
        const lastErr = ext.runtime.lastError;
        if (lastErr) {
          reject(new Error(lastErr.message));
          return;
        }
        resolve(response);
      });
    });
  }

  function updateToggleLabel(visible) {
    toggleBtn.textContent = visible ? 'Hide Overlay' : 'Show Overlay';
  }

  async function init() {
    const tab = await queryActiveTab();
    if (!tab || !tab.id) return;

    const url = tab.url || '';
    const isSupported =
      url.startsWith('https://www.youtube.com/') ||
      url.startsWith('https://music.youtube.com/');

    if (!isSupported) {
      platformBadge.textContent = 'Not YouTube';
      platformBadge.classList.add('inactive');
      return;
    }

    activeTabId = tab.id;

    try {
      const status = await sendTabMessage(activeTabId, { type: 'GET_STATUS' });
      if (!status || !status.ok) return;

      platformBadge.textContent = status.platform || 'YouTube';
      platformBadge.classList.remove('inactive');

      trackTitle.textContent = status.title || 'No track detected';
      trackArtist.textContent = status.artist || status.platform || 'YouTube';
      lyricsSource.textContent = status.source || status.statusText || 'Idle';

      toggleBtn.disabled = false;
      resetBtn.disabled = false;
      updateToggleLabel(Boolean(status.visible));
    } catch (_err) {
      platformBadge.textContent = 'Reload Tab';
      platformBadge.classList.add('inactive');
      trackTitle.textContent = 'Content script not ready';
      trackArtist.textContent = 'Refresh the YouTube tab to attach MiniLyric';
    }
  }

  toggleBtn.addEventListener('click', async () => {
    if (!activeTabId) return;
    try {
      const res = await sendTabMessage(activeTabId, { type: 'TOGGLE_OVERLAY' });
      if (res && res.ok) {
        updateToggleLabel(Boolean(res.visible));
      }
    } catch (_err) {}
  });

  resetBtn.addEventListener('click', async () => {
    if (!activeTabId) return;
    try {
      await sendTabMessage(activeTabId, { type: 'RESET_POSITION' });
      updateToggleLabel(true);
    } catch (_err) {}
  });

  init();
})();
