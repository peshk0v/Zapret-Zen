"""Pinned Zapret-Mods catalog: provenance, exclusion and embedding."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

CATALOG = ROOT / "core-rs" / "data" / "mods_catalog.json"
IMPORTER = ROOT / "scripts" / "import_zapret_mods.py"
SOURCE = ROOT.parent / "Zapret-Mods"


class ModsCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assertTrue(CATALOG.is_file(), "mods_catalog.json is missing")
        self.data = json.loads(CATALOG.read_text(encoding="utf-8"))

    def test_catalog_has_pinned_provenance_and_excludes_shizapret(self) -> None:
        self.assertEqual(self.data.get("schema_version"), 1)
        source = self.data.get("source") or {}
        self.assertEqual(source.get("branch"), "main")
        self.assertEqual(source.get("commit"), "20fd073a100a55f93df9022a984bdfe0e36a072e")
        self.assertEqual(source.get("url"), "https://github.com/peshk0v/Zapret-Mods")
        self.assertIn("Shizapret-Mod", self.data.get("excluded") or [])
        mods = self.data.get("mods") or []
        self.assertEqual(len(mods), 8)
        for mod in mods:
            text = f"{mod.get('id', '')} {mod.get('name', '')} {mod.get('folder', '')}".lower()
            self.assertNotIn("shizapret", text)
            self.assertEqual(mod.get("core"), "zapret2")
            self.assertTrue(mod.get("id"))
            self.assertTrue(mod.get("files"), f"{mod.get('id')} has no files")

    def test_importer_is_reproducible_when_source_repository_is_available(self) -> None:
        if not SOURCE.is_dir():
            self.skipTest("sibling Zapret-Mods repository is unavailable")
        result = subprocess.run(
            [sys.executable, str(IMPORTER), "--check"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_embedded_catalog_matches_committed_file(self) -> None:
        try:
            from zapret_zen.services import core_bridge
        except Exception as error:  # pragma: no cover
            self.skipTest(f"core_bridge unavailable: {error}")
        if not core_bridge.enabled():
            self.skipTest("native core is not built")
        embedded = core_bridge.mods_catalog_json()
        self.assertEqual(json.loads(embedded), self.data)

    def test_python_filter_excludes_shizapret(self) -> None:
        from zapret_zen.services.mods import _is_excluded_mod

        self.assertTrue(_is_excluded_mod("Shizapret-Mod"))
        self.assertTrue(_is_excluded_mod("", "shizapret_mod_hub", "SHIZAPRET MOD"))
        self.assertFalse(_is_excluded_mod("Canva", "canva_hub", "Canva Fix"))


if __name__ == "__main__":
    unittest.main()
