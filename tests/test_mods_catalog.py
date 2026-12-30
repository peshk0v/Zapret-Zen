"""Pinned Zapret-Mods catalog: provenance, exclusion and embedding."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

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
        self.assertEqual(source.get("commit"), "52d172bbb9b29925f6c02f7191bb37e9464ea060")
        self.assertEqual(source.get("url"), "https://github.com/peshk0v/Zapret-Mods")
        self.assertIn("Shizapret-Mod", self.data.get("excluded") or [])
        mods = self.data.get("mods") or []
        self.assertEqual(len(mods), 9)
        self.assertIn("faceit", {mod.get("id") for mod in mods})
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


class ModsCatalogCacheTests(unittest.TestCase):
    def _manager(self, cache_dir: Path, *, index_url: str = "") -> tuple[object, dict[Path, object]]:
        from zapret_zen.services.mods import ModsManager

        files: dict[Path, object] = {}

        def write_json(path: Path, payload: object) -> None:
            files[Path(path)] = payload

        def read_json(path: Path, default: object = None) -> object:
            return files.get(Path(path), default)

        storage = SimpleNamespace(
            paths=SimpleNamespace(cache_dir=cache_dir),
            write_json=write_json,
            read_json=read_json,
        )
        logging = SimpleNamespace(log=lambda *args, **kwargs: None)
        settings = SimpleNamespace(
            get=lambda: SimpleNamespace(mods_index_url=index_url)
        )
        manager = object.__new__(ModsManager)
        manager.storage = storage
        manager.logging = logging
        manager.settings = settings
        manager._repo_catalog = {}
        return manager, files

    def test_first_run_seeds_embedded_catalog_into_the_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            manager, files = self._manager(cache_dir)
            embedded = {
                "mods": [
                    {
                        "id": "canva",
                        "name": "Canva Fix",
                        "folder": "Canva",
                        "description": "Canva",
                        "version": "1.0.0",
                        "core": "zapret2",
                    }
                ]
            }
            with mock.patch(
                "zapret_zen.services.core_bridge.mods_catalog_json",
                return_value=json.dumps(embedded),
            ):
                manager._ensure_catalog_cache()
        index = files.get(cache_dir / "mods_index.json")
        self.assertIsInstance(index, list)
        self.assertEqual(index[0]["id"], "canva")
        self.assertIn("canva", files.get(cache_dir / "mods_catalog.json", {}))

    def test_existing_cache_and_remote_index_url_are_not_overwritten(self) -> None:
        for index_url in ("", "https://example.invalid/mods.json"):
            with self.subTest(index_url=index_url), tempfile.TemporaryDirectory() as tmp:
                cache_dir = Path(tmp)
                manager, files = self._manager(cache_dir, index_url=index_url)
                existing = [{"id": "local", "name": "Local"}]
                files[cache_dir / "mods_index.json"] = existing
                with mock.patch(
                    "zapret_zen.services.core_bridge.mods_catalog_json",
                    side_effect=AssertionError("must not seed"),
                ):
                    manager._ensure_catalog_cache()
                self.assertEqual(files[cache_dir / "mods_index.json"], existing)

    def test_remote_index_url_does_not_seed_an_empty_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            manager, files = self._manager(
                cache_dir, index_url="https://example.invalid/mods.json"
            )
            with mock.patch(
                "zapret_zen.services.core_bridge.mods_catalog_json",
                side_effect=AssertionError("must not seed"),
            ):
                manager._ensure_catalog_cache()
            self.assertNotIn(cache_dir / "mods_index.json", files)


if __name__ == "__main__":
    unittest.main()
