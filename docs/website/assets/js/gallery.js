/* Interface gallery: categories, theme variants and an accessible lightbox. */
(function () {
  'use strict';

  var gallery = document.querySelector('[data-gallery]');
  if (!gallery) return;

  var SECTIONS = [
    {
      id: 'dashboard',
      title: 'Главная панель',
      description: 'Кнопка питания, компактный список компонентов и избранные сервисы.',
      meta: 'dashboard',
      light: 'assets/screenshots/dashboard-light.png',
      dark: 'assets/screenshots/dashboard-dark.png'
    },
    {
      id: 'services',
      title: 'Сервисы',
      description: 'Каталог сервисов по категориям: поиск, закрепление, проверка доступности и маршрутизация.',
      meta: 'services',
      light: 'assets/screenshots/services-light.png',
      dark: 'assets/screenshots/services-dark.png'
    },
    {
      id: 'mods',
      title: 'Модификации',
      description: 'Менеджер модификаций с категориями, поиском, статусами, своими доменами и настройками.',
      meta: 'mods',
      light: 'assets/screenshots/mods-light.png',
      dark: 'assets/screenshots/mods-dark.png'
    },
    {
      id: 'settings',
      title: 'Основные настройки',
      description: 'Тема, язык, автозапуск, уведомления, обновления и вход в расширенные настройки.',
      meta: 'settings',
      light: 'assets/screenshots/settings-light.png',
      dark: 'assets/screenshots/settings-dark.png'
    },
    {
      id: 'advanced',
      title: 'Расширенные настройки',
      description: 'Отдельное окно с разделами Zapret, DNS, TG Proxy, сервисы и маршрутизация, моды, система, обновления, диагностика, файлы, логи и о программе.',
      meta: 'advanced',
      light: 'assets/screenshots/advanced-light.png',
      dark: 'assets/screenshots/advanced-dark.png'
    },
    {
      id: 'routing',
      title: 'Сервисы и маршрутизация',
      description: 'Правила для доменов, сервисов и IP-адресов: приоритеты, история изменений и автоподбор с предпросмотром.',
      meta: 'routing',
      light: 'assets/screenshots/routing-light.png',
      dark: 'assets/screenshots/routing-dark.png'
    },
    {
      id: 'dns',
      title: 'DNS',
      description: 'DNS Manager: DNS-сервер, пресеты и собственный DNS-over-HTTPS.',
      meta: 'dns',
      light: 'assets/screenshots/dns-light.png',
      dark: 'assets/screenshots/dns-dark.png'
    },
    {
      id: 'diagnostics',
      title: 'Диагностика',
      description: 'Подбор конфигурации, умный автоподбор, подбор настроек и проверка состояния подключения.',
      meta: 'diagnostics',
      light: 'assets/screenshots/diagnostics-light.png',
      dark: 'assets/screenshots/diagnostics-dark.png'
    }
  ];

  var $ = function (selector, scope) {
    return (scope || document).querySelector(selector);
  };
  var $$ = function (selector, scope) {
    return Array.prototype.slice.call((scope || document).querySelectorAll(selector));
  };

  var tabs = $$('[data-gallery-category]', gallery);
  var themeButtons = $$('[data-shot-theme]', gallery);
  var image = $('[data-gallery-image]', gallery);
  var title = $('[data-gallery-title]', gallery);
  var description = $('[data-gallery-description]', gallery);
  var meta = $('[data-gallery-meta]', gallery);
  var openButton = $('[data-lightbox-open]', gallery);
  var panel = $('[data-gallery-panel]', gallery);
  var stage = $('[data-gallery-stage]', gallery);

  var currentIndex = 0;
  var shotTheme = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
  var lightbox = null;
  var lastFocus = null;

  function sectionAtIndex(index) {
    return SECTIONS[(index + SECTIONS.length) % SECTIONS.length];
  }

  function findIndex(id) {
    for (var i = 0; i < SECTIONS.length; i += 1) {
      if (SECTIONS[i].id === id) return i;
    }
    return 0;
  }

  function imageFor(section, theme) {
    var source = theme === 'dark' ? section.dark : section.light;
    return source + '?v=3.9';
  }

  function altFor(section, theme) {
    return section.title + ' Zapret Zen в ' + (theme === 'dark' ? 'тёмной' : 'светлой') + ' теме';
  }

  function updateThemeButtons() {
    themeButtons.forEach(function (button) {
      var active = button.getAttribute('data-shot-theme') === shotTheme;
      button.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
  }

  function swapImage(url, alt) {
    if (!image) return;
    if (image.getAttribute('src') === url) return;

    if (stage) stage.classList.add('is-swapping');
    var preload = new Image();
    var apply = function () {
      image.setAttribute('src', url);
      image.setAttribute('alt', alt);
      if (stage) {
        window.requestAnimationFrame(function () {
          stage.classList.remove('is-swapping');
        });
      }
    };
    preload.onload = apply;
    preload.onerror = apply;
    preload.src = url;
  }

  function updateGallery(index, updateHash) {
    currentIndex = (index + SECTIONS.length) % SECTIONS.length;
    var section = SECTIONS[currentIndex];

    tabs.forEach(function (tab) {
      var active = tab.getAttribute('data-gallery-category') === section.id;
      tab.setAttribute('aria-selected', active ? 'true' : 'false');
      tab.setAttribute('tabindex', active ? '0' : '-1');
    });

    if (title) title.textContent = section.title;
    if (description) description.textContent = section.description;
    if (meta) meta.textContent = section.meta + ' · ' + shotTheme;
    if (panel) panel.setAttribute('aria-labelledby', 'gallery-tab-' + section.id);
    if (image) {
      image.style.aspectRatio = section.id === 'dashboard' ? '860 / 520' : '';
    }

    swapImage(imageFor(section, shotTheme), altFor(section, shotTheme));

    if (updateHash && window.history && window.history.replaceState) {
      window.history.replaceState(null, '', '#' + section.id);
    }

    if (lightbox && lightbox.classList.contains('is-open')) {
      updateLightbox();
    }
  }

  function selectCategory(id, updateHash) {
    updateGallery(findIndex(id), updateHash !== false);
  }

  tabs.forEach(function (tab, index) {
    tab.setAttribute('id', 'gallery-tab-' + SECTIONS[index].id);
    tab.addEventListener('click', function () {
      selectCategory(SECTIONS[index].id);
    });

    tab.addEventListener('keydown', function (event) {
      var next = null;
      if (event.key === 'ArrowDown' || event.key === 'ArrowRight') next = (index + 1) % tabs.length;
      if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') next = (index - 1 + tabs.length) % tabs.length;
      if (event.key === 'Home') next = 0;
      if (event.key === 'End') next = tabs.length - 1;
      if (next === null) return;

      event.preventDefault();
      tabs[next].focus();
      selectCategory(SECTIONS[next].id);
    });
  });

  themeButtons.forEach(function (button) {
    button.addEventListener('click', function () {
      shotTheme = button.getAttribute('data-shot-theme') === 'dark' ? 'dark' : 'light';
      updateThemeButtons();
      updateGallery(currentIndex, false);
      if (lightbox && lightbox.classList.contains('is-open')) updateLightbox();
    });
  });

  document.addEventListener('zz:themechange', function (event) {
    shotTheme = event.detail.theme === 'dark' ? 'dark' : 'light';
    updateThemeButtons();
    updateGallery(currentIndex, false);
    if (lightbox && lightbox.classList.contains('is-open')) updateLightbox();
  });

  function buildLightbox() {
    if (lightbox) return lightbox;

    var wrapper = document.createElement('div');
    wrapper.className = 'lightbox';
    wrapper.setAttribute('data-lightbox', '');
    wrapper.setAttribute('aria-hidden', 'true');
    wrapper.innerHTML =
      '<div class="lightbox__backdrop" data-lightbox-close></div>' +
      '<div class="lightbox__panel" role="dialog" aria-modal="true" aria-labelledby="lightbox-title" tabindex="-1">' +
      '<div class="lightbox__bar">' +
      '<div class="lightbox__heading"><strong id="lightbox-title" data-lightbox-title></strong><span class="mono" data-lightbox-meta></span></div>' +
      '<div class="lightbox__controls">' +
      '<button class="icon-btn" type="button" data-lightbox-prev aria-label="Предыдущий скриншот"><svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><use href="assets/icons/sprite.svg#arrow-left"></use></svg></button>' +
      '<button class="icon-btn" type="button" data-lightbox-next aria-label="Следующий скриншот"><svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><use href="assets/icons/sprite.svg#arrow-right"></use></svg></button>' +
      '<button class="icon-btn" type="button" data-lightbox-close aria-label="Закрыть просмотр"><svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><use href="assets/icons/sprite.svg#close"></use></svg></button>' +
      '</div>' +
      '</div>' +
      '<div class="lightbox__stage"><img data-lightbox-image alt=""></div>' +
      '<div class="lightbox__foot"><span data-lightbox-caption></span><span>Esc — закрыть</span></div>' +
      '</div>';

    document.body.appendChild(wrapper);
    lightbox = wrapper;

    wrapper.addEventListener('click', function (event) {
      if (event.target.closest('[data-lightbox-close]')) {
        closeLightbox();
        return;
      }
      if (event.target.closest('.lightbox__stage') && !event.target.closest('img')) {
        closeLightbox();
        return;
      }
      if (event.target.closest('[data-lightbox-prev]')) {
        selectCategory(sectionAtIndex(currentIndex - 1).id);
        return;
      }
      if (event.target.closest('[data-lightbox-next]')) {
        selectCategory(sectionAtIndex(currentIndex + 1).id);
      }
    });

    document.addEventListener('keydown', function (event) {
      if (!lightbox || !lightbox.classList.contains('is-open')) return;

      if (event.key === 'Escape') {
        event.preventDefault();
        closeLightbox();
        return;
      }
      if (event.key === 'ArrowLeft') {
        event.preventDefault();
        selectCategory(sectionAtIndex(currentIndex - 1).id);
        return;
      }
      if (event.key === 'ArrowRight') {
        event.preventDefault();
        selectCategory(sectionAtIndex(currentIndex + 1).id);
        return;
      }
      if (event.key !== 'Tab') return;

      var dialog = $('.lightbox__panel', wrapper);
      var focusable = $$('button:not([disabled]), a[href]', dialog).filter(function (element) {
        return element.getClientRects().length > 0;
      });
      if (!focusable.length) return;
      var first = focusable[0];
      var last = focusable[focusable.length - 1];
      if (event.shiftKey && (document.activeElement === first || document.activeElement === dialog)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    });

    return wrapper;
  }

  function updateLightbox() {
    if (!lightbox) return;
    var section = SECTIONS[currentIndex];
    var imageEl = $('[data-lightbox-image]', lightbox);
    var titleEl = $('[data-lightbox-title]', lightbox);
    var metaEl = $('[data-lightbox-meta]', lightbox);
    var captionEl = $('[data-lightbox-caption]', lightbox);
    if (imageEl) {
      imageEl.setAttribute('src', imageFor(section, shotTheme));
      imageEl.setAttribute('alt', altFor(section, shotTheme));
    }
    if (titleEl) titleEl.textContent = section.title;
    if (metaEl) metaEl.textContent = section.meta + ' · ' + shotTheme;
    if (captionEl) captionEl.textContent = section.description;
  }

  function setLightboxBackgroundInert(value) {
    $$('.skip-link, .site-header, main, .site-footer').forEach(function (element) {
      if (value) {
        element.setAttribute('inert', '');
      } else {
        element.removeAttribute('inert');
      }
    });
  }

  function openLightbox() {
    buildLightbox();
    lastFocus = document.activeElement;
    updateLightbox();
    lightbox.setAttribute('aria-hidden', 'false');
    lightbox.inert = false;
    document.body.classList.add('has-lightbox');
    setLightboxBackgroundInert(true);
    window.requestAnimationFrame(function () {
      lightbox.classList.add('is-open');
      var dialog = $('.lightbox__panel', lightbox);
      if (dialog) dialog.focus({ preventScroll: true });
    });
  }

  function closeLightbox() {
    if (!lightbox || !lightbox.classList.contains('is-open')) return;
    lightbox.classList.remove('is-open');
    lightbox.setAttribute('aria-hidden', 'true');
    lightbox.inert = true;
    document.body.classList.remove('has-lightbox');
    setLightboxBackgroundInert(false);
    var target = lastFocus;
    if (!target || target === document.body || !document.contains(target)) {
      target = openButton;
    }
    if (target && typeof target.focus === 'function') {
      target.focus({ preventScroll: true });
    }
  }

  if (openButton) {
    openButton.addEventListener('click', openLightbox);
  }

  var initial = window.location.hash.replace('#', '');
  updateThemeButtons();
  updateGallery(findIndex(initial), false);

  /* Warm the current section so theme changes feel immediate without loading every screenshot upfront. */
  window.setTimeout(function () {
    var section = SECTIONS[currentIndex];
    [imageFor(section, 'light'), imageFor(section, 'dark')].forEach(function (source) {
      var preload = new Image();
      preload.src = source;
    });
  }, 900);
})();
