"""Linux autostart: XDG entry creation, validation and removal."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from zapret_zen.services.autostart import AutostartManager  # noqa: E402

LINUX_ONLY = unittest.skipUnless(sys.platform.startswith("linux"), "XDG autostart is Linux-only")


class _StubLogging:
    def log(self, *args, **kwargs) -> None:
        pass


@LINUX_ONLY
class LinuxAutostartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Path(self.temp.name) / "config"
        self.env = mock.patch.dict(
            os.environ,
            {
                "XDG_CONFIG_HOME": str(self.config),
                "ZAPRET_ZEN_INSTALLED": "",
                "ZAPRET_ZEN_PACKAGE_FORMAT": "",
                "ZAPRET_ZEN_AUR_INSTALL": "",
                "ZAPRET_ZEN_APPIMAGE": "",
                "APPIMAGE": "",
                "ARGV0": "",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.manager = AutostartManager(_StubLogging())  # type: ignore[arg-type]

    @property
    def entry(self) -> Path:
        return self.config / "autostart" / "zapret-zen.desktop"

    def test_enable_writes_an_xdg_entry(self) -> None:
        self.assertTrue(self.manager.set_enabled(True))
        self.assertTrue(self.entry.is_file())
        body = self.entry.read_text(encoding="utf-8")
        self.assertIn("[Desktop Entry]", body)
        self.assertIn("--autostart-launch", body)
        self.assertIn("X-GNOME-Autostart-enabled=true", body)
        self.assertTrue(self.manager.is_enabled())

    def test_disabled_entry_is_not_reported_as_enabled(self) -> None:
        self.manager.set_enabled(True)
        self.entry.write_text(
            "[Desktop Entry]\nType=Application\nExec=/nonexistent/zapret-zen --autostart-launch\n",
            encoding="utf-8",
        )
        self.assertFalse(self.manager.is_enabled())

    def test_disable_removes_the_entry(self) -> None:
        self.manager.set_enabled(True)
        self.assertTrue(self.manager.set_enabled(False))
        self.assertFalse(self.entry.exists())
        self.assertFalse(self.manager.is_enabled())

    def test_packaged_build_uses_the_launcher(self) -> None:
        with mock.patch.dict(os.environ, {"ZAPRET_ZEN_PACKAGE_FORMAT": "deb"}):
            self.assertEqual(self.manager._linux_command(), "zapret-zen")

    def test_appimage_autostart_uses_the_image_path(self) -> None:
        image = Path(self.temp.name) / "Zapret-Zen-x86_64.AppImage"
        image.write_bytes(b"appimage")
        with mock.patch.dict(
            os.environ,
            {
                "ZAPRET_ZEN_APPIMAGE": "1",
                "ZAPRET_ZEN_PACKAGE_FORMAT": "appimage",
                "APPIMAGE": str(image),
            },
        ):
            self.assertEqual(self.manager._linux_command(), f'"{image}"')
            self.assertTrue(self.manager.set_enabled(True))
            body = self.entry.read_text(encoding="utf-8")
            self.assertIn(f'Exec="{image}" --autostart-launch', body)
            self.assertTrue(self.manager.is_enabled())

    def test_appimage_autostart_falls_back_to_argv0(self) -> None:
        image = Path(self.temp.name) / "Zapret-Zen.AppImage"
        image.write_bytes(b"appimage")
        with mock.patch.dict(
            os.environ,
            {
                "ZAPRET_ZEN_APPIMAGE": "1",
                "ZAPRET_ZEN_PACKAGE_FORMAT": "appimage",
                "ARGV0": str(image),
            },
        ):
            self.assertEqual(self.manager._linux_command(), f'"{image}"')

    def test_repair_legacy_installed_launcher_for_appimage(self) -> None:
        image = Path(self.temp.name) / "Zapret-Zen.AppImage"
        image.write_bytes(b"appimage")
        self.entry.parent.mkdir(parents=True, exist_ok=True)
        self.entry.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Exec=/nonexistent/zapret-zen --autostart-launch\n"
            "X-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
        with mock.patch.dict(
            os.environ,
            {
                "ZAPRET_ZEN_APPIMAGE": "1",
                "ZAPRET_ZEN_PACKAGE_FORMAT": "appimage",
                "APPIMAGE": str(image),
            },
        ):
            self.assertFalse(self.manager.is_enabled())
            self.assertTrue(self.manager.repair_linux_entry())
            body = self.entry.read_text(encoding="utf-8")
            self.assertIn(f'Exec="{image}" --autostart-launch', body)
            self.assertTrue(self.manager.is_enabled())

    def test_appimage_without_image_path_does_not_write_broken_launcher(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "ZAPRET_ZEN_APPIMAGE": "1",
                "ZAPRET_ZEN_PACKAGE_FORMAT": "appimage",
                "ZAPRET_ZEN_INSTALLED": "1",
            },
        ):
            self.assertEqual(self.manager._linux_command(), "")
            self.assertFalse(self.manager.set_enabled(True))
            self.assertFalse(self.entry.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
