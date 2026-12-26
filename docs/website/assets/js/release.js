/* Latest release metadata from GitHub, with a static fallback for blocked API access. */
(function () {
  'use strict';

  var API_URL =
    window.ZAPRET_ZEN_RELEASE_API ||
    'https://api.github.com/repos/peshk0v/Zapret-Zen/releases/latest';
  var RELEASES_URL = 'https://github.com/peshk0v/Zapret-Zen/releases';
  var REQUEST_TIMEOUT = 7000;
  var MONTHS = [
    'января',
    'февраля',
    'марта',
    'апреля',
    'мая',
    'июня',
    'июля',
    'августа',
    'сентября',
    'октября',
    'ноября',
    'декабря'
  ];

  var FALLBACK = {
    version: '2.9',
    tag: '2.9',
    date: '24 октября 2026',
    publishedAt: '2026-10-24T00:07:10Z',
    url: 'https://github.com/peshk0v/Zapret-Zen/releases/tag/2.9',
    builds: {
      installer: {
        file: 'install_zapretzen_2.9_universal.exe',
        bytes: 64510974,
        size: '64,5 МБ',
        url: 'https://github.com/peshk0v/Zapret-Zen/releases/download/2.9/install_zapretzen_2.9_universal.exe'
      },
      x64: {
        file: 'zapret_zen_2.9_portable_win_x64.zip',
        bytes: 48078545,
        size: '48,1 МБ',
        url: 'https://github.com/peshk0v/Zapret-Zen/releases/download/2.9/zapret_zen_2.9_portable_win_x64.zip'
      },
      arm64: {
        file: 'zapret_zen_2.9_portable_win_arm64.zip',
        bytes: 43572112,
        size: '43,6 МБ',
        url: 'https://github.com/peshk0v/Zapret-Zen/releases/download/2.9/zapret_zen_2.9_portable_win_arm64.zip'
      }
    }
  };

  var $$ = function (selector) {
    return Array.prototype.slice.call(document.querySelectorAll(selector));
  };

  function cloneBuilds(builds) {
    var copy = {};
    Object.keys(builds).forEach(function (key) {
      copy[key] = {
        file: builds[key].file,
        bytes: builds[key].bytes,
        size: builds[key].size,
        url: builds[key].url
      };
    });
    return copy;
  }

  function formatSize(bytes) {
    var value = Number(bytes);
    if (!isFinite(value) || value <= 0) return '';
    if (value >= 1000000) return (value / 1000000).toFixed(1).replace('.', ',') + ' МБ';
    if (value >= 1000) return Math.round(value / 1000) + ' КБ';
    return value + ' Б';
  }

  function formatDate(value) {
    var date = new Date(value);
    if (isNaN(date.getTime())) return '';
    return date.getUTCDate() + ' ' + MONTHS[date.getUTCMonth()] + ' ' + date.getUTCFullYear();
  }

  function classifyAsset(name) {
    if (/^install_zapretzen_.+_universal\.exe$/i.test(name)) return 'installer';
    if (/^zapret_zen_.+_portable_win_x64\.zip$/i.test(name)) return 'x64';
    if (/^zapret_zen_.+_portable_win_arm64\.zip$/i.test(name)) return 'arm64';
    return '';
  }

  function normalizeRelease(data) {
    if (!data || !Array.isArray(data.assets)) return null;

    var builds = {};
    data.assets.forEach(function (asset) {
      if (!asset || !asset.name) return;
      var key = classifyAsset(asset.name);
      if (!key || builds[key]) return;
      builds[key] = {
        file: asset.name,
        bytes: Number(asset.size) || 0,
        size: formatSize(asset.size),
        url: asset.browser_download_url || ''
      };
    });

    var version = String(data.tag_name || data.name || '').trim().replace(/^v/i, '');
    if (!version || !builds.installer || !builds.x64 || !builds.arm64) return null;

    return {
      version: version,
      tag: data.tag_name || version,
      date: formatDate(data.published_at) || FALLBACK.date,
      publishedAt: data.published_at || '',
      url: data.html_url || RELEASES_URL,
      builds: builds
    };
  }

  var current = {
    version: FALLBACK.version,
    tag: FALLBACK.tag,
    date: FALLBACK.date,
    publishedAt: FALLBACK.publishedAt,
    url: FALLBACK.url,
    builds: cloneBuilds(FALLBACK.builds)
  };
  var live = false;
  var listeners = [];

  function applyTemplate(text) {
    return String(text || '')
      .replace(/\{version\}/g, current.version)
      .replace(/\{date\}/g, current.date);
  }

  function applyDom() {
    $$('[data-release-version]').forEach(function (element) {
      element.textContent = current.version;
    });

    $$('[data-release-date]').forEach(function (element) {
      element.textContent = current.date;
    });

    $$('[data-release-file]').forEach(function (element) {
      var build = current.builds[element.getAttribute('data-release-file')];
      if (build) element.textContent = build.file;
    });

    $$('[data-release-size]').forEach(function (element) {
      var build = current.builds[element.getAttribute('data-release-size')];
      if (build) element.textContent = build.size;
    });

    $$('[data-release-title]').forEach(function (element) {
      element.textContent = applyTemplate(element.getAttribute('data-release-title'));
    });

    $$('[data-release-content]').forEach(function (element) {
      element.setAttribute('content', applyTemplate(element.getAttribute('data-release-content')));
    });
  }

  function notify() {
    listeners.slice().forEach(function (listener) {
      try {
        listener(current);
      } catch (error) {
        /* A page module must not break release loading. */
      }
    });
  }

  function useFallback() {
    document.documentElement.setAttribute('data-release-source', 'fallback');
  }

  function commit(release) {
    current = release;
    live = true;
    document.documentElement.setAttribute('data-release-source', 'github');
    applyDom();
    notify();
  }

  function load() {
    if (
      typeof window.fetch !== 'function' ||
      (window.location && window.location.protocol === 'file:')
    ) {
      useFallback();
      return;
    }

    var controller = null;
    var timer = 0;
    var options = {
      cache: 'no-store',
      headers: { Accept: 'application/vnd.github+json' }
    };

    if (typeof window.AbortController === 'function') {
      controller = new window.AbortController();
      options.signal = controller.signal;
      timer = window.setTimeout(function () {
        controller.abort();
      }, REQUEST_TIMEOUT);
    }

    window
      .fetch(API_URL, options)
      .then(function (response) {
        if (!response.ok) throw new Error('Release request failed');
        return response.json();
      })
      .then(function (data) {
        var release = normalizeRelease(data);
        if (!release) throw new Error('Release data is incomplete');
        commit(release);
      })
      .catch(function () {
        useFallback();
      })
      .then(function () {
        if (timer) window.clearTimeout(timer);
      });
  }

  function subscribe(listener) {
    if (typeof listener !== 'function') return function () {};
    listeners.push(listener);
    if (live) listener(current);
    return function () {
      var index = listeners.indexOf(listener);
      if (index !== -1) listeners.splice(index, 1);
    };
  }

  window.ZapretZenRelease = {
    get: function () {
      return current;
    },
    isLive: function () {
      return live;
    },
    subscribe: subscribe
  };

  document.documentElement.setAttribute('data-release-source', 'loading');
  applyDom();
  load();
})();
