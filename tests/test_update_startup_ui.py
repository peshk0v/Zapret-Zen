"""Start-up auto-update defaults and entry-point gating."""

from __future__ import annotations

import inspect
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen.domain.models import AppSettings

QT_ERROR: Exception | None = None
try:
    from PySide6.QtWidgets import QApplication
except Exception as error:  # pragma: no cover - depends on local Qt
    QT_ERROR = error


class StartupUpdateDefaultsTests(unittest.TestCase):
    def test_startup_update_check_is_enabled_by_default(self) -> None:
        self.assertTrue(AppSettings().check_updates_on_start)
        self.assertTrue(AppSettings().auto_update_enabled)

    def test_startup_update_timer_survives_hidden_launch(self) -> None:
        if QT_ERROR is not None:
            self.skipTest(f"Qt UI is unavailable: {QT_ERROR}")
        from zapret_zen.ui.main_window import MainWindow

        init_source = inspect.getsource(MainWindow.__init__)
        refresh_source = inspect.getsource(MainWindow._schedule_startup_refresh)
        self.assertIn("QTimer.singleShot(4800, self._check_updates_on_start)", init_source)
        self.assertNotIn("_check_updates_on_start", refresh_source)


@unittest.skipIf(QT_ERROR is not None, "Qt UI is unavailable")
class StartupUpdateGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app
        from zapret_zen.ui.main_window import MainWindow

        cls.MainWindow = MainWindow

    @staticmethod
    def _fake_window(
        *,
        hidden: bool,
        check_on_start: bool = True,
        auto_update_enabled: bool = True,
        supports_silent_staging: bool = True,
        manual_only: bool = False,
        managed: bool = False,
    ) -> SimpleNamespace:
        return SimpleNamespace(
            _launch_hidden=hidden,
            _start_update_check=mock.Mock(),
            context=SimpleNamespace(
                updates=SimpleNamespace(
                    install_context=SimpleNamespace(manual_update_only=manual_only),
                    managed_by_package_manager=managed,
                    supports_silent_staging=supports_silent_staging,
                ),
                settings=SimpleNamespace(
                    get=lambda: AppSettings(
                        check_updates_on_start=check_on_start,
                        auto_update_enabled=auto_update_enabled,
                    )
                ),
            ),
        )

    def _run_check(self, **kwargs: object) -> SimpleNamespace:
        window = self._fake_window(**kwargs)
        self.MainWindow._check_updates_on_start(window)
        return window

    def test_visible_startup_check_runs(self) -> None:
        window = self._run_check(hidden=False)
        window._start_update_check.assert_called_once_with(manual=False)

    def test_hidden_autostart_checks_for_quiet_staging(self) -> None:
        window = self._run_check(hidden=True)
        window._start_update_check.assert_called_once_with(manual=False)

    def test_hidden_autostart_skips_without_silent_staging(self) -> None:
        window = self._run_check(hidden=True, supports_silent_staging=False)
        window._start_update_check.assert_not_called()

    def test_hidden_autostart_skips_when_auto_update_is_disabled(self) -> None:
        window = self._run_check(hidden=True, auto_update_enabled=False)
        window._start_update_check.assert_not_called()

    def test_startup_check_skips_when_setting_is_off(self) -> None:
        window = self._run_check(hidden=False, check_on_start=False)
        window._start_update_check.assert_not_called()

    def test_hidden_background_check_does_not_show_error_toast(self) -> None:
        window = SimpleNamespace(
            _update_check_in_progress=True,
            _launch_hidden=True,
            _close_update_check_dialog=mock.Mock(),
            _update_prompt_key=lambda release: "update-key",
            _t=lambda first, second=None: first,
            _toast_notification=mock.Mock(),
            _show_error=mock.Mock(),
        )
        self.MainWindow._on_update_check_done(
            window, {"status": "error", "error": "network down"}, False
        )
        window._toast_notification.assert_not_called()
        window._show_error.assert_not_called()

    def test_hidden_manual_check_still_shows_error(self) -> None:
        window = SimpleNamespace(
            _update_check_in_progress=True,
            _launch_hidden=True,
            _close_update_check_dialog=mock.Mock(),
            _update_prompt_key=lambda release: "update-key",
            _t=lambda first, second=None: first,
            _toast_notification=mock.Mock(),
            _show_error=mock.Mock(),
        )
        self.MainWindow._on_update_check_done(
            window, {"status": "error", "error": "network down"}, True
        )
        window._toast_notification.assert_called_once()
        window._show_error.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
