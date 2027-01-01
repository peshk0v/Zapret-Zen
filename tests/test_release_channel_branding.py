"""Release-channel identification, branding, update isolation and packaging tests.

The tests here are platform-independent/mocked unit and static contract tests.
Native builds and runtime smoke checks for the six platform/architecture
combinations run in CI/release workflows; nothing here claims a native build ran.
"""

from __future__ import annotations

import importlib.util
import json
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
SCRIPTS = REPO_ROOT / "scripts"
for path in (SRC, SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from zapret_zen import branding, build_info, runtime_env  # noqa: E402
from zapret_zen.services import core_bridge, platform_compat, updates  # noqa: E402
from zapret_zen.services.install_method import detect_install_context  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ChannelDetectionAndBrandingTests(unittest.TestCase):
    def test_stable_channel_detection_and_exact_branding(self) -> None:
        with mock.patch.object(build_info, "BUILD_CHANNEL", "stable"):
            self.assertEqual(runtime_env.build_channel(environment={}), "stable")
        self.assertEqual(branding.application_name("stable"), "Zapret-Zen by peshk0v")
        self.assertEqual(branding.short_application_name("stable"), "Zapret-Zen")
        self.assertFalse(branding.shows_beta_badge("stable"))
        self.assertFalse(branding.is_beta_channel("stable"))
        self.assertEqual(branding.update_channel("stable"), "stable")
        self.assertEqual(branding.update_branch("stable"), "release")

    def test_beta_channel_detection_and_exact_branding(self) -> None:
        with mock.patch.object(build_info, "BUILD_CHANNEL", "beta"):
            self.assertEqual(runtime_env.build_channel(environment={}), "beta")
        self.assertEqual(branding.application_name("beta"), "Zapret-Zen Beta by peshk0v")
        self.assertEqual(branding.short_application_name("beta"), "Zapret-Zen Beta")
        self.assertTrue(branding.shows_beta_badge("beta"))
        self.assertTrue(branding.is_beta_channel("beta"))
        self.assertEqual(branding.update_channel("beta"), "beta")
        self.assertEqual(branding.update_branch("beta"), "prerelease")

    def test_development_build_has_explicit_safe_non_stable_channel(self) -> None:
        with mock.patch.object(build_info, "BUILD_CHANNEL", "development"):
            self.assertEqual(runtime_env.build_channel(environment={}), "development")
        self.assertTrue(branding.is_development_channel("development"))
        self.assertFalse(branding.is_stable_channel("development"))
        self.assertEqual(
            branding.application_name("development"), "Zapret-Zen Beta by peshk0v"
        )
        self.assertTrue(branding.shows_beta_badge("development"))
        self.assertEqual(branding.update_branch("development"), "prerelease")

    def test_missing_or_invalid_metadata_never_becomes_stable(self) -> None:
        for value in ("", "garbage"):
            with mock.patch.object(build_info, "BUILD_CHANNEL", value), mock.patch.object(
                runtime_env, "is_packaged_runtime", return_value=True
            ):
                channel = runtime_env.build_channel(environment={})
                self.assertEqual(channel, "unknown")
                self.assertFalse(branding.is_stable_channel(channel))
                self.assertEqual(
                    branding.application_name(channel), "Zapret-Zen Beta by peshk0v"
                )
                self.assertEqual(branding.update_branch(channel), "prerelease")
        with tempfile.TemporaryDirectory() as temp:
            app = Path(temp) / "Zapret-Zen.app"
            contents = app / "Contents"
            contents.mkdir(parents=True)
            (contents / "Info.plist").write_bytes(
                plistlib.dumps({"ZapretZenBuildChannel": "not-a-channel"})
            )
            self.assertEqual(runtime_env.build_channel(app, environment={}), "unknown")

    def test_beta_version_source_fallback_is_beta_not_stable(self) -> None:
        with mock.patch.object(build_info, "BUILD_CHANNEL", "development"), mock.patch(
            "zapret_zen.__version__", "3.3b2"
        ):
            self.assertEqual(runtime_env.build_channel(environment={}), "beta")

    def test_embedded_release_channel_cannot_be_flipped_by_environment(self) -> None:
        with mock.patch.object(build_info, "BUILD_CHANNEL", "stable"):
            self.assertEqual(
                runtime_env.build_channel(
                    environment={"ZAPRET_ZEN_BUILD_CHANNEL": "beta"}
                ),
                "stable",
            )
        with mock.patch.object(build_info, "BUILD_CHANNEL", "beta"):
            self.assertEqual(
                runtime_env.build_channel(
                    environment={"ZAPRET_ZEN_BUILD_CHANNEL": "stable"}
                ),
                "beta",
            )


class BetaBadgeAndUiBrandingTests(unittest.TestCase):
    def test_badge_visibility_is_driven_by_channel(self) -> None:
        self.assertFalse(branding.shows_beta_badge("stable"))
        self.assertTrue(branding.shows_beta_badge("beta"))
        self.assertTrue(branding.shows_beta_badge("development"))
        self.assertTrue(branding.shows_beta_badge("unknown"))

    def test_main_window_uses_channel_branding_and_beta_badge(self) -> None:
        source = (SRC / "zapret_zen" / "ui" / "main_window.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("self.setWindowTitle(branding.application_name())", source)
        self.assertIn("branding.shows_beta_badge()", source)
        self.assertIn("branding.BETA_BADGE_TEXT", source)
        self.assertIn('setObjectName("BetaBadge")', source)
        self.assertIn('setProperty("class", "betaBadge")', source)
        self.assertIn("branding.short_application_name()", source)
        style = (SRC / "zapret_zen" / "ui" / "design_system.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('QLabel[class="betaBadge"]', style)

    def test_branding_locations_reference_central_branding(self) -> None:
        for relative in (
            "src/zapret_zen/app.py",
            "src/zapret_zen/services/notifications.py",
            "src/zapret_zen/services/desktop_integration.py",
            "src/zapret_zen/services/macos_integration.py",
            "src/zapret_zen/services/diagnostics.py",
            "src/zapret_zen/window_diagnose.py",
        ):
            text = (REPO_ROOT / relative).read_text(encoding="utf-8")
            self.assertIn("branding.application_name", text, relative)
        desktop = (REPO_ROOT / "packaging" / "linux" / "zapret-zen.desktop").read_text(
            encoding="utf-8"
        )
        self.assertIn("Name=Zapret-Zen by peshk0v", desktop)
        beta_desktop = (
            REPO_ROOT / "packaging" / "linux" / "zapret-zen-beta.desktop"
        ).read_text(encoding="utf-8")
        self.assertIn("Name=Zapret-Zen Beta by peshk0v", beta_desktop)
        self.assertIn("Exec=zapret-zen-beta", beta_desktop)


class UpdateChannelIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.addCleanup(self._temp.cleanup)

    def _manager(self, channel: str) -> updates.UpdatesManager:
        context = detect_install_context(
            install_root=self.root,
            executable=self.root / "zapret_zen.exe",
            os_name="windows",
            env={"ZAPRET_ZEN_BUILD_CHANNEL": channel},
            machine="x86_64",
            use_native=False,
        )
        return updates.UpdatesManager(
            SimpleNamespace(), SimpleNamespace(), install_context=context
        )

    def test_stable_build_requests_and_accepts_only_stable_branch(self) -> None:
        manager = self._manager("stable")
        payload = {
            "status": "up-to-date",
            "current_version": "3.3",
            "latest_version": "3.3",
        }
        with mock.patch.object(
            core_bridge, "check_app_update_json", return_value=json.dumps(payload)
        ) as native:
            result = manager.fetch_latest_application_release(
                update_branch="prerelease"
            )
        self.assertEqual(native.call_args.kwargs["update_branch"], "release")
        self.assertEqual(result["build_channel"], "stable")
        self.assertEqual(result["update_channel"], "stable")
        self.assertEqual(result["update_branch"], "release")

    def test_beta_build_requests_and_accepts_only_beta_branch(self) -> None:
        manager = self._manager("beta")
        payload = {
            "status": "up-to-date",
            "current_version": "3.3b4",
            "latest_version": "3.3b4",
        }
        with mock.patch.object(
            core_bridge, "check_app_update_json", return_value=json.dumps(payload)
        ) as native:
            result = manager.fetch_latest_application_release(
                update_branch="release"
            )
        self.assertEqual(native.call_args.kwargs["update_branch"], "prerelease")
        self.assertEqual(result["build_channel"], "beta")
        self.assertEqual(result["update_channel"], "beta")
        self.assertEqual(result["update_branch"], "prerelease")

    def test_wrong_channel_release_metadata_is_never_selected(self) -> None:
        stable = self._manager("stable")
        wrong_for_stable = {
            "status": "available",
            "current_version": "3.3",
            "latest_version": "3.3b2",
        }
        with mock.patch.object(
            core_bridge,
            "check_app_update_json",
            return_value=json.dumps(wrong_for_stable),
        ) as native:
            result = stable.fetch_latest_application_release()
        self.assertEqual(result["status"], "error")
        self.assertIn("channel", str(result["error"]).lower())
        self.assertEqual(native.call_count, 2)
        self.assertTrue(native.call_args.kwargs["force"])

        beta = self._manager("beta")
        wrong_for_beta = {
            "status": "available",
            "current_version": "3.3b2",
            "latest_version": "3.3",
        }
        with mock.patch.object(
            core_bridge,
            "check_app_update_json",
            return_value=json.dumps(wrong_for_beta),
        ) as native:
            result = beta.fetch_latest_application_release()
        self.assertEqual(result["status"], "error")
        self.assertIn("channel", str(result["error"]).lower())
        self.assertEqual(native.call_count, 2)

    def test_prepare_and_launch_reject_cross_channel_versions(self) -> None:
        stable = self._manager("stable")
        with self.assertRaises(updates.UpdateChannelMismatch):
            stable.prepare_update({"latest_version": "3.3b2"})
        with self.assertRaises(updates.UpdateChannelMismatch):
            stable.launch_update({"version": "3.3b2"})

        beta = self._manager("beta")
        with self.assertRaises(updates.UpdateChannelMismatch):
            beta.prepare_update({"latest_version": "3.3"})
        with self.assertRaises(updates.UpdateChannelMismatch):
            beta.launch_update({"version": "3.3"})

    def test_version_channel_matching_rules(self) -> None:
        self.assertTrue(branding.version_matches_channel("3.3", "stable"))
        self.assertFalse(branding.version_matches_channel("3.3b2", "stable"))
        self.assertTrue(branding.version_matches_channel("3.3b2", "beta"))
        self.assertFalse(branding.version_matches_channel("3.3", "beta"))
        self.assertFalse(branding.version_matches_channel("3.3", "unknown"))
        self.assertTrue(branding.version_matches_channel("3.3b2", "unknown"))
        self.assertTrue(branding.version_matches_channel("3.3", "development"))
        self.assertTrue(branding.version_matches_channel("3.3b2", "development"))


class CoexistenceAndIdentityTests(unittest.TestCase):
    def test_stable_preserves_legacy_identifiers_and_beta_is_isolated(self) -> None:
        self.assertEqual(branding.macos_bundle_id("stable"), "com.peshkov.zapret-zen")
        self.assertEqual(
            branding.macos_bundle_id("beta"), "com.peshkov.zapret-zen.beta"
        )
        self.assertEqual(
            branding.macos_app_bundle_name("stable"), "Zapret-Zen.app"
        )
        self.assertEqual(
            branding.macos_app_bundle_name("beta"), "Zapret-Zen Beta.app"
        )
        self.assertEqual(branding.linux_desktop_id("stable"), "zapret-zen")
        self.assertEqual(branding.linux_desktop_id("beta"), "zapret-zen-beta")
        self.assertEqual(branding.linux_profile_dir_name("stable"), ".zapret-zen")
        self.assertEqual(
            branding.linux_profile_dir_name("beta"), ".zapret-zen-beta"
        )
        self.assertEqual(branding.profile_dir_name("stable"), "Zapret-Zen")
        self.assertEqual(branding.profile_dir_name("beta"), "Zapret-Zen Beta")
        self.assertEqual(branding.windows_app_user_model_id("stable"), "peshk0v.ZapretZen")
        self.assertEqual(
            branding.windows_app_user_model_id("beta"), "peshk0v.ZapretZen.Beta"
        )
        self.assertNotEqual(
            branding.windows_app_guid("stable"), branding.windows_app_guid("beta")
        )
        self.assertNotEqual(
            branding.windows_uninstall_key("stable"),
            branding.windows_uninstall_key("beta"),
        )
        self.assertEqual(branding.windows_install_dir_name("stable"), "Zapret-Zen")
        self.assertEqual(
            branding.windows_install_dir_name("beta"), "Zapret-Zen Beta"
        )
        self.assertNotEqual(
            branding.windows_autostart_name("stable"),
            branding.windows_autostart_name("beta"),
        )
        self.assertNotEqual(
            branding.single_instance_suffix("stable"),
            branding.single_instance_suffix("beta"),
        )

    def test_platform_profile_paths_follow_channel_and_preserve_stable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            for channel, data_name, cache_name, agent_name in (
                ("stable", "Zapret-Zen", "Zapret-Zen", "com.peshkov.zapret-zen"),
                (
                    "beta",
                    "Zapret-Zen Beta",
                    "Zapret-Zen Beta",
                    "com.peshkov.zapret-zen.beta",
                ),
            ):
                env = {
                    "HOME": str(home),
                    "ZAPRET_ZEN_BUILD_CHANNEL": channel,
                    "XDG_CONFIG_HOME": "",
                }
                with mock.patch.dict(os.environ, env, clear=False), mock.patch.multiple(
                    platform_compat,
                    IS_WINDOWS=False,
                    IS_MACOS=True,
                    IS_LINUX=False,
                ):
                    self.assertEqual(
                        platform_compat.user_data_root(),
                        home / "Library" / "Application Support" / data_name,
                    )
                    self.assertEqual(
                        platform_compat.user_cache_root(),
                        home / "Library" / "Caches" / cache_name,
                    )
                    self.assertEqual(
                        platform_compat.user_logs_root(),
                        home / "Library" / "Logs" / data_name,
                    )
                    self.assertEqual(
                        platform_compat.macos_launch_agent_path(),
                        home
                        / "Library"
                        / "LaunchAgents"
                        / f"{agent_name}.plist",
                    )
            for channel, profile, desktop in (
                ("stable", ".zapret-zen", "zapret-zen.desktop"),
                ("beta", ".zapret-zen-beta", "zapret-zen-beta.desktop"),
            ):
                env = {
                    "HOME": str(home),
                    "ZAPRET_ZEN_BUILD_CHANNEL": channel,
                    "XDG_CONFIG_HOME": str(home / "config"),
                }
                with mock.patch.dict(os.environ, env, clear=False), mock.patch.multiple(
                    platform_compat,
                    IS_WINDOWS=False,
                    IS_MACOS=False,
                    IS_LINUX=True,
                ):
                    self.assertEqual(
                        platform_compat.user_data_root(), home / profile
                    )
                    self.assertEqual(
                        platform_compat.autostart_desktop_path(),
                        home / "config" / "autostart" / desktop,
                    )


class BuildMetadataAndPackagingTests(unittest.TestCase):
    def test_set_build_channel_writes_valid_embedded_metadata(self) -> None:
        setter = _load("set_build_channel", SCRIPTS / "set_build_channel.py")
        for channel, expected in (
            ("stable", "stable"),
            ("beta", "beta"),
            ("development", "development"),
        ):
            rendered = setter.render_build_info(channel, arch="arm64", commit="abc")
            self.assertIn(f"BUILD_CHANNEL = {expected!r}", rendered)
            self.assertIn("BUILD_ARCH = 'arm64'", rendered)
        with self.assertRaises(SystemExit):
            setter.render_build_info("invalid")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "build_info.py"
            setter.write_build_info("beta", path=path, arch="x86_64")
            namespace: dict[str, object] = {}
            exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), namespace)
            self.assertEqual(namespace["BUILD_CHANNEL"], "beta")

    def test_macos_metadata_branding_and_channel_for_stable_and_beta(self) -> None:
        package = _load("package_macos_channel", SCRIPTS / "package_macos.py")
        validate = _load("validate_macos_channel", SCRIPTS / "validate_macos_bundle.py")
        stable = plistlib.loads(package.render_info_plist("3.3", build_channel="stable"))
        beta = plistlib.loads(package.render_info_plist("3.3b1", build_channel="beta"))
        self.assertEqual(stable["CFBundleIdentifier"], "com.peshkov.zapret-zen")
        self.assertEqual(stable["CFBundleDisplayName"], "Zapret-Zen by peshk0v")
        self.assertEqual(stable["CFBundleName"], "Zapret-Zen")
        self.assertEqual(stable["ZapretZenBuildChannel"], "stable")
        self.assertEqual(beta["CFBundleIdentifier"], "com.peshkov.zapret-zen.beta")
        self.assertEqual(
            beta["CFBundleDisplayName"], "Zapret-Zen Beta by peshk0v"
        )
        self.assertEqual(beta["CFBundleName"], "Zapret-Zen Beta")
        self.assertEqual(beta["ZapretZenBuildChannel"], "beta")
        self.assertEqual(validate.normalize_build_channel("intel-beta"), "beta")
        self.assertEqual(validate.normalize_build_channel("ci"), "development")
        with self.assertRaises(SystemExit):
            package.render_info_plist("3.3", build_channel="bad channel")

    def test_linux_packaging_mapping_for_stable_and_beta(self) -> None:
        package_linux = _load("package_linux_channel", SCRIPTS / "package_linux.py")
        previous = package_linux.active_channel()
        try:
            package_linux.set_active_channel("stable")
            self.assertEqual(package_linux.package_name(), "zapret-zen")
            self.assertEqual(package_linux.install_dir_name(), "zapret-zen")
            self.assertEqual(package_linux.desktop_id(), "zapret-zen")
            self.assertEqual(package_linux.application_name(), "Zapret-Zen by peshk0v")
            package_linux.set_active_channel("beta")
            self.assertEqual(package_linux.package_name(), "zapret-zen-beta")
            self.assertEqual(package_linux.install_dir_name(), "zapret-zen-beta")
            self.assertEqual(package_linux.desktop_id(), "zapret-zen-beta")
            self.assertEqual(
                package_linux.application_name(), "Zapret-Zen Beta by peshk0v"
            )
        finally:
            package_linux.set_active_channel(previous)
        for name in ("zapret-zen.desktop", "zapret-zen-beta.desktop"):
            self.assertTrue((REPO_ROOT / "packaging" / "linux" / name).is_file())

    def test_windows_scripts_and_installer_embed_channel_branding(self) -> None:
        build = (SCRIPTS / "build_nuitka.ps1").read_text(encoding="utf-8")
        self.assertIn("[string]$Channel", build)
        self.assertIn("scripts\\set_build_channel.py --channel $Channel", build)
        self.assertIn("--product-name=$brandName", build)
        self.assertIn("--file-description=$brandName", build)
        installer_builder = (SCRIPTS / "build_inno_installer.ps1").read_text(
            encoding="utf-8"
        )
        self.assertIn("[string]$Channel", installer_builder)
        self.assertIn("/DChannel=$Channel", installer_builder)
        self.assertIn("/DMyAppName=$InstallerAppName", installer_builder)
        self.assertIn("/DMyAppDirName=$InstallerDirName", installer_builder)
        iss = (REPO_ROOT / "installer" / "zapret_zen.iss").read_text(encoding="utf-8")
        for needle in (
            '"Zapret-Zen by peshk0v"',
            '"Zapret-Zen Beta by peshk0v"',
            "9C4B7E2A-6D1F-4B8E-A3C5-2F7D8E1A4B69",
            "F5A2C73E-9B11-4E6B-8C2D-1A7E5D0B3F91",
            "ZapretZenBeta",
            "Get-CimInstance Win32_Process",
            "StartsWith($root",
            "MyAppDirName",
            "AUTOSTART_NAME",
        ):
            self.assertIn(needle, iss)

    def test_build_scripts_embed_channel_for_macos_and_linux(self) -> None:
        macos = (SCRIPTS / "build_macos_app.sh").read_text(encoding="utf-8")
        self.assertIn('BUILD_CHANNEL="${BUILD_CHANNEL:-development}"', macos)
        self.assertIn("scripts/set_build_channel.py --channel", macos)
        self.assertIn('--product-name="$BRAND_NAME"', macos)
        self.assertIn("--macos-signed-app-name=\"$BUNDLE_ID\"", macos)
        linux = (SCRIPTS / "build_linux_bundle.sh").read_text(encoding="utf-8")
        self.assertIn('BUILD_CHANNEL="${BUILD_CHANNEL:-development}"', linux)
        self.assertIn("scripts/set_build_channel.py --channel", linux)
        self.assertIn('--product-name="$BRAND_NAME"', linux)
        self.assertIn('--channel "$BUILD_CHANNEL"', linux)

    def test_ci_covers_all_six_platform_architectures_with_channel(self) -> None:
        release = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("  build-windows-x64:", release)
        self.assertIn("  build-windows-arm64:", release)
        self.assertIn("runs-on: windows-latest", release)
        self.assertIn("runs-on: windows-11-arm", release)
        self.assertGreaterEqual(release.count("-Channel $env:BUILD_CHANNEL"), 2)
        self.assertIn("build-linux-x64:", release)
        self.assertIn("build-linux-arm64:", release)
        self.assertIn("runner: ubuntu-22.04", release)
        self.assertIn("runner: ubuntu-24.04-arm", release)
        self.assertIn("build-macos-x64:", release)
        self.assertIn("build-macos-arm64:", release)
        self.assertIn("runner: macos-15-intel", release)
        self.assertIn("runner: macos-15", release)
        self.assertEqual(
            release.count("build_channel: ${{ needs.prepare.outputs.channel }}"),
            4,
        )
        linux_build = (
            REPO_ROOT / ".github" / "workflows" / "linux-build.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("BUILD_CHANNEL: ${{ inputs.build_channel }}", linux_build)
        linux_script = (
            REPO_ROOT / "scripts" / "build_linux_bundle.sh"
        ).read_text(encoding="utf-8")
        self.assertIn('--channel "$BUILD_CHANNEL"', linux_script)
        macos_build = (
            REPO_ROOT / ".github" / "workflows" / "macos-build.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("--channel \"$BUILD_CHANNEL\"", macos_build)
        self.assertIn('payload["CFBundleDisplayName"]', macos_build)


if __name__ == "__main__":
    unittest.main(verbosity=2)
