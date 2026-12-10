"""Progress rendering for the configuration auto-test.

The batch reports one progress event per configuration; the bar must follow the
configuration index and the status line must show only the configuration name.
Single-configuration diagnostics still report targets, which keep their own
labels and percentages.
"""

from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

QT_ERROR: Exception | None = None
MainWindow = None
try:
    from PySide6.QtWidgets import QApplication, QLabel, QProgressBar
except Exception as error:  # pragma: no cover - depends on the environment
    QT_ERROR = error
else:
    try:
        from zapret_zen.ui.main_window import MainWindow
    except Exception as error:  # pragma: no cover - missing app dependencies
        QT_ERROR = error


class _Harness:
    def __init__(self) -> None:
        self._general_test_current_index = 0
        self._general_test_last_progress_at = 0.0
        self._general_test_next_option_index = 0
        self._general_test_total = 5
        self._general_test_progress_bar = QProgressBar()
        self._general_test_counter_label = QLabel("")
        self._general_test_status_label = QLabel("")
        self._general_test_eta_label = QLabel("")
        self._general_test_running = True
        self._general_test_started_at = time.time()
        self._general_test_remaining_budget_seconds = 100
        self._general_test_target_budget_seconds = 10
        self._general_test_embedded = False
        self._general_test_cancelled = False
        self._general_test_found_working_id = ""

    def _t(self, ru: str, en: str | None = None) -> str:
        return ru

    def _set_windows_taskbar_progress(self, _value: int) -> None:
        return None

    def _format_general_test_counter(self, current: int, total: int) -> str:
        return MainWindow._format_general_test_counter(self, current, total)

    def _update_general_test_eta(self) -> None:
        return None

    def progress(self, payload: dict) -> None:
        MainWindow._on_general_test_progress(self, payload)


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class GeneralTestProgressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_batch_progress_follows_configurations(self) -> None:
        harness = _Harness()
        harness.progress(
            {
                "config_only": True,
                "config_index": 2,
                "config_total": 5,
                "config_name": "Universal V11.bat",
            }
        )
        self.assertEqual(harness._general_test_status_label.text(), "Universal V11.bat")
        self.assertEqual(harness._general_test_progress_bar.value(), 40)
        self.assertEqual(harness._general_test_counter_label.text(), "2 конфигурация из 5")

    def test_target_progress_is_still_shown_for_a_single_configuration(self) -> None:
        harness = _Harness()
        harness.progress(
            {
                "target_current": 3,
                "target_total": 5,
                "target_name": "a.example",
                "config_index": 1,
                "config_total": 5,
            }
        )
        self.assertEqual(harness._general_test_status_label.text(), "Проверяется: a.example")
        self.assertEqual(harness._general_test_progress_bar.value(), 60)


if __name__ == "__main__":
    unittest.main()
