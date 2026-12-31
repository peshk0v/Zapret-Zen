"""Tests for the release-time Zapret-Mods sync helper."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import sync_zapret_mods  # noqa: E402


def _write_manifest(folder: Path, mod_id: str, name: str = "", version: str = "1.0.0") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "mod.json").write_text(
        json.dumps(
            {
                "id": mod_id,
                "name": name or mod_id,
                "version": version,
                "core": "zapret2",
            }
        ),
        encoding="utf-8",
    )


class SyncZapretModsTests(unittest.TestCase):
    def test_sync_updates_existing_adds_new_removes_stale_and_excludes_shizapret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "Zapret-Mods"
            target = root / "default_mods"
            _write_manifest(source / "Existing", "existing", "Existing Mod", "2.0.0")
            (source / "Existing" / "strategy.bat").write_text("new strategy\n", encoding="utf-8")
            (source / "Existing" / ".git").mkdir()
            (source / "Existing" / ".git" / "config").write_text("secret", encoding="utf-8")
            _write_manifest(source / "NewMod", "new-mod", "New Mod")
            (source / "NewMod" / "lists").mkdir()
            (source / "NewMod" / "lists" / "list-general.txt").write_text("a.example\n", encoding="utf-8")
            _write_manifest(source / "Shizapret-Mod", "shizapret", "SHIZAPRET MOD")
            (source / "scripts").mkdir()
            (source / "scripts" / "validate.py").write_text("pass\n", encoding="utf-8")

            (target / "Existing").mkdir(parents=True)
            (target / "Existing" / "old.bat").write_text("old strategy\n", encoding="utf-8")
            _write_manifest(target / "RemovedMod", "removed-mod", "Removed Mod")

            summary = sync_zapret_mods.sync_mods(source, target)

            self.assertEqual(summary["mods"], 2)
            self.assertEqual(summary["added"], ["NewMod"])
            self.assertEqual(summary["updated"], ["Existing"])
            self.assertEqual(summary["removed"], ["RemovedMod"])
            self.assertEqual(
                (target / "Existing" / "strategy.bat").read_text(encoding="utf-8"),
                "new strategy\n",
            )
            self.assertFalse((target / "Existing" / "old.bat").exists())
            self.assertFalse((target / "Existing" / ".git").exists())
            self.assertTrue((target / "NewMod" / "lists" / "list-general.txt").is_file())
            self.assertFalse((target / "RemovedMod").exists())
            self.assertFalse((target / "Shizapret-Mod").exists())
            self.assertFalse((target / "scripts").exists())

    def test_sync_rejects_missing_or_empty_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "default_mods"
            with self.assertRaises(ValueError):
                sync_zapret_mods.sync_mods(root / "missing", target)
            (root / "empty-source").mkdir()
            with self.assertRaises(ValueError):
                sync_zapret_mods.sync_mods(root / "empty-source", target)

    def test_sync_rejects_invalid_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "Zapret-Mods"
            target = root / "default_mods"
            (source / "Broken").mkdir(parents=True)
            (source / "Broken" / "mod.json").write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                sync_zapret_mods.sync_mods(source, target)


if __name__ == "__main__":
    unittest.main(verbosity=2)
