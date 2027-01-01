"""Roblox service hosts entries must work on Linux/macOS as well as Windows."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from zapret_zen.services import platform_compat
from zapret_zen.services import files as files_module
from zapret_zen.services.files import FilesManager
from zapret_zen.ui.main_window import MainWindow


class ServiceHostsCrossPlatformTests(unittest.TestCase):
    def _manager(self, root: Path, selected: list[str]) -> FilesManager:
        paths = SimpleNamespace(
            data_dir=root / "data",
            configs_dir=root / "configs",
            default_packs_dir=root / "default_packs",
            mods_dir=root / "mods",
            runtime_dir=root / "runtime",
            merged_runtime_dir=root / "merged",
            install_root=root,
        )
        for directory in (
            paths.data_dir,
            paths.configs_dir,
            paths.default_packs_dir,
            paths.mods_dir,
            paths.runtime_dir,
            paths.merged_runtime_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        storage = SimpleNamespace(
            paths=paths,
            read_json=lambda path, default=None: default,
        )
        settings = SimpleNamespace(
            get=lambda: SimpleNamespace(selected_service_ids=list(selected))
        )
        return FilesManager(storage, settings)

    def test_roblox_hosts_are_collected_for_service_selection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), ["roblox"])
            entries = manager.collect_mod_hosts_entries()
        self.assertIn("23.47.124.101 tr.rbxcdn.com", entries)
        self.assertIn("23.47.124.78 tr.rbxcdn.com", entries)

    def test_files_manager_applies_managed_block_and_skips_unchanged_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hosts_path = root / "hosts"
            hosts_path.write_text("127.0.0.1 localhost\n", encoding="utf-8")
            manager = self._manager(root, ["roblox"])
            entries = manager.collect_mod_hosts_entries()
            written: list[str] = []

            def fake_write(text: str) -> tuple[bool, str]:
                written.append(text)
                hosts_path.write_text(text, encoding="utf-8")
                return True, ""

            with mock.patch.object(FilesManager, "SYSTEM_HOSTS_PATH", hosts_path), mock.patch.object(
                files_module.platform, "write_system_hosts", side_effect=fake_write
            ) as writer:
                ok, error = manager.apply_system_hosts(entries)
                self.assertTrue(ok, error)
                self.assertEqual(len(written), 1)
                content = hosts_path.read_text(encoding="utf-8")
                self.assertIn("# === Zapret Zen START ===", content)
                self.assertIn("23.47.124.101 tr.rbxcdn.com", content)
                self.assertIn("23.47.124.78 tr.rbxcdn.com", content)

                ok, error = manager.apply_system_hosts(entries)
                self.assertTrue(ok, error)
                self.assertEqual(writer.call_count, 1)
                self.assertEqual(hosts_path.read_text(encoding="utf-8"), content)

    def test_local_sync_uses_python_platform_writer_on_linux_and_macos(self) -> None:
        files = SimpleNamespace(
            collect_mod_hosts_entries=mock.Mock(
                return_value=["23.47.124.101 tr.rbxcdn.com"]
            ),
            apply_system_hosts=mock.Mock(return_value=(True, "")),
        )
        dummy = SimpleNamespace(
            context=SimpleNamespace(
                files=files,
                logging=SimpleNamespace(log=mock.Mock()),
            ),
            _current_file_list_filter="",
            _toast_notification=mock.Mock(),
            _submit_backend_task=mock.Mock(),
            _t=lambda ru, en="": en or ru,
        )
        with mock.patch.object(platform_compat, "IS_WINDOWS", False):
            self.assertTrue(
                MainWindow._sync_local_system_hosts(dummy, notify=True)
            )
        files.apply_system_hosts.assert_called_once_with(
            ["23.47.124.101 tr.rbxcdn.com"]
        )
        dummy._toast_notification.assert_called_once()
        self.assertEqual(dummy._toast_notification.call_args.args[0], "success")

    def test_revert_and_windows_fallback_behavior(self) -> None:
        files = SimpleNamespace(
            collect_mod_hosts_entries=mock.Mock(
                return_value=["23.47.124.101 tr.rbxcdn.com"]
            ),
            apply_system_hosts=mock.Mock(return_value=(True, "")),
        )
        dummy = SimpleNamespace(
            context=SimpleNamespace(
                files=files,
                logging=SimpleNamespace(log=mock.Mock()),
            ),
            _current_file_list_filter="",
            _toast_notification=mock.Mock(),
            _submit_backend_task=mock.Mock(),
            _t=lambda ru, en="": en or ru,
            _sync_local_system_hosts=lambda *, revert=False, notify=False: MainWindow._sync_local_system_hosts(
                dummy, revert=revert, notify=notify
            ),
        )
        with mock.patch.object(platform_compat, "IS_WINDOWS", False):
            MainWindow._revert_system_hosts(dummy)
        files.apply_system_hosts.assert_called_once_with([])
        self.assertEqual(dummy._toast_notification.call_args.args[0], "success")

        files.apply_system_hosts.reset_mock()
        files.collect_mod_hosts_entries.reset_mock()
        with mock.patch.object(platform_compat, "IS_WINDOWS", True):
            MainWindow._apply_system_hosts(dummy)
        files.apply_system_hosts.assert_not_called()
        dummy._submit_backend_task.assert_called_once_with(
            "apply_system_hosts", {"action": "apply"}
        )

    def test_apply_system_hosts_uses_local_writer_when_not_windows(self) -> None:
        files = SimpleNamespace(
            collect_mod_hosts_entries=mock.Mock(
                return_value=["23.47.124.101 tr.rbxcdn.com"]
            ),
            apply_system_hosts=mock.Mock(return_value=(True, "")),
        )
        dummy = SimpleNamespace(
            context=SimpleNamespace(
                files=files,
                logging=SimpleNamespace(log=mock.Mock()),
            ),
            _current_file_list_filter="",
            _toast_notification=mock.Mock(),
            _submit_backend_task=mock.Mock(),
            _t=lambda ru, en="": en or ru,
            _sync_local_system_hosts=lambda *, revert=False, notify=False: MainWindow._sync_local_system_hosts(
                dummy, revert=revert, notify=notify
            ),
        )
        with mock.patch.object(platform_compat, "IS_WINDOWS", False):
            MainWindow._apply_system_hosts(dummy)
        files.apply_system_hosts.assert_called_once_with(
            ["23.47.124.101 tr.rbxcdn.com"]
        )
        dummy._submit_backend_task.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
