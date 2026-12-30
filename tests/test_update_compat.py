"""Files written by the 3.0 (full-Python) updater must stay readable."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from zapret_zen.dev_components import tg_asset_name
from zapret_zen.services import core_bridge


def _paths_json(root: Path) -> str:
    return json.dumps(
        {
            "install_root": str(root),
            "core_dir": str(root / "core"),
            "runtime_dir": str(root / "runtime"),
            "configs_dir": str(root / "configs"),
            "default_packs_dir": str(root / "default_packs"),
            "mods_dir": str(root / "mods"),
            "merged_runtime_dir": str(root / "merged_runtime"),
            "backups_dir": str(root / "backups"),
            "cache_dir": str(root / "cache"),
            "logs_dir": str(root / "logs"),
            "data_dir": str(root / "data"),
            "ui_assets_dir": str(root / "ui_assets"),
            "themes_dir": str(root / "themes"),
            "is_portable": True,
        }
    )


class LegacyUpdateStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        (self.root / "cache").mkdir()
        self.paths = _paths_json(self.root)

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_old_update_state_is_read(self) -> None:
        state = {
            "phase": "launching",
            "attempts": 1,
            "backup_id": "20250101-120000_3.0",
            "version": "3.0",
            "updated_at": "2025-01-01T12:00:00+00:00",
        }
        (self.root / "cache" / "update_state.json").write_text(
            json.dumps(state, indent=2), encoding="utf-8"
        )
        payload = json.loads(core_bridge.read_update_state_json(self.paths))
        self.assertEqual(payload["phase"], "launching")
        self.assertEqual(payload["backup_id"], state["backup_id"])

    def test_state_merge_keeps_unknown_legacy_keys(self) -> None:
        (self.root / "cache" / "update_state.json").write_text(
            json.dumps({"phase": "installed", "legacy_note": "keep-me"}),
            encoding="utf-8",
        )
        merged = json.loads(
            core_bridge.write_update_state_json(
                self.paths, json.dumps({"phase": "healthy"})
            )
        )
        self.assertEqual(merged["phase"], "healthy")
        self.assertEqual(merged["legacy_note"], "keep-me")

    def test_old_staged_manifest_is_consumable(self) -> None:
        staging = self.root / "cache" / "pending_update"
        payload = staging / "payload"
        payload.mkdir(parents=True)
        exe = payload / "zapret_zen.exe"
        exe.write_text("x", encoding="utf-8")
        manifest = {
            "temp_root": str(payload),
            "extract_root": str(payload),
            "launch_exe": str(exe),
            "version": "3.1.0",
        }
        (staging / "pending_update.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        info = json.loads(core_bridge.staged_update_info_json(self.paths, True))
        self.assertEqual(info["version"], "3.1.0")
        self.assertEqual(info["launch_exe"], manifest["launch_exe"])

    def test_old_backup_metadata_is_listed(self) -> None:
        backup = self.root / "backups" / "update" / "20250101-120000_3.0"
        (backup / "payload").mkdir(parents=True)
        (backup / "payload" / "zapret_zen.exe").write_text("x", encoding="utf-8")
        (backup / "backup.json").write_text(
            json.dumps(
                {
                    "id": backup.name,
                    "version_from": "3.0",
                    "created_at": "2025-01-01T12:00:00+00:00",
                    "size_bytes": 1,
                    "kind": "update",
                }
            ),
            encoding="utf-8",
        )
        items = json.loads(core_bridge.list_update_backups_json(self.paths))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["version_from"], "3.0")
        self.assertEqual(items[0]["id"], backup.name)

    def test_old_build_stamp_file_is_ignored_safely(self) -> None:
        (self.root / "cache" / "installed_build_stamp.json").write_text(
            json.dumps(
                {
                    "installed_at": "2025-01-01T12:00:00+00:00",
                    "exe_mtime": "2025-01-01T12:00:00+00:00",
                }
            ),
            encoding="utf-8",
        )
        # Recorded again on the first start of the new build without raising.
        core_bridge.record_installed_build_stamp(self.paths, True)
        stamp = json.loads(
            (self.root / "cache" / "installed_build_stamp.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertIn("installed_at", stamp)


class LegacySettingsTests(unittest.TestCase):
    def test_settings_from_3_0_load_with_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text(
                json.dumps(
                    {
                        "theme": "dark",
                        "language": "ru",
                        "auto_update_enabled": True,
                        "update_branch": "release",
                        "dismissed_component_updates": {"zapret": "2.9"},
                        "selected_service_ids": ["discord"],
                        "routing_rules": [{"id": "r"}],
                    }
                ),
                encoding="utf-8",
            )
            raw = core_bridge.settings_load_json(str(path))
            self.assertIsNotNone(raw)
            data = json.loads(raw)
            self.assertEqual(data["theme"], "dark")
            self.assertEqual(data["language"], "ru")
            self.assertTrue(data["check_updates_on_start"])
            # New keys get defaults; the removed component-update key survives.
            self.assertIn("accent_color", data)
            self.assertEqual(data["dismissed_component_updates"], {"zapret": "2.9"})


class ComponentAssetTests(unittest.TestCase):
    def test_tg_asset_names(self) -> None:
        self.assertEqual(
            tg_asset_name("linux", "x86_64"),
            "tg-ws-proxy-x86_64-unknown-linux-musl.tar.gz",
        )
        self.assertEqual(
            tg_asset_name("linux", "aarch64"),
            "tg-ws-proxy-aarch64-unknown-linux-musl.tar.gz",
        )
        self.assertEqual(
            tg_asset_name("win32", "AMD64"),
            "tg-ws-proxy-x86_64-pc-windows-gnu.zip",
        )
        self.assertEqual(tg_asset_name("win32", "ARM64"), "")


if __name__ == "__main__":
    unittest.main()
