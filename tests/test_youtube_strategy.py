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

STRATEGY = Path(__file__).resolve().parents[1] / "strategies" / "zapret2-linux" / "zapret-zen-youtube.bat"


class YoutubeStrategyTests(unittest.TestCase):
    def _argv(self) -> list[str]:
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
            command = parse_strategy_text(read_strategy_text(STRATEGY), variables)
            self.assertIsNotNone(command)
            return list(command.argv)

    def test_windows_keeps_the_windivert_empty_packet_capture(self) -> None:
        argv = self._argv()
        self.assertIn("--wf-tcp-empty=1", argv)
        self.assertTrue(any(arg.startswith("--wf-tcp-out=") for arg in argv))

    def test_both_platforms_get_the_window_trick(self) -> None:
        argv = self._argv()
        self.assertTrue(any("nz_first2:reset" in arg for arg in argv))
        self.assertTrue(any("nz_first2:syn" in arg for arg in argv))
        self.assertTrue(
            any(arg.replace("\\", "/").endswith("/lua/nz-video.lua") for arg in argv)
        )
        self.assertTrue(any(arg == "--ipset-ip=74.125.0.0/16,173.194.0.0/16" for arg in argv))

    def test_no_empty_port_filters(self) -> None:
        argv = self._argv()
        self.assertFalse(any(arg in {"--filter-tcp=", "--filter-udp="} for arg in argv))


if __name__ == "__main__":
    unittest.main()
