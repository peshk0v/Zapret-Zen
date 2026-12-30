"""macOS backend integration, startup checks and DNS privileged workflow."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen.services import (  # noqa: E402
    core_bridge,
    macos_integration,
    macos_permissions,
    macos_privileged,
    platform_compat,
)


class _Log:
    def __init__(self) -> None:
        self.entries: list[tuple[str, str, dict]] = []

    def log(self, level: str, message: str, **context) -> None:
        self.entries.append((level, message, context))


class _Notifications:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, level, title, message, **kwargs) -> None:
        self.items.append({"level": level, "title": title, "message": message, **kwargs})


class StartupChecksTests(unittest.TestCase):
    def _status(self, **overrides):
        payload = {
            "platform": "macos",
            "supported": True,
            "detection": {
                "os": "macos",
                "arch": "arm64",
                "supported_arch": True,
                "is_macos": True,
            },
            "macos_version": "14.5",
            "elevated": False,
            "admin_group": True,
            "capabilities": {
                "host_dns": True,
                "host_routing": True,
                "host_firewall": "pf",
                "packet_capture": "none",
                "capture_engine": "none",
            },
            "pending_restore": False,
            "journal_error": None,
            "errors": [],
        }
        payload.update(overrides)
        return payload

    def test_startup_checks_surface_real_backend_failures(self) -> None:
        log = _Log()
        notifications = _Notifications()
        status = self._status(
            pending_restore=True,
            startup_restore_error="restore failed",
            journal_error="corrupt journal",
            errors=["networksetup failed"],
        )
        with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
            macos_integration,
            "log_platform_context",
            return_value={},
        ), mock.patch.object(
            macos_integration,
            "fetch_network_status",
            return_value=(status, ""),
        ):
            summary = macos_integration.run_startup_checks(log, notifications)
        self.assertIs(summary["network_status"], status)
        levels = [entry[0] for entry in log.entries]
        self.assertIn("error", levels)
        messages = " ".join(entry[1] + " " + str(entry[2]) for entry in log.entries)
        self.assertIn("restore failed", messages)
        self.assertIn("corrupt journal", messages)
        dedupe = {item["details"]["dedupe_key"] for item in notifications.items}
        self.assertIn("macos_network_backend:restore_error", dedupe)
        self.assertIn("macos_network_backend:journal_error", dedupe)

    def test_unavailable_backend_is_reported_not_hidden(self) -> None:
        log = _Log()
        with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
            macos_integration,
            "log_platform_context",
            return_value={},
        ), mock.patch.object(
            macos_integration,
            "fetch_network_status",
            return_value=(None, "native core missing"),
        ):
            summary = macos_integration.run_startup_checks(log, None)
        self.assertEqual(summary["network_status_error"], "native core missing")
        self.assertTrue(
            any(entry[0] == "warning" and entry[1] == "macOS network backend status unavailable" for entry in log.entries)
        )

    def test_fetch_network_status_uses_native_payload(self) -> None:
        with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
            core_bridge,
            "macos_network_status",
            return_value=({"supported": True}, ""),
        ):
            payload, error = macos_integration.fetch_network_status()
        self.assertEqual(payload, {"supported": True})
        self.assertEqual(error, "")

    def test_diagnostics_summary_contains_platform_and_permissions(self) -> None:
        fake_info = platform_compat.PlatformInfo(
            os_name="macos",
            system="Darwin",
            identifier="macos-arm64",
            arch="arm64",
            process_arch="x86_64",
            python_arch="x86_64",
            is_rosetta=True,
            version="14.5",
            supported=True,
        )
        status = self._status()
        with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
            platform_compat, "platform_info", return_value=fake_info
        ), mock.patch.object(
            macos_integration, "fetch_network_status", return_value=(status, "")
        ), mock.patch.object(
            macos_permissions,
            "permission_snapshot",
            return_value={
                "issue": None,
                "requirements": [
                    {"id": "admin_privileges", "status": "authorization_required", "details": "admin"},
                ],
            },
        ):
            lines = macos_integration.diagnostics_summary()
        joined = "\n".join(lines)
        self.assertIn("macos-arm64", joined)
        self.assertIn("rosetta=yes", joined)
        self.assertIn("capture=none", joined)
        self.assertIn("Permission admin_privileges", joined)


class PlatformContextTests(unittest.TestCase):
    def test_log_platform_context_logs_paths_and_rosetta(self) -> None:
        log = _Log()
        fake_info = platform_compat.PlatformInfo(
            os_name="macos",
            system="Darwin",
            identifier="macos-arm64",
            arch="arm64",
            process_arch="x86_64",
            python_arch="x86_64",
            is_rosetta=True,
            version="14.5",
            supported=True,
        )
        paths = SimpleNamespace(
            data_dir="/tmp/data",
            logs_dir="/tmp/logs",
            cache_dir="/tmp/cache",
            ui_assets_dir="/tmp/assets",
            install_root="/tmp/install",
        )
        with mock.patch.object(platform_compat, "platform_info", return_value=fake_info), mock.patch.object(
            macos_permissions, "detect_macos_version", return_value="14.5"
        ), mock.patch.object(
            macos_permissions, "permission_snapshot", return_value={"requirements": [], "is_root": False, "admin_group": True, "osascript_available": True, "supported": True}
        ), mock.patch.object(
            macos_permissions, "macos_support_issue", return_value=None
        ):
            summary = macos_integration.log_platform_context(log, paths)
        self.assertEqual(summary["platform"], "macos-arm64")
        self.assertTrue(summary["rosetta"])
        self.assertTrue(any("Rosetta" in entry[1] for entry in log.entries))
        self.assertTrue(any("Application paths" in entry[1] for entry in log.entries))


class PrivilegedDnsTests(unittest.TestCase):
    def test_apply_dns_manager_privileged_uses_core_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime_dir = Path(tmp)
            (runtime_dir / "dns_manager.py").write_text(
                "PRESETS = {'cloudflare': {'ipv4': ['1.1.1.1'], 'ipv6': [], 'doh': ''}}\n"
                "def resolve_doh_host(url):\n    return ([], [])\n"
                "def snapshot_system_dns():\n    return {'backend': 'networksetup', 'services': [{'service': 'Wi-Fi'}]}\n",
                encoding="utf-8",
            )
            paths = SimpleNamespace(runtime_dir=runtime_dir)
            settings = SimpleNamespace(
                dns_custom_server=False,
                dns_custom_doh="",
                selected_dns_preset="cloudflare",
            )
            ok = macos_privileged.PrivilegedActionResult(True, "ok", result={"applied": True})
            with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
                macos_privileged, "run_dns_action", return_value=ok
            ) as action:
                result = macos_integration.apply_dns_manager_privileged(paths, settings)
        self.assertTrue(result.ok)
        args = action.call_args.args
        self.assertEqual(args[0], "dns_apply")
        self.assertEqual(args[1]["ipv4"], ["1.1.1.1"])
        self.assertIn("services", args[1]["snapshot"])

    def test_apply_dns_manager_missing_runtime_fails_clearly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = SimpleNamespace(runtime_dir=Path(tmp))
            settings = SimpleNamespace(
                dns_custom_server=False, dns_custom_doh="", selected_dns_preset=""
            )
            with mock.patch.object(platform_compat, "IS_MACOS", True):
                result = macos_integration.apply_dns_manager_privileged(paths, settings)
        self.assertFalse(result.ok)
        self.assertIn("dns_manager.py", result.message)


class CoreBridgeMacosTests(unittest.TestCase):
    def test_network_status_returns_error_instead_of_raising(self) -> None:
        with mock.patch.object(
            core_bridge, "_macos_network_call", side_effect=RuntimeError("boom")
        ):
            payload, error = core_bridge.macos_network_status()
        self.assertIsNone(payload)
        self.assertEqual(error, "boom")

    def test_network_status_parses_json(self) -> None:
        with mock.patch.object(
            core_bridge,
            "_macos_network_call",
            return_value='{"supported": true}',
        ):
            payload, error = core_bridge.macos_network_status()
        self.assertEqual(payload, {"supported": True})
        self.assertEqual(error, "")

    def test_dns_apply_forwards_serialized_arguments(self) -> None:
        with mock.patch.object(core_bridge, "_macos_network_call") as call:
            core_bridge.macos_dns_apply_json('{"services": []}', '["1.1.1.1"]', "[]")
        call.assert_called_once_with(
            "macos_dns_apply_json", '{"services": []}', '["1.1.1.1"]', "[]"
        )


if __name__ == "__main__":
    unittest.main()
