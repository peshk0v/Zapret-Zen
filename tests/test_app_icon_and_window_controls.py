"""App/tray icon replacement and larger hover-animated window control buttons."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

QT_ERROR: Exception | None = None
try:
    from PySide6.QtCore import QEventLoop, QSize, QTimer
    from PySide6.QtGui import QColor, QIcon
    from PySide6.QtWidgets import QApplication, QWidget
except Exception as error:  # pragma: no cover
    QT_ERROR = error


def _wait(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    QApplication.processEvents()


class AppIconAssetTests(unittest.TestCase):
    def test_new_app_icon_svg_is_used_everywhere(self) -> None:
        ui_svg = ROOT / "ui_assets" / "icons" / "app.svg"
        texts = [
            ui_svg.read_text(encoding="utf-8"),
            (ROOT / "src" / "zapret_zen" / "assets" / "icons" / "app.svg").read_text(encoding="utf-8"),
            (ROOT / "ui_assets" / "icons" / "hicolor" / "scalable" / "apps" / "zapret-zen.svg").read_text(
                encoding="utf-8"
            ),
        ]
        for text in texts:
            self.assertIn('viewBox="0 0 1024 1024"', text)
            self.assertIn('fill="#262525"', text, "app.svg was not replaced with the new artwork")
        self.assertEqual(len(set(text.strip() for text in texts)), 1)
        website_icons = ROOT / "docs" / "website" / "assets"
        for name in ("favicon-32.png", "favicon-192.png", "apple-touch-icon.png"):
            self.assertTrue((website_icons / name).is_file(), f"website icon is missing: {name}")

    def test_raster_icons_are_regenerated_in_all_sizes(self) -> None:
        if QT_ERROR is not None:
            self.skipTest(f"Qt is unavailable: {QT_ERROR}")
        from PySide6.QtGui import QImage

        icons = ROOT / "ui_assets" / "icons"
        expected = {
            icons / "app_large.png": 1024,
            icons / "app.png": 512,
            ROOT / "docs" / "website" / "assets" / "app-icon.png": 1024,
        }
        for path, size in expected.items():
            image = QImage(str(path))
            self.assertFalse(image.isNull(), f"{path} is not a valid image")
            self.assertEqual(image.width(), size, f"{path} width")
            self.assertEqual(image.height(), size, f"{path} height")
        web_icons = ROOT / "docs" / "website" / "assets"
        for name, size in (
            ("favicon-32.png", 32),
            ("favicon-192.png", 192),
            ("apple-touch-icon.png", 180),
        ):
            path = web_icons / name
            image = QImage(str(path))
            self.assertFalse(image.isNull(), f"{path} is not a valid image")
            self.assertEqual((image.width(), image.height()), (size, size), str(path))
        for size in (16, 24, 32, 48, 64, 128, 256, 512):
            path = icons / "hicolor" / f"{size}x{size}" / "apps" / "zapret-zen.png"
            image = QImage(str(path))
            self.assertEqual((image.width(), image.height()), (size, size), str(path))
        for name in ("app.ico", "app_shell.ico"):
            path = icons / name
            self.assertTrue(path.is_file(), name)
            self.assertEqual(path.read_bytes()[:4], b"\x00\x00\x01\x00", f"{name} is not an ICO file")

    def test_light_window_control_icons_use_softer_grey(self) -> None:
        icons = ROOT / "ui_assets" / "icons"
        for name in ("window_min_light.svg", "window_close_light.svg"):
            text = (icons / name).read_text(encoding="utf-8")
            self.assertIn('fill="#718096"', text, name)
            self.assertNotIn('fill="#1f2a3d"', text, name)

    def test_desktop_file_name_matches_installed_integration_entry(self) -> None:
        from zapret_zen.app import _desktop_file_name

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            applications = root / "applications"
            applications.mkdir()
            env = {
                "HOME": str(root),
                "XDG_DATA_HOME": str(root),
                "XDG_DATA_DIRS": str(root / "usr"),
            }
            self.assertEqual(_desktop_file_name(env), "zapret-zen")

            (applications / "zapretzen.desktop").write_text(
                "[Desktop Entry]\nType=Application\n", encoding="utf-8"
            )
            self.assertEqual(_desktop_file_name(env), "zapretzen")

            (applications / "zapret-zen.desktop").write_text(
                "[Desktop Entry]\nType=Application\n", encoding="utf-8"
            )
            self.assertEqual(_desktop_file_name(env), "zapret-zen")

            system_apps = root / "usr" / "applications"
            system_apps.mkdir(parents=True)
            (system_apps / "zapret-zen.desktop").write_text(
                "[Desktop Entry]\nType=Application\n", encoding="utf-8"
            )
            (applications / "zapret-zen.desktop").unlink()
            self.assertEqual(_desktop_file_name(env), "zapret-zen")

            # A beta Homebrew install prefers its own desktop entry even when
            # a stale stable entry also exists.
            (applications / "zapret-zen.desktop").write_text(
                "[Desktop Entry]\nType=Application\n", encoding="utf-8"
            )
            (applications / "zapret-zen-beta.desktop").write_text(
                "[Desktop Entry]\nType=Application\n", encoding="utf-8"
            )
            with mock.patch(
                "zapret_zen.services.desktop_integration.preferred_desktop_id",
                return_value="zapret-zen-beta",
            ):
                self.assertEqual(_desktop_file_name(env), "zapret-zen-beta")

    def test_tray_icon_svg_is_bundled_and_solar_duotone(self) -> None:
        ui_tray = ROOT / "ui_assets" / "icons" / "tray.svg"
        src_tray = ROOT / "src" / "zapret_zen" / "assets" / "icons" / "tray.svg"
        self.assertTrue(ui_tray.is_file())
        self.assertEqual(
            ui_tray.read_text(encoding="utf-8").strip(),
            src_tray.read_text(encoding="utf-8").strip(),
        )
        text = ui_tray.read_text(encoding="utf-8")
        self.assertIn('viewBox="0 0 24 24"', text)
        self.assertIn('fill="currentColor"', text)
        self.assertIn('opacity=".5"', text)


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class TrayIconTintTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_tray_icon_uses_tray_svg_and_changes_color(self) -> None:
        from zapret_zen.ui.main_window import MainWindow

        class _Harness:
            _icons_dir = ROOT / "ui_assets" / "icons"
            _tray_icon_cache_key = None
            _tray_icon_cache = None

            @staticmethod
            def _runtime_window_icon() -> QIcon:
                return QIcon()

        harness = _Harness()
        red_icon = MainWindow._runtime_tray_icon(harness, QColor("#ff0000"))
        green_icon = MainWindow._runtime_tray_icon(harness, QColor("#00ff00"))
        self.assertFalse(red_icon.isNull())
        self.assertFalse(green_icon.isNull())

        def _dominant_color(icon: QIcon) -> tuple[int, int, int, int]:
            image = icon.pixmap(QSize(48, 48)).toImage()
            best = (0, 0, 0, 0)
            best_alpha = -1
            for y in range(image.height()):
                for x in range(image.width()):
                    c = image.pixelColor(x, y)
                    if c.alpha() > best_alpha:
                        best_alpha = c.alpha()
                        best = (c.red(), c.green(), c.blue(), c.alpha())
            return best

        r, g, b, alpha = _dominant_color(red_icon)
        self.assertGreater(alpha, 0)
        self.assertGreater(r, 200)
        self.assertLess(g, 60)
        r, g, b, alpha = _dominant_color(green_icon)
        self.assertGreater(g, 200)
        self.assertLess(r, 60)


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class WindowControlButtonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_button_is_larger_with_hover_and_press_animation(self) -> None:
        from zapret_zen.ui.window_controls import WindowControlButton

        button = WindowControlButton("close")
        button.setIcon(
            QIcon(str(ROOT / "ui_assets" / "icons" / "window_close_dark.svg"))
        )
        self.assertEqual(button.property("class"), "window")
        self.assertEqual(button.property("role"), "close")
        self.assertGreaterEqual(button.width(), 34)
        self.assertGreaterEqual(button.height(), 34)
        self.assertGreaterEqual(button.iconSize().width(), 26)
        geometry_before = button.geometry()

        button._animate("hover", 1.0, 60)
        _wait(140)
        self.assertAlmostEqual(button._hover_progress, 1.0, delta=0.02)
        self.assertEqual(button.geometry(), geometry_before)
        button._animate("press", 1.0, 40)
        _wait(100)
        self.assertAlmostEqual(button._press_progress, 1.0, delta=0.02)
        button._animate("press", 0.0, 40)
        button._animate("hover", 0.0, 60)
        _wait(160)
        self.assertAlmostEqual(button._press_progress, 0.0, delta=0.02)
        self.assertAlmostEqual(button._hover_progress, 0.0, delta=0.02)
        button.deleteLater()

    def test_window_control_css_has_no_close_border_and_bigger_hit_area(self) -> None:
        from zapret_zen.ui.theme import build_stylesheet

        css = build_stylesheet("dark", accent="#bfc3c9")
        self.assertIn("min-width: 34px;", css)
        self.assertIn("QToolButton[class=\"window\"][role=\"close\"]", css)
        self.assertNotIn(
            "QToolButton[class=\"window\"][role=\"close\"],\n"
            "QToolButton[class=\"window\"][role=\"close\"]:focus {\n"
            "    border: 1px solid",
            css,
        )

    def test_advanced_settings_and_main_titlebar_use_window_control_button(self) -> None:
        from zapret_zen.ui.advanced_settings import AdvancedSettingsWindow
        from zapret_zen.ui.main_window import MainWindow
        from zapret_zen.ui.window_controls import WindowControlButton

        window = AdvancedSettingsWindow(None, "Advanced", [("a", "A", QWidget())])
        self.assertIsInstance(window.min_button, WindowControlButton)
        self.assertIsInstance(window.close_button, WindowControlButton)
        self.assertEqual(window.close_button.role, "close")
        close_btn = MainWindow._window_btn(None, "", "close")
        min_btn = MainWindow._window_btn(None, "", "min")
        self.assertIsInstance(close_btn, WindowControlButton)
        self.assertIsInstance(min_btn, WindowControlButton)
        self.assertEqual(close_btn.role, "close")
        self.assertEqual(min_btn.role, "min")


if __name__ == "__main__":
    unittest.main(verbosity=2)
