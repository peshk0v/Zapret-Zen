"""Advanced Settings window: sidebar navigation, labels and hide-on-close."""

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
    from PySide6.QtWidgets import QApplication, QWidget
    from zapret_zen.ui.advanced_settings import AdvancedSettingsWindow
except Exception as error:  # pragma: no cover
    QT_ERROR = error


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class AdvancedSettingsWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_sidebar_switches_pages_and_close_hides(self) -> None:
        closed: list[bool] = []
        pages = [
            ("components", "Components", QWidget()),
            ("routing", "Routing", QWidget()),
            ("logs", "Logs", QWidget()),
        ]
        window = AdvancedSettingsWindow(
            None, "Advanced", pages, on_close=lambda: closed.append(True)
        )
        self.assertEqual(window.current_key, "components")
        window.show_page("logs")
        self.assertEqual(window.current_key, "logs")
        self.assertIs(window.page("logs"), pages[2][2])
        window.set_labels({"routing": "Маршрутизация"})
        self.assertEqual(window.sidebar.item(1).text(), "Маршрутизация")
        window.show()
        window.close()
        self.assertTrue(closed)
        self.assertFalse(window.isVisible())


if __name__ == "__main__":
    unittest.main()
