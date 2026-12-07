from __future__ import annotations

import os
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

from zapret_zen.services.strategy_parser import (  # noqa: E402
    parse_strategy_text,
    read_strategy_text,
)

ROOT = Path(__file__).resolve().parents[1]
NETZAPRET = ROOT / "strategies" / "netzapret"
STRATEGIES = (NETZAPRET / "Universal V14.bat", NETZAPRET / "Universal V14 Lite.bat")


class NetZapretStrategyTests(unittest.TestCase):
    def _argv(self, strategy: Path) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder in ("bin", "lists", "lua"):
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

    def test_both_universal_presets_are_present(self) -> None:
        for strategy in STRATEGIES:
            self.assertTrue(strategy.is_file(), strategy.name)

    def test_metadata_marks_the_source(self) -> None:
        import json

        metadata = json.loads((NETZAPRET / "mod.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["name"], "NetZapret")

    def test_lua_set_is_bundled_with_the_strategy(self) -> None:
        for strategy in STRATEGIES:
            argv = self._argv(strategy)
            lua = [arg for arg in argv if arg.startswith("--lua-init=@")]
            self.assertTrue(any(arg.endswith("/lua/nz-video.lua") for arg in lua), strategy.name)
            for arg in lua:
                name = Path(arg.split("=@", 1)[1]).name
                self.assertTrue((NETZAPRET / "lua" / name).is_file() or name != "nz-video.lua")

    def test_window_trick_is_used_for_youtube(self) -> None:
        for strategy in STRATEGIES:
            argv = self._argv(strategy)
            self.assertTrue(any("nz_first2:reset" in arg for arg in argv), strategy.name)
            self.assertTrue(any("nz_first2:syn:far=35:scale=1" in arg for arg in argv), strategy.name)
            self.assertTrue(any("nz_first2:syn:far=35" in arg and "scale" not in arg for arg in argv))

    def test_no_empty_port_filters(self) -> None:
        for strategy in STRATEGIES:
            argv = self._argv(strategy)
            self.assertFalse(
                any(arg in {"--filter-tcp=", "--filter-udp="} for arg in argv), strategy.name
            )

    def test_windows_capture_keeps_empty_acks(self) -> None:
        for strategy in STRATEGIES:
            argv = self._argv(strategy)
            self.assertIn("--wf-tcp-empty=1", argv, strategy.name)


if __name__ == "__main__":
    unittest.main()
