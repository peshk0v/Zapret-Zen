"""Regression tests for single-instance IPC helpers in ``zapret_zen.app``.

No full GUI is started; a QCoreApplication is enough for QLocalServer and
QLocalSocket. Each test uses a unique IPC name so parallel runs cannot collide.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from PySide6.QtCore import QCoreApplication  # noqa: E402
from PySide6.QtNetwork import QLocalServer  # noqa: E402

from zapret_zen import app as zapret_app  # noqa: E402

_app: QCoreApplication | None = None


def _ensure_app() -> QCoreApplication:
    global _app
    instance = QCoreApplication.instance()
    if instance is None:
        _app = QCoreApplication(["test-single-instance"])
        instance = _app
    return instance


def _unique_key() -> str:
    return f"zapret_zen_test_{os.getpid()}_{uuid.uuid4().hex[:12]}"


class SingleInstanceKeyTests(unittest.TestCase):
    def test_key_is_stable_and_independent_of_executable_path(self) -> None:
        _ensure_app()
        with mock.patch.object(sys, "executable", "/tmp/.mount_first/usr/bin/zapret-zen"), mock.patch.object(
            zapret_app, "is_packaged_runtime", return_value=True
        ):
            first = zapret_app._single_instance_key()
        with mock.patch.object(sys, "executable", "/tmp/.mount_second/usr/bin/zapret-zen"), mock.patch.object(
            zapret_app, "is_packaged_runtime", return_value=True
        ):
            second = zapret_app._single_instance_key()
        self.assertEqual(first, second)
        if hasattr(os, "getuid"):
            self.assertIn(str(os.getuid()), first)


class SingleInstanceServerTests(unittest.TestCase):
    def setUp(self) -> None:
        _ensure_app()
        self.key = _unique_key()
        self._servers: list[QLocalServer] = []

    def tearDown(self) -> None:
        for server in self._servers:
            try:
                server.close()
            except Exception:
                pass
        QLocalServer.removeServer(self.key)

    def _track(self, server: QLocalServer) -> QLocalServer:
        self._servers.append(server)
        return server

    def test_lock_is_exclusive_across_instances(self) -> None:
        first = zapret_app._acquire_single_instance_lock(self.key)
        self.assertIsNotNone(first)
        try:
            second = zapret_app._acquire_single_instance_lock(self.key)
            self.assertIsNone(second)
        finally:
            first.release()
        third = zapret_app._acquire_single_instance_lock(self.key)
        self.assertIsNotNone(third)
        third.release()

    def test_live_server_is_not_removed_by_a_second_launch(self) -> None:
        first = zapret_app._create_single_instance_server(self.key)
        self.assertIsNotNone(first)
        self._track(first)

        second = zapret_app._create_single_instance_server(self.key)
        self.assertIsNone(second)
        # Run the notifier in a separate process while this process keeps its
        # event loop alive, matching a real second launch. In-process blocking
        # sockets lose named-pipe data on Windows before accept().
        app = _ensure_app()
        env = os.environ.copy()
        src = str(SRC)
        current_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = src if not current_pythonpath else f"{src}{os.pathsep}{current_pythonpath}"
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
        code = (
            "import sys\n"
            "from PySide6.QtCore import QCoreApplication\n"
            "from zapret_zen import app\n"
            "QCoreApplication(['notify'])\n"
            "sys.exit(0 if app._notify_existing_instance(sys.argv[1], b'SHOW') else 2)\n"
        )
        proc = subprocess.Popen([sys.executable, "-c", code, self.key], env=env)
        received: list[bytes] = []
        overall_deadline = time.monotonic() + 8.0
        try:
            while proc.poll() is None and b"SHOW" not in received and time.monotonic() < overall_deadline:
                app.processEvents()
                while first.hasPendingConnections():
                    client = first.nextPendingConnection()
                    if client is None:
                        continue
                    read_deadline = time.monotonic() + 0.3
                    while client.bytesAvailable() <= 0 and time.monotonic() < read_deadline:
                        client.waitForReadyRead(20)
                    payload = bytes(client.readAll()).strip()
                    if payload:
                        received.append(payload)
                        try:
                            client.write(b"OK")
                            client.flush()
                            client.waitForBytesWritten(100)
                        except Exception:
                            pass
                    client.disconnectFromServer()
                time.sleep(0.01)
        finally:
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        self.assertEqual(proc.returncode, 0)
        self.assertIn(b"SHOW", received)

    @unittest.skipUnless(
        hasattr(socket, "AF_UNIX") and not sys.platform.startswith("win"),
        "AF_UNIX socket paths are POSIX-only",
    )
    def test_stale_socket_is_replaced(self) -> None:
        probe = zapret_app._create_single_instance_server(self.key)
        self.assertIsNotNone(probe)
        socket_path = probe.fullServerName()
        probe.close()

        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            stale.bind(socket_path)
        finally:
            stale.close()
        self.assertTrue(os.path.exists(socket_path))

        recovered = zapret_app._create_single_instance_server(self.key)
        self.assertIsNotNone(recovered)
        self._track(recovered)

    def test_notify_returns_false_without_a_server(self) -> None:
        self.assertFalse(zapret_app._notify_existing_instance(self.key, b"SHOW"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
