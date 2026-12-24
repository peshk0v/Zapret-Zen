"""Tests for the Python routing API v1 transport/client layer."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from zapret_zen.services.routing_api import ApiError, RoutingApiClient
from zapret_zen.services.rust_sidecar import RustSidecarTransport


_API_SIDECAR = r'''\
import json, sys

for line in sys.stdin:
    msg = line.strip()
    if not msg:
        continue
    req = json.loads(msg)
    rid = req.get("id", "")
    if "api_version" in req and "method" in req:
        method = req.get("method", "")
        params = req.get("params", {})
        if method == "api.info":
            sys.stdout.write(json.dumps({
                "api_version": 1, "event": "operation.started",
                "operation_id": "op-1", "data": {"kind": "autoselect"},
            }) + "\n")
            sys.stdout.write(json.dumps({
                "api_version": 1, "id": rid, "method": method, "ok": True,
                "result": {"api_version": 1, "core_version": "0.1.0", "capabilities": {"vpn": False}},
            }) + "\n")
            sys.stdout.flush()
            continue
        if method == "routing.fail":
            sys.stdout.write(json.dumps({
                "api_version": 1, "id": rid, "method": method, "ok": False,
                "error": {"code": "validation_failed", "message": "bad rule",
                          "details": {"field": "hostlist"}, "retryable": False},
            }) + "\n")
            sys.stdout.flush()
            continue
        if method == "routing.crash":
            sys.stdout.close()
            break
        sys.stdout.write(json.dumps({
            "api_version": 1, "id": rid, "method": method, "ok": True,
            "result": {"method": method, "params": params},
        }) + "\n")
        sys.stdout.flush()
        continue
    action = req.get("action", "")
    if action == "list_actions":
        sys.stdout.write(json.dumps({
            "id": rid, "action": action, "ok": True,
            "payload": {
                "actions": ["ping", "list_actions"],
                "api_versions": [1],
                "methods": ["api.info", "routing.get_state", "routing.fail", "routing.crash"],
            },
        }) + "\n")
        sys.stdout.flush()
        continue
    if action == "ping":
        sys.stdout.write(json.dumps({
            "id": rid, "action": action, "ok": True, "payload": {"pong": True},
        }) + "\n")
        sys.stdout.flush()
        continue
    if action == "shutdown":
        sys.stdout.write(json.dumps({
            "id": rid, "action": action, "ok": True, "payload": {},
        }) + "\n")
        sys.stdout.flush()
        break
'''


def _transport_with_fake(tmp: Path):
    script = tmp / "api_sidecar.py"
    script.write_text(textwrap.dedent(_API_SIDECAR), encoding="utf-8")
    events: list[dict] = []
    transport = RustSidecarTransport.try_create(
        install_root=tmp,
        binary=script,
        on_event=events.append,
    )
    assert transport is not None
    return transport, events


def _wait_reply(transport: RustSidecarTransport, task_id: str) -> dict:
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        for reply in transport.poll():
            if reply.get("id") == task_id:
                return reply
        time.sleep(0.01)
    raise AssertionError(f"no reply for {task_id}")


class _Signal:
    def __init__(self) -> None:
        self._callbacks = []

    def connect(self, callback) -> None:
        self._callbacks.append(callback)

    def emit(self, value) -> None:
        for callback in list(self._callbacks):
            callback(value)


class _FakeBackend:
    def __init__(self, methods: set[str] | None = None) -> None:
        self._methods = set(methods or set())
        self.api_finished = _Signal()
        self.api_failed = _Signal()
        self.api_event = _Signal()
        self.calls: list[tuple[str, dict]] = []
        self._next = 0

    def api_methods(self) -> set[str]:
        return set(self._methods)

    def supports_api(self, method: str | None = None) -> bool:
        if not self._methods:
            return False
        return method is None or str(method) in self._methods

    def submit_api(self, method: str, params: dict | None = None) -> str:
        self._next += 1
        task_id = f"task-{self._next}"
        self.calls.append((method, dict(params or {})))
        return task_id


class TransportApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.transport, self.events = _transport_with_fake(self.tmp)

    def tearDown(self) -> None:
        try:
            self.transport.shutdown()
        except Exception:
            pass
        self._tmp.cleanup()

    def test_list_actions_exposes_api_capabilities_and_legacy_still_works(self) -> None:
        actions = self.transport.supported_actions()
        self.assertIn("ping", actions)
        self.assertEqual(self.transport.api_versions, {1})
        self.assertIn("routing.get_state", self.transport.api_methods)
        task_id = self.transport.submit("ping", {})
        reply = _wait_reply(self.transport, task_id)
        self.assertTrue(reply["ok"])
        self.assertTrue(reply["payload"]["pong"])

    def test_api_round_trip_keeps_envelope_and_events_by_callback(self) -> None:
        task_id = self.transport.submit_api("api.info", {"x": 1})
        reply = _wait_reply(self.transport, task_id)
        self.assertEqual(reply["api_version"], 1)
        self.assertEqual(reply["method"], "api.info")
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["result"]["core_version"], "0.1.0")
        self.assertTrue(self.events)
        self.assertEqual(self.events[0]["event"], "operation.started")
        self.assertEqual(self.events[0]["operation_id"], "op-1")
        # Events must never leak into the final reply queue.
        self.assertFalse(any("event" in item for item in self.transport.poll()))

    def test_api_failure_keeps_structured_error(self) -> None:
        task_id = self.transport.submit_api("routing.fail", {})
        reply = _wait_reply(self.transport, task_id)
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"]["code"], "validation_failed")
        self.assertEqual(reply["error"]["message"], "bad rule")
        self.assertEqual(reply["error"]["details"], {"field": "hostlist"})
        self.assertFalse(reply["error"]["retryable"])

    def test_api_eof_reports_engine_unavailable(self) -> None:
        task_id = self.transport.submit_api("routing.crash", {})
        reply = _wait_reply(self.transport, task_id)
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"]["code"], "engine_unavailable")
        self.assertTrue(reply["error"]["retryable"])

    def test_api_when_process_is_dead_queues_engine_unavailable(self) -> None:
        self.transport.shutdown()
        task_id = self.transport.submit_api("api.info", {})
        reply = _wait_reply(self.transport, task_id)
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"]["code"], "engine_unavailable")


class RoutingApiClientTests(unittest.TestCase):
    METHODS = {"routing.get_config", "routing.get_state", "routing.upsert_rule"}

    def _client(self):
        backend = _FakeBackend(self.METHODS)
        return backend, RoutingApiClient(backend)

    def test_call_dispatches_result_and_error_callbacks(self) -> None:
        backend, client = self._client()
        done: list[object] = []
        errors: list[ApiError] = []
        task_id = client.get_config(on_done=done.append, on_error=errors.append)
        self.assertEqual(task_id, "task-1")
        backend.api_finished.emit({"id": task_id, "result": {"revision": 3}})
        self.assertEqual(done, [{"revision": 3}])

        task_id = client.upsert_rule(
            {"id": "r1"},
            expected_revision=3,
            on_error=errors.append,
        )
        backend.api_failed.emit(
            {
                "id": task_id,
                "error": {
                    "code": "revision_conflict",
                    "message": "changed",
                    "details": {"current_revision": 4},
                    "retryable": False,
                },
            }
        )
        self.assertEqual(errors[-1].code, "revision_conflict")
        self.assertEqual(errors[-1].details, {"current_revision": 4})

    def test_unavailable_and_unknown_method_fail_without_submit(self) -> None:
        backend = _FakeBackend(set())
        client = RoutingApiClient(backend)
        self.assertFalse(client.available)
        errors: list[ApiError] = []
        task_id = client.get_config(on_error=errors.append)
        self.assertIsNone(task_id)
        self.assertEqual(errors[-1].code, "engine_unavailable")
        self.assertEqual(backend.calls, [])

        backend2 = _FakeBackend({"routing.get_config"})
        client2 = RoutingApiClient(backend2)
        errors.clear()
        task_id = client2.upsert_rule({"id": "x"}, on_error=errors.append)
        self.assertIsNone(task_id)
        self.assertEqual(errors[-1].code, "unknown_method")

    def test_events_reach_registered_listeners(self) -> None:
        backend, client = self._client()
        events: list[dict] = []
        client.add_event_listener(events.append)
        backend.api_event.emit({"event": "operation.completed", "operation_id": "op-1"})
        self.assertEqual(events[0]["operation_id"], "op-1")
        self.assertEqual(client.last_event["event"], "operation.completed")

    def test_convenience_methods_build_expected_params(self) -> None:
        backend, client = self._client()
        backend._methods.update(
            {
                "routing.set_global",
                "routing.remove_rule",
                "routing.set_rule_enabled",
                "routing.reorder_rules",
                "routing.replace_rules",
                "routing.set_settings",
                "routing.set_service_mode",
                "routing.rollback_last_stable",
                "check.start",
                "autoselect.start",
                "autoselect.apply",
                "operation.get",
                "operation.cancel",
                "routing.history",
                "routing.export_config",
                "routing.import_preview",
                "routing.import_apply",
                "catalog.export",
                "catalog.import_preview",
                "catalog.import_apply",
            }
        )
        client.set_global({"kind": "direct"}, True, expected_revision=2)
        client.remove_rule("r1", expected_revision=3)
        client.set_rule_enabled("r1", False, expected_revision=4)
        client.reorder_rules(["b", "a"], expected_revision=5)
        client.replace_rules([{"id": "a"}], overwrite_user_rules=True, expected_revision=6)
        client.set_settings({"auto_apply": False})
        client.set_service_mode(
            "discord",
            "own",
            strategy_id="base|general.bat",
            sections=["tcp:443"],
            expected_revision=7,
        )
        client.rollback_last_stable(expected_revision=9)
        client.check_start({"targets": []})
        client.autoselect_start({"ipset_mode": "loaded"})
        client.autoselect_apply({"operation_id": "op-9"})
        client.operation_get("op-9")
        client.operation_cancel("op-9")
        client.history(limit=10, before_id=7)
        client.export_config()
        client.import_preview({"schema_version": 1})
        client.import_apply({"schema_version": 1}, expected_revision=8, overwrite_user_rules=True)
        client.catalog_export()
        client.catalog_import_preview({"services": []})
        client.catalog_import_apply({"services": []})
        calls = backend.calls
        by_method = {method: params for method, params in calls}
        self.assertEqual(by_method["routing.set_global"], {"strategy": {"kind": "direct"}, "manual": True, "expected_revision": 2})
        self.assertEqual(by_method["routing.remove_rule"], {"rule_id": "r1", "expected_revision": 3})
        self.assertEqual(by_method["routing.set_rule_enabled"], {"rule_id": "r1", "enabled": False, "expected_revision": 4})
        self.assertEqual(by_method["routing.reorder_rules"], {"ordered_rule_ids": ["b", "a"], "expected_revision": 5})
        self.assertEqual(by_method["routing.replace_rules"]["overwrite_user_rules"], True)
        self.assertEqual(
            by_method["routing.set_service_mode"],
            {
                "service_id": "discord",
                "mode": "own",
                "strategy_id": "base|general.bat",
                "sections": ["tcp:443"],
                "expected_revision": 7,
            },
        )
        self.assertEqual(by_method["routing.rollback_last_stable"], {"expected_revision": 9})
        self.assertEqual(by_method["routing.history"], {"limit": 10, "before_id": 7})
        self.assertEqual(by_method["routing.import_apply"]["overwrite_user_rules"], True)
        self.assertEqual(by_method["routing.import_apply"]["expected_revision"], 8)
        self.assertIn("routing.export_config", by_method)
        self.assertIn("catalog.import_apply", by_method)


    def test_expire_pending_fails_lost_requests(self) -> None:
        backend, client = self._client()
        errors: list[ApiError] = []
        task_id = client.get_config(on_done=lambda _value: None, on_error=errors.append)
        self.assertIsNotNone(task_id)
        pending = client._pending[task_id]
        pending.created_at -= 120.0
        self.assertEqual(client.expire_pending(), 1)
        self.assertEqual(errors[-1].code, "timeout")
        self.assertNotIn(task_id, client._pending)


class BackendWorkerApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtCore import QCoreApplication

        cls._app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.script = Path(self._tmp.name) / "api_sidecar.py"
        self.script.write_text(textwrap.dedent(_API_SIDECAR), encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_backend_routes_api_responses_events_and_failures(self) -> None:
        from PySide6.QtCore import QCoreApplication
        from zapret_zen.services.backend_worker import BackendWorkerClient

        env = {
            "ZAPRET_ZEN_CORE_SIDECAR": str(self.script),
            "ZAPRET_ZEN_CORE": "rust",
        }
        old = {key: os.environ.get(key) for key in env}
        os.environ.update(env)
        try:
            client = BackendWorkerClient()
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        finished: list[dict] = []
        failed: list[dict] = []
        events: list[dict] = []
        client.api_finished.connect(finished.append)
        client.api_failed.connect(failed.append)
        client.api_event.connect(events.append)
        try:
            self.assertTrue(client.supports_api("api.info"))
            task_id = client.submit_api("api.info", {})
            for _ in range(200):
                client._poll_results()
                QCoreApplication.processEvents()
                if finished or failed:
                    break
                time.sleep(0.01)
            self.assertTrue(finished, "no api_finished emitted")
            self.assertEqual(finished[0]["id"], task_id)
            self.assertEqual(finished[0]["result"]["core_version"], "0.1.0")
            self.assertTrue(events, "no api_event emitted from sidecar event line")

            failed_messages: list[dict] = []
            client.api_failed.connect(failed_messages.append)
            client.submit_api("routing.nope", {})
            QCoreApplication.processEvents()
            self.assertTrue(failed_messages)
            self.assertEqual(failed_messages[-1]["error"]["code"], "unknown_method")
        finally:
            client.stop()


if __name__ == "__main__":
    unittest.main()
