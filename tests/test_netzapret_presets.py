from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path

try:
    import certifi  # noqa: F401
except ImportError:
    certifi = types.ModuleType("certifi")
    certifi.where = lambda: ""
    sys.modules["certifi"] = certifi

if "zapret_zen.ui.theme" not in sys.modules:
    theme = types.ModuleType("zapret_zen.ui.theme")
    theme.ensure_theme_files = lambda *args, **kwargs: None
    sys.modules["zapret_zen.ui.theme"] = theme

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen.services.strategy_meta import general_option_label  # noqa: E402
from zapret_zen.services.zapret_runtime import ZapretRuntimeBuilder  # noqa: E402
from zapret_zen.services.strategy_parser import (  # noqa: E402
    parse_strategy_text,
    read_strategy_text,
)

ROOT = Path(__file__).resolve().parents[1]
NETZAPRET = ROOT / "strategies" / "netzapret"
STRATEGIES = sorted(NETZAPRET.glob("*.bat"))

LUA_REF = re.compile(r"@lua/([A-Za-z0-9_.+-]+\.lua)")
BLOB_REF = re.compile(r"@bin/([A-Za-z0-9_.+-]+\.bin)")
LIST_REF = re.compile(r"(?<!@)lists/([A-Za-z0-9_.+-]+\.txt)")
WF_REF = re.compile(r"@windivert\.filter/([A-Za-z0-9_.+-]+\.txt)")


class _Storage:
    def __init__(self, root: Path) -> None:
        self.paths = types.SimpleNamespace(
            install_root=root,
            runtime_dir=root / "runtime",
            cache_dir=root / "cache",
            data_dir=root / "data",
        )

    def read_json(self, path: Path, default: object = None) -> object:
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default


class _Logger:
    def log(self, *_: object, **__: object) -> None:
        pass


class NetZapretStrategyTests(unittest.TestCase):
    def _argv(self, strategy: Path) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder in ("bin", "lists", "lua", "windivert.filter"):
                (root / folder).mkdir()
            variables = {
                "%~dp0": str(root) + os.sep,
                "%CD%": str(root),
                "%BIN%": str(root / "bin") + os.sep,
                "%LISTS%": str(root / "lists") + os.sep,
                "%LUA%": str(root / "lua") + os.sep,
                "%GameFilter%": "",
                "%GameFilterTCP%": "",
                "%GameFilterUDP%": "",
                "%YoutubeWSOptions%": "",
                "%YoutubeWSProfile%": "",
            }
            command = parse_strategy_text(read_strategy_text(strategy), variables)
            self.assertIsNotNone(command, strategy.name)
            return list(command.argv)

    def test_every_netzapret_preset_is_present(self) -> None:
        self.assertEqual(len(STRATEGIES), 21)
        expected = {
            "ALL TCP & UDP multisplit_stun",
            "Default + YouTube no QUIC + wssize",
            "Default v1 (game filter)",
            "Default v2 (game filter)",
            "Default v3 (game filter)",
            "Default v4 (game filter)",
            "Default v5 (game filter)",
            "Universal V8",
            "Universal V9",
            "Universal V10",
            "Universal V11",
            "Universal V11 Lite",
            "Universal V12",
            "Universal V12 Lite",
            "Universal V13",
            "Universal V13 Lite",
            "Universal V13 YT FIX",
            "Universal V14",
            "Universal V14 Lite",
            "shadow probes (circular)",
            "white sni (circular)",
        }
        self.assertEqual({path.stem for path in STRATEGIES}, expected)

    def test_licence_travels_with_the_strategies(self) -> None:
        licence = (NETZAPRET / "LICENSE.txt").read_text(encoding="utf-8")
        self.assertIn("MIT License", licence)
        self.assertIn("RixyPow", licence)

    def test_metadata_marks_the_source(self) -> None:
        metadata = json.loads((NETZAPRET / "mod.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["name"], "NetZapret")
        self.assertEqual(metadata["source_type"], "strategies")

    def test_badge_is_derived_from_the_metadata(self) -> None:
        metadata = json.loads((NETZAPRET / "mod.json").read_text(encoding="utf-8"))
        label = general_option_label(
            {"id": "netzapret|x", "name": "Universal V14.bat", "bundle": metadata["name"]}
        )
        self.assertEqual(label, "(NetZapret) Universal V14.bat")

    def test_every_preset_lands_in_the_picker(self) -> None:
        builder = ZapretRuntimeBuilder(
            _Storage(ROOT), _Logger(), types.SimpleNamespace(get=lambda: None)
        )
        bundles = builder.get_zapret_bundles(enabled_only=True)
        netzapret = next(bundle for bundle in bundles if bundle["id"] == "netzapret")
        options = [
            {"id": f"{netzapret['id']}|{path.name}", "name": path.name}
            for pattern in ("*.bat",)
            for path in netzapret["path"].glob(pattern)
        ]
        self.assertEqual(len(options), 21)
        for option in options:
            label = general_option_label({**option, "bundle": netzapret["title"]})
            self.assertTrue(label.startswith("(NetZapret) "), label)

    def test_every_strategy_parses_into_argv(self) -> None:
        for strategy in STRATEGIES:
            argv = self._argv(strategy)
            self.assertTrue(argv, strategy.name)
            self.assertFalse(
                any(arg in {"--filter-tcp=", "--filter-udp="} for arg in argv), strategy.name
            )

    def test_assets_referenced_by_the_scripts_exist(self) -> None:
        engine_lists = ROOT / "runtime" / "zapret-discord-youtube" / "lists"
        for strategy in STRATEGIES:
            text = strategy.read_text(encoding="utf-8")
            for pattern, folder in (
                (LUA_REF, "lua"),
                (BLOB_REF, "bin"),
                (LIST_REF, "lists"),
                (WF_REF, "windivert.filter"),
            ):
                for name in pattern.findall(text):
                    here = (NETZAPRET / folder / name).is_file()
                    shared = folder == "lists" and (engine_lists / name).is_file()
                    self.assertTrue(
                        here or shared,
                        f"{strategy.name}: missing {folder}/{name}",
                    )

    def test_lua_set_loads_on_the_engine(self) -> None:
        argv = self._argv(NETZAPRET / "Universal V14.bat")
        lua = [arg for arg in argv if arg.startswith("--lua-init=@")]
        names = {Path(arg.split("=@", 1)[1]).name for arg in lua}
        for required in (
            "zapret-lib.lua",
            "zapret-antidpi.lua",
            "zapret-auto.lua",
            "custom_funcs.lua",
            "custom_diag.lua",
            "zapret-multishake.lua",
            "fakemultisplit.lua",
            "fakemultidisorder.lua",
            "nz-video.lua",
            "nz-quic-upgrade.lua",
        ):
            self.assertIn(required, names)

    def test_window_trick_is_used_where_netzapret_uses_it(self) -> None:
        for name in (
            "Universal V13 YT FIX.bat",
            "Universal V14.bat",
            "Universal V14 Lite.bat",
        ):
            argv = self._argv(NETZAPRET / name)
            self.assertTrue(any("nz_first2" in arg for arg in argv), name)

    def test_windows_capture_flags_are_kept(self) -> None:
        for strategy in STRATEGIES:
            argv = self._argv(strategy)
            self.assertTrue(
                any(arg.startswith("--wf-tcp-out=") for arg in argv), strategy.name
            )

    def _section(self, argv: list[str], name: str) -> list[str]:
        start = next(
            index
            for index, arg in enumerate(argv)
            if arg.startswith("--name=") and name in arg
        )
        end = next(
            (index for index in range(start + 1, len(argv)) if argv[index] == "--new"),
            len(argv),
        )
        return argv[start:end]

    def test_safe_exclusions_and_user_lists_are_checked_first(self) -> None:
        argv = self._argv(NETZAPRET / "Default v2 (game filter).bat")
        names = [arg for arg in argv if arg.startswith("--name=")]
        self.assertTrue(names)
        # No early pass profiles: an empty positive list filter matches every
        # packet and would disable the whole strategy.
        self.assertFalse(
            [name for name in names if "Защита:" in name],
            "protection profiles must not exist",
        )
        self.assertFalse(
            any(
                arg.startswith("--hostlist=") and "list-exclude-user.txt" in arg
                for arg in argv
            ),
            "empty user exclude list must not be a positive hostlist filter",
        )
        self.assertFalse(
            any(
                arg.startswith("--ipset=") and "ipset-exclude-user.txt" in arg
                for arg in argv
            ),
            "empty user exclude list must not be a positive ipset filter",
        )
        # Every profile carries the negative exclude filters so Roblox downloads
        # and user exceptions are never desynced, even when the lists are empty.
        for name in names:
            section = self._section(argv, name.split("=", 1)[1].strip('"'))
            self.assertTrue(
                any(
                    arg.startswith("--hostlist-exclude=")
                    and "nz-safe-exclude.txt" in arg
                    for arg in section
                ),
                f"{name}: missing built-in safe exclude",
            )
            self.assertTrue(
                any(
                    arg.startswith("--hostlist-exclude=")
                    and "list-exclude-user.txt" in arg
                    for arg in section
                ),
                f"{name}: missing user hostlist exclude",
            )
            self.assertTrue(
                any(
                    arg.startswith("--ipset-exclude=")
                    and "ipset-exclude-user.txt" in arg
                    for arg in section
                ),
                f"{name}: missing user ipset exclude",
            )

    def test_globals_stay_attached_to_the_first_profile(self) -> None:
        # A --new between the global options and the first profile creates an
        # unnamed empty-filter profile; nfqws2 matches everything in it and
        # ignores all following profiles.
        for strategy in STRATEGIES:
            if not strategy.name.startswith(("Default v", "Universal V13", "Universal V14")):
                continue
            argv = self._argv(strategy)
            first_name = next(
                (index for index, arg in enumerate(argv) if arg.startswith("--name=")),
                None,
            )
            self.assertIsNotNone(first_name, strategy.name)
            first_new = next(
                (index for index, arg in enumerate(argv) if arg == "--new"),
                len(argv),
            )
            self.assertLess(
                first_name,
                first_new,
                f"{strategy.name}: global options were split from the first profile",
            )
            sections: list[list[str]] = []
            current: list[str] = []
            for arg in argv:
                if arg == "--new":
                    sections.append(current)
                    current = []
                else:
                    current.append(arg)
            sections.append(current)
            for index, section in enumerate(sections):
                self.assertTrue(
                    any(arg.startswith("--name=") for arg in section),
                    f"{strategy.name}: profile section {index} has no --name",
                )

    def test_safe_exclusions_cover_roblox_download_hosts(self) -> None:
        text = (NETZAPRET / "lists" / "nz-safe-exclude.txt").read_text(encoding="utf-8")
        for domain in (
            "setup.rbxcdn.com",
            "setup.roblox.com",
            "contentdelivery.roblox.com",
            "assetdelivery.roblox.com",
            "tr.rbxcdn.com",
        ):
            self.assertIn(domain, text)
        linux = ROOT / "strategies" / "netzapret-linux" / "lists" / "nz-safe-exclude.txt"
        self.assertEqual(linux.read_text(encoding="utf-8"), text)

    def test_discord_streams_are_not_hit_by_voice_or_wide_udp_fakes(self) -> None:
        argv = self._argv(NETZAPRET / "Default v2 (game filter).bat")
        voice = self._section(argv, "Discord voice (IP fallback)")
        self.assertIn("--payload=stun,discord_ip_discovery", voice)
        self.assertNotIn("--payload=all", voice)

        discord_wide = self._section(argv, "Discord UDP (обычно не нужно)")
        self.assertIn("--filter-udp=443", discord_wide)
        self.assertNotIn("--filter-udp=443-65535", discord_wide)

        for name in ("Cloudflare UDP", "Amazon UDP"):
            section = self._section(argv, name)
            self.assertIn("--filter-udp=443", section)
            self.assertNotIn("--filter-udp=443-65535", section)


if __name__ == "__main__":
    unittest.main()
