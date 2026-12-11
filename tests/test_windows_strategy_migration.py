from __future__ import annotations

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

try:
    import certifi  # noqa: F401
except ImportError:
    certifi = types.ModuleType("certifi")
    certifi.where = lambda: ""
    sys.modules["certifi"] = certifi

if "zapret_zen.ui.theme" not in sys.modules:
    theme = types.ModuleType("zapret_zen.ui.theme")
    theme.ensure_theme_files = lambda *args, **kwargs: None
    sys.modules["zapret_zen.ui.theme"] = theme

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen.domain import AppSettings  # noqa: E402
from zapret_zen.services import platform_compat as platform  # noqa: E402
from zapret_zen.services.settings import SettingsManager  # noqa: E402


class WindowsStrategyMigrationTests(unittest.TestCase):
    def _manager(self, data_dir: Path, selected: str) -> SettingsManager:
        manager = object.__new__(SettingsManager)
        manager.storage = types.SimpleNamespace(paths=types.SimpleNamespace(data_dir=data_dir))
        manager._settings = AppSettings(
            selected_zapret_general=selected,
            general_autotest_done=True,
        )
        manager._on_save_callbacks = []
        return manager

    def test_drops_translated_windows_strategy_on_linux(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), "windows-strategies|general (ALT14).bat")
            with mock.patch.object(platform, "IS_LINUX", True), mock.patch.object(
                SettingsManager, "update"
            ) as update:
                manager._migrate_linux_windows_strategy()
            update.assert_called_once_with(
                selected_zapret_general="", general_autotest_done=False
            )

    def test_keeps_native_strategy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), "base|general.bat")
            with mock.patch.object(platform, "IS_LINUX", True), mock.patch.object(
                SettingsManager, "update"
            ) as update:
                manager._migrate_linux_windows_strategy()
            update.assert_not_called()

    def test_drops_a_windows_strategy_even_when_the_old_marker_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / SettingsManager.WINDOWS_STRATEGY_MIGRATION
            marker.write_text("1\n", encoding="utf-8")
            manager = self._manager(Path(tmp), "windows-strategies|general (ALT14).bat")
            with mock.patch.object(platform, "IS_LINUX", True), mock.patch.object(
                SettingsManager, "update"
            ) as update:
                manager._migrate_linux_windows_strategy()
            update.assert_called_once_with(
                selected_zapret_general="", general_autotest_done=False
            )

    def test_windows_is_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), "windows-strategies|general (ALT14).bat")
            with mock.patch.object(platform, "IS_LINUX", False), mock.patch.object(
                SettingsManager, "update"
            ) as update:
                manager._migrate_linux_windows_strategy()
            update.assert_not_called()


if __name__ == "__main__":
    unittest.main()
