/* Applies the saved or system theme before first paint to avoid a flash.
   Saved values: "auto" (follow the system), "light", or "dark". */
(function () {
  'use strict';

  var mode = 'auto';
  try {
    var stored = window.localStorage.getItem('zz-theme');
    if (stored === 'auto' || stored === 'light' || stored === 'dark') {
      mode = stored;
    }
  } catch (error) {
    mode = 'auto';
  }

  var prefersDark = false;
  try {
    prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  } catch (error) {
    prefersDark = false;
  }

  var theme = mode === 'auto' ? (prefersDark ? 'dark' : 'light') : mode;
  document.documentElement.setAttribute('data-theme', theme);
  document.documentElement.setAttribute('data-theme-mode', mode);
  document.documentElement.style.colorScheme = theme;
})();
