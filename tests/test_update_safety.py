from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from zapret_zen.bootstrap import _migrate_legacy_portable_data, _migrate_linux_legacy_xdg
from zapret_zen.services import update_auto, update_backups, update_guard, updates


class PreserveListTests(unittest.TestCase):
    def test_portable_flag_is_preserved_everywhere(self) -> None:
        root = Path(__file__).resolve().parents[1]
        ps1 = root / "src" / "zapret_zen" / "scripts" / "apply_update.ps1"
        rust = root / "core-rs" / "crates" / "zen-supervisor" / "src" / "win_update.rs"
        self.assertIn("portable.flag", update_backups._PRESERVE_NAMES)
        self.assertIn("portable.flag", rust.read_text(encoding="utf-8"))
        self.assertIn("portable.flag", ps1.read_text(encoding="utf-8"))

    @unittest.skipUnless(
        sys.platform.startswith("linux"), "Linux system install paths"
    )
    def test_linux_system_install_detection_reads_sys_executable(self) -> None:
        from zapret_zen import bootstrap
        from zapret_zen.services import platform_compat

        with (
            mock.patch.object(platform_compat, "IS_LINUX", True),
            mock.patch.object(bootstrap, "is_appimage", return_value=False),
            mock.patch.object(
                bootstrap,
                "is_homebrew_path",
                side_effect=lambda value: str(value).startswith("/home/linuxbrew"),
            ),
        ):
            # Installed deb/rpm layout: must inspect sys.executable without
            # raising NameError (regression test for the missing import).
            self.assertTrue(bootstrap._is_system_install(Path("/usr/lib/zapret-zen")))
            self.assertTrue(
                bootstrap._is_system_install(Path("/home/linuxbrew/.linuxbrew/Cellar/zapret-zen/3.1"))
            )
            self.assertFalse(bootstrap._is_system_install(Path("/tmp/zapret-zen-portable")))

    def test_updater_kills_the_rust_sidecar(self) -> None:
        root = Path(__file__).resolve().parents[1]
        ps1 = root / "src" / "zapret_zen" / "scripts" / "apply_update.ps1"
        rust = (root / "core-rs" / "crates" / "zen-supervisor" / "src" / "win_update.rs").read_text(encoding="utf-8")
        for template in (rust, ps1.read_text(encoding="utf-8")):
            self.assertIn("zapret-zen-core.exe", template)


@unittest.skipUnless(sys.platform.startswith("win"), "update guard is Windows-only")
class UpdateGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        (self.root / "portable.flag").write_text("", encoding="utf-8")
        (self.root / "cache").mkdir()
        self._patchers = [
            mock.patch.object(update_guard, "is_packaged_runtime", return_value=True),
            mock.patch.object(update_guard, "packaged_install_root", return_value=self.root),
        ]
        for patcher in self._patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._temp.cleanup)

    def _staging(self) -> Path:
        staging = self.root / "cache" / "pending_update"
        (staging / "payload").mkdir(parents=True, exist_ok=True)
        (staging / "payload" / "zapret_zen.exe").write_text("x", encoding="utf-8")
        return staging

    def _write_state(self, **fields: object) -> None:
        payload = {"phase": "launching", "attempts": 1, "backup_id": "b1", **fields}
        payload.setdefault("updated_at", "2020-01-01T00:00:00+00:00")
        (self.root / "cache" / "update_state.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_read_state_accepts_a_utf8_bom(self) -> None:
        path = self.root / "cache" / "update_state.json"
        path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"phase": "rolled_back"}).encode("utf-8"))
        self.assertEqual(update_guard.read_update_state().get("phase"), "rolled_back")

    def test_installed_arms_launching(self) -> None:
        update_guard.write_update_state(phase="installed", backup_id="b1", attempts=0)
        self.assertEqual(update_guard.evaluate_startup_update_state(), "continue")
        state = update_guard.read_update_state()
        self.assertEqual(state["phase"], "launching")
        self.assertEqual(state["attempts"], 1)

    def test_recent_launching_does_not_rollback(self) -> None:
        update_guard.write_update_state(phase="installed", backup_id="b1", attempts=0)
        self.assertEqual(update_guard.evaluate_startup_update_state(), "continue")
        self.assertEqual(update_guard.evaluate_startup_update_state(), "continue")
        self.assertEqual(update_guard.read_update_state()["phase"], "launching")

    def test_stale_launching_without_payload_marks_unhealthy(self) -> None:
        staging = self._staging()
        self._write_state(phase="launching", attempts=1, backup_id="b1")
        self.assertEqual(update_guard.evaluate_startup_update_state(), "continue")
        self.assertEqual(update_guard.read_update_state()["phase"], "unhealthy")
        self.assertFalse(staging.exists())

    def test_stale_launching_without_backup_discards_staging(self) -> None:
        staging = self._staging()
        self._write_state(phase="launching", attempts=1, backup_id="")
        self.assertEqual(update_guard.evaluate_startup_update_state(), "continue")
        self.assertEqual(update_guard.read_update_state()["phase"], "unhealthy")
        self.assertFalse(staging.exists())

    def test_apply_pending_staged_update_skips_after_rollback(self) -> None:
        update_guard.write_update_state(phase="rolled_back", version="3.1.0")
        discard = mock.Mock()
        context = SimpleNamespace(
            updates=SimpleNamespace(discard_staged_update=discard),
            logging=SimpleNamespace(log=mock.Mock()),
        )
        with mock.patch.object(update_auto, "is_packaged_runtime", return_value=True):
            applied = update_auto.apply_pending_staged_update(context)
        self.assertFalse(applied)
        discard.assert_called_once()


@unittest.skipUnless(sys.platform.startswith("linux"), "XDG migration is Linux-only")
class LegacyXdgMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.home = Path(self._temp.name) / "home"
        self.home.mkdir()
        self.legacy_data = self.home / ".local" / "share" / "Zapret-Zen"
        self.legacy_config = self.home / ".config" / "Zapret-Zen"
        self.target = self.home / ".zapret-zen"
        self._env = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "XDG_DATA_HOME": "",
                "XDG_CONFIG_HOME": "",
            },
            clear=False,
        )
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_copies_the_3_0_profile_without_overwriting(self) -> None:
        (self.legacy_data / "data").mkdir(parents=True)
        (self.legacy_data / "data" / "settings.json").write_text(
            '{"theme":"dark"}', encoding="utf-8"
        )
        (self.legacy_data / "mods" / "pack").mkdir(parents=True)
        (self.legacy_data / "mods" / "pack" / "mod.json").write_text(
            "{}", encoding="utf-8"
        )
        (self.legacy_config / "configs").mkdir(parents=True)
        (self.legacy_config / "configs" / "list-general-user.txt").write_text(
            "example.com\n", encoding="utf-8"
        )
        (self.legacy_config / "themes" / "neon").mkdir(parents=True)
        # The new profile already exists: its files must win.
        (self.target / "data").mkdir(parents=True)
        (self.target / "data" / "settings.json").write_text(
            '{"theme":"light"}', encoding="utf-8"
        )

        copied = _migrate_linux_legacy_xdg(self.target)

        self.assertTrue(copied)
        self.assertEqual(
            (self.target / "data" / "settings.json").read_text(encoding="utf-8"),
            '{"theme":"light"}',
        )
        self.assertTrue((self.target / "mods" / "pack" / "mod.json").is_file())
        self.assertTrue(
            (self.target / "configs" / "list-general-user.txt").is_file()
        )
        self.assertTrue((self.target / "themes" / "neon").is_dir())
        self.assertTrue((self.target / ".legacy_xdg_migrated").is_file())

    def test_rerun_is_a_noop(self) -> None:
        (self.legacy_data / "data").mkdir(parents=True)
        (self.legacy_data / "data" / "settings.json").write_text(
            "{}", encoding="utf-8"
        )
        self.assertTrue(_migrate_linux_legacy_xdg(self.target))
        (self.target / "data" / "settings.json").write_text(
            '{"theme":"x"}', encoding="utf-8"
        )
        self.assertFalse(_migrate_linux_legacy_xdg(self.target))
        self.assertEqual(
            (self.target / "data" / "settings.json").read_text(encoding="utf-8"),
            '{"theme":"x"}',
        )


class LegacyDataMigrationTests(unittest.TestCase):
    def test_copies_legacy_settings_into_an_empty_appdata_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install"
            data = root / "appdata"
            (install / "data").mkdir(parents=True)
            (install / "data" / "settings.json").write_text('{"theme":"dark"}', encoding="utf-8")
            (install / "data" / "components.json").write_text("[]", encoding="utf-8")

            self.assertTrue(_migrate_legacy_portable_data(install, data))
            self.assertEqual((data / "data" / "settings.json").read_text(encoding="utf-8"), '{"theme":"dark"}')
            self.assertTrue((data / "data" / "components.json").exists())

    def test_does_not_restore_settings_after_a_deliberate_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install"
            data = root / "appdata"
            (install / "data").mkdir(parents=True)
            (install / "data" / "settings.json").write_text('{"theme":"dark"}', encoding="utf-8")

            self.assertTrue(_migrate_legacy_portable_data(install, data))
            (data / "data" / "settings.json").unlink()
            self.assertFalse(_migrate_legacy_portable_data(install, data))
            self.assertFalse((data / "data" / "settings.json").exists())

    def test_does_not_overwrite_an_existing_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install"
            data = root / "appdata"
            (install / "data").mkdir(parents=True)
            (install / "data" / "settings.json").write_text('{"theme":"old"}', encoding="utf-8")
            (data / "data").mkdir(parents=True)
            (data / "data" / "settings.json").write_text('{"theme":"new"}', encoding="utf-8")

            self.assertFalse(_migrate_legacy_portable_data(install, data))
            self.assertEqual((data / "data" / "settings.json").read_text(encoding="utf-8"), '{"theme":"new"}')

    def test_no_legacy_data_is_a_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(_migrate_legacy_portable_data(root / "install", root / "appdata"))


@unittest.skipUnless(sys.platform.startswith("win"), "background staging is Windows-only")
class StageClearsRollbackStateTests(unittest.TestCase):
    def _stage(self, root: Path, phase: str) -> dict:
        (root / "portable.flag").write_text("", encoding="utf-8")
        (root / "cache").mkdir()
        with mock.patch.object(update_guard, "is_packaged_runtime", return_value=True), \
             mock.patch.object(update_guard, "packaged_install_root", return_value=root):
            update_guard.write_update_state(phase=phase, version="3.1.0")
            temp_root = root / "download"
            extract_root = temp_root / "payload"
            extract_root.mkdir(parents=True)
            (extract_root / "zapret_zen.exe").write_text("x", encoding="utf-8")
            storage = SimpleNamespace(
                paths=SimpleNamespace(cache_dir=root / "cache"),
                write_json=lambda path, payload: Path(path).write_text(json.dumps(payload), encoding="utf-8"),
            )
            context = updates.detect_install_context(
                install_root=root,
                executable=root / "zapret_zen.exe",
                os_name="windows",
                env={},
                use_native=False,
            )
            manager = updates.UpdatesManager(
                storage, SimpleNamespace(log=mock.Mock()), install_context=context
            )
            manager.stage_prepared_update(
                {
                    "temp_root": str(temp_root),
                    "extract_root": str(extract_root),
                    "version": "3.2.0",
                }
            )
            return update_guard.read_update_state()

    def test_staging_a_new_package_clears_rolled_back_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self._stage(Path(tmp), "rolled_back"), {})

    def test_staging_does_not_clear_an_in_progress_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self._stage(Path(tmp), "installed").get("phase"), "installed")


class StagedAppImageUpdateTests(unittest.TestCase):
    def _run(self, prepared: dict, *, auto_update: bool = True):
        launch = mock.Mock(return_value={"mode": "detached", "helper": "shell"})
        discard = mock.Mock()
        updates_ns = SimpleNamespace(
            supports_silent_staging=True,
            discard_staged_update=discard,
            consume_staged_update=mock.Mock(return_value=prepared),
            launch_update=launch,
            install_context=SimpleNamespace(method="linux_appimage"),
        )
        backups = SimpleNamespace(create_update_backup=mock.Mock(), prune=mock.Mock())
        context = SimpleNamespace(
            updates=updates_ns,
            logging=SimpleNamespace(log=mock.Mock()),
            settings=SimpleNamespace(
                get=lambda: SimpleNamespace(
                    auto_update_enabled=auto_update, update_backup_keep_count=2
                )
            ),
            update_backups=backups,
        )
        with mock.patch.object(update_auto, "is_packaged_runtime", return_value=True), \
             mock.patch.object(update_auto, "read_update_state", return_value={}), \
             mock.patch.object(update_auto, "write_update_state") as write_state, \
             mock.patch.object(update_auto, "clear_update_state"), \
             mock.patch.object(
                 update_auto.UpdatesManager,
                 "_version_key",
                 side_effect=lambda value: tuple(str(value).split("."))
                 if value
                 else ("0",),
             ):
            applied = update_auto.apply_pending_staged_update(context)
        return applied, launch, discard, backups, write_state

    def test_appimage_staged_update_skips_tree_backup(self) -> None:
        prepared = {
            "kind": "appimage",
            "version": "9.9",
            "package_path": "/tmp/new.AppImage",
        }
        applied, launch, discard, backups, write_state = self._run(prepared)
        self.assertTrue(applied)
        launch.assert_called_once_with(prepared)
        discard.assert_not_called()
        backups.create_update_backup.assert_not_called()
        write_state.assert_called_once()

    def test_same_version_hotfix_appimage_is_applied(self) -> None:
        from zapret_zen import __version__

        prepared = {
            "kind": "appimage",
            "version": __version__,
            "hotfix": True,
            "package_path": "/tmp/new.AppImage",
        }
        applied, launch, discard, _backups, _write_state = self._run(prepared)
        self.assertTrue(applied)
        launch.assert_called_once_with(prepared)
        discard.assert_not_called()

    def test_same_version_non_hotfix_appimage_is_skipped(self) -> None:
        from zapret_zen import __version__

        prepared = {
            "kind": "appimage",
            "version": __version__,
            "package_path": "/tmp/new.AppImage",
        }
        applied, launch, discard, _backups, _write_state = self._run(prepared)
        self.assertFalse(applied)
        launch.assert_not_called()
        discard.assert_called_once()


class VersionKeyTests(unittest.TestCase):
    def test_newer_minor_and_patch_releases_sort_above_the_base(self) -> None:
        key = updates.UpdatesManager._version_key
        self.assertGreater(key("3.1"), key("3.0"))
        self.assertGreater(key("3.0.1"), key("3.0"))
        self.assertGreater(key("4.0"), key("3.0"))
        self.assertGreater(key("2.2"), key("2.1d"))
        self.assertGreater(key("2.2p1"), key("2.2"))
        self.assertGreater(key("2.2p2"), key("2.2p1"))

    def test_equal_releases_and_pre_releases(self) -> None:
        key = updates.UpdatesManager._version_key
        self.assertEqual(key("3.0"), key("3.0.0"))
        self.assertLess(key("3.0d"), key("3.0"))
        self.assertGreater(key("3.1d"), key("3.0"))


class UpdatePromptMarkdownTests(unittest.TestCase):
    def test_strip_markdown_images_is_a_staticmethod(self) -> None:
        import inspect

        from zapret_zen.ui.main_window import MainWindow

        descriptor = inspect.getattr_static(MainWindow, "_strip_markdown_images")
        self.assertIsInstance(descriptor, staticmethod)
        cleaned = descriptor.__func__(
            "v3.1b14\n<img src='x'>![logo](https://example.com/logo.png)\nBody"
        )
        self.assertEqual(cleaned, "v3.1b14\n\nBody")


class CmdLaunchQuotingTests(unittest.TestCase):
    """The launcher is passed as a separate argv item to cmd.exe."""

    def test_rust_launcher_passes_cmd_path_as_argument(self) -> None:
        root = Path(__file__).resolve().parents[1]
        source = (root / "core-rs" / "crates" / "zen-platform" / "src" / "process.rs").read_text(encoding="utf-8")
        self.assertIn('Command::new("cmd.exe")', source)
        self.assertIn('.arg("/d")', source)
        self.assertIn('.arg("/c")', source)
        self.assertIn(".arg(launcher)", source)
        self.assertNotIn('format!("cmd.exe /c', source)
