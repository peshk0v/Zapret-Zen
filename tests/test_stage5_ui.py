"""Stage 5 UI checks: Solar icons, Dock sidebar, About tab and licenses."""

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
    from PySide6.QtCore import QEventLoop, QRect, QTimer
    from PySide6.QtWidgets import QApplication, QLabel
except Exception as error:  # pragma: no cover
    QT_ERROR = error


def _wait(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    QApplication.processEvents()


class SolarIconMigrationTests(unittest.TestCase):
    """Interface icons use one Solar Bold Duotone set; the user's Mods icon stays."""

    #: Brand marks and user-supplied icons are not part of the Solar interface set.
    NON_SOLAR = {"app.svg", "github.svg", "mods.svg", "mod.svg"}

    def test_interface_icons_are_solar_bold_duotone(self) -> None:
        icons_dir = ROOT / "ui_assets" / "icons"
        checked = 0
        for svg in sorted(icons_dir.glob("*.svg")):
            if svg.name in self.NON_SOLAR:
                continue
            text = svg.read_text(encoding="utf-8")
            self.assertIn('viewBox="0 0 24 24"', text, svg.name)
            self.assertIn('opacity=".5"', text, f"{svg.name} is not Solar Bold Duotone")
            checked += 1
        self.assertGreaterEqual(checked, 30)

    def test_bundled_assets_match_ui_assets_set(self) -> None:
        ui_dir = ROOT / "ui_assets" / "icons"
        pkg_dir = ROOT / "src" / "zapret_zen" / "assets" / "icons"
        for svg in sorted(pkg_dir.glob("*.svg")):
            if svg.name in {"app.svg", "mods.svg", "mod.svg"}:
                continue
            ui_svg = ui_dir / svg.name
            self.assertTrue(ui_svg.is_file(), svg.name)
            self.assertEqual(
                svg.read_text(encoding="utf-8").strip(),
                ui_svg.read_text(encoding="utf-8").strip(),
                f"{svg.name} differs between bundled and runtime icon sets",
            )

    def test_supplied_mods_icon_is_preserved(self) -> None:
        ui_mods = (ROOT / "ui_assets" / "icons" / "mods.svg").read_text(encoding="utf-8")
        pkg_mods = (
            ROOT / "src" / "zapret_zen" / "assets" / "icons" / "mods.svg"
        ).read_text(encoding="utf-8")
        # Marker from the user-supplied asset package.
        self.assertIn("M12.75 2.00098V11.2451H21.999", ui_mods)
        self.assertEqual(ui_mods, pkg_mods)
        self.assertIn("opacity=\".5\"", ui_mods)

    def test_no_legacy_icon_library_references(self) -> None:
        legacy = ("uicons", "flaticon", "float icons", "float_icons")
        scanned = [ROOT / "README.md", ROOT / "docs" / "website" / "about.html"]
        scanned += list((ROOT / "src" / "zapret_zen").rglob("*.py"))
        for path in scanned:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            for needle in legacy:
                self.assertNotIn(needle, text, f"{path} still references {needle}")


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class SidebarDockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_navigation_is_vertically_centered_and_dock_scales_do_not_shift_layout(self) -> None:
        from PySide6.QtCore import QSize, Qt
        from PySide6.QtWidgets import QVBoxLayout, QWidget

        from zapret_zen.ui.main_window import AnimatedNavButton, SidebarPanel

        sidebar = SidebarPanel()
        sidebar.resize(78, 600)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addStretch(1)
        buttons: list[AnimatedNavButton] = []
        for index in range(4):
            button = AnimatedNavButton()
            button.setProperty("class", "nav")
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setIconSize(QSize(26, 26))
            button.setText(f"item-{index}")
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
            buttons.append(button)
        sidebar.register_nav_buttons(buttons)
        layout.addStretch(1)
        bottom = QWidget()
        bottom.setFixedSize(44, 44)
        layout.addWidget(bottom, 0, Qt.AlignmentFlag.AlignHCenter)
        sidebar.show()
        QApplication.processEvents()
        buttons[0].setChecked(True)
        _wait(260)

        # Navigation group is centred in the space above the bottom shortcut.
        top = buttons[0].mapTo(sidebar, buttons[0].rect().topLeft()).y()
        last = buttons[-1].mapTo(sidebar, buttons[-1].rect().topLeft()).y()
        group_center = (top + last + buttons[-1].height()) / 2.0
        available_center = (12 + bottom.mapTo(sidebar, bottom.rect().topLeft()).y()) / 2.0
        self.assertAlmostEqual(group_center, available_center, delta=6.0)
        gaps = [
            buttons[i + 1].mapTo(sidebar, buttons[i + 1].rect().topLeft()).y()
            - (buttons[i].mapTo(sidebar, buttons[i].rect().topLeft()).y() + buttons[i].height())
            for i in range(len(buttons) - 1)
        ]
        self.assertEqual(len(set(gaps)), 1, f"uneven spacing: {gaps}")

        geometries_before = [button.geometry() for button in buttons]
        sidebar.set_dock_hover(1)
        _wait(320)
        scales = [button._icon_scale for button in buttons]
        self.assertAlmostEqual(max(scales), 1.14, delta=0.02)
        self.assertAlmostEqual(scales[1], 1.14, delta=0.02)
        self.assertGreater(scales[0], 1.08)
        self.assertGreater(scales[2], scales[3])
        self.assertEqual(
            [button.geometry() for button in buttons],
            geometries_before,
            "hover magnification shifted layout geometry",
        )
        sidebar.clear_dock_hover()
        _wait(320)
        scales_after = [button._icon_scale for button in buttons]
        self.assertAlmostEqual(scales_after[0], AnimatedNavButton.ACTIVE_SCALE, delta=0.02)
        for scale in scales_after[1:]:
            self.assertAlmostEqual(scale, 1.0, delta=0.02)
        self.assertEqual([button.geometry() for button in buttons], geometries_before)

        sidebar.hide()

    def test_resize_keeps_highlight_synced_with_active_button(self) -> None:
        from PySide6.QtCore import QSize, Qt
        from PySide6.QtWidgets import QVBoxLayout, QWidget

        from zapret_zen.ui.main_window import AnimatedNavButton, SidebarPanel

        sidebar = SidebarPanel()
        sidebar.resize(78, 600)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addStretch(1)
        buttons: list[AnimatedNavButton] = []
        for index in range(4):
            button = AnimatedNavButton()
            button.setProperty("class", "nav")
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setIconSize(QSize(26, 26))
            button.setText(f"item-{index}")
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
            buttons.append(button)
        sidebar.register_nav_buttons(buttons)
        layout.addStretch(1)
        bottom = QWidget()
        bottom.setFixedSize(44, 44)
        layout.addWidget(bottom, 0, Qt.AlignmentFlag.AlignHCenter)
        sidebar.show()
        QApplication.processEvents()

        buttons[1].setChecked(True)
        sidebar.move_highlight(buttons[1].geometry(), animated=False)
        previous = QRect(sidebar._highlight_rect)
        sidebar.resize(78, 820)
        QApplication.processEvents()
        active_rect = buttons[1].geometry()
        self.assertNotEqual(active_rect.y(), previous.y())
        self.assertEqual(sidebar._highlight_rect, active_rect)

        sidebar.hide()


class ThirdPartyCatalogTests(unittest.TestCase):
    def test_catalog_is_complete_and_verified_fields_present(self) -> None:
        from zapret_zen import third_party as tp

        names = {item.name for item in tp.PYTHON_DEPENDENCIES}
        self.assertTrue({"PySide6", "certifi", "pypresence"}.issubset(names))
        self.assertGreaterEqual(len(tp.RUST_DEPENDENCIES), 70)
        for item in tp.RUST_DEPENDENCIES:
            self.assertTrue(item.name and item.version and item.license, item.name)
        for item in (*tp.PYTHON_DEPENDENCIES, *tp.BUNDLED_COMPONENTS):
            self.assertTrue(item.authors, item.name)
            self.assertTrue(item.url, item.name)
        self.assertGreaterEqual(len(tp.LICENSE_TEXTS), 10)

    def test_license_texts_exist_in_both_locations(self) -> None:
        from zapret_zen import third_party as tp

        for _license_id, _ru, _en, filename in tp.LICENSE_TEXTS:
            for base in (ROOT / "third-party-licenses", ROOT / "ui_assets" / "licenses"):
                path = base / filename
                self.assertTrue(path.is_file(), f"{path} is missing")
                self.assertGreater(path.stat().st_size, 500, f"{path} looks empty")

    def test_solar_attribution_meets_cc_by_requirements(self) -> None:
        from zapret_zen import third_party as tp

        text = tp.SOLAR_ATTRIBUTION_RU + " " + tp.SOLAR_ATTRIBUTION_EN
        for needle in ("480 Design", "https://icons.d2studio.dev/", "CC BY 4.0"):
            self.assertIn(needle, text)
        self.assertIn("https://creativecommons.org/licenses/by/4.0/", text)
        self.assertIn("Изменения", tp.SOLAR_ATTRIBUTION_RU)
        self.assertIn("Changes", tp.SOLAR_ATTRIBUTION_EN)


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class AboutAndSystemTabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_fork_notice_is_removed_from_source(self) -> None:
        source = (ROOT / "src" / "zapret_zen" / "ui" / "main_window.py").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("является форком", source)
        self.assertNotIn("является форк-версией", source)
        self.assertNotIn("fork version of Zapret-Hub", source)

    def test_about_tab_is_built_in_advanced_mode(self) -> None:
        try:
            from zapret_zen.bootstrap import bootstrap_application, build_startup_snapshot
            from zapret_zen.services import translation as tr
            from zapret_zen.ui.main_window import MainWindow
        except Exception as error:  # pragma: no cover
            self.skipTest(f"MainWindow is unavailable: {error}")

        context = bootstrap_application()
        previous = (
            context.settings.get().theme,
            context.settings.get().language,
        )
        try:
            tr.set_language("en")
            context.settings.update(language="en", theme="dark")
            snapshot = build_startup_snapshot(context)
            if context.backend is not None:
                context.backend = None
            window = MainWindow(
                context,
                launch_hidden=False,
                startup_show_onboarding=False,
                startup_snapshot=snapshot if isinstance(snapshot, dict) else None,
                skip_autosettings=True,
            )
            try:
                window._submit_backend_task = lambda *args, **kwargs: None
                window._submit_backend_call = lambda *args, **kwargs: None
                labels = window._advanced_settings_labels()
                self.assertIn("about", labels)
                window._build_advanced_settings_window()
                advanced = window._advanced_settings_window
                self.assertIsNotNone(advanced)
                self.assertIn("about", advanced._keys)
                advanced.show_page("about")
                self.assertEqual(advanced.current_key, "about")
                about_page = advanced.page("about")
                self.assertIsNotNone(about_page)
                labels_text = [label.text() for label in about_page.findChildren(QLabel)]
                joined = "\n".join(labels_text)
                self.assertIn("Zapret-Zen", joined)
                self.assertIn("Solar Icons", joined)
                self.assertIn("480 Design", joined)
                self.assertIn("CC BY 4.0", joined)
                license_view = about_page.findChild(
                    __import__("PySide6.QtWidgets", fromlist=["QPlainTextEdit"]).QPlainTextEdit,
                    "AboutLicenseText",
                )
                self.assertIsNotNone(license_view)
                self.assertGreater(len(license_view.toPlainText()), 500)

                system_page = advanced.page("system")
                self.assertIsNotNone(system_page)
                system_text = "\n".join(
                    label.text() for label in system_page.findChildren(QLabel)
                )
                self.assertNotIn("форк", system_text.lower())
                self.assertNotIn("fork version", system_text.lower())
            finally:
                advanced = getattr(window, "_advanced_settings_window", None)
                if advanced is not None:
                    advanced.hide()
                window.hide()
        finally:
            context.settings.update(theme=previous[0], language=previous[1])
            # bootstrap_application() loads the theme registry from disk; reset
            # it so later tests in the same process use the live templates.
            try:
                from zapret_zen.ui import theme as theme_module

                theme_module._THEME_REGISTRY.clear()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
