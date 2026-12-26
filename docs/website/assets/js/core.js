/* Shared site behaviour: theme, navigation, reveals and small page utilities. */
(function () {
  'use strict';

  var root = document.documentElement;
  var $ = function (selector, scope) {
    return (scope || document).querySelector(selector);
  };
  var $$ = function (selector, scope) {
    return Array.prototype.slice.call((scope || document).querySelectorAll(selector));
  };
  var reduceMotion = window.matchMedia
    ? window.matchMedia('(prefers-reduced-motion: reduce)')
    : { matches: false };
  var systemTheme = window.matchMedia
    ? window.matchMedia('(prefers-color-scheme: dark)')
    : { matches: false };

  var THEME_KEY = 'zz-theme';
  var THEME_MODES = ['auto', 'light', 'dark'];

  function normalizeThemeMode(value) {
    return value === 'light' || value === 'dark' || value === 'auto' ? value : 'auto';
  }

  function getStoredThemeMode() {
    try {
      return normalizeThemeMode(window.localStorage.getItem(THEME_KEY));
    } catch (error) {
      return 'auto';
    }
  }

  function resolveTheme(themeMode) {
    if (themeMode === 'light' || themeMode === 'dark') return themeMode;
    return systemTheme.matches ? 'dark' : 'light';
  }

  function getInitialThemeMode() {
    var attribute = root.getAttribute('data-theme-mode');
    return THEME_MODES.indexOf(attribute) !== -1 ? attribute : getStoredThemeMode();
  }

  var storedTheme = getInitialThemeMode();

  function updateThemeColor(theme) {
    var meta = $('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', theme === 'dark' ? '#0e1110' : '#f5f6f3');
  }

  function updateThemedShots(theme) {
    $$('[data-theme-shots]').forEach(function (group) {
      $$('img[data-shot-theme]', group).forEach(function (image) {
        image.setAttribute('aria-hidden', image.getAttribute('data-shot-theme') === theme ? 'false' : 'true');
      });
    });
  }

  function syncThemeUI(themeMode) {
    var mode = normalizeThemeMode(themeMode);
    var theme = resolveTheme(mode);

    root.setAttribute('data-theme', theme);
    root.setAttribute('data-theme-mode', mode);
    root.style.colorScheme = theme;
    updateThemeColor(theme);
    updateThemedShots(theme);

    $$('[data-theme-choice]').forEach(function (button) {
      var active = button.getAttribute('data-theme-choice') === mode;
      button.setAttribute('aria-pressed', active ? 'true' : 'false');
    });

    document.dispatchEvent(new CustomEvent('zz:themechange', { detail: { theme: theme, mode: mode } }));
  }

  function applyThemeMode(themeMode) {
    var apply = function () {
      syncThemeUI(themeMode);
    };
    var nextTheme = resolveTheme(normalizeThemeMode(themeMode));

    if (
      !reduceMotion.matches &&
      typeof document.startViewTransition === 'function' &&
      root.getAttribute('data-theme') !== nextTheme
    ) {
      document.startViewTransition(apply);
    } else {
      apply();
    }
  }

  function setThemeMode(themeMode, persist) {
    storedTheme = normalizeThemeMode(themeMode);
    if (persist) {
      try {
        window.localStorage.setItem(THEME_KEY, storedTheme);
      } catch (error) {
        /* The theme still works for the current visit. */
      }
    }
    applyThemeMode(storedTheme);
  }

  syncThemeUI(storedTheme);

  $$('[data-theme-choice]').forEach(function (button) {
    button.addEventListener('click', function () {
      setThemeMode(button.getAttribute('data-theme-choice'), true);
    });
  });

  function handleSystemThemeChange() {
    if (storedTheme === 'auto') {
      applyThemeMode('auto');
    }
  }

  if (typeof systemTheme.addEventListener === 'function') {
    systemTheme.addEventListener('change', handleSystemThemeChange);
  } else if (typeof systemTheme.addListener === 'function') {
    systemTheme.addListener(handleSystemThemeChange);
  }

  /* Mobile navigation */
  var menuToggle = $('[data-menu-toggle]');
  var mobileMenu = $('[data-mobile-menu]');

  if (menuToggle && mobileMenu) {
    var closeMenu = function (restoreFocus) {
      if (!mobileMenu.classList.contains('is-open')) return;
      mobileMenu.classList.remove('is-open');
      mobileMenu.setAttribute('aria-hidden', 'true');
      menuToggle.setAttribute('aria-expanded', 'false');
      root.classList.remove('menu-open');
      if (restoreFocus) menuToggle.focus();
    };

    var openMenu = function () {
      mobileMenu.classList.add('is-open');
      mobileMenu.setAttribute('aria-hidden', 'false');
      menuToggle.setAttribute('aria-expanded', 'true');
      root.classList.add('menu-open');
    };

    menuToggle.addEventListener('click', function () {
      if (mobileMenu.classList.contains('is-open')) {
        closeMenu(false);
      } else {
        openMenu();
      }
    });

    document.addEventListener('pointerdown', function (event) {
      if (!mobileMenu.classList.contains('is-open')) return;
      if (mobileMenu.contains(event.target) || menuToggle.contains(event.target)) return;
      closeMenu(false);
    });

    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && mobileMenu.classList.contains('is-open')) {
        closeMenu(true);
      }
    });

    $$('a', mobileMenu).forEach(function (link) {
      link.addEventListener('click', function () {
        closeMenu(false);
      });
    });

    if (window.matchMedia) {
      var desktopQuery = window.matchMedia('(min-width: 761px)');
      var handleDesktop = function (event) {
        if (event.matches) closeMenu(false);
      };
      if (typeof desktopQuery.addEventListener === 'function') {
        desktopQuery.addEventListener('change', handleDesktop);
      }
    }
  }

  /* Sticky header state */
  var header = $('[data-site-header]');
  if (header) {
    var setHeaderState = function () {
      header.classList.toggle('is-scrolled', window.scrollY > 6);
    };
    setHeaderState();
    window.addEventListener('scroll', setHeaderState, { passive: true });
  }

  /* Mark the current page in navigation when it was not hard-coded. */
  var currentFile = (window.location.pathname.split('/').pop() || 'index.html').toLowerCase();
  $$('[data-nav-links] a').forEach(function (link) {
    var href = (link.getAttribute('href') || '').split('#')[0].split('?')[0].toLowerCase();
    if (href === currentFile && !link.hasAttribute('aria-current')) {
      link.setAttribute('aria-current', 'page');
    }
  });

  /* One quiet entrance for content, disabled when motion is reduced. */
  var reveals = $$('.reveal');
  if (reveals.length) {
    if (reduceMotion.matches || !('IntersectionObserver' in window)) {
      reveals.forEach(function (item) {
        item.classList.add('is-visible');
      });
    } else {
      root.classList.add('js-motion');
      var revealObserver = new IntersectionObserver(
        function (entries) {
          entries.forEach(function (entry) {
            if (entry.isIntersecting) {
              entry.target.classList.add('is-visible');
              revealObserver.unobserve(entry.target);
            }
          });
        },
        { threshold: 0.08, rootMargin: '0px 0px -6% 0px' }
      );
      reveals.forEach(function (item) {
        revealObserver.observe(item);
      });
    }
  }

  /* Footer year and image load states */
  $$('[data-year]').forEach(function (element) {
    element.textContent = String(new Date().getFullYear());
  });

  $$('.image-shell').forEach(function (shell) {
    var image = $('img', shell);
    if (!image) return;
    var markLoaded = function () {
      shell.classList.add('is-loaded');
    };
    image.addEventListener('load', markLoaded, { once: true });
    if (image.complete && image.naturalWidth) markLoaded();
  });
})();
