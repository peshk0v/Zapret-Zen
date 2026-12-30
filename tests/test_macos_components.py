"""macOS-aware ProcessManager behaviour and autostart LaunchAgent."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

try:
    from zapret_zen.services import components  # noqa: E402
except Exception as error:  # pragma: no cover - optional runtime deps
    components = None  # type: ignore[assignment]
    _IMPORT_ERROR = error
else:
    _IMPORT_ERROR = None

from zapret_zen.services import platform_compat  # noqa: E402
from zapret_zen.services.autostart import AutostartManager  # noqa: E402


class _Log:
    def __init__(self) -> None:
        self.entries: list[tuple[str, str, dict]] = []

    def log(self, level: str, message: str, **context) -> None:
        self.entries.append((level, message, context))


@unittest.skipIf(components is None, f"components import failed: {_IMPORT_ERROR}")
class MacosComponentsTests(unittest.TestCase):
    def _manager(self) -> components.ProcessManager:
        manager = object.__new__(components.ProcessManager)
        manager._states = {}
        manager.logging = _Log()
        manager._state_cache = []
        manager._state_cache_at = 0.0
        return manager

    def test_start_zapret_on_macos_fails_honestly(self) -> None:
        manager = self._manager()
        with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
            platform_compat, "CAPTURE_ENGINE_AVAILABLE", False
        ), mock.patch.object(platform_compat, "PLATFORM_IDENTIFIER", "macos-arm64"):
            state = manager._start_zapret("zapret")
        self.assertEqual(state.status, "error")
        self.assertIn("not supported on macOS", state.last_error)
        self.assertTrue(any(entry[0] == "error" for entry in manager.logging.entries))

    def test_ping_uses_millisecond_timeout_on_macos(self) -> None:
        manager = self._manager()
        manager._run_quiet = mock.Mock(
            return_value=types.SimpleNamespace(returncode=1, stdout="", stderr="")
        )
        with mock.patch.object(platform_compat, "IS_WINDOWS", False), mock.patch.object(
            platform_compat, "IS_MACOS", True
        ):
            manager._ping_target_measured("1.1.1.1")
        command = manager._run_quiet.call_args.args[0]
        self.assertEqual(command[0], "ping")
        index = command.index("-W")
        self.assertEqual(command[index + 1], "2000")

    def test_macos_telegram_app_launched_with_open(self) -> None:
        manager = self._manager()
        manager._popen_kwargs = {}
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Telegram.app"
            app.mkdir()
            with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
                components.shutil, "which", return_value="/usr/bin/open"
            ), mock.patch.object(components.subprocess, "Popen") as popen:
                manager._launch_telegram_candidate(app, "tg://proxy")
        command = popen.call_args.args[0]
        self.assertEqual(command[:3], ["/usr/bin/open", "-a", str(app)])
        self.assertEqual(command[3], "tg://proxy")

    def test_macos_telegram_candidates_include_app_bundle(self) -> None:
        manager = self._manager()
        with tempfile.TemporaryDirectory() as tmp:
            fake_app = Path(tmp) / "Telegram.app"
            fake_app.mkdir()
            with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
                components,
                "Path",
                side_effect=lambda value="": Path(tmp) / "Applications" / "Telegram.app"
                if str(value) == "/Applications/Telegram.app"
                else Path(value),
            ), mock.patch.object(Path, "exists", return_value=True):
                candidates = manager._telegram_desktop_candidates()
        self.assertTrue(any(str(path).endswith("Telegram.app") for path in candidates))

    def test_stop_dns_manager_failure_is_not_reported_as_stopped(self) -> None:
        manager = self._manager()
        with tempfile.TemporaryDirectory() as tmp:
            manager.storage = types.SimpleNamespace(
                paths=types.SimpleNamespace(data_dir=Path(tmp))
            )
            written: dict[str, object] = {}

            class _FakeDns:
                @staticmethod
                def read_state(path):
                    return {"previous_adapters": None}

                @staticmethod
                def reset_system_dns():
                    raise RuntimeError("permission denied")

                @staticmethod
                def restore_system_dns(adapters):
                    raise AssertionError("no adapters expected")

                @staticmethod
                def write_state(path, payload):
                    written.update(payload)

            manager._import_dns_manager = lambda: _FakeDns
            with mock.patch.object(platform_compat, "IS_WINDOWS", False), mock.patch.object(
                platform_compat, "IS_LINUX", True
            ), mock.patch.object(platform_compat, "IS_MACOS", False):
                state = manager._stop_dns_manager("dns-manager")
        self.assertEqual(state.status, "error")
        self.assertIn("permission denied", state.last_error)
        self.assertTrue(written["active"])


class _StubLog:
    def log(self, *args, **kwargs) -> None:
        pass


class MacosAutostartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.agent = self.home / "Library" / "LaunchAgents" / "com.peshkov.zapret-zen.plist"
        self.logs = self.home / "Library" / "Logs" / "Zapret-Zen"
        self.executable = self.home / "Zapret-Zen.app" / "Contents" / "MacOS" / "Zapret-Zen"
        self.executable.parent.mkdir(parents=True)
        self.executable.write_bytes(b"#!/bin/sh\n")
        self.executable.chmod(0o755)
        self.loaded = False
        self.launchctl_calls: list[list[str]] = []

    def _fake_launchctl(self, args: list[str]):
        self.launchctl_calls.append(list(args))
        if args and args[0] == "bootstrap":
            self.loaded = True
            return subprocess.CompletedProcess(["launchctl"], 0, "", "")
        if args and args[0] == "bootout":
            self.loaded = False
            return subprocess.CompletedProcess(["launchctl"], 0, "", "")
        if args and args[0] == "print":
            return subprocess.CompletedProcess(
                ["launchctl"], 0 if self.loaded else 1, "", "" if self.loaded else "not found"
            )
        return subprocess.CompletedProcess(["launchctl"], 0, "", "")

    def _manager(self, launchctl=None) -> AutostartManager:
        manager = AutostartManager(_StubLog())  # type: ignore[arg-type]
        manager._launchctl = launchctl or self._fake_launchctl
        return manager

    def _patches(self):
        return mock.patch.multiple(
            platform_compat,
            IS_MACOS=True,
            IS_WINDOWS=False,
            IS_LINUX=False,
            autostart_launch_agent_path=mock.Mock(return_value=self.agent),
            user_logs_root=mock.Mock(return_value=self.logs),
        )

    def test_enable_writes_launch_agent_and_bootstraps(self) -> None:
        with self._patches(), mock.patch(
            "zapret_zen.services.autostart.sys.executable", str(self.executable)
        ):
            manager = self._manager()
            self.assertTrue(manager.set_enabled(True))
            self.assertTrue(manager.is_enabled())
            payload = plistlib.loads(self.agent.read_bytes())
        self.assertEqual(payload["Label"], "com.peshkov.zapret-zen")
        self.assertTrue(payload["RunAtLoad"])
        self.assertEqual(
            payload["ProgramArguments"], [str(self.executable), "--autostart-launch"]
        )
        self.assertTrue(any(call[0] == "bootstrap" for call in self.launchctl_calls))

    def test_disable_removes_launch_agent(self) -> None:
        with self._patches(), mock.patch(
            "zapret_zen.services.autostart.sys.executable", str(self.executable)
        ):
            manager = self._manager()
            self.assertTrue(manager.set_enabled(True))
            self.assertFalse(manager.set_enabled(False))
            self.assertFalse(self.agent.exists())
            self.assertFalse(manager.is_enabled())

    def test_bootstrap_rejection_is_reported_and_cleaned_up(self) -> None:
        def rejecting_launchctl(args: list[str]):
            if args and args[0] == "bootstrap":
                return subprocess.CompletedProcess(
                    ["launchctl"], 1, "", "Bootstrap failed: 5: Input/output error"
                )
            if args and args[0] == "print":
                return subprocess.CompletedProcess(["launchctl"], 1, "", "not found")
            return subprocess.CompletedProcess(["launchctl"], 0, "", "")

        with self._patches(), mock.patch(
            "zapret_zen.services.autostart.sys.executable", str(self.executable)
        ):
            manager = self._manager(rejecting_launchctl)
            self.assertFalse(manager.set_enabled(True))
            self.assertFalse(self.agent.exists())

    def test_stale_launch_agent_repair_rewrites_program(self) -> None:
        self.agent.parent.mkdir(parents=True)
        stale = {
            "Label": "com.peshkov.zapret-zen",
            "ProgramArguments": ["/nonexistent/Zapret-Zen", "--autostart-launch"],
            "RunAtLoad": True,
        }
        self.agent.write_bytes(plistlib.dumps(stale))
        with self._patches(), mock.patch(
            "zapret_zen.services.autostart.sys.executable", str(self.executable)
        ):
            manager = self._manager()
            self.assertTrue(manager.repair_macos_entry())
            payload = plistlib.loads(self.agent.read_bytes())
        self.assertEqual(
            payload["ProgramArguments"], [str(self.executable), "--autostart-launch"]
        )

    def test_invalid_program_is_not_reported_enabled(self) -> None:
        with self._patches(), mock.patch(
            "zapret_zen.services.autostart.sys.executable", "/nonexistent/Zapret-Zen"
        ):
            manager = self._manager()
            self.assertFalse(manager.is_enabled())


if __name__ == "__main__":
    unittest.main()
