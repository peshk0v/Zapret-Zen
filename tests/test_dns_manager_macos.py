"""macOS DNS manager tests: the Python layer delegates to the Rust core."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "dns_manager_macos_under_test", ROOT / "runtime" / "dns_manager.py"
)
assert SPEC is not None and SPEC.loader is not None
DNS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DNS)


def _fake_core():
    core = types.ModuleType("zapret_zen_core")
    core.macos_dns_snapshot_json = mock.Mock(
        return_value=json.dumps({
            "backend": "networksetup",
            "services": [
                {
                    "service": "Wi-Fi",
                    "device": "en0",
                    "ipv4": ["192.168.1.1"],
                    "ipv6": [],
                    "manual": True,
                }
            ],
            "resolvers": [],
        })
    )
    core.macos_dns_apply_json = mock.Mock(return_value=None)
    core.macos_dns_restore_json = mock.Mock(return_value=None)
    core.macos_dns_reset = mock.Mock(return_value=None)
    core.macos_dns_flush_cache = mock.Mock(return_value=None)
    return core


class MacosDnsBackendTests(unittest.TestCase):
    def test_snapshot_dispatches_to_rust_core_on_macos(self) -> None:
        core = _fake_core()
        with mock.patch.object(DNS, "is_macos_platform", return_value=True), mock.patch.dict(
            sys.modules, {"zapret_zen_core": core}
        ), mock.patch.object(
            DNS, "snapshot_windows_dns", side_effect=AssertionError("Windows path used")
        ), mock.patch.object(
            DNS, "snapshot_linux_dns", side_effect=AssertionError("Linux path used")
        ):
            snapshot = DNS.snapshot_system_dns()
        core.macos_dns_snapshot_json.assert_called_once_with()
        self.assertEqual(snapshot["backend"], "networksetup")
        self.assertEqual(snapshot["services"][0]["service"], "Wi-Fi")
        self.assertEqual(snapshot["services"][0]["ipv4"], ["192.168.1.1"])

    def test_apply_dispatches_serialized_snapshot_and_server_lists(self) -> None:
        core = _fake_core()
        snapshot = {"backend": "networksetup", "services": [{"service": "Wi-Fi"}]}
        with mock.patch.object(DNS, "is_macos_platform", return_value=True), mock.patch.dict(
            sys.modules, {"zapret_zen_core": core}
        ), mock.patch.object(
            DNS, "apply_windows_dns", side_effect=AssertionError("Windows path used")
        ), mock.patch.object(
            DNS, "apply_linux_dns", side_effect=AssertionError("Linux path used")
        ):
            DNS.apply_system_dns(
                snapshot,
                ["1.1.1.1"],
                ["2606:4700:4700::1111"],
                doh="https://cloudflare-dns.com/dns-query",
            )
        args = core.macos_dns_apply_json.call_args.args
        self.assertEqual(json.loads(args[0]), snapshot)
        self.assertEqual(json.loads(args[1]), ["1.1.1.1"])
        self.assertEqual(json.loads(args[2]), ["2606:4700:4700::1111"])

    def test_restore_and_reset_never_fall_into_windows_or_linux(self) -> None:
        core = _fake_core()
        snapshot = {"backend": "networksetup", "services": []}
        with mock.patch.object(DNS, "is_macos_platform", return_value=True), mock.patch.dict(
            sys.modules, {"zapret_zen_core": core}
        ), mock.patch.object(
            DNS, "restore_windows_dns", side_effect=AssertionError("Windows restore used")
        ), mock.patch.object(
            DNS, "restore_linux_dns", side_effect=AssertionError("Linux restore used")
        ), mock.patch.object(
            DNS, "reset_windows_dns", side_effect=AssertionError("Windows reset used")
        ), mock.patch.object(
            DNS, "reset_linux_dns", side_effect=AssertionError("Linux reset used")
        ):
            DNS.restore_system_dns(snapshot)
            DNS.reset_system_dns()
            DNS.flush_macos_dns_cache()
        core.macos_dns_restore_json.assert_called_once_with(
            json.dumps(snapshot, ensure_ascii=False)
        )
        core.macos_dns_reset.assert_called_once_with()
        core.macos_dns_flush_cache.assert_called_once_with()

    def test_missing_macos_core_feature_raises_clear_error(self) -> None:
        empty_core = types.ModuleType("zapret_zen_core")
        with mock.patch.dict(sys.modules, {"zapret_zen_core": empty_core}):
            with self.assertRaises(RuntimeError) as ctx:
                DNS.snapshot_macos_dns()
        self.assertIn("no macOS networking backend", str(ctx.exception))

    def test_core_errors_propagate_as_runtime_error(self) -> None:
        core = _fake_core()
        core.macos_dns_apply_json.side_effect = ValueError(
            "permission denied for networksetup -setdnsservers Wi-Fi"
        )
        with mock.patch.dict(sys.modules, {"zapret_zen_core": core}):
            with self.assertRaises(RuntimeError) as ctx:
                DNS.apply_macos_dns({"services": []}, ["1.1.1.1"], [])
        self.assertIn("permission denied", str(ctx.exception))

    def test_platform_helper_matches_sys_platform(self) -> None:
        with mock.patch.object(DNS.sys, "platform", "darwin"):
            self.assertTrue(DNS.is_macos_platform())
        with mock.patch.object(DNS.sys, "platform", "linux"):
            self.assertFalse(DNS.is_macos_platform())


if __name__ == "__main__":
    unittest.main()
