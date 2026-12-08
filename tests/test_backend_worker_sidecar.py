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

_PATCH_START = "zapret_zen.services.backend_worker.BackendWorkerClient._start_python_worker"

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

    def test_python_flag_does_not_create_a_sidecar(self) -> None:
        with self._env(ZAPRET_ZEN_CORE="python"), \
                mock.patch(_PATCH_START) as start:
            client = self._client()
            try:
                self.assertIsNone(client._sidecar)
                start.assert_called_once()
            finally:
                client._poll_timer.stop()

    def test_rust_flag_with_missing_binary_falls_back_to_python(self) -> None:
        missing = Path(self._tmp.name) / "nope.exe"
        with self._env(ZAPRET_ZEN_CORE="rust", ZAPRET_ZEN_CORE_SIDECAR=str(missing)), \
                mock.patch(_PATCH_START) as start:
            client = self._client()
            try:
                self.assertIsNone(client._sidecar)
                start.assert_called_once()
            finally:
                client._poll_timer.stop()

    def test_rust_flag_uses_the_sidecar_when_available(self) -> None:
        with self._env(ZAPRET_ZEN_CORE="rust", ZAPRET_ZEN_CORE_SIDECAR=str(self.script)), \
                mock.patch(_PATCH_START) as start:
            client = self._client()
            try:
                self.assertIsNotNone(client._sidecar)
                start.assert_not_called()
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

    def test_unsupported_action_keeps_using_the_python_worker(self) -> None:
        with self._env(ZAPRET_ZEN_CORE="rust", ZAPRET_ZEN_CORE_SIDECAR=str(self.script)), \
                mock.patch(_PATCH_START) as start:
            client = self._client()
            try:
                self.assertIsNotNone(client._sidecar)
                self.assertNotIn("apply_settings", client._sidecar_actions or set())
                with mock.patch.object(client, "_submit_python") as submit:
                    client.submit("apply_settings", {"theme": "dark"})
                start.assert_called_once()
                submit.assert_called_once()
            finally:
                client.stop()

    def test_dead_sidecar_fails_over_and_keeps_the_request(self) -> None:
        with self._env(ZAPRET_ZEN_CORE="rust", ZAPRET_ZEN_CORE_SIDECAR=str(self.script)), \
                mock.patch(_PATCH_START) as start:
            client = self._client()
            try:
                self.assertIsNotNone(client._sidecar)
                client._sidecar.shutdown()
                self.assertFalse(client._sidecar.available)
                queued: dict[str, dict] = {}

                def _capture(task_id, action, payload):
                    queued[task_id] = {"action": action, "payload": payload}

                with mock.patch.object(client, "_submit_python", side_effect=_capture):
                    task_id = client.submit("start_component", {"component_id": "zapret"})
                self.assertIsNone(client._sidecar)
                start.assert_called_once()
                self.assertIn(task_id, queued)
                self.assertEqual(queued[task_id]["action"], "start_component")
            finally:
                client._poll_timer.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)