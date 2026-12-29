from __future__ import annotations

import gzip
import hashlib
import io
import json
import sys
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

from zapret_zen.services import core_bridge, install_method, updates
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

    def test_linuxbrew_keg_is_managed_by_brew(self) -> None:
        keg = self.root / "Cellar" / "zapret-zen" / "3.1.0"
        keg.mkdir(parents=True)
        executable = keg / "zapret-zen"
        executable.write_bytes(b"#!/bin/sh\n")
        context = detect_install_context(
            install_root=keg,
            executable=executable,
            os_name="linux",
            env={},
            machine="aarch64",
            use_native=False,
        )
        self.assertIs(context.method, InstallMethod.LINUX_TAR_GZ)
        self.assertTrue(context.homebrew_managed)
        self.assertTrue(context.managed_by_package_manager)
        self.assertFalse(context.self_update_allowed)
        self.assertIn("brew", context.package_manager_hint)
        self.assertIn("Homebrew", context.block_reason)

    def test_appimage_environment_allows_self_update(self) -> None:
        context = detect_install_context(
            install_root=self.root,
            executable=self.root / "zapret-zen",
            os_name="linux",
            env={"ZAPRET_ZEN_PACKAGE_FORMAT": "appimage"},
            machine="x86_64",
            use_native=False,
        )
        self.assertIs(context.method, InstallMethod.LINUX_APPIMAGE)
        self.assertFalse(context.managed_by_package_manager)
        self.assertFalse(context.requires_elevation)
        self.assertEqual(context.block_reason, "")
        with mock.patch.object(core_bridge, "update_action_allowed", return_value=True):
            self.assertTrue(context.self_update_allowed)

    def test_appimage_marker_without_format_is_detected(self) -> None:
        context = detect_install_context(
            install_root=self.root,
            executable=self.root / "zapret-zen",
            os_name="linux",
            env={"ZAPRET_ZEN_APPIMAGE": "1"},
            machine="x86_64",
            use_native=False,
        )
        self.assertIs(context.method, InstallMethod.LINUX_APPIMAGE)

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
        self.assertEqual(
            expected_asset_name(InstallMethod.LINUX_DEB, "aarch64", "3.0"),
            "zapret-zen-v3.0-linux-aarch64.deb",
        )
        self.assertEqual(
            expected_asset_name(InstallMethod.LINUX_RPM, "aarch64", "3.0"),
            "zapret-zen-v3.0-linux-aarch64.rpm",
        )
        self.assertEqual(
            expected_asset_name(InstallMethod.LINUX_APPIMAGE, "aarch64", "3.0"),
            "Zapret-Zen-aarch64.AppImage",
        )
        self.assertEqual(
            expected_asset_name(InstallMethod.LINUX_APPIMAGE, "x86_64", "3.0"),
            "Zapret-Zen-x86_64.AppImage",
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
        self.assertTrue(
            asset_matches(
                "Zapret-Zen-x86_64.AppImage", InstallMethod.LINUX_APPIMAGE, "x86_64"
            )
        )
        self.assertFalse(
            asset_matches(
                "Zapret-Zen-x86_64.AppImage", InstallMethod.LINUX_APPIMAGE, "aarch64"
            )
        )
        self.assertTrue(
            asset_matches(
                "zapret-zen-v3.0-linux-aarch64.deb", InstallMethod.LINUX_DEB, "aarch64"
            )
        )
        self.assertTrue(
            asset_matches(
                "zapret-zen-v3.0-linux-aarch64.rpm", InstallMethod.LINUX_RPM, "aarch64"
            )
        )
        self.assertTrue(
            asset_matches(
                "zapret-zen-v3.0-linux-aarch64.tar.gz",
                InstallMethod.LINUX_TAR_GZ,
                "aarch64",
            )
        )
        self.assertTrue(
            asset_matches(
                "Zapret-Zen-aarch64.AppImage", InstallMethod.LINUX_APPIMAGE, "aarch64"
            )
        )
        self.assertFalse(
            asset_matches(
                "zapret-zen-v3.0-linux-aarch64.deb", InstallMethod.LINUX_DEB, "x86_64"
            )
        )
        self.assertFalse(asset_matches("SHA256SUMS.txt", InstallMethod.LINUX_DEB, "x86_64"))

    def test_select_release_asset_returns_the_platform_file(self) -> None:
        assets = [
            {"name": "zapret_zen_3.0_portable_win_x64.zip", "browser_download_url": "win"},
            {"name": "zapret-zen-v3.0-linux-x86_64.deb", "browser_download_url": "deb"},
            {"name": "zapret-zen-v3.0-linux-x86_64.rpm", "browser_download_url": "rpm"},
            {"name": "zapret-zen-v3.0-linux-x86_64.tar.gz", "browser_download_url": "tar"},
            {"name": "Zapret-Zen-x86_64.AppImage", "browser_download_url": "appimage"},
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
        self.assertEqual(
            select_release_asset(assets, InstallMethod.LINUX_APPIMAGE, "x86_64")[
                "browser_download_url"
            ],
            "appimage",
        )
        self.assertIsNone(select_release_asset(assets, InstallMethod.LINUX_AUR, "x86_64"))

    def test_select_release_asset_returns_the_aarch64_file(self) -> None:
        assets = [
            {"name": "zapret-zen-v3.0-linux-x86_64.deb", "browser_download_url": "deb-x64"},
            {"name": "zapret-zen-v3.0-linux-aarch64.deb", "browser_download_url": "deb-arm"},
            {"name": "zapret-zen-v3.0-linux-aarch64.rpm", "browser_download_url": "rpm-arm"},
            {"name": "zapret-zen-v3.0-linux-aarch64.tar.gz", "browser_download_url": "tar-arm"},
            {"name": "Zapret-Zen-aarch64.AppImage", "browser_download_url": "appimage-arm"},
        ]
        self.assertEqual(
            select_release_asset(assets, InstallMethod.LINUX_DEB, "aarch64")[
                "browser_download_url"
            ],
            "deb-arm",
        )
        self.assertEqual(
            select_release_asset(assets, InstallMethod.LINUX_RPM, "aarch64")[
                "browser_download_url"
            ],
            "rpm-arm",
        )
        self.assertEqual(
            select_release_asset(assets, InstallMethod.LINUX_TAR_GZ, "aarch64")[
                "browser_download_url"
            ],
            "tar-arm",
        )
        self.assertEqual(
            select_release_asset(assets, InstallMethod.LINUX_APPIMAGE, "aarch64")[
                "browser_download_url"
            ],
            "appimage-arm",
        )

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

    def test_deb_launch_delegates_to_the_rust_updater(self) -> None:
        manager = self._manager(InstallMethod.LINUX_DEB)
        with mock.patch.object(
            core_bridge,
            "launch_app_update_json",
            return_value='{"mode": "installed", "relaunch_pid": 123}',
        ) as launch:
            result = manager.launch_update(
                {
                    "kind": "package",
                    "install_method": "linux_deb",
                    "package_path": "/tmp/update.deb",
                }
            )
        launch.assert_called_once()
        args = launch.call_args[0]
        import os

        self.assertEqual(args[2], os.getpid())
        expected_elevated = bool(getattr(os, "geteuid", lambda: 0)() != 0)
        self.assertEqual(args[4], expected_elevated)
        self.assertEqual(result["relaunch_pid"], 123)

    def test_prepare_update_accepts_the_ui_cancellation_callback(self) -> None:
        manager = self._manager(InstallMethod.WINDOWS)
        progress_calls: list[tuple[object, ...]] = []
        with mock.patch.object(
            core_bridge,
            "prepare_app_update_json",
            return_value='{"version": "3.1b13", "kind": "windows_zip"}',
        ) as prepare:
            prepared = manager.prepare_update(
                {
                    "latest_version": "3.1b13",
                    "current_version": "3.1b12",
                    "asset_name": "zapret_zen_3.1b13_portable_win_x64.zip",
                    "asset_url": "https://example.invalid/update.zip",
                },
                progress=lambda *args: progress_calls.append(args),
                is_cancelled=lambda: False,
            )
        self.assertEqual(prepared["version"], "3.1b13")
        self.assertTrue(progress_calls)
        prepare.assert_called_once()
        kwargs = prepare.call_args.kwargs
        self.assertTrue(callable(kwargs.get("progress")))
        self.assertTrue(callable(kwargs.get("is_cancelled")))

    def test_prepare_update_forwards_progress_stage_and_cancel(self) -> None:
        manager = self._manager(InstallMethod.WINDOWS)
        progress_calls: list[tuple[object, ...]] = []

        def fake_prepare(paths, release, method, arch, progress=None, is_cancelled=None):
            decoded = json.loads(release) if isinstance(release, str) else release
            self.assertTrue(callable(progress))
            self.assertTrue(callable(is_cancelled))
            self.assertTrue(progress("download", str(decoded.get("asset_name", "")), 0.5, 50, 100))
            self.assertFalse(is_cancelled())
            return '{"version": "3.1b13", "kind": "windows_zip"}'

        with mock.patch.object(
            core_bridge,
            "prepare_app_update_json",
            side_effect=fake_prepare,
        ):
            prepared = manager.prepare_update(
                {
                    "latest_version": "3.1b13",
                    "current_version": "3.1b12",
                    "asset_name": "update.zip",
                    "asset_url": "https://example.invalid/update.zip",
                },
                progress=lambda *args: progress_calls.append(args),
                is_cancelled=lambda: False,
            )
        self.assertEqual(prepared["version"], "3.1b13")
        self.assertTrue(any(call[3] == "download-github" for call in progress_calls))
        self.assertTrue(any(call[4] == "update.zip" for call in progress_calls))
        fractional = [call for call in progress_calls if isinstance(call[0], float)]
        self.assertTrue(fractional)
        self.assertEqual(fractional[-1][3], "download-github")

    def test_tar_launch_delegates_to_the_rust_updater(self) -> None:
        manager = self._manager(InstallMethod.LINUX_TAR_GZ)
        with mock.patch.object(
            core_bridge,
            "launch_app_update_json",
            return_value='{"mode": "detached", "helper": "sidecar"}',
        ) as launch:
            result = manager.launch_update(
                {
                    "kind": "tar_gz",
                    "install_method": "linux_tar_gz",
                    "archive_path": "/tmp/update.tar.gz",
                }
            )
        launch.assert_called_once()
        self.assertEqual(result["mode"], "detached")


class AppImageUpdateTests(unittest.TestCase):
    def _manager(self) -> updates.UpdatesManager:
        root = Path(tempfile.mkdtemp(prefix="zapret-zen-appimage-test-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        context = InstallContext(
            method=InstallMethod.LINUX_APPIMAGE,
            install_root=root,
            executable=root / "zapret-zen",
            target_arch="x86_64",
        )
        storage = SimpleNamespace(
            paths=SimpleNamespace(install_root=root, cache_dir=root / "cache"),
            write_json=lambda *args, **kwargs: None,
            read_json=lambda *args, **kwargs: None,
        )
        logging = SimpleNamespace(log=lambda *args, **kwargs: None)
        return updates.UpdatesManager(storage, logging, install_context=context)

    def test_appimage_allows_updates_and_background_staging(self) -> None:
        manager = self._manager()
        with mock.patch.object(core_bridge, "update_action_allowed", return_value=True):
            self.assertTrue(manager.self_update_allowed)
        self.assertTrue(manager.supports_silent_staging)

    def test_fetch_release_keeps_the_native_appimage_asset(self) -> None:
        manager = self._manager()
        payload = json.dumps(
            {
                "status": "available",
                "current_version": "3.0",
                "latest_version": "3.1",
                "asset_name": "Zapret-Zen-x86_64.AppImage",
                "asset_kind": "appimage",
                "install_method": "linux_appimage",
                "self_update_allowed": True,
                "managed_by_package_manager": False,
            }
        )
        with mock.patch.object(
            core_bridge, "check_app_update_json", return_value=payload
        ):
            result = manager.fetch_latest_application_release()
        self.assertEqual(result["asset_name"], "Zapret-Zen-x86_64.AppImage")
        self.assertTrue(result["self_update_allowed"])
        self.assertEqual(result.get("error", ""), "")

    def test_appimage_launch_uses_the_appimage_status(self) -> None:
        manager = self._manager()
        progress_calls: list[tuple[object, ...]] = []
        with mock.patch.object(
            core_bridge,
            "launch_app_update_json",
            return_value='{"mode": "detached", "helper": "shell"}',
        ) as launch:
            result = manager.launch_update(
                {
                    "kind": "appimage",
                    "install_method": "linux_appimage",
                    "package_path": "/tmp/new.AppImage",
                },
                progress=lambda *args: progress_calls.append(args),
            )
        launch.assert_called_once()
        self.assertEqual(result["mode"], "detached")
        self.assertEqual(progress_calls[0][3], "install-appimage")


if __name__ == "__main__":
    unittest.main()
