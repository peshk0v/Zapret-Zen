"""Linux base strategies must not apply TLS-only desync to plain HTTP port 80.

NetworkManager connectivity checks (Fedora/GNOME) request
``http://fedoraproject.org/static/hotspot.txt``. The base Linux strategies used
to include port 80 and the ``http_req`` payload in TLS profiles whose
``multisplit`` with the ``tls_4pda`` seqovl pattern stalls plain HTTP replies,
so GNOME showed a question mark while Zapret-Zen was active.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from zapret_zen.services.strategy_parser import (  # noqa: E402
    parse_strategy_text,
    read_strategy_text,
)

STRATEGIES = (
    ROOT / "strategies" / "zapret2-linux" / "general.bat",
    ROOT / "strategies" / "zapret2-linux" / "zapret-zen-youtube.bat",
)


def _argv(path: Path) -> list[str]:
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
        command = parse_strategy_text(read_strategy_text(path), variables)
        if command is None:
            raise AssertionError(f"failed to parse {path.name}")
        return list(command.argv)


def _profile(argv: list[str], name: str) -> list[str]:
    start = next(
        index
        for index, arg in enumerate(argv)
        if arg.startswith("--name=") and arg == f"--name={name}"
    )
    end = next(
        (index for index in range(start + 1, len(argv)) if argv[index] == "--new"),
        len(argv),
    )
    return argv[start:end]


class LinuxConnectivityStrategyTests(unittest.TestCase):
    def test_tls_profiles_do_not_touch_plain_http_port_80(self) -> None:
        for strategy in STRATEGIES:
            argv = _argv(strategy)
            for name, tcp in (("Domain TLS", "443"), ("IP TLS", "443,8443")):
                profile = _profile(argv, name)
                self.assertIn(f"--filter-tcp={tcp}", profile, strategy.name)
                self.assertNotIn("--payload=http_req", profile, strategy.name)
                self.assertIn("--payload=tls_client_hello", profile, strategy.name)

    def test_general_strategy_has_no_http_req_desync(self) -> None:
        for strategy in STRATEGIES:
            argv = _argv(strategy)
            for profile in (
                _profile(argv, "Domain TLS"),
                _profile(argv, "IP TLS"),
            ):
                self.assertFalse(
                    any(arg == "--payload=tls_client_hello,http_req" for arg in profile),
                    strategy.name,
                )


if __name__ == "__main__":
    unittest.main()
