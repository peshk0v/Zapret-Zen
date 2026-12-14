"""Wiring tests for ``BackendWorkerClient`` backend selection.

These cover how the client chooses between the Rust sidecar and the Python
multiprocessing worker. They do not start the real Python worker (that spawns a
child process and boots the app); instead ``_start_python_worker`` is patched so
selection and failover can be asserted in isolation. The sidecar is the fake
newline-JSON script from ``test_rust_sidecar``.
"""

from __future__ import annotations

import os
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication  # noqa: E402

_FAKE_SIDECAR = r'''\
import json, sys
for line in sys.stdin:
    msg = line.strip()
    if not msg:
        continue
    req = json.loads(msg)
    rid = req.get("id", "")
    action = req.get("action", "")
    if action == "shutdown":
        sys.stdout.write(json.dumps({"id": rid, "action": action, "ok": True, "payload": {}}) + "\n")
        sys.stdout.flush()
        break
    if action == "list_actions":
        sys.stdout.write(json.dumps({"id": rid, "action": action, "ok": True, "payload": {
            "actions": ["ping", "start_component", "stop_component", "list_actions"],
        }}) + "\n")
        sys.stdout.flush()
        continue
    sys.stdout.write(json.dumps({"id": rid, "action": action, "ok": True, "kind": "progress", "payload": {"p": 1}}) + "\n")
    sys.stdout.flush()
    sys.stdout.write(json.dumps({"id": rid, "action": action, "ok": True, "payload": {"action": action}}) + "\n")
    sys.stdout.flush()
'''


class BackendSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.script = Path(self._tmp.name) / "fake_sidecar.py"
        self.script.write_text(textwrap.dedent(_FAKE_SIDECAR), encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _client(self, **kwargs):
        from zapret_zen.services.backend_worker import BackendWorkerClient

        return BackendWorkerClient(**kwargs)

    def _env(self, **values):
        return mock.patch.dict(os.environ, values, clear=False)

    def test_python_flag_is_ignored(self) -> None:
        with self._env(
            ZAPRET_ZEN_CORE="python",
            ZAPRET_ZEN_CORE_SIDECAR=str(self.script),
        ):
            client = self._client()
            try:
                self.assertIsNotNone(client._sidecar)
            finally:
                client.stop()

    def test_missing_binary_reports_an_error_without_python(self) -> None:
        missing = Path(self._tmp.name) / "nope.exe"
        with self._env(ZAPRET_ZEN_CORE_SIDECAR=str(missing)):
            client = self._client()
            failed: list[dict] = []
            client.task_failed.connect(failed.append)
            try:
                self.assertIsNone(client._sidecar)
                client.submit("ping", {})
                self.assertTrue(failed)
                self.assertIn("sidecar", failed[0]["error"].lower())
            finally:
                client._poll_timer.stop()

    def test_sidecar_is_used_when_available(self) -> None:
        with self._env(ZAPRET_ZEN_CORE_SIDECAR=str(self.script)):
            client = self._client()
            try:
                self.assertIsNotNone(client._sidecar)
            finally:
                client.stop()

    def test_sidecar_round_trip_and_progress(self) -> None:
        with self._env(ZAPRET_ZEN_CORE="rust", ZAPRET_ZEN_CORE_SIDECAR=str(self.script)):
            client = self._client()
            finished: list[dict] = []
            progress: list[dict] = []
            client.task_finished.connect(finished.append)
            client.task_progress.connect(progress.append)
            try:
                task_id = client.submit("ping", {})
                for _ in range(200):
                    client._poll_results()
                    QCoreApplication.processEvents()
                    if finished:
                        break
                    time.sleep(0.01)
                self.assertTrue(finished, "no task_finished emitted")
                self.assertEqual(finished[0]["id"], task_id)
                self.assertEqual(finished[0]["payload"]["action"], "ping")
                self.assertTrue(progress, "no task_progress emitted")
                self.assertEqual(progress[0]["kind"], "progress")
            finally:
                client.stop()

    def test_unsupported_action_reports_an_error(self) -> None:
        with self._env(ZAPRET_ZEN_CORE_SIDECAR=str(self.script)):
            client = self._client()
            failed: list[dict] = []
            client.task_failed.connect(failed.append)
            try:
                self.assertIsNotNone(client._sidecar)
                self.assertNotIn("apply_settings", client._sidecar_actions or set())
                client.submit("apply_settings", {"theme": "dark"})
                self.assertTrue(failed)
                self.assertIn("apply_settings", failed[0]["error"])
            finally:
                client.stop()

    def test_dead_sidecar_reports_an_error_when_restart_fails(self) -> None:
        with self._env(ZAPRET_ZEN_CORE_SIDECAR=str(self.script)):
            client = self._client()
            failed: list[dict] = []
            client.task_failed.connect(failed.append)
            try:
                self.assertIsNotNone(client._sidecar)
                client._sidecar.shutdown()
                self.assertFalse(client._sidecar.available)
                with mock.patch.object(client, "_restart_sidecar", return_value=False):
                    client.submit("start_component", {"component_id": "zapret"})
                self.assertTrue(failed)
            finally:
                client._poll_timer.stop()

    def test_dead_sidecar_auto_restarts_on_submit(self) -> None:
        with self._env(ZAPRET_ZEN_CORE_SIDECAR=str(self.script)):
            client = self._client()
            finished: list[dict] = []
            failed: list[dict] = []
            client.task_finished.connect(finished.append)
            client.task_failed.connect(failed.append)
            old_pid = client._sidecar.pid
            try:
                client._sidecar.shutdown()
                self.assertFalse(client._sidecar.available)
                client.submit("start_component", {"component_id": "zapret"})
                for _ in range(200):
                    client._poll_results()
                    QCoreApplication.processEvents()
                    if finished:
                        break
                    time.sleep(0.01)
                self.assertTrue(finished, "dead sidecar was not restarted")
                self.assertEqual(finished[0]["payload"]["action"], "start_component")
                self.assertFalse(failed)
                self.assertIsNotNone(client._sidecar)
                self.assertNotEqual(client._sidecar.pid, old_pid)
            finally:
                client._poll_timer.stop()

    def test_restart_is_throttled_to_avoid_loops(self) -> None:
        with self._env(ZAPRET_ZEN_CORE_SIDECAR=str(self.script)):
            client = self._client()
            try:
                for _ in range(client._max_restarts):
                    self.assertTrue(client._restart_sidecar())
                # Exhausted the throttle budget: further restarts are refused.
                self.assertFalse(client._restart_sidecar())
            finally:
                client.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)