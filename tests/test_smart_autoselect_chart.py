"""Visual chart for smart strategy selection."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

QT_ERROR: Exception | None = None
try:
    from PySide6.QtWidgets import QApplication
    from zapret_zen.ui.smart_autoselect_chart import SmartAutoselectChart
except Exception as error:  # pragma: no cover
    QT_ERROR = error


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class SmartAutoselectChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_chart_tracks_scans_and_renders(self) -> None:
        chart = SmartAutoselectChart(translator=lambda ru, en: en)
        chart.resize(480, 160)
        self.assertEqual(chart.scans_count, 0)
        self.assertIsNotNone(chart.grab())

        chart.add_scan({"name": "slow", "covered_count": 1, "status": "ok"})
        chart.add_scan({"name": "best", "covered_count": 5, "average_latency_ms": 42.0, "status": "ok"})
        chart.add_scan({"name": "failed", "covered_count": 0, "status": "error", "error": "timeout"})
        self.assertEqual(chart.scans_count, 3)
        self.assertEqual(chart.best_name, "best")
        self.assertIsNotNone(chart.grab())

        chart.clear()
        self.assertEqual(chart.scans_count, 0)
        self.assertEqual(chart.best_name, "")


if __name__ == "__main__":
    unittest.main()
