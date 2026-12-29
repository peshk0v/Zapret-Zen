"""Stage 4: Settings / Advanced Mode functionality and theme regression tests."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

QT_ERROR: Exception | None = None
try:
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QFrame,
        QLabel,
        QLineEdit,
        QSlider,
        QTextEdit,
        QVBoxLayout,
        QWidget,
    )
except Exception as error:  # pragma: no cover - depends on environment
    QT_ERROR = error
else:
    try:
        from zapret_zen.domain.models import AppSettings
        from zapret_zen.services.autostart import (
            AUTOSTART_SETTING_KEYS,
            autostart_settings_payload,
            combined_autostart_enabled,
        )
        from zapret_zen.ui.advanced_settings import AdvancedSettingsWindow, _AdvancedContentSurface
        from zapret_zen.ui.main_window import MainWindow, _language_display_name
        from zapret_zen.ui.theme import ACCENT_PALETTE, accent_foreground, build_stylesheet
    except Exception as error:  # pragma: no cover - missing app dependencies
        QT_ERROR = error


class _SettingsWrapper:
    def __init__(self, settings: AppSettings | None = None, **values: object) -> None:
        self._settings = settings if settings is not None else AppSettings()
        for key, value in values.items():
            setattr(self._settings, key, value)
        self.updates: list[dict] = []

    def get(self) -> AppSettings:
        return self._settings

    def update(self, **changes: object) -> AppSettings:
        self.updates.append(dict(changes))
        for key, value in changes.items():
            setattr(self._settings, key, value)
        return self._settings


class _FakeAutostartManager:
    def __init__(self, enabled: bool = False, *, fail: bool = False) -> None:
        self.enabled = bool(enabled)
        self.fail = bool(fail)
        self.calls: list[bool] = []

    def is_enabled(self) -> bool:
        return self.enabled

    def set_enabled(self, enabled: bool) -> bool:
        self.calls.append(bool(enabled))
        if self.fail:
            return self.enabled
        self.enabled = bool(enabled)
        return self.enabled


class _FakeDiscordRPC:
    def __init__(self) -> None:
        self.configured: list[bool] = []
        self.stopped = 0

    def configure(self, *, enabled: bool) -> None:
        self.configured.append(bool(enabled))

    def stop(self) -> None:
        self.stopped += 1


class _AutostartHarness:
    _autostart_state_for_ui = MainWindow._autostart_state_for_ui
    _sync_autostart_entry = MainWindow._sync_autostart_entry

    def __init__(self, settings: AppSettings, manager: object, *, language: str = "en") -> None:
        self.context = SimpleNamespace(
            settings=_SettingsWrapper(settings),
            autostart=manager,
            logging=None,
            backend=None,
        )
        self.toasts: list[tuple] = []
        self._language = language

    def _t(self, ru: str, en: str | None = None) -> str:
        if en is not None:
            return ru if self._language == "ru" else en
        return ru

    def _toast_notification(self, *args) -> None:
        self.toasts.append(args)


class _SettingsPageHarness:
    _autostart_state_for_ui = MainWindow._autostart_state_for_ui
    _validate_int_text = MainWindow._validate_int_text
    _validate_zapret_fields = MainWindow._validate_zapret_fields
    _validate_tg_fields = MainWindow._validate_tg_fields
    _validate_dns_fields = MainWindow._validate_dns_fields
    _validate_mods_url = MainWindow._validate_mods_url
    _field_label = staticmethod(MainWindow._field_label)
    _hint_label = staticmethod(MainWindow._hint_label)
    _field_error_label = MainWindow._field_error_label
    _set_field_error = staticmethod(MainWindow._set_field_error)
    _qt_object_alive = MainWindow._qt_object_alive
    _settings_segment = MainWindow._settings_segment
    _current_settings_value = MainWindow._current_settings_value
    _wire_component_settings_widgets = MainWindow._wire_component_settings_widgets
    _populate_dns_preset_combo = MainWindow._populate_dns_preset_combo
    _build_dns_settings = MainWindow._build_dns_settings
    _build_tg_card_settings = MainWindow._build_tg_card_settings
    _build_zapret_card_settings = MainWindow._build_zapret_card_settings
    _build_app_settings_page = MainWindow._build_app_settings_page
    _save_settings_page = MainWindow._save_settings_page

    def __init__(self, settings: AppSettings | None = None, *, language: str = "en") -> None:
        self._language = language
        self.context = SimpleNamespace(
            settings=_SettingsWrapper(settings),
            updates=SimpleNamespace(
                install_context=SimpleNamespace(
                    managed_by_package_manager=False,
                    aur_package="",
                    package_manager_hint="",
                )
            ),
            update_backups=SimpleNamespace(estimate_total_size=lambda count: int(count) * 1024 * 1024),
            autostart=None,
            backend=None,
            logging=None,
        )
        self._components_settings_ctrl_dict: dict = {}
        self._dns_presets_cache: list[dict] = []
        self._saved_connects: list[Any] = []
        self._schedule_calls = 0
        self.pages = SimpleNamespace(widget=lambda index: None)

    def _t(self, ru: str, en: str | None = None) -> str:
        if en is not None:
            return ru if self._language == "ru" else en
        return ru

    def _attach_button_animations(self, _button) -> None:
        pass

    def _prompt_tg_proxy_connect(self) -> None:
        pass

    def _open_advanced_settings_window(self) -> None:
        pass

    def _start_tg_proxy_tuning_from_settings(self, _mode: str) -> None:
        pass

    def _schedule_settings_save(self) -> None:
        self._schedule_calls += 1

    def _components_settings_ctrl(self) -> dict:
        return self._components_settings_ctrl_dict

    def _mark_advanced_settings_dirty(self) -> None:
        pass

    def _flush_settings_save_from_components(self) -> None:
        pass

    def _toast_notification(self, *args) -> None:
        pass

    def _apply_settings_payload(self, before, payload: dict) -> None:
        self._saved_connects.append((before, dict(payload)))


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class Stage4SettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    # -- Autostart consolidation ------------------------------------------------

    def test_combined_autostart_helpers(self) -> None:
        settings = AppSettings(
            autostart_windows=True,
            start_in_tray=True,
            auto_run_components=True,
        )
        self.assertTrue(combined_autostart_enabled(settings))
        self.assertFalse(combined_autostart_enabled(settings, os_enabled=False))
        # Legacy profiles that only enabled the OS entry stay enabled rather
        # than being treated as disabled and rewritten.
        settings.start_in_tray = False
        settings.auto_run_components = False
        self.assertTrue(combined_autostart_enabled(settings))
        settings.autostart_windows = False
        self.assertFalse(combined_autostart_enabled(settings))
        self.assertEqual(
            autostart_settings_payload(True),
            {key: True for key in AUTOSTART_SETTING_KEYS},
        )
        self.assertEqual(
            autostart_settings_payload(False),
            {key: False for key in AUTOSTART_SETTING_KEYS},
        )

    def test_single_autostart_checkbox_controls_full_configuration(self) -> None:
        harness = _SettingsPageHarness()
        page, ctrl = harness._build_app_settings_page()
        page._settings_ctrl = ctrl
        self.assertNotIn("tray", ctrl)
        self.assertNotIn("auto_components", ctrl)
        self.assertFalse(any(
            frame.property("class") == "autostartGroup"
            for frame in page.findChildren(QFrame)
        ))
        autostart_boxes = [
            cb for cb in page.findChildren(QCheckBox)
            if cb.objectName() == "AutostartCheckBox" or cb.text() == "Autostart"
        ]
        self.assertEqual(len(autostart_boxes), 1)
        checkbox = autostart_boxes[0]
        self.assertFalse(checkbox.isChecked())
        self.assertFalse(any(
            "controlled together" in label.text()
            or "управляются одним переключателем" in label.text()
            for label in page.findChildren(QLabel)
        ))

        # Enabled: all three underlying startup keys are written together.
        checkbox.setChecked(True)
        harness._save_settings_page(page)
        QTest.qWait(20)
        self.assertTrue(harness._saved_connects)
        payload = harness._saved_connects[-1][1]
        for key in AUTOSTART_SETTING_KEYS:
            self.assertIs(payload.get(key), True, key)

        # Disabled: every related startup behaviour is cleared together.
        checkbox.setChecked(False)
        harness._save_settings_page(page)
        QTest.qWait(20)
        payload = harness._saved_connects[-1][1]
        for key in AUTOSTART_SETTING_KEYS:
            self.assertIs(payload.get(key), False, key)

    def test_autostart_ui_reflects_combined_and_actual_state(self) -> None:
        settings = AppSettings(
            autostart_windows=True,
            start_in_tray=True,
            auto_run_components=True,
        )
        manager = _FakeAutostartManager(enabled=True)
        harness = _AutostartHarness(settings, manager)
        self.assertTrue(harness._autostart_state_for_ui(settings))
        manager.enabled = False
        self.assertFalse(harness._autostart_state_for_ui(settings))
        settings.auto_run_components = False
        manager.enabled = True
        # The OS autostart entry is still active, so the switch stays on.
        self.assertTrue(harness._autostart_state_for_ui(settings))
        settings.autostart_windows = False
        self.assertFalse(harness._autostart_state_for_ui(settings))

        page, ctrl = _SettingsPageHarness(settings)._build_app_settings_page()
        self.assertFalse(ctrl["autostart"].isChecked())
        full = _SettingsPageHarness(
            AppSettings(autostart_windows=True, start_in_tray=True, auto_run_components=True)
        )
        _, ctrl_full = full._build_app_settings_page()
        self.assertTrue(ctrl_full["autostart"].isChecked())

    def test_unrelated_save_preserves_legacy_partial_autostart_preferences(self) -> None:
        settings = AppSettings(
            autostart_windows=True,
            start_in_tray=False,
            auto_run_components=False,
        )
        harness = _SettingsPageHarness(settings)
        page, ctrl = harness._build_app_settings_page()
        page._settings_ctrl = ctrl
        self.assertTrue(ctrl["autostart"].isChecked())
        harness._saved_connects.clear()
        harness._save_settings_page(page)
        QTest.qWait(20)
        payload = harness._saved_connects[-1][1]
        for key in AUTOSTART_SETTING_KEYS:
            self.assertNotIn(key, payload)

    def test_autostart_manager_enable_disable_and_error_rollback(self) -> None:
        settings = AppSettings()
        manager = _FakeAutostartManager(enabled=False)
        harness = _AutostartHarness(settings, manager)
        for key in AUTOSTART_SETTING_KEYS:
            setattr(settings, key, True)
        self.assertTrue(harness._sync_autostart_entry())
        self.assertEqual(manager.calls, [True])
        for key in AUTOSTART_SETTING_KEYS:
            setattr(settings, key, False)
        self.assertFalse(harness._sync_autostart_entry())
        self.assertEqual(manager.calls, [True, False])

        failing = _FakeAutostartManager(enabled=False, fail=True)
        settings2 = AppSettings(
            autostart_windows=True,
            start_in_tray=True,
            auto_run_components=True,
        )
        harness2 = _AutostartHarness(settings2, failing)
        self.assertFalse(harness2._sync_autostart_entry())
        self.assertFalse(settings2.autostart_windows)
        self.assertTrue(harness2.toasts)
        self.assertIn("enable", harness2.toasts[-1][2])

        # A failed disable must keep the settings enabled and report disable.
        settings3 = AppSettings(
            autostart_windows=True,
            start_in_tray=True,
            auto_run_components=True,
        )
        failing_disable = _FakeAutostartManager(enabled=True, fail=True)
        harness3 = _AutostartHarness(settings3, failing_disable)
        for key in AUTOSTART_SETTING_KEYS:
            setattr(settings3, key, False)
        self.assertTrue(harness3._sync_autostart_entry())
        self.assertTrue(settings3.autostart_windows)
        self.assertIn("disable", harness3.toasts[-1][2])

    # -- Settings page controls ------------------------------------------------

    def test_backup_slider_and_discord_controls_exist(self) -> None:
        page, ctrl = _SettingsPageHarness()._build_app_settings_page()
        self.assertIsInstance(ctrl.get("backup_keep"), QSlider)
        self.assertEqual(ctrl["backup_keep"].minimum(), 1)
        self.assertEqual(ctrl["backup_keep"].maximum(), 5)
        self.assertIsInstance(ctrl.get("discord_rpc"), QCheckBox)
        self.assertIsInstance(ctrl.get("tray_notifications"), QCheckBox)
        self.assertTrue(any(
            "Watching Zapret Zen" in label.text()
            for label in page.findChildren(QLabel)
        ))

    # -- DNS / Proxy validation -----------------------------------------------

    def test_dns_settings_validate_and_persist(self) -> None:
        harness = _SettingsPageHarness()
        host = QWidget()
        layout = QVBoxLayout(host)
        ctrl: dict = {}
        harness._dns_presets_cache = [
            {"id": "cloudflare", "name": "Cloudflare", "doh": "https://cloudflare-dns.com/dns-query"},
            {"id": "google", "name": "Google", "doh": "https://dns.google/dns-query"},
        ]
        harness._build_dns_settings(layout, ctrl)
        custom = ctrl["dns_custom"]
        doh = ctrl["dns_custom_doh"]
        error = ctrl["dns_custom_doh_error"]
        custom.setChecked(True)
        doh.setText("http://not-https.example")
        self.assertTrue(error.text())
        self.assertFalse(error.isHidden())

        harness._saved_connects.clear()
        page = QWidget()
        page._settings_ctrl = ctrl
        harness._save_settings_page(page)
        QTest.qWait(20)
        payload = harness._saved_connects[-1][1]
        self.assertTrue(payload["dns_custom_server"])
        self.assertNotIn("dns_custom_doh", payload)

        doh.setText("https://dns.example/dns-query")
        self.assertFalse(error.text())
        self.assertTrue(error.isHidden())
        harness._saved_connects.clear()
        harness._save_settings_page(page)
        QTest.qWait(20)
        payload = harness._saved_connects[-1][1]
        self.assertEqual(payload["dns_custom_doh"], "https://dns.example/dns-query")

    def test_proxy_settings_validate_and_persist(self) -> None:
        harness = _SettingsPageHarness()
        host = QWidget()
        layout = QVBoxLayout(host)
        ctrl: dict = {}
        harness._build_tg_card_settings(layout, ctrl)
        ctrl["tg_port"].setText("99999")
        self.assertTrue(ctrl["tg_port_error"].text())
        ctrl["tg_host"].setText("")
        self.assertTrue(ctrl["tg_host_error"].text())
        page = QWidget()
        page._settings_ctrl = ctrl
        harness._saved_connects.clear()
        harness._save_settings_page(page)
        QTest.qWait(20)
        payload = harness._saved_connects[-1][1]
        self.assertNotIn("tg_proxy_port", payload)
        self.assertNotIn("tg_proxy_host", payload)

        ctrl["tg_host"].setText("127.0.0.1")
        ctrl["tg_port"].setText("1443")
        ctrl["tg_buf"].setText("256")
        ctrl["tg_pool"].setText("4")
        ctrl["tg_dc"].setPlainText("2:149.154.167.220\n4:149.154.167.220")
        harness._saved_connects.clear()
        harness._save_settings_page(page)
        QTest.qWait(20)
        payload = harness._saved_connects[-1][1]
        self.assertEqual(payload.get("tg_proxy_host"), "127.0.0.1")
        self.assertEqual(payload.get("tg_proxy_port"), 1443)
        self.assertEqual(payload.get("tg_proxy_buf_kb"), 256)
        self.assertEqual(payload.get("tg_proxy_pool_size"), 4)

    # -- Themes / contrast -----------------------------------------------------

    def test_all_accents_in_both_themes_have_readable_selected_segments(self) -> None:
        for theme in ("light", "dark", "night", "light blue"):
            for accent in ACCENT_PALETTE:
                css = build_stylesheet(theme, accent=accent)
                self.assertIn(f"background: {accent}", css)
                self.assertIn(f"color: {accent_foreground(accent)}", css)
                if accent == "#bfc3c9":
                    for old_blue in ("#3b82f6", "#7380ff", "#4f73d9", "#3b66b0"):
                        self.assertNotIn(old_blue, css)

    def test_advanced_window_uses_central_theme_without_forced_light_text(self) -> None:
        window = AdvancedSettingsWindow(
            None,
            "Advanced Settings",
            [("zapret", "Zapret", QWidget()), ("dns", "DNS", QWidget())],
        )
        self.assertGreaterEqual(window.minimumWidth(), 860)
        self.assertGreaterEqual(window.minimumHeight(), 560)
        css = build_stylesheet("dark", accent="#bfc3c9")
        window.apply_appearance(theme="dark", accent_color="#bfc3c9", stylesheet=css)
        own_css = window.styleSheet()
        self.assertNotIn("QFrame#AdvancedSettingsFrame QWidget", own_css)
        self.assertIn("AdvancedSettingsFooter", own_css)
        self.assertIn("background: #bfc3c9", own_css)
        self.assertIn("color: #142033", own_css)
        self.assertNotIn("#3b82f6", own_css)
        self.assertFalse(hasattr(window, "sidebar_title"))
        self.assertNotIn("AdvancedSidebarTitle", own_css)
        self.assertIsInstance(window.content_surface, _AdvancedContentSurface)
        self.assertIn("QFrame#AdvancedSettingsContentSurface { background: transparent;", own_css)

    def test_russian_settings_translations_and_units(self) -> None:
        ru_path = ROOT / "src" / "zapret_zen" / "translations" / "ru.json"
        translations = json.loads(ru_path.read_text(encoding="utf-8"))
        for key in (
            "Autostart",
            "Discord Rich Presence",
            "Fake TLS domain",
            "IPSet mode",
            "WS Disorder",
            "tcp only",
        ):
            value = str(translations.get(key, ""))
            self.assertTrue(value, key)
            self.assertRegex(value, r"[А-Яа-яЁё]", key)
        self.assertEqual(translations.get("tcp + udp"), "TCP + UDP")
        self.assertEqual(_language_display_name("en", "ru"), "Английский")
        self.assertEqual(_language_display_name("ru", "ru"), "Русский")

    # -- Application payload (autostart + Discord RPC) ------------------------

    def test_apply_settings_payload_syncs_autostart_and_discord_rpc(self) -> None:
        class _PayloadHarness:
            _autostart_state_for_ui = MainWindow._autostart_state_for_ui
            _sync_autostart_entry = MainWindow._sync_autostart_entry

            def __init__(self) -> None:
                self.context = SimpleNamespace(
                    settings=_SettingsWrapper(AppSettings()),
                    autostart=_FakeAutostartManager(enabled=False),
                    discord_rpc=_FakeDiscordRPC(),
                    backend=None,
                    logging=None,
                )
                self._settings_save_revision = 0
                self._pending_settings_payload = None
                self._pages_host = None
                self.submitted: list[tuple] = []

            def _apply_theme(self) -> None:
                pass

            def _retranslate_ui(self) -> None:
                pass

            def _schedule_full_locale_theme_refresh(self) -> None:
                pass

            def _submit_backend_task(self, *args, **kwargs) -> None:
                self.submitted.append((args, kwargs))

            def _toast_notification(self, *args) -> None:
                pass

            def _t(self, ru: str, en: str | None = None) -> str:
                return en or ru

            def _apply_settings_payload(self, before, payload) -> None:
                MainWindow._apply_settings_payload(self, before, payload)

        harness = _PayloadHarness()
        before = SimpleNamespace(theme="system", language="en", accent_color="#bfc3c9", youtube_ws_mode="ws-disorder")
        payload = {
            **autostart_settings_payload(True),
            "discord_rpc_enabled": False,
        }
        harness._apply_settings_payload(before, payload)
        self.assertEqual(harness.context.autostart.calls, [True])
        self.assertTrue(harness.context.settings.get().autostart_windows)
        self.assertTrue(harness.context.settings.get().start_in_tray)
        self.assertTrue(harness.context.settings.get().auto_run_components)
        self.assertEqual(harness.context.discord_rpc.stopped, 1)
        self.assertEqual(harness.submitted[-1][0][0], "apply_settings")

        harness._apply_settings_payload(
            before,
            {**autostart_settings_payload(False), "discord_rpc_enabled": True},
        )
        self.assertEqual(harness.context.autostart.calls, [True, False])
        self.assertEqual(harness.context.discord_rpc.configured, [True])


if __name__ == "__main__":
    unittest.main()
