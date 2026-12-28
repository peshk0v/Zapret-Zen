"""Command compiler parity: Windows argv vs Python, Linux capture plan.

The Windows test runs the real ``general.bat`` from ``runtime/`` through both
implementations and compares the argument vector byte for byte. The Linux test
checks that the same script yields a ``CapturePlan`` with the ports that used to
live in ``--wf-*``, and that ``argv`` is a valid ``nfqws2`` command line.

Run:

    .venv\\Scripts\\python.exe tests\\test_command_parity.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

try:
    import zapret_zen_core  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - depends on the local build
    zapret_zen_core = None

from zapret_zen.domain.models import AppPaths  # noqa: E402
from zapret_zen.services import core_bridge  # noqa: E402
from zapret_zen.services.components import ProcessManager  # noqa: E402
from zapret_zen.services.vpn_detector import VpnDetector  # noqa: E402

REAL_GENERAL_CANDIDATES = [
    REPO_ROOT / "runtime" / "zapret-discord-youtube" / "general.bat",
    REPO_ROOT / "strategies" / "zapret" / "general.bat",
]
REAL_GENERAL = next(
    (path for path in REAL_GENERAL_CANDIDATES if path.is_file()),
    REAL_GENERAL_CANDIDATES[0],
)
SERVICE_IDS = ["league-of-legends"]
UDP_EXCLUDE = "51820"


def make_paths(root: Path) -> AppPaths:
    return AppPaths(
        install_root=root,
        core_dir=root / "core",
        runtime_dir=root / "runtime",
        configs_dir=root / "configs",
        default_packs_dir=root / "default_packs",
        mods_dir=root / "mods",
        merged_runtime_dir=root / "merged_runtime",
        backups_dir=root / "backups",
        cache_dir=root / "cache",
        logs_dir=root / "logs",
        data_dir=root / "data",
        ui_assets_dir=root / "ui_assets",
        themes_dir=root / "themes",
        is_portable=True,
    )


class _Logger:
    def log(self, *_: Any, **__: Any) -> None:
        pass


class _VpnDetector:
    def __init__(self, adapter_indexes: list[int], remote_ips: list[str]) -> None:
        self.adapter_indexes = list(adapter_indexes)
        self.remote_ips = list(remote_ips)

    def detect_vpn_priority_context(self) -> dict[str, list[Any]]:
        return {
            "adapter_indexes": list(self.adapter_indexes),
            "remote_ips": list(self.remote_ips),
        }

    def parse_port_ranges(self, value: str) -> list[tuple[int, int]]:
        return VpnDetector.parse_port_ranges(self, value)  # type: ignore[arg-type]


class _Settings:
    def __init__(self, values: SimpleNamespace) -> None:
        self._values = values

    def get(self) -> SimpleNamespace:
        return self._values


class _Manager(ProcessManager):
    """Only the pure helpers under test; no processes or Qt objects."""

    def __init__(self, paths: AppPaths, settings: SimpleNamespace, vpn: Any = None) -> None:
        self.storage = SimpleNamespace(paths=paths)
        self.settings = _Settings(settings)
        self.logging = _Logger()
        self.vpn_detector = vpn or _VpnDetector([], [])
        self._diagnostic_runtime_override = False


def stage_runtime(root: Path, *, youtube_mode: str = "ws-disorder") -> tuple[AppPaths, SimpleNamespace, Path, Path, Path]:
    for folder in ("bin", "lists", "lua", "utils"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    (root / "general.bat").write_text(
        REAL_GENERAL.read_text(encoding="utf-8", errors="ignore"), encoding="utf-8"
    )
    (root / "bin" / "winws2.exe").write_bytes(b"")
    (root / "nfqws2").write_bytes(b"")
    for name in (
        "ipset-all.txt",
        "ipset-exclude.txt",
        "ipset-exclude-user.txt",
        "ipset-lol.txt",
        "list-exclude.txt",
        "list-exclude-user.txt",
        "list-general.txt",
        "list-general-user.txt",
        "list-google.txt",
    ):
        (root / "lists" / name).write_text("", encoding="utf-8")
    for name in (
        "blobs.lua",
        "zapret-antidpi.lua",
        "zapret-lib.lua",
        "wssize-compensate.lua",
        "wssize-retry.lua",
    ):
        (root / "lua" / name).write_text("", encoding="utf-8")
    (root / "utils" / "youtube_ws.enabled").write_text(
        f"mode={youtube_mode}\n", encoding="utf-8"
    )

    settings = SimpleNamespace(
        selected_service_ids=list(SERVICE_IDS),
        zapret_game_filter_mode="tcpudp",
        zapret_udp_exclude_ports=UDP_EXCLUDE,
        youtube_ws_mode=youtube_mode,
    )
    return (
        make_paths(root),
        settings,
        root / "general.bat",
        root / "bin",
        root / "lists",
    )


def python_command(
    manager: _Manager,
    script_path: Path,
    bin_dir: Path,
    lists_dir: Path,
    *,
    vpn: bool,
) -> list[str]:
    with mock.patch.object(core_bridge, "enabled", return_value=False):
        command = manager._extract_zapret2_command(script_path, bin_dir=bin_dir, lists_dir=lists_dir)
        command = manager._apply_selected_service_command_extensions(command, lists_dir=lists_dir)
        if vpn:
            command = manager._apply_vpn_priority_to_command(command, lists_dir=lists_dir)
    return command


def rust_plan(
    paths: AppPaths,
    settings: SimpleNamespace,
    script_path: Path,
    bin_dir: Path,
    lists_dir: Path,
    *,
    dialect: str,
    apply_vpn: bool = False,
    adapter_indexes: list[int] | None = None,
    remote_ips: list[str] | None = None,
    qnum: int | None = None,
    nfqws2_path: Path | None = None,
) -> dict[str, Any]:
    assert zapret_zen_core is not None
    options: dict[str, Any] = {
        "script_path": str(script_path),
        "bin_dir": str(bin_dir),
        "lists_dir": str(lists_dir),
        "include_service_extensions": True,
        "apply_vpn_priority": apply_vpn,
        "adapter_indexes": list(adapter_indexes or []),
        "remote_ips": list(remote_ips or []),
        "udp_exclude_ports": settings.zapret_udp_exclude_ports,
    }
    if qnum is not None:
        options["qnum"] = qnum
    if nfqws2_path is not None:
        options["nfqws2_path"] = str(nfqws2_path)
    payload = zapret_zen_core.compose_command(
        core_bridge.serialize_paths(paths),
        core_bridge.serialize_settings(settings),
        script_path.name,
        dialect,
        json.dumps(options, ensure_ascii=False),
    )
    return json.loads(payload)


def split_ports(value: str) -> list[str]:
    return [item for item in value.split(",") if item]


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class WindowsCommandParityTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("win"), "Windows path separators")
    def test_argv_matches_python_byte_for_byte(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths, settings, script, bin_dir, lists_dir = stage_runtime(Path(tmp))
            manager = _Manager(paths, settings)
            expected = python_command(manager, script, bin_dir, lists_dir, vpn=False)
            self.assertTrue(expected)

            plan = rust_plan(
                paths, settings, script, bin_dir, lists_dir, dialect="windows"
            )

            self.assertEqual(plan["argv"], expected[1:])
            self.assertEqual(Path(plan["executable"]), Path(expected[0]))
            # The capture plan is informational on Windows but must be complete.
            self.assertEqual(
                split_ports(plan["capture"]["tcp_out"]),
                ["80", "443", "2053", "2083", "2087", "2096", "8443", "1024-65535"],
            )
            self.assertEqual(
                split_ports(plan["capture"]["udp_out"]),
                ["443", "19294-19344", "50000-50100", "1024-65535"],
            )

    @unittest.skipUnless(sys.platform.startswith("win"), "Windows-only VPN path")
    def test_vpn_priority_matches_python(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths, settings, script, bin_dir, lists_dir = stage_runtime(Path(tmp))
            manager = _Manager(
                paths,
                settings,
                vpn=_VpnDetector([12, 3], ["10.0.0.2", "10.0.0.1"]),
            )
            expected = python_command(manager, script, bin_dir, lists_dir, vpn=True)
            self.assertTrue(expected)

            plan = rust_plan(
                paths,
                settings,
                script,
                bin_dir,
                lists_dir,
                dialect="windows",
                apply_vpn=True,
                adapter_indexes=[12, 3],
                remote_ips=["10.0.0.2", "10.0.0.1"],
            )

            self.assertEqual(plan["argv"], expected[1:])
            self.assertIn(
                "--wf-raw-part=((ifIdx != 3 and subIfIdx != 3) and (ifIdx != 12 and subIfIdx != 12))",
                plan["argv"],
            )
            self.assertIn(
                f"--ipset-exclude={lists_dir / 'ipset-vpn-exclude.txt'}",
                plan["argv"],
            )
            self.assertEqual(
                (lists_dir / "ipset-vpn-exclude.txt").read_text(encoding="utf-8"),
                "10.0.0.1\n10.0.0.2\n",
            )
            self.assertNotIn("51820", plan["capture"]["udp_out"])


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class FacadeCommandTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("win"), "Windows dialogs facade")
    def test_extract_and_extend_delegate_with_the_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths, settings, script, bin_dir, lists_dir = stage_runtime(Path(tmp))
            manager = _Manager(paths, settings)
            expected = python_command(manager, script, bin_dir, lists_dir, vpn=False)

            with mock.patch.dict(
                os.environ, {core_bridge.ENV_FLAG: core_bridge.RUST_VALUE}
            ):
                command = manager._extract_zapret2_command(
                    script, bin_dir=bin_dir, lists_dir=lists_dir
                )
                command = manager._apply_selected_service_command_extensions(
                    command, lists_dir=lists_dir
                )

            self.assertEqual(command, expected)


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class LinuxDialectTests(unittest.TestCase):
    def test_general_bat_becomes_nfqws2_argv_and_capture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths, settings, script, bin_dir, lists_dir = stage_runtime(root)
            nfqws2 = root / "nfqws2"
            plan = rust_plan(
                paths,
                settings,
                script,
                bin_dir,
                lists_dir,
                dialect="linux",
                qnum=200,
                nfqws2_path=nfqws2,
            )

            capture = plan["capture"]
            self.assertEqual(
                split_ports(capture["tcp_out"]),
                ["80", "443", "2053", "2083", "2087", "2096", "8443", "1024-65535"],
            )
            self.assertEqual(
                split_ports(capture["udp_out"]),
                ["443", "19294-19344", "50000-50100", "1024-65535"],
            )
            # nfqws2 receives only what netfilter queues: the reply direction
            # must mirror the outgoing ports (WinDivert adds it by itself).
            self.assertEqual(split_ports(capture["tcp_in"]), split_ports(capture["tcp_out"]))
            self.assertEqual(split_ports(capture["udp_in"]), split_ports(capture["udp_out"]))
            self.assertEqual(capture["raw_parts"], [])

            argv = plan["argv"]
            self.assertEqual(argv[0], "--qnum=200")
            self.assertEqual(Path(plan["executable"]), nfqws2)
            self.assertFalse(any(arg.startswith("--wf-") for arg in argv))
            for expected in (
                "--filter-tcp=443",
                "--filter-udp=443",
                "--filter-udp=19294-19344,50000-50100",
                "--filter-l7=discord,stun",
                "--payload=tls_client_hello",
                "--template=i",
                "--template=h",
                "--import=i",
                "--import=h",
                "--new",
                "--lua-desync=multisplit:pos=1:seqovl=681:seqovl_pattern=tls_google",
                "--name=League of Legends",
                "--filter-tcp=2099",
            ):
                self.assertIn(expected, argv)

            for argument in argv:
                if argument.startswith(("--lua-init=@", "--hostlist=", "--ipset=", "--ipset-exclude=")):
                    value = argument.split("=", 1)[1].lstrip("@")
                    self.assertNotIn("\\", value, argument)
            self.assertTrue(
                any(arg.startswith("--lua-init=@") and arg.endswith("/lua/blobs.lua") for arg in argv)
            )
            self.assertTrue(
                any(arg == f"--hostlist={(lists_dir / 'list-general.txt').as_posix()}" for arg in argv)
            )
            self.assertTrue(
                any(arg == f"--ipset={(lists_dir / 'ipset-lol.txt').as_posix()}" for arg in argv)
            )
            self.assertFalse(any(arg == "--name=GooglevideoWS" for arg in argv))
            self.assertFalse(any("wssize" in arg for arg in argv))
            # The default ws-disorder is intentionally applied as ipcache-only on
            # POSIX; it must not emit a Windows-only warning on every launch.
            self.assertFalse(
                any("youtube ws mode" in warning for warning in plan["warnings"])
            )

    def test_vpn_raw_part_is_reported_and_removed_on_linux(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths, settings, script, bin_dir, lists_dir = stage_runtime(root)
            plan = rust_plan(
                paths,
                settings,
                script,
                bin_dir,
                lists_dir,
                dialect="linux",
                qnum=7,
                nfqws2_path=root / "nfqws2",
                apply_vpn=True,
                adapter_indexes=[5],
                remote_ips=["10.0.0.9"],
            )
            self.assertFalse(any("--wf-raw-part" in arg for arg in plan["argv"]))
            self.assertIn(
                "--ipset-exclude="
                + (lists_dir / "ipset-vpn-exclude.txt").as_posix(),
                plan["argv"],
            )
            self.assertTrue(
                any("cannot be reduced to ports" in warning for warning in plan["warnings"])
            )
            self.assertEqual(plan["argv"][0], "--qnum=7")
            self.assertNotIn("51820", plan["capture"]["udp_out"])




@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class StrategyExpansionParityTests(unittest.TestCase):
    """`.bat` variable expansion must match on every host.

    The Windows argv test needs ``sys.platform`` and a bundled runtime; these
    checks exercise the parser directly with Windows-style variables, so they
    also run on Linux and macOS.
    """

    @staticmethod
    def variables() -> dict[str, str]:
        from zapret_zen.services.zapret_v2_state import resolve_youtube_ws_args

        options, profile = resolve_youtube_ws_args("ws-disorder")
        return {
            "%~dp0": "C:\\app\\runtime\\",
            "%CD%": "C:\\app\\runtime",
            "%BIN%": "C:\\app\\runtime\\bin\\",
            "%LISTS%": "C:\\app\\runtime\\lists\\",
            "%LUA%": "C:\\app\\runtime\\lua\\",
            "%GameFilter%": "1024-65535",
            "%GameFilterTCP%": "1024-65535",
            "%GameFilterUDP%": "1024-65535",
            "%YoutubeWSOptions%": " ".join(options),
            "%YoutubeWSProfile%": " ".join(profile),
        }

    def test_bare_variables_and_nfqws2_match_python(self) -> None:
        from zapret_zen.services.strategy_parser import parse_strategy_text

        cases = [
            (
                '@echo off\n"%~dp0bin\\winws2.exe" --hostlist="%LISTS%a.txt" --new\n',
                ["--hostlist=C:\\app\\runtime\\lists\\a.txt", "--new"],
            ),
            (
                '"nfqws2" --qnum=200 --filter-tcp=443\n',
                ["--qnum=200", "--filter-tcp=443"],
            ),
            (
                '"%~dp0bin\\winws2.exe" --lua-init=@"%~dp0lua\\blobs.lua"\n',
                ["--lua-init=@C:\\app\\runtime\\lua\\blobs.lua"],
            ),
        ]
        variables = self.variables()
        for text, expected in cases:
            with self.subTest(text=text):
                rust = zapret_zen_core.parse_strategy(text, variables)
                python = parse_strategy_text(text, variables)
                self.assertEqual(rust, python.argv)
                self.assertEqual(rust, expected)

    def test_real_general_bat_tokens_match_python(self) -> None:
        from zapret_zen.services.strategy_parser import parse_strategy_text

        script = REPO_ROOT / "strategies" / "zapret" / "general.bat"
        if not script.is_file():
            self.skipTest("strategies/zapret/general.bat is not present")
        text = script.read_text(encoding="utf-8", errors="ignore")
        variables = self.variables()
        rust = zapret_zen_core.parse_strategy(text, variables)
        python = parse_strategy_text(text, variables)
        self.assertTrue(rust)
        self.assertEqual(rust, python.argv)
        self.assertIn("--name=GooglevideoWS", rust)
        self.assertTrue(any(arg.startswith("--wf-tcp-out=") for arg in rust))


if __name__ == "__main__":
    unittest.main(verbosity=2)
