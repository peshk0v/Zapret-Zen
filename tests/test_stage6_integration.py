"""Stage 6 integration checks: themes, typography, assets, RPC and dashboard."""

from __future__ import annotations

import os
import sys
import threading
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
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication
except Exception as error:  # pragma: no cover
    QT_ERROR = error


def _relative_luminance(color: QColor) -> float:
    channels = []
    for value in (color.redF(), color.greenF(), color.blueF()):
        channels.append(value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast(first: str, second: str) -> float:
    l1 = _relative_luminance(QColor(first))
    l2 = _relative_luminance(QColor(second))
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


@unittest.skipIf(QT_ERROR is not None, f"Qt is unavailable: {QT_ERROR}")
class ThemeConsistencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_all_theme_accent_pairs_use_central_tokens(self) -> None:
        from zapret_zen.ui.design_system import build_application_palette
        from zapret_zen.ui.theme import ACCENT_PALETTE, build_stylesheet, resolve_design_tokens

        for theme in ("dark", "light", "night", "light blue"):
            for accent in ACCENT_PALETTE:
                tokens = resolve_design_tokens(theme, accent)
                css = build_stylesheet(theme, accent=accent)
                self.assertEqual(tokens.accent, accent)
                self.assertIn(tokens.accent, css, f"{theme}/{accent}")
                self.assertIn(f"color: {tokens.accent_fg}", css, f"{theme}/{accent}")
                self.assertIn("QSlider::sub-page:horizontal", css)
                self.assertIn("QSlider::handle:horizontal", css)
                self.assertNotIn("__ACCENT", css)

                palette = build_application_palette(theme, accent)
                self.assertEqual(
                    palette.color(QPalette.ColorRole.Highlight).name(),
                    accent,
                    f"{theme}/{accent}",
                )
                self.assertEqual(
                    palette.color(QPalette.ColorRole.HighlightedText).name(),
                    tokens.accent_fg,
                    f"{theme}/{accent}",
                )

    def test_gray_accent_has_no_blue_leak_and_readable_selected_text(self) -> None:
        from zapret_zen.ui.theme import build_stylesheet, resolve_design_tokens

        for theme in ("dark", "light", "night", "light blue"):
            tokens = resolve_design_tokens(theme, "#bfc3c9")
            css = build_stylesheet(theme, accent="#bfc3c9")
            self.assertEqual(tokens.accent, "#bfc3c9")
            for old_blue in ("#3b82f6", "#7380ff", "#4f73d9", "#3b66b0", "#5f6cf7", "#4551cb"):
                self.assertNotIn(old_blue, css, f"{theme} still contains {old_blue}")
            # Slider track and handle must follow the gray accent, not Fusion blue.
            slider_part = css.split("QSlider::sub-page:horizontal", 1)[1].split("}", 1)[0]
            self.assertIn("#bfc3c9", slider_part)
            handle_part = css.split("QSlider::handle:horizontal", 1)[1].split("}", 1)[0]
            self.assertIn("#bfc3c9", handle_part)
            # Primary/checked button text must be readable on the gray accent.
            self.assertEqual(tokens.accent_fg, "#142033")
            self.assertGreaterEqual(_contrast(tokens.accent, tokens.accent_fg), 4.5)

    def test_disabled_controls_use_neutral_tokens(self) -> None:
        from zapret_zen.ui.theme import build_stylesheet

        css = build_stylesheet("dark", accent="#bfc3c9")
        for selector in (
            'QPushButton[class="primary"]:disabled',
            'QPushButton[class="settingsSegment"]:disabled',
            'QPushButton[class="routingModeButton"]:disabled',
            'QToolButton[class="serviceToggle"]:disabled',
            'QToolButton[class="modToggle"]:disabled',
        ):
            self.assertIn(selector, css)
            block = css.split(selector, 1)[1].split("}", 1)[0]
            self.assertNotIn("__ACCENT__", block)
            self.assertIn("color:", block)

    def test_palette_sets_neutral_3d_roles(self) -> None:
        from zapret_zen.ui.design_system import build_application_palette

        palette = build_application_palette("dark", "#bfc3c9")
        self.assertTrue(palette.color(QPalette.ColorRole.Light).isValid())
        self.assertTrue(palette.color(QPalette.ColorRole.Midlight).isValid())
        self.assertTrue(palette.color(QPalette.ColorRole.Dark).isValid())
        self.assertNotEqual(palette.color(QPalette.ColorRole.Mid).name(), "#3b82f6")


@unittest.skipIf(QT_ERROR is not None, f"Qt is unavailable: {QT_ERROR}")
class TypographyAndDashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_application_font_is_bundled_jetbrains_mono(self) -> None:
        from zapret_zen.ui import typography
        from zapret_zen.ui.theme import build_stylesheet

        families = typography.apply_application_typography(self.app, ROOT / "ui_assets")
        self.assertEqual(families.body, typography.BODY_FONT_FAMILY)
        self.assertEqual(families.heading, typography.HEADING_FONT_FAMILY)
        self.assertEqual(self.app.font().family(), typography.BODY_FONT_FAMILY)
        css = build_stylesheet("dark", accent="#bfc3c9")
        self.assertIn(f'font-family: "{typography.BODY_FONT_FAMILY}"', css)
        self.assertIn(f'font-family: "{typography.HEADING_FONT_FAMILY}"', css)

    def test_dashboard_spinner_uses_animated_svg_and_accent(self) -> None:
        from zapret_zen.ui.main_window import DashboardLoadingSpinner

        spinner = DashboardLoadingSpinner()
        spinner.set_accent_color("#bfc3c9")
        self.assertEqual(spinner._accent.name(), "#bfc3c9")
        self.assertIsNotNone(spinner._renderer)
        self.assertTrue(spinner._renderer.isValid())
        spinner.set_running(True)
        self.assertTrue(spinner.isRunning())
        spinner.set_running(False)
        self.assertFalse(spinner.isRunning())
        spinner.deleteLater()

    def test_dashboard_status_row_uses_accent_error_and_disabled_tokens(self) -> None:
        from zapret_zen.ui.main_window import DashboardStatusRow
        from zapret_zen.ui.theme import resolve_design_tokens

        from PySide6.QtWidgets import QSizePolicy

        tokens = resolve_design_tokens("dark", "#bfc3c9")
        row = DashboardStatusRow("zapret")
        self.assertEqual(
            row.state_label.sizePolicy().horizontalPolicy(),
            QSizePolicy.Policy.Ignored,
        )
        row.set_theme_tokens(tokens)
        row.set_component("Zapret", "active", "ACTIVE")
        before = row.minimumSizeHint().width()
        row.set_component("Zapret", "active", "LOADING...")
        self.assertEqual(row.minimumSizeHint().width(), before)
        self.assertEqual(row.status, "active")
        self.assertEqual(row.state_label._text_color.name(), QColor(tokens.accent_text).name())
        row.set_component("Zapret", "error", "ERROR")
        self.assertEqual(row.state_label._text_color.name(), QColor(tokens.error).name())
        self.assertIn(tokens.error, row.symbol_label.styleSheet())
        row.set_component("Zapret", "disabled", "DISABLED")
        self.assertEqual(row.state_label._text_color.name(), QColor(tokens.text_subtle).name())
        row.deleteLater()


class AssetAndPackagingTests(unittest.TestCase):
    def test_service_icons_are_local_pngs_and_exist(self) -> None:
        from zapret_zen.services.service_catalog import SERVICE_PRESETS

        icon_dir = ROOT / "ui_assets" / "service_icons"
        self.assertEqual(list(icon_dir.glob("*.svg")), [], "legacy SVG service icons remain")
        for preset in SERVICE_PRESETS:
            icon = str(getattr(preset, "icon_file", "") or "")
            self.assertTrue(icon.lower().endswith(".png"), f"{preset.id}: {icon}")
            self.assertTrue((icon_dir / icon).is_file(), f"missing icon for {preset.id}: {icon}")

    def test_mod_and_category_assets_exist(self) -> None:
        from zapret_zen.services.service_catalog import SERVICE_CATEGORIES

        icons_dir = ROOT / "ui_assets" / "icons"
        for category in SERVICE_CATEGORIES:
            icon = str(getattr(category, "icon_file", "") or "")
            self.assertTrue((icons_dir / icon).is_file(), f"missing category icon: {icon}")
        for name in ("mod.svg", "mods.svg", "status_loading.svg", "tray.svg"):
            self.assertTrue((icons_dir / name).is_file(), f"missing asset: {name}")
        self.assertTrue((ROOT / "ui_assets" / "service_icons" / "mods.png").is_file())

    def test_fonts_and_linux_bundle_package_ui_assets(self) -> None:
        fonts_dir = ROOT / "ui_assets" / "fonts"
        for name in (
            "JetBrainsMono-Regular.ttf",
            "JetBrainsMono-Medium.ttf",
            "JetBrainsMono-Bold.ttf",
            "JetBrainsMono-Italic.ttf",
            "SpaceGrotesk[wght].ttf",
        ):
            self.assertTrue((fonts_dir / name).is_file(), f"missing font: {name}")
        bundle_script = (ROOT / "scripts" / "build_linux_bundle.sh").read_text(encoding="utf-8")
        self.assertIn("--include-data-dir=ui_assets=ui_assets", bundle_script)
        package_script = (ROOT / "scripts" / "package_linux.py").read_text(encoding="utf-8")
        self.assertIn("ui_assets", package_script)


class HardcodedBlueRegressionTests(unittest.TestCase):
    def test_ui_sources_have_no_legacy_blue_overrides(self) -> None:
        files = (
            "main_window.py",
            "advanced_settings.py",
            "mods_view.py",
            "services_view.py",
            "window_controls.py",
            "service_card_base.py",
            "smart_autoselect_chart.py",
        )
        forbidden = (
            "#3b82f6", "#4f73b3", "#24304a", "#90a1c2", "#b8c7e0",
            "#d9e3f1", "#2a3340", "#2a3342", "#e5edf8", "#c9d6eb",
            "#2f4467", "#c7d4ea", "#bfd2f0", "#37507e", "#35517f",
            "#dbe5fb", "#10233d", "#19263f", "#151f33",
        )
        for filename in files:
            source = (ROOT / "src" / "zapret_zen" / "ui" / filename).read_text(encoding="utf-8")
            for value in forbidden:
                self.assertNotIn(value, source.lower(), f"{filename} still has {value}")


class DiscordRPCReconnectTests(unittest.TestCase):
    def test_rpc_reconnects_after_failed_refresh(self) -> None:
        from zapret_zen.services import discord_rpc as module

        service = module.DiscordRPCService()
        service._running = True
        connects: list[int] = []

        class _Rpc:
            def close(self) -> None:
                pass

        def _connect():
            connects.append(1)
            return _Rpc()

        calls = {"count": 0}
        stop = threading.Event()

        def _set_activity(rpc, detail=None, state=None) -> bool:
            calls["count"] += 1
            if calls["count"] == 1:
                return True  # initial presence
            if calls["count"] == 2:
                return False  # Discord dropped the presence
            stop.set()
            return True

        service._connect = _connect  # type: ignore[method-assign]
        service._set_activity = _set_activity  # type: ignore[method-assign]
        service._wait_refresh = lambda stop_event, timeout: None  # type: ignore[method-assign]
        with mock.patch.object(module, "_REFRESH_SECONDS", 0.001):
            service._run(stop)
        self.assertGreaterEqual(len(connects), 2)
        self.assertGreaterEqual(calls["count"], 3)

    def test_stop_clears_presence_state(self) -> None:
        from zapret_zen.services import discord_rpc as module

        service = module.DiscordRPCService()
        service._running = True
        service._last_presence = (module.RPC_DETAIL, "Active")
        service.stop()
        self.assertFalse(service.is_running)
        self.assertIsNone(service.last_presence)


if __name__ == "__main__":
    unittest.main()
