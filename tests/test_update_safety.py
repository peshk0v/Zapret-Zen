from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from zapret_zen.bootstrap import _migrate_legacy_portable_data
from zapret_zen.services import update_auto, update_backups, update_guard, updates, win_update_launch


class PreserveListTests(unittest.TestCase):
    def test_portable_flag_is_preserved_everywhere(self) -> None:
        ps1 = Path(__file__).resolve().parents[1] / "src" / "zapret_zen" / "scripts" / "apply_update.ps1"
        self.assertIn("portable.flag", update_backups._PRESERVE_NAMES)
        self.assertIn("portable.flag", updates._PS1_TEMPLATE)
        self.assertIn("portable.flag", update_guard._ROLLBACK_PS1_TEMPLATE)
        self.assertIn("portable.flag", ps1.read_text(encoding="utf-8"))

    def test_updater_kills_the_rust_sidecar(self) -> None:
        ps1 = Path(__file__).resolve().parents[1] / "src" / "zapret_zen" / "scripts" / "apply_update.ps1"
        for template in (updates._PS1_TEMPLATE, update_guard._ROLLBACK_PS1_TEMPLATE, ps1.read_text(encoding="utf-8")):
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
        with mock.patch.object(update_guard, "_spawn_rollback", return_value=True) as spawn:
            update_guard.write_update_state(phase="installed", backup_id="b1", attempts=0)
            self.assertEqual(update_guard.evaluate_startup_update_state(), "continue")
            self.assertEqual(update_guard.evaluate_startup_update_state(), "continue")
            spawn.assert_not_called()
        self.assertEqual(update_guard.read_update_state()["phase"], "launching")

    def test_stale_launching_rolls_back_and_discards_staging(self) -> None:
        staging = self._staging()
        self._write_state(phase="launching", attempts=1, backup_id="b1")
        with mock.patch.object(update_guard, "_spawn_rollback", return_value=True) as spawn:
            self.assertEqual(update_guard.evaluate_startup_update_state(), "rollback")
            spawn.assert_called_once_with("b1")
        self.assertEqual(update_guard.read_update_state()["phase"], "rolling_back")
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

    def test_rollback_spawns_via_the_quoted_helper(self) -> None:
        payload = self.root / "backups" / "update" / "b1" / "payload"
        payload.mkdir(parents=True)
        (payload / "zapret_zen.exe").write_text("x", encoding="utf-8")
        with mock.patch.object(update_guard, "launch_detached_cmd") as launch:
            spawned = update_guard._spawn_rollback("b1")
        self.assertTrue(spawned)
        launch.assert_called_once()
        launcher = Path(launch.call_args[0][0])
        self.assertEqual(launcher.suffix, ".cmd")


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


class CmdLaunchQuotingTests(unittest.TestCase):
    """cmd.exe /c осмысляет `(` в путях как группировку — кавычки обязательны."""

    def test_helper_quotes_a_path_with_parentheses(self) -> None:
        path = r"C:\Users\7IMS(A~1\AppData\Local\Temp\zapret_zen_updates\apply.cmd"
        with mock.patch.object(win_update_launch.subprocess, "Popen") as popen:
            win_update_launch.launch_detached_cmd(Path(path), cwd=r"C:\7ims (admin)\zz")
        popen.assert_called_once()
        cmd_line = popen.call_args[0][0]
        self.assertTrue(cmd_line.startswith('cmd.exe /c ""'))
        self.assertIn(path, cmd_line)

    @unittest.skipUnless(sys.platform.startswith("win"), "the launcher is Windows-only")
    def test_update_launch_uses_the_quoted_helper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install"
            install.mkdir()
            (root / "src").mkdir()
            prepared = {
                "extract_root": str(root / "src"),
                "temp_root": str(root / "tmp"),
                "launch_exe": str(root / "src" / "zapret_zen.exe"),
                "version": "3.0",
            }
            storage = SimpleNamespace(paths=SimpleNamespace(install_root=install))
            context = updates.detect_install_context(
                install_root=install,
                executable=install / "zapret_zen.exe",
                os_name="windows",
                env={},
                use_native=False,
            )
            manager = updates.UpdatesManager(
                storage, SimpleNamespace(log=mock.Mock()), install_context=context
            )
            with mock.patch.object(updates, "launch_detached_cmd") as launch, \
                 mock.patch.object(updates.tempfile, "gettempdir", return_value=str(root / "temp")):
                (root / "temp").mkdir()
                manager.launch_update(prepared)
            launch.assert_called_once()
            launcher = Path(launch.call_args[0][0])
            self.assertEqual(launcher.suffix, ".cmd")
            self.assertTrue(launcher.exists())
