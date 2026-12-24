"""Linux Fix is enabled once by default on Linux and keeps manual opt-out."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from dataclasses import fields
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from zapret_zen.domain.models import AppPaths  # noqa: E402
from zapret_zen.services import platform_compat as platform  # noqa: E402
from zapret_zen.services.logging_service import LoggingManager  # noqa: E402
from zapret_zen.services.merge import MergeEngine  # noqa: E402
from zapret_zen.services.mods import ModsManager  # noqa: E402
from zapret_zen.services.settings import SettingsManager  # noqa: E402
from zapret_zen.services.storage import StorageManager  # noqa: E402

MOD_ID = "linux_hub-20260818130000"


def _paths(root: Path) -> AppPaths:
    values = {}
    for item in fields(AppPaths):
        if item.type is Path or str(item.type) == "Path":
            values[item.name] = root / item.name
    return AppPaths(**values)


class LinuxFixDefaultTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.paths = _paths(self.root)
        for directory in (
            self.paths.data_dir,
            self.paths.mods_dir,
            self.paths.cache_dir,
            self.paths.logs_dir,
            self.paths.configs_dir,
            self.paths.default_packs_dir,
            self.paths.runtime_dir,
            self.paths.merged_runtime_dir,
            self.paths.ui_assets_dir,
            self.paths.themes_dir,
            self.root / "sample_data" / "default_mods" / "Linux-Fix" / "lists",
        ):
            directory.mkdir(parents=True, exist_ok=True)
        (self.root / "sample_data" / "default_mods" / "Linux-Fix" / "mod.json").write_text(
            json.dumps(
                {
                    "schema": "zapret-zen-mod-v2",
                    "core": "zapret2",
                    "id": MOD_ID,
                    "name": "Linux Fix",
                    "version": "1.0.1",
                }
            ),
            encoding="utf-8",
        )
        (
            self.root
            / "sample_data"
            / "default_mods"
            / "Linux-Fix"
            / "lists"
            / "list-general.txt"
        ).write_text("flathub.org\ndl.flathub.org\n", encoding="utf-8")
        self.storage = StorageManager(self.paths)
        self.logging = LoggingManager(self.storage)
        with (
            mock.patch.object(SettingsManager, "_detect_system_language", return_value="en"),
            mock.patch.object(SettingsManager, "_detect_system_theme", return_value="dark"),
        ):
            self.settings = SettingsManager(self.storage)
        self.merge = MergeEngine(self.storage, self.logging, self.settings)

    def _manager(self) -> ModsManager:
        return ModsManager(self.storage, self.logging, self.merge, self.settings)

    def test_linux_enables_bundled_linux_fix_once(self) -> None:
        with mock.patch.object(platform, "IS_LINUX", True):
            manager = self._manager()
            installed = {item.id: item for item in manager.list_installed()}
            self.assertTrue(installed[MOD_ID].enabled)
            self.assertIn(MOD_ID, self.settings.get().enabled_mod_ids)
            self.assertTrue((self.paths.data_dir / "linux_default_mods.json").is_file())

            manager.set_enabled(MOD_ID, False)
            manager2 = self._manager()
            installed = {item.id: item for item in manager2.list_installed()}
            self.assertFalse(installed[MOD_ID].enabled)
            self.assertNotIn(MOD_ID, self.settings.get().enabled_mod_ids)

    def test_windows_does_not_enable_linux_fix(self) -> None:
        with mock.patch.object(platform, "IS_LINUX", False):
            manager = self._manager()
            installed = {item.id: item for item in manager.list_installed()}
            self.assertFalse(installed[MOD_ID].enabled)
            self.assertNotIn(MOD_ID, self.settings.get().enabled_mod_ids)


if __name__ == "__main__":
    unittest.main()
