"""Regression checks for the updated Minecraft Fix mod and Minecraft service removal."""

from __future__ import annotations

import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

MOD_DIR = ROOT / "sample_data" / "default_mods" / "Minecraft-Fix"
MOD_CATALOG = ROOT / "core-rs" / "data" / "mods_catalog.json"
SERVICE_CATALOG = ROOT / "core-rs" / "data" / "service_catalog_netzapret.json"


class MinecraftModUpdateTests(unittest.TestCase):
    def test_main_strategy_uses_current_zapret2_minecraft_fix(self) -> None:
        text = (MOD_DIR / "Minecraft.bat").read_text(encoding="utf-8")
        block = (
            '--name="Minecraft" ^\n'
            "--filter-tcp=25565 ^\n"
            "--import=i ^\n"
            "--out-range=-n4 ^\n"
            "--payload=all ^\n"
            "--lua-desync=multisplit:pos=1:seqovl=582:seqovl_pattern=tls_4pda:payload=all ^\n"
            "--new ^\n"
            "%YoutubeWSProfile% ^"
        )
        self.assertIn(block, text)
        self.assertLess(text.index('--name="Minecraft"'), text.index("%YoutubeWSProfile%"))

    def test_every_strategy_file_has_a_25565_minecraft_profile(self) -> None:
        bats = sorted(MOD_DIR.glob("*.bat"))
        self.assertGreaterEqual(len(bats), 1)
        for bat in bats:
            with self.subTest(bat=bat.name):
                text = bat.read_text(encoding="utf-8")
                start_line = next(
                    line for line in text.splitlines() if line.startswith("start ") and "winws2.exe" in line
                )
                self.assertIn("25565", start_line)
                self.assertIn("--filter-tcp=25565 ^", text)
                self.assertIn('--name="Minecraft" ^', text)

    def test_alternatives_cover_fake_unknown_and_max_ru_methods(self) -> None:
        alt = (MOD_DIR / "Minecraft (ALT).bat").read_text(encoding="utf-8")
        self.assertIn("--lua-desync=fake:blob=tls_onetrust", alt)
        self.assertIn("seqovl_pattern=tls_onetrust:payload=all", alt)
        alt3 = (MOD_DIR / "Minecraft (ALT 3).bat").read_text(encoding="utf-8")
        self.assertIn("--lua-desync=fake:blob=tls_onetrust", alt3)
        self.assertIn("seqovl_pattern=tls_onetrust:payload=all", alt3)
        alt4 = (MOD_DIR / "Minecraft (ALT 4).bat").read_text(encoding="utf-8")
        self.assertIn("--lua-desync=fake:blob=stun", alt4)
        alt5 = (MOD_DIR / "Minecraft (ALT 5).bat").read_text(encoding="utf-8")
        self.assertIn("--lua-desync=fake:blob=tls_google", alt5)
        self.assertIn("seqovl_pattern=tls_google:payload=all", alt5)
        alt8 = (MOD_DIR / "Minecraft (ALT 8).bat").read_text(encoding="utf-8")
        self.assertIn('--name="Minecraft" ^', alt8)
        self.assertIn("--name=\"Domain TLS\" ^\n--filter-tcp=80,443 ^", alt8)

    def test_manifest_and_catalog_version_are_updated(self) -> None:
        manifest = json.loads((MOD_DIR / "mod.json").read_text(encoding="utf-8"))
        hub_manifest = json.loads(
            (MOD_DIR / "zapret-hub-mod.json").read_text(encoding="utf-8")
        )
        version = str(manifest.get("version") or "").strip()
        self.assertTrue(version)
        self.assertEqual(str(hub_manifest.get("version") or "").strip(), version)
        manifest_id = str(manifest.get("id") or "").strip()
        self.assertTrue(manifest_id)
        catalog = json.loads(MOD_CATALOG.read_text(encoding="utf-8"))
        entry = next(item for item in catalog["mods"] if item["id"] == manifest_id)
        self.assertEqual(entry["version"], version)
        for item in entry["files"]:
            path = MOD_DIR / item["path"]
            self.assertTrue(path.is_file(), item["path"])
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(digest, item["sha256"], item["path"])

    def test_builtin_minecraft_service_is_removed(self) -> None:
        catalog = json.loads(SERVICE_CATALOG.read_text(encoding="utf-8"))
        service_ids = {service["id"] for service in catalog["services"]}
        self.assertNotIn("minecraft", service_ids)
        from zapret_zen.services.service_catalog import SERVICE_CATEGORY_MEMBER_IDS

        self.assertNotIn("minecraft", SERVICE_CATEGORY_MEMBER_IDS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
