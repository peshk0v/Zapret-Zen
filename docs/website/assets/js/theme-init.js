/* Applies the saved or system theme before first paint to avoid a flash. */
(function () {
  'use strict';

  var theme = null;
  try {
    var stored = window.localStorage.getItem('zz-theme');
    if (stored === 'light' || stored === 'dark') {
      theme = stored;
    }
  } catch (error) {
    theme = null;
  }

  if (!theme) {
    var prefersDark = false;
    try {
      prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
    } catch (error) {
      prefersDark = false;
    }
    theme = prefersDark ? 'dark' : 'light';
  }

  document.documentElement.setAttribute('data-theme', theme);
  document.documentElement.style.colorScheme = theme;
})();
