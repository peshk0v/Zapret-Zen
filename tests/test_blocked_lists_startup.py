"""Startup refresh of the external blocked-address lists (UI trigger only)."""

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

QT_ERROR: Exception | None = None
try:
    from PySide6.QtWidgets import QApplication
except Exception as error:  # pragma: no cover - depends on local Qt
    QT_ERROR = error


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class BlockedListsStartupUiTests(unittest.TestCase):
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

    def _fake_window(self, *, backend: object | None = None) -> SimpleNamespace:
        return SimpleNamespace(
            context=SimpleNamespace(
                backend=backend,
                logging=SimpleNamespace(log=mock.Mock()),
            ),
            _blocked_lists_update_started=False,
            _submit_backend_task=mock.Mock(return_value="task-1"),
        )

    def test_startup_timer_is_scheduled(self) -> None:
        init_source = inspect.getsource(self.MainWindow.__init__)
        self.assertIn(
            "QTimer.singleShot(5400, self._auto_update_blocked_lists_on_start)",
            init_source,
        )

    def test_auto_update_submits_refresh_once(self) -> None:
        window = self._fake_window(backend=object())
        self.MainWindow._auto_update_blocked_lists_on_start(window)
        window._submit_backend_task.assert_called_once_with(
            "refresh_blocked_lists",
            {},
            action_id="__blocked_lists_refresh__",
        )
        self.assertTrue(window._blocked_lists_update_started)
        self.MainWindow._auto_update_blocked_lists_on_start(window)
        window._submit_backend_task.assert_called_once()

    def test_auto_update_waits_for_backend(self) -> None:
        window = self._fake_window(backend=None)
        with mock.patch("zapret_zen.ui.main_window.QTimer.singleShot") as single_shot:
            self.MainWindow._auto_update_blocked_lists_on_start(window)
        window._submit_backend_task.assert_not_called()
        self.assertFalse(window._blocked_lists_update_started)
        single_shot.assert_called_once()
        self.assertEqual(single_shot.call_args.args[0], 300)


if __name__ == "__main__":
    unittest.main(verbosity=2)
