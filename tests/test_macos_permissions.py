"""macOS permissions, authorization helper and privileged action workflow."""

from __future__ import annotations

import json
import subprocess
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

from zapret_zen.services import macos_permissions, macos_privileged, platform_compat  # noqa: E402


def _completed(returncode: int = 0, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(["osascript"], returncode, stdout, stderr)


class VersionAndSupportTests(unittest.TestCase):
    def test_parse_macos_version(self) -> None:
        self.assertEqual(macos_permissions.parse_macos_version("14.5"), (14, 5, 0))
        self.assertEqual(macos_permissions.parse_macos_version("12"), (12, 0, 0))
        self.assertEqual(macos_permissions.parse_macos_version("15.1.2"), (15, 1, 2))
        self.assertIsNone(macos_permissions.parse_macos_version(""))
        self.assertIsNone(macos_permissions.parse_macos_version("abc"))

    def test_supported_version_threshold(self) -> None:
        self.assertTrue(macos_permissions.is_supported_macos_version("12.0"))
        self.assertFalse(macos_permissions.is_supported_macos_version("11.7.10"))
        self.assertFalse(macos_permissions.is_supported_macos_version(""))

    def test_detect_version_prefers_injected_platform_version(self) -> None:
        self.assertEqual(
            macos_permissions.detect_macos_version(platform_version="14.2"),
            "14.2",
        )

    def test_support_issue_for_unsupported_version_and_arch(self) -> None:
        arm = platform_compat.detect_platform_info(
            sys_platform="darwin", machine="arm64", mac_version="11.7",
            sysctl_reader=lambda name: "",
        )
        issue = macos_permissions.macos_support_issue(info=arm, version="11.7")
        self.assertIsNotNone(issue)
        self.assertEqual(issue.code, "unsupported_version")
        bad = platform_compat.detect_platform_info(
            sys_platform="darwin", machine="ppc64", mac_version="14.0",
            sysctl_reader=lambda name: "",
        )
        issue = macos_permissions.macos_support_issue(info=bad, version="14.0")
        self.assertEqual(issue.code, "unsupported_arch")

    def test_supported_macos_has_no_issue(self) -> None:
        info = platform_compat.detect_platform_info(
            sys_platform="darwin", machine="arm64", mac_version="14.5",
            sysctl_reader=lambda name: "",
        )
        self.assertIsNone(macos_permissions.macos_support_issue(info=info, version="14.5"))


class PermissionSnapshotTests(unittest.TestCase):
    def test_root_member_statuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent = Path(tmp) / "LaunchAgents" / "com.peshkov.zapret-zen.plist"
            agent.parent.mkdir(parents=True)
            with mock.patch.object(
                platform_compat, "autostart_launch_agent_path", return_value=agent
            ), mock.patch.object(
                macos_permissions, "osascript_path", return_value="/usr/bin/osascript"
            ), mock.patch.object(
                platform_compat, "IS_MACOS", True
            ), mock.patch.object(
                platform_compat, "CAPTURE_ENGINE_AVAILABLE", True
            ):
                snapshot = macos_permissions.permission_snapshot(
                    version="14.5", admin_group=True, root=True
                )
        statuses = {item["id"]: item["status"] for item in snapshot["requirements"]}
        self.assertEqual(statuses["admin_privileges"], "granted")
        self.assertEqual(statuses["system_dns"], "granted")
        self.assertEqual(statuses["capture_engine"], "granted")
        self.assertEqual(statuses["network_extension"], "unavailable")
        self.assertEqual(statuses["autostart"], "granted")
        self.assertTrue(snapshot["supported"])
        self.assertTrue(snapshot["capture_engine_available"])

    def test_non_admin_user_requires_authorization(self) -> None:
        fake_info = platform_compat.PlatformInfo(
            os_name="macos",
            system="Darwin",
            identifier="macos-arm64",
            arch="arm64",
            process_arch="arm64",
            python_arch="arm64",
            is_rosetta=False,
            version="14.5",
            supported=True,
        )
        with mock.patch.object(
            platform_compat, "autostart_launch_agent_path",
            return_value=Path("/nonexistent/LaunchAgents/agent.plist"),
        ), mock.patch.object(
            macos_permissions, "osascript_path", return_value="/usr/bin/osascript"
        ), mock.patch.object(
            platform_compat, "platform_info", return_value=fake_info
        ):
            snapshot = macos_permissions.permission_snapshot(
                version="14.5", admin_group=True, root=False
            )
            denied = macos_permissions.permission_snapshot(
                version="11.0", admin_group=False, root=False
            )
        statuses = {item["id"]: item["status"] for item in snapshot["requirements"]}
        self.assertEqual(statuses["admin_privileges"], "authorization_required")
        self.assertFalse(snapshot["is_root"])
        self.assertFalse(denied["supported"])
        self.assertEqual(denied["issue"]["code"], "unsupported_version")

    def test_permission_requirement_for_action_mapping(self) -> None:
        self.assertEqual(
            macos_permissions.permission_requirement_for_action("dns-manager"),
            "system_dns",
        )
        self.assertEqual(
            macos_permissions.permission_requirement_for_action("zapret"),
            "capture_engine",
        )
        self.assertEqual(
            macos_permissions.permission_requirement_for_action("quic"),
            "routing_firewall",
        )
        self.assertEqual(
            macos_permissions.permission_requirement_for_action("system_dns"),
            "system_dns",
        )


class AuthorizationTests(unittest.TestCase):
    def test_build_osascript_command_escapes_and_env(self) -> None:
        script = macos_permissions.build_osascript_command(
            ["/bin/echo", 'hello "world"'],
            env={"HOME": "/Users/a b"},
        )
        self.assertIn("with administrator privileges", script)
        self.assertIn("HOME='/Users/a b'", script)
        self.assertIn('\\"world\\"', script)

    def test_authorization_success_and_statuses(self) -> None:
        calls = []

        def runner(argv):
            calls.append(argv)
            return _completed(0, "")

        result = macos_permissions.run_with_administrator_privileges(
            ["/bin/true"], runner=runner, macos=True
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "ok")
        self.assertEqual(calls[0][0], "/usr/bin/osascript")

        cancelled = macos_permissions.run_with_administrator_privileges(
            ["/bin/true"],
            runner=lambda argv: _completed(1, "", "User canceled. (-128)"),
            macos=True,
        )
        self.assertFalse(cancelled.ok)
        self.assertEqual(cancelled.status, "cancelled")

        denied = macos_permissions.run_with_administrator_privileges(
            ["/bin/true"],
            runner=lambda argv: _completed(1, "", "not authorized"),
            macos=True,
        )
        self.assertEqual(denied.status, "denied")

        unavailable = macos_permissions.run_with_administrator_privileges(
            ["/bin/true"], runner=lambda argv: _completed(0), macos=False
        )
        self.assertEqual(unavailable.status, "unavailable")

    def test_authorization_runner_error_is_unavailable(self) -> None:
        def runner(argv):
            raise OSError("osascript missing")

        result = macos_permissions.run_with_administrator_privileges(
            ["/bin/true"], runner=runner, macos=True
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "unavailable")
        self.assertIn("osascript", result.message)

    def test_permission_error_detection(self) -> None:
        self.assertTrue(macos_permissions.is_permission_error("permission denied for networksetup"))
        self.assertTrue(macos_permissions.is_permission_error("Operation not permitted"))
        self.assertTrue(macos_permissions.is_permission_error("требуются права администратора"))
        self.assertFalse(macos_permissions.is_permission_error("timeout"))


class PromptTrackerTests(unittest.TestCase):
    def test_prompt_is_shown_once_per_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tracker = macos_permissions.PermissionPromptTracker(Path(tmp) / "state.json")
            self.assertTrue(tracker.should_prompt("system_dns", reason="denied"))
            tracker.mark_prompted("system_dns", reason="denied")
            self.assertFalse(tracker.should_prompt("system_dns", reason="denied"))
            self.assertTrue(tracker.should_prompt("system_dns", reason="other"))
            self.assertTrue(tracker.should_prompt("system_dns", reason="denied", force=True))
            tracker.clear("system_dns")
            self.assertTrue(tracker.should_prompt("system_dns", reason="denied"))


class PrivilegedActionTests(unittest.TestCase):
    def test_run_privileged_action_parses_response(self) -> None:
        paths: dict[str, Path] = {}

        def builder(request_path: Path, response_path: Path):
            paths["request"] = request_path
            paths["response"] = response_path
            return ["/bin/true"]

        def runner(argv):
            request = json.loads(paths["request"].read_text(encoding="utf-8"))
            self.assertEqual(request["action"], "dns_reset")
            paths["response"].write_text(
                json.dumps({"ok": True, "status": "ok", "result": {"reset": True}}),
                encoding="utf-8",
            )
            return _completed(0)

        result = macos_privileged.run_privileged_action(
            "dns_reset",
            {},
            runner=runner,
            command_builder=builder,
            macos=True,
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.result, {"reset": True})

    def test_run_privileged_action_rejects_unknown_action(self) -> None:
        result = macos_privileged.run_privileged_action("rm_rf", {}, macos=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "invalid_request")

    def test_run_privileged_action_cancelled(self) -> None:
        result = macos_privileged.run_privileged_action(
            "write_hosts",
            {"path": "/etc/hosts", "content": "x"},
            runner=lambda argv: _completed(1, "", "User canceled. (-128)"),
            command_builder=lambda req, resp: ["/bin/true"],
            macos=True,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "cancelled")

    def test_execute_request_dns_apply_calls_core(self) -> None:
        with mock.patch(
            "zapret_zen.services.core_bridge.macos_dns_apply_json"
        ) as apply_mock:
            response = macos_privileged.execute_request(
                {
                    "action": "dns_apply",
                    "payload": {"snapshot": {"services": []}, "ipv4": ["1.1.1.1"], "ipv6": []},
                    "home": "/tmp/home",
                }
            )
        self.assertTrue(response["ok"])
        args = apply_mock.call_args.args
        self.assertEqual(json.loads(args[1]), ["1.1.1.1"])

    def test_execute_request_rejects_arbitrary_hosts_path(self) -> None:
        response = macos_privileged.execute_request(
            {
                "action": "write_hosts",
                "payload": {"path": "/tmp/hosts", "content": "x"},
            }
        )
        self.assertFalse(response["ok"])
        self.assertIn("/etc/hosts", response["message"])

    def test_write_hosts_privileged_verifies_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "hosts"
            target.write_text("expected\n", encoding="utf-8")
            with mock.patch.object(
                macos_privileged,
                "run_privileged_action",
                return_value=macos_privileged.PrivilegedActionResult(True, "ok"),
            ):
                result = macos_privileged.write_hosts_privileged(target, "expected\n")
            self.assertTrue(result.ok)
            with mock.patch.object(
                macos_privileged,
                "run_privileged_action",
                return_value=macos_privileged.PrivilegedActionResult(True, "ok"),
            ):
                mismatch = macos_privileged.write_hosts_privileged(target, "different\n")
            self.assertFalse(mismatch.ok)
            self.assertIn("не совпало", mismatch.message)

    def test_cli_writes_response_and_returns_failure_for_invalid_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            response_path = Path(tmp) / "response.json"
            request_path.write_text(json.dumps({"action": "bad"}), encoding="utf-8")
            code = macos_privileged.cli_main(
                ["--macos-privileged-action", str(request_path), str(response_path)]
            )
            self.assertEqual(code, 1)
            response = json.loads(response_path.read_text(encoding="utf-8"))
            self.assertFalse(response["ok"])


if __name__ == "__main__":
    unittest.main()
