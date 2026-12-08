from __future__ import annotations

import gzip
import hashlib
import io
import sys
import tarfile
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

# The service layer must stay importable without the optional runtime deps of
# a packaged build: storage only needs the theme helper, and the update client
# only needs certifi for TLS verification (not exercised here).
try:
    import certifi  # noqa: F401
except ImportError:
    certifi = types.ModuleType("certifi")
    certifi.where = lambda: ""
    sys.modules["certifi"] = certifi

try:
    from zapret_zen.ui import theme as _theme  # noqa: F401
except Exception:  # PySide6 is optional for the service layer
    theme = types.ModuleType("zapret_zen.ui.theme")
    theme.ensure_theme_files = lambda *args, **kwargs: None
    sys.modules["zapret_zen.ui.theme"] = theme

from zapret_zen.services import install_method, linux_install, updates
from zapret_zen.services.install_method import (
    AUR_MARKER_NAME,
    DEB_MARKER_NAME,
    InstallContext,
    InstallMethod,
    asset_matches,
    detect_install_context,
    expected_asset_name,
    normalize_channel,
    package_install_commands,
    parse_sha256sums,
    select_release_asset,
    verify_sha256_file,
)


class DetectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.addCleanup(self._temp.cleanup)
        # `/usr/share/zapret-zen` may hold real package markers on a developer
        # machine; point the shared lookup at an empty directory so detection
        # tests only see the fixtures they create.
        marker_patch = mock.patch.object(
            install_method, "MARKER_DIR", self.root / "_shared_markers"
        )
        marker_patch.start()
        self.addCleanup(marker_patch.stop)

    def _context(self, env: dict[str, str] | None = None) -> InstallContext:
        return detect_install_context(
            install_root=self.root,
            executable=self.root / "zapret-zen",
            os_name="linux",
            env=env or {},
            machine="x86_64",
            use_native=False,
        )

    def test_windows_is_detected_from_the_os_name(self) -> None:
        context = detect_install_context(
            install_root=self.root,
            executable=self.root / "zapret_zen.exe",
            os_name="windows",
            env={},
            use_native=False,
        )
        self.assertIs(context.method, InstallMethod.WINDOWS)
        self.assertFalse(context.managed_by_package_manager)
        self.assertFalse(context.requires_elevation)

    def test_aur_marker_disables_the_in_app_updater(self) -> None:
        (self.root / AUR_MARKER_NAME).write_text(
            "pkgname=zapret-zen-beta-bin\n", encoding="utf-8"
        )
        context = detect_install_context(
            install_root=self.root,
            executable=self.root / "zapret-zen",
            os_name="linux",
            env={},
            machine="x86_64",
            use_native=False,
        )
        self.assertIs(context.method, InstallMethod.LINUX_AUR)
        self.assertTrue(context.managed_by_package_manager)
        self.assertFalse(context.self_update_allowed)
        self.assertEqual(context.aur_package, "zapret-zen-beta-bin")
        self.assertIn("yay -Syu", context.package_manager_hint)
        self.assertIn("AUR", context.block_reason)

    def test_deb_marker_and_env_override(self) -> None:
        (self.root / DEB_MARKER_NAME).write_text("format=deb\n", encoding="utf-8")
        self.assertIs(self._context().method, InstallMethod.LINUX_DEB)

        context = detect_install_context(
            install_root=self.root,
            executable=self.root / "zapret-zen",
            os_name="linux",
            env={"ZAPRET_ZEN_PACKAGE_FORMAT": "rpm"},
            use_native=False,
        )
        self.assertIs(context.method, InstallMethod.LINUX_RPM)

    def test_tar_gz_is_the_fallback(self) -> None:
        self.assertIs(self._context().method, InstallMethod.LINUX_TAR_GZ)

    def test_channel_aliases(self) -> None:
        self.assertEqual(normalize_channel("release"), "stable")
        self.assertEqual(normalize_channel("stable"), "stable")
        self.assertEqual(normalize_channel("prerelease"), "beta")
        self.assertEqual(normalize_channel("beta"), "beta")


class AssetTests(unittest.TestCase):
    def test_release_asset_names_follow_the_workflow(self) -> None:
        self.assertEqual(
            expected_asset_name(InstallMethod.WINDOWS, "x86_64", "3.0"),
            "zapret_zen_3.0_portable_win_x64.zip",
        )
        self.assertEqual(
            expected_asset_name(InstallMethod.LINUX_DEB, "x86_64", "3.0"),
            "zapret-zen-v3.0-linux-x86_64.deb",
        )
        self.assertEqual(
            expected_asset_name(InstallMethod.LINUX_TAR_GZ, "aarch64", "3.0b1"),
            "zapret-zen-v3.0b1-linux-aarch64.tar.gz",
        )
        self.assertEqual(expected_asset_name(InstallMethod.LINUX_AUR, "x86_64", "3.0"), "")

    def test_asset_matching_ignores_other_platforms(self) -> None:
        self.assertTrue(
            asset_matches("zapret_zen_3.0_portable_win_x64.zip", InstallMethod.WINDOWS, "x86_64")
        )
        self.assertFalse(
            asset_matches("zapret_zen_3.0_portable_win_arm64.zip", InstallMethod.WINDOWS, "x86_64")
        )
        self.assertTrue(
            asset_matches("zapret-zen-v3.0-linux-x86_64.rpm", InstallMethod.LINUX_RPM, "x86_64")
        )
        self.assertFalse(
            asset_matches("zapret-zen-v3.0-linux-x86_64.deb", InstallMethod.LINUX_RPM, "x86_64")
        )
        self.assertTrue(
            asset_matches("zapret-zen-v3.0-linux-amd64.deb", InstallMethod.LINUX_DEB, "x86_64")
        )
        self.assertFalse(asset_matches("SHA256SUMS.txt", InstallMethod.LINUX_DEB, "x86_64"))

    def test_select_release_asset_returns_the_platform_file(self) -> None:
        assets = [
            {"name": "zapret_zen_3.0_portable_win_x64.zip", "browser_download_url": "win"},
            {"name": "zapret-zen-v3.0-linux-x86_64.deb", "browser_download_url": "deb"},
            {"name": "zapret-zen-v3.0-linux-x86_64.rpm", "browser_download_url": "rpm"},
            {"name": "zapret-zen-v3.0-linux-x86_64.tar.gz", "browser_download_url": "tar"},
        ]
        self.assertEqual(
            select_release_asset(assets, InstallMethod.LINUX_DEB, "x86_64")["browser_download_url"],
            "deb",
        )
        self.assertEqual(
            select_release_asset(assets, InstallMethod.LINUX_RPM, "x86_64")["browser_download_url"],
            "rpm",
        )
        self.assertEqual(
            select_release_asset(assets, InstallMethod.LINUX_TAR_GZ, "x86_64")["browser_download_url"],
            "tar",
        )
        self.assertIsNone(select_release_asset(assets, InstallMethod.LINUX_AUR, "x86_64"))

    def test_sha256sums_parsing_and_verification(self) -> None:
        payload = b"update"
        digest = hashlib.sha256(payload).hexdigest()
        text = f"{digest}  zapret-zen-v3.0-linux-x86_64.deb\n"
        self.assertEqual(
            parse_sha256sums(text, "zapret-zen-v3.0-linux-x86_64.deb"), digest
        )
        self.assertEqual(parse_sha256sums(text, "missing.deb"), "")
        with tempfile.NamedTemporaryFile(delete=False) as stream:
            stream.write(payload)
            path = Path(stream.name)
        try:
            self.assertTrue(verify_sha256_file(path, digest))
            self.assertFalse(verify_sha256_file(path, "a" * 64))
        finally:
            path.unlink()

    def test_install_commands_respect_the_available_tools(self) -> None:
        commands = package_install_commands(
            InstallMethod.LINUX_DEB,
            "/tmp/update.deb",
            available=["pkexec", "apt-get", "dpkg"],
            elevated=True,
        )
        self.assertEqual(
            commands[0], ["pkexec", "apt-get", "install", "-y", "/tmp/update.deb"]
        )
        self.assertEqual(commands[1], ["pkexec", "dpkg", "-i", "/tmp/update.deb"])
        commands = package_install_commands(
            InstallMethod.LINUX_RPM,
            "/tmp/update.rpm",
            available=["dnf"],
            elevated=False,
        )
        self.assertEqual(commands[0], ["dnf", "install", "-y", "/tmp/update.rpm"])


class VersionOrderingTests(unittest.TestCase):
    def test_patch_and_beta_suffixes_are_ordered(self) -> None:
        key = updates.UpdatesManager._version_key
        self.assertGreater(key("2.2p1"), key("2.2"))
        self.assertGreater(key("2.2p2"), key("2.2p1"))
        self.assertLess(key("3.0b1"), key("3.0"))
        self.assertGreater(key("3.0b2"), key("3.0b1"))
        self.assertLess(key("3.0b2"), key("3.0"))


class TarArchiveTests(unittest.TestCase):
    def _archive(self, root: Path, unsafe: bool = False) -> Path:
        path = root / "update.tar.gz"
        with tarfile.open(path, mode="w:gz") as archive:
            data = b"#!/bin/sh\n"
            info = tarfile.TarInfo("zapret-zen-3.0-linux-x86_64/zapret-zen")
            info.size = len(data)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(data))
            if unsafe:
                bad = tarfile.TarInfo("../escape")
                bad.size = 1
                archive.addfile(bad, io.BytesIO(b"x"))
        return path

    def test_valid_archive_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = self._archive(Path(tmp))
            self.assertEqual(
                linux_install.validate_tar_archive(archive),
                "zapret-zen-3.0-linux-x86_64",
            )

    def test_traversal_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = self._archive(Path(tmp), unsafe=True)
            with self.assertRaises(ValueError):
                linux_install.validate_tar_archive(archive)


class AurUpdateTests(unittest.TestCase):
    def _manager(self, method: InstallMethod) -> updates.UpdatesManager:
        root = Path(tempfile.mkdtemp(prefix="zapret-zen-aur-test-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        context = InstallContext(
            method=method,
            install_root=root,
            executable=root / "zapret-zen",
            target_arch="x86_64",
            aur_package="zapret-zen-bin" if method is InstallMethod.LINUX_AUR else "",
            elevation_tool="/usr/bin/pkexec",
        )
        storage = SimpleNamespace(
            paths=SimpleNamespace(install_root=root, cache_dir=root / "cache"),
            write_json=lambda *args, **kwargs: None,
            read_json=lambda *args, **kwargs: None,
        )
        logging = SimpleNamespace(log=lambda *args, **kwargs: None)
        return updates.UpdatesManager(storage, logging, install_context=context)

    def test_aur_prepare_and_launch_are_blocked(self) -> None:
        manager = self._manager(InstallMethod.LINUX_AUR)
        with self.assertRaises(updates.UpdateManagedByPackageManager):
            manager.prepare_update({"asset_name": "x", "asset_url": "https://x"})
        with self.assertRaises(updates.UpdateManagedByPackageManager):
            manager.launch_update({"kind": "package"})
        with self.assertRaises(updates.UpdateManagedByPackageManager):
            manager.prepare_local_update("/tmp/whatever.deb")

    def test_deb_launch_runs_the_package_manager_and_relaunch(self) -> None:
        manager = self._manager(InstallMethod.LINUX_DEB)
        with mock.patch.object(
            linux_install, "run_package_install", return_value={"mode": "installed"}
        ) as run, mock.patch.object(
            linux_install, "spawn_relaunch", return_value=123
        ) as relaunch:
            result = manager.launch_update(
                {
                    "kind": "package",
                    "install_method": "linux_deb",
                    "package_path": "/tmp/update.deb",
                }
            )
        run.assert_called_once()
        relaunch.assert_called_once()
        self.assertEqual(result["relaunch_pid"], 123)

    def test_tar_launch_starts_the_detached_helper(self) -> None:
        manager = self._manager(InstallMethod.LINUX_TAR_GZ)
        with mock.patch.object(
            linux_install, "spawn_tar_apply", return_value={"mode": "detached"}
        ) as spawn:
            result = manager.launch_update(
                {
                    "kind": "tar_gz",
                    "install_method": "linux_tar_gz",
                    "archive_path": "/tmp/update.tar.gz",
                }
            )
        spawn.assert_called_once()
        self.assertEqual(result["mode"], "detached")

    def test_deb_release_selects_the_deb_asset(self) -> None:
        manager = self._manager(InstallMethod.LINUX_DEB)
        release = {
            "version": "99.0",
            "body": "",
            "html_url": "https://github.com/peshk0v/Zapret-Zen/releases/tag/v99.0",
            "published_at": "2024-01-01T00:00:00Z",
            "updated_at": "",
            "payload": {
                "assets": [
                    {"name": "zapret_zen_99.0_portable_win_x64.zip", "browser_download_url": "win"},
                    {"name": "zapret-zen-v99.0-linux-x86_64.deb", "browser_download_url": "deb"},
                ]
            },
        }
        result = manager._compose_release_result([release], update_branch="release")
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["asset_name"], "zapret-zen-v99.0-linux-x86_64.deb")
        self.assertEqual(result["asset_url"], "deb")
        self.assertEqual(result["install_method"], "linux_deb")
        self.assertFalse(result["managed_by_package_manager"])
        self.assertTrue(result["self_update_allowed"])


if __name__ == "__main__":
    unittest.main()
