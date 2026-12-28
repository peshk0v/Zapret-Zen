"""Centralized typography, theme tokens and application palette tests."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

QT_ERROR: Exception | None = None
try:
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication
except Exception as error:  # pragma: no cover
    QT_ERROR = error


@unittest.skipIf(QT_ERROR is not None, f"Qt is unavailable: {QT_ERROR}")
class DesignSystemTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_bundled_fonts_are_present_and_loaded(self) -> None:
        from zapret_zen.ui.typography import (
            HEADING_FONT_FAMILY,
            BODY_FONT_FAMILY,
            load_bundled_fonts,
        )

        fonts_dir = ROOT / "ui_assets" / "fonts"
        self.assertTrue((fonts_dir / "JetBrainsMono-Regular.ttf").is_file())
        self.assertTrue((fonts_dir / "SpaceGrotesk[wght].ttf").is_file())
        families = load_bundled_fonts(ROOT / "ui_assets")
        self.assertEqual(families.body, BODY_FONT_FAMILY)
        self.assertEqual(families.heading, HEADING_FONT_FAMILY)

    def test_stylesheet_uses_bundled_fonts_and_slider_styles(self) -> None:
        from zapret_zen.ui.theme import build_stylesheet

        css = build_stylesheet("dark", accent="#bfc3c9")
        self.assertIn('font-family: "JetBrains Mono"', css)
        self.assertIn('font-family: "Space Grotesk"', css)
        self.assertIn("QSlider::sub-page:horizontal", css)
        self.assertIn("QSlider::handle:horizontal", css)
        self.assertIn("QRadioButton::indicator", css)
        self.assertNotIn("__ACCENT__", css)
        self.assertNotIn("__CHECK_ICON__", css)
        self.assertNotIn("__COMBO_ARROW__", css)

    def test_gray_accent_dark_theme_is_gray_with_readable_text(self) -> None:
        from zapret_zen.ui.theme import (
            build_stylesheet,
            resolve_design_tokens,
        )

        tokens = resolve_design_tokens("dark", "#bfc3c9")
        self.assertEqual(tokens.accent, "#bfc3c9")
        self.assertEqual(tokens.accent_fg, "#142033")
        self.assertTrue(tokens.is_light is False)
        css = build_stylesheet("dark", accent="#bfc3c9")
        self.assertIn("background: #bfc3c9", css)
        self.assertIn("color: #142033", css)
        # The old gray-theme bug darkened the accent to 35% and paired it with
        # gray text; no old hardcoded blue values should leak into grey CSS.
        for old_blue in ("#7380ff", "#4f73d9", "#3b66b0", "#5f6cf7", "#4551cb"):
            self.assertNotIn(old_blue, css)

    def test_accent_changes_update_stylesheet_and_palette(self) -> None:
        from zapret_zen.ui.design_system import build_application_palette
        from zapret_zen.ui.theme import build_stylesheet

        gray_css = build_stylesheet("dark", accent="#bfc3c9")
        blue_css = build_stylesheet("dark", accent="#3b82f6")
        self.assertNotEqual(gray_css, blue_css)
        self.assertIn("#3b82f6", blue_css)
        self.assertNotIn("#3b82f6", gray_css)

        palette = build_application_palette("dark", "#bfc3c9")
        self.assertEqual(
            palette.color(QPalette.ColorRole.Highlight).name(),
            "#bfc3c9",
        )
        self.assertEqual(
            palette.color(QPalette.ColorRole.HighlightedText).name(),
            "#142033",
        )
        blue_palette = build_application_palette("dark", "#3b82f6")
        self.assertEqual(
            blue_palette.color(QPalette.ColorRole.Highlight).name(),
            "#3b82f6",
        )

    def test_all_palette_accents_have_readable_foreground(self) -> None:
        from zapret_zen.ui.theme import ACCENT_PALETTE, accent_foreground, resolve_design_tokens

        def _luminance(hex_color: str) -> float:
            from PySide6.QtGui import QColor

            c = QColor(hex_color)
            channels = []
            for channel in (c.redF(), c.greenF(), c.blueF()):
                channels.append(channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4)
            return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

        for accent in ACCENT_PALETTE:
            fg = accent_foreground(accent)
            l1 = _luminance(accent)
            l2 = _luminance(fg)
            ratio = (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)
            self.assertGreaterEqual(ratio, 3.0, f"{accent} on {fg} ratio={ratio}")
            for theme in ("dark", "light", "night", "light blue"):
                tokens = resolve_design_tokens(theme, accent)
                self.assertEqual(tokens.accent, accent)
                self.assertEqual(tokens.accent_fg, fg)


if __name__ == "__main__":
    unittest.main()
