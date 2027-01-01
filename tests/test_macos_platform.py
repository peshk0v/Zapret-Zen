"""macOS platform detection, directory layout and resource resolution."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen import runtime_env  # noqa: E402
from zapret_zen.services import platform_compat  # noqa: E402


class PlatformDetectionTests(unittest.TestCase):
    def _reader(self, values: dict[str, str]):
        return lambda name: values.get(name, "")

    def test_macos_arm64_native(self) -> None:
        info = platform_compat.detect_platform_info(
            sys_platform="darwin",
            machine="arm64",
            mac_version="14.5",
            sysctl_reader=self._reader({"sysctl.proc_translated": "0", "hw.optional.arm64": "1"}),
        )
        self.assertEqual(info.os_name, "macos")
        self.assertEqual(info.arch, "arm64")
        self.assertEqual(info.process_arch, "arm64")
        self.assertFalse(info.is_rosetta)
        self.assertEqual(info.identifier, "macos-arm64")
        self.assertTrue(info.supported)

    def test_macos_x86_64_native(self) -> None:
        info = platform_compat.detect_platform_info(
            sys_platform="darwin",
            machine="x86_64",
            mac_version="13.6",
            sysctl_reader=self._reader({}),
        )
        self.assertEqual(info.identifier, "macos-x86_64")
        self.assertEqual(info.arch, "x86_64")
        self.assertFalse(info.is_rosetta)
        self.assertTrue(info.supported)

    def test_macos_under_rosetta_reports_real_hardware_arm64(self) -> None:
        info = platform_compat.detect_platform_info(
            sys_platform="darwin",
            machine="x86_64",
            mac_version="15.0",
            sysctl_reader=self._reader(
                {"sysctl.proc_translated": "1", "hw.optional.arm64": "1"}
            ),
        )
        self.assertEqual(info.arch, "arm64")
        self.assertEqual(info.process_arch, "x86_64")
        self.assertTrue(info.is_rosetta)
        self.assertEqual(info.identifier, "macos-arm64")
        self.assertTrue(info.supported)

    def test_linux_arm64_and_x86_64(self) -> None:
        arm = platform_compat.detect_platform_info(sys_platform="linux", machine="aarch64")
        x86 = platform_compat.detect_platform_info(sys_platform="linux", machine="x86_64")
        self.assertEqual(arm.identifier, "linux-arm64")
        self.assertEqual(x86.identifier, "linux-x86_64")
        self.assertTrue(arm.supported and x86.supported)

    def test_windows_x86_64(self) -> None:
        info = platform_compat.detect_platform_info(sys_platform="win32", machine="AMD64")
        self.assertEqual(info.identifier, "windows-x86_64")
        self.assertTrue(info.supported)

    def test_windows_arm64(self) -> None:
        info = platform_compat.detect_platform_info(sys_platform="win32", machine="ARM64")
        self.assertEqual(info.identifier, "windows-arm64")
        self.assertEqual(info.arch, "arm64")
        self.assertTrue(info.supported)

    def test_unsupported_architecture_is_not_supported(self) -> None:
        info = platform_compat.detect_platform_info(
            sys_platform="darwin",
            machine="ppc64",
            sysctl_reader=self._reader({}),
        )
        self.assertFalse(info.supported)


class MacosPathsTests(unittest.TestCase):
    def test_macos_library_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with mock.patch.dict(os.environ, {"HOME": str(home)}), mock.patch.object(
                platform_compat, "IS_MACOS", True
            ), mock.patch.object(platform_compat, "IS_WINDOWS", False), mock.patch.object(
                platform_compat, "IS_LINUX", False
            ):
                self.assertEqual(
                    platform_compat.user_data_root(),
                    home / "Library" / "Application Support" / "Zapret-Zen",
                )
                self.assertEqual(
                    platform_compat.user_cache_root(),
                    home / "Library" / "Caches" / "Zapret-Zen",
                )
                self.assertEqual(
                    platform_compat.user_logs_root(),
                    home / "Library" / "Logs" / "Zapret-Zen",
                )
                self.assertEqual(
                    platform_compat.autostart_launch_agent_path(),
                    home / "Library" / "LaunchAgents" / "com.peshkov.zapret-zen.plist",
                )
                with mock.patch.object(platform_compat, "is_root", return_value=False):
                    self.assertEqual(
                        platform_compat.system_cache_layout(),
                        home / "Library" / "Caches" / "Zapret-Zen",
                    )

    def test_linux_paths_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with mock.patch.dict(os.environ, {"HOME": str(home)}), mock.patch.object(
                platform_compat, "IS_MACOS", False
            ), mock.patch.object(platform_compat, "IS_WINDOWS", False), mock.patch.object(
                platform_compat, "IS_LINUX", True
            ):
                self.assertEqual(platform_compat.user_data_root(), home / ".zapret-zen")
                self.assertEqual(
                    platform_compat.user_cache_root(), home / ".zapret-zen"
                )

    def test_macos_has_no_polkit_helper_or_pkexec_wrapping(self) -> None:
        with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
            platform_compat, "IS_WINDOWS", False
        ), mock.patch.object(platform_compat, "is_privileged", return_value=False):
            self.assertIsNone(platform_compat.find_privileged_helper())
            self.assertIsNone(platform_compat.elevation_prefix())
            self.assertIsNone(platform_compat.wrap_privileged(["/bin/true"]))
            self.assertIn("macOS", platform_compat.last_helper_error())

    def test_macos_capabilities_advertise_utun_capture_engine(self) -> None:
        with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
            platform_compat, "IS_WINDOWS", False
        ), mock.patch.object(platform_compat, "IS_LINUX", False):
            caps = platform_compat.platform_capabilities()
        self.assertTrue(caps.engine_available)
        self.assertEqual(caps.engine, "utunws2")
        self.assertEqual(caps.capture, "utun")
        self.assertEqual(caps.runtime_pack, "zapret2-macos")
        self.assertEqual(caps.dns_backend, "networksetup")
        self.assertEqual(caps.firewall_backend, "pf")
        self.assertEqual(caps.autostart_kind, "launch_agent")

    def test_macos_hosts_write_uses_privileged_helper(self) -> None:
        class _FailingPath:
            def write_text(self, *args, **kwargs):
                raise PermissionError("denied")

        ok_result = SimpleNamespace(ok=True, message="")
        with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
            platform_compat, "IS_WINDOWS", False
        ), mock.patch.object(
            platform_compat, "system_hosts_path", return_value=_FailingPath()
        ), mock.patch(
            "zapret_zen.services.macos_privileged.write_hosts_privileged",
            return_value=ok_result,
        ) as writer:
            ok, error = platform_compat.write_system_hosts("127.0.0.1 localhost\n")
        self.assertTrue(ok)
        self.assertEqual(error, "")
        writer.assert_called_once()


class BootstrapMacosTests(unittest.TestCase):
    def test_is_system_install_true_for_app_bundle(self) -> None:
        from zapret_zen import bootstrap

        with mock.patch.object(
            bootstrap.platform, "IS_MACOS", True
        ), mock.patch.object(bootstrap.platform, "IS_LINUX", False), mock.patch(
            "zapret_zen.runtime_env.is_macos_app_bundle", return_value=True
        ):
            self.assertTrue(bootstrap._is_system_install(Path("/Applications/Zapret-Zen.app/Contents/MacOS")))

    def test_bootstrap_layout_uses_library_directories_on_macos(self) -> None:
        from types import SimpleNamespace

        from zapret_zen import bootstrap

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "Zapret-Zen.app"
            macos_dir = app / "Contents" / "MacOS"
            resources = app / "Contents" / "Resources"
            (resources / "ui_assets" / "icons").mkdir(parents=True)
            macos_dir.mkdir(parents=True)
            data_root = root / "Library" / "Application Support" / "Zapret-Zen"
            cache_root = root / "Library" / "Caches" / "Zapret-Zen"
            logs_root = root / "Library" / "Logs" / "Zapret-Zen"

            settings_value = SimpleNamespace(
                tg_proxy_secret="secret",
                zapret_ipset_mode="loaded",
                zapret_game_filter_mode="disabled",
                language="ru",
                selected_zapret_general="",
                favorite_zapret_generals=[],
                enabled_mod_ids=[],
                selected_runtime_mode="zapret",
            )

            class _Stub:
                def __init__(self, *args, **kwargs):
                    self.args = args
                    self.paths = next(
                        (arg for arg in args if hasattr(arg, "data_dir")), None
                    )
                    self.get = mock.Mock(return_value=settings_value)
                    self.update = mock.Mock(return_value=settings_value)
                    self.log = mock.Mock()
                    self.ensure_layout = mock.Mock()
                    self.ensure_default_exists = mock.Mock()

            import contextlib

            with contextlib.ExitStack() as stack:
                patches = [
                    mock.patch.object(bootstrap.core_bridge, "require_native"),
                    mock.patch.object(bootstrap, "is_packaged_runtime", return_value=True),
                    mock.patch.object(bootstrap, "packaged_install_root", return_value=macos_dir),
                    mock.patch.object(bootstrap, "packaged_resource_root", return_value=resources),
                    mock.patch.multiple(
                        bootstrap.platform,
                        IS_MACOS=True,
                        IS_LINUX=False,
                        IS_WINDOWS=False,
                        user_data_root=mock.Mock(return_value=data_root),
                        user_config_root=mock.Mock(return_value=data_root),
                        user_cache_root=mock.Mock(return_value=cache_root),
                        user_logs_root=mock.Mock(return_value=logs_root),
                    ),
                    mock.patch.object(bootstrap, "load_theme_registry"),
                    mock.patch.object(bootstrap._tr, "set_language"),
                    mock.patch("zapret_zen.services.macos_integration.log_platform_context"),
                    mock.patch.multiple(
                        bootstrap,
                        StorageManager=_Stub,
                        SettingsManager=_Stub,
                        LoggingManager=_Stub,
                        AutostartManager=_Stub,
                        ProcessManager=_Stub,
                        NotificationManager=_Stub,
                        MergeEngine=_Stub,
                        ModsManager=_Stub,
                        DiagnosticsManager=_Stub,
                        UpdatesManager=_Stub,
                        UpdateBackupManager=_Stub,
                        ProfilesManager=_Stub,
                        FilesManager=_Stub,
                        DiscordRPCService=_Stub,
                    ),
                ]
                for patcher in patches:
                    stack.enter_context(patcher)
                context = bootstrap.bootstrap_application()

            self.assertEqual(context.paths.install_root, resources)
            self.assertEqual(context.paths.data_dir, data_root / "data")
            self.assertEqual(context.paths.runtime_dir, data_root / "runtime")
            self.assertEqual(context.paths.cache_dir, cache_root)
            self.assertEqual(context.paths.logs_dir, logs_root)
            self.assertEqual(context.paths.ui_assets_dir, resources / "ui_assets")
            self.assertFalse(context.paths.is_portable)


class RuntimeEnvMacosTests(unittest.TestCase):
    def test_is_macos_app_bundle(self) -> None:
        self.assertTrue(
            runtime_env.is_macos_app_bundle(
                "/Applications/Zapret-Zen.app/Contents/MacOS/Zapret-Zen"
            )
        )
        self.assertFalse(runtime_env.is_macos_app_bundle("/usr/local/bin/zapret-zen"))

    def test_packaged_resource_root_prefers_contents_resources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Zapret-Zen.app"
            macos_dir = app / "Contents" / "MacOS"
            resources = app / "Contents" / "Resources"
            macos_dir.mkdir(parents=True)
            resources.mkdir(parents=True)
            with mock.patch.dict(os.environ, {"ZAPRET_ZEN_APP_ROOT": str(macos_dir)}), mock.patch.object(
                runtime_env.sys, "platform", "darwin"
            ):
                self.assertEqual(runtime_env.packaged_install_root(), macos_dir.resolve())
                self.assertEqual(runtime_env.packaged_resource_root(), resources.resolve())

    def test_packaged_resource_root_falls_back_to_macos_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            macos_dir = Path(tmp) / "Zapret-Zen.app" / "Contents" / "MacOS"
            macos_dir.mkdir(parents=True)
            with mock.patch.dict(os.environ, {"ZAPRET_ZEN_APP_ROOT": str(macos_dir)}), mock.patch.object(
                runtime_env.sys, "platform", "darwin"
            ):
                self.assertEqual(runtime_env.packaged_resource_root(), macos_dir.resolve())


class AppPlatformIntegrationTests(unittest.TestCase):
    def test_platform_support_error_uses_localized_message(self) -> None:
        from zapret_zen import app

        issue = SimpleNamespace(
            code="unsupported_version",
            message_ru="macOS слишком старая",
            message_en="macOS is too old",
        )
        with mock.patch.object(
            app._platform, "IS_MACOS", True
        ), mock.patch(
            "zapret_zen.services.macos_permissions.macos_support_issue",
            return_value=issue,
        ), mock.patch.dict(os.environ, {"LANG": "ru_RU.UTF-8"}):
            self.assertEqual(app._platform_support_error(), "macOS слишком старая")
        with mock.patch.object(
            app._platform, "IS_MACOS", True
        ), mock.patch(
            "zapret_zen.services.macos_permissions.macos_support_issue",
            return_value=issue,
        ), mock.patch.dict(os.environ, {"LANG": "en_US.UTF-8"}):
            self.assertEqual(app._platform_support_error(), "macOS is too old")

    def test_macos_icon_names_prefer_icns(self) -> None:
        from zapret_zen import app

        with mock.patch.object(app.sys, "platform", "darwin"):
            self.assertEqual(app._icon_names_for_platform()[0], "app.icns")

    def test_target_arch_handles_macos_rosetta(self) -> None:
        from zapret_zen.services import install_method

        self.assertEqual(install_method.target_arch("arm64"), "aarch64")
        self.assertEqual(install_method.target_arch("x86_64"), "x86_64")
        with mock.patch.object(platform_compat, "platform_arch", return_value="arm64"):
            self.assertEqual(install_method.target_arch(), "aarch64")


if __name__ == "__main__":
    unittest.main()
