from __future__ import annotations

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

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

from zapret_zen.services import components  # noqa: E402
from zapret_zen.services import platform_compat as platform  # noqa: E402
from zapret_zen.services import privileged_daemon  # noqa: E402


class _FakeLog:
    def __init__(self) -> None:
        self.entries: list[tuple[str, str, dict]] = []

    def log(self, level: str, message: str, **fields) -> None:
        self.entries.append((level, message, fields))


def _manager(data_dir: Path, run_quiet: mock.Mock) -> components.ProcessManager:
    manager = object.__new__(components.ProcessManager)
    manager.storage = types.SimpleNamespace(paths=types.SimpleNamespace(data_dir=data_dir))
    manager.logging = _FakeLog()
    manager._run_quiet = run_quiet
    return manager


class QuicFirewallTests(unittest.TestCase):
    def test_linux_disable_without_marker_is_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_quiet = mock.Mock()
            manager = _manager(Path(tmp), run_quiet)
            with mock.patch.object(platform, "IS_WINDOWS", False), mock.patch.object(
                platform, "IS_MACOS", False
            ), mock.patch.object(
                platform, "IS_LINUX", True
            ), mock.patch.object(
                privileged_daemon, "ensure_started"
            ) as ensure_started, mock.patch.object(
                privileged_daemon, "set_quic_blocked"
            ) as set_blocked:
                self.assertTrue(manager.set_quic_blocked(False))
            ensure_started.assert_not_called()
            set_blocked.assert_not_called()
            run_quiet.assert_not_called()
            self.assertEqual(manager.logging.entries, [])

    def test_linux_enable_uses_privileged_daemon_and_writes_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_quiet = mock.Mock()
            manager = _manager(Path(tmp), run_quiet)
            with mock.patch.object(platform, "IS_WINDOWS", False), mock.patch.object(
                platform, "IS_MACOS", False
            ), mock.patch.object(
                platform, "IS_LINUX", True
            ), mock.patch.object(
                privileged_daemon, "ensure_started", return_value=True
            ), mock.patch.object(
                privileged_daemon, "set_quic_blocked", return_value=True
            ) as set_blocked:
                self.assertTrue(manager.set_quic_blocked(True))
            set_blocked.assert_called_once_with(True)
            self.assertTrue((Path(tmp) / components.ProcessManager.QUIC_BLOCK_MARKER).exists())
            run_quiet.assert_not_called()

    def test_linux_disable_after_enable_removes_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / components.ProcessManager.QUIC_BLOCK_MARKER
            marker.write_text("1\n", encoding="utf-8")
            manager = _manager(Path(tmp), mock.Mock())
            with mock.patch.object(platform, "IS_WINDOWS", False), mock.patch.object(
                platform, "IS_MACOS", False
            ), mock.patch.object(
                platform, "IS_LINUX", True
            ), mock.patch.object(
                privileged_daemon, "ensure_started", return_value=True
            ), mock.patch.object(
                privileged_daemon, "set_quic_blocked", return_value=True
            ) as set_blocked:
                self.assertTrue(manager.set_quic_blocked(False))
            set_blocked.assert_called_once_with(False)
            self.assertFalse(marker.exists())

    def test_linux_falls_back_to_pkexec_helper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_quiet = mock.Mock(return_value=types.SimpleNamespace(returncode=0, stdout="", stderr=""))
            manager = _manager(Path(tmp), run_quiet)
            helper = Path("/usr/libexec/zapret-zen/zapret-zen-privileged")
            with mock.patch.object(platform, "IS_WINDOWS", False), mock.patch.object(
                platform, "IS_MACOS", False
            ), mock.patch.object(
                platform, "IS_LINUX", True
            ), mock.patch.object(
                privileged_daemon, "ensure_started", return_value=False
            ), mock.patch.object(
                platform, "find_privileged_helper", return_value=helper
            ), mock.patch.object(
                platform, "is_privileged", return_value=False
            ), mock.patch.object(
                components.shutil, "which", return_value="/usr/bin/pkexec"
            ):
                self.assertTrue(manager.set_quic_blocked(True))
            run_quiet.assert_called_once_with(
                ["/usr/bin/pkexec", str(helper), "quic", "--state", "on"]
            )
            self.assertTrue((Path(tmp) / components.ProcessManager.QUIC_BLOCK_MARKER).exists())

    def test_windows_keeps_using_netsh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_quiet = mock.Mock(return_value=types.SimpleNamespace(returncode=0, stdout="", stderr=""))
            manager = _manager(Path(tmp), run_quiet)
            with mock.patch.object(platform, "IS_WINDOWS", True), mock.patch.object(
                platform, "IS_MACOS", False
            ):
                self.assertTrue(manager.set_quic_blocked(True))
            run_quiet.assert_called_once_with(
                [
                    "netsh",
                    "advfirewall",
                    "firewall",
                    "show",
                    "rule",
                    f"name={components.ProcessManager.QUIC_BLOCK_RULE_NAME}",
                ]
            )


if __name__ == "__main__":
    unittest.main()
