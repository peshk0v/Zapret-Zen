"""Build-channel metadata and macOS manual-update policy tests."""

from __future__ import annotations

import json
import plistlib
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
from zapret_zen.services import core_bridge, install_method, updates  # noqa: E402
from zapret_zen.services.install_method import (  # noqa: E402
    InstallMethod,
    asset_matches,
    detect_install_context,
)


class BuildChannelMetadataTests(unittest.TestCase):
    def test_environment_override_takes_precedence_for_development_trees(self) -> None:
        self.assertEqual(
            runtime_env.build_channel(environment={"ZAPRET_ZEN_BUILD_CHANNEL": "intel-beta"}),
            "beta",
        )
        self.assertEqual(
            runtime_env.build_channel(environment={"ZAPRET_ZEN_BUILD_CHANNEL": "ci"}),
            "development",
        )
        self.assertTrue(runtime_env.is_beta_build("intel-beta"))
        self.assertTrue(runtime_env.is_beta_build("beta"))
        self.assertFalse(runtime_env.is_beta_build("stable"))

    def test_embedded_release_channel_is_authoritative(self) -> None:
        with mock.patch.object(
            runtime_env, "_embedded_build_channel", return_value="stable"
        ):
            self.assertEqual(
                runtime_env.build_channel(
                    environment={"ZAPRET_ZEN_BUILD_CHANNEL": "beta"}
                ),
                "stable",
            )
        with mock.patch.object(
            runtime_env, "_embedded_build_channel", return_value="beta"
        ):
            self.assertEqual(
                runtime_env.build_channel(
                    environment={"ZAPRET_ZEN_BUILD_CHANNEL": "stable"}
                ),
                "beta",
            )

    def test_info_plist_channel_is_read_from_app_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            app = Path(temp) / "Zapret-Zen.app"
            contents = app / "Contents"
            contents.mkdir(parents=True)
            plist_path = contents / "Info.plist"
            plist_path.write_bytes(
                plistlib.dumps(
                    {
                        "CFBundleShortVersionString": "3.3b3",
                        "ZapretZenBuildChannel": "intel-beta",
                    }
                )
            )
            self.assertEqual(
                runtime_env.macos_info_plist_path(app), plist_path.resolve()
            )
            self.assertEqual(runtime_env.build_channel(app, environment={}), "beta")
            self.assertEqual(
                runtime_env.build_channel(
                    app, environment={"ZAPRET_ZEN_BUILD_CHANNEL": "ci"}
                ),
                "development",
            )
            self.assertEqual(
                runtime_env.read_macos_info_plist(app)["CFBundleShortVersionString"],
                "3.3b3",
            )
            executable = contents / "MacOS" / "zapret-zen"
            executable.parent.mkdir()
            executable.write_bytes(b"x")
            self.assertEqual(runtime_env.build_channel(executable, environment={}), "beta")

    def test_missing_bundle_metadata_falls_back_without_raising(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "Zapret-Zen.app"
            self.assertEqual(runtime_env.read_macos_info_plist(missing), {})
            channel = runtime_env.build_channel(missing, environment={})
            self.assertIn(channel, {"development", "unknown"})
            self.assertNotEqual(channel, "stable")


class MacosManualUpdatePolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.addCleanup(self._temp.cleanup)

    def _context(self, channel: str = "stable") -> install_method.InstallContext:
        return detect_install_context(
            install_root=Path("/Applications/Zapret-Zen.app/Contents/MacOS"),
            executable=Path("/Applications/Zapret-Zen.app/Contents/MacOS/zapret-zen"),
            os_name="macos",
            env={"ZAPRET_ZEN_BUILD_CHANNEL": channel},
            machine="x86_64",
            use_native=False,
        )

    def test_macos_is_detected_and_uses_manual_updates(self) -> None:
        context = self._context("intel-beta")
        self.assertIs(context.method, InstallMethod.MACOS)
        self.assertTrue(context.manual_update_only)
        self.assertFalse(context.managed_by_package_manager)
        self.assertFalse(context.self_update_allowed)
        self.assertFalse(context.requires_elevation)
        self.assertEqual(context.build_channel, "beta")
        self.assertTrue(context.beta_build)
        self.assertIn("manual updates", context.block_reason.lower())
        self.assertIn("beta", context.block_reason)
        self.assertIn("stable", context.block_reason)
        self.assertIn("Zapret-Zen Beta by peshk0v", context.block_reason)
        self.assertIn("GitHub Releases", context.package_manager_hint)
        self.assertEqual(InstallMethod.parse("darwin"), InstallMethod.MACOS)
        self.assertTrue(InstallMethod.MACOS.is_linux is False)

    def test_stable_macos_context_has_no_beta_warning(self) -> None:
        context = self._context("stable")
        self.assertEqual(context.build_channel, "stable")
        self.assertFalse(context.beta_build)
        self.assertNotIn("intel-beta", context.block_reason)
        self.assertIn("in-app updater", context.block_reason)

    def test_macos_never_matches_update_assets(self) -> None:
        self.assertFalse(
            asset_matches(
                "zapret-zen-v3.3b3-macos-x86_64.zip",
                InstallMethod.MACOS,
                "x86_64",
            )
        )
        self.assertFalse(
            asset_matches(
                "zapret_zen_3.3_portable_win_x64.zip",
                InstallMethod.MACOS,
                "x86_64",
            )
        )

    def test_update_check_short_circuits_without_native_fetch(self) -> None:
        context = self._context("intel-beta")
        manager = updates.UpdatesManager(
            mock.Mock(),
            mock.Mock(),
            install_context=context,
        )
        with mock.patch.object(core_bridge, "check_app_update_json") as native_check:
            result = manager.fetch_latest_application_release(update_branch="prerelease")
        native_check.assert_not_called()
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["install_method"], "macos")
        self.assertFalse(result["self_update_allowed"])
        self.assertFalse(result["managed_by_package_manager"])
        self.assertEqual(result["build_channel"], "beta")
        self.assertIn("manual updates", str(result["error"]).lower())
        json.dumps(result)  # must remain JSON-serializable for UI/tests

    def test_self_update_methods_are_blocked(self) -> None:
        context = self._context("intel-beta")
        manager = updates.UpdatesManager(
            mock.Mock(),
            mock.Mock(),
            install_context=context,
        )
        with self.assertRaises(updates.UpdateManagedByPackageManager):
            manager.prepare_update({"latest_version": "3.3"})
        with self.assertRaises(updates.UpdateManagedByPackageManager):
            manager.prepare_local_update("/tmp/fake.dmg")
        with self.assertRaises(updates.UpdateManagedByPackageManager):
            manager.launch_update({"version": "3.3"})
        self.assertFalse(manager.supports_silent_staging)

    def test_beta_build_never_selects_stable_branch_asset(self) -> None:
        context = self._context("intel-beta")
        self.assertEqual(context.method.value, "macos")
        self.assertFalse(context.self_update_allowed)
        manager = updates.UpdatesManager(
            SimpleNamespace(),
            SimpleNamespace(),
            install_context=context,
        )
        result = manager.fetch_latest_application_release(update_branch="release")
        self.assertFalse(result["self_update_allowed"])
        self.assertEqual(result["build_channel"], "beta")
        self.assertEqual(result["update_branch"], "prerelease")
        self.assertNotIn("asset_name", result)


if __name__ == "__main__":
    unittest.main(verbosity=2)
