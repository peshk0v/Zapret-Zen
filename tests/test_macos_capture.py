"""Unit tests for the root-only macOS utun/PF/BPF capture helper."""

from __future__ import annotations

import importlib.util
import json
import os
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

from zapret_zen.services import macos_capture, macos_privileged  # noqa: E402


def _result(returncode: int = 0, stdout: str = "", stderr: str = ""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class PureHelperTests(unittest.TestCase):
    def test_parse_default_route(self) -> None:
        text = (
            "   route to: default\n"
            "destination: default\n"
            "       mask: default\n"
            "    gateway: 192.168.1.1\n"
            "  interface: en0\n"
        )
        self.assertEqual(
            macos_capture.parse_default_route(text), ("en0", "192.168.1.1")
        )
        self.assertEqual(macos_capture.parse_default_route(""), ("", ""))

    def test_parse_mac_extracts_first_address(self) -> None:
        self.assertEqual(
            macos_capture.parse_mac("? (192.168.1.1) at aa:bb:cc:dd:ee:ff on en0"),
            "aa:bb:cc:dd:ee:ff",
        )
        self.assertEqual(
            macos_capture.parse_mac("fe80::1%en0 at 11:22:33:44:55:66"),
            "11:22:33:44:55:66",
        )
        self.assertIsNone(macos_capture.parse_mac("no address here"))

    def test_normalize_port_ranges_accepts_pairs_and_strings(self) -> None:
        self.assertEqual(
            macos_capture.normalize_port_ranges([[443, 443], [80, 80]]),
            [(443, 443), (80, 80)],
        )
        self.assertEqual(
            macos_capture.normalize_port_ranges("443, 8000-8010"),
            [(443, 443), (8000, 8010)],
        )
        with self.assertRaises(macos_capture.CaptureSetupError):
            macos_capture.normalize_port_ranges([[0, 443]])

    def test_build_pf_rules_uses_route_to_and_user_policy(self) -> None:
        rules = macos_capture.build_pf_rules(
            [(80, 80), (443, 443)], [(19294, 19344)]
        )
        self.assertIn(
            "pass out quick route-to (utun50 10.77.0.2) inet proto tcp",
            rules,
        )
        self.assertIn("port { 80,443 }", rules)
        self.assertIn("inet proto udp", rules)
        self.assertIn("port { 19294:19344 }", rules)
        self.assertIn("user { >root } no state", rules)
        self.assertEqual(macos_capture.build_pf_rules([], []), "")
        with self.assertRaises(macos_capture.CaptureSetupError):
            macos_capture.build_pf_rules([(443, 443)], [], interface="bad iface")

    def test_watchdog_script_tears_down_pf_and_restores_keepinit(self) -> None:
        script = macos_capture.watchdog_script_text(
            anchor="com.apple.zapret-zen",
            token_file=Path("/tmp/token"),
            keepinit_file=Path("/tmp/keepinit"),
        )
        self.assertIn("com.apple.zapret-zen", script)
        self.assertIn("/sbin/pfctl -X", script)
        self.assertIn("net.inet.tcp.keepinit", script)
        self.assertIn("sleep 0.2", script)


class PayloadValidationTests(unittest.TestCase):
    def _payload(self, **overrides):
        payload = {
            "program": str(REPO_ROOT / "bin" / "utunws2"),
            "args": ["--filter-tcp=443"],
            "cwd": str(REPO_ROOT / "bin"),
            "log_path": str(REPO_ROOT / "logs" / "zapret.log"),
            "user": "alice",
            "parent_pid": 1234,
            "tcp_ports": [[443, 443]],
            "udp_ports": [],
        }
        payload.update(overrides)
        return payload

    def test_rejects_non_utunws2_program(self) -> None:
        with self.assertRaises(macos_capture.CaptureSetupError):
            macos_capture._validate_payload(
                self._payload(program="/tmp/bin/helper")
            )

    def test_rejects_config_file_with_extra_arguments(self) -> None:
        with self.assertRaises(macos_capture.CaptureSetupError):
            macos_capture._validate_payload(
                self._payload(args=["@/tmp/args.conf", "--filter-tcp=443"])
            )

    def test_accepts_single_config_file_argument(self) -> None:
        spec = macos_capture._validate_payload(
            self._payload(args=["@/tmp/args.conf"])
        )
        self.assertEqual(spec["args"], ["@/tmp/args.conf"])
        self.assertEqual(spec["tcp_ports"], [(443, 443)])


class _FakeProcess:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.terminated = False

    def poll(self):
        return None

    def terminate(self) -> None:
        self.terminated = True


class SmokeEngineLogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        path = REPO_ROOT / "scripts" / "smoke_macos_capture.py"
        spec = importlib.util.spec_from_file_location("smoke_macos_capture", path)
        assert spec is not None and spec.loader is not None
        cls.smoke = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.smoke)

    def test_scan_engine_log_reads_past_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "engine.log"
            log.write_text(
                "utun interface: utun50\n" + ("packet: packet debug line\n" * 1000),
                encoding="utf-8",
            )
            self.assertEqual(self.smoke._scan_engine_log(log), (True, False))

            log.write_text(
                "opening macOS utun interface\nBPF reinject: failed\n",
                encoding="utf-8",
            )
            self.assertEqual(self.smoke._scan_engine_log(log), (False, True))

    def test_verify_cleanup_waits_for_all_watchdog_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            token = root / "token"
            keepinit = root / "keepinit"
            token.write_text("12345\n", encoding="utf-8")
            keepinit.write_text("75\n", encoding="utf-8")
            polls = {"pf": 0}
            sleeps = {"count": 0}

            def pf_rules_present() -> bool:
                polls["pf"] += 1
                return polls["pf"] == 1

            def fake_sleep(_seconds: float) -> None:
                sleeps["count"] += 1
                if sleeps["count"] >= 2:
                    token.unlink(missing_ok=True)
                    keepinit.unlink(missing_ok=True)

            with mock.patch.object(
                self.smoke.macos_capture, "PF_TOKEN_FILE", token
            ), mock.patch.object(
                self.smoke.macos_capture, "KEEPINIT_FILE", keepinit
            ), mock.patch.object(
                self.smoke, "_pf_capture_rules_present", side_effect=pf_rules_present
            ), mock.patch.object(
                self.smoke.time, "sleep", side_effect=fake_sleep
            ), mock.patch.object(
                self.smoke, "_force_cleanup"
            ) as force_cleanup:
                self.assertEqual(self.smoke._verify_cleanup(None), [])
            force_cleanup.assert_not_called()


class StartCaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.program = self.root / "bin" / "utunws2"
        self.program.parent.mkdir(parents=True)
        self.program.write_bytes(b"#!/bin/sh\n")
        self.cwd = self.root / "bin"
        self.log_path = self.root / "logs" / "zapret.log"
        self.token_file = self.root / "token"
        self.keepinit_file = self.root / "keepinit"
        self.watchdog_script = self.root / "watchdog.sh"
        self.commands: list[list[str]] = []
        self.loaded_rules = ""
        self.engine_argv: list[str] = []
        self.engine_env: dict[str, str] = {}
        self.popen_calls: list[tuple[list[str], dict]] = []
        self.processes = [_FakeProcess(4242), _FakeProcess(4243)]

    def _runner(self, argv, **kwargs):
        argv = [str(part) for part in argv]
        self.commands.append(argv)
        if argv[:4] == [macos_capture.ROUTE, "-n", "get", "default"]:
            return _result(
                0,
                "   gateway: 192.168.1.1\n   interface: en0\n",
            )
        if argv[:5] == [macos_capture.ROUTE, "-n", "get", "-inet6", "default"]:
            return _result(1, "", "no ipv6 default")
        if argv[0] == macos_capture.PING:
            return _result(0)
        if argv[0] == macos_capture.ARP:
            return _result(
                0, "? (192.168.1.1) at aa:bb:cc:dd:ee:ff on en0 ifscope permanent"
            )
        if argv[0] == macos_capture.NDP:
            return _result(0)
        if argv[0] == macos_capture.IFCONFIG:
            return _result(0)
        if argv[0] == macos_capture.SYSCTL and argv[1] == "-n":
            return _result(0, "75\n")
        if argv[0] == macos_capture.PFCTL and argv[1:3] == ["-s", "info"]:
            return _result(0, "Status: Disabled\n")
        if argv[0] == macos_capture.PFCTL and argv[1] == "-E":
            return _result(0, "Token : 12345\n")
        if argv[0] == macos_capture.PFCTL and argv[1:3] == ["-a", macos_capture.ANCHOR]:
            if "-f" in argv:
                self.loaded_rules = str(kwargs.get("input") or "")
            return _result(0)
        if argv[0] == macos_capture.PKILL:
            return _result(0)
        return _result(0)

    def _popen(self, argv, **kwargs):
        argv = [str(part) for part in argv]
        self.popen_calls.append((argv, kwargs))
        if argv[0].endswith("utunws2"):
            self.engine_argv = argv
            self.engine_env = dict(kwargs.get("env") or {})
        return self.processes[len(self.popen_calls) - 1]

    def test_start_capture_writes_pf_rules_and_starts_watchdog(self) -> None:
        payload = {
            "program": str(self.program),
            "args": ["--filter-tcp=443"],
            "cwd": str(self.cwd),
            "log_path": str(self.log_path),
            "user": "alice",
            "parent_pid": 777,
            "tcp_ports": [[80, 80], [443, 443]],
            "udp_ports": [[443, 443]],
        }
        with mock.patch.object(
            macos_capture, "PF_TOKEN_FILE", self.token_file
        ), mock.patch.object(
            macos_capture, "KEEPINIT_FILE", self.keepinit_file
        ), mock.patch.object(
            macos_capture, "WATCHDOG_SCRIPT", self.watchdog_script
        ):
            result = macos_capture.start_capture(
                payload,
                runner=self._runner,
                popen=self._popen,
                sleep=lambda _seconds: None,
            )

        self.assertEqual(result["pid"], 4242)
        self.assertEqual(result["interface"], "utun50")
        self.assertEqual(self.engine_argv, [str(self.program), "--user=alice", "--filter-tcp=443"])
        self.assertEqual(self.engine_env["ZAPRET_IFACE"], "en0")
        self.assertEqual(self.engine_env["ZAPRET_GATEWAY_MAC"], "aa:bb:cc:dd:ee:ff")
        self.assertEqual(self.engine_env["ZAPRET_UTUN_UNIT"], "51")
        self.assertIn("route-to (utun50 10.77.0.2) inet proto tcp", self.loaded_rules)
        self.assertIn("port { 80,443 }", self.loaded_rules)
        self.assertIn("inet proto udp", self.loaded_rules)
        self.assertEqual(self.token_file.read_text(encoding="utf-8").strip(), "12345")
        self.assertEqual(self.keepinit_file.read_text(encoding="utf-8").strip(), "75")
        self.assertTrue(
            any(
                argv[0] == macos_capture.SYSCTL
                and "net.inet.tcp.keepinit=7000" in argv
                for argv in self.commands
            )
        )
        self.assertTrue(self.watchdog_script.is_file())
        if os.name != "nt":
            self.assertEqual(self.watchdog_script.stat().st_mode & 0o777, 0o700)
        watchdog_argv = self.popen_calls[1][0]
        self.assertEqual(watchdog_argv[:2], ["/bin/sh", str(self.watchdog_script)])
        self.assertEqual(watchdog_argv[2:], ["777", "4242"])
        self.assertIn("com.apple/zapret-zen", self.watchdog_script.read_text(encoding="utf-8"))

    def test_config_file_is_passed_as_the_only_engine_argument(self) -> None:
        payload = {
            "program": str(self.program),
            "args": [f"@{self.root / 'args.conf'}"],
            "cwd": str(self.cwd),
            "log_path": str(self.log_path),
            "user": "alice",
            "parent_pid": 777,
            "tcp_ports": [[443, 443]],
            "udp_ports": [],
        }
        with mock.patch.object(
            macos_capture, "PF_TOKEN_FILE", self.token_file
        ), mock.patch.object(
            macos_capture, "KEEPINIT_FILE", self.keepinit_file
        ), mock.patch.object(
            macos_capture, "WATCHDOG_SCRIPT", self.watchdog_script
        ):
            macos_capture.start_capture(
                payload,
                runner=self._runner,
                popen=self._popen,
                sleep=lambda _seconds: None,
            )
        self.assertEqual(
            self.engine_argv,
            [str(self.program), f"@{self.root / 'args.conf'}"],
        )

    def test_failed_pf_load_terminates_engine_and_removes_token(self) -> None:
        payload = {
            "program": str(self.program),
            "args": ["--filter-tcp=443"],
            "cwd": str(self.cwd),
            "log_path": str(self.log_path),
            "user": "alice",
            "parent_pid": 777,
            "tcp_ports": [[443, 443]],
            "udp_ports": [],
        }

        def failing_runner(argv, **kwargs):
            result = self._runner(argv, **kwargs)
            if (
                argv
                and argv[0] == macos_capture.PFCTL
                and len(argv) > 3
                and argv[1:3] == ["-a", macos_capture.ANCHOR]
                and "-f" in argv
            ):
                return _result(1, "", "pfctl: syntax error")
            return result

        with mock.patch.object(
            macos_capture, "PF_TOKEN_FILE", self.token_file
        ), mock.patch.object(
            macos_capture, "KEEPINIT_FILE", self.keepinit_file
        ), mock.patch.object(
            macos_capture, "WATCHDOG_SCRIPT", self.watchdog_script
        ):
            with self.assertRaises(macos_capture.CaptureSetupError):
                macos_capture.start_capture(
                    payload,
                    runner=failing_runner,
                    popen=self._popen,
                    sleep=lambda _seconds: None,
                )
        self.assertTrue(self.processes[0].terminated)
        self.assertTrue(self.processes[1].terminated)
        self.assertFalse(self.token_file.exists())

    def test_privileged_execute_request_routes_capture_start(self) -> None:
        with mock.patch.object(
            macos_capture,
            "start_capture",
            return_value={"pid": 99, "interface": "utun50"},
        ) as starter:
            response = macos_privileged.execute_request(
                {"action": "capture_start", "payload": {"program": "/tmp/utunws2"}}
            )
        self.assertTrue(response["ok"])
        self.assertEqual(response["result"], {"pid": 99, "interface": "utun50"})
        starter.assert_called_once_with({"program": "/tmp/utunws2"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
