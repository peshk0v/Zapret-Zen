/* Download mirrors: availability check, recommendation, countdown and direct links. */
(function () {
  'use strict';

  var RELEASE = {
    version: '3.1',
    builds: {
      appimage: {
        file: 'Zapret-Zen-x86_64.AppImage',
        label: 'Linux · AppImage x86_64',
        size: '75,4 МБ',
        arch: 'x86_64',
        githubUrl: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/Zapret-Zen-x86_64.AppImage'
      },
      installer: {
        file: 'install_zapretzen_3.1_universal.exe',
        label: 'Windows · универсальный установщик',
        size: '56,9 МБ',
        arch: 'x64 и ARM64',
        githubUrl: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/install_zapretzen_3.1_universal.exe'
      },
      x64: {
        file: 'zapret_zen_3.1_portable_win_x64.zip',
        label: 'Portable · Windows x64',
        size: '45,2 МБ',
        arch: 'x64',
        githubUrl: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/zapret_zen_3.1_portable_win_x64.zip'
      },
      arm64: {
        file: 'zapret_zen_3.1_portable_win_arm64.zip',
        label: 'Portable · Windows ARM64',
        size: '39,2 МБ',
        arch: 'ARM64',
        githubUrl: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/zapret_zen_3.1_portable_win_arm64.zip'
      },
      deb: {
        file: 'zapret-zen-v3.1-linux-x86_64.deb',
        label: 'Linux · .deb (Debian / Ubuntu)',
        size: '47,8 МБ',
        arch: 'x86_64',
        githubUrl: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/zapret-zen-v3.1-linux-x86_64.deb'
      },
      rpm: {
        file: 'zapret-zen-v3.1-linux-x86_64.rpm',
        label: 'Linux · .rpm (Fedora / RHEL)',
        size: '65,0 МБ',
        arch: 'x86_64',
        githubUrl: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/zapret-zen-v3.1-linux-x86_64.rpm'
      },
      tar: {
        file: 'zapret-zen-v3.1-linux-x86_64.tar.gz',
        label: 'Linux · portable tar.gz',
        size: '64,8 МБ',
        arch: 'x86_64',
        githubUrl: 'https://github.com/peshk0v/Zapret-Zen/releases/download/3.1/zapret-zen-v3.1-linux-x86_64.tar.gz'
      }
    }
  };

  var MIRRORS = [
    {
      key: 'github',
      name: 'GitHub Releases',
      shortName: 'GitHub',
      host: 'github.com',
      icon: 'github',
      url: function (build) {
        return (
          build.githubUrl ||
          'https://github.com/peshk0v/Zapret-Zen/releases/download/' + RELEASE.version + '/' + build.file
        );
      }
    },
    {
      key: 'sourceforge',
      name: 'SourceForge',
      shortName: 'SourceForge',
      host: 'sourceforge.net',
      icon: 'sourceforge',
      url: function (build) {
        return 'https://sourceforge.net/projects/zapret-zen/files/' + RELEASE.version + '/' + build.file + '/download';
      }
    },
    {
      key: 'codeberg',
      name: 'Codeberg',
      shortName: 'Codeberg',
      host: 'codeberg.org',
      icon: 'codeberg',
      url: function (build) {
        return 'https://codeberg.org/peshk0v/Zapret-Zen/releases/download/' + RELEASE.version + '/' + build.file;
      }
    }
  ];

  var CHECK_TIMEOUT = 4000;
  var COUNTDOWN_SECONDS = 5;

  var icons = {
    close:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true" focusable="false"><path d="m6 6 12 12M18 6 6 18"/></svg>',
    file:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M14 3H7a1.8 1.8 0 0 0-1.8 1.8v14.4A1.8 1.8 0 0 0 7 21h10a1.8 1.8 0 0 0 1.8-1.8V8L14 3Z"/><path d="M14 3v5h4.8M9 13h6m-6 4h4"/></svg>',
    arrow:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M7 17 17 7M7 7h10v10"/></svg>',
    github:
      '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" focusable="false"><path d="M12 .9a11.1 11.1 0 0 0-3.51 21.63c.55.1.76-.24.76-.54v-2.1c-3.1.67-3.76-1.32-3.76-1.32-.5-1.27-1.23-1.6-1.23-1.6-1.01-.69.08-.68.08-.68 1.12.08 1.71 1.15 1.71 1.15 1 1.7 2.62 1.21 3.26.92.1-.72.39-1.21.71-1.49-2.47-.28-5.07-1.23-5.07-5.5 0-1.22.44-2.21 1.15-2.99-.12-.28-.5-1.42.11-2.95 0 0 .94-.3 3.05 1.14a10.6 10.6 0 0 1 5.55 0c2.12-1.44 3.05-1.14 3.05-1.14.61 1.53.23 2.67.12 2.95.71.78 1.14 1.77 1.14 2.99 0 4.28-2.6 5.22-5.08 5.5.4.35.76 1.02.76 2.06v3.05c0 .3.2.65.77.54A11.1 11.1 0 0 0 12 .9Z"/></svg>',
    sourceforge:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M3.5 6.5h7v4.8h4.8v4.8h4.2"/><path d="M3.5 15.5h3.2m-3.2-4.8h2.6"/><circle cx="18.6" cy="16.1" r="2.1"/></svg>',
    codeberg:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M3.5 19.2 12 4.5l8.5 14.7H3.5Z"/><path d="m8.1 19.2 3.9-6.7 3.9 6.7"/></svg>',
    alert:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M12 3.5 2.9 19.5h18.2L12 3.5Z"/><path d="M12 9.2v4.4m0 2.8h.01"/></svg>'
  };

  var $ = function (selector, scope) {
    return (scope || document).querySelector(selector);
  };
  var $$ = function (selector, scope) {
    return Array.prototype.slice.call((scope || document).querySelectorAll(selector));
  };

  var modal = null;
  var triggers = $$('[data-download-build]');

  var state = {
    open: false,
    token: 0,
    build: 'appimage',
    best: null,
    checking: false,
    downloaded: false,
    countdownTimer: null,
    deadline: 0,
    lastFocus: null
  };

  function getBuild(key) {
    return RELEASE.builds[key] || RELEASE.builds.appimage || RELEASE.builds.installer;
  }

  function getUrl(key, build) {
    var mirror = MIRRORS.filter(function (item) {
      return item.key === key;
    })[0];
    return mirror ? mirror.url(build) : '';
  }

  function updateTriggerLinks() {
    triggers.forEach(function (trigger) {
      var key = trigger.getAttribute('data-download-build');
      var build = getBuild(key);
      trigger.setAttribute('href', getUrl('github', build));
      trigger.setAttribute('data-download-file', build.file);
    });
  }

  function updateModalReleaseMeta() {
    if (!modal) return;

    var kicker = $('[data-modal-release]', modal);
    if (kicker) kicker.textContent = RELEASE.version;

    if (!state.open) return;

    var build = getBuild(state.build);
    var file = $('[data-file-name]', modal);
    var label = $('[data-build-label]', modal);
    var size = $('[data-file-size]', modal);
    if (file) file.textContent = build.file;
    if (label) label.textContent = build.label;
    if (size) size.textContent = build.size;

    $$('.mirror', modal).forEach(function (row) {
      var key = row.getAttribute('data-mirror');
      row.setAttribute('href', getUrl(key, build));
    });
  }

  function applyReleaseInfo(info) {
    if (!info || !info.builds) return;

    if (info.version) RELEASE.version = info.version;

    Object.keys(RELEASE.builds).forEach(function (key) {
      var build = RELEASE.builds[key];
      var remote = info.builds[key];
      if (!remote) return;
      if (remote.file) build.file = remote.file;
      if (remote.size) build.size = remote.size;
      if (remote.url) build.githubUrl = remote.url;
    });

    updateTriggerLinks();
    updateModalReleaseMeta();
  }

  function buildMirrorRow(mirror) {
    return (
      '<a class="mirror" data-mirror="' + mirror.key + '" href="#" rel="noopener">' +
      '<span class="mirror__icon">' + icons[mirror.icon] + '</span>' +
      '<span class="mirror__content">' +
      '<span class="mirror__top">' +
      '<span class="mirror__name">' + mirror.name + '</span>' +
      '<span class="mirror__badge" data-best hidden>Рекомендуется</span>' +
      '</span>' +
      '<span class="mirror__state"><span class="spinner" aria-hidden="true"></span><span data-state-text>Проверка отклика</span></span>' +
      '</span>' +
      '<span class="mirror__latency" data-latency>—</span>' +
      '<span class="mirror__arrow">' + icons.arrow + '</span>' +
      '</a>'
    );
  }

  function createModal() {
    if (modal) return modal;

    var wrapper = document.createElement('div');
    wrapper.className = 'modal';
    wrapper.setAttribute('data-mirror-modal', '');
    wrapper.setAttribute('aria-hidden', 'true');
    wrapper.innerHTML =
      '<div class="modal__backdrop" data-modal-close></div>' +
      '<div class="modal__panel" role="dialog" aria-modal="true" aria-labelledby="mirror-title" aria-describedby="mirror-desc" tabindex="-1">' +
      '<header class="modal__head">' +
      '<div>' +
      '<p class="modal__kicker">Загрузка · Zapret Zen <span data-modal-release>' + RELEASE.version + '</span></p>' +
      '<h2 id="mirror-title">Выберите зеркало</h2>' +
      '<p id="mirror-desc">Проверим отклик и предложим самый быстрый доступный вариант.</p>' +
      '</div>' +
      '<button class="icon-btn modal__close" type="button" data-modal-close aria-label="Закрыть окно">' + icons.close + '</button>' +
      '</header>' +
      '<div class="download-file">' +
      '<span class="download-file__icon">' + icons.file + '</span>' +
      '<span class="download-file__text">' +
      '<span class="download-file__name" data-file-name></span>' +
      '<span class="download-file__meta"><span data-build-label></span><span class="dot-sep" aria-hidden="true"></span><span data-file-size></span></span>' +
      '</span>' +
      '</div>' +
      '<div class="mirror-list" role="list">' + MIRRORS.map(buildMirrorRow).join('') + '</div>' +
      '<p class="modal__status" data-mirror-status role="status" aria-live="polite">Проверяем отклик зеркал…</p>' +
      '<div class="countdown" data-countdown hidden>' +
      '<p class="countdown__text">Автоматическая загрузка через <strong data-countdown-value>' + COUNTDOWN_SECONDS + '</strong> <span data-countdown-unit>секунд</span></p>' +
      '<div class="countdown__track"><span class="countdown__bar" data-countdown-bar></span></div>' +
      '</div>' +
      '<div class="mirror-error" data-mirror-error hidden>' +
      '<span class="mirror-error__icon">' + icons.alert + '</span>' +
      '<div><strong>Зеркала не ответили</strong><p>Проверьте подключение к сети и повторите проверку. Прямые ссылки на зеркала остаются доступны.</p></div>' +
      '<button class="btn btn--secondary btn--sm" type="button" data-retry>Повторить</button>' +
      '</div>' +
      '<p class="modal__note">Время отклика измеряется по загрузке favicon домена. Это оценка доступности, а не скорость скачивания файла.</p>' +
      '<footer class="modal__foot">' +
      '<span>Файлы размещены на официальных площадках проекта</span>' +
      '<a class="text-link" href="https://github.com/peshk0v/Zapret-Zen/releases" target="_blank" rel="noopener noreferrer">Все релизы' + icons.arrow + '</a>' +
      '</footer>' +
      '</div>';

    document.body.appendChild(wrapper);
    modal = wrapper;

    wrapper.addEventListener('click', function (event) {
      var closeButton = event.target.closest('[data-modal-close]');
      if (closeButton) {
        closeModal();
        return;
      }

      var retry = event.target.closest('[data-retry]');
      if (retry) {
        startChecks();
        return;
      }

      var link = event.target.closest('[data-mirror]');
      if (link) {
        event.preventDefault();
        if (state.downloaded) return;
        triggerDownload(link.getAttribute('data-mirror'), false);
      }
    });

    document.addEventListener('keydown', function (event) {
      if (!state.open) return;

      if (event.key === 'Escape') {
        event.preventDefault();
        closeModal();
        return;
      }

      if (event.key !== 'Tab') return;

      var panel = $('.modal__panel', wrapper);
      var focusable = $$('a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])', panel).filter(function (element) {
        return element.getClientRects().length > 0 && !element.hidden;
      });
      if (!focusable.length) return;

      var first = focusable[0];
      var last = focusable[focusable.length - 1];
      if (event.shiftKey && (document.activeElement === first || document.activeElement === panel)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    });

    return wrapper;
  }

  function setBackgroundInert(value) {
    $$('.skip-link, .site-header, main, .site-footer').forEach(function (element) {
      if (value) {
        element.setAttribute('inert', '');
      } else {
        element.removeAttribute('inert');
      }
    });
  }

  function openModal(buildKey) {
    if (state.open) return;

    createModal();
    state.open = true;
    state.downloaded = false;
    state.checking = false;
    state.best = null;
    state.build = RELEASE.builds[buildKey] ? buildKey : 'appimage';
    state.lastFocus = document.activeElement;
    state.token += 1;

    var build = getBuild(state.build);
    var file = $('[data-file-name]', modal);
    var label = $('[data-build-label]', modal);
    var size = $('[data-file-size]', modal);
    if (file) file.textContent = build.file;
    if (label) label.textContent = build.label;
    if (size) size.textContent = build.size;

    $$('.mirror', modal).forEach(function (row) {
      var key = row.getAttribute('data-mirror');
      row.setAttribute('href', getUrl(key, build));
      row.classList.remove('is-best', 'is-offline', 'is-done');
      row.removeAttribute('aria-disabled');
      var badge = $('[data-best]', row);
      if (badge) badge.hidden = true;
      var latency = $('[data-latency]', row);
      if (latency) latency.textContent = '—';
      setMirrorState(row, 'Проверка отклика', 'checking');
    });

    var summary = $('[data-mirror-status]', modal);
    if (summary) summary.textContent = 'Проверяем отклик зеркал…';
    var error = $('[data-mirror-error]', modal);
    if (error) error.hidden = true;
    var countdown = $('[data-countdown]', modal);
    if (countdown) {
      countdown.hidden = true;
      var bar = $('[data-countdown-bar]', modal);
      if (bar) bar.classList.remove('is-running');
    }

    modal.setAttribute('aria-hidden', 'false');
    modal.inert = false;
    document.body.classList.add('has-modal');
    setBackgroundInert(true);
    window.requestAnimationFrame(function () {
      modal.classList.add('is-open');
      var panel = $('.modal__panel', modal);
      if (panel) panel.focus({ preventScroll: true });
    });

    startChecks();
  }

  function closeModal() {
    if (!state.open || !modal) return;

    state.open = false;
    state.token += 1;
    clearCountdown();
    state.checking = false;

    modal.classList.remove('is-open');
    modal.setAttribute('aria-hidden', 'true');
    modal.inert = true;
    document.body.classList.remove('has-modal');
    setBackgroundInert(false);

    if (state.lastFocus && typeof state.lastFocus.focus === 'function') {
      state.lastFocus.focus({ preventScroll: true });
    }
  }

  var COMMANDS = {
    one: {
      title: 'Одна команда',
      description: 'Устанавливает Zapret Zen в Linux одной командой: скрипт определит дистрибутив и поставит подходящий пакет, helper и polkit-политику.',
      command: 'curl -fsSL https://github.com/peshk0v/Zapret-Zen/releases/latest/download/install.sh | bash',
      alt: 'Удаление: та же команда с <code>bash -s -- --uninstall</code>.',
      aurUrl: ''
    },
    aur: {
      title: 'Arch Linux · AUR',
      description: 'Установка пакета zapret-zen-bin из AUR через yay. Для paru используйте команду ниже.',
      command: 'yay -S zapret-zen-bin',
      alt: 'Для paru: <code>paru -S zapret-zen-bin</code>',
      aurUrl: 'https://aur.archlinux.org/packages/zapret-zen-bin'
    }
  };

  var commandModal = null;
  var commandState = { open: false, lastFocus: null, kind: '' };

  function createCommandModal() {
    if (commandModal) return commandModal;

    var wrapper = document.createElement('div');
    wrapper.className = 'modal command-modal';
    wrapper.setAttribute('data-command-modal', '');
    wrapper.setAttribute('aria-hidden', 'true');
    wrapper.innerHTML =
      '<div class="modal__backdrop" data-command-close></div>' +
      '<div class="modal__panel command-modal__panel" role="dialog" aria-modal="true" aria-labelledby="command-title" aria-describedby="command-desc" tabindex="-1">' +
      '<header class="modal__head">' +
      '<div>' +
      '<p class="modal__kicker">Установка Linux · Zapret Zen</p>' +
      '<h2 id="command-title" data-command-title></h2>' +
      '<p id="command-desc" data-command-desc></p>' +
      '</div>' +
      '<button class="icon-btn modal__close" type="button" data-command-close aria-label="Закрыть окно">' + icons.close + '</button>' +
      '</header>' +
      '<div class="command-popup">' +
      '<div class="command-popup__row">' +
      '<code data-command-text></code>' +
      '<button class="copy-btn" type="button" data-command-copy aria-label="Скопировать команду"><span data-command-copy-label>Скопировать</span></button>' +
      '</div>' +
      '<p class="command-popup__alt" data-command-alt hidden></p>' +
      '</div>' +
      '<div class="command-popup__actions" data-command-actions hidden>' +
      '<a class="btn btn--secondary btn--sm" data-command-aur-link href="https://aur.archlinux.org/packages/zapret-zen-bin" target="_blank" rel="noopener noreferrer">Страница AUR' + icons.arrow + '</a>' +
      '</div>' +
      '<footer class="modal__foot"><span>Команда выполняется в терминале</span><span>Esc — закрыть</span></footer>' +
      '</div>';

    document.body.appendChild(wrapper);
    commandModal = wrapper;
    wrapper.inert = true;

    wrapper.addEventListener('click', function (event) {
      if (event.target.closest('[data-command-close]')) {
        closeCommandModal();
        return;
      }
      var copyButton = event.target.closest('[data-command-copy]');
      if (!copyButton) return;
      var code = $('[data-command-text]', commandModal);
      if (!code) return;
      var label = $('[data-command-copy-label]', copyButton) || copyButton;
      copyText(code.textContent.trim())
        .then(function () {
          copyButton.classList.add('is-copied');
          label.textContent = 'Скопировано';
          window.setTimeout(function () {
            copyButton.classList.remove('is-copied');
            label.textContent = 'Скопировать';
          }, 1800);
        })
        .catch(function () {
          label.textContent = 'Не удалось скопировать';
          window.setTimeout(function () {
            label.textContent = 'Скопировать';
          }, 1800);
        });
    });

    document.addEventListener('keydown', function (event) {
      if (!commandState.open) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        closeCommandModal();
        return;
      }
      if (event.key !== 'Tab') return;
      var panel = $('.modal__panel', commandModal);
      var focusable = $$('a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])', panel).filter(function (element) {
        return element.getClientRects().length > 0 && !element.hidden && !element.closest('[hidden]');
      });
      if (!focusable.length) return;
      var first = focusable[0];
      var last = focusable[focusable.length - 1];
      if (event.shiftKey && (document.activeElement === first || document.activeElement === panel)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    });

    return wrapper;
  }

  function openCommandModal(kind, source) {
    var data = COMMANDS[kind];
    if (!data) return;
    createCommandModal();
    commandState.open = true;
    commandState.kind = kind;
    commandState.lastFocus = source || document.activeElement;

    $('[data-command-title]', commandModal).textContent = data.title;
    $('[data-command-desc]', commandModal).textContent = data.description;
    $('[data-command-text]', commandModal).textContent = data.command;

    var alt = $('[data-command-alt]', commandModal);
    alt.hidden = !data.alt;
    alt.innerHTML = data.alt || '';

    var actions = $('[data-command-actions]', commandModal);
    actions.hidden = !data.aurUrl;
    var aurLink = $('[data-command-aur-link]', commandModal);
    if (aurLink) aurLink.setAttribute('href', data.aurUrl || 'https://aur.archlinux.org/packages/zapret-zen-bin');

    var copyButton = $('[data-command-copy]', commandModal);
    var copyLabel = $('[data-command-copy-label]', commandModal);
    if (copyButton && copyLabel) {
      copyButton.classList.remove('is-copied');
      copyLabel.textContent = 'Скопировать';
    }

    commandModal.setAttribute('aria-hidden', 'false');
    commandModal.inert = false;
    document.body.classList.add('has-modal');
    setBackgroundInert(true);
    window.requestAnimationFrame(function () {
      commandModal.classList.add('is-open');
      var panel = $('.modal__panel', commandModal);
      if (panel) panel.focus({ preventScroll: true });
    });
  }

  function closeCommandModal() {
    if (!commandState.open || !commandModal) return;
    commandState.open = false;
    commandModal.classList.remove('is-open');
    commandModal.setAttribute('aria-hidden', 'true');
    commandModal.inert = true;
    document.body.classList.remove('has-modal');
    setBackgroundInert(false);
    if (commandState.lastFocus && typeof commandState.lastFocus.focus === 'function') {
      commandState.lastFocus.focus({ preventScroll: true });
    }
  }

  function wireCommandPopups() {
    $$('[data-command-popup]').forEach(function (item) {
      item.addEventListener('click', function (event) {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        if (typeof event.button === 'number' && event.button !== 0) return;
        event.preventDefault();
        var wrap = item.closest('.download-menu-wrap');
        var toggle = wrap ? $('[data-download-menu-toggle]', wrap) : null;
        openCommandModal(item.getAttribute('data-command-popup'), toggle || document.activeElement);
      });
    });
  }

  function setMirrorState(row, text, mode, latency) {
    var stateText = $('[data-state-text]', row);
    if (stateText) stateText.textContent = text;
    row.classList.remove('is-checking', 'is-offline');
    if (mode === 'checking') row.classList.add('is-checking');
    if (mode === 'offline') row.classList.add('is-offline');
    if (mode === 'online') row.classList.remove('is-checking');
    var latencyEl = $('[data-latency]', row);
    if (latencyEl) {
      latencyEl.textContent = typeof latency === 'number' ? latency + ' мс' : '—';
      latencyEl.classList.toggle('is-online', typeof latency === 'number');
    }
  }

  function probe(mirror) {
    return new Promise(function (resolve) {
      var started = performance.now();
      var image = new Image();
      var settled = false;

      var finish = function (value) {
        if (settled) return;
        settled = true;
        window.clearTimeout(timer);
        image.onload = null;
        image.onerror = null;
        resolve(value);
      };

      var timer = window.setTimeout(function () {
        finish(null);
      }, CHECK_TIMEOUT);

      image.onload = function () {
        finish(Math.max(1, Math.round(performance.now() - started)));
      };
      image.onerror = function () {
        finish(null);
      };
      image.referrerPolicy = 'no-referrer';
      image.src = 'https://' + mirror.host + '/favicon.ico?zz_check=' + Date.now() + '_' + Math.random().toString(16).slice(2);
    });
  }

  function startChecks() {
    if (!modal || !state.open) return;

    state.token += 1;
    var session = state.token;
    state.checking = true;
    state.downloaded = false;
    state.best = null;
    clearCountdown();

    var summary = $('[data-mirror-status]', modal);
    if (summary) summary.textContent = 'Проверяем отклик зеркал…';
    var error = $('[data-mirror-error]', modal);
    if (error) error.hidden = true;

    $$('.mirror', modal).forEach(function (row) {
      row.classList.remove('is-best', 'is-offline', 'is-done', 'is-checking');
      var badge = $('[data-best]', row);
      if (badge) badge.hidden = true;
      setMirrorState(row, 'Проверка отклика', 'checking');
    });

    var results = [];

    MIRRORS.forEach(function (mirror) {
      var row = $('[data-mirror="' + mirror.key + '"]', modal);
      probe(mirror).then(function (latency) {
        if (!state.open || session !== state.token) return;
        results.push({ key: mirror.key, name: mirror.shortName, latency: latency });

        if (row) {
          if (latency === null) {
            row.classList.add('is-offline');
            setMirrorState(row, 'Нет ответа', 'offline');
          } else {
            setMirrorState(row, 'Доступно', 'online', latency);
          }
        }

        if (results.length === MIRRORS.length) {
          finishChecks(results, session);
        }
      });
    });
  }

  function finishChecks(results, session) {
    if (!state.open || session !== state.token) return;
    state.checking = false;

    var available = results
      .filter(function (result) {
        return result.latency !== null;
      })
      .sort(function (a, b) {
        return a.latency - b.latency;
      });

    var summary = $('[data-mirror-status]', modal);
    var error = $('[data-mirror-error]', modal);

    if (!available.length) {
      state.best = null;
      if (summary) summary.textContent = 'Ни одно зеркало не ответило. Автоматическая загрузка не запущена.';
      if (error) error.hidden = false;
      return;
    }

    var best = available[0];
    state.best = best.key;
    var bestRow = $('[data-mirror="' + best.key + '"]', modal);
    if (bestRow) {
      bestRow.classList.add('is-best');
      var badge = $('[data-best]', bestRow);
      if (badge) badge.hidden = false;
    }

    if (summary) {
      summary.textContent = 'Лучший отклик — ' + best.name + ', ' + best.latency + ' мс. Автоматическая загрузка начнётся через ' + COUNTDOWN_SECONDS + ' секунд.';
    }
    if (error) error.hidden = true;
    startCountdown();
  }

  function pluralSeconds(value) {
    var mod100 = value % 100;
    var mod10 = value % 10;
    if (mod10 === 1 && mod100 !== 11) return 'секунду';
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return 'секунды';
    return 'секунд';
  }

  function updateCountdownLabel(value) {
    if (!modal) return;
    var number = $('[data-countdown-value]', modal);
    var unit = $('[data-countdown-unit]', modal);
    if (number) number.textContent = String(value);
    if (unit) unit.textContent = pluralSeconds(value);
  }

  function startCountdown() {
    if (!modal || !state.best || state.downloaded) return;

    clearCountdown();
    state.deadline = Date.now() + COUNTDOWN_SECONDS * 1000;
    updateCountdownLabel(COUNTDOWN_SECONDS);

    var wrapper = $('[data-countdown]', modal);
    var bar = $('[data-countdown-bar]', modal);
    if (wrapper) wrapper.hidden = false;
    if (bar) {
      if (modal) modal.style.setProperty('--countdown-duration', COUNTDOWN_SECONDS + 's');
      bar.classList.remove('is-running');
      void bar.offsetWidth;
      bar.classList.add('is-running');
    }

    state.countdownTimer = window.setInterval(function () {
      if (!state.open || state.downloaded) {
        clearCountdown();
        return;
      }
      var remaining = Math.max(0, Math.ceil((state.deadline - Date.now()) / 1000));
      updateCountdownLabel(remaining);
      if (remaining <= 0) {
        clearCountdown();
        triggerDownload(state.best, true);
      }
    }, 200);
  }

  function clearCountdown() {
    if (state.countdownTimer) {
      window.clearInterval(state.countdownTimer);
      state.countdownTimer = null;
    }
    if (modal) {
      var wrapper = $('[data-countdown]', modal);
      if (wrapper) wrapper.hidden = true;
      var bar = $('[data-countdown-bar]', modal);
      if (bar) bar.classList.remove('is-running');
    }
  }

  function triggerDownload(key, automatic) {
    if (!modal || state.downloaded) return;

    var row = $('[data-mirror="' + key + '"]', modal);
    if (!row) return;

    state.downloaded = true;
    state.token += 1;
    state.checking = false;
    clearCountdown();

    row.classList.add('is-done');
    $$('.mirror', modal).forEach(function (item) {
      item.setAttribute('aria-disabled', 'true');
    });

    var mirror = MIRRORS.filter(function (item) {
      return item.key === key;
    })[0];
    var build = getBuild(state.build);
    var url = mirror ? mirror.url(build) : '';

    var summary = $('[data-mirror-status]', modal);
    if (summary) {
      summary.textContent = automatic
        ? 'Автоматическая загрузка через ' + mirror.shortName + '. Файл передан браузеру.'
        : 'Загрузка через ' + mirror.shortName + '. Файл передан браузеру.';
    }

    if (url) {
      var anchor = document.createElement('a');
      anchor.href = url;
      anchor.rel = 'noopener';
      anchor.style.display = 'none';
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
    }
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      var area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      var copied = false;
      try {
        copied = document.execCommand('copy');
      } catch (error) {
        copied = false;
      }
      area.remove();
      if (copied) resolve();
      else reject(new Error('Clipboard copy failed'));
    });
  }

  function wireCopyButtons() {
    $$('[data-copy-command]').forEach(function (button) {
      button.addEventListener('click', function () {
        var selector = button.getAttribute('data-copy-target');
        var target = selector ? document.querySelector(selector) : null;
        if (!target) return;
        var label = $('[data-copy-label]', button) || button;
        var original = label.textContent;

        copyText(target.textContent.trim())
          .then(function () {
            button.classList.add('is-copied');
            label.textContent = 'Скопировано';
            window.setTimeout(function () {
              button.classList.remove('is-copied');
              label.textContent = original;
            }, 1800);
          })
          .catch(function () {
            label.textContent = 'Не удалось скопировать';
            window.setTimeout(function () {
              label.textContent = original;
            }, 1800);
          });
      });
    });
  }

  function wireDownloadMenus() {
    var toggles = $$('[data-download-menu-toggle]');
    if (!toggles.length) return;

    function setMenu(toggle, open) {
      var menuId = toggle.getAttribute('aria-controls');
      var menu = menuId ? document.getElementById(menuId) : null;
      if (!menu) return;
      menu.hidden = !open;
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
      var wrap = toggle.closest('.download-menu-wrap');
      if (wrap) wrap.classList.toggle('is-open', open);
    }

    function closeAll(except) {
      toggles.forEach(function (toggle) {
        var wrap = toggle.closest('.download-menu-wrap');
        if (except && wrap && wrap === except) return;
        setMenu(toggle, false);
      });
    }

    toggles.forEach(function (toggle) {
      var menuId = toggle.getAttribute('aria-controls');
      var menu = menuId ? document.getElementById(menuId) : null;
      if (!menu) return;
      var wrap = toggle.closest('.download-menu-wrap');

      toggle.addEventListener('click', function (event) {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        var open = menu.hidden;
        closeAll(wrap);
        setMenu(toggle, open);
        if (open) {
          var first = $('[role="menuitem"]', menu);
          if (first) first.focus();
        }
      });

      menu.addEventListener('keydown', function (event) {
        var items = $$('[role="menuitem"]', menu);
        if (!items.length) return;
        var index = items.indexOf(document.activeElement);
        var next = null;
        if (event.key === 'ArrowDown') next = (index + 1 + items.length) % items.length;
        else if (event.key === 'ArrowUp') next = (index - 1 + items.length) % items.length;
        else if (event.key === 'Home') next = 0;
        else if (event.key === 'End') next = items.length - 1;
        else if (event.key === 'Escape') {
          event.preventDefault();
          setMenu(toggle, false);
          toggle.focus();
          return;
        } else if (event.key === 'Tab') {
          setMenu(toggle, false);
          return;
        } else {
          return;
        }
        event.preventDefault();
        items[next].focus();
      });

      menu.addEventListener('click', function (event) {
        if (event.target.closest('[role="menuitem"]')) setMenu(toggle, false);
      });
    });

    document.addEventListener('click', function (event) {
      toggles.forEach(function (toggle) {
        var wrap = toggle.closest('.download-menu-wrap');
        var menuId = toggle.getAttribute('aria-controls');
        var menu = menuId ? document.getElementById(menuId) : null;
        if (!wrap || !menu || menu.hidden) return;
        if (!wrap.contains(event.target)) setMenu(toggle, false);
      });
    });

    document.addEventListener('keydown', function (event) {
      if (event.key !== 'Escape') return;
      toggles.forEach(function (toggle) {
        var menuId = toggle.getAttribute('aria-controls');
        var menu = menuId ? document.getElementById(menuId) : null;
        if (!menu || menu.hidden) return;
        setMenu(toggle, false);
        toggle.focus();
      });
    });
  }

  triggers.forEach(function (trigger) {
    trigger.addEventListener('click', function (event) {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (typeof event.button === 'number' && event.button !== 0) return;
      event.preventDefault();
      openModal(trigger.getAttribute('data-download-build'));
    });
  });

  wireCopyButtons();
  wireDownloadMenus();
  wireCommandPopups();

  if (window.ZapretZenRelease) {
    applyReleaseInfo(window.ZapretZenRelease.get());
    window.ZapretZenRelease.subscribe(applyReleaseInfo);
  }

  updateTriggerLinks();
})();
