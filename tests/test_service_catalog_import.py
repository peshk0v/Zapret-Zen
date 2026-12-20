"""Offline tests for the NetZapret catalog importer and CI validator."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMPORTER_PATH = ROOT / "scripts" / "import_netzapret_catalog.py"
CHECKER_PATH = ROOT / "scripts" / "check_service_catalog.py"
COMMITTED_CATALOG = ROOT / "core-rs" / "data" / "service_catalog_netzapret.json"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _write_fixture(root: Path) -> None:
    lists = root / "config" / "lists"
    lists.mkdir(parents=True)
    (root / "LICENSE").write_text(
        "MIT License\n\nCopyright (c) 2026 RixyPow\n", encoding="utf-8"
    )
    (root / "src" / "NetZapret.Core" / "Rules").mkdir(parents=True)
    (root / "src" / "NetZapret.Core" / "Services").mkdir(parents=True)
    (root / "src" / "NetZapret.Core" / "Rules" / "ProgramCapture.cs").write_text(
        'public static class ProgramCapture { public const string RiotNetwork = "config/lists/riot-network.txt"; }\n',
        encoding="utf-8",
    )
    (root / "src" / "NetZapret.Core" / "Services" / "GameServerLearn.cs").write_text(
        'public static class GameServerLearn { public const string ArcRaidersList = "config/lists/arc-raiders-network.txt"; }\n',
        encoding="utf-8",
    )
    (lists / "discord-media.txt").write_text(
        "# comment\nDiscord.Media.\ndiscord.media\nbad domain\n*.voice.example\n",
        encoding="utf-8",
    )
    (lists / "ipset-discord.txt").write_text(
        "91.108.4.0/22\n10.0.0.1\n91.108.4.0/22\n", encoding="utf-8"
    )
    (lists / "signal.txt").write_text("Signal.org\n", encoding="utf-8")
    (lists / "twitch.txt").write_text("twitch.tv\n", encoding="utf-8")
    (lists / "twitch-video.txt").write_text("video.ttvnw.net\n", encoding="utf-8")
    (lists / "russia-blacklist.txt").write_text(
        "# header\nexample.ru\nblocked.example\n", encoding="utf-8"
    )
    (root / "src" / "NetZapret.Core" / "Services" / "ServiceCatalog.cs").write_text(
        '''
using NetZapret.Core.Rules;
namespace NetZapret.Core.Services;
public static class ServiceCatalog
{
    public const string RegistryList = "config/lists/russia-blacklist.txt";
    private static ServicePart HelperPart(string name, string note) => new()
    {
        Name = name,
        List = "config/lists/twitch-video.txt",
        Note = note,
    };
    public static IReadOnlyList<ServiceDefinition> All { get; } =
    [
        new ServiceDefinition
        {
            Name = "Discord",
            Parts =
            [
                new ServicePart
                {
                    Name = "Голос",
                    List = "config/lists/discord-media.txt",
                    Probe = "probe.discord.media",
                    Note = "голос",
                },
                new ServicePart
                {
                    Name = "Адреса",
                    List = "config/lists/ipset-discord.txt",
                    ByAddress = true,
                    DefaultOff = true,
                },
                new ServicePart
                {
                    Name = "Escape",
                    List = "config/lists/../evil.txt",
                },
            ],
        },
        new ServiceDefinition
        {
            Name = "Мессенджеры",
            Grouping = true,
            Parts =
            [
                new ServicePart { Name = "Signal", List = "config/lists/signal.txt" },
            ],
        },
        new ServiceDefinition
        {
            Name = "Twitch",
            Parts =
            [
                new ServicePart { Name = "Сайт", List = "config/lists/twitch.txt" },
                HelperPart("Эфиры", "видео"),
            ],
        },
        new ServiceDefinition
        {
            Name = "Реестр блокировок РФ",
            Parts =
            [
                new ServicePart { Name = "Всё", List = RegistryList, Bulk = true },
            ],
        },
    ];
}
''',
        encoding="utf-8",
    )


class ImporterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.source = self.root / "netzapret"
        self.source.mkdir()
        _write_fixture(self.source)
        self.output = self.root / "catalog.json"
        self.report = self.root / "report.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, *extra: str, output: Path | None = None, report: Path | None = None):
        target = output or self.output
        report_path = report or self.report
        return subprocess.run(
            [
                sys.executable,
                str(IMPORTER_PATH),
                "--source",
                str(self.source),
                "--output",
                str(target),
                "--report",
                str(report_path),
                *extra,
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
        )

    def test_import_normalizes_validates_and_emits_provenance(self) -> None:
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        catalog = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(catalog["source"]["commit"], "9c7944e3635b8bfd34fff7aa02bc258d70c25f64")
        self.assertEqual(catalog["source"]["license"], "MIT")
        services = {service["id"]: service for service in catalog["services"]}
        self.assertEqual(set(services), {"discord", "signal", "twitch"})

        discord = services["discord"]
        self.assertEqual(discord["group"], "socials")
        self.assertEqual([part["id"] for part in discord["parts"]], ["discord-media", "ipset-discord"])
        voice, addresses = discord["parts"]
        self.assertEqual(voice["kind"], "domain")
        self.assertEqual(voice["domains"], ["discord.media", "*.voice.example"])
        self.assertEqual(voice["probe"], "probe.discord.media")
        self.assertEqual(voice["note"], "голос")
        self.assertFalse(voice["default_off"])
        self.assertEqual(addresses["kind"], "address")
        self.assertEqual(addresses["ips"], ["91.108.4.0/22", "10.0.0.1"])
        self.assertTrue(addresses["default_off"])
        provenance = voice["provenance"]
        expected_sha = hashlib.sha256(
            (self.source / "config" / "lists" / "discord-media.txt").read_bytes()
        ).hexdigest()
        self.assertEqual(provenance["sha256"], expected_sha)
        self.assertEqual(provenance["source_file"], "config/lists/discord-media.txt")
        self.assertEqual(provenance["source_version"], "1.11.3")
        self.assertEqual(provenance["license"], "MIT")

        twitch = services["twitch"]
        self.assertEqual(
            [part["name"] for part in twitch["parts"]], ["Сайт", "Эфиры"]
        )
        self.assertEqual(twitch["parts"][1]["domains"], ["video.ttvnw.net"])
        self.assertEqual(services["signal"]["parts"][0]["domains"], ["signal.org"])

        self.assertNotIn("russia-blacklist", services)
        self.assertEqual(len(catalog["separate_lists"]), 1)
        artifact = catalog["separate_lists"][0]
        self.assertEqual(artifact["id"], "russia-blacklist")
        self.assertFalse(artifact["enabled"])
        self.assertEqual(
            artifact["provenance"]["sha256"],
            hashlib.sha256(
                (self.source / "config" / "lists" / "russia-blacklist.txt").read_bytes()
            ).hexdigest(),
        )

        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(report["stats"]["services"], 3)
        self.assertTrue(any("invalid entry" in warning for warning in report["warnings"]))
        self.assertTrue(any("not allowlisted" in warning for warning in report["warnings"]))
        self.assertEqual(len(report["output_sha256"]), 64)

    def test_import_is_reproducible_and_check_detects_drift(self) -> None:
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stderr)
        payload = self.output.read_bytes()
        second_output = self.root / "catalog2.json"
        second = self._run(output=second_output, report=self.root / "report2.json")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(payload, second_output.read_bytes())

        check = self._run("--check")
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("up to date", check.stdout)

        media = self.source / "config" / "lists" / "discord-media.txt"
        media.write_text(media.read_text(encoding="utf-8") + "new.example\n", encoding="utf-8")
        stale = self._run("--check")
        self.assertEqual(stale.returncode, 1)
        self.assertIn("stale", stale.stderr)
        changed = self._run()
        self.assertEqual(changed.returncode, 0, changed.stderr)
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertIn("discord", report["changed_services"])
        self.assertIn("discord/discord-media", report["changed_parts"])

    def test_limits_and_unsafe_paths_fail_or_skip(self) -> None:
        module = _load(IMPORTER_PATH, "import_netzapret_catalog_test")
        original = module.MAX_DOMAINS_PER_PART
        module.MAX_DOMAINS_PER_PART = 1
        try:
            with self.assertRaises(SystemExit):
                module.build_catalog(self.source, "1.11.3", module.PINNED_COMMIT)
        finally:
            module.MAX_DOMAINS_PER_PART = original

        escaped = self.source / "config" / "lists" / "escape-test.txt"
        escaped.write_text("escape.example\n", encoding="utf-8")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        catalog = json.loads(self.output.read_text(encoding="utf-8"))
        serialized = json.dumps(catalog)
        self.assertNotIn("escape.example", serialized)
        self.assertNotIn("../evil.txt", serialized)


class CheckerTests(unittest.TestCase):
    def test_committed_catalog_passes_and_tampering_is_reported(self) -> None:
        catalog = json.loads(COMMITTED_CATALOG.read_text(encoding="utf-8"))
        checker = _load(CHECKER_PATH, "check_service_catalog_test")
        self.assertEqual(checker.validate_catalog(catalog), [])

        duplicated = copy.deepcopy(catalog)
        duplicated["services"].append(copy.deepcopy(duplicated["services"][0]))
        self.assertTrue(any("duplicate service id" in e for e in checker.validate_catalog(duplicated)))

        blacklist = copy.deepcopy(catalog)
        for artifact in blacklist["separate_lists"]:
            if artifact["id"] == "russia-blacklist":
                artifact["enabled"] = True
        self.assertTrue(any("disabled" in e for e in checker.validate_catalog(blacklist)))

        wrong_commit = copy.deepcopy(catalog)
        wrong_commit["source"]["commit"] = "0" * 40
        self.assertTrue(any("pinned commit" in e for e in checker.validate_catalog(wrong_commit)))

        bad_entry = copy.deepcopy(catalog)
        bad_entry["services"][0]["parts"][0]["domains"].append("not a domain!")
        self.assertTrue(any("invalid domain" in e for e in checker.validate_catalog(bad_entry)))

        unsafe = copy.deepcopy(catalog)
        unsafe["services"][0]["parts"][0]["provenance"]["source_file"] = "../../etc/passwd"
        self.assertTrue(any("source_file" in e for e in checker.validate_catalog(unsafe)))

    def test_committed_catalog_mentions_attribution_and_licence(self) -> None:
        notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("9c7944e3635b8bfd34fff7aa02bc258d70c25f64", notices)
        self.assertIn("service_catalog_netzapret.json", notices)
        self.assertIn("MIT", notices)


if __name__ == "__main__":
    unittest.main()
