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
    version: '3.1',
    tag: '3.1',
    date: '24 декабря 2026',
    publishedAt: '2026-12-24T18:45:41Z',
    url: 'https://github.com/peshk0v/Zapret-Zen/releases/tag/3.1',
    builds: {
      appimage: {
        file: 'Zapret-Zen-x86_64.AppImage',
        bytes: 75405816,
        size: '75,4 МБ',
        url: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/Zapret-Zen-x86_64.AppImage'
      },
      installer: {
        file: 'install_zapretzen_3.1_universal.exe',
        bytes: 56893079,
        size: '56,9 МБ',
        url: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/install_zapretzen_3.1_universal.exe'
      },
      x64: {
        file: 'zapret_zen_3.1_portable_win_x64.zip',
        bytes: 45150112,
        size: '45,2 МБ',
        url: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/zapret_zen_3.1_portable_win_x64.zip'
      },
      arm64: {
        file: 'zapret_zen_3.1_portable_win_arm64.zip',
        bytes: 39187699,
        size: '39,2 МБ',
        url: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/zapret_zen_3.1_portable_win_arm64.zip'
      },
      deb: {
        file: 'zapret-zen-v3.1-linux-x86_64.deb',
        bytes: 47849418,
        size: '47,8 МБ',
        url: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/zapret-zen-v3.1-linux-x86_64.deb'
      },
      rpm: {
        file: 'zapret-zen-v3.1-linux-x86_64.rpm',
        bytes: 64960095,
        size: '65,0 МБ',
        url: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/zapret-zen-v3.1-linux-x86_64.rpm'
      },
      tar: {
        file: 'zapret-zen-v3.1-linux-x86_64.tar.gz',
        bytes: 64824351,
        size: '64,8 МБ',
        url: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/zapret-zen-v3.1-linux-x86_64.tar.gz'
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
    if (/^Zapret-Zen-.+\.AppImage$/i.test(name)) return 'appimage';
    if (/^install_zapretzen_.+_universal\.exe$/i.test(name)) return 'installer';
    if (/^zapret_zen_.+_portable_win_x64\.zip$/i.test(name)) return 'x64';
    if (/^zapret_zen_.+_portable_win_arm64\.zip$/i.test(name)) return 'arm64';
    if (/^zapret-zen-v.+linux-x86_64\.deb$/i.test(name)) return 'deb';
    if (/^zapret-zen-v.+linux-x86_64\.rpm$/i.test(name)) return 'rpm';
    if (/^zapret-zen-v.+linux-x86_64\.tar\.gz$/i.test(name)) return 'tar';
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
    if (
      !version ||
      !builds.appimage ||
      !builds.installer ||
      !builds.x64 ||
      !builds.arm64 ||
      !builds.deb ||
      !builds.rpm ||
      !builds.tar
    ) {
      return null;
    }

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
