"""Advanced Settings window appearance and navigation callback tests."""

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
class AdvancedSettingsWindowFeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_navigation_callback_receives_page_key(self) -> None:
        seen: list[str] = []
        pages = [
            ("zapret", "Zapret", QWidget()),
            ("routing", "Routing", QWidget()),
        ]
        window = AdvancedSettingsWindow(
            None, "Advanced", pages, on_page_changed=seen.append
        )
        self.assertEqual(seen, ["zapret"])
        window.show_page("routing")
        self.assertEqual(seen, ["zapret", "routing"])

    def test_apply_appearance_uses_accent_and_theme(self) -> None:
        window = AdvancedSettingsWindow(None, "Advanced", [("zapret", "Zapret", QWidget())])
        window.apply_appearance(theme="light", accent_color="#22aa88", stylesheet="")
        sidebar_css = window.sidebar.styleSheet()
        self.assertIn("34, 170, 136", sidebar_css)
        window_css = window.styleSheet()
        self.assertIn("AdvancedSettingsWindow", window_css)
        # Light surface comes from the centralized design tokens.
        self.assertIn("#f3f6fd", window_css)
        window.apply_appearance(theme="system", accent_color="#bfc3c9", stylesheet="")
        self.assertIn("#181a1d", window.styleSheet())
        self.assertNotIn("#000000", window.styleSheet())


if __name__ == "__main__":
    unittest.main()
