"""Routing integration in the engine launch path.

Uses the real ``ProcessManager`` helpers bound to a fake context: the test
checks the argv that would be launched without starting an engine, copying a
runtime or touching the platform.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen.services import platform_compat as platform  # noqa: E402

COMPONENTS_ERROR: Exception | None = None
ProcessManager = None
try:
    from zapret_zen.services.components import ProcessManager
except Exception as error:  # pragma: no cover - depends on the environment
    COMPONENTS_ERROR = error


BASE = [
    "/tmp/zapret-zen/bin/nfqws2",
    "--qnum=200",
    "--filter-tcp=80,443",
    "--hostlist=lists/list-general.txt",
    "--payload=tls_client_hello",
    "--lua-desync=multisplit:pos=1",
]

ROUTE_ARGV = [
    "/tmp/zapret-zen/bin/nfqws2",
    "--qnum=231",
    "--filter-tcp=443",
    "--hostlist=lists/list-google.txt",
    "--payload=tls_client_hello",
    "--lua-desync=multisplit:pos=1:seqovl=681",
]


def _rule(rule_id: str, hosts: list[str], strategy: str, **kwargs: object) -> dict:
    payload = {
        "id": rule_id,
        "enabled": True,
        "hostlist": hosts,
        "strategy_id": strategy,
        "sections": [],
    }
    payload.update(kwargs)
    return payload


@unittest.skipIf(COMPONENTS_ERROR is not None, f"process manager is unavailable: {COMPONENTS_ERROR}")
class RoutingLaunchTests(unittest.TestCase):
    def _harness(self, rules: list[dict], *, diagnostic: bool = False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        scripts = {
            "general.bat": root / "general.bat",
            "Universal V14.bat": root / "Universal V14.bat",
        }
        for script in scripts.values():
            script.write_text("@echo off\n", encoding="utf-8")
        options = [
            {
                "id": "base|general.bat",
                "name": "general.bat",
                "bundle": "",
                "bundle_id": "base",
                "path": str(scripts["general.bat"]),
            },
            {
                "id": "netzapret|Universal V14.bat",
                "name": "Universal V14.bat",
                "bundle": "NetZapret",
                "bundle_id": "netzapret",
                "path": str(scripts["Universal V14.bat"]),
            },
        ]
        routes = {
            "general.bat": [arg for arg in BASE[1:] if not arg.startswith("--qnum=")],
            "Universal V14.bat": [arg for arg in ROUTE_ARGV[1:] if not arg.startswith("--qnum=")],
        }

        harness = SimpleNamespace()
        harness.settings = SimpleNamespace(get=lambda: SimpleNamespace(routing_rules=rules))
        harness._diagnostic_runtime_override = diagnostic
        harness._linux_capture_tcp = "80,443"
        harness._linux_capture_udp = "443"
        harness.logs = []
        harness.logging = SimpleNamespace(
            log=lambda level, message, **fields: harness.logs.append((level, message, fields))
        )
        harness.list_zapret_generals = lambda: [dict(option) for option in options]

        def _extract(script: Path, bin_dir: Path, lists_dir: Path) -> list[str]:
            harness._linux_capture_tcp = "8443" if script.name == "Universal V14.bat" else "443"
            harness._linux_capture_udp = "443"
            return [BASE[0], "--qnum=231", *routes[script.name]]

        harness._extract_zapret2_command = _extract
        harness._apply_routing_rules = lambda command, **kwargs: ProcessManager._apply_routing_rules(
            harness, command, **kwargs
        )
        harness._compact_windows_command_paths = (
            lambda command, **kwargs: ProcessManager._compact_windows_command_paths(
                harness, command, **kwargs
            )
        )
        harness._routing_strategies = lambda rules, **kwargs: ProcessManager._routing_strategies(
            harness, rules, **kwargs
        )
        harness._union_capture_ports = (
            lambda *values: ProcessManager._union_capture_ports(harness, *values)
        )
        return harness

    def test_no_rules_leave_the_command_untouched(self) -> None:
        harness = self._harness([])
        command = list(BASE)
        result = harness._apply_routing_rules(
            command, bin_dir=Path("/tmp/bin"), lists_dir=Path("/tmp/lists")
        )
        self.assertEqual(result, command)
        self.assertEqual(harness.logs, [])

    def test_disabled_rules_leave_the_command_untouched(self) -> None:
        harness = self._harness(
            [_rule("yt", ["googlevideo.com"], "netzapret|Universal V14.bat", enabled=False)]
        )
        result = harness._apply_routing_rules(
            list(BASE), bin_dir=Path("/tmp/bin"), lists_dir=Path("/tmp/lists")
        )
        self.assertEqual(result, BASE)

    def test_diagnostics_skip_routing(self) -> None:
        harness = self._harness(
            [_rule("yt", ["googlevideo.com"], "netzapret|Universal V14.bat")],
            diagnostic=True,
        )
        result = harness._apply_routing_rules(
            list(BASE), bin_dir=Path("/tmp/bin"), lists_dir=Path("/tmp/lists")
        )
        self.assertEqual(result, BASE)
        messages = [message for _level, message, _fields in harness.logs]
        self.assertIn("Routing rules skipped during diagnostics", messages)

    def test_route_profile_is_inserted_before_the_base_profile(self) -> None:
        harness = self._harness(
            [_rule("yt", ["googlevideo.com"], "netzapret|Universal V14.bat")]
        )
        result = harness._apply_routing_rules(
            list(BASE), bin_dir=Path("/tmp/bin"), lists_dir=Path("/tmp/lists")
        )
        self.assertEqual(result[0], BASE[0])
        self.assertLess(result.index("--name=routing:yt"), result.index("--filter-tcp=80,443"))
        self.assertIn("--hostlist-domains=googlevideo.com", result)
        self.assertEqual(len([arg for arg in result if arg.startswith("--qnum=")]), 1)
        messages = [message for _level, message, _fields in harness.logs]
        self.assertIn("Routing rules applied", messages)

    @unittest.skipUnless(platform.IS_LINUX, "capture ports are a Linux concern")
    def test_route_capture_ports_are_unioned(self) -> None:
        harness = self._harness(
            [_rule("yt", ["googlevideo.com"], "netzapret|Universal V14.bat")]
        )
        harness._apply_routing_rules(
            list(BASE), bin_dir=Path("/tmp/bin"), lists_dir=Path("/tmp/lists")
        )
        self.assertEqual(harness._linux_capture_tcp, "80,443,8443")
        self.assertEqual(harness._linux_capture_udp, "443")

    def test_unknown_strategy_keeps_the_base_command(self) -> None:
        harness = self._harness([_rule("gone", ["x.example"], "removed|x.bat")])
        result = harness._apply_routing_rules(
            list(BASE), bin_dir=Path("/tmp/bin"), lists_dir=Path("/tmp/lists")
        )
        self.assertEqual(result, BASE)
        messages = [message for _level, message, _fields in harness.logs]
        self.assertIn("Routing rule skipped", messages)


if __name__ == "__main__":
    unittest.main()
