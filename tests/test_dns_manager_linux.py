"""Linux DNS backend tests (unit-level, no real system mutation)."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("dns_manager_under_test", ROOT / "runtime" / "dns_manager.py")
assert SPEC is not None and SPEC.loader is not None
DNS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DNS)


class _Completed:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class LinuxDnsBackendTests(unittest.TestCase):
    def test_parse_resolvectl_dns_splits_families_and_skips_ignored_links(self) -> None:
        output = (
            "Global:\n"
            "Link 2 (wlp1s0): 192.168.1.1 1.1.1.1 2606:4700:4700::1111\n"
            "Link 3 (docker0): 172.17.0.1\n"
            "Link 4 (eth0):\n"
        )
        entries = DNS.parse_resolvectl_dns(output)
        self.assertEqual([item["interface_alias"] for item in entries], ["wlp1s0", "eth0"])
        first = entries[0]
        self.assertEqual(first["backend"], "resolvectl")
        self.assertEqual(first["ipv4"], ["192.168.1.1", "1.1.1.1"])
        self.assertEqual(first["ipv6"], ["2606:4700:4700::1111"])
        self.assertEqual(entries[1]["ipv4"], [])

    def test_apply_linux_dns_resolvectl_applies_servers_and_routing_domain(self) -> None:
        calls: list[list[str]] = []

        def fake_run(args: list[str], timeout: float = 15.0):
            calls.append(list(args))
            return _Completed()

        adapters = [
            {"backend": "resolvectl", "interface_alias": "eth0", "ipv4": [], "ipv6": []},
            {"backend": "resolvectl", "interface_alias": "wlp1s0", "ipv4": [], "ipv6": []},
        ]
        with mock.patch.object(DNS, "_run_linux_command", side_effect=fake_run):
            DNS.apply_linux_dns(adapters, ["1.1.1.1"], ["2606:4700:4700::1111"])
        self.assertIn(["resolvectl", "dns", "eth0", "1.1.1.1", "2606:4700:4700::1111"], calls)
        self.assertIn(["resolvectl", "dns", "wlp1s0", "1.1.1.1", "2606:4700:4700::1111"], calls)
        self.assertIn(["resolvectl", "domain", "eth0", "~."], calls)
        self.assertEqual(len([c for c in calls if c[:2] == ["resolvectl", "dns"]]), 2)

    def test_apply_linux_dns_resolvectl_raises_on_command_failure(self) -> None:
        adapters = [{"backend": "resolvectl", "interface_alias": "eth0"}]

        def fake_run(args: list[str], timeout: float = 15.0):
            return _Completed(returncode=1, stderr="permission denied")

        with mock.patch.object(DNS, "_run_linux_command", side_effect=fake_run):
            with self.assertRaises(RuntimeError) as ctx:
                DNS.apply_linux_dns(adapters, ["1.1.1.1"], [])
        self.assertIn("permission denied", str(ctx.exception))

    def test_restore_linux_dns_resolvectl_restores_servers_or_reverts(self) -> None:
        calls: list[list[str]] = []

        def fake_run(args: list[str], timeout: float = 15.0):
            calls.append(list(args))
            return _Completed()

        adapters = [
            {"backend": "resolvectl", "interface_alias": "eth0", "ipv4": ["10.0.0.1"], "ipv6": []},
            {"backend": "resolvectl", "interface_alias": "wlan0", "ipv4": [], "ipv6": []},
        ]
        with mock.patch.object(DNS, "_run_linux_command", side_effect=fake_run):
            DNS.restore_linux_dns(adapters)
        self.assertIn(["resolvectl", "dns", "eth0", "10.0.0.1"], calls)
        self.assertIn(["resolvectl", "revert", "wlan0"], calls)

    def test_nmcli_apply_and_restore(self) -> None:
        calls: list[list[str]] = []

        def fake_run(args: list[str], timeout: float = 15.0):
            calls.append(list(args))
            return _Completed()

        adapters = [{
            "backend": "nmcli",
            "connection_name": "Wired connection 1",
            "connection_uuid": "uuid-1",
            "ipv4": ["10.0.0.1"],
            "ipv6": [],
            "ipv4_ignore_auto_dns": True,
            "ipv6_ignore_auto_dns": False,
        }]
        with mock.patch.object(DNS, "_run_linux_command", side_effect=fake_run):
            DNS.apply_linux_dns(adapters, ["9.9.9.9"], ["2620:fe::fe"])
        modify = next(c for c in calls if c[:3] == ["nmcli", "connection", "modify"])
        self.assertIn("ipv4.dns", modify)
        self.assertIn("9.9.9.9", modify)
        self.assertIn("ipv6.dns", modify)
        self.assertIn("2620:fe::fe", modify)
        self.assertTrue(any(c[:3] == ["nmcli", "connection", "up"] for c in calls))

        calls.clear()
        with mock.patch.object(DNS, "_run_linux_command", side_effect=fake_run):
            DNS.restore_linux_dns(adapters)
        modify = next(c for c in calls if c[:3] == ["nmcli", "connection", "modify"])
        self.assertIn("10.0.0.1", modify)
        # restore preserves previous manual flag
        self.assertIn("yes", modify)

    def test_resolv_conf_fallback_apply_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "resolv.conf"
            original = "search example.test\nnameserver 192.168.1.1\noptions edns0\n"
            path.write_text(original, encoding="utf-8")
            adapters = [{
                "backend": "resolv.conf",
                "path": str(path),
                "content": original,
                "ipv4": ["192.168.1.1"],
                "ipv6": [],
            }]
            DNS.apply_linux_dns(adapters, ["1.1.1.1"], ["2606:4700:4700::1111"])
            updated = path.read_text(encoding="utf-8")
            self.assertIn("nameserver 1.1.1.1", updated)
            self.assertIn("nameserver 2606:4700:4700::1111", updated)
            self.assertIn("search example.test", updated)
            self.assertIn("options edns0", updated)
            self.assertNotIn("192.168.1.1", updated)

            DNS.restore_linux_dns(adapters)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_linux_snapshot_falls_back_to_resolv_conf_when_no_managers(self) -> None:
        with mock.patch.object(DNS, "_command_exists", return_value=False):
            with mock.patch.object(DNS, "_snapshot_resolv_conf", return_value=[{"backend": "resolv.conf"}]):
                entries = DNS.snapshot_linux_dns()
        self.assertEqual(entries, [{"backend": "resolv.conf"}])

    def test_linux_snapshot_prefers_resolvectl(self) -> None:
        with mock.patch.object(DNS, "_command_exists", side_effect=lambda name: name == "resolvectl"):
            with mock.patch.object(
                DNS,
                "_snapshot_resolvectl",
                return_value=[{"backend": "resolvectl", "interface_alias": "eth0"}],
            ) as resolvectl:
                entries = DNS.snapshot_linux_dns()
        resolvectl.assert_called_once()
        self.assertEqual(entries[0]["backend"], "resolvectl")


if __name__ == "__main__":
    unittest.main()
